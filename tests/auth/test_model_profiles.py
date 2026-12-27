import base64
import json
import os
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import async_sessionmaker

from logwarden.db.database import settings
from logwarden.db.dependencies import get_session
from logwarden.evidence.items import GitEvidence
from logwarden.evidence.models import Evidence
from logwarden.evidence.schemas import GitSnapshot
from logwarden.incidents.models import Incident, IncidentStatusChange
from logwarden.integrations.log_source import LogSourceClient
from logwarden.investigations.models import Investigation
from logwarden.main import app
from logwarden.model_profiles.models import ModelProfile
from logwarden.notifications.models import Notification
from logwarden.providers.models import ProviderConfiguration
from logwarden.services.models import Service
from logwarden.workers.runner import process_one
from tests.agents.provider import responded
from tests.support.reports import SHA, draft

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


async def test_free_fallbacks_validate_merged_profile_and_preserve_order(api, profile):
    alternatives = ["vendor/b:free", "vendor/a:free", "openrouter/free"]
    data = {**profile, "model_name": "vendor/main:free", "free_fallback_models": alternatives}
    assert (await api.post(PROFILES, json=data)).status_code == 409
    provider = await api.post(PROVIDERS, json={"name": "Router", "provider_type": "openrouter"})
    data["provider_id"] = provider.json()["id"]
    created = await api.post(PROFILES, json=data)
    assert created.status_code == 201 and created.json()["free_fallback_models"] == alternatives
    path = f"{PROFILES}/{created.json()['id']}"
    assert "free_fallback_models" not in (await api.get(path)).json()
    api.headers["X-LogWarden-Profile-Timeout"] = "true"
    for invalid in (None, ["vendor/paid"], ["vendor/paid,other/model:free"], alternatives * 2, ["openrouter/free"] * 2):
        assert (await api.patch(path, json={"free_fallback_models": invalid})).status_code == 422
    for changes in ({"model_name": "paid"}, {"model_name": alternatives[0]}, {"provider_id": profile["provider_id"]}):
        assert (await api.patch(path, json=changes)).status_code == 409
    assert (await api.get(path)).json()["free_fallback_models"] == alternatives
    cleared = await api.patch(path, json={"free_fallback_models": [], "model_name": "paid"})
    assert cleared.status_code == 200 and cleared.json()["free_fallback_models"] == []


async def test_profile_timeout_can_be_set_changed_and_cleared(api, profile):
    for value in (0, -5, True, 2.5, 3601, "10"):
        invalid = await api.post(PROFILES, json={**profile, "timeout_seconds": value})
        assert invalid.status_code == 422
    created = await api.post(PROFILES, json={**profile, "timeout_seconds": 180})
    assert created.status_code == 201 and created.json()["timeout_seconds"] == 180
    url = f"{PROFILES}/{created.json()['id']}"
    legacy = (await api.get(PROFILES)).json()[0]
    assert "timeout_seconds" not in legacy
    assert (await api.get(url)).json() == legacy
    assert "timeout_seconds" not in (await api.patch(url, json={"name": "Legacy"})).json()
    api.headers["X-LogWarden-Profile-Timeout"] = "true"
    assert (await api.get(PROFILES)).json()[0]["timeout_seconds"] == 180
    assert (await api.patch(url, json={"name": "Triage"})).json()["timeout_seconds"] == 180
    assert (await api.patch(url, json={"timeout_seconds": 0})).status_code == 422
    assert (await api.patch(url, json={"timeout_seconds": 3600})).json()["timeout_seconds"] == 3600
    assert (await api.patch(url, json={"timeout_seconds": None})).json()["timeout_seconds"] is None
    assert (await api.get(url)).json()["timeout_seconds"] is None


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
        "method": "POST", "route": "/payments", "status_code": 500,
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
        "temperature": 0.25, "max_output_tokens": 400, "timeout_seconds": 180,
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
    changes = {"model_name": "next-model", "temperature": 0.9, "max_output_tokens": 700, "timeout_seconds": 30}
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
    assert request.extensions["timeout"]["read"] == 180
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


async def new_profile(api, provider, name, limit):
    body = {"name": name, "provider_id": provider["id"], "model_name": name, "max_output_tokens": limit}
    return (await create(api, PROFILES, body))["id"]


async def test_edit_agent_assignments_and_validate_before_queue(api, profiled_run):
    payload, profile_url, _ = profiled_run
    manual = {"incident_id": payload["incident_id"], "model_provider": "ollama", "model_name": "llama"}
    assignments = {"git": payload["model_profile_id"], "api": payload["model_profile_id"]}
    for invalid in [{"report": uuid4().hex}, {"unknown": uuid4().hex}, {"git": "invalid"}, {"api": None}]:
        assert (await api.post(RUNS, json={**manual, "agent_profile_ids": invalid})).status_code == 422
    local = {**manual, "model_provider": "local", "agent_profile_ids": assignments}
    assert (await api.post(RUNS, json=local)).status_code == 409
    run = await create(api, RUNS, {**manual, "agent_profile_ids": assignments})
    assert run["agent_profile_ids"] == assignments
    url = f"{RUNS}/{run['id']}"
    missing = await api.patch(url, json={"agent_profile_ids": {"api": str(uuid4())}})
    assert missing.status_code == 404 and (await api.get(url)).json() == {**run, "result": None}
    assert (await api.patch(url, json={"agent_profile_ids": None})).status_code == 422
    combined = {"model_profile_id": payload["model_profile_id"], "agent_profile_ids": {"log": assignments["api"]}}
    changed = (await api.patch(url, json=combined)).json()
    assert all(changed[key] == value for key, value in combined.items())
    changes = {"model_provider": "ollama", "model_name": "llama", "agent_profile_ids": assignments}
    assert (await api.patch(url, json=changes)).status_code == 200
    assert (await api.patch(profile_url, json={"is_enabled": False})).status_code == 200
    assert (await api.post(url + "/start")).status_code == 409
    cleared = await api.patch(url, json={"agent_profile_ids": {}})
    assert cleared.json()["agent_profile_ids"] == {}
    assert (await api.post(url + "/start")).status_code == 202
    assert (await api.patch(url, json={"agent_profile_ids": {}})).status_code == 409


async def test_four_agent_models_share_only_openrouter_budget(api, profiled_run, worker_sessions, monkeypatch):
    payload, _, _ = profiled_run
    cloud = await create(api, PROVIDERS, {"name": "Cloud", "provider_type": "openrouter", "api_key": "cloud-key"})
    gpu = await create(api, PROVIDERS, {
        "name": "GPU", "provider_type": "ollama", "base_url": "http://gpu:11434", "api_key": "gpu-key",
        "max_output_tokens_per_run": 150,
    })
    assignments = {
        "git": await new_profile(api, cloud, "vendor/commits", 300),
        "api": await new_profile(api, gpu, "qwen:7b", 200),
        "investigator": await new_profile(api, cloud, "vendor/synthesis", 500),
    }
    run = await create(api, RUNS, {**payload, "agent_profile_ids": assignments})
    url = f"{RUNS}/{run['id']}"
    assert (await api.post(url + "/start")).status_code == 202
    changes = {"model_name": "next-model", "max_output_tokens": 25}
    assert (await api.patch(f"{PROFILES}/{assignments['git']}", json=changes)).status_code == 200
    calls = {}

    def capture(service, occurred):
        return GitSnapshot(
            status="available", window_start=occurred, window_end=occurred,
            commits=(GitEvidence(commit_sha=SHA, summary="Adjust connection pool", committed_at=occurred),),
        )

    async def send(self, request):
        body = json.loads(request.content)
        model = body["model"]
        calls[model] = (request, body)
        if model == "team-model":
            answer = draft(1).model_dump()
        elif model == "vendor/synthesis":
            answer = {"summary": "Check the pool", "hypotheses": [], "next_steps": ["Compare traces"]}
        else:
            refs = {"commit_shas": [SHA]} if model == "vendor/commits" else {"line_numbers": [1]}
            answer = {
                "summary": "Timeout", "next_steps": ["Check pool"],
                "hypotheses": [{"explanation": "Pool size", "confidence": "low", **refs}],
            }
        if request.url.host == "openrouter.ai":
            return responded(request, answer, 10)
        return httpx.Response(200, json={
            "id": "test", "object": "chat.completion", "created": 1720000000, "model": model,
            "choices": [{"index": 0, "finish_reason": "stop", "message": {
                "role": "assistant", "content": json.dumps(answer),
            }}],
        })

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    options = dict(
        provider_encryption_key=settings.provider_encryption_key,
        git_client=Mock(capture=capture), git_analysis_enabled=True, api_analysis_enabled=True,
        root_cause_analysis_enabled=True, max_cost=Decimal("1"), max_http_attempts=2, max_output_tokens=800,
    )
    await process_one(worker_sessions, LogSourceClient(settings), max_concurrent=0, **options)
    assert not calls and (await api.get(url)).json()["status"] == "pending"
    await process_one(worker_sessions, LogSourceClient(settings), **options)
    detail = await api.get(url)
    assert detail.json()["status"] == "completed", detail.json()["error_message"]
    expected = {
        "team-model": ("team.invalid", "test-profile-key", 400),
        "vendor/commits": ("openrouter.ai", "cloud-key", 300),
        "qwen:7b": ("gpu", "gpu-key", 150),
        "vendor/synthesis": ("openrouter.ai", "cloud-key", 500),
    }
    assert calls.keys() == expected.keys()
    for model, (host, key, limit) in expected.items():
        request, body = calls[model]
        assert request.url.host == host and request.headers["authorization"] == "Bearer " + key
        assert body.get("max_completion_tokens", body.get("max_tokens")) == limit
        assert ("provider" in body) == (host == "openrouter.ai")
        assert key not in detail.text and 'http://' + host not in detail.text and 'https://' + host not in detail.text
    metrics = detail.json()["result"]["agent_metrics"]["steps"]
    assert {s["stage"]: s["model_name"] for s in metrics if s["stage"] != "report"} == {
        "log": "team-model", "git": "vendor/commits", "api": "qwen:7b", "investigator": "vendor/synthesis",
    }
    usage = (await api.get(RUNS + "/usage")).json()
    assert usage["totals"]["investigations"] == 1 and usage["totals"]["http_attempts"] == 2
    assert {row["model_name"] for row in usage["by_model"]} == {"vendor/commits", "vendor/synthesis"}
    assert {row["stage"] for row in usage["by_agent"]} == {"git", "investigator"}
    summary = (await api.get(RUNS + "/usage", params={"provider": "all"})).json()
    assert summary["totals"]["investigations"] == 1
    assert summary["totals"]["http_attempts"] == 4
    assert summary["totals"]["input_bytes"] == sum(len(request.content) for request, _ in calls.values())
    assert {row["model_provider"]: row["http_attempts"] for row in summary["by_provider"]} == {
        "openrouter": 2, "ollama": 1, "openai-compatible": 1,
    }
    assert len(summary["by_connection"]) == 3
    assert {row["provider_id"] for row in summary["by_connection"]} == {
        step["provider_id"] for step in metrics if step["stage"] != "report"
    }
    gpu_usage = (await api.get(RUNS + "/usage", params={"provider_id": gpu["id"]})).json()
    assert gpu_usage["totals"]["http_attempts"] == 1
    assert gpu_usage["totals"]["reported_credits"] is None
    assert gpu_usage["totals"]["accounted_output_tokens"] == 150
    assert gpu_usage["by_model"][0]["model_provider"] == "ollama"
    ollama = (await api.get(RUNS + "/usage", params={"provider": "ollama"})).json()
    assert gpu_usage["totals"] == ollama["totals"]
    assert (await api.get(RUNS + "/usage", params={"provider": "unknown"})).status_code == 422


async def test_connection_input_limit_rejects_before_sending(api, profiled_run, worker_sessions, monkeypatch):
    payload, _, provider_url = profiled_run
    run = await create(api, RUNS, payload)
    url = f"{RUNS}/{run['id']}"
    assert (await api.post(url + "/start")).status_code == 202
    assert (await api.patch(provider_url, json={"max_input_bytes_per_run": 1})).status_code == 200

    async def unexpected(self, request):
        pytest.fail("No request should leave the worker")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unexpected)
    await process_one(worker_sessions, LogSourceClient(settings), provider_encryption_key=settings.provider_encryption_key)
    summary = (await api.get(RUNS + "/usage", params={"provider": "openai-compatible"})).json()
    assert summary["totals"]["blocked_steps"] == 1 and summary["totals"]["http_attempts"] == 0
    assert summary["by_connection"][0]["provider_id"] == provider_url.rsplit("/", 1)[1]


