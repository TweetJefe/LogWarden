import sqlalchemy as sa
from alembic import op

revision = "0e84c7ab52d1"
down_revision = "6c2e94a81df0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("model_profiles", sa.Column("timeout_seconds", sa.Integer(), nullable=True))
    op.create_check_constraint(
        "ck_model_profiles_timeout", "model_profiles", "timeout_seconds BETWEEN 1 AND 3600",
    )


def downgrade() -> None:
    op.drop_constraint("ck_model_profiles_timeout", "model_profiles", type_="check")
    op.drop_column("model_profiles", "timeout_seconds")
