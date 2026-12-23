import json
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from logwarden.core.config import Settings
from logwarden.investigations.agents.runtime import run_agent
from logwarden.investigations.cost_budget import CostBudget
from logwarden.investigations.exceptions import (
    AttemptLimitExceeded, CostLimitExceeded, InputSizeLimitExceeded, OutputTokenLimitExceeded, ReportGenerationError,
)
from logwarden.investigations.metrics import AnalysisTrace, Stage
from logwarden.providers.budgets import ConnectionLimits
from tests.agents.provider import SPEC, agent_model, responded


pytestmark = pytest.mark.anyio
PROFILE = replace(agent_model("openrouter/free"), max_output_tokens=4096)
TASK = replace(SPEC, max_tokens=None)


def simulated_model(monkeypatch, *reasons):
    requests = []

    async def send(self, request):
        body = json.loads(request.content)
        reason = reasons[len(requests)]
        requests.append(body)
        output = {"summary": "done"} if reason == "tool_calls" else {"bad": "private output"}
        payload = responded(request, output, 100).json()
        choice = payload["choices"][0]
        if reason == "empty":
            reason = "length"
            choice["message"] = {"role": "assistant", "content": None}
        elif reason == "length":
            choice["message"]["tool_calls"][0]["function"]["arguments"] = '{"summary": "unfinished'
        if reason == "length":
            size = body.get("max_completion_tokens", body.get("max_tokens"))
            payload["usage"].update(completion_tokens=size, total_tokens=100 + size)
        payload["usage"]["completion_tokens_details"] = {"reasoning_tokens": 3}
        if reason != "invalid":
            choice["finish_reason"] = reason
        if reason in {"content_filter", "error", "stop"}:
            choice["message"] = {"role": "assistant", "content": "private text"}
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    return requests


async def run(trace):
    with trace.measure(Stage.LOG):
        return await run_agent(TASK, "input", model=PROFILE)


@pytest.mark.parametrize("reason", ["length", "empty", "invalid", "stop"])
async def test_profile_can_recover_with_one_clean_retry(monkeypatch, reason):
    calls = simulated_model(monkeypatch, reason, "tool_calls")
    connection = ConnectionLimits(id=uuid4(), max_output_tokens_per_run=8192, max_http_attempts_per_run=2)
    trace = AnalysisTrace(stage_connections={Stage.LOG: connection})
    assert (await run(trace)).summary == "done"
    assert len(calls) == 2
    assert [body.get("max_completion_tokens", body.get("max_tokens")) for body in calls] == [4096, 4096]
    assert "private" not in json.dumps(calls[1]) and "unfinished" not in json.dumps(calls[1])
    assert calls[0]["messages"] != calls[1]["messages"]
    if reason == "empty":
        reason = "length"
    first, last = trace.generation_attempts
    assert first.finish_reason == ("tool_call" if reason == "invalid" else reason)
    assert last.finish_reason == "tool_call" and last.http_attempt == 2
    assert first.diagnostics.outcome == ("truncated" if reason == "length" else "invalid_format")
    assert first.diagnostics.input_tokens == 100
    assert first.diagnostics.output_tokens == (4096 if reason == "length" else 7)
    assert first.diagnostics.reasoning_tokens == 3
    assert last.diagnostics.outcome == "parsed"
    assert last.diagnostics.output_tokens == 7
    assert "private" not in first.model_dump_json()
    assert "unfinished" not in first.model_dump_json()
    assert ("cut off" if reason == "length" else "output schema") in json.dumps(calls[1]["messages"])
    step, = trace.snapshot().steps
    assert step.http_attempts == 2 and step.input_tokens == 200
    assert step.accounted_output_tokens == step.output_tokens == (4103 if reason == "length" else 14)


