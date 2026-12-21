from datetime import date

from sqlalchemy import Date, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.investigations.cost_budget import CostChange
from logwarden.investigations.exceptions import (
    DailyCostLimitExceeded,
    MonthlyCostLimitExceeded,
    ReportGenerationError,
)
from logwarden.investigations.models import OpenRouterSpend


async def utc_day(session: AsyncSession) -> date:
    return await session.scalar(select(func.timezone("UTC", func.clock_timestamp()).cast(Date)))


async def apply_period_cost(session: AsyncSession, change: CostChange) -> date:
    reserving = change.reserved_on is None
    day = change.reserved_on or await utc_day(session)
    periods = (
        ("month", day.replace(day=1), change.periods.month, MonthlyCostLimitExceeded),
        ("day", day, change.periods.day, DailyCostLimitExceeded),
    )
    for period, start, limit, error in periods:
        if reserving:
            await session.execute(
                insert(OpenRouterSpend).values(period=period, starts_on=start).on_conflict_do_nothing()
            )
        amount = OpenRouterSpend.accounted_cost + change.delta
        statement = update(OpenRouterSpend).where(
            OpenRouterSpend.period == period, OpenRouterSpend.starts_on == start,
        )
        if reserving and limit is not None:
            statement = statement.where(amount <= limit)
        saved = await session.scalar(
            statement.values(accounted_cost=amount).returning(OpenRouterSpend.period)
        )
        if saved is None:
            if reserving and limit is not None:
                raise error(retry=change.retry)
            raise ReportGenerationError("Не найден период резерва OpenRouter.")
    return day
