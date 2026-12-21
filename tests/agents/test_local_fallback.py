import json
from decimal import Decimal
from functools import partial
from unittest.mock import AsyncMock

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
from logwarden.investigations.metrics import AnalysisTrace
from logwarden.investigations.workflow import run_investigation
from tests.agents.provider import KEY, MODEL
from tests.support.reports import draft, snapshot

pytestmark = pytest.mark.anyio
analyze = partial(analyze_logs, model_name=MODEL, api_key=KEY)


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
        logs, partial(analyze_logs, model_name="openrouter/free", api_key=KEY),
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


async def test_rate_limit_followed_by_success_stays_on_model(transport):
    calls, replies = transport
    replies.extend([429, draft(1).model_dump()])
    state = await run_investigation(snapshot([("ERROR", "timeout")]), analyze, local_fallback=True)
    assert len(calls) == 2 and state.fallback_reason is None
    assert state.final_report.assessment == "hypotheses"
