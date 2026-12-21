import json
import time
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from logwarden.desktop.api import DesktopApi
from logwarden.detection.schemas import RuleCreate
from logwarden.investigations.usage import UsagePeriod
from logwarden.notifications.enums import NotificationKind
from logwarden.services.schemas import ServiceCreate
from tests.e2e.runtime import INVALID_CITATION_MODEL, REPORT_MODEL
from tests.support.git_history import build_history


def wait_for(description, check, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.15)
    pytest.fail(f"Timed out waiting for {description}")


def append_error(path, timestamp, message):
    entry = {
        "timestamp": f"2026-01-01T{timestamp}Z", "service_name": path.stem, "level": "ERROR",
        "status_code": 500, "message": message, "trace_id": "local-trace-only",
        "method": "POST", "route": "/checkout/124?coupon=local-only", "request_id": "request-private",
    }
    with path.open("a", encoding="utf-8") as log:
        log.write(json.dumps(entry) + "\n")


def requests_for(stack, model):
    requests = (json.loads(path.read_text(encoding="utf-8")) for path in stack.workspace.glob("request-*.json"))
    return [body for body in requests if body["model"] == model]


def trigger(stack, client, name, model):
    path = stack.workspace / f"{name}.jsonl"
    append_error(path, "09:00:00", "historical failure")
    service = client.create_service(ServiceCreate(
        name=name, environment="production", log_path=path.name, is_monitoring_enabled=True,
        auto_investigation=True, auto_openrouter_model=model,
    ))
    rule = client.create_rule(service.id, RuleCreate(
        name="Repeated HTTP 500", status_code=500, level="ERROR", threshold=2,
        window_seconds=60, dedup_window_seconds=300,
    ))
    wait_for("the initial log position", lambda: client.monitoring_status(service.id).byte_offset == path.stat().st_size)
    assert client.monitoring_status(service.id).entries_read == 0
    append_error(path, "10:00:00", "password=synthetic-filter-marker")
    wait_for("the first match", lambda: client.monitoring_status(service.id).entries_read == 1)
    assert client.detection_groups(service.id, 0) == []
    client.logout()
    append_error(path, "10:00:01", "database timeout")
    wait_for("an automatic model request with the client logged out", lambda: requests_for(stack, model))
    client.login(**stack.credentials)

    group, = client.detection_groups(service.id, 0)
    assert group.rule_id == rule.id and group.occurrence_count == 1
    incident = client.incident(group.incident_id)
    assert incident.source == "automatic" and incident.error_code == 500 and incident.service_id == service.id
    run, = client.runs(incident.id, 0)
    assert run.source == "automatic" and run.triggered_at == group.last_seen_at
    assert run.model_provider == "openrouter" and run.model_name == model

    def finished():
        detail = client.detail(run.id)
        return detail if detail.status in {"completed", "failed"} else None

    return service, incident, wait_for("a terminal investigation status", finished)


@pytest.fixture(scope="module")
def completed(stack):
    build_history(stack.workspace / "repositories" / "billing", [
        (datetime(2026, 1, 1, 9, tzinfo=UTC), "adjust pool size"),
        (datetime(2026, 1, 1, 11, tzinfo=UTC), "later change"),
    ])
    client = DesktopApi(stack.url)
    client.check()
    client.login(**stack.credentials)
    try:
        service, incident, run = trigger(stack, client, "payments", REPORT_MODEL)
        assert run.status == "completed", run.error_message
        path = stack.workspace / service.log_path
        append_error(path, "10:02:00", "second burst")
        append_error(path, "10:02:01", "second burst")
        wait_for("the repeated burst", lambda: client.monitoring_status(service.id).entries_read == 4)
        replacement = path.with_suffix(".new")
        replacement.touch()

        def rotate():
            try:
                replacement.replace(path)
            except PermissionError:
                return False
            return True

        wait_for("the log file to be released", rotate)
        wait_for("log rotation", lambda: client.monitoring_status(service.id).byte_offset == 0)
        return service, incident, run
    finally:
        client.logout()


