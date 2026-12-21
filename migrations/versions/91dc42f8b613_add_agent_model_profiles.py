import sqlalchemy as sa
from alembic import op

revision = "91dc42f8b613"
down_revision = "57b4de3a7f12"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("investigations", sa.Column("agent_profiles", sa.JSON(none_as_null=True)))
    op.add_column("investigations", sa.Column("uses_openrouter", sa.Boolean()))


def downgrade() -> None:
    op.drop_column("investigations", "uses_openrouter")
    op.drop_column("investigations", "agent_profiles")
