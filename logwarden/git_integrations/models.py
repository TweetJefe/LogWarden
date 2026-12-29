from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger, CheckConstraint, DateTime, Enum, ForeignKey, Index, LargeBinary, String, UniqueConstraint, func, text, true,
)
from sqlalchemy.orm import Mapped, column_property, mapped_column

from logwarden.db.base import Base
from logwarden.git_integrations.enums import GitProviderType, RepositoryVisibility


class GitConnection(Base):
    __tablename__ = "git_connections"

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    name: Mapped[str] = mapped_column(String(100))
    provider_type: Mapped[GitProviderType] = mapped_column(
        Enum(
            GitProviderType, values_callable=lambda items: [item.value for item in items],
            native_enum=False, create_constraint=True, name="ck_git_connections_provider", length=16,
        )
    )
    base_url: Mapped[str] = mapped_column(String(2048))
    encrypted_token: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True, deferred_raiseload=True)
    has_token: Mapped[bool] = column_property(encrypted_token.is_not(None))
    is_enabled: Mapped[bool] = mapped_column(server_default=true())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
    )

    __table_args__ = (
        Index("uq_git_connections_name", func.lower(name), unique=True),
        CheckConstraint(
            "encrypted_token IS NULL OR octet_length(encrypted_token) BETWEEN 30 AND 4125",
            name="ck_git_connections_token_size",
        ),
        CheckConstraint("name = btrim(name) AND name <> ''", name="ck_git_connections_name"),
        CheckConstraint(
            "(provider_type = 'github' AND base_url = 'https://github.com') OR "
            "(provider_type = 'gitlab' AND base_url ~ '^https://[^/@?#[:space:]]+(/[^?#[:space:]]+)?$')",
            name="ck_git_connections_url",
        ),
    )


class GitRepository(Base):
    __tablename__ = "git_repositories"
    __table_args__ = (
        UniqueConstraint("connection_id", "external_id", name="uq_git_repositories_connection_external_id"),
        CheckConstraint("external_id > 0", name="ck_git_repositories_external_id"),
        CheckConstraint(
            "full_path ~ '^[a-zA-Z0-9._-]+(/[a-zA-Z0-9._-]+)+$' AND full_path !~* '(^|/)[.](git|[.])?(/|$)'",
            name="ck_git_repositories_path",
        ),
        CheckConstraint("default_branch <> ''", name="ck_git_repositories_branch"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    connection_id: Mapped[UUID] = mapped_column(
        ForeignKey("git_connections.id", name="fk_git_repositories_connection", ondelete="RESTRICT"),
    )
    external_id: Mapped[int] = mapped_column(BigInteger)
    full_path: Mapped[str] = mapped_column(String(1024))
    default_branch: Mapped[str | None] = mapped_column(String(512))
    visibility: Mapped[RepositoryVisibility] = mapped_column(
        Enum(
            RepositoryVisibility, values_callable=lambda items: [item.value for item in items],
            native_enum=False, create_constraint=True, name="ck_git_repositories_visibility", length=16,
        )
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
    )
