import sqlalchemy as sa
from alembic import op

revision = "ab83286ad67f"
down_revision = "1935a64e8dc0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("services", sa.Column("auto_openrouter_model", sa.String(200)))
    op.add_column("investigations", sa.Column("triggered_at", sa.DateTime(timezone=True)))
    op.add_column("investigations", sa.Column("trigger_log_path", sa.String(1024)))
    op.add_column("investigations", sa.Column("trigger_offset", sa.BigInteger()))
    op.add_column("investigations", sa.Column("trigger_anchor", sa.String(64)))
    op.create_index(
        "uq_investigations_automatic_incident", "investigations", ["incident_id"],
        unique=True, postgresql_where=sa.text("triggered_at IS NOT NULL"),
    )
    op.create_check_constraint(
        "ck_investigations_automatic_trigger", "investigations",
        "(triggered_at IS NULL AND trigger_log_path IS NULL AND trigger_offset IS NULL AND trigger_anchor IS NULL) "
        "OR (triggered_at IS NOT NULL AND queued_at IS NOT NULL AND trigger_log_path IS NOT NULL "
        "AND trigger_offset IS NOT NULL AND trigger_offset > 0 AND trigger_anchor IS NOT NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_investigations_automatic_trigger", "investigations", type_="check")
    op.drop_index("uq_investigations_automatic_incident", table_name="investigations")
    for column in ("trigger_anchor", "trigger_offset", "trigger_log_path", "triggered_at"):
        op.drop_column("investigations", column)
    op.drop_column("services", "auto_openrouter_model")