async def test_default_connection_cost_limit_alone_triggers_local_analysis(api, profiled_run, worker_sessions, monkeypatch):
    payload, _, _ = profiled_run
    cloud = await create(api, PROVIDERS, {
        "name": "Cloud", "provider_type": "openrouter", "api_key": "cloud-key",
        "is_default": True, "max_cost_per_run": 0,
    })
    run = await create(api, RUNS, {
        "incident_id": payload["incident_id"], "model_provider": "openrouter", "model_name": "vendor/model",
    })
    url = f"{RUNS}/{run['id']}"
    assert (await api.post(url + "/start")).status_code == 202

    async def unexpected(self, request):
        pytest.fail("No request should leave the worker")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unexpected)
    await process_one(worker_sessions, LogSourceClient(settings), provider_encryption_key=settings.provider_encryption_key)
    result = (await api.get(url)).json()["result"]
    assert result["fallback_reason"] == "connection_budget"
    step = result["agent_metrics"]["steps"][0]
    assert step["provider_id"] == cloud["id"] and step["blocked_cost_scope"] == "provider"
    assert step["http_attempts"] == 0


async def test_manage_fallbacks_before_queue(api, profiled_run):
    payload, _, _ = profiled_run
    provider = await create(api, PROVIDERS, {"name": "Cloud", "provider_type": "openrouter"})
    backup = await new_profile(api, provider, "vendor/backup", 200)
    for ids, status in (
        ([backup, backup], 422), ([str(uuid4()) for _ in range(4)], 422), (None, 422),
        ([payload["model_profile_id"]], 409), ([str(uuid4())], 404),
    ):
        assert (await api.post(RUNS, json={**payload, "fallback_profile_ids": ids})).status_code == status
    run = await create(api, RUNS, payload)
    assert run["fallback_profile_ids"] == []
    url = f"{RUNS}/{run['id']}"
    settings_patch = {"fallback_profile_ids": [backup]}
    assert (await api.patch(url, json=settings_patch)).json()["fallback_profile_ids"] == [backup]
    assert (await api.patch(url, json={"agent_profile_ids": {"git": backup}})).status_code == 409
    assert (await api.patch(url, json={"model_provider": "local", "model_name": "log-errors"})).status_code == 409
    assert (await api.patch(url, json={"fallback_profile_ids": None})).status_code == 422
    assert (await api.patch(f"{PROFILES}/{backup}", json={"is_enabled": False})).status_code == 200
    assert (await api.post(url + "/start")).status_code == 409
    cleared = await api.patch(url, json={"fallback_profile_ids": []})
    assert cleared.json()["fallback_profile_ids"] == []
    assert (await api.post(url + "/start")).status_code == 202
    assert (await api.patch(url, json=settings_patch)).status_code == 409


async def test_ordered_fallbacks_use_snapshots_budgets_and_separate_usage(api, profiled_run, worker_sessions, monkeypatch):
    payload, _, _ = profiled_run
    gpu = await create(api, PROVIDERS, {
        "name": "GPU", "provider_type": "ollama", "base_url": "http://gpu:11434",
    })
    cloud = await create(api, PROVIDERS, {
        "name": "Cloud", "provider_type": "openrouter", "api_key": "test-key",
        "max_output_tokens_per_run": 123, "max_cost_per_run": "1",
    })
    ids = [await new_profile(api, gpu, "qwen", 200), await new_profile(api, cloud, "vendor/cloud", 500)]
    run = await create(api, RUNS, {**payload, "fallback_profile_ids": ids})
    assert run["fallback_profile_ids"] == ids
    url = f"{RUNS}/{run['id']}"
    assert (await api.post(url + "/start")).status_code == 202
    assert (await api.patch(f"{PROFILES}/{ids[1]}", json={"model_name": "changed"})).status_code == 200
    calls = []

    async def send(self, request):
        body = json.loads(request.content)
        calls.append((request.url.host, body["model"]))
        if request.url.host == "team.invalid":
            return httpx.Response(503, json={"error": {"message": "private provider failure"}})
        if request.url.host == "gpu":
            raise httpx.ConnectError("private connection failure", request=request)
        assert request.headers["authorization"] == "Bearer test-key"
        assert body.get("max_completion_tokens", body.get("max_tokens")) == 123
        assert "max_price" in body["provider"]
        result = responded(request, draft(1).model_dump(), 10).json()
        result["usage"]["cost"] = 0.0002
        return httpx.Response(200, json=result)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    options = dict(provider_encryption_key=settings.provider_encryption_key, max_http_attempts=1)
    await process_one(worker_sessions, LogSourceClient(settings), max_concurrent=0, **options)
    assert not calls and (await api.get(url)).json()["status"] == "pending"
    await process_one(worker_sessions, LogSourceClient(settings), **options)
    response = await api.get(url)
    assert response.json()["status"] == "completed", response.json()["error_message"]
    assert calls == [("team.invalid", "team-model"), ("gpu", "qwen"), ("openrouter.ai", "vendor/cloud")]
    for private in ("team.invalid", "http://gpu", "test-key", "private provider failure", "private connection failure"):
        assert private not in response.text
    result = response.json()["result"]
    assert result["fallback_reason"] is None and result["final_report"]
    steps = result["agent_metrics"]["steps"]
    assert [(s["stage"], s["fallback_index"], s["fallback_trigger"], s["status"]) for s in steps] == [
        ("log", 0, None, "failed"), ("log", 1, "http_503", "failed"),
        ("log", 2, "network", "completed"), ("report", 0, None, "completed"),
    ]
    summary = (await api.get(RUNS + "/usage?provider=all")).json()
    assert summary["totals"]["investigations"] == 1 and summary["totals"]["http_attempts"] == 3
    assert summary["totals"]["local_fallbacks"] == 0 and len(summary["by_connection"]) == 3
    assert Decimal(summary["totals"]["reported_credits"]) == Decimal("0.0002")
    assert (await api.get(RUNS + "/usage")).json()["totals"]["http_attempts"] == 1