@pytest.mark.parametrize(("reason", "message", "attempts"), [
    ("length", "4096 tokens", 2),
    ("content_filter", "filtered", 1),
    ("error", "provider error", 1),
])
async def test_rejected_response_has_a_safe_reason(monkeypatch, reason, message, attempts):
    calls = simulated_model(monkeypatch, reason, reason)
    trace = AnalysisTrace()
    with pytest.raises(ReportGenerationError, match=message) as exc:
        await run(trace)
    assert len(calls) == attempts
    assert [entry.finish_reason for entry in trace.generation_attempts] == [reason] * attempts
    assert "private" not in str(exc.value) and "unfinished" not in str(exc.value)


@pytest.mark.parametrize(("limits", "exception"), [
    ({"max_http_attempts_per_run": 1}, AttemptLimitExceeded),
    ({"max_output_tokens_per_run": 4096}, OutputTokenLimitExceeded),
])
async def test_repair_respects_provider_budget(monkeypatch, limits, exception):
    calls = simulated_model(monkeypatch, "length")
    connection = ConnectionLimits(id=uuid4(), **limits)
    trace = AnalysisTrace(stage_connections={Stage.LOG: connection})
    with pytest.raises(exception, match="Retry cancelled"):
        await run(trace)
    assert len(calls) == 1
    step, = trace.snapshot().steps
    assert step.http_attempts == 1 and step.output_tokens == step.accounted_output_tokens == 4096
    assert trace.generation_attempts[0].finish_reason == "length"


async def test_repair_respects_run_input_budget(monkeypatch):
    calls = simulated_model(monkeypatch, "invalid")
    initial = AnalysisTrace(max_http_attempts=1)
    with pytest.raises(AttemptLimitExceeded):
        await run(initial)
    size = initial.snapshot().steps[0].input_bytes
    calls.clear()
    trace = AnalysisTrace(max_input_bytes=size)
    with pytest.raises(InputSizeLimitExceeded):
        await run(trace)
    assert len(calls) == 1
    assert trace.snapshot().steps[0].accounted_output_tokens == 7


@pytest.mark.parametrize("block", [False, True])
async def test_unknown_price_stays_reserved_on_invalid_output(monkeypatch, block):
    requests = []
    budget = CostBudget(Decimal("0.04") if block else Decimal("1"))

    async def send(self, request):
        requests.append(request)
        if len(requests) == 1:
            return responded(request, {"bad": "private"}, 50)
        payload = responded(request, {"summary": "done"}, 100).json()
        payload["usage"]["cost"] = 0
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace(cost_budget=budget, max_output_tokens=8192)
    if block:
        with pytest.raises(CostLimitExceeded, match="Retry cancelled"):
            await run(trace)
    else:
        assert (await run(trace)).summary == "done"
    assert len(requests) == (1 if block else 2)
    assert budget.accounted == budget.estimate(len(requests[0].content), 4096)
    assert trace.snapshot().steps[0].accounted_output_tokens == 7 * len(requests)


@pytest.mark.parametrize("name", ["google/gemma-4-31b-it:free", "openrouter/free", "vendor/mandatory:free"])
async def test_reasoning_is_disabled_only_for_selected_gemma(monkeypatch, name):
    calls = simulated_model(monkeypatch, "tool_calls")
    result = await run_agent(TASK, "input", model=replace(PROFILE, model_name=name))
    assert result.summary == "done"
    body, = calls
    assert body["model"] == name
    if name == "google/gemma-4-31b-it:free":
        assert body["reasoning"] == {"enabled": False}
    else:
        assert "reasoning" not in body


def test_default_token_setting(monkeypatch):
    monkeypatch.setenv("AGENT_DEFAULT_OUTPUT_TOKENS", "3072")
    assert Settings(_env_file=None, database_url="test").agent_default_output_tokens == 3072
    monkeypatch.setenv("AGENT_DEFAULT_OUTPUT_TOKENS", "0")
    with pytest.raises(ValidationError, match="agent_default_output_tokens"):
        Settings(_env_file=None, database_url="test")
