import sqlalchemy as sa
from alembic import op

revision = "4f38ad97c012"
down_revision = "76a19bf24d80"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "detection_rules",
        sa.Column("dedup_window_seconds", sa.Integer(), nullable=False, server_default=sa.text("300")),
    )
    op.add_column("detection_rules", sa.Column("last_group_id", sa.Uuid()))
    op.add_column("detection_rules", sa.Column("last_triggered_at", sa.DateTime(timezone=True)))
    op.create_check_constraint(
        "ck_detection_rules_dedup_window", "detection_rules", "dedup_window_seconds BETWEEN 0 AND 86400",
    )
    op.create_check_constraint(
        "ck_detection_rules_group_state", "detection_rules",
        "(last_group_id IS NULL) = (last_triggered_at IS NULL)",
    )

    op.add_column("detections", sa.Column("group_id", sa.Uuid()))
    op.add_column("detections", sa.Column("dedup_window_seconds", sa.Integer()))
    op.execute("UPDATE detections SET group_id = id, dedup_window_seconds = 0")
    op.alter_column("detections", "group_id", nullable=False)
    op.alter_column("detections", "dedup_window_seconds", nullable=False)
    op.create_check_constraint(
        "ck_detections_dedup_window", "detections", "dedup_window_seconds BETWEEN 0 AND 86400",
    )
    op.create_index("ix_detections_service_group_id", "detections", ["service_id", "group_id", "id"])


def downgrade() -> None:
    op.drop_index("ix_detections_service_group_id", table_name="detections")
    op.drop_constraint("ck_detections_dedup_window", "detections", type_="check")
    op.drop_column("detections", "dedup_window_seconds")
    op.drop_column("detections", "group_id")
    op.drop_constraint("ck_detection_rules_group_state", "detection_rules", type_="check")
    op.drop_constraint("ck_detection_rules_dedup_window", "detection_rules", type_="check")
    op.drop_column("detection_rules", "last_triggered_at")
    op.drop_column("detection_rules", "last_group_id")
    op.drop_column("detection_rules", "dedup_window_seconds")