def test_from_log_to_report_and_inbox(stack, completed):
    service, incident, run = completed
    client = DesktopApi(stack.url)
    client.login(**stack.credentials)
    try:
        group, = client.detection_groups(service.id, 0)
        assert group.incident_id == incident.id and group.occurrence_count == 2
        assert len(client.detections(service.id, group.group_id, 0)) == 2
        assert client.incident(incident.id).occurrence_count == 2
        only_run, = client.runs(incident.id, 0)
        assert only_run.id == run.id and only_run.triggered_at == group.first_seen_at

        requests = requests_for(stack, run.model_name)
        assert len(requests) == 4
        metrics = run.result.agent_metrics
        sizes = [
            path.stat().st_size for path in stack.workspace.glob("request-*.json")
            if json.loads(path.read_text(encoding="utf-8"))["model"] == run.model_name
        ]
        assert metrics.max_daily_cost == 2 and metrics.max_monthly_cost == 20
        assert metrics.max_cost == Decimal("0.10") and metrics.accounted_cost == Decimal("0.001")
        assert all(req["provider"]["max_price"] == {"prompt": 2, "completion": 6, "request": 0} for req in requests)
        assert metrics.run_timeout_seconds == 90 and not any(step.deadline_exceeded for step in metrics.steps)
        assert metrics.cost.credits == Decimal("0.001") and metrics.cost.attempts == 4
        usage = client.ai_usage(UsagePeriod.WEEK)
        model, = [row for row in usage.by_model if row.model_name == run.model_name]
        assert model.investigations == model.automatic == 1 and model.failed == 0
        assert model.reported_credits == metrics.cost.credits
        assert model.input_tokens == 1000 and model.output_tokens == 60
        assert model.http_attempts == model.priced_attempts == 4
        assert {row.stage for row in usage.by_agent} == {"log", "api", "git", "investigator"}
        assert "database timeout" not in usage.model_dump_json()
        assert [step.cost.credits if step.cost else None for step in metrics.steps] == [
            Decimal("0.0001"), Decimal("0.0002"), Decimal("0.0003"), Decimal("0.0004"), None,
        ]
        assert metrics.max_input_bytes == 131072
        assert sorted(step.input_bytes for step in metrics.steps) == sorted([*sizes, 0])
        assert metrics.max_http_attempts == 4 and not any(step.limit_blocked for step in metrics.steps)
        assert metrics.max_output_tokens == 4096 and not any(step.output_limit_blocked for step in metrics.steps)
        assert [step.accounted_output_tokens for step in metrics.steps] == [15, 15, 15, 15, 0]
        assert [step.stage for step in metrics.steps] == ["log", "git", "api", "investigator", "report"]
        assert [step.input_tokens for step in metrics.steps] == [100, 200, 300, 400, None]
        assert [step.output_tokens for step in metrics.steps] == [15, 15, 15, 15, None]
        assert [step.http_attempts for step in metrics.steps] == [1, 1, 1, 1, 0]
        assert all(step.status == "completed" and step.duration_ms <= metrics.duration_ms for step in metrics.steps)
        prompts = [
            json.loads(message["content"]) for request in requests
            for message in request["messages"] if message["role"] == "user"
        ]
        lines, = [prompt for prompt in prompts if isinstance(prompt, list)]
        changes, = [prompt for prompt in prompts if isinstance(prompt, dict) and "commits" in prompt]
        http, = [prompt for prompt in prompts if isinstance(prompt, dict) and "http_errors" in prompt]
        synthesis, = [prompt for prompt in prompts if isinstance(prompt, dict) and "findings" in prompt]
        assert {item["id"] for item in synthesis["findings"]} == {"log-1", "git-1", "api-1"}
        group, = http["http_errors"]
        assert group["method"] == "POST" and group["route"] == "/checkout/{id}"
        assert group["status_code"] == 500 and group["count"] == 1 and group["line_numbers"] == [3]
        assert "database timeout" not in json.dumps(http) and "adjust pool size" not in json.dumps(http)
        assert "/checkout/" not in json.dumps(lines) and "/checkout/" not in json.dumps(changes)
        assert run.result.api_analysis.status == "completed" and run.result.api_analysis.agent == "api"
        assert run.result.api_analysis.findings[0].evidence_ids == ("api:line-3",)
        assert run.result.api_errors[0].line_number == 3
        selected, = lines
        assert selected["line_number"] == 3 and selected["message"] == "database timeout"
        assert selected["status_code"] == 500
        git = client.detail(run.id).result.git
        assert git.status == "available" and git.window_end == run.triggered_at
        commit, = git.commits
        assert commit.summary == "adjust pool size"
        assert commit.commit_sha not in json.dumps(synthesis)
        assert "database timeout" not in json.dumps(synthesis)
        root_cause = client.detail(run.id).result.root_cause_analysis
        assert root_cause.status == "completed" and root_cause.investigation_id == run.id
        assert root_cause.findings[0].evidence_ids == ("log:3", commit.reference, "api:line-3")
        assert commit.committed_at == datetime(2026, 1, 1, 9, tzinfo=UTC)
        assert commit.commit_sha not in json.dumps(lines) and commit.summary not in json.dumps(lines)
        assert changes["log_summary"] == "Database timeout observed"
        entry, = changes["commits"]
        assert entry["sha"] == commit.commit_sha and entry["subject"] == commit.summary
        assert "database timeout" not in json.dumps(changes)
        analysis = client.detail(run.id).result.git_analysis
        assert analysis.agent == "git" and analysis.investigation_id == run.id and analysis.status == "completed"
        assert analysis.findings[0].evidence_ids == (commit.reference,)
        payload = json.dumps(requests)
        assert "coupon=local-only" not in payload and "request-private" not in payload
        for excluded in ("synthetic-filter-marker", "local-trace-only", "historical failure", "second burst"):
            assert excluded not in payload
        evidence = client.evidence(run.id)
        assert [line.line_number for line in evidence.lines] == [2, 3]
        assert "database timeout" in evidence.lines[-1].raw_line
        report = client.detail(run.id).result.report
        final = client.detail(run.id).result.final_report
        assert final.context.investigation_id == run.id and final.context.incident_id == incident.id
        assert final.context.service_name == service.name
        assert final.assessment == "hypotheses"
        assert [section.source for section in final.sections] == ["investigator", "log", "git", "api"]
        assert final.sections[0].findings[0].evidence_ids == ("log:3", commit.reference, "api:line-3")
        assert final.next_steps == (
            "Compare pool usage with the deployment timeline", "Check connection pool metrics",
            "Compare the deployed revision", "Compare traces for checkout",
        )
        assert report.summary == "Database timeout observed"
        assert report.analyzed_line_numbers == report.hypotheses[0].line_numbers == [3]
        assert report.next_steps == ["Check connection pool metrics"]
        result, opened = [n for n in client.notifications(0) if n.incident_id == incident.id]
        assert opened.kind == NotificationKind.INCIDENT_CREATED
        assert result.kind == NotificationKind.INVESTIGATION_COMPLETED and result.investigation_id == run.id
    finally:
        client.logout()


