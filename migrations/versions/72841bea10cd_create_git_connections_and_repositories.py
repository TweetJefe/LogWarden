import sqlalchemy as sa
from alembic import op

revision = "72841bea10cd"
down_revision = "19adeac751f4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "git_connections",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("provider_type", sa.String(16), nullable=False),
        sa.Column("base_url", sa.String(2048), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("provider_type IN ('github', 'gitlab')", name="ck_git_connections_provider"),
        sa.CheckConstraint("name = btrim(name) AND name <> ''", name="ck_git_connections_name"),
        sa.CheckConstraint(
            "(provider_type = 'github' AND base_url = 'https://github.com') OR "
            "(provider_type = 'gitlab' AND base_url ~ '^https://[^/@?#[:space:]]+(/[^?#[:space:]]+)?$')",
            name="ck_git_connections_url",
        ),
    )
    op.create_index("uq_git_connections_name", "git_connections", [sa.text("lower(name)")], unique=True)
    op.create_table(
        "git_repositories",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), primary_key=True),
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("external_id", sa.BigInteger(), nullable=False),
        sa.Column("full_path", sa.String(1024), nullable=False),
        sa.Column("default_branch", sa.String(512)),
        sa.Column("visibility", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["connection_id"], ["git_connections.id"], name="fk_git_repositories_connection", ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("connection_id", "external_id", name="uq_git_repositories_connection_external_id"),
        sa.CheckConstraint("external_id > 0", name="ck_git_repositories_external_id"),
        sa.CheckConstraint(
            "full_path ~ '^[a-zA-Z0-9._-]+(/[a-zA-Z0-9._-]+)+$' AND full_path !~* '(^|/)[.](git|[.])?(/|$)'",
            name="ck_git_repositories_path",
        ),
        sa.CheckConstraint("default_branch <> ''", name="ck_git_repositories_branch"),
        sa.CheckConstraint(
            "visibility IN ('private', 'internal', 'public')", name="ck_git_repositories_visibility",
        ),
    )


def downgrade() -> None:
    op.drop_table("git_repositories")
    op.drop_table("git_connections")
