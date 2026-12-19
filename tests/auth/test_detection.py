import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from logwarden.detection.models import Detection, DetectionRule
from logwarden.monitoring import watcher
from logwarden.monitoring.models import LogCursor
from logwarden.services.models import Service

pytestmark = pytest.mark.anyio
SERVICES = "/api/v1/services"
RULE = {"name": "HTTP 500", "status_code": 500, "threshold": 2, "window_seconds": 60}


@pytest.fixture
async def api(client, admin_headers, session, monkeypatch, tmp_path):
    async with session.begin():
        connection = await session.connection()
        for model in (Service, LogCursor, DetectionRule, Detection):
            await connection.run_sync(model.__table__.create)
    monkeypatch.setattr("logwarden.services.dependencies.settings.log_source_root", tmp_path)
    client.headers.update(admin_headers)
    return client


@pytest.fixture
def sessions(session):
    return async_sessionmaker(session.bind, join_transaction_mode="create_savepoint", expire_on_commit=False)


async def register(api, environment="production"):
    response = await api.post(SERVICES, json={
        "name": "payments", "environment": environment, "log_path": environment + ".jsonl",
        "is_monitoring_enabled": True,
    })
    assert response.status_code == 201
    return f"{SERVICES}/{response.json()['id']}"


def append(path, second, status=500):
    data = {
        "timestamp": f"2026-01-01T10:00:{second:02d}Z", "level": "ERROR", "service_name": "payments",
        "status_code": status, "message": "private text",
    }
    with path.open("a", encoding="utf-8") as log:
        log.write(json.dumps(data) + "\n")


async def test_rules_are_scoped_and_validated(api):
    rules = await register(api) + "/detection-rules"
    other = await register(api, "staging") + "/detection-rules"
    created = await api.post(rules, json=RULE)
    assert created.status_code == 201
    rule = created.json()
    assert "matched_at" not in rule
    assert (await api.post(rules, json=RULE)).status_code == 409
    assert (await api.post(other, json=RULE)).status_code == 201
    assert (await api.get(other + "/" + rule["id"])).status_code == 404
    assert (await api.get(f"{SERVICES}/{uuid4()}/detection-rules")).status_code == 404
    url = rules + "/" + rule["id"]
    for change in [
        {}, {"level": "FATAL"}, {"threshold": 0}, {"window_seconds": 86401}, {"status_code": 300},
        {"threshold": True}, {"name": None}, {"is_enabled": "false"}, {"status_code": None}, {"bad": 1},
    ]:
        assert (await api.patch(url, json=change)).status_code == 422
    assert (await api.get(url)).json() == rule
    assert (await api.post(rules, json={**RULE, "status_code": None})).status_code == 422
    switched = (await api.patch(url, json={"level": "CRITICAL", "status_code": None})).json()
    assert switched["status_code"] is None and switched["level"] == "CRITICAL"
    assert (await api.get(rules)).json() == [switched]
    assert (await api.get(rules, params={"offset": 1})).json() == []
    assert (await api.delete(url)).status_code == 204
    assert (await api.get(url)).status_code == 404


async def test_across_polls_and_environments_with_history(api, sessions, tmp_path):
    prod = await register(api)
    stage = await register(api, "staging")
    for service in (prod, stage):
        assert (await api.post(service + "/detection-rules", json=RULE)).status_code == 201
    path = tmp_path / "production.jsonl"
    stage_path = tmp_path / "staging.jsonl"
    path.touch()
    stage_path.touch()
    await watcher.poll_logs(sessions, tmp_path)
    append(path, 0)
    append(stage_path, 1)
    append(path, 2, 504)
    await watcher.poll_logs(sessions, tmp_path)
    assert (await api.get(prod + "/detections")).json() == []
    append(path, 3)
    append(path, 4)
    await watcher.poll_logs(sessions, tmp_path)
    await watcher.poll_logs(sessions, tmp_path)
    history = prod + "/detections"
    response = await api.get(history)
    assert "private text" not in response.text
    event, = response.json()
    assert event["threshold"] == 2 and event["status_code"] == 500
    assert (await api.get(stage + "/detections")).json() == []
    assert (await api.get(history, params={"rule_id": str(uuid4())})).json() == []
    url = prod + "/detection-rules/" + event["rule_id"]
    assert (await api.patch(url, json={"name": "Renamed"})).status_code == 200
    assert (await api.delete(url)).status_code == 204
    saved, = (await api.get(history)).json()
    assert saved["rule_id"] is None and saved["rule_name"] == RULE["name"]
    assert (await api.delete(prod)).status_code == 204


async def test_rule_changes_and_monitoring_reset_clear_partial_window(api, sessions, tmp_path):
    service = await register(api)
    rule = (await api.post(service + "/detection-rules", json=RULE)).json()
    url = service + "/detection-rules/" + rule["id"]
    path = tmp_path / "production.jsonl"
    path.touch()
    await watcher.poll_logs(sessions, tmp_path)
    append(path, 0)
    await watcher.poll_logs(sessions, tmp_path)
    assert (await api.patch(url, json={"is_enabled": False})).status_code == 200
    append(path, 1)
    append(path, 2)
    await watcher.poll_logs(sessions, tmp_path)
    assert (await api.patch(url, json={"is_enabled": True})).status_code == 200
    append(path, 3)
    await watcher.poll_logs(sessions, tmp_path)
    assert (await api.patch(url, json={"window_seconds": 30})).status_code == 200
    append(path, 4)
    await watcher.poll_logs(sessions, tmp_path)
    for enabled in (False, True):
        assert (await api.patch(service, json={"is_monitoring_enabled": enabled})).status_code == 200
    await watcher.poll_logs(sessions, tmp_path)
    append(path, 5)
    await watcher.poll_logs(sessions, tmp_path)
    assert (await api.get(service + "/detections")).json() == []
    assert (await api.patch(url, json={"name": "Renamed"})).status_code == 200
    append(path, 6)
    await watcher.poll_logs(sessions, tmp_path)
    event, = (await api.get(service + "/detections")).json()
    assert event["rule_name"] == "Renamed" and event["window_seconds"] == 30


async def test_detection_and_cursor_rollback_together(api, sessions, tmp_path, monkeypatch):
    service = await register(api)
    assert (await api.post(service + "/detection-rules", json=RULE)).status_code == 201
    path = tmp_path / "production.jsonl"
    path.touch()
    await watcher.poll_logs(sessions, tmp_path)
    append(path, 0)
    append(path, 1)
    detect = watcher.detect

    async def fail_after_detection(session, *args):
        await detect(session, *args)
        await session.flush()
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(watcher, "detect", fail_after_detection)
        async with sessions() as session:
            with pytest.raises(RuntimeError, match="interrupted"):
                await watcher.poll_service(session, tmp_path, UUID(service.split("/")[-1]))
    assert (await api.get(service + "/monitoring")).json()["byte_offset"] == 0
    assert (await api.get(service + "/detections")).json() == []
    await watcher.poll_logs(sessions, tmp_path)
    assert len((await api.get(service + "/detections")).json()) == 1
