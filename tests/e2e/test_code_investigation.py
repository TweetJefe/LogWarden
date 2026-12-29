import json
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from logwarden.desktop.workspace import workspace_request
from logwarden.detection.schemas import RuleCreate
from logwarden.reports.models import Report
from logwarden.services.schemas import ServiceCreate
from tests.e2e.helpers import deploy, provider_calls, rotate_log, wait_for, wait_for_run
from tests.e2e.model_server import INVALID_CODE_MODEL, REPORT_MODEL
from tests.support.git_history import build_history

WHEN = datetime(2026, 1, 2, 12, tzinfo=UTC)


def releases(repo, source):
    build_history(repo, [
        (WHEN - timedelta(hours=2), "Initial pool"),
        (WHEN - timedelta(minutes=5), "Adjust pool"),
        (WHEN + timedelta(minutes=1), "Later change"),
    ], trees=[{
        source: (
            "from limits import pool_limit\nfrom pool import checkout\n\n\n"
            "def acquire():\n\n    size = pool_limit()\n"
            f"    return checkout(size, timeout={timeout})\n"
        ).encode(),
        "src/limits.py": f"def pool_limit(): return {limit}\n".encode(),
        "restricted/private.py": b"def pool_limit(): return 88668\n",
    } for timeout, limit in [(30, 40), (7, 37), (99, 42)]])
    return subprocess.check_output(
        ["git", "rev-list", "--reverse", "HEAD"], cwd=repo, text=True,
    ).splitlines()


def investigate(stack, desktop, name, *, model=REPORT_MODEL, source="src/db.py"):
    repo = stack.workspace / "repositories" / name
    base, target, head = releases(repo, source)
    path = stack.workspace / f"{name}.jsonl"

    def event(at):
        return json.dumps({
            "timestamp": at.isoformat(), "service_name": name, "level": "ERROR", "status_code": 500,
            "message": "database timeout", "method": "POST", "route": "/checkout",
            "stack_trace": f'File "{source}", line 8, in acquire\nTimeoutError: local-only-detail',
        }) + "\n"

    path.write_text(event(WHEN - timedelta(hours=2)), encoding="utf-8")
    service = desktop.create_service(ServiceCreate(
        name=name, environment="production", log_path=path.name, git_repository=repo.name,
        is_monitoring_enabled=True, auto_investigation=True, auto_openrouter_model=model,
    ))
    deploy(desktop, service, base, WHEN - timedelta(hours=1))
    deploy(desktop, service, target, WHEN - timedelta(minutes=1))
    desktop.create_rule(service.id, RuleCreate(
        name="Repeated HTTP 500", level="ERROR", status_code=500, threshold=2,
        window_seconds=60, dedup_window_seconds=300,
    ))
    wait_for("initial cursor", lambda: desktop.monitoring_status(service.id).byte_offset == path.stat().st_size)
    previous = set(stack.workspace.glob("request-*.json"))
    with path.open("a", encoding="utf-8") as log:
        log.write(event(WHEN - timedelta(seconds=1)) + event(WHEN))
    group, = wait_for("automatic incident", lambda: desktop.detection_groups(service.id, 0))
    run, = desktop.runs(group.incident_id, 0)
    detail = wait_for_run(desktop, run.id)
    assert detail.source == "automatic" and detail.status == "completed", detail.error_message
    result = detail.result
    assert result.git_revision.commit_sha == target
    assert (result.git_diff.base_sha, result.git_diff.target_sha) == (base, target)
    calls = [call["body"] for call in provider_calls(stack, exclude=previous)]
    sent = json.dumps(calls)
    for marker in (head, "timeout=99", "return 42", "88668", "local-only-detail"):
        assert marker not in sent
    assert detail.exportable_report is not None
    return service, head, detail, calls


def user_prompt(body):
    message, = [item for item in body["messages"] if item["role"] == "user"]
    return json.loads(message["content"])


