import base64
import json
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from logwarden.db.database import settings
from logwarden.db.dependencies import get_session
from logwarden.detection.models import Detection, DetectionRule
from logwarden.evidence.models import Evidence
from logwarden.evidence.schemas import EvidenceResponse
from logwarden.incidents.models import Incident, IncidentStatusChange
from logwarden.integrations.log_source import LogSourceClient
from logwarden.integrations.openai_compatible import OpenAICompatibleAdapter
from logwarden.investigations.models import Investigation, OpenRouterSpend
from logwarden.main import app
from logwarden.model_profiles.models import ModelProfile
from logwarden.monitoring import watcher
from logwarden.monitoring.models import LogCursor
from logwarden.monitoring.watcher import poll_logs
from logwarden.notifications.models import Notification, NotificationRead
from logwarden.providers.models import ProviderConfiguration
from logwarden.providers.repository import ProviderRepository
from logwarden.providers.secrets import ProviderSecretService
from logwarden.reports.schemas import ReportDraft
from logwarden.services.models import Service, ServiceDeployment
from logwarden.services.schemas import ServiceCreate
from logwarden.workers.runner import process_one
from logwarden.workers.spend import notify_budget
from tests.support.reports import draft

pytestmark = pytest.mark.anyio
NOTICES = "/api/v1/notifications"
SERVICES = "/api/v1/services"
INCIDENTS = "/api/v1/incidents"
RUNS = "/api/v1/investigations"
PROFILES = "/api/v1/model-profiles"
PROVIDERS = "/api/v1/providers"
PRODUCTION = {"name": "payments", "environment": "production", "log_path": "production.jsonl"}
STAGING = {**PRODUCTION, "environment": "staging", "log_path": "staging.jsonl"}
INCIDENT = {"description": "Timeout", "error_code": 500}


@pytest.mark.parametrize("path", [
    "", ".", "..", "a/../b", "/tmp/file", "a//b", "C:/file", r"a\b", "NUL.jsonl", "a\x00b",
])
def test_invalid_log_path(path):
    with pytest.raises(ValidationError):
        ServiceCreate(**{**PRODUCTION, "log_path": path})


@pytest.fixture
async def api(client, admin_headers, session, tmp_path, monkeypatch):
    async with session.begin():
        connection = await session.connection()
        for model in (ProviderConfiguration, ModelProfile, Service, ServiceDeployment, LogCursor, DetectionRule, Detection,
                      Incident, IncidentStatusChange,
                      Investigation, OpenRouterSpend, Evidence, Notification, NotificationRead):
            await connection.run_sync(model.__table__.create)

    sessions = async_sessionmaker(session.bind, join_transaction_mode="create_savepoint", expire_on_commit=False)

    async def request_session():
        async with sessions() as scoped:
            yield scoped

    monkeypatch.setitem(app.dependency_overrides, get_session, request_session)
    monkeypatch.setattr(settings, "log_source_root", tmp_path)
    monkeypatch.setattr(settings, "log_sources", {"payments": Path("legacy.jsonl")})
    client.headers.update(admin_headers)
    return client


