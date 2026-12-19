import sqlalchemy as sa
from alembic import op

revision = "1935a64e8dc0"
down_revision = "4f38ad97c012"
branch_labels = None
depends_on = None

STATUSES = "('open', 'acknowledged', 'resolved')"


def upgrade() -> None:
    op.add_column("incidents", sa.Column("group_id", sa.Uuid()))
    op.add_column("incidents", sa.Column("status", sa.String(16), nullable=False, server_default="open"))
    op.add_column("incidents", sa.Column("occurrence_count", sa.BigInteger(), nullable=False, server_default="1"))
    op.add_column("incidents", sa.Column("acknowledged_at", sa.DateTime(timezone=True)))
    op.add_column("incidents", sa.Column("resolved_at", sa.DateTime(timezone=True)))
    for column in ("first_seen_at", "last_seen_at"):
        op.add_column("incidents", sa.Column(column, sa.DateTime(timezone=True)))
    op.execute("UPDATE incidents SET first_seen_at = created_at, last_seen_at = created_at")
    for column in ("first_seen_at", "last_seen_at"):
        op.alter_column("incidents", column, nullable=False, server_default=sa.func.now())
    op.alter_column("incidents", "error_code", nullable=True)
    op.create_check_constraint("ck_incidents_status", "incidents", f"status IN {STATUSES}")
    op.create_check_constraint("ck_incidents_manual_code", "incidents", "error_code IS NOT NULL OR group_id IS NOT NULL")
    op.create_check_constraint("ck_incidents_group_service", "incidents", "group_id IS NULL OR service_id IS NOT NULL")
    op.create_check_constraint(
        "ck_incidents_occurrences", "incidents", "occurrence_count > 0 AND first_seen_at <= last_seen_at",
    )
    op.create_check_constraint(
        "ck_incidents_resolution", "incidents", "(status = 'resolved') = (resolved_at IS NOT NULL)",
    )
    op.create_unique_constraint("uq_incidents_service_group", "incidents", ["service_id", "group_id"])
    op.create_index("ix_incidents_status_created_id", "incidents", ["status", "created_at", "id"])
    op.create_table(
        "incident_status_changes",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("uuidv7()")),
        sa.Column("incident_id", sa.Uuid(), sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("from_status", sa.String(16), nullable=False),
        sa.Column("to_status", sa.String(16), nullable=False),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(f"from_status IN {STATUSES}", name="ck_incident_changes_from"),
        sa.CheckConstraint(f"to_status IN {STATUSES}", name="ck_incident_changes_to"),
    )
    op.create_index("ix_incident_status_changes_incident_id_id", "incident_status_changes", ["incident_id", "id"])


def downgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM incidents WHERE error_code IS NULL) THEN
                RAISE EXCEPTION 'Cannot downgrade while incidents without HTTP codes exist';
            END IF;
        END $$;
    """)
    op.drop_table("incident_status_changes")
    op.drop_index("ix_incidents_status_created_id", table_name="incidents")
    op.drop_constraint("uq_incidents_service_group", "incidents", type_="unique")
    for name in ("resolution", "occurrences", "group_service", "manual_code", "status"):
        op.drop_constraint("ck_incidents_" + name, "incidents", type_="check")
    op.alter_column("incidents", "error_code", nullable=False)
    for column in ("resolved_at", "acknowledged_at", "last_seen_at", "first_seen_at", "occurrence_count", "status", "group_id"):
        op.drop_column("incidents", column)
