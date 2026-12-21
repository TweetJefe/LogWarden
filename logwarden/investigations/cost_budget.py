from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from logwarden.investigations.exceptions import CostLimitExceeded, ReportGenerationError


@dataclass(frozen=True, slots=True)
class PeriodLimits:
    day: Decimal | None = None
    month: Decimal | None = None
    warning_percent: int = 80

    @property
    def enabled(self) -> bool:
        return self.day is not None or self.month is not None


@dataclass(frozen=True, slots=True)
class CostChange:
    total: Decimal
    delta: Decimal
    periods: PeriodLimits = PeriodLimits()
    reserved_on: date | None = None
    retry: bool = False


@dataclass(slots=True)
class CostBudget:
    limit: Decimal | None
    prompt_price: int = 1
    completion_price: int = 5
    accounted: Decimal = Decimal(0)
    save: Callable[[CostChange], Awaitable[date | None]] | None = None
    periods: PeriodLimits = PeriodLimits()
    unavailable: bool = False

    def __post_init__(self):
        limits = (self.limit, self.periods.day, self.periods.month)
        if any(not value.is_finite() or value < 0 for value in limits if value is not None):
            raise ValueError("Invalid OpenRouter cost limit")
        if self.periods.enabled and self.save is None:
            raise ValueError("Installation limits require a shared cost store")
        if self.prompt_price < 1 or self.completion_price < 1:
            raise ValueError("Invalid OpenRouter cost policy")

    def estimate(self, input_bytes: int, max_tokens: int) -> Decimal:
        return Decimal(input_bytes * self.prompt_price + max_tokens * self.completion_price) / 1_000_000

    async def reserve(self, amount: Decimal, *, retry: bool) -> date | None:
        total = self.accounted + amount
        if self.limit is not None and total > self.limit:
            raise CostLimitExceeded(retry=retry)
        return await self._apply(CostChange(total, amount, self.periods, retry=retry))

    async def settle(self, reserved: Decimal, actual: Decimal, reserved_on: date | None) -> None:
        if self.periods.enabled and reserved_on is None:
            raise ReportGenerationError("Неизвестен период резерва OpenRouter.")
        delta = actual - reserved
        await self._apply(CostChange(self.accounted + delta, delta, self.periods, reserved_on))

    async def _apply(self, change: CostChange) -> date | None:
        if self.unavailable:
            raise ReportGenerationError("Не удалось сохранить расход OpenRouter.")
        day = None
        if self.save is not None:
            try:
                day = await self.save(change)
            except CostLimitExceeded:
                raise
            except BaseException:
                self.unavailable = True
                raise
        self.accounted = change.total
        return day