async def create(api, path, body):
    response = await api.post(path, json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def investigation(api, incident):
    run = await create(api, RUNS, {
        "incident_id": incident["id"], "model_provider": "local", "model_name": "log-errors",
    })
    return f"{RUNS}/{run['id']}"


def write_log(path, incident):
    path.write_text(json.dumps({
        "timestamp": incident["created_at"], "service_name": incident["service_name"],
        "level": "ERROR", "message": path.name,
    }), encoding="utf-8")


async def test_service_repository_and_deployment_history(api):
    service = await create(api, SERVICES, PRODUCTION)
    url = f"{SERVICES}/{service['id']}"
    history = f"{url}/deployments"
    first = {"commit_sha": "1" * 40, "deployed_at": "2026-01-02T10:00:00Z"}
    assert (await api.post(history, json=first)).status_code == 409
    for invalid in ("", ".", "../other", "repo/.git", "/root", "C:/private", "https://example.org/project"):
        assert (await api.patch(url, json={"git_repository": invalid})).status_code == 422
    linked = await api.patch(url, json={"git_repository": "team/billing"})
    assert linked.json()["git_repository"] == "team/billing"
    for invalid in ("HEAD", "-n1", "f" * 7, "z" * 40, "0" * 41):
        assert (await api.post(history, json={**first, "commit_sha": invalid})).status_code == 422
    assert (await api.post(history, json={**first, "deployed_at": "2026-01-02T10:00:00"})).status_code == 422
    original = await create(api, history, first)
    assert await create(api, history, first) == original
    assert (await api.post(history, json={**first, "commit_sha": "2" * 40})).status_code == 409
    newer = await create(api, history, {"commit_sha": "2" * 64, "deployed_at": "2026-01-02T11:00:00Z"})
    rollback = await create(api, history, {**first, "deployed_at": "2026-01-02T12:00:00Z"})
    assert (await api.get(history)).json() == [rollback, newer, original]
    at = {"at": "2026-01-02T12:30:00+02:00", "limit": 1}
    assert (await api.get(history, params=at)).json() == [original]
    assert (await api.get(history, params={"limit": 1, "offset": 1})).json() == [newer]
    await api.patch(url, json={"git_repository": "team/other"})
    between = {"at": datetime.now(UTC).isoformat()}
    await api.patch(url, json={"git_repository": "team/billing"})
    assert (await api.get(history, params=between)).json() == []
    assert (await api.get(history, params=at)).json() == [original]
    assert (await api.patch(url, json={"git_repository": None})).json()["git_repository"] is None
    assert (await api.get(history, params={"at": datetime.now(UTC).isoformat()})).json() == []
    assert (await api.post(history, json=first)).status_code == 409
    assert (await api.delete(url)).status_code == 204
    assert (await api.get(history)).status_code == 404


async def test_registry_crud_and_filters(api):
    production = await create(api, SERVICES, PRODUCTION)
    url = f"{SERVICES}/{production['id']}"
    assert production["is_monitoring_enabled"] is production["auto_investigation"] is False
    assert (await api.post(SERVICES, json=PRODUCTION)).status_code == 409
    staging = await create(api, SERVICES, STAGING)
    assert (await api.patch(url, json={"environment": "staging"})).status_code == 409
    changes = {"is_monitoring_enabled": True, "auto_investigation": True, "description": "Billing"}
    updated = (await api.patch(url, json=changes)).json()
    assert changes.items() <= updated.items()
    assert (await api.get(url)).json() == updated
    filters = {"search": "PAY", "environment": "production", "is_monitoring_enabled": True}
    assert (await api.get(SERVICES, params=filters)).json() == [updated]
    assert (await api.get(SERVICES, params={"auto_investigation": False})).json() == [staging]
    assert (await api.get(SERVICES, params={"search": "_"})).json() == []
    assert (await api.get(SERVICES, params={"limit": 1, "offset": 1})).json() == [updated]
    assert (await api.delete(url)).status_code == 204
    assert (await api.get(url)).status_code == 404
    assert (await api.delete(url)).status_code == 404


async def test_invalid_settings(api, tmp_path):
    (tmp_path / "folder").mkdir()
    registered = await create(api, SERVICES, PRODUCTION)
    url = f"{SERVICES}/{registered['id']}"
    for changes in [
        {}, {"log_path": None}, {"log_path": "folder"}, {"log_path": "../app.jsonl"},
        {"environment": "test"}, {"name": " "}, {"auto_openrouter_model": "invalid"}, {"unknown": True}, {"auto_investigation": "yes"},
    ]:
        assert (await api.patch(url, json=changes)).status_code == 422
    assert (await api.get(url)).json() == registered
    assert (await api.get(SERVICES, params={"limit": 101})).status_code == 422


async def test_incident_binding_and_conflicts(api):
    prod = await create(api, SERVICES, PRODUCTION)
    body = {**INCIDENT, "service_name": "payments"}
    incident = await create(api, INCIDENTS, body)
    assert incident["service_id"] == prod["id"]
    url = f"{SERVICES}/{prod['id']}"
    for changes in [{"name": "new"}, {"environment": "development"}]:
        assert (await api.patch(url, json=changes)).status_code == 409
    assert (await api.delete(url)).status_code == 409
    stage = await create(api, SERVICES, STAGING)
    assert (await api.post(INCIDENTS, json=body)).status_code == 409
    assert (await api.post(INCIDENTS, json=INCIDENT)).status_code == 422
    invalid = {**INCIDENT, "service_id": str(uuid4())}
    assert (await api.post(INCIDENTS, json=invalid)).status_code == 404
    mismatch = {**INCIDENT, "service_name": "other", "service_id": stage["id"]}
    assert (await api.post(INCIDENTS, json=mismatch)).status_code == 409
    target = f"{INCIDENTS}/{incident['id']}"
    changed = (await api.patch(target, json={"service_id": stage["id"]})).json()
    assert changed["service_id"] == stage["id"]
    assert changed["service_name"] == "payments"
    assert (await api.delete(url)).status_code == 204


async def test_capture_and_worker_use_registered_path(api, tmp_path, session):
    await create(api, SERVICES, PRODUCTION)
    stage = await create(api, SERVICES, STAGING)
    incident = await create(api, INCIDENTS, {**INCIDENT, "service_id": stage["id"]})
    assert incident["service_name"] == "payments"
    write_log(tmp_path / "staging.jsonl", incident)
    url = await investigation(api, incident) + "/evidence"
    snapshot = EvidenceResponse.model_validate((await api.put(url)).json())
    assert snapshot.source_path == "staging.jsonl"
    assert snapshot.matched_count == 1
    updated = await api.patch(f"{SERVICES}/{stage['id']}", json={"log_path": "new.jsonl"})
    assert updated.status_code == 200
    assert EvidenceResponse.model_validate((await api.put(url)).json()) == snapshot
    write_log(tmp_path / "new.jsonl", incident)
    run = await investigation(api, incident)
    assert (await api.post(run + "/start")).status_code == 202
    sessions = async_sessionmaker(session.bind, join_transaction_mode="create_savepoint", expire_on_commit=False)
    await process_one(sessions, LogSourceClient(settings))
    assert (await api.get(run)).json()["status"] == "completed"
    evidence = (await api.get(run + "/evidence")).json()
    assert evidence["source_path"] == "new.jsonl"
    assert "new.jsonl" in evidence["lines"][0]["raw_line"]


@pytest.mark.parametrize("status", [200, 429])
@pytest.mark.parametrize("provider, model, base_url", [
    ("Ollama", "qwen2.5:7b", "http://local-model:11434/v1"),
    ("OpenAI-compatible", "Team/Model-7B", "https://gateway.invalid/team/v1"),
])
async def test_manual_run_is_independent_of_openrouter(
    api, tmp_path, worker_sessions, monkeypatch, status, provider, model, base_url,
):
    service = await create(api, SERVICES, PRODUCTION)
    incident = await create(api, INCIDENTS, {**INCIDENT, "service_id": service["id"]})
    write_log(tmp_path / service["log_path"], incident)
    run = await create(api, RUNS, {
        "incident_id": incident["id"], "model_provider": provider, "model_name": model,
    })
    url = f"{RUNS}/{run['id']}"
    assert (await api.post(url + "/start")).status_code == 202
    calls = []

    async def send(self, request):
        calls.append(request)
        if status != 200:
            return httpx.Response(status, json={"error": {"message": "private provider data"}})
        return httpx.Response(200, json={
            "id": "test", "object": "chat.completion", "created": 1720000000, "model": model,
            "choices": [{"index": 0, "finish_reason": "stop", "message": {
                "role": "assistant", "content": draft(1).model_dump_json(),
            }}],
            "usage": {"prompt_tokens": 25, "completion_tokens": 18, "total_tokens": 43},
        })

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    await process_one(
        worker_sessions, LogSourceClient(settings), ollama_base_url="http://local-model:11434/v1",
        openai_compatible=OpenAICompatibleAdapter("https://gateway.invalid/team/v1", SecretStr("dedicated")),
        openrouter_api_key=SecretStr("router-key"),
        max_cost=Decimal(0), max_daily_cost=Decimal(0), max_monthly_cost=Decimal(0),
        max_concurrent=0, max_input_bytes=1, max_output_tokens=1, local_fallback=True,
    )
    request, = calls
    assert str(request.url) == base_url + "/chat/completions"
    assert "router-key" not in str(request.headers.raw)
    assert (request.headers.get("authorization") == "Bearer dedicated") == (provider == "OpenAI-compatible")
    body = json.loads(request.content)
    assert body["model"] == model and "provider" not in body
    detail = (await api.get(url)).json()
    result = detail["result"]
    metrics = result["agent_metrics"]
    assert metrics["cost"] is None and metrics["accounted_cost"] is None
    assert metrics["max_cost"] is None and metrics["max_daily_cost"] is None and metrics["max_monthly_cost"] is None
    assert result["fallback_reason"] is None
    if status == 200:
        assert detail["status"] == "completed", detail["error_message"]
        assert result["report"]["analyzed_line_numbers"] == [1]
        assert metrics["steps"][0]["output_tokens"] == 18
        assert (await api.get(url + "/report")).status_code == 200
    else:
        assert detail["status"] == "failed"
        assert detail["error_message"] == f"{provider} request failed (HTTP 429)"


async def test_worker_honors_stored_provider_and_disable_switch(api, tmp_path, worker_sessions, monkeypatch):
    service = await create(api, SERVICES, PRODUCTION)
    incident = await create(api, INCIDENTS, {**INCIDENT, "service_id": service["id"]})
    write_log(tmp_path / service["log_path"], incident)
    async with worker_sessions.begin() as session:
        config = ProviderConfiguration(
            name="Team", provider_type="openai-compatible", base_url="https://team.invalid/v1",
            output_mode="prompted", is_default=True,
        )
        session.add(config)

    calls = []

    async def send(self, request):
        calls.append(request)
        return httpx.Response(200, json={
            "id": "test", "object": "chat.completion", "created": 1720000000, "model": "team-model",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {
                "role": "assistant", "content": draft(1).model_dump_json(),
            }}],
        })

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)

    async def investigate(master_key=None):
        run = await create(api, RUNS, {
            "incident_id": incident["id"], "model_provider": "openai-compatible", "model_name": "team-model",
        })
        url = f"{RUNS}/{run['id']}"
        assert (await api.post(url + "/start")).status_code == 202
        await process_one(
            worker_sessions, LogSourceClient(settings),
            provider_encryption_key=master_key,
            openai_compatible=OpenAICompatibleAdapter("https://old.invalid/v1", SecretStr("old-key")),
        )
        return (await api.get(url)).json()

    first = await investigate()
    assert first["status"] == "completed", first["error_message"]
    request, = calls
    assert str(request.url) == "https://team.invalid/v1/chat/completions"
    assert "authorization" not in request.headers and "response_format" not in json.loads(request.content)
    master_key = SecretStr(base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"))
    async with worker_sessions.begin() as session:
        keys = ProviderSecretService(ProviderRepository(session), master_key)
        await keys.set_api_key(config.id, SecretStr("stored-token"))
    missing = await investigate()
    assert missing["status"] == "failed" and "PROVIDER_ENCRYPTION_KEY" in missing["error_message"]
    assert len(calls) == 1
    authorized = await investigate(master_key)
    assert authorized["status"] == "completed", authorized["error_message"]
    assert calls[-1].headers["authorization"] == "Bearer stored-token"
    for private in ("stored-token", "old-key", master_key.get_secret_value()):
        assert private not in json.dumps([missing, authorized]) + calls[-1].content.decode()
    async with worker_sessions.begin() as session:
        stored = await session.get(ProviderConfiguration, config.id)
        stored.is_enabled = False
    disabled = await investigate(master_key)
    assert disabled["status"] == "failed" and "disabled" in disabled["error_message"]
    assert len(calls) == 2


async def test_unbound_incident_uses_legacy_mapping_or_unique_registration(api, tmp_path, monkeypatch):
    incident = await create(api, INCIDENTS, {**INCIDENT, "service_name": "payments"})
    assert incident["service_id"] is None
    await create(api, SERVICES, PRODUCTION)
    write_log(tmp_path / "legacy.jsonl", incident)
    write_log(tmp_path / "production.jsonl", incident)
    url = await investigation(api, incident) + "/evidence"
    assert (await api.put(url)).json()["source_path"] == "legacy.jsonl"
    monkeypatch.setattr(settings, "log_sources", {})
    url = await investigation(api, incident) + "/evidence"
    assert (await api.put(url)).json()["source_path"] == "production.jsonl"
    await create(api, SERVICES, STAGING)
    url = await investigation(api, incident) + "/evidence"
    assert (await api.put(url)).status_code == 409


async def test_monitoring_lifecycle(api, session, tmp_path):
    sessions = async_sessionmaker(session.bind, join_transaction_mode="create_savepoint", expire_on_commit=False)
    prod = await create(api, SERVICES, {**PRODUCTION, "is_monitoring_enabled": True})
    stage = await create(api, SERVICES, STAGING)
    url = f"{SERVICES}/{prod['id']}"
    status = url + "/monitoring"
    stage_status = f"{SERVICES}/{stage['id']}/monitoring"
    path = tmp_path / "production.jsonl"
    data = b'{"timestamp":"2026-01-01T10:00:00Z","level":"ERROR","service_name":"payments","message":"x"}\n'
    path.write_bytes(data)
    await poll_logs(sessions, tmp_path)
    initial = (await api.get(status)).json()
    assert initial["byte_offset"] == len(data) and initial["entries_read"] == 0
    assert initial["last_checked_at"] and initial["last_error"] is None
    assert (await api.get(stage_status)).json()["last_checked_at"] is None
    with path.open("ab") as log:
        log.write(b"bad\n" + data * 2)
    await poll_logs(sessions, tmp_path)
    await poll_logs(sessions, tmp_path)
    updated = (await api.get(status)).json()
    assert updated["entries_read"] == 2 and updated["invalid_lines"] == 1
    assert updated["byte_offset"] == path.stat().st_size
    assert (await api.patch(url, json={"description": "changed"})).status_code == 200
    assert (await api.get(status)).json() == updated
    assert (await api.patch(url, json={"log_path": "next.jsonl"})).status_code == 200
    assert (await api.get(status)).json()["last_checked_at"] is None
    await poll_logs(sessions, tmp_path)
    assert (await api.get(status)).json()["last_error"]
    (tmp_path / "next.jsonl").write_bytes(data)
    await poll_logs(sessions, tmp_path)
    recovered = (await api.get(status)).json()
    assert recovered["last_error"] is None and recovered["entries_read"] == 1
    assert (await api.patch(url, json={"is_monitoring_enabled": False})).status_code == 200
    await poll_logs(sessions, tmp_path)
    assert (await api.get(status)).json()["last_checked_at"] is None
    assert (await api.patch(url, json={"is_monitoring_enabled": True})).status_code == 200
    await poll_logs(sessions, tmp_path)
    assert (await api.get(status)).json()["entries_read"] == 0
    assert (await api.delete(url)).status_code == 204
    assert (await api.get(status)).status_code == 404
    async with session.begin():
        assert await session.get(LogCursor, prod["id"]) is None


async def test_poll_skips_locked_service_and_recovers_missing_file(auth_sessions, tmp_path):
    async with auth_sessions.begin() as session:
        connection = await session.connection()
        for model in (ProviderConfiguration, ModelProfile, Service, ServiceDeployment, LogCursor, DetectionRule, Detection,
                      Incident, IncidentStatusChange,
                      Investigation, Notification, NotificationRead):
            await connection.run_sync(model.__table__.create)
        prod = Service(**PRODUCTION, is_monitoring_enabled=True)
        stage = Service(**STAGING, is_monitoring_enabled=True)
        session.add_all([prod, stage])
    path = tmp_path / "production.jsonl"
    path.touch()
    await poll_logs(auth_sessions, tmp_path)
    path.write_bytes(b"bad record\n")
    (tmp_path / "staging.jsonl").write_bytes(b"invalid\n")
    async with auth_sessions.begin() as session:
        await session.get(Service, prod.id, with_for_update=True)
        await poll_logs(auth_sessions, tmp_path)
        assert (await session.get(LogCursor, prod.id)).byte_offset == 0
        recovered = await session.get(LogCursor, stage.id)
        assert recovered.last_error is None and recovered.invalid_lines == 1
    await poll_logs(auth_sessions, tmp_path)
    async with auth_sessions.begin() as session:
        assert (await session.get(LogCursor, prod.id)).invalid_lines == 1


async def test_manual_incident_lifecycle(api, user):
    incident = await create(api, INCIDENTS, {**INCIDENT, "service_name": "payments"})
    assert incident["source"] == "manual" and incident["group_id"] is None
    assert incident["status"] == "open" and incident["occurrence_count"] == 1
    assert incident["first_seen_at"] == incident["last_seen_at"] == incident["created_at"]
    url = f"{INCIDENTS}/{incident['id']}"
    history = url + "/status-history"
    status = url + "/status"
    assert (await api.get(history)).json() == []
    assert (await api.patch(url, json={"status": "resolved"})).status_code == 422
    for invalid in [{}, {"status": "closed"}, {"status": "open", "actor_id": str(uuid4())}]:
        assert (await api.patch(status, json=invalid)).status_code == 422
    missing = f"{INCIDENTS}/{uuid4()}"
    assert (await api.get(missing + "/status-history")).status_code == 404
    assert (await api.patch(missing + "/status", json={"status": "resolved"})).status_code == 404

    acknowledged = (await api.patch(status, json={"status": "acknowledged"})).json()
    assert acknowledged["acknowledged_at"] and not acknowledged["resolved_at"]
    assert (await api.patch(status, json={"status": "acknowledged"})).json() == acknowledged
    assert (await api.patch(status, json={"status": "open"})).status_code == 409
    resolved = (await api.patch(status, json={"status": "resolved"})).json()
    assert resolved["resolved_at"] and resolved["acknowledged_at"]
    assert (await api.patch(status, json={"status": "acknowledged"})).status_code == 409
    reopened = (await api.patch(status, json={"status": "open"})).json()
    assert reopened["status"] == "open" and not reopened["resolved_at"] and not reopened["acknowledged_at"]
    changes = (await api.get(history)).json()
    assert [item["to_status"] for item in changes] == ["open", "resolved", "acknowledged"]
    assert all(item["actor_id"] == str(user.id) for item in changes)
    assert (await api.get(history, params={"limit": 1, "offset": 1})).json() == [changes[1]]
    assert (await api.patch(status, json={"status": "resolved"})).status_code == 200
    assert (await api.delete(url)).status_code == 204


async def test_level_only_incident_and_evidence_use_log_time(api, tmp_path, session):
    sessions = async_sessionmaker(session.bind, join_transaction_mode="create_savepoint", expire_on_commit=False)
    prod = await create(api, SERVICES, {**PRODUCTION, "is_monitoring_enabled": True})
    await create(api, f"{SERVICES}/{prod['id']}/detection-rules", {
        "name": "Critical log", "level": "CRITICAL", "threshold": 1, "window_seconds": 10,
        "dedup_window_seconds": 900,
    })
    path = tmp_path / "production.jsonl"
    path.touch()
    await poll_logs(sessions, tmp_path)
    with path.open("a", encoding="utf-8") as log:
        for minute in ("00", "12"):
            log.write(json.dumps({
                "timestamp": f"2026-01-01T10:{minute}:00Z", "service_name": "payments",
                "level": "CRITICAL", "message": "database unavailable",
            }) + "\n")
    await poll_logs(sessions, tmp_path)
    item, = (await api.get(INCIDENTS)).json()
    assert item["description"] == "Critical log" and item["error_code"] is None
    assert item["occurrence_count"] == 2 and item["source"] == "automatic"
    assert (await api.get(RUNS)).json() == []
    run = await investigation(api, item)
    evidence = (await api.put(run + "/evidence")).json()
    assert evidence["matched_count"] == 1 and evidence["lines"][0]["line_number"] == 2
    assert (await api.delete(f"{INCIDENTS}/{item['id']}")).status_code == 409


@pytest.fixture
def worker_sessions(session):
    return async_sessionmaker(session.bind, join_transaction_mode="create_savepoint", expire_on_commit=False)


async def enable_automation(api, worker_sessions, tmp_path, **options):
    prod = await create(api, SERVICES, {
        **PRODUCTION, "is_monitoring_enabled": True, "auto_investigation": True, **options,
    })
    await create(api, f"{SERVICES}/{prod['id']}/detection-rules", {
        "name": "HTTP failure", "level": "ERROR", "threshold": 1,
        "window_seconds": 1, "dedup_window_seconds": 30,
    })
    path = tmp_path / prod["log_path"]
    path.write_bytes(b"bad historical record\n")
    await poll_logs(worker_sessions, tmp_path)
    return prod, path


def append_error(path, second):
    with path.open("ab") as log:
        log.write(json.dumps({
            "timestamp": f"2026-01-01T10:00:{second:02d}Z", "service_name": "payments",
            "level": "ERROR", "message": f"timeout at {second}",
        }).encode() + b"\n")


async def test_automatic_investigation_keeps_original_trigger_on_reopen(api, worker_sessions, tmp_path):
    prod, path = await enable_automation(api, worker_sessions, tmp_path)
    append_error(path, 0)
    await poll_logs(worker_sessions, tmp_path)
    incident, = (await api.get(INCIDENTS)).json()
    run, = (await api.get(RUNS)).json()
    assert run["incident_id"] == incident["id"] and run["source"] == "automatic"
    assert run["triggered_at"] == incident["last_seen_at"]
    assert run["model_provider"] == "local" and run["model_name"] == "log-errors"
    assert run["status"] == "pending" and run["queued_at"]
    url = f"{RUNS}/{run['id']}"
    assert (await api.post(url + "/start")).json() == run
    assert (await api.delete(url)).status_code == 409
    assert (await api.patch(url, json={"model_name": "other"})).status_code == 409
    override = {"occurred_at": "2026-01-01T10:00:05Z"}
    assert (await api.put(url + "/evidence", params=override)).status_code == 409

    status = f"{INCIDENTS}/{incident['id']}/status"
    assert (await api.patch(status, json={"status": "resolved"})).status_code == 200
    append_error(path, 5)
    await poll_logs(worker_sessions, tmp_path)
    reopened, = (await api.get(INCIDENTS)).json()
    assert reopened["status"] == "open" and reopened["occurrence_count"] == 2
    assert (await api.get(RUNS)).json() == [run]
    changes = {"log_path": "another.jsonl", "auto_investigation": False}
    assert (await api.patch(f"{SERVICES}/{prod['id']}", json=changes)).status_code == 200
    await process_one(worker_sessions, LogSourceClient(settings))
    detail = (await api.get(url)).json()
    assert detail["status"] == "completed" and detail["result"]["report"] is None
    assert detail["result"]["errors"] == [{"line_number": 2, "level": "ERROR", "message": "timeout at 0"}]
    notices = (await api.get(NOTICES)).json()
    assert [item["kind"] for item in notices] == [
        "investigation.completed", "incident.reopened", "incident.resolved", "incident.created",
    ]
    assert notices[0]["investigation_id"] == run["id"]
    assert all(item["incident_id"] == incident["id"] for item in notices)
    assert "timeout at 0" not in json.dumps(notices)
    path.unlink()
    evidence = (await api.get(url + "/evidence")).json()
    assert evidence["matched_count"] == 1 and evidence["lines"][0]["line_number"] == 2


async def test_automatic_and_manual_investigations_are_independent(api, worker_sessions, tmp_path):
    prod, path = await enable_automation(api, worker_sessions, tmp_path)
    await create(api, INCIDENTS, {**INCIDENT, "service_id": prod["id"]})
    assert (await api.get(RUNS)).json() == []
    for second in (0, 5, 40):
        append_error(path, second)
    await poll_logs(worker_sessions, tmp_path)
    automatic = (await api.get(RUNS, params={"source": "automatic"})).json()
    assert len(automatic) == len({run["incident_id"] for run in automatic}) == 2
    incident_id = automatic[0]["incident_id"]
    await investigation(api, {"id": incident_id})
    manual, = (await api.get(RUNS, params={"source": "manual"})).json()
    assert manual["triggered_at"] is None and manual["queued_at"] is None
    filters = {"source": "automatic", "incident_id": incident_id}
    assert (await api.get(RUNS, params=filters)).json() == [automatic[0]]
    assert (await api.get(RUNS, params={"source": "unknown"})).status_code == 422


async def test_automatic_investigation_after_rotation(api, worker_sessions, tmp_path):
    _, path = await enable_automation(api, worker_sessions, tmp_path)
    append_error(path, 0)
    await poll_logs(worker_sessions, tmp_path)
    path.write_bytes(b"replacement log header\n")
    append_error(path, 1)
    await process_one(worker_sessions, LogSourceClient(settings))
    run, = (await api.get(RUNS)).json()
    assert run["status"] == "failed" and "changed" in run["error_message"]
    await process_one(worker_sessions, LogSourceClient(settings))
    failed, created = (await api.get(NOTICES)).json()
    assert failed["kind"] == "investigation.failed" and failed["investigation_id"] == run["id"]
    assert created["kind"] == "incident.created" and run["error_message"] not in json.dumps(failed)
    assert (await api.get(f"{RUNS}/{run['id']}/evidence")).status_code == 404


async def test_automatic_investigation_large_file(api, worker_sessions, tmp_path):
    _, path = await enable_automation(api, worker_sessions, tmp_path)
    path.write_bytes(b"header\n" + b"x" * (11 * 1024 * 1024) + b"\n")
    append_error(path, 0)
    for _ in range(12):
        await poll_logs(worker_sessions, tmp_path)
    await process_one(worker_sessions, LogSourceClient(settings))
    run, = (await api.get(RUNS)).json()
    assert run["status"] == "completed"
    evidence = (await api.get(f"{RUNS}/{run['id']}/evidence")).json()
    assert evidence["lines"][0]["line_number"] == 3


@pytest.mark.parametrize("automatic", [False, True])
async def test_budget_fallback_report_notification_and_usage(api, worker_sessions, tmp_path, automatic):
    if automatic:
        _, path = await enable_automation(api, worker_sessions, tmp_path, auto_openrouter_model="vendor/model")
        append_error(path, 0)
        await poll_logs(worker_sessions, tmp_path)
    else:
        incident = await create(api, INCIDENTS, {**INCIDENT, "service_name": "payments"})
        write_log(tmp_path / "legacy.jsonl", incident)
        run = await create(api, RUNS, {
            "incident_id": incident["id"], "model_provider": "openrouter", "model_name": "vendor/model",
        })
        assert (await api.post(f"{RUNS}/{run['id']}/start")).status_code == 202
    await process_one(
        worker_sessions, LogSourceClient(settings), openrouter_api_key=SecretStr("test-key"),
        max_daily_cost=Decimal(0), root_cause_analysis_enabled=True, api_analysis_enabled=True,
    )
    run, = (await api.get(RUNS)).json()
    assert run["status"] == "completed" and run["error_message"] is None
    assert run["model_provider"] == "openrouter" and run["model_name"] == "vendor/model"
    url = f"{RUNS}/{run['id']}"
    result = (await api.get(url)).json()["result"]
    assert result["fallback_reason"] == "daily_budget" and result["errors"]
    assert result["agent_metrics"]["steps"][0]["http_attempts"] == 0
    assert result["agent_metrics"]["steps"][0]["blocked_cost_scope"] == "day"
    assert (await api.get(url + "/report", params={"format": "json"})).json() == result["final_report"]
    markdown = (await api.get(url + "/report")).text
    assert "Local analysis without AI" in markdown and "daily budget" in markdown
    assert "test-key" not in markdown and "legacy.jsonl" not in markdown
    notices = (await api.get(NOTICES)).json()
    event, = [item for item in notices if item["investigation_id"] == run["id"]]
    assert event["kind"] == "investigation.completed" and event["local_fallback"] is True
    assert any(item["kind"] == "budget.exhausted" for item in notices)
    totals = (await api.get(RUNS + "/usage", params={"period": "7d"})).json()["totals"]
    assert totals["local_fallbacks"] == 1 and totals["failed"] == totals["http_attempts"] == 0
    assert totals["reported_credits"] is None


async def test_automatic_investigation_pins_openrouter_model(api, worker_sessions, tmp_path, monkeypatch):
    prod, path = await enable_automation(api, worker_sessions, tmp_path, auto_openrouter_model="vendor/model")
    append_error(path, 0)
    await poll_logs(worker_sessions, tmp_path)
    service = await api.patch(f"{SERVICES}/{prod['id']}", json={"auto_openrouter_model": None})
    assert service.json()["auto_openrouter_model"] is None

    async def analyze(lines, model):
        assert model.model_name == "vendor/model" and model.provider == "OpenRouter"
        return ReportDraft(
            assessment="hypotheses", summary="Timeout observed",
            hypotheses=[{"explanation": "Possible timeout", "confidence": "low", "line_numbers": [2]}],
            next_steps=["Check upstream latency"],
        )

    monkeypatch.setattr("logwarden.workers.runner.analyze_logs", analyze)
    await process_one(worker_sessions, LogSourceClient(settings), openrouter_api_key=SecretStr("test-key"))
    run, = (await api.get(RUNS)).json()
    assert run["model_provider"] == "openrouter" and run["status"] == "completed"
    detail = (await api.get(f"{RUNS}/{run['id']}")).json()
    assert detail["result"]["report"]["analyzed_line_numbers"] == [2]
    url = f"{RUNS}/{run['id']}/report"
    markdown = await api.get(url)
    assert markdown.status_code == 200
    assert markdown.headers["content-type"] == "text/markdown; charset=utf-8"
    assert markdown.headers["content-disposition"] == f'attachment; filename="logwarden-{run["id"]}.md"'
    assert markdown.headers["cache-control"] == "no-store"
    assert "Possible timeout" in markdown.text and "`log:2`" in markdown.text
    assert "production.jsonl" not in markdown.text
    assert (await api.get(url, params={"format": "markdown"})).content == markdown.content
    exported = await api.get(url, params={"format": "json"})
    assert exported.status_code == 200
    assert exported.headers["content-type"] == "application/json"
    assert exported.headers["content-disposition"] == f'attachment; filename="logwarden-{run["id"]}.json"'
    assert exported.json() == detail["result"]["final_report"]
    assert (await api.get(url, params={"format": "html"})).status_code == 422
    assert (await api.get(f"{RUNS}/{uuid4()}/report")).status_code == 404


async def test_queue_failure_rolls_back_incident_and_cursor(api, worker_sessions, tmp_path, monkeypatch):
    prod, path = await enable_automation(api, worker_sessions, tmp_path)
    append_error(path, 0)
    queue = watcher.queue_automatic_investigations

    async def interrupt(session, *args):
        await queue(session, *args)
        await session.flush()
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(watcher, "queue_automatic_investigations", interrupt)
        async with worker_sessions() as session:
            with pytest.raises(RuntimeError, match="interrupted"):
                await watcher.poll_service(session, tmp_path, UUID(prod["id"]))
    assert (await api.get(INCIDENTS)).json() == (await api.get(RUNS)).json() == []
    assert (await api.get(NOTICES)).json() == []
    await poll_logs(worker_sessions, tmp_path)
    assert len((await api.get(INCIDENTS)).json()) == len((await api.get(RUNS)).json()) == 1


@pytest.mark.parametrize("role", ["engineer", "viewer"])
async def test_budget_notifications_are_private_to_admins(api, session, role):
    credentials = {"username": "recipient", "password": "ExamplePassword123!"}
    user = await create(api, "/api/v1/users", credentials)
    if user["role"] != role:
        changed = await api.patch(f"/api/v1/users/{user['id']}/role", json={"role": role})
        assert changed.status_code == 200 and changed.json()["role"] == role
    login = await api.post("/api/v1/auth/login", json=credentials)
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    async with session.begin():
        await notify_budget(session, "day", date(2027, 1, 1), Decimal("1"), Decimal("0.82"))
    item, = (await api.get(NOTICES)).json()
    assert item["incident_id"] is item["investigation_id"] is item["service_name"] is None
    assert item["kind"] == "budget.warning"
    assert item["budget"] == {
        "period": "day", "starts_on": "2027-01-01", "used": "0.82", "limit": "1", "requested": None,
    }
    count = NOTICES + "/unread-count"
    assert (await api.get(count)).json() == {"count": 1}
    assert (await api.get(count, headers=headers)).json() == {"count": 0}
    assert (await api.get(NOTICES, headers=headers)).json() == []
    ids = {"ids": [item["id"]]}
    assert (await api.put(NOTICES + "/read", headers=headers, json=ids)).status_code == 204
    async with session.begin():
        assert await session.get(NotificationRead, (UUID(item["id"]), UUID(user["id"]))) is None
    assert (await api.put(NOTICES + "/read", json=ids)).status_code == 204
    assert (await api.get(count)).json() == {"count": 0}


async def test_personal_notification_inbox(api, admin_headers):
    credentials = {"username": "recipient", "password": "ExamplePassword123!"}
    await create(api, "/api/v1/users", credentials)
    login = await api.post("/api/v1/auth/login", json=credentials)
    viewer = {"Authorization": f"Bearer {login.json()['access_token']}"}
    count = NOTICES + "/unread-count"
    mark = NOTICES + "/read"
    assert (await api.get(count)).json() == {"count": 0}
    incident = await create(api, INCIDENTS, {**INCIDENT, "service_name": "payments"})
    url = f"{INCIDENTS}/{incident['id']}"
    for _ in range(2):
        assert (await api.patch(url + "/status", json={"status": "acknowledged"})).status_code == 200
    response = await api.get(NOTICES, headers=viewer)
    assert response.headers["cache-control"] == "no-store"
    accepted, created = response.json()
    assert accepted["kind"] == "incident.acknowledged" and created["kind"] == "incident.created"
    assert created["service_name"] == "payments" and created["error_code"] == 500
    assert created["investigation_id"] is None and created["read_at"] is None
    assert set(created) == {
        "id", "kind", "created_at", "read_at", "incident_id", "investigation_id", "service_name", "error_code",
    }
    assert (await api.get(NOTICES, params={"limit": 1, "offset": 1})).json() == [created]
    ids = {"ids": [created["id"], created["id"], str(uuid4())]}
    assert (await api.put(mark, json=ids, headers=viewer)).status_code == 204
    read_at = (await api.get(NOTICES, headers=viewer)).json()[1]["read_at"]
    assert read_at
    assert (await api.put(mark, json=ids, headers=viewer)).status_code == 204
    assert (await api.get(NOTICES, headers=viewer)).json()[1]["read_at"] == read_at
    unread = await api.get(NOTICES, headers=viewer, params={"unread_only": True})
    assert unread.json() == [accepted]
    assert (await api.get(count, headers=viewer)).json() == {"count": 1}
    assert (await api.get(count, headers=admin_headers)).json() == {"count": 2}
    assert (await api.put(mark, json={"ids": [accepted["id"], created["id"]]})).status_code == 204
    assert (await api.get(count)).json() == {"count": 0}
    assert (await api.delete(url)).status_code == 204
    assert (await api.get(NOTICES, headers=viewer)).json() == []
    assert (await api.get(count, headers=viewer)).json() == {"count": 0}


async def test_notification_input_limits(api):
    for params in ({"limit": 101}, {"offset": -1}, {"user_id": str(uuid4())}):
        assert (await api.get(NOTICES, params=params)).status_code == 422
    for data in ({"ids": []}, {"ids": [str(uuid4())] * 101}, {"ids": [str(uuid4())], "user_id": str(uuid4())}):
        assert (await api.put(NOTICES + "/read", json=data)).status_code == 422


async def test_notifications_before_signup_are_hidden(api, user, session):
    await create(api, INCIDENTS, {**INCIDENT, "service_name": "payments"})
    event, = (await api.get(NOTICES)).json()
    async with session.begin():
        await session.execute(update(Notification).values(created_at=user.created_at - timedelta(seconds=1)))
    assert (await api.get(NOTICES)).json() == []
    assert (await api.get(NOTICES + "/unread-count")).json() == {"count": 0}
    assert (await api.put(NOTICES + "/read", json={"ids": [event["id"]]})).status_code == 204
    async with session.begin():
        assert await session.get(NotificationRead, (UUID(event["id"]), user.id)) is None


async def test_local_policy_keeps_existing_monitoring_offline(api, worker_sessions, tmp_path, monkeypatch):
    prod, path = await enable_automation(api, worker_sessions, tmp_path, auto_openrouter_model="vendor/model")
    monkeypatch.setattr(settings, "llm_local_only", True)
    service_url = f"{SERVICES}/{prod['id']}"
    assert (await api.patch(service_url, json={"auto_openrouter_model": "vendor/other"})).status_code == 409
    assert (await api.post(SERVICES, json={**PRODUCTION, "auto_openrouter_model": "vendor/model"})).status_code == 409
    append_error(path, 0)
    await poll_logs(worker_sessions, tmp_path, privacy=settings.provider_privacy)
    run, = (await api.get(RUNS)).json()
    assert run["model_provider"] == "local" and run["local_only"] and run["model_name"] == "log-errors"
    await process_one(worker_sessions, LogSourceClient(settings), max_concurrent=0)
    detail = (await api.get(f"{RUNS}/{run['id']}")).json()
    assert detail["status"] == "completed" and detail["result"]["errors"]
    assert detail["result"]["agent_metrics"] is None
    assert (await api.patch(service_url, json={"auto_openrouter_model": None})).status_code == 200


@pytest.fixture
async def automatic_profile(api):
    connection = await create(api, PROVIDERS, {
        "name": "Analysis", "provider_type": "ollama", "base_url": "http://127.0.0.1:11434",
    })
    return await create(api, PROFILES, {
        "name": "Analyst", "model_name": "qwen:7b", "provider_id": connection["id"],
        "temperature": 0.25, "max_output_tokens": 4096,
    })


async def test_monitoring_profile_switch_and_validation(api, automatic_profile):
    key = automatic_profile["id"]
    binding = {"auto_model_profile_id": key}
    legacy = {"auto_openrouter_model": "openrouter/free"}
    assert (await api.post(SERVICES, json={**PRODUCTION, **binding, **legacy})).status_code == 422
    service = await create(api, SERVICES, {**PRODUCTION, **legacy})
    url = f"{SERVICES}/{service['id']}"
    assert (await api.patch(url, json={"auto_model_profile_id": str(uuid4())})).status_code == 404
    assert (await api.patch(url, json={**legacy, **binding})).status_code == 422
    selected = (await api.patch(url, json=binding)).json()
    assert selected["auto_model_profile_id"] == key and selected["auto_openrouter_model"] is None
    assert (await api.delete(f"{PROFILES}/{key}")).status_code == 409
    updated = (await api.patch(url, json={"description": "changed"})).json()
    assert updated["auto_model_profile_id"] == key
    old = (await api.patch(url, json=legacy)).json()
    assert old["auto_model_profile_id"] is None and old["auto_openrouter_model"] == "openrouter/free"
    assert (await api.patch(url, json=binding)).status_code == 200
    local = (await api.patch(url, json={"auto_model_profile_id": None})).json()
    assert local["auto_model_profile_id"] is local["auto_openrouter_model"] is None
    assert (await api.delete(f"{PROFILES}/{key}")).status_code == 204


async def test_monitoring_profile_snapshot_per_incident(api, automatic_profile, worker_sessions, tmp_path, session):
    key = automatic_profile["id"]
    prod, path = await enable_automation(api, worker_sessions, tmp_path, auto_model_profile_id=key)
    assert prod["auto_model_profile_id"] == key
    append_error(path, 0)
    await poll_logs(worker_sessions, tmp_path)
    assert (await api.patch(f"{PROFILES}/{key}", json={"max_output_tokens": 512})).status_code == 200
    append_error(path, 40)
    await poll_logs(worker_sessions, tmp_path)
    async with session.begin():
        runs = list(await session.scalars(select(Investigation).order_by(Investigation.triggered_at)))
        assert [run.model_profile["max_output_tokens"] for run in runs] == [4096, 512]
        for run in runs:
            assert run.model_provider == "ollama" and run.model_name == "qwen:7b"
            assert str(run.model_profile_id) == key and run.model_profile["temperature"] == 0.25
            assert run.model_profile["provider_id"] == automatic_profile["provider_id"]


@pytest.mark.parametrize("disable_provider", [False, True])
async def test_disabled_profile_does_not_interrupt_detection(
    api, automatic_profile, worker_sessions, tmp_path, disable_provider,
):
    key = automatic_profile["id"]
    binding = {"auto_model_profile_id": key}
    prod, path = await enable_automation(api, worker_sessions, tmp_path, **binding)
    target = f"{PROVIDERS}/{automatic_profile['provider_id']}" if disable_provider else f"{PROFILES}/{key}"
    assert (await api.patch(target, json={"is_enabled": False})).status_code == 200
    assert (await api.post(SERVICES, json={**STAGING, **binding})).status_code == 409
    append_error(path, 0)
    await poll_logs(worker_sessions, tmp_path)
    await process_one(worker_sessions, LogSourceClient(settings))
    run, = (await api.get(RUNS)).json()
    assert run["status"] == "failed" and run["model_profile_id"] == key
    assert "no longer available" in run["error_message"]
    assert (await api.get(f"{SERVICES}/{prod['id']}/monitoring")).json()["entries_read"] == 1


async def test_profile_changed_after_binding_cannot_bypass_local_only(
    api, automatic_profile, monkeypatch, worker_sessions, tmp_path,
):
    monkeypatch.setattr(settings, "llm_local_only", True)
    prod, path = await enable_automation(api, worker_sessions, tmp_path, auto_model_profile_id=automatic_profile["id"])
    append_error(path, 0)
    await poll_logs(worker_sessions, tmp_path, privacy=settings.provider_privacy)
    run, = (await api.get(RUNS)).json()
    assert run["model_provider"] == "ollama" and run["local_only"]
    connection = await create(api, PROVIDERS, {"name": "Moved", "provider_type": "openrouter"})
    update = await api.patch(f"{PROFILES}/{prod['auto_model_profile_id']}", json={
        "provider_id": connection["id"], "model_name": "openrouter/free",
    })
    assert update.status_code == 200
    append_error(path, 40)
    await poll_logs(worker_sessions, tmp_path, privacy=settings.provider_privacy)
    latest, _ = (await api.get(RUNS)).json()
    assert latest["model_provider"] == "local" and latest["local_only"]
    assert latest["model_profile_id"] is None


async def test_monitoring_profile_respects_local_only(api, automatic_profile, monkeypatch):
    connection = await create(api, PROVIDERS, {"name": "Cloud", "provider_type": "openrouter"})
    remote = await create(api, PROFILES, {
        "name": "External", "provider_id": connection["id"], "model_name": "openrouter/free",
    })
    monkeypatch.setattr(settings, "llm_local_only", True)
    prod = await create(api, SERVICES, {**PRODUCTION, "auto_model_profile_id": automatic_profile["id"]})
    response = await api.patch(f"{SERVICES}/{prod['id']}", json={"auto_model_profile_id": remote["id"]})
    assert response.status_code == 409
