import json
from datetime import timedelta
from decimal import Decimal

import pytest

from logwarden.desktop.api import ApiError, DesktopApi
from logwarden.detection.schemas import RuleCreate
from logwarden.incidents.schemas import IncidentCreate
from logwarden.investigations.schemas import InvestigationCreate, InvestigationUpdate
from logwarden.model_profiles.schemas import ProfileCreate, ProfileUpdate
from logwarden.providers.schemas import ProviderCreate, ProviderUpdate
from logwarden.services.schemas import ServiceCreate
from tests.e2e.helpers import desktop_session, provider_calls, wait_for, wait_for_run
from tests.e2e.model_server import GATEWAY, OLLAMA, ROUTER
from tests.support.git_history import build_history


@pytest.fixture
def desktop(stack):
    client = DesktopApi(stack.url)
    client.login(**stack.credentials)
    try:
        yield client
    finally:
        client.logout()


@pytest.fixture
def calls(stack):
    existing = set(stack.workspace.glob("request-*.json"))
    return lambda: provider_calls(stack, exclude=existing)


def incident_with_logs(stack, desktop, name, *, http=False):
    service = desktop.create_service(ServiceCreate(
        name=name, environment="production", log_path=f"{name}.jsonl",
    ))
    incident = desktop.create_incident(IncidentCreate(service_id=service.id, error_code=500, description="Timeout"))
    event = {"timestamp": incident.created_at.isoformat(), "level": "ERROR", "service_name": name}
    timeout = dict(event, message="database timeout")
    if http:
        timeout.update(method="POST", route="/checkout/124?coupon=internal-only", status_code=500)
    lines = [dict(event, message="password=private-marker"), timeout]
    (stack.workspace / service.log_path).write_text(
        "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8",
    )
    return incident


def profile(desktop, provider, name, **options):
    return desktop.create_model_profile(ProfileCreate(
        name=provider.name + " profile", model_name=name, provider_id=provider.id, **options,
    ))


def run_to_completion(desktop, run):
    queued = desktop.start(run.id)
    assert queued.queued_at is not None
    detail = wait_for_run(desktop, run.id)
    assert detail.status == "completed", detail.error_message
    return detail


