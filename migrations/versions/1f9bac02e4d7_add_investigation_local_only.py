import sqlalchemy as sa
from alembic import op

revision = "1f9bac02e4d7"
down_revision = "ab41d8276e53"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("investigations", sa.Column("local_only", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("investigations", "local_only")
