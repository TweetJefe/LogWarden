import asyncio
import json
from decimal import Decimal
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from logwarden.core.config import Settings
from logwarden.desktop.app import format_agent_metrics
from logwarden.investigations.agents.contracts import AgentStatus
from logwarden.investigations.agents.runtime import run_agent
from logwarden.investigations.cost_budget import CostBudget
from logwarden.investigations.exceptions import CostLimitExceeded, ReportGenerationError
from logwarden.investigations.metrics import AnalysisMetrics, AnalysisTrace, Stage
from tests.agents.budget import configure_provider, investigate
from tests.agents.provider import SPEC, agent_model, completion, responded

pytestmark = pytest.mark.anyio


async def ask(trace, stage=Stage.LOG):
    with trace.measure(stage) as step:
        await run_agent(SPEC, "input", model=agent_model())
        step.status = AgentStatus.COMPLETED


def priced(request, cost):
    body = responded(request, {"summary": "done"}, 10).json()
    body["usage"]["cost"] = cost
    return httpx.Response(200, json=body)


@pytest.fixture
async def estimate(transport):
    requests, replies = transport
    replies.append({"summary": "done"})
    trace = AnalysisTrace(cost_budget=CostBudget(Decimal("1")))
    await ask(trace)
    request = requests.pop()
    assert json.loads(request.content)["provider"]["max_price"] == {"prompt": 1, "completion": 5, "request": 0}
    expected = Decimal(len(request.content) + 5 * SPEC.max_tokens) / 1_000_000
    assert trace.snapshot().accounted_cost == expected
    return expected


