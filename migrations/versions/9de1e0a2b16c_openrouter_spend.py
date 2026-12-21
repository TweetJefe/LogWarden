import sqlalchemy as sa
from alembic import op

revision = "9de1e0a2b16c"
down_revision = "37e9c07b5a11"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "openrouter_spend",
        sa.Column("period", sa.String(5), primary_key=True),
        sa.Column("starts_on", sa.Date(), primary_key=True),
        sa.Column("accounted_cost", sa.Numeric(), nullable=False, server_default=sa.text("0")),
        sa.CheckConstraint("period IN ('day', 'month')", name="ck_openrouter_spend_period"),
        sa.CheckConstraint("accounted_cost >= 0", name="ck_openrouter_spend_nonnegative"),
    )


def downgrade() -> None:
    op.drop_table("openrouter_spend")
