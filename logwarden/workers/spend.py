from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import Date, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.investigations.cost_budget import CostChange
from logwarden.investigations.exceptions import (
    CostLimitExceeded,
    DailyCostLimitExceeded,
    MonthlyCostLimitExceeded,
    ReportGenerationError,
)
from logwarden.investigations.models import OpenRouterSpend
from logwarden.notifications.enums import NotificationKind
from logwarden.notifications.models import Notification


@dataclass(frozen=True)
class BudgetRefusal:
    error: CostLimitExceeded
    start: date
    limit: Decimal
    used: Decimal
    requested: Decimal


async def notify_budget(
    session: AsyncSession, period: str, start: date, limit: Decimal, used: Decimal,
    *, requested: Decimal | None = None,
) -> None:
    if used >= limit:
        kind = NotificationKind.BUDGET_EXHAUSTED
        requested = None
    elif requested is not None:
        kind = NotificationKind.BUDGET_BLOCKED
    else:
        kind = NotificationKind.BUDGET_WARNING
        exhausted = await session.scalar(select(Notification.id).where(
            Notification.budget_period == period, Notification.budget_start == start,
            Notification.kind == NotificationKind.BUDGET_EXHAUSTED,
        ))
        if exhausted is not None:
            return
    await session.execute(
        insert(Notification).values(
            kind=kind, budget_period=period, budget_start=start,
            budget_limit=limit, budget_used=used, budget_requested=requested,
        ).on_conflict_do_nothing(constraint="uq_notifications_budget")
    )


async def utc_day(session: AsyncSession) -> date:
    return await session.scalar(select(func.timezone("UTC", func.clock_timestamp()).cast(Date)))


async def apply_period_cost(session: AsyncSession, change: CostChange) -> date | BudgetRefusal:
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
        key = (
            OpenRouterSpend.period == period, OpenRouterSpend.starts_on == start,
        )
        if reserving and limit is not None:
            balance = select(OpenRouterSpend.accounted_cost, amount > limit).where(*key).with_for_update()
            used, blocked = (await session.execute(balance)).one()
            if blocked:
                return BudgetRefusal(error(retry=change.retry), start, limit, used, change.delta)
        saved = await session.scalar(
            update(OpenRouterSpend).where(*key).values(accounted_cost=amount).returning(OpenRouterSpend.accounted_cost)
        )
        if saved is None:
            raise ReportGenerationError("OpenRouter reservation period not found.")
        if limit is not None and saved * 100 >= limit * change.periods.warning_percent:
            await notify_budget(session, period, start, limit, saved)
    return day