async def test_exact_limit_keeps_unknown_reserve_and_releases_free_response(monkeypatch, estimate):
    saved = []

    async def save(change):
        saved.append(change.total)

    async def send(self, request):
        assert saved[-1] == estimate
        if len(saved) == 1:
            return priced(request, 0)
        return completion(request, {"summary": "done"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace(cost_budget=CostBudget(estimate, save=save))
    await ask(trace)
    await ask(trace, Stage.GIT)
    with pytest.raises(CostLimitExceeded) as error:
        await ask(trace, Stage.API)
    assert not error.value.retry
    assert saved == [estimate, 0, estimate]
    result = trace.snapshot()
    assert result.cost.credits == 0 and result.cost.attempts == 1
    assert result.accounted_cost == result.max_cost == estimate
    blocked = result.steps[-1]
    assert blocked.blocked_cost == estimate
    assert blocked.http_attempts == blocked.accounted_output_tokens == blocked.input_bytes == 0
    assert "insufficient funds" in format_agent_metrics(result)
    assert AnalysisMetrics.model_validate_json(result.model_dump_json()) == result


async def test_parallel_branches_cannot_spend_the_same_reserve(monkeypatch, estimate):
    started = asyncio.Event()
    release = asyncio.Event()

    async def send(self, request):
        started.set()
        await release.wait()
        return priced(request, 0)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace(cost_budget=CostBudget(estimate))
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        group.create_task(ask(trace, Stage.GIT))
        await started.wait()
        with pytest.raises(CostLimitExceeded):
            await ask(trace, Stage.API)
        release.set()
    assert trace.snapshot().accounted_cost == 0
    assert [step.http_attempts for step in trace.snapshot().steps] == [1, 0]


@pytest.mark.parametrize("first_cost", [None, 0])
async def test_retry_reserves_separately_and_preserves_other_limits(monkeypatch, estimate, first_cost):
    calls = []

    async def send(self, request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(503, headers={"Retry-After": "0.001"}, json={
                "error": {"message": "busy"}, "usage": {"cost": first_cost},
            })
        return priced(request, 0)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace(cost_budget=CostBudget(estimate), max_output_tokens=2 * SPEC.max_tokens)
    if first_cost is None:
        with pytest.raises(CostLimitExceeded) as error:
            await ask(trace)
        assert error.value.retry
    else:
        await ask(trace)
    result = trace.snapshot()
    step, = result.steps
    assert step.http_attempts == len(calls) == (1 if first_cost is None else 2)
    assert step.input_bytes == sum(len(call.content) for call in calls)
    assert step.accounted_output_tokens == SPEC.max_tokens + (0 if first_cost is None else 7)
    assert result.accounted_cost == (estimate if first_cost is None else 0)


async def test_reported_overrun_stops_later_requests(monkeypatch, estimate):
    async def send(self, request):
        return priced(request, 1)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace(cost_budget=CostBudget(estimate))
    await ask(trace)
    with pytest.raises(CostLimitExceeded):
        await ask(trace, Stage.API)
    result = trace.snapshot()
    assert result.accounted_cost == result.cost.credits == 1
    assert "exceeded the investigation budget" in format_agent_metrics(result)


async def test_insufficient_credit_preserves_partial_report(monkeypatch):
    calls = configure_provider(monkeypatch)
    trace = AnalysisTrace(cost_budget=CostBudget(Decimal("1")))
    await investigate(trace)
    size = trace.snapshot().steps[0].input_bytes
    calls.clear()
    trace = AnalysisTrace(cost_budget=CostBudget(Decimal(size + 9000) / 1_000_000 + Decimal("0.001")))
    state = await investigate(trace)
    assert calls == ["log"] and state.final_report.assessment == "hypotheses"
    log, git, api, investigator, report = trace.snapshot().steps
    assert log.status == report.status == "completed"
    assert git.status == api.status == investigator.status == "skipped"
    assert git.blocked_cost and api.blocked_cost and not investigator.blocked_cost


async def test_persistence_failure_prevents_sending(transport):
    requests, _ = transport
    save = AsyncMock(side_effect=RuntimeError("private database failure"))
    trace = AnalysisTrace(cost_budget=CostBudget(Decimal("1"), save=save))
    with pytest.raises(ReportGenerationError):
        await ask(trace)
    assert not requests and trace.snapshot().steps[0].http_attempts == 0
    assert "private" not in trace.snapshot().model_dump_json()


async def test_disabled_budget_and_legacy_metrics(transport):
    requests, replies = transport
    replies.append({"summary": "done"})
    await ask(AnalysisTrace())
    assert "max_price" not in json.loads(requests[0].content).get("provider", {})
    old = AnalysisMetrics.model_validate({"duration_ms": 1, "steps": []})
    assert old.max_cost is None and old.accounted_cost is None
    assert "Investigation budget" not in format_agent_metrics(old)


@pytest.mark.parametrize("period", ["day", "month"])
def test_period_limit_settings(monkeypatch, period):
    name = f"openrouter_max_cost_per_{period}"
    monkeypatch.delenv(name.upper(), raising=False)
    assert getattr(Settings(_env_file=None, database_url="test"), name) is None
    monkeypatch.setenv(name.upper(), "0")
    assert getattr(Settings(_env_file=None, database_url="test"), name) == 0
    for invalid in ("-1", "NaN", "Infinity"):
        monkeypatch.setenv(name.upper(), invalid)
        with pytest.raises(ValidationError):
            Settings(_env_file=None, database_url="test")


def test_settings(monkeypatch):
    monkeypatch.delenv("OPENROUTER_MAX_COST_PER_RUN", raising=False)
    assert Settings(_env_file=None, database_url="test").openrouter_max_cost_per_run is None
    monkeypatch.setenv("OPENROUTER_MAX_COST_PER_RUN", "0")
    assert Settings(_env_file=None, database_url="test").openrouter_max_cost_per_run == 0
    for invalid in ("-1", "NaN", "Infinity"):
        monkeypatch.setenv("OPENROUTER_MAX_COST_PER_RUN", invalid)
        with pytest.raises(ValidationError):
            Settings(_env_file=None, database_url="test")
