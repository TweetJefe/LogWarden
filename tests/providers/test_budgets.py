from decimal import Decimal
from uuid import uuid4

import httpx
import pytest

from logwarden.desktop.app import format_agent_metrics
from logwarden.investigations.cost_budget import CostBudget
from logwarden.investigations.exceptions import (
    AttemptLimitExceeded, InputSizeLimitExceeded, OutputTokenLimitExceeded, ProviderCostLimitExceeded,
)
from logwarden.investigations.metrics import AnalysisTrace, Stage
from logwarden.providers.budgets import ConnectionLimits
from tests.agents.budget import configure_provider, investigate

pytestmark = pytest.mark.anyio


def request():
    return httpx.Request("POST", "https://example.invalid", content=b"ab")


async def test_agents_share_one_connection_without_using_other_connections_or_cloud_quota():
    gpu = ConnectionLimits(id=uuid4(), max_http_attempts_per_run=1, max_output_tokens_per_run=10)
    other = gpu.model_copy(update={"id": uuid4()})
    trace = AnalysisTrace(
        stage_models={
            Stage.LOG: ("ollama", "qwen"), Stage.GIT: ("ollama", "qwen"),
            Stage.API: ("ollama", "qwen"), Stage.INVESTIGATOR: ("openrouter", "vendor/model"),
        },
        stage_connections={Stage.LOG: gpu, Stage.GIT: gpu, Stage.API: other},
        max_http_attempts=1, max_output_tokens=3,
    )
    with trace.measure(Stage.LOG) as first:
        assert first.reserve_output(50) == 10
        await first.count_attempt(request())
        first.record_tokens(3, 5)
    with trace.measure(Stage.GIT) as second:
        assert second.reserve_output(50) == 5
        with pytest.raises(AttemptLimitExceeded):
            await second.count_attempt(request())
    with trace.measure(Stage.API) as third:
        assert third.reserve_output(50) == 10
        await third.count_attempt(request())
    with trace.measure(Stage.INVESTIGATOR) as cloud:
        assert cloud.reserve_output(50) == 3
        await cloud.count_attempt(request())
        await cloud.record_cost(Decimal("0.1"))
    formatted = format_agent_metrics(trace.snapshot(), "ollama")
    assert "OpenRouter · HTTP attempts 1 of 1" in formatted
    assert "OpenRouter · 0.1 credits" in formatted
    assert "Ollama · qwen" in formatted
    assert "attempts reported" not in formatted
    assert [s.provider_id for s in trace.snapshot().steps] == [gpu.id, gpu.id, other.id, None]


async def test_parallel_reservations_and_retries_obey_both_caps():
    connection = ConnectionLimits(id=uuid4(), max_output_tokens_per_run=7, max_input_bytes_per_run=4)
    trace = AnalysisTrace(
        stage_connections={Stage.LOG: connection, Stage.GIT: connection}, max_output_tokens=9,
    )
    with trace.measure(Stage.LOG) as first, trace.measure(Stage.GIT) as second:
        assert first.reserve_output(4) == 4
        assert second.reserve_output(8) == 3
        await first.count_attempt(request())
        with pytest.raises(OutputTokenLimitExceeded):
            await first.count_attempt(request())
        await second.count_attempt(request())
        with pytest.raises(InputSizeLimitExceeded):
            await second.count_attempt(request())
    with trace.measure(Stage.API) as other:
        assert other.reserve_output(20) == 2


async def test_connection_cost_reservations_survive_recovery_and_settle_independently():
    changes = []

    async def save(change):
        changes.append(change)

    cloud = ConnectionLimits(id=uuid4(), max_cost_per_run=Decimal("0.5"))
    other = ConnectionLimits(id=uuid4())
    budget = CostBudget(limit=Decimal("1"), save=save)
    await budget.reserve(Decimal("0.5"), retry=False, connection=cloud)
    await budget.settle(Decimal("0.5"), Decimal("0.2"), None, connection=cloud)
    last = changes[-1]
    recovered = CostBudget(limit=Decimal("1"), accounted=last.total, provider_costs=last.provider_costs, save=save)
    with pytest.raises(ProviderCostLimitExceeded):
        await recovered.reserve(Decimal("0.4"), retry=True, connection=cloud)
    assert len(changes) == 2 and recovered.accounted == Decimal("0.2")
    await recovered.reserve(Decimal("0.4"), retry=False, connection=other)
    await recovered.reserve(Decimal("0.3"), retry=False, connection=cloud)
    assert changes[-1].provider_costs == {str(cloud.id): "0.5", str(other.id): "0.4"}
    assert recovered.accounted == Decimal("0.9")


async def test_blocked_git_connection_does_not_skip_synthesis_on_another_connection(monkeypatch):
    calls = configure_provider(monkeypatch)
    trace = AnalysisTrace(
        cost_budget=CostBudget(limit=None, connection_only=True),
        stage_connections={
            Stage.GIT: ConnectionLimits(id=uuid4(), max_cost_per_run=Decimal(0)),
            Stage.INVESTIGATOR: ConnectionLimits(id=uuid4()),
        },
    )
    state = await investigate(trace, local_fallback=True)
    assert calls == ["log", "api", "investigator"]
    assert trace.snapshot().steps[1].blocked_cost_scope == "provider"
    assert state.root_cause_analysis.status == "completed"


def test_only_capped_connection_requires_price_limits():
    budget = CostBudget(limit=None, connection_only=True)
    cloud = ConnectionLimits(id=uuid4(), max_cost_per_run=Decimal("1"))
    trace = AnalysisTrace(cost_budget=budget, stage_connections={Stage.LOG: cloud, Stage.GIT: ConnectionLimits(id=uuid4())})
    with trace.measure(Stage.LOG) as first:
        assert first.cost_budget is budget
    with trace.measure(Stage.GIT) as second:
        assert second.cost_budget is None
