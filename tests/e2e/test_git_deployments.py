import json
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from logwarden.desktop.api import DesktopApi
from logwarden.detection.schemas import RuleCreate
from logwarden.incidents.schemas import IncidentCreate
from logwarden.investigations.schemas import InvestigationCreate
from logwarden.model_profiles.schemas import ProfileCreate
from logwarden.providers.schemas import ProviderCreate
from logwarden.services.schemas import ServiceCreate, ServiceUpdate
from tests.e2e.helpers import requests_for, wait_for, wait_for_run
from tests.e2e.model_server import REPORT_MODEL
from tests.support.git_history import build_history

WHEN = datetime(2026, 1, 2, 12, tzinfo=UTC)


@pytest.fixture
def desktop(stack):
    client = DesktopApi(stack.url)
    client.login(**stack.credentials)
    try:
        yield client
    finally:
        client.logout()


def history(stack, name):
    path = stack.workspace / "repositories" / name
    build_history(path, [
        (WHEN - timedelta(hours=4), "Release A"),
        (WHEN - timedelta(hours=2), "Release B"),
    ])
    return subprocess.check_output(["git", "rev-list", "HEAD"], cwd=path, text=True).splitlines()


def deploy(desktop, service, sha, at):
    return desktop.request("POST", f"services/{service.id}/deployments", dict, json={
        "commit_sha": sha, "deployed_at": at.isoformat(),
    })


def event(name):
    return json.dumps({
        "timestamp": WHEN.isoformat(), "service_name": name, "level": "ERROR", "message": "database timeout",
    }) + "\n"


def test_automatic_investigation_uses_deployed_revision_in_the_right_environment(stack, desktop):
    head, older = history(stack, "billing-versions")
    path = stack.workspace / "pay-prod.jsonl"
    path.touch()
    service = desktop.create_service(ServiceCreate(
        name="pay", environment="production", log_path=path.name, git_repository="billing-versions",
        is_monitoring_enabled=True, auto_investigation=True,
    ))
    staging = desktop.create_service(ServiceCreate(
        name="pay", environment="staging", log_path="stage.jsonl", git_repository="billing-versions",
    ))
    deploy(desktop, staging, head, WHEN)
    deploy(desktop, service, head, WHEN + timedelta(minutes=1))
    deploy(desktop, service, older, WHEN)
    desktop.create_rule(service.id, RuleCreate(
        name="Failure", level="ERROR", threshold=1, window_seconds=60,
    ))
    wait_for("the first poll", lambda: desktop.monitoring_status(service.id).last_checked_at)
    with path.open("a", encoding="utf-8") as log:
        log.write(event(service.name))
    group, = wait_for("automatic incident", lambda: desktop.detection_groups(service.id, 0))
    run, = desktop.runs(group.incident_id, 0)
    detail = wait_for_run(desktop, run.id)
    assert detail.status == "completed" and detail.source == "automatic"
    revision = detail.result.git_revision
    assert detail.result.git_diff is None
    assert revision.status == "verified" and revision.commit_sha == older and revision.deployed_at == WHEN
    assert [item.commit_sha for item in detail.result.git.commits] == [older]
    assert subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=stack.workspace / "repositories" / "billing-versions", text=True,
    ).strip() == head


def test_manual_snapshot_pins_release_and_never_guesses_head(stack, desktop):
    head, older = history(stack, "frozen-release")
    path = stack.workspace / "ledger.jsonl"
    path.write_text(event("ledger"), encoding="utf-8")
    service = desktop.create_service(ServiceCreate(
        name="ledger", environment="production", log_path=path.name, git_repository="frozen-release",
    ))
    incident = desktop.create_incident(IncidentCreate(service_id=service.id, error_code=500, description="Timeout"))

    def capture():
        run = desktop.create_run(InvestigationCreate(
            incident_id=incident.id, model_provider="local", model_name="log-errors",
        ))
        saved = desktop.request("PUT", f"investigations/{run.id}/evidence", dict, params={"occurred_at": WHEN.isoformat()})
        assert "git_context" not in saved
        return run

    def finish(run):
        desktop.start(run.id)
        detail = wait_for_run(desktop, run.id)
        assert detail.status == "completed" and detail.result.analyzed_lines == 1
        return detail.result

    deploy(desktop, service, head, WHEN + timedelta(minutes=1))
    unknown = capture()
    deploy(desktop, service, older, WHEN - timedelta(minutes=5))
    desktop.update_service(service.id, ServiceUpdate(git_repository="replacement"))
    pinned = capture()
    desktop.update_service(service.id, ServiceUpdate(git_repository="frozen-release"))
    deploy(desktop, service, "a" * 40, WHEN)
    desktop.update_service(service.id, ServiceUpdate(git_repository=None))
    result = finish(unknown)
    assert result.git_revision.status == "unknown" and result.git is None
    result = finish(pinned)
    assert result.git_revision.commit_sha == older and result.git_revision.status == "verified"
    assert [item.commit_sha for item in result.git.commits] == [older]
    result = finish(capture())
    assert result.git_revision.status == "unavailable" and not result.git.commits


