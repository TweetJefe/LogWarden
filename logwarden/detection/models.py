from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Index, String, UniqueConstraint, func, text, true
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from logwarden.db.base import Base
from logwarden.logs.enums import LogLevel
from logwarden.services.models import Service


class DetectionRule(Base):
    __tablename__ = "detection_rules"
    __table_args__ = (
        UniqueConstraint("service_id", "name", name="uq_detection_rules_service_name"),
        CheckConstraint("level IS NOT NULL OR status_code IS NOT NULL", name="ck_detection_rules_filter"),
        CheckConstraint("status_code BETWEEN 400 AND 599", name="ck_detection_rules_status"),
        CheckConstraint("threshold BETWEEN 1 AND 10000", name="ck_detection_rules_threshold"),
        CheckConstraint("window_seconds BETWEEN 1 AND 86400", name="ck_detection_rules_window"),
        CheckConstraint("dedup_window_seconds BETWEEN 0 AND 86400", name="ck_detection_rules_dedup_window"),
        CheckConstraint(
            "(last_group_id IS NULL) = (last_triggered_at IS NULL)", name="ck_detection_rules_group_state",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    service_id: Mapped[UUID] = mapped_column(ForeignKey(Service.id, ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))
    level: Mapped[LogLevel | None] = mapped_column(
        Enum(LogLevel, native_enum=False, create_constraint=True, name="ck_detection_rules_level"),
    )
    status_code: Mapped[int | None]
    threshold: Mapped[int]
    window_seconds: Mapped[int]
    dedup_window_seconds: Mapped[int] = mapped_column(server_default=text("300"))
    last_group_id: Mapped[UUID | None]
    last_triggered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_enabled: Mapped[bool] = mapped_column(server_default=true())
    matched_at: Mapped[list[datetime]] = mapped_column(ARRAY(DateTime(timezone=True)), server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Detection(Base):
    __tablename__ = "detections"
    __table_args__ = (
        Index("ix_detections_service_id_id", "service_id", "id"),
        Index("ix_detections_service_group_id", "service_id", "group_id", "id"),
        CheckConstraint("dedup_window_seconds BETWEEN 0 AND 86400", name="ck_detections_dedup_window"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    service_id: Mapped[UUID] = mapped_column(ForeignKey(Service.id, ondelete="CASCADE"))
    rule_id: Mapped[UUID | None] = mapped_column(ForeignKey(DetectionRule.id, ondelete="SET NULL"), index=True)
    group_id: Mapped[UUID]
    dedup_window_seconds: Mapped[int]
    rule_name: Mapped[str] = mapped_column(String(100))
    level: Mapped[LogLevel | None] = mapped_column(Enum(LogLevel, native_enum=False))
    status_code: Mapped[int | None]
    threshold: Mapped[int]
    window_seconds: Mapped[int]
    triggered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
