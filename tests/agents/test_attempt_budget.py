import asyncio

import pytest
from pydantic import ValidationError

from logwarden.core.config import Settings
from logwarden.desktop.app import format_agent_metrics
from logwarden.investigations.exceptions import AttemptLimitExceeded
from logwarden.investigations.metrics import AnalysisMetrics, AnalysisTrace, Stage
from tests.agents.budget import configure_provider, investigate
from tests.support.reports import draft

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("limit", [1, 2, 3, 4])
async def test_attempt_limit_shared_by_all_stages(monkeypatch, limit):
    calls = configure_provider(monkeypatch)
    trace = AnalysisTrace(max_http_attempts=limit)
    state = await investigate(trace)
    metrics = trace.snapshot()
    assert metrics.max_http_attempts == limit
    assert len(calls) == sum(step.http_attempts for step in metrics.steps) == limit
    assert calls[0] == "log" and len(set(calls)) == len(calls)
    assert ("investigator" in calls) == (limit == 4)
    assert state.require_report().summary == draft(1).summary
    assert metrics.steps[-1].stage == Stage.REPORT and metrics.steps[-1].status == "completed"
    assert state.final_report is not None
    blocked = [step for step in metrics.steps if step.limit_blocked]
    assert len(blocked) == {1: 2, 2: 2, 3: 1, 4: 0}[limit]
    for step in blocked:
        assert step.http_attempts == 0 and step.status == "skipped"
        section, = [item for item in state.final_report.sections if item.source == step.stage]
        assert "лимит" in section.summary and not section.findings
    assert f"HTTP-попыток {limit} из {limit}" in format_agent_metrics(metrics)
    assert ("исчерпан лимит запросов" in format_agent_metrics(metrics)) == bool(blocked)


async def test_blocked_log_retry_stops_graph_before_optional_agents(monkeypatch):
    calls = configure_provider(monkeypatch, fail_on={"log"})
    trace = AnalysisTrace(max_http_attempts=2)
    with pytest.raises(AttemptLimitExceeded, match="Повтор"):
        await investigate(trace)
    assert calls == ["log", "log"]
    step, = trace.snapshot().steps
    assert step.status == "failed" and step.limit_blocked and step.http_attempts == 2


@pytest.mark.parametrize("agent", ["api", "git", "investigator"])
async def test_blocked_optional_retry_preserves_report(monkeypatch, agent):
    calls = configure_provider(monkeypatch, fail_on={agent})
    limit = 4 if agent == "investigator" else 2
    trace = AnalysisTrace(max_http_attempts=limit)
    state = await investigate(trace, git=agent != "api", api=agent != "git")
    assert len(calls) == limit and calls[-1] == agent
    failed, = [step for step in trace.snapshot().steps if step.limit_blocked]
    assert failed.stage == agent and failed.status == "failed" and failed.http_attempts == 1
    section, = [item for item in state.final_report.sections if item.source == agent]
    assert "Повтор" in section.summary and not section.findings
    assert state.require_report().summary == draft(1).summary


async def test_concurrent_runs_have_independent_limits(monkeypatch):
    calls = configure_provider(monkeypatch)
    traces = [AnalysisTrace(max_http_attempts=n) for n in (1, 3)]
    await asyncio.gather(*(investigate(trace) for trace in traces))
    assert len(calls) == 4
    assert [sum(step.http_attempts for step in t.snapshot().steps) for t in traces] == [1, 3]


async def test_old_metrics_remain_readable():
    metrics = AnalysisMetrics.model_validate({
        "duration_ms": 100,
        "steps": [{"stage": "log", "status": "completed", "http_attempts": 1, "duration_ms": 80}],
    })
    assert metrics.max_http_attempts is None and not metrics.steps[0].limit_blocked
    assert "HTTP-попыток 1 из" not in format_agent_metrics(metrics)


async def test_worker_settings_reject_nonpositive_limits(monkeypatch):
    monkeypatch.delenv("OPENROUTER_MAX_ATTEMPTS_PER_RUN", raising=False)
    assert Settings(_env_file=None, database_url="test").openrouter_max_attempts_per_run == 12
    monkeypatch.setenv("OPENROUTER_MAX_ATTEMPTS_PER_RUN", "0")
    with pytest.raises(ValidationError, match="openrouter_max_attempts_per_run"):
        Settings(_env_file=None, database_url="test")
