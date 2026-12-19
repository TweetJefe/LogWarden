from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Index, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from logwarden.db.base import Base


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_time", "created_at", "id"),
        Index("ix_audit_events_actor_time", "actor_id", "created_at", "id"),
        Index("ix_audit_events_target_time", "target_user_id", "created_at", "id"),
        Index("ix_audit_events_action_time", "action", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp(),
    )
    actor_id: Mapped[UUID | None]
    target_user_id: Mapped[UUID]
    action: Mapped[str] = mapped_column(String(48))
    details: Mapped[dict] = mapped_column(JSONB)
