from datetime import datetime
from uuid import UUID
from sqlalchemy import JSON, DateTime, Enum, ForeignKey, Index, Text, Uuid, func, text
from sqlalchemy.orm import Mapped, mapped_column
from logwarden.db.base import Base
from logwarden.investigations.investigation_status import InvestigationStatus


class Investigation(Base):
    __tablename__ = 'investigations'

    __table_args__ = (
        Index("ix_investigations_work_queue", "queued_at", "id",
              postgresql_where=text("queued_at IS NOT NULL AND status IN ('pending', 'running')")),
    )

    queued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))

    id: Mapped[UUID] = mapped_column(
        Uuid,
        primary_key=True,
        server_default=text("uuidv7()"),
    )

    incident_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("incidents.id"),
        nullable=False,
    )

    status: Mapped[InvestigationStatus] = mapped_column(
        Enum(
            InvestigationStatus,
            values_callable=lambda statuses: [status.value for status in statuses],
            native_enum=False,
            create_constraint=True,
            name="ck_investigations_status",
        ),
        nullable=False,
        server_default=InvestigationStatus.PENDING.value,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    model_provider: Mapped[str] = mapped_column(
        nullable=False,
    )

    model_name: Mapped[str] = mapped_column(
        nullable=False,
    )

    error_message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
