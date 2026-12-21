import base64
import json
import logging
import os
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import async_sessionmaker

from logwarden.db.database import settings
from logwarden.db.dependencies import get_session
from logwarden.main import app
from logwarden.providers.models import ProviderConfiguration
from logwarden.workers.providers import resolve_provider

pytestmark = pytest.mark.anyio
BASE = "/api/v1/providers"
CLOUD = {"name": "Cloud", "provider_type": "openrouter"}
GATEWAY = {"name": "Gateway", "provider_type": "openai-compatible", "base_url": "https://gateway.invalid"}
KEY = "provider-test-credential"


@pytest.fixture
async def api(client, admin_headers, session, monkeypatch):
    async with session.begin():
        connection = await session.connection()
        await connection.run_sync(ProviderConfiguration.__table__.create)

    sessions = async_sessionmaker(session.bind, join_transaction_mode="create_savepoint", expire_on_commit=False)

    async def request_session():
        async with sessions() as scoped:
            yield scoped

    master_key = SecretStr(base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"))
    monkeypatch.setattr(settings, "provider_encryption_key", master_key)
    monkeypatch.setitem(app.dependency_overrides, get_session, request_session)
    client.headers.update(admin_headers)
    return client


async def create(api, body):
    response = await api.post(BASE, json=body)
    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    assert KEY not in response.text
    return BASE + "/" + response.json()["id"]


async def gateway(session):
    return await resolve_provider(
        session, "openai-compatible", provider_encryption_key=settings.provider_encryption_key,
        openrouter_api_key=None, ollama_base_url="http://localhost:11434", openai_compatible=None,
    )


async def test_manage_provider_and_rotate_credentials(api, session, user, caplog):
    caplog.set_level(logging.INFO, logger="uvicorn.error.logwarden.auth")
    path = await create(api, {**GATEWAY, "api_key": KEY, "is_default": True})
    response = await api.get(path)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    result = response.json()
    assert result["base_url"] == "https://gateway.invalid/v1"
    assert result["output_mode"] == "native" and result["has_api_key"]
    assert not {"api_key", "encrypted_api_key"} & result.keys()
    assert KEY not in response.text

    renamed = await api.patch(path, json={"name": " Renamed ", "output_mode": "tool"})
    assert renamed.status_code == 200 and renamed.json()["name"] == "Renamed"
    assert (await gateway(session)).api_key == SecretStr(KEY)

    endpoint = {"base_url": "https://other.invalid/v1"}
    assert (await api.patch(path, json=endpoint)).status_code == 409
    assert (await gateway(session)).api_key == SecretStr(KEY)
    rotated = await api.patch(path, json={**endpoint, "api_key": KEY + "-new"})
    assert rotated.status_code == 200 and KEY not in rotated.text
    adapter = await gateway(session)
    assert adapter.base_url == endpoint["base_url"] and adapter.api_key == SecretStr(KEY + "-new")

    listing = await api.get(BASE)
    assert listing.json() == [rotated.json()] and KEY not in listing.text
    cleared = await api.patch(path, json={"api_key": None})
    assert cleared.status_code == 200 and not cleared.json()["has_api_key"]
    assert (await gateway(session)).api_key is None
    deleted = await api.delete(path)
    assert deleted.status_code == 204 and not deleted.content
    assert deleted.headers["cache-control"] == "no-store"
    assert (await api.get(path)).status_code == 404
    assert (await api.patch(path, json={"name": "Unknown"})).status_code == 404
    assert (await api.delete(path)).status_code == 404
    assert KEY not in caplog.text
    events = [json.loads(record.message) for record in caplog.records if record.name == "uvicorn.error.logwarden.auth"]
    changes = [event for event in events if event["event"].startswith("provider.")]
    assert [event["event"] for event in changes] == ["provider.created"] + ["provider.updated"] * 3 + ["provider.deleted"]
    assert all(event["provider_id"] == result["id"] and event["user_id"] == str(user.id) for event in changes)


async def test_switch_default_is_atomic_and_scoped_by_type(api, session):
    cloud = await create(api, {**CLOUD, "is_default": True})
    first = await create(api, {**GATEWAY, "is_default": True})
    second = await create(api, {**GATEWAY, "name": "Second", "api_key": KEY})
    assert (await api.post(BASE, json={**GATEWAY, "name": "Third", "is_default": True})).status_code == 409
    assert (await api.post(BASE, json={**CLOUD, "name": " cloud "})).status_code == 409
    for changes, expected in [({"name": "Gateway"}, 409), ({"api_key": "  "}, 422)]:
        response = await api.patch(second, json={"is_default": True, **changes})
        assert response.status_code == expected
        assert (await api.get(first)).json()["is_default"]
        assert not (await api.get(second)).json()["is_default"]
    assert (await api.patch(second, json={"is_default": True})).status_code == 200
    assert not (await api.get(first)).json()["is_default"]
    assert (await api.get(cloud)).json()["is_default"]
    assert (await gateway(session)).api_key == SecretStr(KEY)


async def test_filter_page_and_change_provider_type(api):
    await create(api, CLOUD)
    path = await create(api, {**GATEWAY, "is_enabled": False})
    await create(api, {**CLOUD, "name": "Remote"})
    response = await api.get(BASE, params={"provider_type": "openrouter", "limit": 1, "offset": 1})
    assert [row["name"] for row in response.json()] == ["Remote"]
    disabled = await api.get(BASE, params={"is_enabled": False})
    assert [row["name"] for row in disabled.json()] == ["Gateway"]
    assert (await api.get(BASE, params={"limit": 101})).status_code == 422
    assert (await api.patch(path, json={"provider_type": "ollama"})).status_code == 422
    updated = (await api.patch(path, json={"provider_type": "openrouter"})).json()
    assert updated["base_url"] is None and updated["output_mode"] is None


async def test_provider_validation_does_not_echo_input(api):
    path = await create(api, CLOUD)
    for payload in [
        {}, {"name": None}, {"is_enabled": None}, {"is_default": 1}, {"name": "a\x00b"},
        {"api_key": {"value": KEY}}, {"unknown": KEY}, {"base_url": "https://host.invalid/?key=" + KEY},
        {"provider_type": "ollama", "api_key": KEY}, {"api_key": "a\n" + KEY},
    ]:
        response = await api.patch(path, json=payload)
        assert response.status_code == 422 and response.json() == {"detail": "Invalid provider request"}
        assert response.headers["cache-control"] == "no-store"
    response = await api.post(BASE, json={"api_key": KEY})
    assert response.status_code == 422 and KEY not in response.text
    assert (await api.get(path)).json()["has_api_key"] is False


async def test_missing_master_key_rolls_back_creation_and_changes(api, monkeypatch):
    monkeypatch.setattr(settings, "provider_encryption_key", None)
    failed = await api.post(BASE, json={**CLOUD, "api_key": KEY})
    assert failed.status_code == 503 and KEY not in failed.text
    path = await create(api, CLOUD)
    failed = await api.patch(path, json={"api_key": KEY, "name": "Updated"})
    assert failed.status_code == 503 and KEY not in failed.text
    assert (await api.get(path)).json()["name"] == "Cloud"


@pytest.fixture
def provider_requests(monkeypatch):
    calls = []

    async def send(self, request):
        calls.append(request)
        if request.url.host == "openrouter.ai":
            return httpx.Response(200, json={"data": {"label": KEY, "usage": 123.45}})
        return httpx.Response(200, json={"data": []})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    monkeypatch.setattr(settings, "openrouter_api_key", None)
    monkeypatch.setattr(settings, "openai_compatible_base_url", None)
    monkeypatch.setattr(settings, "openai_compatible_api_key", None)
    return calls


@pytest.mark.parametrize("body, url, key", [
    (CLOUD, "https://openrouter.ai/api/v1/key", KEY),
    ({**GATEWAY, "base_url": "https://gateway.invalid/team/v1/"}, "https://gateway.invalid/team/v1/models", KEY),
    ({"name": "Local", "provider_type": "ollama", "base_url": "http://gpu:11434"}, "http://gpu:11434/v1/models", None),
])
async def test_probe_saved_connection(api, provider_requests, body, url, key, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="uvicorn.error.logwarden.auth")
    monkeypatch.setattr(settings, "openrouter_api_key", SecretStr("other-key"))
    path = await create(api, {**body, "api_key": key})
    before = (await api.get(path)).json()
    response = await api.post(path + "/test")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    result = response.json()
    assert set(result) == {"status", "latency_ms"}
    assert result["status"] == "ok" and result["latency_ms"] >= 0
    assert (await api.get(path)).json() == before
    request, = provider_requests
    assert request.method == "GET" and str(request.url) == url and request.content == b""
    assert request.headers.get_list("authorization") == ([f"Bearer {key}"] if key else [])
    assert KEY not in response.text + caplog.text
    assert "provider.tested" in caplog.text


async def test_probe_environment_keys_are_scoped_to_the_configured_endpoint(api, provider_requests, monkeypatch):
    monkeypatch.setattr(settings, "openai_compatible_base_url", "https://gateway.invalid/v1")
    monkeypatch.setattr(settings, "openai_compatible_api_key", SecretStr("env-compatible"))
    monkeypatch.setattr(settings, "openrouter_api_key", SecretStr("env-router"))
    for body, expected in [
        (CLOUD, "Bearer env-router"), (GATEWAY, "Bearer env-compatible"),
        ({**GATEWAY, "name": "Other", "base_url": "https://gateway.invalid/other/v1"}, None),
    ]:
        path = await create(api, body)
        assert (await api.post(path + "/test")).json()["status"] == "ok"
        request, = provider_requests
        assert request.headers.get("authorization") == expected
        provider_requests.clear()


async def test_provider_rejection_returns_only_diagnostics(api, monkeypatch):
    async def reject(self, request):
        return httpx.Response(401, json={"error": KEY})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", reject)
    path = await create(api, {**CLOUD, "api_key": KEY})
    response = await api.post(path + "/test")
    assert response.status_code == 200 and response.json()["status"] == "invalid_key"
    assert KEY not in response.text


async def test_probe_skips_network_on_local_failures(api, provider_requests, monkeypatch):
    assert (await api.post(f"{BASE}/{uuid4()}/test")).status_code == 404
    path = await create(api, CLOUD)
    assert (await api.post(path + "/test")).json() == {"status": "missing_key", "latency_ms": None}
    assert (await api.patch(path, json={"api_key": KEY})).status_code == 200
    monkeypatch.setattr(settings, "openrouter_api_key", SecretStr("must-not-fall-back"))
    monkeypatch.setattr(settings, "provider_encryption_key", SecretStr(base64.urlsafe_b64encode(os.urandom(32)).decode()))
    failed = await api.post(path + "/test")
    assert failed.status_code == 503 and KEY not in failed.text
    assert (await api.patch(path, json={"is_enabled": False})).status_code == 200
    assert (await api.post(path + "/test")).json() == {"status": "disabled", "latency_ms": None}
    assert not provider_requests


@pytest.mark.parametrize("body, url, key", [
    (CLOUD, "https://openrouter.ai/api/v1/models/user", KEY),
    ({**GATEWAY, "base_url": "https://gateway.invalid/team/v1/"}, "https://gateway.invalid/team/v1/models", KEY),
    ({"name": "Local", "provider_type": "ollama", "base_url": "http://gpu:11434"}, "http://gpu:11434/v1/models", None),
])
async def test_list_models_uses_selected_connection(api, monkeypatch, caplog, body, url, key):
    calls = []

    async def send(self, request):
        calls.append(request)
        return httpx.Response(200, json={"data": [{"id": "test/model", "metadata": KEY}]})

    caplog.set_level(logging.INFO, logger="uvicorn.error.logwarden.auth")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    monkeypatch.setattr(settings, "openrouter_api_key", SecretStr("other-key"))
    await create(api, {**body, "name": "Default", "is_default": True, "api_key": "default-key"})
    path = await create(api, {**body, "api_key": key})
    before = (await api.get(path)).json()
    response = await api.get(path + "/models")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    result = response.json()
    assert result["status"] == "ok" and result["latency_ms"] >= 0
    assert result["models"] == [{"id": "test/model", "name": "test/model", "context_length": None}]
    assert (await api.get(path)).json() == before
    request, = calls
    assert request.method == "GET" and str(request.url) == url and request.content == b""
    assert request.headers.get_list("authorization") == ([f"Bearer {key}"] if key else [])
    assert KEY not in response.text + caplog.text
    assert "provider.models.listed" in caplog.text


async def test_catalog_does_not_contact_provider_for_unusable_settings(api, provider_requests, monkeypatch):
    assert (await api.get(f"{BASE}/{uuid4()}/models")).status_code == 404
    path = await create(api, CLOUD)
    missing = await api.get(path + "/models")
    assert missing.json() == {"status": "missing_key", "latency_ms": None, "models": []}
    assert (await api.patch(path, json={"api_key": KEY})).status_code == 200
    monkeypatch.setattr(settings, "provider_encryption_key", None)
    failed = await api.get(path + "/models")
    assert failed.status_code == 503 and KEY not in failed.text
    assert (await api.patch(path, json={"is_enabled": False})).status_code == 200
    disabled = await api.get(path + "/models")
    assert disabled.json() == {"status": "disabled", "latency_ms": None, "models": []}
    assert not provider_requests


async def test_openapi_response_excludes_credentials(client):
    schemas = (await client.get("/openapi.json")).json()["components"]["schemas"]
    fields = schemas["ProviderResponse"]["properties"]
    assert "has_api_key" in fields and not {"api_key", "encrypted_api_key"} & fields.keys()
    for name in ("ProviderCreate", "ProviderUpdate"):
        assert "api_key" in schemas[name]["properties"]


async def test_provider_limits_are_optional_and_reset_independently(api):
    limits = {
        "max_http_attempts_per_run": 3, "max_output_tokens_per_run": 512,
        "max_input_bytes_per_run": 8192, "max_cost_per_run": "0.025",
    }
    path = await create(api, {**CLOUD, **limits})
    changed = await api.patch(path, json={"max_http_attempts_per_run": None, "max_cost_per_run": 0})
    assert changed.status_code == 200
    assert changed.json()["max_http_attempts_per_run"] is None
    assert changed.json()["max_output_tokens_per_run"] == 512
    assert changed.json()["max_input_bytes_per_run"] == 8192
    assert float(changed.json()["max_cost_per_run"]) == 0
    assert (await api.patch(path, json={"max_input_bytes_per_run": 0})).status_code == 422
    assert (await api.patch(path, json={"max_http_attempts_per_run": True})).status_code == 422
    assert (await api.patch(path, json={"max_cost_per_run": -1})).status_code == 422
    assert (await api.patch(path, json=GATEWAY)).status_code == 422
    assert (await api.patch(path, json={**GATEWAY, "max_cost_per_run": None})).status_code == 200
    assert (await api.patch(path, json={"max_cost_per_run": "1"})).status_code == 422


async def test_local_policy_blocks_remote_probes_and_catalog_before_accessing_keys(api, provider_requests, monkeypatch):
    paths = [await create(api, {**body, "api_key": KEY}) for body in (CLOUD, GATEWAY)]
    local = await create(api, {
        "name": "Local", "provider_type": "ollama", "base_url": "http://localhost:11434",
    })
    monkeypatch.setattr(settings, "llm_local_only", True)
    monkeypatch.setattr(settings, "provider_encryption_key", None)
    for path in paths:
        assert (await api.get(path)).status_code == 200
        for response in (await api.get(path + "/models"), await api.post(path + "/test")):
            assert response.status_code == 409 and "local-only" in response.json()["detail"]
            assert KEY not in response.text and "gateway.invalid" not in response.text
    assert not provider_requests
    assert (await api.post(local + "/test")).status_code == 200
    assert (await api.get(local + "/models")).status_code == 200
    assert [r.url.host for r in provider_requests] == ["127.0.0.1", "127.0.0.1"]
