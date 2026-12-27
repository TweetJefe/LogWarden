from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from logwarden.db.base import Base


class Evidence(Base):
    __tablename__ = "evidence_snapshots"

    investigation_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("investigations.id", ondelete="CASCADE"), primary_key=True,
    )
    service_name: Mapped[str] = mapped_column(String(100))
    source_path: Mapped[str] = mapped_column(Text)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    matched_count: Mapped[int] = mapped_column(Integer)
    git_context: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    lines: Mapped[list[dict]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
