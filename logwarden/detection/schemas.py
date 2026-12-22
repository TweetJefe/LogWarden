from datetime import datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from logwarden.logs.enums import LogLevel

RuleName = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")]
ErrorStatus = Annotated[int, Field(strict=True, ge=400, le=599)]
Threshold = Annotated[int, Field(strict=True, ge=1, le=10000)]
Window = Annotated[int, Field(strict=True, ge=1, le=86400)]
DedupWindow = Annotated[int, Field(strict=True, ge=0, le=86400)]


class RuleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: RuleName
    level: LogLevel | None = None
    status_code: ErrorStatus | None = None
    threshold: Threshold
    window_seconds: Window
    dedup_window_seconds: DedupWindow = 300
    is_enabled: StrictBool = True

    @model_validator(mode="after")
    def require_filter(self) -> Self:
        if self.level is None and self.status_code is None:
            raise ValueError("Provide level or status_code")
        return self


class RuleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: RuleName | None = None
    level: LogLevel | None = None
    status_code: ErrorStatus | None = None
    threshold: Threshold | None = None
    window_seconds: Window | None = None
    dedup_window_seconds: DedupWindow | None = None
    is_enabled: StrictBool | None = None

    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        required = self.model_fields_set - {"level", "status_code"}
        if not self.model_fields_set or any(getattr(self, field) is None for field in required):
            raise ValueError("Supply at least one change. Only filters can be cleared")
        return self


class RuleResponse(RuleCreate):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    service_id: UUID
    created_at: datetime
    updated_at: datetime


class DetectionSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    group_id: UUID
    dedup_window_seconds: int
    service_id: UUID
    rule_id: UUID | None
    rule_name: str
    level: LogLevel | None
    status_code: int | None
    threshold: int
    window_seconds: int


class DetectionResponse(DetectionSummary):
    id: UUID
    triggered_at: datetime
    created_at: datetime


class DetectionGroupResponse(DetectionSummary):
    incident_id: UUID | None
    first_seen_at: datetime
    last_seen_at: datetime
    occurrence_count: int
