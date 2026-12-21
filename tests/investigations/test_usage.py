from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from logwarden.investigations.investigation_status import InvestigationStatus as Status
from logwarden.investigations.models import Investigation
from logwarden.investigations.repository import InvestigationRepository
from logwarden.investigations.usage import UsagePeriod
from tests.investigations.worker_queue import enqueue

pytestmark = pytest.mark.anyio
END = datetime(2027, 1, 2, 15, 30, tzinfo=UTC)
START = datetime(2027, 1, 1, tzinfo=UTC)


def test_periods_use_calendar_days_across_year_boundary():
    assert UsagePeriod.MONTH.start(END) == START
    assert UsagePeriod.TODAY.start(END) == datetime(2027, 1, 2, tzinfo=UTC)
    assert UsagePeriod.WEEK.start(END) == datetime(2026, 12, 27, tzinfo=UTC)


async def record(
    sessions, order, steps, *, provider="openrouter", model="vendor/main",
    finished=START, status=Status.COMPLETED, automatic=True,
):
    run_id = await enqueue(sessions, order, provider=provider, automatic=automatic)
    async with sessions.begin() as session:
        run = await session.get(Investigation, run_id)
        run.model_name = model
        run.status = status
        run.finished_at = finished
        run.accounted_cost = Decimal("99")
        run.result = {
            "errors": [{"message": "secret log line"}],
            "agent_metrics": {"steps": steps} if steps is not None else None,
        }


async def usage(sessions):
    async with sessions() as session:
        result = await InvestigationRepository(session).usage(START, END)
        return result.totals, result.by_model, result.by_agent


async def test_usage_groups_by_agent_and_model_without_double_counting(sessions):
    await record(sessions, 1, [
        {"stage": "log", "status": "completed", "http_attempts": 2, "input_tokens": 23, "output_tokens": 6,
         "cost": {"attempts": 2, "credits": "0.10000000000001"}},
        {"stage": "git", "status": "completed", "http_attempts": 1, "input_tokens": 17, "output_tokens": 4,
         "cost": {"attempts": 1, "credits": "0.20"}},
        {"stage": "api", "status": "skipped", "http_attempts": 0},
        {"stage": "report", "status": "completed", "http_attempts": 0},
    ], provider="OpenRouter")
    await record(sessions, 2, [
        {"stage": "log", "status": "failed", "http_attempts": 2, "accounted_output_tokens": 500,
         "cost": {"attempts": 1, "credits": "0.05"}},
    ], automatic=False, status=Status.FAILED)
    await record(sessions, 3, None, model="vendor/legacy", status=Status.FAILED)
    totals, models, agents = await usage(sessions)
    assert (totals.investigations, totals.failed, totals.automatic, totals.missing_metrics) == (3, 2, 2, 1)
    assert (totals.input_tokens, totals.output_tokens, totals.steps_without_tokens) == (40, 10, 1)
    assert (totals.priced_attempts, totals.http_attempts) == (4, 5)
    assert totals.reported_credits == Decimal("0.35000000000001")
    main, legacy = models
    assert main.model_name == "vendor/main" and main.investigations == 2
    assert main.reported_credits == totals.reported_credits
    assert legacy.reported_credits is legacy.input_tokens is legacy.output_tokens is None
    assert legacy.missing_metrics == 1
    assert {row.stage: row.reported_credits for row in agents} == {
        "log": Decimal("0.15000000000001"), "git": Decimal("0.20"),
    }


async def test_usage_excludes_local_unfinished_and_out_of_period(sessions):
    await record(sessions, 1, [], provider="local")
    await record(sessions, 2, [], finished=END)
    await record(sessions, 3, [], finished=START - timedelta(microseconds=1))
    await record(sessions, 4, [], status=Status.RUNNING, finished=None)
    totals, models, agents = await usage(sessions)
    assert totals.investigations == totals.http_attempts == 0
    assert totals.reported_credits is None
    assert models == agents == []


async def test_same_model_name_on_two_providers_is_grouped_separately(sessions):
    await record(sessions, 1, [
        {"stage": "log", "status": "completed", "http_attempts": 1, "model_provider": "ollama"},
        {"stage": "git", "status": "completed", "http_attempts": 2, "model_provider": "openai_compatible"},
        {"stage": "api", "status": "skipped", "http_attempts": 0, "limit_blocked": True, "model_provider": "ollama"},
    ])
    async with sessions() as session:
        result = await InvestigationRepository(session).usage(START, END, "all")
    assert result.totals.investigations == 1 and result.totals.http_attempts == 3
    assert result.totals.blocked_steps == 1 and result.totals.reported_credits is None
    assert result.by_connection == []
    assert {(row.model_provider, row.model_name, row.http_attempts) for row in result.by_model} == {
        ("ollama", "vendor/main", 1), ("openai-compatible", "vendor/main", 2),
    }


async def test_no_price_differs_from_reported_zero(sessions):
    await record(sessions, 1, [
        {"stage": "log", "status": "failed", "http_attempts": 1, "cost": None},
    ])
    totals, _, _ = await usage(sessions)
    assert totals.http_attempts == 1 and totals.priced_attempts == 0 and totals.reported_credits is None
    await record(sessions, 2, [
        {"stage": "log", "status": "completed", "http_attempts": 1, "cost": {"attempts": 1, "credits": "0"},
         "input_tokens": 10, "output_tokens": 0},
    ])
    totals, _, _ = await usage(sessions)
    assert totals.http_attempts == 2 and totals.priced_attempts == 1 and totals.reported_credits == 0
    assert totals.output_tokens == 0
