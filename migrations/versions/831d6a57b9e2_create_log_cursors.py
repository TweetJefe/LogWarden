import sqlalchemy as sa
from alembic import op

revision = "831d6a57b9e2"
down_revision = "2b740a15d6cf"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "log_cursors",
        sa.Column("service_id", sa.Uuid(), sa.ForeignKey("services.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("file_key", sa.String(100)),
        sa.Column("byte_offset", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("anchor", sa.String(64)),
        sa.Column("discarding", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("entries_read", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("invalid_lines", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_error", sa.String(200)),
    )
    op.create_index("ix_log_cursors_last_checked_at", "log_cursors", ["last_checked_at"])


def downgrade() -> None:
    op.drop_table("log_cursors")