def test_desktop_routes_four_agents_and_tracks_provider_usage(stack, desktop, calls):
    gateway = desktop.create_provider(ProviderCreate(
        name="Logs", provider_type="openai-compatible", base_url=GATEWAY, api_key="gateway-test",
    ))
    gpu = desktop.create_provider(ProviderCreate(
        name="HTTP", provider_type="ollama", base_url=OLLAMA, api_key="ollama-test", max_output_tokens_per_run=125,
    ))
    router = desktop.create_provider(ProviderCreate(
        name="Synthesis", provider_type="openrouter", api_key="router-test", max_http_attempts_per_run=2,
    ))
    for connection, model in ((gateway, "team-logs"), (gpu, "qwen:7b"), (router, "vendor/reasoner")):
        assert connection.has_api_key
        assert desktop.test_provider(connection.id).status == "ok"
        catalog = desktop.provider_models(connection.id)
        assert catalog.status == "ok"
        ids = {item.id for item in catalog.models}
        assert model in ids and "qwen:cloud" not in ids
    assert len(calls()) == 6 and all(item["method"] == "GET" for item in calls())

    logs = profile(desktop, gateway, "team-logs", temperature=0.25, max_output_tokens=350)
    http = profile(desktop, gpu, "qwen:7b", max_output_tokens=500)
    reasoning = profile(desktop, router, "vendor/reasoner")
    incident = incident_with_logs(stack, desktop, "payments", http=True)
    build_history(stack.workspace / "repositories" / "billing", [
        (incident.created_at - timedelta(hours=1), "adjust pool size"),
    ])
    run = desktop.create_run(InvestigationCreate(incident_id=incident.id, model_profile_id=logs.id))
    assignments = {"git": reasoning.id, "api": http.id, "investigator": reasoning.id}
    desktop.update_run(run.id, InvestigationUpdate(agent_profile_ids=assignments))
    desktop.update_model_profile(logs.id, ProfileUpdate(model_name="offline", temperature=0.9))
    desktop.update_provider(gateway.id, ProviderUpdate(api_key="rotated-test"))
    detail = run_to_completion(desktop, run)
    assert detail.agent_profile_ids == assignments and detail.model_name == "team-logs"
    result = detail.result
    assert result.final_report.context.investigation_id == run.id
    assert [section.source for section in result.final_report.sections] == ["investigator", "log", "git", "api"]
    commit, = result.git.commits
    assert result.root_cause_analysis.findings[0].evidence_ids == ("log:2", commit.reference, "api:line-2")
    assert desktop.evidence(run.id).lines[-1].line_number == 2

    posts = [item for item in calls() if item["method"] == "POST"]
    assert len(posts) == 4
    assert sum(item["url"] == ROUTER + "/chat/completions" for item in posts) == 2
    log_body, = [item["body"] for item in posts if item["url"] == GATEWAY + "/chat/completions"]
    assert log_body["temperature"] == 0.25 and log_body["model"] == "team-logs"
    api_body, = [item["body"] for item in posts if item["url"] == OLLAMA + "/chat/completions"]
    assert api_body.get("max_completion_tokens", api_body.get("max_tokens")) == 125
    outgoing = json.dumps(posts)
    for value in ("private-marker", "internal-only"):
        assert value not in outgoing
        assert value not in result.final_report.model_dump_json()
    for key in ("gateway-test", "rotated-test", "router-test", "ollama-test"):
        assert key not in outgoing and key not in detail.model_dump_json()
    assert [step.provider_id for step in result.agent_metrics.steps] == [gateway.id, router.id, gpu.id, router.id, None]
    usage = desktop.ai_usage(provider="all")
    attempts = {row.provider_id: row.http_attempts for row in usage.by_connection}
    assert (attempts[gateway.id], attempts[gpu.id], attempts[router.id]) == (1, 1, 2)
    cloud = desktop.ai_usage(provider_id=router.id)
    assert cloud.totals.reported_credits == Decimal("0.0006") and cloud.totals.priced_attempts == 2
    assert {row.stage for row in cloud.by_agent} == {"git", "investigator"}
    assert desktop.ai_usage(provider_id=gpu.id).totals.reported_credits is None


def test_local_run_rejects_cloud_and_recovers_from_gateway_failure(stack, desktop, calls):
    gateway = desktop.create_provider(ProviderCreate(
        name="Primary", provider_type="openai-compatible", base_url=GATEWAY, api_key="gateway-test",
    ))
    gpu = desktop.create_provider(ProviderCreate(
        name="Backup", provider_type="ollama", base_url=OLLAMA, api_key="ollama-test",
    ))
    cloud = desktop.create_provider(ProviderCreate(name="Remote", provider_type="openrouter", api_key="router-test"))
    primary = profile(desktop, gateway, "offline")
    backup = profile(desktop, gpu, "qwen:7b")
    remote = profile(desktop, cloud, "vendor/reasoner")
    incident = incident_with_logs(stack, desktop, "orders")
    run = desktop.create_run(InvestigationCreate(
        incident_id=incident.id, model_profile_id=primary.id, local_only=True, fallback_profile_ids=[backup.id],
    ))
    with pytest.raises(ApiError, match="local models"):
        desktop.update_run(run.id, InvestigationUpdate(fallback_profile_ids=[remote.id]))
    with pytest.raises(ApiError, match="local models"):
        desktop.update_run(run.id, InvestigationUpdate(agent_profile_ids={"api": remote.id}))
    draft = desktop.detail(run.id)
    assert draft.local_only and draft.fallback_profile_ids == [backup.id] and not draft.agent_profile_ids
    assert not calls()
    detail = run_to_completion(desktop, run)
    assert sorted(item["url"] for item in calls()) == sorted(
        [GATEWAY + "/chat/completions", OLLAMA + "/chat/completions"]
    )
    steps = detail.result.agent_metrics.steps
    failed, recovered = [step for step in steps if step.stage == "log"]
    assert sum(step.http_attempts for step in steps) == 2
    assert failed.provider_id == gateway.id and failed.status == "failed"
    assert recovered.provider_id == gpu.id and recovered.status == "completed"
    assert recovered.fallback_trigger == "http_503" and recovered.fallback_index == 1
    assert steps[-1].stage == "report" and detail.result.fallback_reason is None
    logs, = [section for section in detail.result.final_report.sections if section.source == "log"]
    assert logs.findings[0].evidence_ids == ("log:2",)
    assert "internal-provider-detail" not in detail.model_dump_json()
    for connection in (gateway, gpu):
        assert desktop.ai_usage(provider_id=connection.id).totals.http_attempts == 1


