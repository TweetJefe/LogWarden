import asyncio
import json

import pytest
from pydantic import ValidationError

from logwarden.core.config import Settings
from logwarden.desktop.app import format_agent_metrics
from logwarden.investigations.agents.contracts import AgentStatus
from logwarden.investigations.agents.runtime import run_agent
from logwarden.investigations.exceptions import InputSizeLimitExceeded
from logwarden.investigations.metrics import AnalysisMetrics, AnalysisTrace, Stage
from tests.test_agent_runtime import KEY, MODEL, SPEC, transport
from tests.test_ai_report import snapshot
from tests.test_attempt_budget import configure_provider, investigate

pytestmark = pytest.mark.anyio
PROMPT = "Ошибка оплаты"


async def ask(trace, stage, prompt=PROMPT):
    with trace.measure(stage) as step:
        await run_agent(SPEC, prompt, model_name=MODEL, api_key=KEY)
        step.status = AgentStatus.COMPLETED


@pytest.fixture
async def request_size(transport):
    requests, replies = transport
    replies.append({"summary": "done"})
    await ask(AnalysisTrace(), Stage.LOG)
    body = requests.pop().content
    assert json.loads(body)["tools"] and PROMPT in body.decode()
    return len(body)


async def test_exact_byte_limit_and_unsent_reservation(transport, request_size):
    requests, replies = transport
    replies.append({"summary": "done"})
    trace = AnalysisTrace(max_input_bytes=request_size, max_output_tokens=SPEC.max_tokens, max_http_attempts=1)
    with pytest.raises(InputSizeLimitExceeded) as error:
        await ask(trace, Stage.GIT, PROMPT + "!")
    assert not error.value.retry and not requests
    await ask(trace, Stage.API)
    assert len(requests) == 1
    metrics = trace.snapshot()
    blocked, sent = metrics.steps
    assert blocked.blocked_input_bytes == request_size + 1
    assert blocked.http_attempts == blocked.accounted_output_tokens == blocked.input_bytes == 0
    assert sent.input_bytes == request_size and sent.blocked_input_bytes is None
    assert PROMPT not in metrics.model_dump_json()
    assert AnalysisMetrics.model_validate_json(metrics.model_dump_json()) == metrics


@pytest.mark.parametrize("shortfall", [0, 1])
async def test_retry_charged_only_when_sent(transport, request_size, shortfall):
    requests, replies = transport
    replies.extend([503, {"summary": "done"}])
    trace = AnalysisTrace(max_input_bytes=2 * request_size - shortfall, max_output_tokens=2 * SPEC.max_tokens)
    if shortfall:
        with pytest.raises(InputSizeLimitExceeded) as error:
            await ask(trace, Stage.LOG)
        assert error.value.retry
    else:
        await ask(trace, Stage.LOG)
    step, = trace.snapshot().steps
    assert step.http_attempts == len(requests) == 2 - shortfall
    assert step.input_bytes == len(requests) * request_size
    assert step.accounted_output_tokens == len(requests) * SPEC.max_tokens
    assert step.blocked_input_bytes == (request_size if shortfall else None)


async def test_concurrent_branches_share_only_their_own_run_budget(transport, request_size):
    requests, replies = transport
    replies.extend([{"summary": "done"}] * 2)
    traces = [AnalysisTrace(max_input_bytes=request_size) for _ in range(2)]
    results = await asyncio.gather(
        *(ask(trace, stage) for trace in traces for stage in (Stage.GIT, Stage.API)),
        return_exceptions=True,
    )
    assert sum(isinstance(result, InputSizeLimitExceeded) for result in results) == 2
    assert len(requests) == 2
    for trace in traces:
        assert sorted(step.input_bytes for step in trace.snapshot().steps) == [0, request_size]


async def test_optional_agents_can_be_skipped_without_losing_log_report(monkeypatch):
    calls = configure_provider(monkeypatch)
    evidence = snapshot([("ERROR", "database timeout")])
    monkeypatch.setattr("tests.test_attempt_budget.snapshot", lambda messages: evidence)
    baseline = AnalysisTrace()
    await investigate(baseline, git=False, api=False)
    size = baseline.snapshot().steps[0].input_bytes
    calls.clear()
    trace = AnalysisTrace(max_input_bytes=size)
    state = await investigate(trace)
    assert calls == ["log"] and state.final_report.assessment == "hypotheses"
    metrics = trace.snapshot()
    log, git, api, investigator, report = metrics.steps
    assert log.input_bytes == size and report.status == "completed"
    for step in (git, api):
        assert step.status == "skipped" and step.blocked_input_bytes
        assert step.http_attempts == step.input_bytes == 0
    assert investigator.status == "skipped" and investigator.blocked_input_bytes is None
    display = format_agent_metrics(metrics)
    assert f"Объём запросов {size} из {size} байт" in display
    assert "превышает остаток лимита" in display


def test_worker_settings_and_existing_metrics(monkeypatch):
    monkeypatch.delenv("OPENROUTER_MAX_INPUT_BYTES_PER_RUN", raising=False)
    assert Settings(_env_file=None, database_url="test").openrouter_max_input_bytes_per_run == 262144
    monkeypatch.setenv("OPENROUTER_MAX_INPUT_BYTES_PER_RUN", "0")
    with pytest.raises(ValidationError, match="openrouter_max_input_bytes_per_run"):
        Settings(_env_file=None, database_url="test")
    old = AnalysisMetrics.model_validate({
        "duration_ms": 10,
        "steps": [{"stage": "log", "status": "completed", "http_attempts": 1, "duration_ms": 8}],
    })
    assert old.max_input_bytes is None and old.steps[0].input_bytes is None
    assert "байт" not in format_agent_metrics(old)
