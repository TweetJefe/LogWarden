from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from logwarden.evidence.items import ApiEvidence
from logwarden.investigations.agents.contracts import AgentStatus, Analyst, ApiAnalysisDraft
from logwarden.investigations.state import InvestigationState
from logwarden.investigations.workflow import run_investigation
from logwarden.reports.agent import ReportWriterAgent
from tests.test_ai_report import draft, snapshot
from tests.test_investigator import SHA, investigate, synthesis

pytestmark = pytest.mark.anyio


async def test_report_preserves_source_and_confidence_without_reordering_findings():
    analyze = AsyncMock(return_value=synthesis("log-1", "git-1"))
    state = await investigate(analyze)
    analyze.assert_awaited_once()
    report = state.final_report
    assert report.context == state.context
    assert report.assessment == "hypotheses"
    rca, logs, git = report.sections
    assert [rca.source, logs.source, git.source] == ["investigator", Analyst.LOG, Analyst.GIT]
    assert rca.findings[0].evidence_ids == ("log:1", f"git:{SHA}")
    assert rca.findings[0].confidence == "low"
    assert logs.findings[0].evidence_ids == ("log:1",)
    assert git.findings[0].evidence_ids == (f"git:{SHA}",)
    assert report.next_steps == ("Check pool usage", draft(1).next_steps[0], "Check release")
    assert ReportWriterAgent.run(state.context, state.results[::-1], state.root_cause_analysis) == report
    assert InvestigationState.model_validate_json(state.model_dump_json()) == state
    for excluded in ("raw subject", "raw message", "app.jsonl"):
        assert excluded not in report.model_dump_json()


async def test_report_deduplicates_steps_preserving_first_spelling():
    logs = draft(1)
    logs.next_steps = ["check   POOL usage", "Check RELEASE", "Inspect traces"]
    state = await investigate(AsyncMock(return_value=synthesis("git-1", "log-1")), logs=logs)
    assert state.final_report.next_steps == ("Check pool usage", "Check RELEASE", "Inspect traces")
    assert state.report.next_steps == logs.next_steps


async def test_synthesis_failure_leaves_individual_findings():
    state = await investigate(AsyncMock(side_effect=RuntimeError("private response")))
    logs, git, failed = state.final_report.sections
    assert logs.findings and git.findings
    assert failed.source == "investigator" and failed.status == AgentStatus.FAILED
    assert not failed.findings
    assert state.final_report.assessment == "hypotheses"
    assert "private response" not in state.final_report.model_dump_json()


async def test_without_usable_evidence_returns_guidance_and_no_hypotheses():
    analyze = AsyncMock()
    state = await run_investigation(snapshot([]), analyze)
    analyze.assert_not_awaited()
    report = state.final_report
    assert report.assessment == "insufficient_evidence"
    log, = report.sections
    assert log.source == Analyst.LOG and log.status == AgentStatus.SKIPPED
    assert not log.findings and report.next_steps == tuple(state.report.next_steps)


async def test_api_findings_survive_empty_log_hypotheses():
    evidence = snapshot([("ERROR", "timeout")])
    logs = draft(1).model_copy(update={"assessment": "insufficient_evidence", "hypotheses": []})
    row = ApiEvidence(
        request_id="line-1", line_number=1, timestamp=evidence.window_start,
        method="GET", route="/billing", status_code=500,
    )
    api = ApiAnalysisDraft(
        summary="Request failed", next_steps=["Inspect metrics"],
        hypotheses=[dict(explanation="Dependency unavailable", confidence="medium", line_numbers=[1])],
    )
    state = await run_investigation(
        evidence, AsyncMock(return_value=logs), api_evidence=(row,), api_analyzer=AsyncMock(return_value=api),
    )
    assert state.report.assessment == "insufficient_evidence"
    assert state.final_report.assessment == "hypotheses"
    assert state.final_report.sections[1].findings[0].evidence_ids == (row.reference,)


@pytest.mark.parametrize("change", ["reference", "confidence", "context", "recommendation", "missing_section"])
async def test_restored_final_report_must_match_validated_sources(change):
    state = await investigate(None)
    data = state.model_dump(mode="json")
    report = data["final_report"]
    if change == "reference":
        report["sections"][0]["findings"][0]["evidence_ids"] = ["log:2"]
    elif change == "confidence":
        report["sections"][0]["findings"][0]["confidence"] = "high"
    elif change == "context":
        report["context"]["investigation_id"] = str(uuid4())
    elif change == "recommendation":
        report["next_steps"].append("Unsupported recommendation")
    else:
        report["sections"].pop()
    with pytest.raises(ValidationError, match="validated investigation results"):
        InvestigationState.model_validate(data)
