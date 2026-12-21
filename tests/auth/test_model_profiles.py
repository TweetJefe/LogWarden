import base64
import json
import os
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import async_sessionmaker

from logwarden.db.database import settings
from logwarden.db.dependencies import get_session
from logwarden.evidence.models import Evidence
from logwarden.incidents.models import Incident, IncidentStatusChange
from logwarden.integrations.log_source import LogSourceClient
from logwarden.investigations.models import Investigation
from logwarden.main import app
from logwarden.model_profiles.models import ModelProfile
from logwarden.notifications.models import Notification
from logwarden.providers.models import ProviderConfiguration
from logwarden.services.models import Service
from logwarden.workers.runner import process_one
from tests.support.reports import draft

pytestmark = pytest.mark.anyio
RUNS = "/api/v1/investigations"
PROFILES = "/api/v1/model-profiles"
PROVIDERS = "/api/v1/providers"


@pytest.fixture
def worker_sessions(session):
    return async_sessionmaker(session.bind, join_transaction_mode="create_savepoint", expire_on_commit=False)


@pytest.fixture
async def api(client, admin_headers, session, worker_sessions, monkeypatch, tmp_path):
    async with session.begin():
        connection = await session.connection()
        for model in (
            ProviderConfiguration, ModelProfile, Service, Incident, IncidentStatusChange, Investigation,
            Evidence, Notification,
        ):
            await connection.run_sync(model.__table__.create)
    monkeypatch.setattr(settings, "log_source_root", tmp_path)

    async def request_session():
        async with worker_sessions() as scoped:
            yield scoped

    monkeypatch.setitem(app.dependency_overrides, get_session, request_session)
    client.headers.update(admin_headers)
    return client


@pytest.fixture
async def profile(api):
    provider = await api.post(PROVIDERS, json={
        "name": "Private connection", "provider_type": "ollama", "base_url": "http://internal:11434",
    })
    assert provider.status_code == 201
    return {"name": "Support", "provider_id": provider.json()["id"], "model_name": "qwen:7b"}


async def test_profile_crud_and_provider_reference(api, profile):
    created = await api.post(PROFILES, json={**profile, "temperature": 0, "max_output_tokens": 400})
    assert created.status_code == 201 and created.headers["cache-control"] == "no-store"
    body = created.json()
    assert body["provider_type"] == "ollama" and body["provider_enabled"] and body["is_enabled"]
    assert "internal" not in created.text and "api_key" not in created.text
    path = f"{PROFILES}/{body['id']}"
    provider_url = f"{PROVIDERS}/{profile['provider_id']}"
    assert (await api.delete(provider_url)).status_code == 409
    assert (await api.get(path)).json() == body
    assert (await api.post(PROFILES, json={**profile, "name": "  SUPPORT "})).status_code == 409
    assert (await api.patch(path, json={"provider_id": str(uuid4())})).status_code == 404
    assert (await api.patch(path, json={"model_name": "remote:cloud"})).status_code == 409
    assert (await api.get(path)).json() == body
    other = await api.post(PROVIDERS, json={"name": "Cloud", "provider_type": "openrouter"})
    changes = {"provider_id": other.json()["id"], "temperature": None, "max_output_tokens": None, "name": "New"}
    updated = await api.patch(path, json=changes)
    assert updated.status_code == 200 and changes.items() <= updated.json().items()
    assert updated.json()["provider_type"] == "openrouter"
    assert (await api.delete(provider_url)).status_code == 204
    assert (await api.delete(path)).status_code == 204
    assert (await api.get(path)).status_code == 404
    assert (await api.delete(path)).status_code == 404


async def test_filter_profiles_and_reject_invalid_settings(api, profile):
    assert (await api.post(PROFILES, json={**profile, "provider_id": str(uuid4())})).status_code == 404
    created = (await api.post(PROFILES, json=profile)).json()
    path = f"{PROFILES}/{created['id']}"
    for changes in [
        {}, {"name": None}, {"provider_id": None}, {"model_name": " "}, {"temperature": -1},
        {"temperature": 2.1}, {"temperature": True}, {"max_output_tokens": 0}, {"max_output_tokens": True},
        {"model_name": "https://wrong.invalid"}, {"name": "a\x00b"}, {"api_key": "do-not-echo"},
    ]:
        response = await api.patch(path, json=changes)
        assert response.status_code == 422 and "do-not-echo" not in response.text, changes
    assert (await api.get(path)).json() == created
    assert (await api.post(PROFILES, json={**profile, "name": "Backup", "is_enabled": False})).status_code == 201
    assert (await api.get(PROFILES, params={"is_enabled": True})).json() == [created]
    assert (await api.get(PROFILES, params={"offset": 1, "limit": 1})).json() == [created]
    assert (await api.get(PROFILES, params={"provider_id": str(uuid4())})).json() == []
    assert (await api.get(PROFILES, params={"limit": 101})).status_code == 422


async def create(api, path, body):
    response = await api.post(path, json=body)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
