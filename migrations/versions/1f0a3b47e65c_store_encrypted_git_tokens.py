import sqlalchemy as sa
from alembic import op

revision = "1f0a3b47e65c"
down_revision = "72841bea10cd"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("git_connections", sa.Column("encrypted_token", sa.LargeBinary(), nullable=True))
    op.create_check_constraint(
        "ck_git_connections_token_size", "git_connections",
        "encrypted_token IS NULL OR octet_length(encrypted_token) BETWEEN 30 AND 4125",
    )


def downgrade() -> None:
    op.drop_constraint("ck_git_connections_token_size", "git_connections", type_="check")
    op.drop_column("git_connections", "encrypted_token")