async def test_stale_backup_is_skipped_and_cloud_limit_still_applies(api, profiled_run, worker_sessions, monkeypatch):
    payload, _, _ = profiled_run
    gpu = await create(api, PROVIDERS, {"name": "GPU", "provider_type": "ollama", "base_url": "http://gpu:11434"})
    cloud = await create(api, PROVIDERS, {
        "name": "Cloud", "provider_type": "openrouter", "api_key": "test-key", "max_cost_per_run": 0,
    })
    ids = [await new_profile(api, gpu, "qwen", 200), await new_profile(api, cloud, "vendor/cloud", 500)]
    run = await create(api, RUNS, {**payload, "fallback_profile_ids": ids})
    url = f"{RUNS}/{run['id']}"
    assert (await api.post(url + "/start")).status_code == 202
    changed = await api.patch(f"{PROVIDERS}/{gpu['id']}", json={"base_url": "http://other:11434"})
    assert changed.status_code == 200
    calls = []

    async def send(self, request):
        calls.append(request.url.host)
        return httpx.Response(429, json={"error": {"message": "rate limited"}})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    await process_one(worker_sessions, LogSourceClient(settings), provider_encryption_key=settings.provider_encryption_key)
    result = (await api.get(url)).json()["result"]
    assert calls == ["team.invalid"]
    assert result["fallback_reason"] == "connection_budget"
    step = result["agent_metrics"]["steps"][1]
    assert step["fallback_trigger"] == "http_429" and step["blocked_cost_scope"] == "provider"
    assert step["http_attempts"] == 0 and step["provider_id"] == cloud["id"]


async def test_local_only_checks_primary_agent_and_backup_profiles(api, profiled_run, monkeypatch):
    payload, _, _ = profiled_run
    external = payload["model_profile_id"]
    local = {"incident_id": payload["incident_id"], "model_provider": "ollama", "model_name": "qwen"}
    for selection in (
        payload,
        {**local, "model_provider": "OpenRouter"},
        {**local, "model_provider": "openai_compatible"},
        {**local, "model_name": "qwen:cloud"},
        {**local, "agent_profile_ids": {"git": external}},
        {**local, "fallback_profile_ids": [external]},
    ):
        result = await api.post(RUNS, json={**selection, "local_only": True})
        assert result.status_code == 409 and "local-only" in result.json()["detail"]
        assert "team.invalid" not in result.text
    assert (await api.post(RUNS, json={**local, "local_only": "false"})).status_code == 422
    run = await create(api, RUNS, local)
    url = f"{RUNS}/{run['id']}"
    assert not run["local_only"]
    assert (await api.patch(url, json={"local_only": True})).json()["local_only"]
    for change in ({"local_only": False}, {"model_profile_id": external}, {"fallback_profile_ids": [external]}):
        assert (await api.patch(url, json=change)).status_code == 409
    stored = (await api.get(url)).json()
    assert stored["local_only"] and not stored["fallback_profile_ids"] and stored["model_provider"] == "ollama"
    pending = await create(api, RUNS, payload)
    monkeypatch.setattr(settings, "llm_local_only", True)
    assert (await api.post(f"{RUNS}/{pending['id']}/start")).status_code == 409
    assert (await api.post(RUNS, json={**payload, "local_only": False})).status_code == 409
    assert (await create(api, RUNS, {**local, "local_only": False}))["local_only"]