async def profiled_run(api, tmp_path, monkeypatch):
    master = SecretStr(base64.urlsafe_b64encode(os.urandom(32)).decode())
    monkeypatch.setattr(settings, "provider_encryption_key", master)
    service = await create(api, "/api/v1/services", {
        "name": "payments", "environment": "production", "log_path": "app.jsonl",
    })
    incident = await create(api, "/api/v1/incidents", {
        "description": "Timeout", "error_code": 500, "service_id": service["id"],
    })
    (tmp_path / service["log_path"]).write_text(json.dumps({
        "timestamp": incident["created_at"], "service_name": "payments", "level": "ERROR", "message": "Timeout",
    }), encoding="utf-8")
    await create(api, PROVIDERS, {
        "name": "Default", "provider_type": "openai-compatible",
        "base_url": "https://default.invalid/v1", "is_default": True,
    })
    provider = await create(api, PROVIDERS, {
        "name": "Pinned", "provider_type": "openai-compatible", "api_key": "test-profile-key",
        "base_url": "https://team.invalid/v1", "output_mode": "prompted",
    })
    profile = await create(api, PROFILES, {
        "name": "Triage", "provider_id": provider["id"], "model_name": "team-model",
        "temperature": 0.25, "max_output_tokens": 400,
    })
    payload = {"incident_id": incident["id"], "model_profile_id": profile["id"]}
    return payload, f"{PROFILES}/{profile['id']}", f"{PROVIDERS}/{provider['id']}"


async def test_worker_applies_snapshot_and_current_key(api, profiled_run, worker_sessions, monkeypatch):
    payload, profile_url, provider_url = profiled_run
    run = await create(api, RUNS, payload)
    assert run["model_name"] == "team-model" and run["model_provider"] == "openai-compatible"
    assert run["model_profile_id"] == payload["model_profile_id"]
    url = f"{RUNS}/{run['id']}"
    assert (await api.post(url + "/start")).status_code == 202
    changes = {"model_name": "next-model", "temperature": 0.9, "max_output_tokens": 700}
    assert (await api.patch(profile_url, json=changes)).status_code == 200
    assert (await api.patch(provider_url, json={"api_key": "rotated-key"})).status_code == 200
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
    await process_one(worker_sessions, LogSourceClient(settings), provider_encryption_key=settings.provider_encryption_key)
    request, = calls
    assert str(request.url) == "https://team.invalid/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer rotated-key"
    body = json.loads(request.content)
    assert body["model"] == "team-model" and body["temperature"] == 0.25
    assert body.get("max_completion_tokens", body.get("max_tokens")) == 400
    detail = await api.get(url)
    assert detail.json()["status"] == "completed"
    assert "team.invalid" not in detail.text and "rotated-key" not in detail.text
    async with worker_sessions.begin() as session:
        entity = await session.get(Investigation, UUID(run["id"]))
        assert "test-profile-key" not in json.dumps(entity.model_profile)


async def test_switch_profile_and_reject_ambiguous_runs(api, profiled_run):
    payload, profile_url, provider_url = profiled_run
    manual = {"model_provider": "local", "model_name": "log-errors"}
    assert (await api.post(RUNS, json={**payload, **manual})).status_code == 422
    assert (await api.post(RUNS, json={**payload, "model_profile_id": str(uuid4())})).status_code == 404
    run = await create(api, RUNS, payload)
    url = f"{RUNS}/{run['id']}"
    assert (await api.patch(url, json={"model_name": "another"})).status_code == 409
    manual_run = (await api.patch(url, json=manual)).json()
    assert manual_run["model_profile_id"] is None and manual_run["model_name"] == "log-errors"
    selected = await api.patch(url, json={"model_profile_id": payload["model_profile_id"]})
    assert selected.json()["model_name"] == "team-model"
    assert (await api.patch(profile_url, json={"is_enabled": False})).status_code == 200
    assert (await api.post(RUNS, json=payload)).status_code == 409
    assert (await api.post(url + "/start")).status_code == 409
    assert (await api.patch(profile_url, json={"is_enabled": True})).status_code == 200
    assert (await api.patch(provider_url, json={"is_enabled": False})).status_code == 200
    assert (await api.post(url + "/start")).status_code == 409


@pytest.mark.parametrize("change", ["endpoint", "delete", "disable"])
async def test_profile_never_falls_back_to_another_connection(
    api, profiled_run, worker_sessions, monkeypatch, change,
):
    payload, profile_url, provider_url = profiled_run
    run = await create(api, RUNS, payload)
    url = f"{RUNS}/{run['id']}"
    assert (await api.post(url + "/start")).status_code == 202
    if change == "endpoint":
        changes = {"api_key": None, "base_url": "https://changed.invalid/v1"}
        assert (await api.patch(provider_url, json=changes)).status_code == 200
    elif change == "delete":
        assert (await api.delete(profile_url)).status_code == 204
        assert (await api.delete(provider_url)).status_code == 204
    else:
        assert (await api.patch(profile_url, json={"is_enabled": False})).status_code == 200

    async def unexpected(self, request):
        pytest.fail("A stale profile must not send evidence")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unexpected)
    await process_one(worker_sessions, LogSourceClient(settings), provider_encryption_key=settings.provider_encryption_key)
    detail = (await api.get(url)).json()
    assert detail["status"] == "failed"
    assert detail["error_message"] == "Model profile or provider is no longer available"
