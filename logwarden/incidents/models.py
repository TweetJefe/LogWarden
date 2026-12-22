from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger, CheckConstraint, DateTime, Enum, ForeignKey, Index, String, UniqueConstraint, func, text,
)
from sqlalchemy.orm import Mapped, mapped_column

from logwarden.db.base import Base
from logwarden.incidents.enums import IncidentSource, IncidentStatus
from logwarden.services.models import Service
from logwarden.users.models import User


def status_type(name: str) -> Enum:
    return Enum(
        IncidentStatus, values_callable=lambda items: [item.value for item in items],
        native_enum=False, create_constraint=True, name=name, length=16,
    )


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        CheckConstraint("error_code >= 400 AND error_code <= 599", name="ck_incidents_error_code_range"),
        CheckConstraint("error_code IS NOT NULL OR group_id IS NOT NULL", name="ck_incidents_manual_code"),
        CheckConstraint("group_id IS NULL OR service_id IS NOT NULL", name="ck_incidents_group_service"),
        CheckConstraint("occurrence_count > 0 AND first_seen_at <= last_seen_at", name="ck_incidents_occurrences"),
        CheckConstraint("(status = 'resolved') = (resolved_at IS NOT NULL)", name="ck_incidents_resolution"),
        UniqueConstraint("service_id", "group_id", name="uq_incidents_service_group"),
        Index("ix_incidents_status_created_id", "status", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    service_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(Service.id, name="fk_incidents_service_id", ondelete="RESTRICT"), index=True,
    )
    group_id: Mapped[UUID | None]
    service_name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(2000))
    error_code: Mapped[int | None]
    status: Mapped[IncidentStatus] = mapped_column(status_type("ck_incidents_status"), server_default="open")
    occurrence_count: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
    )

    @property
    def source(self) -> IncidentSource:
        return IncidentSource.AUTOMATIC if self.group_id is not None else IncidentSource.MANUAL


class IncidentStatusChange(Base):
    __tablename__ = "incident_status_changes"
    __table_args__ = (Index("ix_incident_status_changes_incident_id_id", "incident_id", "id"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    incident_id: Mapped[UUID] = mapped_column(ForeignKey(Incident.id, ondelete="CASCADE"))
    from_status: Mapped[IncidentStatus] = mapped_column(status_type("ck_incident_changes_from"))
    to_status: Mapped[IncidentStatus] = mapped_column(status_type("ck_incident_changes_to"))
    actor_id: Mapped[UUID | None] = mapped_column(ForeignKey(User.id, ondelete="SET NULL"))
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
