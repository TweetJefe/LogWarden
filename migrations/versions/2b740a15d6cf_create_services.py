import sqlalchemy as sa
from alembic import op

revision = "2b740a15d6cf"
down_revision = "71aa6b8fc254"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "services",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("uuidv7()")),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.String(2000), nullable=False, server_default=""),
        sa.Column("environment", sa.String(16), nullable=False),
        sa.Column("log_path", sa.String(1024), nullable=False),
        sa.Column("is_monitoring_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("auto_investigation", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("name", "environment", name="uq_services_name_environment"),
        sa.CheckConstraint(
            "environment IN ('production', 'staging', 'development')", name="ck_services_environment",
        ),
    )
    op.create_index("ix_services_created_at_id", "services", ["created_at", "id"])
    op.add_column("incidents", sa.Column("service_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_incidents_service_id", "incidents", "services", ["service_id"], ["id"], ondelete="RESTRICT",
    )
    op.create_index("ix_incidents_service_id", "incidents", ["service_id"])


def downgrade() -> None:
    op.drop_index("ix_incidents_service_id", table_name="incidents")
    op.drop_constraint("fk_incidents_service_id", "incidents", type_="foreignkey")
    op.drop_column("incidents", "service_id")
    op.drop_table("services")
