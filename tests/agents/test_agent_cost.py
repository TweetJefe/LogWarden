import asyncio
import json
from decimal import Decimal

import httpx
import pytest

from logwarden.desktop.app import format_agent_metrics
from logwarden.integrations.openrouter import response_cost
from logwarden.investigations.agents.contracts import AgentStatus
from logwarden.investigations.agents.runtime import run_agent
from logwarden.investigations.exceptions import AttemptLimitExceeded, ReportGenerationError
from logwarden.investigations.metrics import AnalysisMetrics, AnalysisTrace, ReportedCost, Stage
from tests.agents.provider import KEY, MODEL, SPEC, responded

pytestmark = pytest.mark.anyio


def priced(request, credits, output=None):
    body = responded(request, output or {"summary": "done"}, 100).json()
    body["usage"].update(cost=credits, cost_details={"upstream_inference_cost": 98})
    return httpx.Response(200, json=body)


async def analyze(trace, stage):
    with trace.measure(stage) as step:
        await run_agent(SPEC, stage.value, model_name=MODEL, api_key=KEY)
        step.status = AgentStatus.COMPLETED


async def test_parallel_costs_are_exact_and_isolated(monkeypatch):
    barrier = asyncio.Barrier(3)

    async def send(self, request):
        await barrier.wait()
        stage = json.loads(request.content)["messages"][-1]["content"]
        return priced(request, {"git": 0.1, "api": 0.2, "log": 0}[stage])

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    first, second = AnalysisTrace(), AnalysisTrace()
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        group.create_task(analyze(first, Stage.GIT))
        group.create_task(analyze(first, Stage.API))
        group.create_task(analyze(second, Stage.LOG))
    result = first.snapshot()
    assert result.cost == ReportedCost(credits=Decimal("0.3"), attempts=2)
    assert [step.cost.credits for step in result.steps] == [Decimal("0.1"), Decimal("0.2")]
    assert "OpenRouter · 0,3 кред." in format_agent_metrics(result)
    assert second.snapshot().cost == ReportedCost(credits=Decimal(0), attempts=1)
    assert "OpenRouter · 0 кред." in format_agent_metrics(second.snapshot())
    encoded = result.model_dump_json()
    assert AnalysisMetrics.model_validate_json(encoded) == result
    assert "upstream_inference_cost" not in encoded and "done" not in encoded


@pytest.mark.parametrize("known", [True, False])
async def test_retry_coverage_excludes_blocked_requests(monkeypatch, known):
    calls = []

    async def send(self, request):
        calls.append(request)
        if len(calls) == 1:
            body = {"error": {"message": "busy"}}
            if known:
                body["usage"] = {"cost": 0.05}
            return httpx.Response(503, headers={"Retry-After": "0.001"}, json=body)
        return priced(request, 0.01)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace(max_http_attempts=2)
    await analyze(trace, Stage.LOG)
    with pytest.raises(AttemptLimitExceeded):
        await analyze(trace, Stage.GIT)
    result = trace.snapshot()
    log, git = result.steps
    assert len(calls) == log.http_attempts == 2 and git.cost is None
    assert result.cost == log.cost
    assert result.cost.attempts == (2 if known else 1)
    assert result.cost.credits == Decimal("0.06" if known else "0.01")
    assert ("данные по 1 из 2 попыток" in format_agent_metrics(result)) == (not known)


async def test_invalid_output_keeps_reported_cost(monkeypatch):
    async def send(self, request):
        return priced(request, 0.00000012, {"invalid": "private output"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace()
    with pytest.raises(ReportGenerationError):
        await analyze(trace, Stage.LOG)
    result = trace.snapshot()
    assert result.cost == ReportedCost(credits=Decimal("0.00000012"), attempts=1)
    assert "0,00000012 кред." in format_agent_metrics(result)
    assert "private output" not in result.model_dump_json()


@pytest.mark.parametrize("raw", ["null", "true", "-1", "NaN", "1e9999", '"oops"', "[]"])
async def test_malformed_cost_is_unknown(raw):
    response = httpx.Response(200, content='{"usage":{"cost":' + raw + '}}')
    assert await response_cost(response) is None


async def test_response_body_remains_available_to_sdk():
    async def body():
        yield b'{"usage":{"cost":0.00001234567890123456789}}'

    response = httpx.Response(200, content=body())
    assert await response_cost(response) == Decimal("0.00001234567890123456789")
    assert response.json()["usage"]["cost"] > 0


def test_existing_metrics_distinguish_unknown_cost_from_no_requests():
    old = AnalysisMetrics.model_validate({
        "duration_ms": 10,
        "steps": [{"stage": "log", "status": "completed", "http_attempts": 1, "duration_ms": 8}],
    })
    assert old.cost is None and old.steps[0].cost is None
    assert "OpenRouter · стоимость неизвестна" in format_agent_metrics(old)
    assert "стоимость" not in format_agent_metrics(AnalysisTrace().snapshot())