def test_invalid_citation_produces_failure_notification(stack):
    client = DesktopApi(stack.url)
    client.login(**stack.credentials)
    try:
        _, incident, run = trigger(stack, client, "orders", INVALID_CITATION_MODEL)
        request, = requests_for(stack, run.model_name)
        assert "synthetic-filter-marker" not in json.dumps(request)
        assert run.status == "failed" and "outside the supplied evidence" in run.error_message
        assert run.result.report is None and run.result.git is None
        assert run.result.final_report is None
        failed_step, = run.result.agent_metrics.steps
        assert failed_step.stage == "log" and failed_step.status == "failed"
        assert failed_step.http_attempts == 1 and failed_step.input_tokens == 100
        assert run.result.agent_metrics.cost == failed_step.cost
        assert failed_step.cost.credits == Decimal("0.0001")
        assert client.evidence(run.id).matched_count == 2
        failed, opened = [n for n in client.notifications(0) if n.incident_id == incident.id]
        assert opened.kind == NotificationKind.INCIDENT_CREATED
        assert failed.kind == NotificationKind.INVESTIGATION_FAILED and failed.investigation_id == run.id
        assert "synthetic-filter-marker" not in failed.model_dump_json()
    finally:
        client.logout()


def test_desktop_opens_report_from_notification(stack, completed, desktop_root, monkeypatch, tmp_path):
    import tkinter as tk
    from tkinter import ttk

    from logwarden.desktop.app import Desktop

    service, _, run = completed
    ui = Desktop(desktop_root)
    errors = []
    desktop_root.report_callback_exception = lambda _, exc, tb: errors.append(exc)

    def controls(kind, parent=ui.content):
        for child in parent.winfo_children():
            if isinstance(child, kind):
                yield child
            yield from controls(kind, child)

    def click(button):
        if isinstance(button, str):
            button = next(item for item in controls(ttk.Button) if item.cget("text") == button)
        button.invoke()

        def idle():
            desktop_root.update()
            assert not errors, errors
            return not ui.busy

        wait_for("desktop request", idle, timeout=12)

    try:
        ui.address.set(stack.url)
        _, username, password = controls(ttk.Entry)
        username.insert(0, stack.credentials["username"])
        password.insert(0, stack.credentials["password"])
        click("Войти")
        assert ui.api is not None, ui.notice.get()
        before = ui.api.unread_count()
        click(ui.notifications.button)
        table, = controls(ttk.Treeview)
        target, = [
            row for row in table.get_children()
            if table.item(row, "values")[:3] == ("Новое", "Расследование завершено", service.name)
        ]
        table.selection_set(target)
        click("Открыть")
        report, = controls(tk.Text)
        content = report.get("1.0", "end")
        assert f"Итог расследования · {service.name}" in content
        assert content.count("Что проверить дальше") == 1
        assert "Выполнение агентов" in content and "HTTP-попыток 4 из 4" in content
        assert "токены на входе 400, на выходе 15" in content
        assert "Учтено выходных токенов с резервом 60 из 4096" in content
        used = sum(step.input_bytes for step in run.result.agent_metrics.steps)
        assert f"Объём запросов {used} из 131072 байт" in content
        assert "Общий лимит времени OpenRouter 90 с" in content
        assert "OpenRouter · 0,001 кред." in content
        assert "Бюджет расследования с резервом · 0,001 из 0,1 кред." in content
        assert "Суточный бюджет установки (UTC) · 2 кред." in content
        assert "Месячный бюджет установки (UTC) · 20 кред." in content
        assert "0,0004 кред." in content
        assert all(content.count(step) == 1 for step in run.result.final_report.next_steps)
        assert all(content.count(section.summary) == 1 for section in run.result.final_report.sections)
        assert run.result.report.summary in content
        synthesis = report.get("1.0", "end").split(run.result.report.summary)[0]
        assert run.result.root_cause_analysis.summary in synthesis
        assert "Compare pool usage with the deployment timeline" in synthesis
        assert run.result.git.commits[0].commit_sha[:12] in synthesis
        assert "POST /checkout/{id}" in synthesis and "Строка 3" in synthesis
        assert run.result.git_analysis.summary in report.get("1.0", "end")
        assert run.result.git.commits[0].commit_sha[:12] in report.get("1.0", "end")
        assert "Compare the deployed revision" in report.get("1.0", "end")
        assert "POST /checkout/{id}" in report.get("1.0", "end")
        assert run.result.api_analysis.summary in report.get("1.0", "end")
        assert "Compare traces for checkout" in report.get("1.0", "end")
        assert report.tag_ranges("line-3")

        def select_file(**options):
            return str(tmp_path / options["initialfile"])

        monkeypatch.setattr("logwarden.desktop.app.filedialog.asksaveasfilename", select_file)
        click("Сохранить Markdown")
        click("Сохранить JSON")
        markdown = (tmp_path / f"logwarden-{run.id}.md").read_text(encoding="utf-8")
        assert "`api:line-3`" in markdown and "`log:3`" in markdown
        assert run.result.git.commits[0].commit_sha in markdown
        assert run.result.root_cause_analysis.summary in markdown
        exported = json.loads((tmp_path / f"logwarden-{run.id}.json").read_text(encoding="utf-8"))
        assert exported == run.result.final_report.model_dump(mode="json")
        assert "agent_metrics" not in exported and "log_analyst_v2" not in markdown
        assert ui.api.unread_count() == before - 1
        assert all(item.investigation_id != run.id for item in ui.api.notifications(0, unread_only=True))
        click("Открыть снимок")
        snapshot, = controls(tk.Text)
        third_line, = [line for line in snapshot.get("1.0", "end").splitlines() if line.startswith("3    ")]
        assert "database timeout" in third_line
        click(ui.server)
        assert ui.api is None
    finally:
        ui.close()