async def test_worker_rechecks_default_endpoint_after_queue(api, profiled_run, worker_sessions, monkeypatch):
    payload, _, _ = profiled_run
    provider = await create(api, PROVIDERS, {
        "name": "GPU", "provider_type": "ollama", "base_url": "http://localhost:11434", "is_default": True,
    })
    run = await create(api, RUNS, {
        "incident_id": payload["incident_id"], "model_provider": "ollama", "model_name": "qwen", "local_only": True,
    })
    url = f"{RUNS}/{run['id']}"
    assert (await api.post(url + "/start")).status_code == 202
    change = await api.patch(f"{PROVIDERS}/{provider['id']}", json={"base_url": "https://remote.invalid"})
    assert change.status_code == 200

    async def unexpected(self, request):
        pytest.fail("No network call expected")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unexpected)
    await process_one(worker_sessions, LogSourceClient(settings))
    detail = (await api.get(url)).json()
    assert detail["status"] == "failed" and "local-only" in detail["error_message"]
    assert "remote.invalid" not in detail["error_message"]


async def test_restricted_worker_skips_cloud_backup_and_preserves_local_route(
    api, profiled_run, worker_sessions, monkeypatch,
):
    payload, _, _ = profiled_run
    gpu = await create(api, PROVIDERS, {
        "name": "GPU", "provider_type": "ollama", "base_url": "http://localhost:11434",
    })
    backup = await create(api, PROVIDERS, {
        "name": "Backup", "provider_type": "openai-compatible", "base_url": "http://127.0.0.1:8080/v1",
    })
    cloud = await create(api, PROVIDERS, {"name": "Cloud", "provider_type": "openrouter"})
    run = await create(api, RUNS, {
        "incident_id": payload["incident_id"], "model_profile_id": await new_profile(api, gpu, "qwen", 200),
        "fallback_profile_ids": [
            await new_profile(api, cloud, "vendor/remote", 100), payload["model_profile_id"],
            await new_profile(api, backup, "local-model", 300),
        ],
    })
    url = f"{RUNS}/{run['id']}"
    assert (await api.post(url + "/start")).status_code == 202
    monkeypatch.setattr(settings, "llm_local_only", True)
    calls = []

    async def send(self, request):
        calls.append((request.url.host, request.url.port))
        if request.url.port == 11434:
            return httpx.Response(503, json={"error": {"message": "busy"}})
        return httpx.Response(200, json={
            "id": "test", "object": "chat.completion", "created": 1720000000, "model": "local-model",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {
                "role": "assistant", "content": json.dumps(draft(1).model_dump()),
            }}],
        })

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    await process_one(worker_sessions, LogSourceClient(settings), privacy=settings.provider_privacy, max_concurrent=0)
    detail = (await api.get(url)).json()
    assert calls == [("127.0.0.1", 11434), ("127.0.0.1", 8080)]
    assert detail["status"] == "completed" and detail["local_only"]
    assert detail["result"]["agent_metrics"]["steps"][1]["model_name"] == "local-model"


async def test_restricted_worker_rejects_queued_openrouter_even_when_slots_are_disabled(
    api, profiled_run, worker_sessions, monkeypatch,
):
    payload, _, _ = profiled_run
    run = await create(api, RUNS, {
        "incident_id": payload["incident_id"], "model_provider": "openrouter", "model_name": "vendor/model",
    })
    url = f"{RUNS}/{run['id']}"
    assert (await api.post(url + "/start")).status_code == 202
    monkeypatch.setattr(settings, "llm_local_only", True)

    async def unexpected(self, request):
        pytest.fail("Unexpected external request")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unexpected)
    await process_one(worker_sessions, LogSourceClient(settings), privacy=settings.provider_privacy, max_concurrent=0)
    detail = (await api.get(url)).json()
    assert detail["status"] == "failed" and "local-only" in detail["error_message"] and detail["local_only"]