def test_diff_uses_frozen_pair_and_only_sends_change_metadata_by_default(stack, desktop):
    repo = stack.workspace / "repositories" / "release-diff"
    build_history(
        repo, [(WHEN - timedelta(days=days), f"Version {days}") for days in (5, 4, 3)],
        trees=[{
            "src/db.py": f"def configure(): return pool_limit({n})\n".encode(),
            "src/main.py": b"db.configure()\n",
        } for n in (30, 2, 20)],
    )
    base, target, head = subprocess.check_output(
        ["git", "rev-list", "--reverse", "HEAD"], cwd=repo, text=True,
    ).splitlines()
    path = stack.workspace / "diff.jsonl"
    path.write_text(json.dumps({
        "timestamp": WHEN.isoformat(), "service_name": "diff", "level": "ERROR", "message": "database timeout",
        "stack_trace": 'File "/opt/db.py", line 1, in configure',
        "status_code": 500, "method": "POST", "route": "/checkout",
    }), encoding="utf-8")
    service = desktop.create_service(ServiceCreate(
        name="diff", environment="production", log_path=path.name, git_repository=repo.name,
    ))
    incident = desktop.create_incident(IncidentCreate(service_id=service.id, error_code=500, description="Timeout"))
    deploy(desktop, service, base, WHEN - timedelta(minutes=10))
    deploy(desktop, service, target, WHEN - timedelta(minutes=1))
    deploy(desktop, service, head, WHEN + timedelta(minutes=1))
    run = desktop.create_run(InvestigationCreate(
        incident_id=incident.id, model_provider="openrouter", model_name=REPORT_MODEL,
    ))
    desktop.request("PUT", f"investigations/{run.id}/evidence", dict, params={"occurred_at": WHEN.isoformat()})
    deploy(desktop, service, head, WHEN - timedelta(minutes=5))
    desktop.start(run.id)
    detail = wait_for_run(desktop, run.id)
    assert detail.status == "completed", detail.error_message
    result = desktop.detail(run.id).result
    diff = result.git_diff
    assert diff.status == "available" and (diff.base_sha, diff.target_sha) == (base, target)
    file, = diff.files
    assert file.path == "src/db.py" and file.hunks[0].new_start == 1
    assert result.code_context.commit_sha == target
    location, = result.code_context.locations
    assert location.path == file.path and location.changed_in_deployment is True
    assert location.log_line_numbers == (1,) and location.line_number == 1
    assert "code_context" not in result.git_analysis.model_dump_json()
    assert result.code_search.status == "available" and result.code_search.commit_sha == target
    assert [(m.kind, m.path, m.line_number) for m in result.code_search.matches] == [
        ("function_definition", "src/db.py", 1), ("call", "src/main.py", 1),
    ]
    assert result.git_analysis.findings[0].evidence_ids == ("git:" + target,)
    calls = requests_for(stack, REPORT_MODEL)
    content, = [
        message["content"] for call in calls for message in call["body"]["messages"]
        if message["role"] == "user" and "deployment_diff" in message["content"]
    ]
    assert json.loads(content)["deployment_diff"]["files"][0]["file"] == "db.py"
    assert head not in content and "src/" not in content and "code_context" not in content
    assert "configure" not in json.dumps(calls) and "code_search" not in json.dumps(calls)
    assert "pool_limit" not in json.dumps(calls) and "pool_limit" not in result.model_dump_json()


