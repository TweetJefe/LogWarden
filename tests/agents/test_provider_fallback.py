import asyncio
import json
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest

from logwarden.desktop.app import format_agent_metrics
from logwarden.investigations.agents.contracts import AgentStatus
from logwarden.investigations.agents.runtime import run_agent
from logwarden.investigations.exceptions import (
    AttemptLimitExceeded, InputSizeLimitExceeded, ProviderQuotaError, ProviderUnavailableError, ReportGenerationError,
)
from logwarden.investigations.metrics import AnalysisTrace, Stage, current_step
from logwarden.providers.budgets import ConnectionLimits
from logwarden.workers.fallback import route_analyzer
from tests.agents.provider import SPEC, agent_model, responded

pytestmark = pytest.mark.anyio


async def analyze(payload, *, model):
    return await run_agent(SPEC, payload, model=model)


@pytest.mark.parametrize("scenario", ["success", "account", "attempts", "tokens", "unavailable", "exhausted", "payment"])
async def test_free_models_only_switch_on_429_within_shared_budget(monkeypatch, scenario):
    names = ("vendor/first:free", "vendor/second:free", "openrouter/free")
    connection = ConnectionLimits(
        id=uuid4(), max_http_attempts_per_run=1 if scenario == "attempts" else 3,
        max_output_tokens_per_run=125,
    )
    model = replace(agent_model(names[0]), connection=connection, free_fallback_models=names[1:])
    trace = AnalysisTrace(
        stage_models={Stage.LOG: ("openrouter", model.model_name)}, stage_connections={Stage.LOG: connection},
    )
    calls = []

    async def send(self, request):
        body = json.loads(request.content)
        calls.append(body["model"])
        assert body["provider"]["max_price"] == {"prompt": 0, "completion": 0, "request": 0}
        if scenario == "success" and calls[-1] == names[-1]:
            return responded(request, {"summary": "success"}, 10)
        if scenario == "tokens":
            return httpx.Response(429, json={"error": {"message": "limited"}, "usage": {"completion_tokens": 125}})
        status = {"unavailable": 503, "payment": 402}.get(scenario, 429)
        source = "openrouter_free_tier_per_day" if scenario == "account" else "upstream_provider_shared_pool"
        return httpx.Response(
            status, headers={"x-should-retry": "true" if status == 429 else "false"},
            json={"error": {"message": "limited", "metadata": {"limit_source": source}}},
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    route = route_analyzer(analyze, Stage.LOG, trace, model, ())
    if scenario == "success":
        with trace.measure(Stage.LOG) as step:
            assert (await route("test")).summary == "success"
            step.status = AgentStatus.COMPLETED
        steps = trace.snapshot().steps
        assert [step.model_name for step in steps] == list(names)
        assert [step.fallback_trigger for step in steps] == [None, "http_429", "http_429"]
        assert steps[-1].status == AgentStatus.COMPLETED
        assert [step.accounted_output_tokens for step in steps] == [0, 0, 7]
        assert all(step.http_attempts == 1 and step.input_bytes > 0 for step in steps)
    else:
        expected = ProviderUnavailableError if scenario == "unavailable" else ProviderQuotaError
        with pytest.raises(expected) as caught, trace.measure(Stage.LOG):
            await route("test")
        if scenario != "unavailable":
            assert caught.value.status_code == (402 if scenario == "payment" else 429)
    assert calls == list(names if scenario in ("success", "exhausted") else names[:1])
    assert all(step.provider_id == connection.id for step in trace.snapshot().steps)


def backup():
    return replace(agent_model("vendor/backup"), connection=ConnectionLimits(id=uuid4()))


@pytest.mark.parametrize("error", [400, 401, 402, 403, 404, 422, "invalid", "cancel", "budget"])
async def test_chain_never_forwards_on_permanent_failures_cancellation_or_policy(monkeypatch, error):
    calls = []

    async def send(self, request):
        calls.append(json.loads(request.content)["model"])
        if error == "cancel":
            raise asyncio.CancelledError
        if error == "invalid":
            return responded(request, {"invalid": "private text"}, 3)
        return httpx.Response(error, json={"error": {"message": "private text"}})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace(max_input_bytes=1 if error == "budget" else None)
    model = agent_model()
    route = route_analyzer(analyze, Stage.LOG, trace, model, (backup(),))
    expected = {"cancel": asyncio.CancelledError, "budget": InputSizeLimitExceeded}.get(error, ReportGenerationError)
    with pytest.raises(expected), trace.measure(Stage.LOG):
        await route("private data")
    attempts = {"budget": 0, "invalid": 2}.get(error, 1)
    assert calls == [model.model_name] * attempts
    assert len(trace.snapshot().steps) == 1 and current_step.get() is None


async def test_sdk_retries_and_fallback_share_openrouter_attempt_limit(monkeypatch):
    calls = []

    async def send(self, request):
        calls.append(json.loads(request.content)["model"])
        return httpx.Response(503, headers={"Retry-After": "0.001"}, json={"error": {"message": "busy"}})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace(max_http_attempts=3)
    model = agent_model()
    route = route_analyzer(analyze, Stage.LOG, trace, model, (backup(),))
    with pytest.raises(AttemptLimitExceeded), trace.measure(Stage.LOG):
        await route("test")
    first, second = trace.snapshot().steps
    assert calls == [model.model_name] * 3 and first.http_attempts == 3
    assert second.http_attempts == 0 and second.limit_blocked and second.fallback_trigger == "http_503"


async def test_shared_backup_keeps_one_connection_budget_for_parallel_stages(monkeypatch):
    barrier = asyncio.Barrier(2)
    calls = []
    reserve = replace(backup(), connection=ConnectionLimits(id=uuid4(), max_http_attempts_per_run=1))

    async def send(self, request):
        model = json.loads(request.content)["model"]
        calls.append(model)
        if model == reserve.model_name:
            return responded(request, {"summary": "success"}, 10)
        await barrier.wait()
        return httpx.Response(408, headers={"x-should-retry": "false"}, json={"error": {"message": "timeout"}})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace()

    async def run(stage):
        route = route_analyzer(analyze, stage, trace, agent_model(), (reserve,))
        with trace.measure(stage) as step:
            try:
                await route("test")
            except AttemptLimitExceeded:
                step.status = AgentStatus.SKIPPED
            else:
                step.status = AgentStatus.COMPLETED
        assert current_step.get() is None

    async with asyncio.timeout(10):
        await asyncio.gather(run(Stage.GIT), run(Stage.API))
    metrics = trace.snapshot()
    assert [s.stage for s in metrics.steps] == ["git", "git", "api", "api"]
    assert [s.fallback_index for s in metrics.steps] == [0, 1, 0, 1]
    assert {s.status for s in metrics.steps[1::2]} == {"completed", "skipped"}
    assert calls.count(reserve.model_name) == 1
    assert "Fallback model #1 · HTTP 408" in format_agent_metrics(metrics)


async def test_fallback_respects_its_own_shorter_profile_timeout():
    trace = AnalysisTrace()
    primary = replace(agent_model(), timeout_seconds=180)
    reserve = replace(backup(), timeout_seconds=15)
    timeouts = []

    async def record(payload, *, model):
        timeouts.append(model.timeout_seconds)
        if len(timeouts) == 1:
            raise ProviderUnavailableError("Unavailable", "network")
        return "ok"

    with trace.measure(Stage.LOG):
        route = route_analyzer(record, Stage.LOG, trace, primary, (reserve,))
        assert await route("input") == "ok"
    assert timeouts == pytest.approx([90, 15], abs=0.1)


async def test_timeout_leaves_time_for_backup_and_repeated_models_are_skipped(monkeypatch):
    calls = []
    timeouts = []
    reserve = backup()

    async def timed_analyze(payload, *, model):
        timeouts.append(model.timeout_seconds)
        return await analyze(payload, model=model)

    async def send(self, request):
        model = json.loads(request.content)["model"]
        calls.append(model)
        if model == reserve.model_name:
            return responded(request, {"summary": "success"}, 10)
        await asyncio.sleep(10)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace()
    model = replace(agent_model(), timeout_seconds=4)
    route = route_analyzer(timed_analyze, Stage.LOG, trace, model, (model, reserve, reserve))
    async with asyncio.timeout(6):
        with trace.measure(Stage.LOG) as step:
            assert (await route("test")).summary == "success"
            step.status = AgentStatus.COMPLETED
    assert calls == [model.model_name, reserve.model_name]
    primary_timeout, reserve_timeout = timeouts
    assert primary_timeout == pytest.approx(2, abs=0.1)
    assert 0 < reserve_timeout <= 4 - primary_timeout + 0.1
    first, second = trace.snapshot().steps
    assert first.status == "failed" and second.status == "completed" and second.fallback_trigger == "timeout"


async def test_exhausted_chain_stops_and_keeps_each_failure(monkeypatch):
    calls = []

    async def send(self, request):
        calls.append(json.loads(request.content)["model"])
        return httpx.Response(502, headers={"x-should-retry": "false"}, json={"error": {"message": "private"}})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace()
    model, reserve = agent_model(), backup()
    route = route_analyzer(analyze, Stage.LOG, trace, model, (reserve,))
    with pytest.raises(ProviderUnavailableError, match="502"), trace.measure(Stage.LOG):
        await route("test")
    assert calls == [model.model_name, reserve.model_name]
    assert [s.status for s in trace.snapshot().steps] == ["failed", "failed"]
    assert "private" not in trace.snapshot().model_dump_json()
