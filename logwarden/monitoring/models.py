from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, false, text
from sqlalchemy.orm import Mapped, mapped_column

from logwarden.db.base import Base
from logwarden.services.models import Service


class LogCursor(Base):
    __tablename__ = "log_cursors"

    service_id: Mapped[UUID] = mapped_column(ForeignKey(Service.id, ondelete="CASCADE"), primary_key=True)
    file_key: Mapped[str | None] = mapped_column(String(100))
    byte_offset: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    anchor: Mapped[str | None] = mapped_column(String(64))
    discarding: Mapped[bool] = mapped_column(server_default=false())
    entries_read: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    invalid_lines: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    last_checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    last_error: Mapped[str | None] = mapped_column(String(200))