def test_zero_connection_budget_keeps_analysis_offline(stack, desktop, calls):
    router = desktop.create_provider(ProviderCreate(
        name="No spend", provider_type="openrouter", api_key="router-test", max_cost_per_run=Decimal("0"),
    ))
    model = profile(desktop, router, "vendor/reasoner")
    incident = incident_with_logs(stack, desktop, "billing")
    run = desktop.create_run(InvestigationCreate(incident_id=incident.id, model_profile_id=model.id))
    detail = run_to_completion(desktop, run)
    assert detail.result.fallback_reason == "connection_budget"
    step = detail.result.agent_metrics.steps[0]
    assert step.provider_id == router.id and step.blocked_cost_scope == "provider"
    assert step.http_attempts == 0 and not calls()
    assert any(line.message == "database timeout" for line in detail.result.errors)
    usage = desktop.ai_usage(provider_id=router.id)
    assert usage.totals.blocked_steps == 1 and usage.totals.http_attempts == 0
    assert usage.totals.reported_credits is None


def test_desktop_configures_ollama_and_opens_local_report(stack, desktop_root, calls):
    import tkinter as tk
    from tkinter import ttk

    with desktop_session(stack, desktop_root) as (ui, controls, click):
        incident = incident_with_logs(stack, ui.api, "local-checkout")
        click("Models")
        click("Connections")
        click("Add connection")
        provider, output = controls(ttk.Combobox)
        provider.set("Ollama")
        provider.event_generate("<<ComboboxSelected>>")
        assert output.instate(["disabled"])
        name, url, key, *_ = [entry for entry in controls(ttk.Entry) if type(entry) is ttk.Entry]
        name.insert(0, "Developer workstation")
        url.insert(0, OLLAMA)
        key.insert(0, "ollama-test")
        click("Save")
        click("Test")
        assert "Connected" in ui.notice.get()
        click("New profile")
        click("Load catalog")
        _, model = controls(ttk.Combobox)
        assert tuple(model.cget("values")) == ("qwen:7b",)
        model.current(0)
        next(controls(ttk.Entry)).insert(0, "On device")
        click("Save")
        click("Incidents")
        table, = controls(ttk.Treeview)
        row, = [item for item in table.get_children() if table.item(item, "values")[0] == incident.service_name]
        table.selection_set(row)
        click("Open")
        click("New investigation")
        click(next(button for button in controls(ttk.Radiobutton) if button.cget("value") == "profile"))
        selector = next(controls(ttk.Combobox))
        selector.current(next(i for i, label in enumerate(selector.cget("values")) if label.startswith("On device ")))
        click(next(controls(ttk.Checkbutton)))
        click("Create investigation")
        click("Start")
        run, = ui.api.runs(incident.id, 0)
        assert run.local_only and run.model_provider == "ollama" and run.model_profile_id
        detail = wait_for_run(ui.api, run.id)
        assert detail.status == "completed", detail.error_message
        click("Refresh")
        report, = controls(tk.Text)
        assert "Database timeout observed" in report.get("1.0", "end")
        assert report.tag_ranges("line-2")
        assert len(calls()) == 3 and all(item["url"].startswith(OLLAMA + "/") for item in calls())


