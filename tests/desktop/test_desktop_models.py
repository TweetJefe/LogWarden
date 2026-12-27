import json
from tkinter import ttk
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from logwarden.desktop.api import ApiError
from logwarden.providers.schemas import ProviderCreate
from tests.desktop.test_desktop_management import NOW, client, window


def record(**fields):
    return {"id": str(uuid4()), "created_at": NOW, "updated_at": NOW, **fields}


def profile(name, kind="ollama", enabled=True):
    return record(
        name=name, model_name=f"model-{name}", provider_id=str(uuid4()),
        provider_enabled=enabled, provider_type=kind,
    )


@pytest.fixture
def models(client):
    api, calls, owner = client
    previous = api.transport
    providers = []
    profiles = []
    run = {}

    def serve(request):
        path = request.url.path.removeprefix("/prefix/api/v1/")
        resource = path.split("/")[0]
        if resource not in {"providers", "model-profiles", "investigations"} or path == "investigations/usage":
            return previous.handle_request(request)
        assert request.headers["authorization"] == "Bearer a"
        body = json.loads(request.content) if request.content else {}
        method = request.method
        params = dict(request.url.params)
        calls.append((method, path, body.copy(), params))
        if resource == "investigations":
            if method == "POST":
                run.update(record(
                    model_provider="ollama", model_name="model-main", status="pending", result=None,
                    queued_at=None, started_at=None, finished_at=None, error_message=None,
                ))
            run.update(body)
            return httpx.Response(200, json=run)
        if path.endswith("/test"):
            return httpx.Response(200, json={"status": "ok", "latency_ms": 42})
        if path.endswith("/models"):
            return httpx.Response(200, json={"status": "ok", "models": [{"id": "vendor/main", "name": "Main"}]})
        rows = providers if resource == "providers" else profiles
        if method == "GET":
            start = int(params["offset"])
            return httpx.Response(200, json=rows[start:start + int(params["limit"])])
        if "api_key" in body:
            body["has_api_key"] = bool(body.pop("api_key"))
        if method == "POST":
            if resource == "model-profiles":
                body.update(provider_type=providers[0]["provider_type"], provider_enabled=True)
            rows.append(record(**body))
            return httpx.Response(201, json=rows[-1])
        row = next(item for item in rows if path == f"{resource}/{item['id']}")
        if method == "DELETE":
            rows.remove(row)
            return httpx.Response(204)
        row.update(body)
        return httpx.Response(200, json=row)

    api.transport = httpx.MockTransport(serve)
    return SimpleNamespace(api=api, owner=owner, calls=calls, providers=providers, profiles=profiles, run=run)


def entries(controls):
    return [widget for widget in controls(ttk.Entry) if type(widget) is ttk.Entry]


def test_admin_manages_connection_and_profile(models, window):
    ui, controls, click = window
    click("Models")
    click("Connections")
    click("Add connection")
    name, url, key, attempts, size, tokens, cost = entries(controls)
    assert key.cget("show") and url.instate(["disabled"])
    name.insert(0, "Router")
    key.insert(0, "example-secret")
    attempts.insert(0, "0")
    click("Save")
    assert not models.providers and "limit" in ui.notice.get()
    attempts.delete(0, "end")
    attempts.insert(0, "4")
    size.insert(0, "2048")
    tokens.insert(0, "512")
    cost.insert(0, "0,25")
    click("Save")
    body = models.calls[-1][2]
    assert body["api_key"] == "example-secret"
    assert body["max_http_attempts_per_run"] == 4 and body["max_input_bytes_per_run"] == 2048
    assert body["max_output_tokens_per_run"] == 512 and body["max_cost_per_run"] == "0.25"
    assert entries(controls)[2].get() == ""
    entries(controls)[-1].delete(0, "end")
    click("Save")
    assert models.calls[-1][2] == {"max_cost_per_run": None}
    click("Test")
    assert "42 ms" in ui.notice.get()
    click("Usage")
    click("7 days")
    assert models.calls[-1][3] == {"period": "7d", "provider_id": models.providers[0]["id"]}
    click("‹  Back")
    controls(ttk.Checkbutton)[-1].invoke()
    click("Save")
    assert models.calls[-1][2] == {"api_key": None}
    click("New profile")
    click("Load catalog")
    controls(ttk.Combobox)[1].current(0)
    name, temp, tokens, timeout = entries(controls)
    name.insert(0, "Primary")
    temp.insert(0, "0,3")
    tokens.insert(0, "365")
    timeout.insert(0, "180")
    click("Save")
    assert models.profiles[0]["model_name"] == "vendor/main"
    assert models.profiles[0]["temperature"] == 0.3
    assert models.profiles[0]["timeout_seconds"] == 180
    click("Open profile")
    entries(controls)[2].delete(0, "end")
    click("Save")
    assert models.calls[-2][2] == {"max_output_tokens": None}
    click("Open profile")
    click("Delete")
    assert not models.profiles
    click("Connections")
    click("Open connection")
    click("Delete")
    assert not models.providers


