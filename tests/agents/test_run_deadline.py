import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError

from logwarden.core.config import Settings
from logwarden.desktop.app import format_agent_metrics
from logwarden.investigations import metrics
from logwarden.investigations.agents.runtime import run_agent
from logwarden.investigations.exceptions import RunDeadlineExceeded
from logwarden.investigations.metrics import AnalysisMetrics, AnalysisTrace, Stage
from tests.agents.budget import configure_provider, investigate
from tests.agents.provider import SPEC, agent_model, responded

pytestmark = pytest.mark.anyio


async def test_expired_run_does_not_send_or_affect_another_run(monkeypatch):
    now = 0
    monkeypatch.setattr(metrics, "perf_counter_ns", lambda: now)
    calls = configure_provider(monkeypatch)
    expired = AnalysisTrace(run_timeout_seconds=10)
    now = 10_000_000_000
    fresh = AnalysisTrace(run_timeout_seconds=10)
    error, state = await asyncio.gather(
        investigate(expired), investigate(fresh, git=False, api=False), return_exceptions=True,
    )
    assert isinstance(error, RunDeadlineExceeded) and not error.attempted
    log, = expired.snapshot().steps
    assert log.stage == Stage.LOG and log.status == "failed" and log.deadline_exceeded
    assert log.http_attempts == log.input_bytes == log.accounted_output_tokens == 0
    assert calls == ["log"] and state.final_report is not None
    assert not any(step.deadline_exceeded for step in fresh.snapshot().steps)


async def test_deadline_interrupts_active_branch_and_preserves_completed_findings(monkeypatch):
    calls = configure_provider(monkeypatch)
    respond = httpx.AsyncHTTPTransport.handle_async_request
    cancelled = asyncio.Event()

    async def send(self, request):
        body = json.loads(request.content)
        payload = json.loads(body["messages"][-1]["content"])
        if isinstance(payload, dict) and "http_errors" in payload:
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        return await respond(self, request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace(run_timeout_seconds=3)
    async with asyncio.timeout(10):
        state = await investigate(trace)
    assert cancelled.is_set() and calls == ["log", "git"]
    result = trace.snapshot()
    log, git, api, investigator, report = result.steps
    assert log.status == git.status == report.status == "completed"
    assert api.status == "failed" and api.http_attempts == 1 and api.deadline_exceeded
    assert api.accounted_output_tokens > 0 and api.output_tokens is None
    assert investigator.status == "skipped" and investigator.deadline_exceeded
    assert investigator.http_attempts == investigator.accounted_output_tokens == 0
    assert "time limit" in state.root_cause_analysis.summary
    assert any(section.source == "git" and section.findings for section in state.final_report.sections)
    assert not report.deadline_exceeded
    assert AnalysisMetrics.model_validate_json(result.model_dump_json()) == result
    assert "overall time limit reached" in format_agent_metrics(result)


async def test_retry_wait_uses_only_remaining_run_time(monkeypatch):
    now = 0
    monkeypatch.setattr(metrics, "perf_counter_ns", lambda: now)
    trace = AnalysisTrace(run_timeout_seconds=30)
    now = 28_000_000_000
    requests = []

    async def busy(self, request):
        requests.append(request)
        return httpx.Response(429, headers={"Retry-After": "10"}, json={"error": {"message": "busy"}})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", busy)
    async with asyncio.timeout(6):
        with pytest.raises(RunDeadlineExceeded) as error, trace.measure(Stage.LOG):
            await run_agent(SPEC, "input", model=agent_model())
    step, = trace.snapshot().steps
    assert error.value.attempted and step.deadline_exceeded
    assert step.http_attempts == len(requests) == 1
    assert step.accounted_output_tokens == SPEC.max_tokens


@pytest.mark.parametrize("retry", [True, False])
async def test_deadline_checked_before_retry_and_after_response(monkeypatch, retry):
    now = 0
    monkeypatch.setattr(metrics, "perf_counter_ns", lambda: now)
    calls = []

    async def send(self, request):
        nonlocal now
        now = 10_000_000_000
        calls.append(request)
        if retry:
            return httpx.Response(503, headers={"Retry-After": "0.001"}, json={"error": {"message": "busy"}})
        return responded(request, {"summary": "late"}, 20)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace(run_timeout_seconds=10)
    with pytest.raises(RunDeadlineExceeded), trace.measure(Stage.GIT):
        await run_agent(SPEC, "input", model=agent_model())
    step, = trace.snapshot().steps
    assert step.deadline_exceeded and step.http_attempts == len(calls) == 1
    assert step.input_bytes == len(calls[0].content)
    assert step.accounted_output_tokens == (SPEC.max_tokens if retry else 7)


async def test_external_cancellation_is_not_a_deadline(monkeypatch):
    async def cancel(self, request):
        raise asyncio.CancelledError

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", cancel)
    trace = AnalysisTrace(run_timeout_seconds=10)
    with pytest.raises(asyncio.CancelledError), trace.measure(Stage.LOG):
        await run_agent(SPEC, "input", model=agent_model())
    assert not trace.snapshot().steps[0].deadline_exceeded


def test_agent_timeout_settings(monkeypatch):
    monkeypatch.delenv("AGENT_TIMEOUT_SECONDS", raising=False)
    assert Settings(_env_file=None, database_url="test").agent_timeout_seconds == 60
    monkeypatch.setenv("AGENT_TIMEOUT_SECONDS", "180")
    assert Settings(_env_file=None, database_url="test").agent_timeout_seconds == 180
    for value in ("0", "1.5", "3601"):
        monkeypatch.setenv("AGENT_TIMEOUT_SECONDS", value)
        with pytest.raises(ValidationError, match="agent_timeout_seconds"):
            Settings(_env_file=None, database_url="test")


def test_run_timeout_settings_and_existing_reports(monkeypatch):
    monkeypatch.delenv("OPENROUTER_RUN_TIMEOUT_SECONDS", raising=False)
    assert Settings(_env_file=None, database_url="test").openrouter_run_timeout_seconds == 300
    monkeypatch.setenv("OPENROUTER_RUN_TIMEOUT_SECONDS", "0")
    with pytest.raises(ValidationError, match="openrouter_run_timeout_seconds"):
        Settings(_env_file=None, database_url="test")
    with pytest.raises(ValueError):
        AnalysisTrace(run_timeout_seconds=0)
    old = AnalysisMetrics.model_validate({
        "duration_ms": 10,
        "steps": [{"stage": "log", "status": "completed", "http_attempts": 1, "duration_ms": 8}],
    })
    assert old.run_timeout_seconds is None and not old.steps[0].deadline_exceeded
    assert "time limit" not in format_agent_metrics(old)