@pytest.mark.parametrize(("model", "limit", "expected"), [
    ("vendor/reasoner", 4096, "completed"),
    ("vendor/truncated", 2048, "failed"),
])
def test_report_generation_diagnostics(stack, desktop, calls, model, limit, expected):
    connection = desktop.create_provider(ProviderCreate(
        name=f"Router {limit}", provider_type="openrouter", api_key="router-test",
        max_http_attempts_per_run=2, max_output_tokens_per_run=8192,
    ))
    selected = profile(desktop, connection, model, max_output_tokens=limit)
    incident = incident_with_logs(stack, desktop, f"accounting-{limit}")
    run = desktop.create_run(InvestigationCreate(incident_id=incident.id, model_profile_id=selected.id))
    desktop.start(run.id)
    detail = wait_for_run(desktop, run.id)
    assert detail.status == expected, detail.error_message
    attempts = detail.result.generation_attempts
    requests = [item["body"] for item in calls() if item["method"] == "POST"]
    assert len(attempts) == len(requests) == (1 if expected == "completed" else 2)
    assert all(body.get("max_completion_tokens", body.get("max_tokens")) == limit for body in requests)
    assert all(item.stage == "log" and item.max_tokens == limit for item in attempts)
    assert all(item.diagnostics.reasoning_tokens is None for item in attempts)
    assert all(item.diagnostics.outcome == ("parsed" if expected == "completed" else "truncated") for item in attempts)
    legacy = desktop.request("GET", f"investigations/{run.id}", dict)
    assert all("diagnostics" not in item for item in legacy["result"]["generation_attempts"])
    if expected == "completed":
        assert detail.result.final_report and attempts[0].finish_reason == "tool_call"
    else:
        assert "truncated" in detail.error_message and "2048 tokens" in detail.error_message
        assert [item.finish_reason for item in attempts] == ["length", "length"]
        assert [item.http_attempt for item in attempts] == [1, 2]
        assert detail.result.agent_metrics.steps[0].output_tokens == 4096
        assert "unfinished" not in detail.model_dump_json()


def test_automatic_profile_sends_saved_limits_to_openrouter(stack, desktop, calls):
    connection = desktop.create_provider(ProviderCreate(
        name="Automatic Router", provider_type="openrouter", api_key="router-test",
        max_http_attempts_per_run=2, max_output_tokens_per_run=8192,
    ))
    selected = profile(desktop, connection, "vendor/reasoner", max_output_tokens=4096, temperature=0.25, timeout_seconds=75)
    saved = next(item for item in desktop.model_profiles() if item.id == selected.id)
    assert saved.timeout_seconds == 75
    path = stack.workspace / "automatic.jsonl"
    path.touch()
    service = desktop.create_service(ServiceCreate(
        name="automatic", environment="production", log_path=path.name, is_monitoring_enabled=True,
        auto_investigation=True, auto_model_profile_id=selected.id,
    ))
    desktop.create_rule(service.id, RuleCreate(
        name="Repeated errors", level="ERROR", threshold=1, window_seconds=60,
    ))
    wait_for("the first poll", lambda: desktop.monitoring_status(service.id).last_checked_at)
    with path.open("a", encoding="utf-8") as log:
        log.write(json.dumps({
            "timestamp": "2026-01-01T10:00:00Z", "service_name": "automatic",
            "level": "ERROR", "message": "database timeout",
        }) + "\n")
    groups = wait_for("an automatic incident", lambda: desktop.detection_groups(service.id, 0))
    run, = desktop.runs(groups[0].incident_id, 0)
    detail = wait_for_run(desktop, run.id)
    assert detail.source == "automatic" and detail.model_profile_id == selected.id
    assert detail.status == "completed" and detail.result.final_report
    call, = [item for item in calls() if item["method"] == "POST"]
    assert call["read_timeout"] == 75
    request = call["body"]
    assert request.get("max_completion_tokens", request.get("max_tokens")) == 4096
    assert request["model"] == selected.model_name and request["temperature"] == 0.25
    assert detail.result.agent_metrics.steps[0].provider_id == connection.id