@pytest.mark.parametrize("stack", ["code_analyst"], indirect=True)
def test_automatic_code_evidence_survives_rotation_and_redeployment(stack, desktop):
    service, head, detail, calls = investigate(stack, desktop, "checkout")
    result = detail.result
    target = result.git_revision.commit_sha
    code_calls = [body for body in calls if "code_context" in user_prompt(body)]
    assert len(code_calls) == 3 and len(calls) == 7
    for body in calls:
        if body in code_calls:
            context = user_prompt(body)["code_context"]
            assert context["commit_sha"] == target
            snippet, = context["snippets"]
            assert snippet["lines"][-1].strip() == "return checkout(size, timeout=7)"
        else:
            assert "pool_limit" not in json.dumps(body) and "timeout=7" not in json.dumps(body)
    read, = [body["messages"][-1] for body in code_calls if "return 37" in json.dumps(body)]
    assert read["role"] == "tool" and json.loads(read["content"])["lines"] == ["def pool_limit(): return 37"]
    step, = [item for item in result.agent_metrics.steps if item.stage == "code"]
    assert step.http_attempts == 3 and step.tool_calls == 2

    deploy(desktop, service, head, WHEN + timedelta(minutes=2))
    rotate_log(stack.workspace / service.log_path, desktop, service)

    def request(action, **options):
        return workspace_request(desktop, {"action": action, "id": str(detail.id), **options})

    data = request("run")["result"]
    row, = data["verified_code_evidence"]
    assert row["commit_sha"] == target and row["path"] == "src/db.py"
    assert (row["snippet_id"], row["line_number"]) == (1, 5)
    location, = data["code_context"]["locations"]
    assert location["changed_in_deployment"] and location["line_number"] == 8
    snapshot = request("snapshot")
    assert location["log_line_numbers"] == [line["line_number"] for line in snapshot["lines"]] == [2, 3]
    report = Report.model_validate_json(request("exportReport", format="json"))
    assert report == detail.exportable_report == Report.model_validate(data["final_report"])
    ref = f"code:{target}:1:5"
    sections = {section.source: section for section in report.sections}
    assert sections["code"].findings[0].evidence_ids == (ref,)
    assert ref in sections["investigator"].findings[0].evidence_ids
    markdown = request("exportReport", format="markdown")
    assert ref in markdown
    for marker in ("return 37", "timeout=7", "def acquire", head):
        assert marker not in json.dumps(data) and marker not in markdown


def check_partial_report(detail, calls, *, attempts):
    prompts = [user_prompt(call) for call in calls]
    synthesis, = [prompt for prompt in prompts if "findings" in prompt]
    assert {row["id"] for row in synthesis["findings"]} == {"log-1", "api-1", "git-1"}
    report = detail.exportable_report
    assert "code:" not in report.model_dump_json()
    assert {section.source for section in report.sections if section.findings} == {
        "log", "api", "git", "investigator",
    }
    assert sum("code_context" in prompt for prompt in prompts) == attempts
    steps = {item.stage: item for item in detail.result.agent_metrics.steps}
    if attempts == 0:
        assert "code" not in steps
        assert detail.result.code_analysis is None
        assert detail.result.verified_code_evidence is None
    else:
        assert detail.result.verified_code_evidence == ()
        assert steps["code"].http_attempts == attempts and steps["code"].status == "failed"
    return steps


@pytest.mark.parametrize("stack", ["code_analyst"], indirect=True)
def test_blank_line_citation_is_rejected_before_synthesis(stack, desktop):
    _, _, detail, calls = investigate(stack, desktop, "blank", model=INVALID_CODE_MODEL)
    steps = check_partial_report(detail, calls, attempts=3)
    assert not steps["code"].limit_blocked
    assert "citations" in detail.result.code_analysis.summary


@pytest.mark.parametrize("stack", ["code_analyst"], indirect=True)
def test_denied_source_skips_code_requests(stack, desktop):
    _, _, detail, calls = investigate(stack, desktop, "blocked", source="restricted/db.py")
    check_partial_report(detail, calls, attempts=0)
    assert detail.result.code_context.status == "available"
    assert detail.result.code_context.locations == ()
    assert "pool_limit" not in json.dumps(calls) and "timeout=7" not in json.dumps(calls)


@pytest.mark.parametrize("stack", ["code_limited"], indirect=True)
def test_code_budget_blocks_followup_without_blocking_synthesis(stack, desktop):
    _, _, detail, calls = investigate(stack, desktop, "limited")
    steps = check_partial_report(detail, calls, attempts=1)
    assert steps["code"].limit_blocked
    assert "return 37" not in json.dumps(calls)
