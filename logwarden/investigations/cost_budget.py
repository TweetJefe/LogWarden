from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal

from logwarden.investigations.exceptions import CostLimitExceeded, ReportGenerationError


@dataclass(slots=True)
class CostBudget:
    limit: Decimal
    prompt_price: int = 1
    completion_price: int = 5
    accounted: Decimal = Decimal(0)
    save: Callable[[Decimal], Awaitable[None]] | None = None
    unavailable: bool = False

    def __post_init__(self):
        if not self.limit.is_finite() or self.limit < 0 or self.prompt_price < 1 or self.completion_price < 1:
            raise ValueError("Invalid OpenRouter cost policy")

    def estimate(self, input_bytes: int, max_tokens: int) -> Decimal:
        return Decimal(input_bytes * self.prompt_price + max_tokens * self.completion_price) / 1_000_000

    async def reserve(self, amount: Decimal, *, retry: bool) -> None:
        if self.accounted + amount > self.limit:
            raise CostLimitExceeded(retry=retry)
        await self._set_total(self.accounted + amount)

    async def settle(self, reserved: Decimal, actual: Decimal) -> None:
        await self._set_total(self.accounted - reserved + actual)

    async def _set_total(self, total: Decimal) -> None:
        if self.unavailable:
            raise ReportGenerationError("Не удалось сохранить расход OpenRouter.")
        if self.save is not None:
            self.unavailable = True
            await self.save(total)
            self.unavailable = False
        self.accounted = total
