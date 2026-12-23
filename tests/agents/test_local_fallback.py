import json
from dataclasses import replace
from decimal import Decimal
from functools import partial
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from logwarden.core.config import Settings
from logwarden.investigations.agents.log_analyst import analyze_logs
from logwarden.investigations.cost_budget import CostBudget
from logwarden.investigations.exceptions import (
    DailyCostLimitExceeded,
    MonthlyCostLimitExceeded,
    ProviderQuotaError,
    ReportGenerationError,
)
from logwarden.investigations.metrics import AnalysisTrace, Stage
from logwarden.providers.budgets import ConnectionLimits
from logwarden.investigations.workflow import run_investigation
from tests.agents.provider import agent_model
from tests.support.reports import draft, snapshot

pytestmark = pytest.mark.anyio
analyze = partial(analyze_logs, model=agent_model())


def test_local_fallback_config(monkeypatch):
    monkeypatch.delenv("OPENROUTER_LOCAL_FALLBACK", raising=False)
    assert Settings(_env_file=None, database_url="test").openrouter_local_fallback is True
    monkeypatch.setenv("OPENROUTER_LOCAL_FALLBACK", "false")
    assert Settings(_env_file=None, database_url="test").openrouter_local_fallback is False


@pytest.mark.parametrize("status, attempts, reason", [(402, 1, "openrouter_credits"), (429, 3, "openrouter_rate_limit")])
async def test_quota_route_skips_optional_agents_and_preserves_metrics(transport, status, attempts, reason):
    calls, responses = transport
    responses.extend([status] * attempts)
    logs = snapshot([("ERROR", "database timeout"), ("INFO", "password=secret"), ("CRITICAL", "unavailable")])
    line = logs.lines[2]
    line.raw_line = json.dumps({**json.loads(line.raw_line), "status_code": 503})
    trace = AnalysisTrace()
    optional = AsyncMock()
    state = await run_investigation(
        logs, partial(analyze_logs, model=agent_model("openrouter/free")),
        local_fallback=True, trace=trace, git_analyzer=optional,
        api_analyzer=optional, root_cause_analyzer=optional,
    )
    assert len(calls) == attempts and state.fallback_reason == reason
    optional.assert_not_awaited()
    log, report = trace.snapshot().steps
    assert log.stage == "log" and log.status == "failed" and log.http_attempts == attempts
    assert report.stage == "report" and report.status == "completed"
    assert state.final_report.assessment == "insufficient_evidence"
    assert set(state.require_report().analyzed_line_numbers) == {1, 3}
    assert not state.require_report().hypotheses and state.root_cause_analysis is None
    section, = state.final_report.sections
    assert "HTTP 503" in section.summary and str(status) in section.summary
    exported = state.final_report.model_dump_json()
    assert "private provider data" not in exported and "secret" not in exported and "database timeout" not in exported


@pytest.mark.parametrize("error, reason", [
    (DailyCostLimitExceeded, "daily_budget"),
    (MonthlyCostLimitExceeded, "monthly_budget"),
])
async def test_period_limit_reasons(error, reason):
    state = await run_investigation(
        snapshot([("ERROR", "timeout")]), AsyncMock(side_effect=error(retry=False)), local_fallback=True,
    )
    assert state.fallback_reason == reason and state.final_report.next_steps


async def test_local_fallback_before_http_call(transport):
    calls, _ = transport
    trace = AnalysisTrace(cost_budget=CostBudget(limit=Decimal(0)))
    state = await run_investigation(snapshot([("ERROR", "timeout")]), analyze, trace=trace, local_fallback=True)
    assert state.fallback_reason == "investigation_budget" and not calls
    assert trace.snapshot().steps[0].blocked_cost_scope == "investigation"


async def test_disabled_fallback_propagates_quota_error(transport):
    _, replies = transport
    replies.append(402)
    with pytest.raises(ProviderQuotaError):
        await run_investigation(snapshot([("ERROR", "timeout")]), analyze, local_fallback=False)


@pytest.mark.parametrize("response", [401, 403, 503, {"invalid": "response"}])
async def test_non_quota_errors_still_fail(transport, response):
    _, replies = transport
    replies.extend([response] * 3)
    with pytest.raises(ReportGenerationError):
        await run_investigation(snapshot([("ERROR", "timeout")]), analyze, local_fallback=True)


@pytest.mark.parametrize("local_fallback", [True, False])
async def test_rate_limit_is_preserved_when_next_sdk_retry_cannot_fit(transport, local_fallback):
    requests, replies = transport
    replies.extend([429, 429])
    connection = ConnectionLimits(id=uuid4(), max_output_tokens_per_run=8192, max_http_attempts_per_run=5)
    trace = AnalysisTrace(stage_connections={Stage.LOG: connection})
    model = replace(agent_model("google/gemma-4-31b-it:free"), max_output_tokens=4096, connection=connection)
    run = run_investigation(
        snapshot([("ERROR", "timeout")]), partial(analyze_logs, model=model),
        local_fallback=local_fallback, trace=trace,
    )
    if local_fallback:
        state = await run
        assert state.fallback_reason == "openrouter_rate_limit"
        assert state.final_report.assessment == "insufficient_evidence"
    else:
        with pytest.raises(ProviderQuotaError, match="HTTP 429"):
            await run
    assert len(requests) == 2
    assert [attempt.diagnostics.http_status for attempt in trace.generation_attempts] == [429, 429]
    step = trace.snapshot().steps[0]
    assert step.output_limit_blocked and step.accounted_output_tokens == 8192
    assert step.output_tokens is None


async def test_rate_limit_followed_by_success_stays_on_model(transport):
    calls, replies = transport
    replies.extend([429, draft(1).model_dump()])
    state = await run_investigation(snapshot([("ERROR", "timeout")]), analyze, local_fallback=True)
    assert len(calls) == 2 and state.fallback_reason is None
    assert state.final_report.assessment == "hypotheses"
