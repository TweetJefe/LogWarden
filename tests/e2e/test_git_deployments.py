import json
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from logwarden.desktop.api import DesktopApi
from logwarden.detection.schemas import RuleCreate
from logwarden.incidents.schemas import IncidentCreate
from logwarden.investigations.schemas import InvestigationCreate
from logwarden.services.schemas import ServiceCreate, ServiceUpdate
from tests.e2e.helpers import wait_for, wait_for_run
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
