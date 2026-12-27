from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, func, text, true
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from logwarden.db.base import Base
from logwarden.providers.models import ProviderConfiguration


class ModelProfile(Base):
    __tablename__ = "model_profiles"

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    name: Mapped[str] = mapped_column(String(100))
    provider_id: Mapped[UUID] = mapped_column(
        ForeignKey("provider_configurations.id", name="fk_model_profiles_provider", ondelete="RESTRICT"), index=True,
    )
    provider: Mapped[ProviderConfiguration] = relationship(lazy="joined", innerjoin=True, viewonly=True)
    model_name: Mapped[str] = mapped_column(String(200))
    free_fallback_models: Mapped[list[str]] = mapped_column(ARRAY(String(200)), server_default=text("'{}'"))
    temperature: Mapped[float | None]
    max_output_tokens: Mapped[int | None]
    timeout_seconds: Mapped[int | None]
    is_enabled: Mapped[bool] = mapped_column(server_default=true())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
    )

    __table_args__ = (
        Index("uq_model_profiles_name", func.lower(name), unique=True),
        CheckConstraint("name = btrim(name) AND name <> ''", name="ck_model_profiles_name"),
        CheckConstraint("model_name = btrim(model_name) AND model_name <> ''", name="ck_model_profiles_model"),
        CheckConstraint("cardinality(free_fallback_models) <= 3", name="ck_model_profiles_free_fallbacks"),
        CheckConstraint("temperature BETWEEN 0 AND 2", name="ck_model_profiles_temperature"),
        CheckConstraint("timeout_seconds BETWEEN 1 AND 3600", name="ck_model_profiles_timeout"),
        CheckConstraint("max_output_tokens > 0", name="ck_model_profiles_tokens"),
    )
