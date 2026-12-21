from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field

from logwarden.investigations.metrics import Stage
from logwarden.providers.configuration import ProviderType

UsageProvider = ProviderType | Literal["all"]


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
    input_bytes: int = 0
    accounted_output_tokens: int = 0
    blocked_steps: int = 0


class ProviderUsage(UsageTotals):
    model_provider: ProviderType = ProviderType.OPENROUTER


class ConnectionUsage(ProviderUsage):
    provider_id: UUID


class ModelUsage(ProviderUsage):
    model_name: str


class AgentUsage(UsageTotals):
    stage: Stage


class UsageBreakdown(BaseModel):
    totals: UsageTotals
    by_model: list[ModelUsage]
    by_agent: list[AgentUsage]
    by_provider: list[ProviderUsage] = Field(default_factory=list)
    by_connection: list[ConnectionUsage] = Field(default_factory=list)


class UsageSummary(UsageBreakdown):
    period: UsagePeriod
    start: AwareDatetime
    end: AwareDatetime
    provider: UsageProvider = ProviderType.OPENROUTER
    provider_id: UUID | None = None
