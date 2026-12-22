from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Enum, Index, LargeBinary, Numeric, String, false, func, text, true
from sqlalchemy.orm import Mapped, column_property, mapped_column

from logwarden.db.base import Base
from logwarden.providers.configuration import ProviderType


class ProviderConfiguration(Base):
    __tablename__ = "provider_configurations"

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    name: Mapped[str] = mapped_column(String(100))
    provider_type: Mapped[ProviderType] = mapped_column(
        Enum(
            ProviderType, values_callable=lambda items: [item.value for item in items],
            native_enum=False, create_constraint=True, name="ck_provider_configurations_type", length=32,
        )
    )
    base_url: Mapped[str | None] = mapped_column(String(2048))
    output_mode: Mapped[str | None] = mapped_column(String(16))
    max_http_attempts_per_run: Mapped[int | None]
    max_input_bytes_per_run: Mapped[int | None]
    max_output_tokens_per_run: Mapped[int | None]
    max_cost_per_run: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    encrypted_api_key: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True, deferred_raiseload=True)
    has_api_key: Mapped[bool] = column_property(encrypted_api_key.is_not(None))
    is_enabled: Mapped[bool] = mapped_column(server_default=true())
    is_default: Mapped[bool] = mapped_column(server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
    )

    __table_args__ = (
        CheckConstraint("max_http_attempts_per_run > 0", name="ck_provider_http_attempts"),
        CheckConstraint("max_input_bytes_per_run > 0", name="ck_provider_input_bytes"),
        CheckConstraint("max_output_tokens_per_run > 0", name="ck_provider_output_tokens"),
        CheckConstraint(
            "max_cost_per_run IS NULL OR (provider_type = 'openrouter' AND max_cost_per_run >= 0 "
            "AND max_cost_per_run <> 'NaN'::numeric)", name="ck_provider_cost",
        ),
        Index("uq_provider_configurations_name", func.lower(name), unique=True),
        Index("uq_provider_configurations_default", "provider_type", unique=True, postgresql_where=is_default),
        CheckConstraint(
            "encrypted_api_key IS NULL OR octet_length(encrypted_api_key) BETWEEN 30 AND 4125",
            name="ck_provider_configurations_key_size",
        ),
        CheckConstraint("name = btrim(name) AND name <> ''", name="ck_provider_configurations_name"),
        CheckConstraint(
            "(provider_type = 'openrouter' AND base_url IS NULL) OR "
            "(provider_type <> 'openrouter' AND base_url IS NOT NULL AND "
            "base_url ~ '^https?://[^/@?#[:space:]]+(/[^?#[:space:]]*)?$')",
            name="ck_provider_configurations_url",
        ),
        CheckConstraint(
            "(provider_type = 'openai-compatible' AND output_mode IS NOT NULL "
            "AND output_mode IN ('native', 'tool', 'prompted')) OR "
            "(provider_type <> 'openai-compatible' AND output_mode IS NULL)",
            name="ck_provider_configurations_mode",
        ),
    )
