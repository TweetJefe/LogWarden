import asyncio
import os
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import partial
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from logwarden.db.base import Base
from logwarden.desktop.app import format_agent_metrics
from logwarden.incidents.models import Incident
from logwarden.investigations.cost_budget import CostBudget, PeriodLimits
from logwarden.investigations.exceptions import (
    DailyCostLimitExceeded,
    MonthlyCostLimitExceeded,
    ReportGenerationError,
)
from logwarden.investigations.metrics import AnalysisMetrics, AnalysisTrace
from logwarden.investigations.models import Investigation, OpenRouterSpend
from logwarden.workers import spend
from logwarden.workers.runner import claim_next, save_cost
from tests.agents.budget import configure_provider, investigate

pytestmark = pytest.mark.anyio


@pytest.fixture
async def sessions():
    url = os.getenv("LOGWARDEN_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LOGWARDEN_TEST_DATABASE_URL to test concurrent cost reservations")
    schema = "test_spend_" + uuid4().hex
    engine = create_async_engine(url, connect_args={"options": f"-csearch_path={schema},pg_catalog"})
    try:
        async with engine.begin() as conn:
            await conn.execute(CreateSchema(schema))
            await conn.run_sync(Base.metadata.create_all)
        try:
            yield async_sessionmaker(engine, expire_on_commit=False)
        finally:
            async with engine.begin() as conn:
                await conn.execute(DropSchema(schema, cascade=True))
    finally:
        await engine.dispose()


async def new_claim(sessions):
    async with sessions() as session:
        async with session.begin():
            incident = Incident(service_name="billing", description="failure", error_code=500)
            session.add(incident)
            await session.flush()
            session.add(Investigation(
                incident_id=incident.id, model_provider="openrouter", model_name="vendor/model",
                queued_at=datetime.now(UTC),
            ))
        return await claim_next(session)


def budget(sessions, claim, limits):
    return CostBudget(
        limit=None, periods=limits, accounted=claim.accounted_cost,
        save=partial(save_cost, sessions, claim),
    )


async def totals(sessions):
    async with sessions() as session:
        rows = await session.scalars(select(OpenRouterSpend))
        return {(row.period, row.starts_on): row.accounted_cost for row in rows}


@pytest.mark.parametrize("scope, error", [("day", DailyCostLimitExceeded), ("month", MonthlyCostLimitExceeded)])
async def test_workers_share_last_available_credit(sessions, scope, error):
    claims = [await new_claim(sessions) for _ in range(2)]
    limits = PeriodLimits(**{scope: Decimal("1")})
    workers = [budget(sessions, claim, limits) for claim in claims]
    barrier = asyncio.Barrier(2)

    async def reserve(worker):
        await barrier.wait()
        return await worker.reserve(Decimal("0.6"), retry=False)

    async with asyncio.timeout(10):
        results = await asyncio.gather(*(reserve(worker) for worker in workers), return_exceptions=True)
    winner, = [i for i, result in enumerate(results) if isinstance(result, date)]
    day = results[winner]
    assert isinstance(results[1 - winner], error)
    assert await totals(sessions) == {
        ("day", day): Decimal("0.6"), ("month", day.replace(day=1)): Decimal("0.6"),
    }
    async with sessions() as session:
        assert sorted(await session.scalars(select(Investigation.accounted_cost))) == [0, Decimal("0.6")]
    await workers[winner].settle(Decimal("0.6"), Decimal("0.4"), day)
    await workers[1 - winner].reserve(Decimal("0.6"), retry=False)
    assert set((await totals(sessions)).values()) == {Decimal(1)}


