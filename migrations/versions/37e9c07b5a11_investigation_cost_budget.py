import sqlalchemy as sa
from alembic import op

revision = "37e9c07b5a11"
down_revision = "3c7d91e2ab65"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("investigations", sa.Column("cost_limit", sa.Numeric(), nullable=True))
    op.add_column(
        "investigations",
        sa.Column("accounted_cost", sa.Numeric(), nullable=False, server_default=sa.text("0")),
    )


def downgrade() -> None:
    op.drop_column("investigations", "accounted_cost")
    op.drop_column("investigations", "cost_limit")
