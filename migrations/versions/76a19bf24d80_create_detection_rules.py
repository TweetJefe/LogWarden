import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "76a19bf24d80"
down_revision = "831d6a57b9e2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "detection_rules",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("uuidv7()")),
        sa.Column("service_id", sa.Uuid(), sa.ForeignKey("services.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("level", sa.String(8)),
        sa.Column("status_code", sa.Integer()),
        sa.Column("threshold", sa.Integer(), nullable=False),
        sa.Column("window_seconds", sa.Integer(), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("matched_at", ARRAY(sa.DateTime(timezone=True)), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("service_id", "name", name="uq_detection_rules_service_name"),
        sa.CheckConstraint("level IS NOT NULL OR status_code IS NOT NULL", name="ck_detection_rules_filter"),
        sa.CheckConstraint(
            "level IN ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL')", name="ck_detection_rules_level",
        ),
        sa.CheckConstraint("status_code BETWEEN 400 AND 599", name="ck_detection_rules_status"),
        sa.CheckConstraint("threshold BETWEEN 1 AND 10000", name="ck_detection_rules_threshold"),
        sa.CheckConstraint("window_seconds BETWEEN 1 AND 86400", name="ck_detection_rules_window"),
    )
    op.create_table(
        "detections",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("uuidv7()")),
        sa.Column("service_id", sa.Uuid(), sa.ForeignKey("services.id", ondelete="CASCADE"), nullable=False),
        sa.Column("rule_id", sa.Uuid(), sa.ForeignKey("detection_rules.id", ondelete="SET NULL")),
        sa.Column("rule_name", sa.String(100), nullable=False),
        sa.Column("level", sa.String(8)),
        sa.Column("status_code", sa.Integer()),
        sa.Column("threshold", sa.Integer(), nullable=False),
        sa.Column("window_seconds", sa.Integer(), nullable=False),
        sa.Column("triggered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_detections_service_id_id", "detections", ["service_id", "id"])
    op.create_index("ix_detections_rule_id", "detections", ["rule_id"])


def downgrade() -> None:
    op.drop_table("detections")
    op.drop_table("detection_rules")
