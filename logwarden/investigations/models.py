from datetime import date, datetime
from decimal import Decimal
from uuid import UUID
from sqlalchemy import BigInteger, CheckConstraint, DateTime, Enum, ForeignKey, Index, JSON, Numeric, String, Text, Uuid, false, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from logwarden.db.base import Base
from logwarden.investigations.investigation_status import InvestigationSource, InvestigationStatus


class OpenRouterSpend(Base):
    __tablename__ = "openrouter_spend"
    __table_args__ = (
        CheckConstraint("period IN ('day', 'month')", name="ck_openrouter_spend_period"),
        CheckConstraint("accounted_cost >= 0", name="ck_openrouter_spend_nonnegative"),
    )

    period: Mapped[str] = mapped_column(String(5), primary_key=True)
    starts_on: Mapped[date] = mapped_column(primary_key=True)
    accounted_cost: Mapped[Decimal] = mapped_column(Numeric, server_default=text("0"))


class Investigation(Base):
    __tablename__ = 'investigations'

    __table_args__ = (
        Index(
            "uq_investigations_automatic_incident", "incident_id", unique=True,
            postgresql_where=text("triggered_at IS NOT NULL"),
        ),
        CheckConstraint(
            "(triggered_at IS NULL AND trigger_log_path IS NULL AND trigger_offset IS NULL AND trigger_anchor IS NULL) "
            "OR (triggered_at IS NOT NULL AND queued_at IS NOT NULL AND trigger_log_path IS NOT NULL "
            "AND trigger_offset IS NOT NULL AND trigger_offset > 0 AND trigger_anchor IS NOT NULL)",
            name="ck_investigations_automatic_trigger",
        ),
        Index("ix_investigations_auto_started_at", "started_at",
              postgresql_where=text("triggered_at IS NOT NULL AND started_at IS NOT NULL")),
        Index("ix_investigations_work_queue", "queued_at", "id",
              postgresql_where=text("queued_at IS NOT NULL AND status IN ('pending', 'running')")),
    )

    triggered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trigger_log_path: Mapped[str | None] = mapped_column(String(1024))
    trigger_offset: Mapped[int | None] = mapped_column(BigInteger)
    trigger_anchor: Mapped[str | None] = mapped_column(String(64))
    queued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_costs: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    cost_limit: Mapped[Decimal | None] = mapped_column(Numeric)
    accounted_cost: Mapped[Decimal] = mapped_column(Numeric, server_default=text("0"))
    model_profile: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    agent_profiles: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    fallback_profiles: Mapped[list[dict] | None] = mapped_column(JSONB(none_as_null=True))
    local_only: Mapped[bool] = mapped_column(server_default=false())
    uses_openrouter: Mapped[bool | None]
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

    @property
    def model_profile_id(self) -> UUID | None:
        return UUID(self.model_profile["id"]) if self.model_profile is not None else None

    @property
    def agent_profile_ids(self) -> dict[str, UUID]:
        return {stage: UUID(profile["id"]) for stage, profile in (self.agent_profiles or {}).items()}

    @property
    def fallback_profile_ids(self) -> list[UUID]:
        return [UUID(profile["id"]) for profile in self.fallback_profiles or ()]

    @property
    def source(self) -> InvestigationSource:
        if self.triggered_at is not None:
            return InvestigationSource.AUTOMATIC
        return InvestigationSource.MANUAL