def test_engineer_routes_and_edits_private_investigation(models, window):
    ui, controls, click = window
    models.owner["role"] = "engineer"
    main, agent, backup = profile("main"), profile("logs"), profile("backup")
    models.profiles.extend([main, agent, backup, profile("cloud", "openrouter"), profile("off", enabled=False)])
    click("Models")
    assert {"New profile", "Connections"}.isdisjoint(b.cget("text") for b in controls())
    click("Open profile")
    assert not controls(ttk.Entry)
    incident = SimpleNamespace(service_name="payments", id=uuid4())
    ui.new_run(incident, ui.incidents)
    click()
    modes = {w.cget("value"): w for w in controls(ttk.Radiobutton)}
    modes["profile"].invoke()
    primary, log, git, api, code, investigator, first, second, third = controls(ttk.Combobox)
    assert len(primary.cget("values")) == 5
    primary.current(1)
    log.current(2)
    code.current(2)
    first.current(2)
    click("Create investigation")
    assert "Fallback" in ui.notice.get() and not models.run
    controls(ttk.Checkbutton)[0].invoke()
    first.current(4)
    click("Create investigation")
    assert "OpenRouter" in ui.notice.get() and not models.run
    first.current(3)
    click("Create investigation")
    assert models.calls[-2][2] == {
        "incident_id": str(incident.id), "local_only": True, "model_profile_id": main["id"],
        "agent_profile_ids": {"log": agent["id"], "code": agent["id"]}, "fallback_profile_ids": [backup["id"]],
    }
    click("Model settings")
    assert controls(ttk.Checkbutton)[0].instate(["disabled"])
    selectors = controls(ttk.Combobox)
    assert [w.current() for w in selectors] == [1, 2, 0, 0, 2, 0, 3, 0, 0]
    selectors[6].current(0)
    click("Save")
    assert models.calls[-2][:3] == ("PATCH", f"investigations/{models.run['id']}", {"fallback_profile_ids": []})
    assert not any(path.startswith("providers") for _, path, *_ in models.calls)
    models.owner["role"] = "viewer"
    click("Incidents")
    assert "Models" not in {b.cget("text") for b in controls()}


def test_usage_provider_filter_survives_period_change(window, client):
    ui, controls, click = window
    click("AI usage")
    selector, = controls(ttk.Combobox)
    selector.set("Ollama")
    selector.event_generate("<<ComboboxSelected>>")
    click()
    click("7 days")
    assert client[1][-1][3] == {"period": "7d", "provider": "ollama"}


def test_usage_breakdown_displays_connection_names(models, window):
    ui, controls, click = window
    router = record(name="Team", provider_type="openrouter", has_api_key=True)
    models.providers.append(router)
    previous = models.api.transport

    def serve(request):
        result = previous.handle_request(request)
        if not request.url.path.endswith("/usage"):
            return result
        data = result.json()
        row = dict(data["totals"], model_provider="openrouter")
        data.update(by_connection=[dict(row, provider_id=router["id"])], by_provider=[row])
        return httpx.Response(200, json=data)

    models.api.transport = httpx.MockTransport(serve)
    click("AI usage")
    selector, = controls(ttk.Combobox)
    selector.set("All providers")
    selector.event_generate("<<ComboboxSelected>>")
    click()
    rows = [tree.item("0", "values")[0] for tree in controls(ttk.Treeview)]
    assert rows == ["OpenRouter · vendor/main", "Logs", "OpenRouter", "Team"]


def test_profiles_page_beyond_first_hundred(models):
    models.profiles.extend(profile(str(i)) for i in range(101))
    assert len(models.api.model_profiles()) == 101
    assert models.calls[-1][3] == {"offset": "100", "limit": "100"}


def test_key_in_server_error_is_hidden(client):
    api = client[0]
    api.transport = httpx.MockTransport(lambda req: httpx.Response(422, json={"detail": "example-secret"}))
    data = ProviderCreate(name="Test", provider_type="openrouter", api_key="example-secret")
    with pytest.raises(ApiError, match="HTTP 422") as error:
        api.create_provider(data)
    assert "example-secret" not in str(error.value)
