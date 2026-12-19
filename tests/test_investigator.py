import asyncio
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from logwarden.evidence.items import GitEvidence
from logwarden.investigations.agents.contracts import AgentStatus, GitAnalysisDraft, RootCauseDraft
from logwarden.investigations.agents.investigator import MAX_PAYLOAD_BYTES, InvestigatorAgent, prepare_findings
from logwarden.investigations.state import InvestigationState
from logwarden.investigations.workflow import run_investigation
from tests.test_ai_report import draft, snapshot

pytestmark = pytest.mark.anyio
SHA = "b" * 40


def synthesis(*ids):
    return RootCauseDraft(
        summary="Possible pool issue",
        hypotheses=[dict(explanation="Pool saturation", confidence="low", finding_ids=ids)] if ids else [],
        next_steps=["Check pool usage"],
    )


async def investigate(analyzer, *, git_explanation="Pool settings changed", logs=None):
    evidence = snapshot([("ERROR", "raw message"), ("ERROR", "other message")])
    commit = GitEvidence(commit_sha=SHA, summary="raw subject", committed_at=evidence.window_start)
    git = GitAnalysisDraft(
        summary="Changes found", next_steps=["Check release"],
        hypotheses=[dict(explanation=git_explanation, confidence="low", commit_shas=[SHA])],
    )
    return await run_investigation(
        evidence, AsyncMock(return_value=logs or draft(1)),
        git_evidence=(commit,), git_analyzer=AsyncMock(return_value=git), root_cause_analyzer=analyzer,
    )


async def test_synthesis_uses_only_findings_and_restores_references():
    analyze = AsyncMock(return_value=synthesis("log-1", "git-1", "log-1"))
    state = await investigate(analyze)
    analyze.assert_awaited_once()
    payload, = analyze.await_args.args
    entries = json.loads(payload)["findings"]
    assert {item["id"] for item in entries} == {"log-1", "git-1"}
    assert all(set(item) == {"id", "analyst", "confidence", "explanation"} for item in entries)
    for excluded in (SHA, "raw message", "raw subject", str(state.context.investigation_id)):
        assert excluded not in payload
    analysis = state.root_cause_analysis
    assert analysis.status == AgentStatus.COMPLETED
    assert analysis.findings[0].evidence_ids == ("log:1", f"git:{SHA}")
    assert InvestigationState.model_validate_json(state.model_dump_json()) == state


async def test_without_synthesis_preserves_original_report():
    state = await investigate(None)
    assert state.root_cause_analysis is None
    assert state.require_report().summary == draft(1).summary


async def test_skip_when_missing_second_analyst_or_filtered():
    unused = AsyncMock()
    filtered = await investigate(unused, git_explanation="password=private")
    alone = await run_investigation(
        snapshot([("ERROR", "timeout")]), AsyncMock(return_value=draft(1)), root_cause_analyzer=unused,
    )
    unused.assert_not_awaited()
    for state in (alone, filtered):
        assert state.root_cause_analysis.status == AgentStatus.SKIPPED
        assert state.require_report().summary == draft(1).summary


async def test_no_supported_link_can_return_empty_findings():
    state = await investigate(AsyncMock(return_value=synthesis()))
    assert state.root_cause_analysis.status == AgentStatus.COMPLETED
    assert not state.root_cause_analysis.findings
    assert state.root_cause_analysis.next_steps == ("Check pool usage",)


@pytest.mark.parametrize("ids", [("log-1", "git-2"), ("log-1", "log-1"), ("log-1", "log-2")])
async def test_unknown_or_single_source_hypothesis_preserves_analysts(ids):
    logs = draft(1)
    logs.hypotheses.append(draft(2).hypotheses[0])
    state = await investigate(AsyncMock(return_value=synthesis(*ids)), logs=logs)
    assert state.root_cause_analysis.status == AgentStatus.FAILED
    assert not state.root_cause_analysis.findings
    assert len(state.require_report().hypotheses) == 2
    assert all(result.status == AgentStatus.COMPLETED for result in state.results)


@pytest.mark.parametrize("error", [TimeoutError, RuntimeError])
async def test_provider_failure_preserves_report_and_omits_exception_text(error, caplog):
    state = await investigate(AsyncMock(side_effect=error("private provider details")))
    assert state.root_cause_analysis.status == AgentStatus.FAILED
    assert state.require_report().summary == draft(1).summary
    assert "private provider details" not in state.model_dump_json() + caplog.text


async def test_cancellation_propagates():
    state = await investigate(None)
    with pytest.raises(asyncio.CancelledError):
        await InvestigatorAgent(AsyncMock(side_effect=asyncio.CancelledError)).run(state)


async def test_state_rejects_foreign_or_uncited_evidence():
    state = await investigate(AsyncMock(return_value=synthesis("log-1", "git-1")))
    data = state.model_dump(mode="json")
    analysis = data["root_cause_analysis"]
    analysis["investigation_id"] = str(uuid4())
    with pytest.raises(ValidationError, match="another investigation"):
        InvestigationState.model_validate(data)
    analysis["investigation_id"] = str(state.context.investigation_id)
    analysis["findings"][0]["evidence_ids"][0] = "log:2"
    with pytest.raises(ValidationError, match="outside analyst findings"):
        InvestigationState.model_validate(data)


async def test_byte_budget_and_omitted_findings_cannot_be_cited():
    logs = draft(1)
    logs.hypotheses[0].explanation = "界" * 1200
    logs.hypotheses.append(logs.hypotheses[0])
    state = await investigate(None, logs=logs, git_explanation="界" * 1200)
    payload, selected = prepare_findings(state)
    assert len(payload.encode("utf-8")) <= MAX_PAYLOAD_BYTES
    assert set(selected) == {"git-1", "log-1"}
    result = await InvestigatorAgent(AsyncMock(return_value=synthesis("log-2", "git-1"))).run(state)
    assert result.status == AgentStatus.FAILED
