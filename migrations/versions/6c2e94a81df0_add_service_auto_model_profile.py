import sqlalchemy as sa
from alembic import op

revision = "6c2e94a81df0"
down_revision = "1f9bac02e4d7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("services", sa.Column("auto_model_profile_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_services_auto_profile", "services", "model_profiles", ["auto_model_profile_id"], ["id"], ondelete="RESTRICT",
    )
    op.create_index("ix_services_auto_model_profile_id", "services", ["auto_model_profile_id"])
    op.create_check_constraint(
        "ck_services_auto_model_source", "services", "auto_model_profile_id IS NULL OR auto_openrouter_model IS NULL",
    )


def downgrade() -> None:
    op.drop_constraint("ck_services_auto_model_source", "services", type_="check")
    op.drop_index("ix_services_auto_model_profile_id", table_name="services")
    op.drop_constraint("fk_services_auto_profile", "services", type_="foreignkey")
    op.drop_column("services", "auto_model_profile_id")
