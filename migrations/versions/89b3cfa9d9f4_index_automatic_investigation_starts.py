import sqlalchemy as sa
from alembic import op

revision = "89b3cfa9d9f4"
down_revision = "9de1e0a2b16c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_investigations_auto_started_at", "investigations", ["started_at"],
        postgresql_where=sa.text("triggered_at IS NOT NULL AND started_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_investigations_auto_started_at", table_name="investigations")
