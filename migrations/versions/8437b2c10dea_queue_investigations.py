"""Persist investigation start requests, worker leases and results."""

import sqlalchemy as sa
from alembic import op

revision = "8437b2c10dea"
down_revision = "9a3ce20b78f4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("investigations", sa.Column("queued_at", sa.DateTime(timezone=True)))
    op.add_column("investigations", sa.Column("lease_until", sa.DateTime(timezone=True)))
    op.add_column("investigations", sa.Column("result", sa.JSON()))
    op.create_index(
        "ix_investigations_work_queue", "investigations", ["queued_at", "id"],
        postgresql_where=sa.text("queued_at IS NOT NULL AND status IN ('pending', 'running')"),
    )


def downgrade() -> None:
    op.drop_index("ix_investigations_work_queue", table_name="investigations")
    op.drop_column("investigations", "result")
    op.drop_column("investigations", "lease_until")
    op.drop_column("investigations", "queued_at")
