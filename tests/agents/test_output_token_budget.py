import asyncio
import json
from dataclasses import replace

import httpx
import pytest
from pydantic import ValidationError

from logwarden.core.config import Settings
from logwarden.desktop.app import format_agent_metrics
from logwarden.investigations.agents.contracts import AgentStatus
from logwarden.investigations.agents.runtime import run_agent
from logwarden.investigations.exceptions import AttemptLimitExceeded, OutputTokenLimitExceeded
from logwarden.investigations.metrics import AnalysisMetrics, AnalysisTrace, Stage
from tests.agents.budget import configure_provider, investigate
from tests.agents.provider import SPEC, agent_model, completion, responded

pytestmark = pytest.mark.anyio


def output_limit(request):
    body = json.loads(request.content)
    return body.get("max_completion_tokens", body.get("max_tokens"))


async def run_stage(trace, stage):
    with trace.measure(stage) as step:
        await run_agent(SPEC, "input", model=agent_model())
        step.status = AgentStatus.COMPLETED


@pytest.mark.parametrize("profile_limit, budget, expected", [(40, 100, 40), (500, 60, 60), (500, 600, SPEC.max_tokens)])
async def test_model_profile_respects_stricter_limits(monkeypatch, profile_limit, budget, expected):
    calls = []

    async def send(self, request):
        calls.append(request)
        return responded(request, {"summary": "done"}, 20)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    model = replace(agent_model(), temperature=0.0, max_output_tokens=profile_limit)
    trace = AnalysisTrace(max_output_tokens=budget)
    with trace.measure(Stage.LOG) as step:
        await run_agent(SPEC, "input", model=model)
        step.status = AgentStatus.COMPLETED
    request, = calls
    assert output_limit(request) == expected
    assert json.loads(request.content)["temperature"] == 0.0


async def test_unused_tokens_return_to_budget_after_confirmed_response(monkeypatch):
    limits = []

    async def send(self, request):
        limits.append(output_limit(request))
        return responded(request, {"summary": "done"}, 500)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace(max_output_tokens=90)
    await run_stage(trace, Stage.LOG)
    await run_stage(trace, Stage.API)
    assert limits == [90, 83]
    metrics = trace.snapshot()
    assert [s.accounted_output_tokens for s in metrics.steps] == [7, 7]
    assert "14 из 90" in format_agent_metrics(metrics)
    assert AnalysisMetrics.model_validate_json(metrics.model_dump_json()) == metrics


async def test_overlapping_branches_reserve_before_sending(monkeypatch):
    limits = []
    barrier = asyncio.Barrier(2)

    async def send(self, request):
        limits.append(output_limit(request))
        await barrier.wait()
        return responded(request, {"summary": "done"}, 20)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace(max_output_tokens=200)
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        group.create_task(run_stage(trace, Stage.GIT))
        group.create_task(run_stage(trace, Stage.API))
    assert sorted(limits) == [75, SPEC.max_tokens]
    assert sum(s.accounted_output_tokens for s in trace.snapshot().steps) == 14


async def test_missing_usage_keeps_reservation_and_preserves_partial_report(monkeypatch):
    calls = configure_provider(monkeypatch)
    trace = AnalysisTrace(max_output_tokens=950, max_http_attempts=4)
    state = await investigate(trace)
    assert calls == ["log"]
    assert state.final_report.assessment == "hypotheses"
    metrics = trace.snapshot()
    log, git, api, investigator, report = metrics.steps
    assert log.accounted_output_tokens == 950 and log.output_tokens is None
    for step in (git, api):
        assert step.status == "skipped" and step.output_limit_blocked
        assert step.http_attempts == 0 and not step.limit_blocked
    assert not investigator.output_limit_blocked and investigator.status == "skipped"
    assert report.status == "completed" and report.accounted_output_tokens == 0
    assert "резерв без подтверждения 950" in format_agent_metrics(metrics)
    assert "недостаточно выходных токенов" in format_agent_metrics(metrics)


async def test_synthesis_cannot_exceed_budget_even_with_attempts_left(monkeypatch):
    calls = configure_provider(monkeypatch)
    trace = AnalysisTrace(max_output_tokens=5400, max_http_attempts=4)
    state = await investigate(trace)
    assert sorted(calls) == ["api", "git", "log"]
    assert state.root_cause_analysis.status == "skipped"
    assert "токенов" in state.root_cause_analysis.summary
    assert trace.snapshot().steps[-2].output_limit_blocked
    assert state.final_report is not None


@pytest.mark.parametrize("http_limit,error", [(1, AttemptLimitExceeded), (2, OutputTokenLimitExceeded)])
async def test_blocked_retry_does_not_consume_a_second_reservation(monkeypatch, http_limit, error):
    sent = []

    async def send(self, request):
        sent.append(output_limit(request))
        return httpx.Response(503, headers={"Retry-After": "0.001"}, json={"error": {"message": "busy"}})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace(max_output_tokens=200, max_http_attempts=http_limit)
    with pytest.raises(error, match="Повтор"):
        await run_stage(trace, Stage.LOG)
    step, = trace.snapshot().steps
    assert sent == [SPEC.max_tokens]
    assert step.http_attempts == 1 and step.accounted_output_tokens == SPEC.max_tokens
    assert step.limit_blocked == (http_limit == 1)
    assert step.output_limit_blocked == (http_limit == 2)


async def test_retry_reconciles_only_final_attempt(monkeypatch):
    sent = []

    async def send(self, request):
        sent.append(output_limit(request))
        if len(sent) == 1:
            return httpx.Response(429, headers={"Retry-After": "0.001"}, json={"error": {"message": "busy"}})
        if len(sent) == 2:
            return responded(request, {"summary": "ok"}, 20)
        return completion(request, {"summary": "done"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace(max_output_tokens=250)
    await run_stage(trace, Stage.LOG)
    await run_stage(trace, Stage.GIT)
    assert sent == [125, 125, 118]
    log, git = trace.snapshot().steps
    assert log.output_tokens == 7 and log.accounted_output_tokens == 132
    assert git.output_tokens is None and git.accounted_output_tokens == 118


async def test_preflight_failure_releases_unsent_request():
    trace = AnalysisTrace(max_output_tokens=100)
    with pytest.raises(asyncio.CancelledError), trace.measure(Stage.LOG) as step:
        assert step.reserve_output(125) == 100
        raise asyncio.CancelledError
    with trace.measure(Stage.API) as step:
        assert step.reserve_output(125) == 100
    assert all(s.accounted_output_tokens == 0 for s in trace.snapshot().steps)


async def test_worker_settings_and_existing_metrics(monkeypatch):
    monkeypatch.delenv("OPENROUTER_MAX_OUTPUT_TOKENS_PER_RUN", raising=False)
    assert Settings(_env_file=None, database_url="test").openrouter_max_output_tokens_per_run == 21600
    monkeypatch.setenv("OPENROUTER_MAX_OUTPUT_TOKENS_PER_RUN", "0")
    with pytest.raises(ValidationError, match="openrouter_max_output_tokens_per_run"):
        Settings(_env_file=None, database_url="test")
    old = AnalysisMetrics.model_validate({
        "duration_ms": 10,
        "steps": [{"stage": "log", "status": "completed", "http_attempts": 1, "duration_ms": 8}],
    })
    assert old.max_output_tokens is None and not old.steps[0].output_limit_blocked
    assert "резерв" not in format_agent_metrics(old)
