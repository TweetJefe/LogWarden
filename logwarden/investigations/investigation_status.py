from enum import StrEnum

class InvestigationStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class FallbackReason(StrEnum):
    INVESTIGATION_BUDGET = "investigation_budget"
    CONNECTION_BUDGET = "connection_budget"
    DAILY_BUDGET = "daily_budget"
    MONTHLY_BUDGET = "monthly_budget"
    PROVIDER_CREDITS = "openrouter_credits"
    PROVIDER_RATE_LIMIT = "openrouter_rate_limit"


class InvestigationSource(StrEnum):
    MANUAL = "manual"
    AUTOMATIC = "automatic"
