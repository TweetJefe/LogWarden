from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Index, String, UniqueConstraint, false, func, text
from sqlalchemy.orm import Mapped, mapped_column

from logwarden.db.base import Base
from logwarden.services.enums import Environment


class Service(Base):
    __tablename__ = "services"
    __table_args__ = (
        UniqueConstraint("name", "environment", name="uq_services_name_environment"),
        CheckConstraint(
            "auto_model_profile_id IS NULL OR auto_openrouter_model IS NULL", name="ck_services_auto_model_source",
        ),
        Index("ix_services_created_at_id", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(2000), server_default="")
    environment: Mapped[Environment] = mapped_column(
        Enum(
            Environment, values_callable=lambda items: [item.value for item in items],
            native_enum=False, create_constraint=True, name="ck_services_environment", length=16,
        )
    )
    git_repository: Mapped[str | None] = mapped_column(String(512))
    git_repository_disabled: Mapped[bool] = mapped_column(server_default=false())
    log_path: Mapped[str] = mapped_column(String(1024))
    is_monitoring_enabled: Mapped[bool] = mapped_column(server_default=false())
    auto_investigation: Mapped[bool] = mapped_column(server_default=false())
    auto_model_profile_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("model_profiles.id", name="fk_services_auto_profile", ondelete="RESTRICT"), index=True,
    )
    auto_openrouter_model: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
    )


class ServiceDeployment(Base):
    __tablename__ = "service_deployments"
    __table_args__ = (
        CheckConstraint("commit_sha ~ '^([a-f0-9]{40}|[a-f0-9]{64})$'", name="ck_service_deployment_sha"),
    )

    service_id: Mapped[UUID] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"), primary_key=True)
    deployed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    git_repository: Mapped[str] = mapped_column(String(512))
    commit_sha: Mapped[str] = mapped_column(String(64))
    detached_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
