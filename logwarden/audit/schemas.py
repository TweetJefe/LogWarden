from datetime import datetime
from typing import Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from logwarden.audit.enums import AuditAction
from logwarden.users.enums import UserRole
from logwarden.users.schemas import Username


class AuditDetails(BaseModel):
    model_config = ConfigDict(extra="forbid")

    previous_username: Username | None = None
    username: Username | None = None
    previous_role: UserRole | None = None
    role: UserRole | None = None
    previous_is_active: bool | None = None
    is_active: bool | None = None
    revoked_sessions: int | None = Field(default=None, ge=0)


class AuditEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    created_at: datetime
    actor_id: UUID | None = Field(description="Null for actions performed outside the API, such as CLI setup")
    target_user_id: UUID
    action: AuditAction
    details: AuditDetails


class AuditFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor_id: UUID | None = None
    target_user_id: UUID | None = None
    action: AuditAction | None = None
    created_from: AwareDatetime | None = Field(default=None, description="Inclusive start with time zone")
    created_to: AwareDatetime | None = Field(default=None, description="Exclusive end with time zone")
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=2**63 - 1)

    @model_validator(mode="after")
    def validate_period(self) -> Self:
        if self.created_from and self.created_to and self.created_from >= self.created_to:
            raise ValueError("created_from must be earlier than created_to")
        return self
