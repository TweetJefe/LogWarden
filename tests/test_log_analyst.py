import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from logwarden.evidence.items import LogEvidence
from logwarden.investigations.agents.contracts import AgentInput, AgentStatus, Analyst, InvestigationContext
from logwarden.investigations.agents.log_analyst import LogAnalystAgent
from logwarden.investigations.exceptions import ReportGenerationError
from logwarden.reports.schemas import ReportDraft


pytestmark = pytest.mark.anyio
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def evidence(number, message="Database timeout"):
    return LogEvidence(line_number=number, timestamp=NOW, level="ERROR", message=message)


def agent_input(*rows, agent=Analyst.LOG):
    context = InvestigationContext(
        investigation_id=uuid4(), incident_id=uuid4(), service_name="payments",
        window_start=NOW - timedelta(minutes=5), window_end=NOW + timedelta(minutes=5),
    )
    return AgentInput(context=context, agent=agent, evidence=rows)


def draft(*citations):
    return ReportDraft(
        assessment="hypotheses" if citations else "insufficient_evidence",
        summary="Request failed",
        hypotheses=[
            {"explanation": "Possible timeout", "confidence": "medium", "line_numbers": numbers}
            for numbers in citations
        ],
        next_steps=["Check upstream latency"],
    )


async def test_log_agent_binds_each_finding_to_its_original_lines():
    data = agent_input(evidence(7), evidence(51, "HTTP 500"))
    analyze = AsyncMock(return_value=draft([51, 7, 51], [7]))
    result = await LogAnalystAgent(analyze).run(data)
    analyze.assert_awaited_once()
    assert [row["line_number"] for row in analyze.await_args.args[0]] == [7, 51]
    assert result.investigation_id == data.context.investigation_id
    assert result.agent == Analyst.LOG and result.status == AgentStatus.COMPLETED
    assert [item.evidence_ids for item in result.findings] == [("log:51", "log:7"), ("log:7",)]
    assert result.findings[0].confidence == "medium"
    assert result.next_steps == ("Check upstream latency",)
    result.validate_for(data)


async def test_completed_analysis_can_have_insufficient_evidence():
    analyze = AsyncMock(return_value=draft())
    result = await LogAnalystAgent(analyze).run(agent_input(evidence(42, "HTTP 500")))
    assert result.status == AgentStatus.COMPLETED and not result.findings
    assert result.summary == "Request failed" and result.next_steps


@pytest.mark.parametrize("agent", [Analyst.GIT, Analyst.API])
async def test_log_agent_rejects_other_sources_before_calling_model(agent):
    analyze = AsyncMock()
    with pytest.raises(ValueError, match="log analyst"):
        await LogAnalystAgent(analyze).run(agent_input(agent=agent))
    analyze.assert_not_awaited()


@pytest.mark.parametrize("rows", [
    [evidence(1, "password=filtered")],
    [evidence(n) for n in range(1, 22)],
    [evidence(n, "a" * 600) for n in range(1, 15)],
], ids=["sensitive", "too-many-lines", "too-many-bytes"])
async def test_direct_call_rejects_unprepared_input(rows):
    analyze = AsyncMock()
    with pytest.raises(ReportGenerationError):
        await LogAnalystAgent(analyze).run(agent_input(*rows))
    analyze.assert_not_awaited()


@pytest.mark.parametrize("unknown", [1, 10**160])
async def test_one_unknown_citation_invalidates_entire_analysis(unknown):
    analyze = AsyncMock(return_value=draft([7], [7, unknown]))
    with pytest.raises(ReportGenerationError, match="outside the supplied evidence"):
        await LogAnalystAgent(analyze).run(agent_input(evidence(7)))
    analyze.assert_awaited_once()


async def test_timeout_and_cancellation_remain_distinct():
    data = agent_input(evidence(7))
    with pytest.raises(ReportGenerationError, match="timed out"):
        await LogAnalystAgent(AsyncMock(side_effect=TimeoutError)).run(data)
    with pytest.raises(asyncio.CancelledError):
        await LogAnalystAgent(AsyncMock(side_effect=asyncio.CancelledError)).run(data)
