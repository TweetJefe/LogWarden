import json
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from logwarden.detection.models import Detection, DetectionRule
from logwarden.incidents.models import Incident, IncidentStatusChange
from logwarden.investigations.models import Investigation
from logwarden.model_profiles.models import ModelProfile
from logwarden.monitoring import watcher
from logwarden.monitoring.models import LogCursor
from logwarden.notifications.models import Notification, NotificationRead
from logwarden.providers.models import ProviderConfiguration
from logwarden.services.models import Service

pytestmark = pytest.mark.anyio
SERVICES = "/api/v1/services"
RULE = {"name": "HTTP 500", "status_code": 500, "threshold": 2, "window_seconds": 60}


@pytest.fixture
async def api(client, admin_headers, session, monkeypatch, tmp_path):
    async with session.begin():
        connection = await session.connection()
        for model in (ProviderConfiguration, ModelProfile, Service, LogCursor, DetectionRule, Detection,
                      Incident, IncidentStatusChange,
                      Investigation, Notification, NotificationRead):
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
    assert rule["dedup_window_seconds"] == 300
    assert not {"matched_at", "last_group_id", "last_triggered_at"} & rule.keys()
    assert (await api.post(rules, json=RULE)).status_code == 409
    assert (await api.post(other, json=RULE)).status_code == 201
    assert (await api.get(other + "/" + rule["id"])).status_code == 404
    assert (await api.get(f"{SERVICES}/{uuid4()}/detection-rules")).status_code == 404
    url = rules + "/" + rule["id"]
    for change in [
        {}, {"level": "FATAL"}, {"threshold": 0}, {"window_seconds": 86401}, {"status_code": 300},
        {"dedup_window_seconds": -1}, {"dedup_window_seconds": 86401},
        {"dedup_window_seconds": None}, {"dedup_window_seconds": True},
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
    assert (await api.delete(prod)).status_code == 409
    group, = (await api.get(prod + "/detection-groups")).json()
    assert (await api.delete("/api/v1/incidents/" + group["incident_id"])).status_code == 204
    saved_group, = (await api.get(prod + "/detection-groups")).json()
    assert saved_group["incident_id"] is None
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
    record = watcher.record_detections

    async def fail_after_detection(repository, *args):
        await record(repository, *args)
        await repository.session.flush()
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(watcher, "record_detections", fail_after_detection)
        async with sessions() as session:
            with pytest.raises(RuntimeError, match="interrupted"):
                await watcher.poll_service(session, tmp_path, UUID(service.split("/")[-1]))
    assert (await api.get(service + "/monitoring")).json()["byte_offset"] == 0
    assert (await api.get("/api/v1/incidents")).json() == []
    assert (await api.get(service + "/detection-groups")).json() == []
    async with sessions() as check:
        rule_id = (await api.get(service + "/detection-rules")).json()[0]["id"]
        stored = await check.get(DetectionRule, UUID(rule_id))
        assert stored.last_group_id is None and stored.last_triggered_at is None
    assert (await api.get(service + "/detections")).json() == []
    await watcher.poll_logs(sessions, tmp_path)
    assert len((await api.get(service + "/detections")).json()) == 1
    assert len((await api.get("/api/v1/incidents")).json()) == 1


async def test_groups_across_polls_preserve_history_and_support_pagination(api, sessions, tmp_path):
    service = await register(api)
    rules = service + "/detection-rules"
    groups = service + "/detection-groups"
    history = service + "/detections"
    payload = {**RULE, "threshold": 1, "window_seconds": 2, "dedup_window_seconds": 10}
    rule = (await api.post(rules, json=payload)).json()
    url = rules + "/" + rule["id"]
    path = tmp_path / "production.jsonl"
    path.touch()
    await watcher.poll_logs(sessions, tmp_path)
    append(path, 0)
    await watcher.poll_logs(sessions, tmp_path)
    original, = (await api.get(groups)).json()
    assert original["occurrence_count"] == 1
    assert (await api.patch(url, json={"name": "Renamed"})).status_code == 200
    for second in (5, 14, 24):
        append(path, second)
    await watcher.poll_logs(sessions, tmp_path)
    await watcher.poll_logs(sessions, tmp_path)

    latest, earlier = (await api.get(groups)).json()
    assert latest["group_id"] != earlier["group_id"] == original["group_id"]
    assert latest["occurrence_count"] == 1
    assert earlier["occurrence_count"] == 3
    assert earlier["rule_name"] == "Renamed" and earlier["dedup_window_seconds"] == 10
    duration = datetime.fromisoformat(earlier["last_seen_at"]) - datetime.fromisoformat(earlier["first_seen_at"])
    assert duration == timedelta(seconds=14)
    assert (await api.get(groups, params={"limit": 1, "offset": 1})).json() == [earlier]
    assert (await api.get(groups, params={"rule_id": str(uuid4())})).json() == []
    assert (await api.get(groups, params={"limit": 0})).status_code == 422
    assert (await api.get(f"{SERVICES}/{uuid4()}/detection-groups")).status_code == 404
    assert len((await api.get(history)).json()) == 4
    params = {"group_id": original["group_id"]}
    members = (await api.get(history, params=params)).json()
    assert [member["rule_name"] for member in members] == ["Renamed", "Renamed", RULE["name"]]
    assert (await api.get(history, params={**params, "rule_id": str(uuid4())})).json() == []

    assert (await api.delete(url)).status_code == 204
    saved = (await api.get(groups)).json()
    assert saved == [{**item, "rule_id": None} for item in (latest, earlier)]
    assert len((await api.get(history, params=params)).json()) == 3


async def test_groups_never_merge_rules_or_environments(api, sessions, tmp_path):
    prod, stage = await register(api), await register(api, "staging")
    payload = {**RULE, "threshold": 1, "window_seconds": 1}
    for service in (prod, stage):
        assert (await api.post(service + "/detection-rules", json=payload)).status_code == 201
    level_rule = {"name": "Errors", "threshold": 1, "level": "ERROR", "window_seconds": 1}
    assert (await api.post(prod + "/detection-rules", json=level_rule)).status_code == 201
    paths = [tmp_path / "production.jsonl", tmp_path / "staging.jsonl"]
    for path in paths:
        path.touch()
    await watcher.poll_logs(sessions, tmp_path)
    for path in paths:
        append(path, 0)
        append(path, 5)
    await watcher.poll_logs(sessions, tmp_path)
    first, second = (await api.get(prod + "/detection-groups")).json()
    third, = (await api.get(stage + "/detection-groups")).json()
    assert len({group["group_id"] for group in (first, second, third)}) == 3
    assert all(group["occurrence_count"] == 2 for group in (first, second, third))
    filtered = await api.get(prod + "/detection-groups", params={"rule_id": second["rule_id"]})
    assert filtered.json() == [second]
    assert (await api.get(stage + "/detections", params={"group_id": first["group_id"]})).json() == []


async def test_dedup_changes_keep_threshold_progress_and_reset_group(api, sessions, tmp_path):
    service = await register(api)
    rules = service + "/detection-rules"
    groups = service + "/detection-groups"
    rule = (await api.post(rules, json={**RULE, "window_seconds": 2})).json()
    url = rules + "/" + rule["id"]
    path = tmp_path / "production.jsonl"
    path.touch()
    await watcher.poll_logs(sessions, tmp_path)
    for second in (0, 1, 5):
        append(path, second)
    await watcher.poll_logs(sessions, tmp_path)
    old, = (await api.get(groups)).json()
    assert (await api.patch(url, json={"dedup_window_seconds": 20})).status_code == 200
    append(path, 6)
    await watcher.poll_logs(sessions, tmp_path)
    changed, unchanged = (await api.get(groups)).json()
    assert unchanged == old and changed["dedup_window_seconds"] == 20
    assert (await api.patch(url, json={"threshold": 1})).status_code == 200
    append(path, 9)
    await watcher.poll_logs(sessions, tmp_path)
    for enabled in (False, True):
        assert (await api.patch(service, json={"is_monitoring_enabled": enabled})).status_code == 200
    await watcher.poll_logs(sessions, tmp_path)
    append(path, 12)
    await watcher.poll_logs(sessions, tmp_path)
    result = (await api.get(groups)).json()
    assert len(result) == 4
    assert all(item["occurrence_count"] == 1 for item in result)


async def test_one_incident_per_group_and_reopen_after_resolution(api, sessions, tmp_path, user):
    base = "/api/v1/incidents"
    service = await register(api)
    threshold = {**RULE, "threshold": 1, "window_seconds": 1, "dedup_window_seconds": 10}
    rule = (await api.post(service + "/detection-rules", json=threshold)).json()
    path = tmp_path / "production.jsonl"
    path.touch()
    await watcher.poll_logs(sessions, tmp_path)
    append(path, 0)
    append(path, 3)
    await watcher.poll_logs(sessions, tmp_path)
    group, = (await api.get(service + "/detection-groups")).json()
    filters = {"service_id": group["service_id"], "source": "automatic", "status": "open"}
    item, = (await api.get(base, params=filters)).json()
    assert item["id"] == group["incident_id"] and item["group_id"] == group["group_id"]
    assert item["first_seen_at"] == group["first_seen_at"]
    assert item["last_seen_at"] == group["last_seen_at"]
    assert item["occurrence_count"] == 2 and item["error_code"] == 500
    assert item["description"] == rule["name"]
    assert (await api.get(base, params={"source": "manual"})).json() == []
    assert (await api.get(base, params={"service_id": str(uuid4())})).json() == []
    url = base + "/" + item["id"]
    for change in [{"service_id": str(uuid4())}, {"service_name": "other"}, {"error_code": 400}]:
        assert (await api.patch(url, json=change)).status_code == 409
    assert (await api.patch(url, json={"description": "Investigating"})).status_code == 200
    assert (await api.patch(url + "/status", json={"status": "acknowledged"})).status_code == 200
    append(path, 5)
    await watcher.poll_logs(sessions, tmp_path)
    confirmed = (await api.get(url)).json()
    assert confirmed["status"] == "acknowledged" and confirmed["occurrence_count"] == 3
    assert confirmed["description"] == "Investigating"
    assert (await api.patch(url + "/status", json={"status": "resolved"})).status_code == 200
    await watcher.poll_logs(sessions, tmp_path)
    assert (await api.get(url)).json()["status"] == "resolved"
    append(path, 7)
    append(path, 17)
    await watcher.poll_logs(sessions, tmp_path)
    assert len((await api.get(base, params=filters)).json()) == 2
    reopened, = (await api.get(base, params={"group_id": group["group_id"]})).json()
    assert reopened["id"] == item["id"] and reopened["status"] == "open"
    assert not reopened["resolved_at"] and not reopened["acknowledged_at"]
    assert reopened["occurrence_count"] == 4
    changes = (await api.get(url + "/status-history")).json()
    assert [change["actor_id"] for change in changes] == [None, str(user.id), str(user.id)]
    assert changes[0]["from_status"] == "resolved" and changes[0]["to_status"] == "open"
