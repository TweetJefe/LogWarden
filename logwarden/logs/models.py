from datetime import datetime
from uuid import UUID
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column
from logwarden.db.base import Base

class LogArtifact(Base):
    __tablename__ = "log_artifacts"

    __table_args__ = (
        CheckConstraint(
            "size_bytes > 0",
            name="ck_log_artifacts_size_positive",
        ),
        CheckConstraint(
            "record_count > 0",
            name="ck_log_artifacts_record_count_positive",
        ),
        CheckConstraint(
            "char_length(sha256) = 64",
            name="ck_log_artifacts_sha256_length",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid,
        primary_key=True,
        server_default=text("uuidv7()"),
    )

    incident_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("incidents.id"),
        nullable=False,
        index=True,
    )

    original_filename: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    storage_key: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        unique=True,
    )

    size_bytes: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
    )

    record_count: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
    )

    sha256: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )