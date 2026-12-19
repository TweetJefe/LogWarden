from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Index, func, text
from sqlalchemy.orm import Mapped, mapped_column

from logwarden.db.base import Base
from logwarden.incidents.models import Incident
from logwarden.investigations.models import Investigation
from logwarden.notifications.enums import NotificationKind
from logwarden.users.models import User


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_created_at_id", "created_at", "id"),
        CheckConstraint(
            "(kind IN ('investigation.completed', 'investigation.failed')) = (investigation_id IS NOT NULL)",
            name="ck_notifications_target",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    kind: Mapped[NotificationKind] = mapped_column(Enum(
        NotificationKind, native_enum=False, create_constraint=True, name="ck_notifications_kind",
        values_callable=lambda items: [item.value for item in items], length=32,
    ))
    incident_id: Mapped[UUID] = mapped_column(ForeignKey(Incident.id, ondelete="CASCADE"), index=True)
    investigation_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(Investigation.id, ondelete="CASCADE"), unique=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class NotificationRead(Base):
    __tablename__ = "notification_reads"

    notification_id: Mapped[UUID] = mapped_column(ForeignKey(Notification.id, ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id, ondelete="CASCADE"), primary_key=True)
    read_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
