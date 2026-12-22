from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from logwarden.incidents.enums import IncidentSource, IncidentStatus


class IncidentCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    service_id: UUID | None = None
    service_name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=2000)
    error_code: int = Field(ge=400, le=599)

    @model_validator(mode="after")
    def require_service(self) -> "IncidentCreate":
        if self.service_id is None and self.service_name is None:
            raise ValueError("Provide service_id or service_name")
        return self


class IncidentResponse(BaseModel):
    id: UUID
    service_id: UUID | None = None
    service_name: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=2000)
    error_code: int | None = Field(ge=400, le=599)
    created_at: datetime
    updated_at: datetime
    group_id: UUID | None = None
    status: IncidentStatus = IncidentStatus.OPEN
    source: IncidentSource = IncidentSource.MANUAL
    occurrence_count: int = Field(default=1, ge=1)
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None
    acknowledged_at: datetime | None = None
    resolved_at: datetime | None = None


class IncidentStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: IncidentStatus


class IncidentStatusChangeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    incident_id: UUID
    from_status: IncidentStatus
    to_status: IncidentStatus
    actor_id: UUID | None
    changed_at: datetime


class IncidentUpdate(BaseModel):
    model_config = ConfigDict(
        str_strip_whitespace=True,
        extra="forbid",
    )

    service_id: UUID | None = None
    service_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
    )
    description: str | None = Field(
        default=None,
        min_length=1,
        max_length=2000,
    )
    error_code: int | None = Field(
        default=None,
        ge=400,
        le=599,
    )

    @model_validator(mode="after")
    def reject_explicit_nulls(self) -> "IncidentUpdate":
        for field_name in self.model_fields_set:
            if getattr(self, field_name) is None:
                raise ValueError(
                    f"Field '{field_name}' cannot be null"
                )

        return self
