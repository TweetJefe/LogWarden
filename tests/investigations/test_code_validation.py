import json
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from logwarden.evidence.code import CodeContext, CodeLocation
from logwarden.evidence.schemas import GitContext
from logwarden.evidence.stack_trace import parse_stack_trace
from logwarden.investigations.agents.contracts import AgentStatus, Analyst, CodeAnalysisDraft
from logwarden.investigations.exceptions import ReportNotFoundError
from logwarden.investigations.schemas import GitRevision, InvestigationDetail
from logwarden.investigations.service import InvestigationService
from logwarden.investigations.workflow import run_investigation
from logwarden.services.schemas import DeploymentCreate
from tests.support.reports import SHA, draft, snapshot, synthesis

pytestmark = pytest.mark.anyio
FRAME = 'File "src/db.py", line 12, in acquire'
OTHER = "a" * 40


@pytest.fixture
def case():
    logs = snapshot([("ERROR", "Checkout failed")])
    line, = logs.lines
    line.raw_line = json.dumps({**json.loads(line.raw_line), "stack_trace": FRAME})
    now = logs.window_start
    logs.window_start -= timedelta(minutes=5)
    logs.window_end += timedelta(minutes=5)
    logs.git_context = GitContext(
        git_repository="app", deployment=DeploymentCreate(commit_sha=SHA, deployed_at=now),
    )
    location = CodeLocation(
        path="src/db.py", start_line=10, line_number=12, end_line=12, log_line_numbers=(1,),
        preview=("def acquire():", "", "    return pool.wait()"),
    )
    return logs, CodeContext(commit_sha=SHA, deployed_at=now, status="available", locations=(location,))


def answer(index=1):
    return CodeAnalysisDraft(
        summary="The checkout may wait.", next_steps=["Check timeouts."],
        hypotheses=[dict(explanation="Pool contention", confidence="low", citations=[
            dict(snippet_id=index, line_number=12), dict(snippet_id=index, line_number=12),
        ])],
    )


@pytest.mark.parametrize("change", [
    "no_deployment", "different_sha", "different_release", "wrong_path", "wrong_frame",
    "missing_log", "no_trace", "previous_release", "wrong_service", "outside_window",
])
async def test_unrelated_source_never_reaches_model_or_synthesis(case, change):
    logs, code = case
    line, = logs.lines
    location, = code.locations
    if change == "no_deployment":
        logs.git_context = None
    elif change == "different_sha":
        code = code.model_copy(update={"commit_sha": OTHER})
    elif change == "different_release":
        code = code.model_copy(update={"deployed_at": code.deployed_at - timedelta(seconds=1)})
    elif change == "wrong_path":
        code = code.model_copy(update={"locations": (location.model_copy(update={"path": "othersrc/db.py"}),)})
    elif change == "missing_log":
        code = code.model_copy(update={"locations": (location.model_copy(update={"log_line_numbers": (1, 7)}),)})
    else:
        changes = {
            "no_trace": {"stack_trace": None},
            "wrong_frame": {"stack_trace": FRAME.replace("12", "11")},
            "previous_release": {"timestamp": (code.deployed_at - timedelta(seconds=1)).isoformat()},
            "wrong_service": {"service_name": "other"},
            "outside_window": {"timestamp": (logs.window_end + timedelta(seconds=1)).isoformat()},
        }
        line.raw_line = json.dumps({**json.loads(line.raw_line), **changes[change]})
    analyze = AsyncMock(return_value=answer())
    compare = AsyncMock()
    state = await run_investigation(
        logs, AsyncMock(return_value=draft(1)), code_context=code, code_analyzer=analyze, root_cause_analyzer=compare,
    )
    analyze.assert_not_awaited()
    compare.assert_not_awaited()
    assert not state.cited_code() and not state.for_agent(Analyst.CODE).evidence
    assert next(item for item in state.results if item.agent == Analyst.CODE).status == AgentStatus.SKIPPED
    assert state.require_report().hypotheses


async def test_unverified_location_keeps_other_snippet_ids_stable(case):
    logs, code = case
    location, = code.locations
    invalid = location.model_copy(update={"path": "other/db.py", "preview": ("hidden()", "", "hidden()")})
    code = code.model_copy(update={"locations": (invalid, location)})
    analyze = AsyncMock(return_value=answer(2))
    state = await run_investigation(logs, AsyncMock(return_value=draft(1)), code_context=code, code_analyzer=analyze)
    payload, = analyze.await_args.args
    snippet, = json.loads(payload)["code_context"]["snippets"]
    assert snippet["snippet_id"] == 2 and "hidden()" not in payload
    row, = state.cited_code()
    assert row.reference == f"code:{SHA}:2:12" and row.path == location.path


