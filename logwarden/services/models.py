from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum, Index, String, UniqueConstraint, false, func, text
from sqlalchemy.orm import Mapped, mapped_column

from logwarden.db.base import Base
from logwarden.services.enums import Environment


class Service(Base):
    __tablename__ = "services"
    __table_args__ = (
        UniqueConstraint("name", "environment", name="uq_services_name_environment"),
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
    log_path: Mapped[str] = mapped_column(String(1024))
    is_monitoring_enabled: Mapped[bool] = mapped_column(server_default=false())
    auto_investigation: Mapped[bool] = mapped_column(server_default=false())
    auto_openrouter_model: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
    )
