import sqlalchemy as sa
from alembic import op

revision = "ebc421fd7117"
down_revision = "768a53fbec33"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "login_windows",
        sa.Column("bucket", sa.LargeBinary(), primary_key=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_login_windows_expires_at", "login_windows", ["expires_at"])


def downgrade() -> None:
    op.drop_table("login_windows")
