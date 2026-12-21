from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel

from logwarden.investigations.metrics import Stage


class UsagePeriod(StrEnum):
    TODAY = "today"
    WEEK = "7d"
    MONTH = "month"

    def start(self, now: datetime) -> datetime:
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if self == UsagePeriod.WEEK:
            return today - timedelta(days=6)
        if self == UsagePeriod.MONTH:
            return today.replace(day=1)
        return today


class UsageTotals(BaseModel):
    investigations: int
    automatic: int
    failed: int
    local_fallbacks: int = 0
    missing_metrics: int
    http_attempts: int
    priced_attempts: int
    reported_credits: Decimal | None
    input_tokens: int | None
    output_tokens: int | None
    steps_without_tokens: int


class ModelUsage(UsageTotals):
    model_name: str


class AgentUsage(UsageTotals):
    stage: Stage


class UsageSummary(BaseModel):
    period: UsagePeriod
    start: AwareDatetime
    end: AwareDatetime
    totals: UsageTotals
    by_model: list[ModelUsage]
    by_agent: list[AgentUsage]
