import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from logwarden.evidence.code import CodeContext, CodeLocation
from logwarden.investigations.agents.code_analyst import (
    MAX_CODE_PAYLOAD_BYTES,
    CodeAnalystAgent,
    code_evidence,
    prepare_code_payload,
)
from logwarden.investigations.agents.contracts import (
    AgentInput,
    AgentStatus,
    Analyst,
    CodeAnalysisDraft,
    InvestigationContext,
)
from logwarden.investigations.exceptions import AttemptLimitExceeded, ProviderQuotaError, ReportGenerationError

pytestmark = pytest.mark.anyio
NOW = datetime(2026, 1, 2, tzinfo=UTC)
SHA = "a" * 40
SUMMARY = "Connection checkout timed out"


def location(path="src/db.py", lines=("def query():", "", "    return pool.wait()")):
    return CodeLocation(
        path=path, line_number=12, start_line=10, end_line=9 + len(lines),
        preview=lines, log_line_numbers=(82,), changed_in_deployment=True,
    )


def context(*locations):
    return CodeContext(commit_sha=SHA, deployed_at=NOW, status="available", locations=locations)


def agent_input(code):
    return AgentInput(
        context=InvestigationContext(
            investigation_id=uuid4(), service_name="private-service",
            window_start=NOW - timedelta(minutes=5), window_end=NOW + timedelta(minutes=5),
        ),
        agent=Analyst.CODE, evidence=code_evidence(code),
    )


def draft(*citations):
    return CodeAnalysisDraft(
        summary="The checkout may be waiting for capacity.",
        hypotheses=[{
            "explanation": "A synchronous wait could block progress.",
            "confidence": "medium",
            "citations": [{"snippet_id": index, "line_number": line} for index, line in citations],
        }] if citations else [],
        next_steps=["Measure acquisition latency."],
    )


async def test_minimal_payload_and_stable_references_for_overlapping_line_numbers():
    code = context(location("src/secrets.py"), location("src/db.py"), location("other/db.py"))
    data = agent_input(code)
    analyze = AsyncMock(return_value=draft((2, 12), (3, 12), (2, 12)))
    result = await CodeAnalystAgent(analyze, code).run(data, log_summary=SUMMARY)
    result.validate_for(data)
    assert result.status == AgentStatus.COMPLETED and result.agent == Analyst.CODE
    assert result.findings[0].evidence_ids == (f"code:{SHA}:2:12", f"code:{SHA}:3:12")
    text, = analyze.await_args.args
    body = json.loads(text)
    assert set(body) == {"code_context", "log_summary"} and body["log_summary"] == SUMMARY
    assert "private-service" not in text and "src/" not in text and "other/" not in text
    assert "secrets" not in text and "log_line_numbers" not in text
    first, second = body["code_context"]["snippets"]
    assert first["snippet_id"] == 2 and second["snippet_id"] == 3
    assert first["start_line"] == 10 and first["line_number"] == 12
    assert first["lines"][2] == "    return pool.wait()"
    assert "pool.wait()" not in data.model_dump_json() + result.model_dump_json()


@pytest.mark.parametrize("code", [
    None, context(), context(location()).model_copy(update={"status": "unavailable"}),
    context(location()).model_copy(update={"deployed_at": NOW + timedelta(seconds=1)}),
    context(location("../db.py")), context(location("src/db.py", ("pass", "", "password = 'x'"))),
    context(location().model_copy(update={"preview": ()})),
    context(location().model_copy(update={"end_line": 14})),
    context(location().model_copy(update={"log_line_numbers": ()})),
])
async def test_skips_when_no_eligible_code(code):
    analyze = AsyncMock()
    result = await CodeAnalystAgent(analyze, code).run(agent_input(code), log_summary=SUMMARY)
    assert result.status == AgentStatus.SKIPPED
    analyze.assert_not_awaited()


@pytest.mark.parametrize("summary", [None, " ", "Authorization: Basic abc123"])
async def test_unsafe_or_empty_summary_never_reaches_model(summary):
    code = context(location())
    analyze = AsyncMock()
    result = await CodeAnalystAgent(analyze, code).run(agent_input(code), log_summary=summary)
    assert result.status == AgentStatus.SKIPPED
    analyze.assert_not_awaited()


async def test_rejects_other_agent_and_missing_or_wrong_revision_evidence():
    code = context(location())
    analyze = AsyncMock()
    agent = CodeAnalystAgent(analyze, code)
    with pytest.raises(ValueError, match="code analyst"):
        await agent.run(AgentInput(context=agent_input(code).context, agent=Analyst.API, evidence=()), log_summary=SUMMARY)
    for data in (
        agent_input(None),
        agent_input(context(location("other/db.py"))),
        agent_input(code.model_copy(update={"commit_sha": "b" * 40})),
    ):
        assert (await agent.run(data, log_summary=SUMMARY)).status == AgentStatus.SKIPPED
    analyze.assert_not_awaited()


@pytest.mark.parametrize("citation", [(1, 11), (1, 9), (1, 13), (2, 12)])
async def test_rejects_whole_finding_on_blank_or_unknown_citation(citation):
    code = context(location())
    analyze = AsyncMock(return_value=draft((1, 12), citation))
    result = await CodeAnalystAgent(analyze, code).run(agent_input(code), log_summary=SUMMARY)
    assert result.status == AgentStatus.FAILED and not result.findings


async def test_references_are_restricted_to_snippets_within_utf8_budget():
    lines = (chr(0x754C) * 200,) * 6
    code = context(*(location(f"src/db{i}.py", lines) for i in range(8)))
    data = agent_input(code)
    text, refs = prepare_code_payload(data, code, SUMMARY)
    assert 0 < len(text.encode("utf-8")) <= MAX_CODE_PAYLOAD_BYTES
    assert (1, 12) in refs and (8, 12) not in refs
    result = await CodeAnalystAgent(AsyncMock(return_value=draft((8, 12))), code).run(data, log_summary=SUMMARY)
    assert result.status == AgentStatus.FAILED


async def test_insufficient_evidence_is_valid_and_sensitive_output_is_discarded():
    code = context(location())
    analyze = AsyncMock(side_effect=[draft(), draft((1, 12)).model_copy(update={"summary": "password=private"})])
    agent = CodeAnalystAgent(analyze, code)
    result = await agent.run(agent_input(code), log_summary=SUMMARY)
    assert result.status == AgentStatus.COMPLETED and not result.findings
    failed = await agent.run(agent_input(code), log_summary=SUMMARY)
    assert failed.status == AgentStatus.FAILED and "private" not in failed.model_dump_json()


@pytest.mark.parametrize(("error", "status", "limited"), [
    (AttemptLimitExceeded(retry=False), AgentStatus.SKIPPED, False),
    (ProviderQuotaError(429), AgentStatus.FAILED, True),
    (ReportGenerationError("private response"), AgentStatus.FAILED, False),
    (TimeoutError(), AgentStatus.FAILED, False),
])
async def test_agent_failure_and_quota_handling(error, status, limited):
    code = context(location())
    result = await CodeAnalystAgent(AsyncMock(side_effect=error), code).run(agent_input(code), log_summary=SUMMARY)
    assert result.status == status and result.quota_limited == limited
    assert not result.findings and "private" not in result.model_dump_json()


async def test_citations_require_positive_integer_ids():
    with pytest.raises(ValidationError):
        draft((True, 12))
    with pytest.raises(ValidationError):
        draft((1, 0))