@pytest.fixture
async def detail(case):
    logs, code = case
    state = await run_investigation(
        logs, AsyncMock(return_value=draft(1)), code_context=code, code_analyzer=AsyncMock(return_value=answer()),
        root_cause_analyzer=AsyncMock(return_value=synthesis("log-1", "code-1")),
    )
    analysis = next(item for item in state.results if item.agent == Analyst.CODE)
    detail = InvestigationDetail(
        id=logs.investigation_id, incident_id=uuid4(), status="completed", created_at=logs.window_start,
        queued_at=None, started_at=None, finished_at=None, model_provider="openrouter", model_name="vendor/model",
        error_message=None, result={
            "errors": [], "analyzed_lines": 1, "report": state.report, "final_report": state.final_report,
            "code_analysis": analysis, "root_cause_analysis": state.root_cause_analysis,
            "git_revision": GitRevision(status="verified", commit_sha=SHA, deployed_at=code.deployed_at),
            "code_context": code, "stack_traces": [parse_stack_trace(FRAME, 1)],
            "verified_code_evidence": state.cited_code(),
        },
    )
    raw = detail.model_dump_json()
    assert "pool.wait()" not in raw and "def acquire()" not in raw
    return InvestigationDetail.model_validate_json(raw)


async def test_round_trip_only_retains_cited_lines_and_deduplicates(detail):
    report = detail.exportable_report
    assert report is not None
    row, = detail.result.verified_code_evidence
    assert row.reference == f"code:{SHA}:1:12"
    assert not detail.result.code_context.locations[0].preview
    assert row.reference in detail.result.root_cause_analysis.findings[0].evidence_ids


@pytest.mark.parametrize("change", [
    "path", "sha", "line", "duplicate", "missing", "no_trace", "revision", "other_investigation",
    "wrong_location", "wrong_root_cause", "swapped_finding", "swapped_synthesis", "confidence",
])
async def test_inconsistent_saved_source_blocks_export(detail, change):
    raw = detail.model_dump(mode="json")
    result = raw["result"]
    row, = result["verified_code_evidence"]
    sections = {section["source"]: section for section in result["final_report"]["sections"]}
    if change == "path":
        row["path"] = "elsewhere/db.py"
    elif change == "sha":
        row["commit_sha"] = OTHER
    elif change == "line":
        row["line_number"] = 11
    elif change == "duplicate":
        result["verified_code_evidence"].append(row)
    elif change == "missing":
        result["verified_code_evidence"] = []
    elif change == "no_trace":
        result["stack_traces"] = []
    elif change == "revision":
        result["git_revision"]["status"] = "unknown"
    elif change == "other_investigation":
        result["code_analysis"]["investigation_id"] = str(uuid4())
    elif change == "wrong_location":
        result["code_context"]["locations"][0]["log_line_numbers"] = [42]
    elif change == "wrong_root_cause":
        sections["investigator"]["findings"][0]["evidence_ids"] = ["log:1", f"code:{SHA}:1:10"]
    elif change == "swapped_synthesis":
        sections["investigator"]["findings"][0]["explanation"] = "Different hypothesis"
    elif change == "confidence":
        sections["code"]["findings"][0]["confidence"] = "high"
    elif change == "swapped_finding":
        sections["code"]["findings"][0]["explanation"] = "Different hypothesis"
    assert InvestigationDetail.model_validate(raw).exportable_report is None


async def test_previous_reports_keep_structural_checks_without_source_text(detail):
    raw = detail.model_dump(mode="json")
    del raw["result"]["verified_code_evidence"]
    assert InvestigationDetail.model_validate(raw).exportable_report is not None
    raw["result"]["code_context"]["locations"][0]["end_line"] = 11
    assert InvestigationDetail.model_validate(raw).exportable_report is None


async def test_api_withholds_corrupted_analysis_and_preserves_log_findings(detail):
    repository = MagicMock()
    repository.get_by_id = AsyncMock(return_value=detail)
    service = InvestigationService(repository, MagicMock(), MagicMock())
    assert await service.get_report(detail.id) == detail.result.final_report
    detail.result.verified_code_evidence = ()
    response = await service.get_by_id(detail.id)
    assert response.result.final_report is None and response.result.root_cause_analysis is None
    assert response.result.code_analysis.status == AgentStatus.FAILED and not response.result.code_analysis.findings
    assert response.result.report.hypotheses == detail.result.report.hypotheses
    with pytest.raises(ReportNotFoundError):
        await service.get_report(detail.id)
    assert detail.result.final_report and detail.result.code_analysis.findings