@pytest.mark.parametrize(("stack", "separate"), [("code_tools", False), ("code_analyst", True)], indirect=["stack"])
def test_agent_follows_symbol_in_deployed_code_without_persisting_source(stack, desktop, separate):
    repo = stack.workspace / "repositories" / "tool-demo"
    build_history(repo, [(WHEN - timedelta(hours=2), "Deploy"), (WHEN + timedelta(hours=1), "Later")], trees=[
        {"src/db.py": b"def acquire(): return pool_limit()\n", "internal/limits.py": b"def pool_limit(): return 37\n"},
        {"internal/limits.py": b"def pool_limit(): return 42\n"},
    ])
    sha = subprocess.check_output(["git", "rev-parse", "HEAD~1"], cwd=repo, text=True).strip()
    path = stack.workspace / "tool-demo.jsonl"
    path.write_text(json.dumps({
        "timestamp": WHEN.isoformat(), "service_name": "demo", "level": "ERROR", "message": "database timeout",
        "stack_trace": 'File "/opt/db.py", line 1, in acquire',
        "status_code": 500, "method": "POST", "route": "/checkout",
    }), encoding="utf-8")
    service = desktop.create_service(ServiceCreate(
        name="demo", environment="production", log_path=path.name, git_repository=repo.name,
    ))
    incident = desktop.create_incident(IncidentCreate(service_id=service.id, error_code=500, description="Timeout"))
    deploy(desktop, service, sha, WHEN - timedelta(minutes=5))
    profiles = {}
    if separate:
        provider = desktop.create_provider(ProviderCreate(
            name="Source review", provider_type="openrouter", api_key="router-test", max_http_attempts_per_run=3,
        ))
        profile = desktop.create_model_profile(ProfileCreate(
            name="Code", model_name="vendor/reasoner", provider_id=provider.id,
        ))
        profiles["code"] = profile.id
    run = desktop.create_run(InvestigationCreate(
        incident_id=incident.id, model_provider="openrouter", model_name=REPORT_MODEL, agent_profile_ids=profiles,
    ))
    desktop.request("PUT", f"investigations/{run.id}/evidence", dict, params={"occurred_at": WHEN.isoformat()})
    desktop.start(run.id)
    detail = wait_for_run(desktop, run.id)
    assert detail.status == "completed", detail.error_message
    result = desktop.detail(run.id).result
    assert result.git_analysis.findings[0].evidence_ids == ("git:" + sha,)
    steps = {item.stage: item for item in result.agent_metrics.steps}
    step = steps["code" if separate else "git"]
    assert step.http_attempts == 3 and step.output_tokens == 45
    assert step.tool_calls == 2 and 0 < step.tool_bytes <= 4096
    assert "return 37" not in result.model_dump_json()
    calls = requests_for(stack, REPORT_MODEL)
    assert detail.agent_profile_ids == profiles
    if separate:
        ref = f"code:{sha}:1:1"
        row, = result.verified_code_evidence
        assert row.reference == ref and row.path == "src/db.py"
        assert detail.exportable_report == result.final_report
        assert "return pool_limit()" not in result.model_dump_json()
        assert result.code_analysis.findings[0].evidence_ids == (ref,)
        assert ref in result.root_cause_analysis.findings[0].evidence_ids
        assert {s.source for s in result.final_report.sections} == {"log", "api", "git", "code", "investigator"}
        assert steps["git"].http_attempts == 1 and step.model_name == "vendor/reasoner"
        assert step.provider_id == provider.id
        assert "pool_limit" not in json.dumps(calls) and "return 37" not in json.dumps(calls)
        calls = requests_for(stack, "vendor/reasoner")
        assert len(calls) == 3
        usage, = desktop.ai_usage(provider_id=provider.id).by_agent
        assert usage.stage == "code" and usage.http_attempts == 3
    else:
        assert result.code_analysis is None and "code" not in steps
    assert "return 42" not in json.dumps(calls) and "internal/" not in json.dumps(calls)
    final, = [call["body"] for call in calls if "return 37" in json.dumps(call)]
    assert final["messages"][-1]["role"] == "tool"
    assert json.loads(final["messages"][-1]["content"])["lines"] == ["def pool_limit(): return 37"]
