from enum import StrEnum

class InvestigationStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class InvestigationSource(StrEnum):
    MANUAL = "manual"
    AUTOMATIC = "automatic"
