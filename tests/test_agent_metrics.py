import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from logwarden.desktop.app import format_agent_metrics
from logwarden.investigations import metrics
from logwarden.investigations.agents.contracts import AgentStatus
from logwarden.investigations.agents.runtime import run_agent
from logwarden.investigations.exceptions import ReportGenerationError
from logwarden.investigations.metrics import AnalysisMetrics, AnalysisTrace, Stage, current_step
from logwarden.investigations.workflow import run_investigation
from tests.test_agent_runtime import KEY, MODEL, SPEC, completion
from tests.test_ai_report import snapshot

pytestmark = pytest.mark.anyio


def responded(request, output, tokens):
    body = completion(request, output).json()
    body["usage"] = {"prompt_tokens": tokens, "completion_tokens": 7, "total_tokens": tokens + 7}
    return httpx.Response(200, json=body)


async def test_attempts_include_sdk_retries_without_saving_payloads(monkeypatch):
    calls = []

    async def send(self, request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "0.001"}, json={"error": {"message": "slow"}})
        return responded(request, {"summary": "private output"}, 100)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace()
    with trace.measure(Stage.LOG) as step:
        await run_agent(SPEC, "private input", model_name=MODEL, api_key=KEY)
        step.status = AgentStatus.COMPLETED
    result = trace.snapshot()
    log, = result.steps
    assert log.prompt_version == SPEC.name
    assert log.http_attempts == len(calls) == 2
    assert (log.input_tokens, log.output_tokens) == (100, 7)
    assert 0 <= log.duration_ms <= result.duration_ms
    encoded = result.model_dump_json()
    assert AnalysisMetrics.model_validate_json(encoded) == result
    for private in ("private input", "private output", KEY.get_secret_value(), SPEC.task, "slow"):
        assert private not in encoded
    assert current_step.get() is None


async def test_rejected_response_retains_provider_usage(monkeypatch):
    async def send(self, request):
        return responded(request, {"invalid": "private response"}, 82)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace()
    with pytest.raises(ReportGenerationError), trace.measure(Stage.LOG):
        await run_agent(SPEC, "input", model_name=MODEL, api_key=KEY)
    log, = trace.snapshot().steps
    assert log.status == AgentStatus.FAILED
    assert log.http_attempts == 1 and (log.input_tokens, log.output_tokens) == (82, 7)
    assert current_step.get() is None


async def test_missing_usage_is_unknown(monkeypatch):
    async def send(self, request):
        return completion(request, {"summary": "ok"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace()
    with trace.measure(Stage.API) as step:
        await run_agent(SPEC, "input", model_name=MODEL, api_key=KEY)
        step.status = AgentStatus.COMPLETED
    result = trace.snapshot()
    api, = result.steps
    assert api.http_attempts == 1 and api.input_tokens is None and api.output_tokens is None
    assert "расход токенов неизвестен" in format_agent_metrics(result)


async def test_parallel_branches_and_investigations_keep_counters_separate(monkeypatch):
    barrier = asyncio.Barrier(4)

    async def send(self, request):
        body = json.loads(request.content)
        tokens = int(body["messages"][-1]["content"])
        await barrier.wait()
        return responded(request, {"summary": "done"}, tokens)

    async def analyze(trace, stage, tokens):
        with trace.measure(stage) as step:
            await run_agent(SPEC, str(tokens), model_name=MODEL, api_key=KEY)
            step.status = AgentStatus.COMPLETED

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    first, second = AnalysisTrace(), AnalysisTrace()
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        group.create_task(analyze(first, Stage.API, 20))
        group.create_task(analyze(first, Stage.GIT, 10))
        group.create_task(analyze(second, Stage.GIT, 30))
        group.create_task(analyze(second, Stage.API, 40))
    assert [(s.stage, s.input_tokens) for s in first.snapshot().steps] == [("git", 10), ("api", 20)]
    assert [(s.stage, s.input_tokens) for s in second.snapshot().steps] == [("git", 30), ("api", 40)]
    assert current_step.get() is None


async def test_skipped_and_local_steps_make_no_model_requests():
    trace = AnalysisTrace()
    unused = AsyncMock()
    await run_investigation(
        snapshot([]), unused, api_analyzer=unused, root_cause_analyzer=unused, trace=trace,
    )
    unused.assert_not_awaited()
    steps = trace.snapshot().steps
    assert [(s.stage, s.status) for s in steps] == [
        ("log", "skipped"), ("api", "skipped"), ("investigator", "skipped"), ("report", "completed"),
    ]
    assert all(s.http_attempts == 0 and s.prompt_version is None and s.input_tokens is None for s in steps)


async def test_trace_duration_uses_wall_time_not_sum_of_overlapping_steps(monkeypatch):
    clock = iter([0, 1, 2, 8, 9, 10])
    monkeypatch.setattr(metrics, "perf_counter_ns", lambda: next(clock) * 1_000_000)
    trace = AnalysisTrace()
    with trace.measure(Stage.GIT) as git:
        with trace.measure(Stage.API) as api:
            api.status = AgentStatus.COMPLETED
        assert current_step.get() is git
        git.status = AgentStatus.COMPLETED
    result = trace.snapshot()
    assert [s.duration_ms for s in result.steps] == [8, 6]
    assert result.duration_ms == 10
    assert current_step.get() is None
