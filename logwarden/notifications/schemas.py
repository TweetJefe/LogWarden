from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from logwarden.notifications.enums import NotificationKind


class NotificationResponse(BaseModel):
    id: UUID
    kind: NotificationKind
    incident_id: UUID
    investigation_id: UUID | None
    service_name: str
    error_code: int | None
    created_at: datetime
    read_at: datetime | None


class NotificationFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    unread_only: bool = False
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=2**63 - 1)


class MarkRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[UUID] = Field(min_length=1, max_length=100)


class UnreadCount(BaseModel):
    count: int = Field(ge=0)