@pytest.mark.parametrize("scope, description", [("day", "суточный бюджет"), ("month", "месячный бюджет")])
async def test_installation_limit_without_run_cap_preserves_report(sessions, monkeypatch, scope, description):
    calls = configure_provider(monkeypatch)
    limits = PeriodLimits(**{scope: Decimal("0.02")})
    worker = budget(sessions, await new_claim(sessions), limits)
    trace = AnalysisTrace(cost_budget=worker)
    state = await investigate(trace)
    result = trace.snapshot()
    assert result.max_cost is None and calls == ["log"]
    assert state.final_report.assessment == "hypotheses"
    log, git, api, investigator, report = result.steps
    assert log.status == report.status == "completed"
    assert git.status == api.status == investigator.status == "skipped"
    for blocked in (git, api):
        assert blocked.blocked_cost_scope == scope and blocked.blocked_cost > 0
        assert blocked.http_attempts == blocked.accounted_output_tokens == blocked.input_bytes == 0
    assert description in format_agent_metrics(result)
    assert AnalysisMetrics.model_validate_json(result.model_dump_json()) == result
    assert set((await totals(sessions)).values()) == {result.accounted_cost}


async def test_zero_limit_rejects_log_before_network(sessions, monkeypatch):
    calls = configure_provider(monkeypatch)
    worker = budget(sessions, await new_claim(sessions), PeriodLimits(day=Decimal(0)))
    trace = AnalysisTrace(cost_budget=worker)
    with pytest.raises(DailyCostLimitExceeded):
        await investigate(trace)
    assert not calls and not await totals(sessions)
    assert trace.snapshot().steps[0].blocked_cost_scope == "day"


async def test_month_end_settles_against_original_period(sessions, monkeypatch):
    clock = AsyncMock(return_value=date(2026, 12, 31))
    monkeypatch.setattr(spend, "utc_day", clock)
    limits = PeriodLimits(day=Decimal(1), month=Decimal(1))
    worker = budget(sessions, await new_claim(sessions), limits)
    old = await worker.reserve(Decimal(1), retry=False)
    clock.return_value = date(2027, 1, 1)
    new = await worker.reserve(Decimal(1), retry=True)
    await worker.settle(Decimal(1), Decimal("0.2"), old)
    assert await totals(sessions) == {
        ("day", old): Decimal("0.2"), ("month", date(2026, 12, 1)): Decimal("0.2"),
        ("day", new): Decimal(1), ("month", new): Decimal(1),
    }
    assert worker.accounted == Decimal("1.2")


async def test_new_day_preserves_month_and_real_overrun(sessions, monkeypatch):
    clock = AsyncMock(return_value=date(2026, 12, 5))
    monkeypatch.setattr(spend, "utc_day", clock)
    limits = PeriodLimits(day=Decimal(1), month=Decimal("1.5"))
    worker = budget(sessions, await new_claim(sessions), limits)
    day = await worker.reserve(Decimal(1), retry=False)
    await worker.settle(Decimal(1), Decimal("1.1"), day)
    clock.return_value = date(2026, 12, 6)
    with pytest.raises(MonthlyCostLimitExceeded) as error:
        await worker.reserve(Decimal("0.5"), retry=True)
    assert error.value.retry
    await worker.reserve(Decimal("0.4"), retry=False)
    assert await totals(sessions) == {
        ("day", day): Decimal("1.1"), ("day", clock.return_value): Decimal("0.4"),
        ("month", day.replace(day=1)): Decimal("1.5"),
    }


async def test_unknown_cost_survives_recovery_and_stale_worker_cannot_refund(sessions):
    limits = PeriodLimits(day=Decimal(1))
    claim = await new_claim(sessions)
    worker = budget(sessions, claim, limits)
    day = await worker.reserve(Decimal(1), retry=False)
    async with sessions() as session:
        async with session.begin():
            await session.execute(update(Investigation).values(lease_until=datetime(2020, 1, 1, tzinfo=UTC)))
        recovered = await claim_next(session)
    assert recovered.accounted_cost == 1
    with pytest.raises(ReportGenerationError):
        await worker.settle(Decimal(1), Decimal(0), day)
    with pytest.raises(DailyCostLimitExceeded):
        await budget(sessions, recovered, limits).reserve(Decimal("0.01"), retry=False)
    assert set((await totals(sessions)).values()) == {Decimal(1)}
