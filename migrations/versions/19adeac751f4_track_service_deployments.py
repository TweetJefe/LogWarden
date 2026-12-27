import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "19adeac751f4"
down_revision = "8aa2c8bcda31"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("services", sa.Column("git_repository", sa.String(512)))
    op.add_column("services", sa.Column("git_repository_disabled", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("evidence_snapshots", sa.Column("git_context", postgresql.JSONB()))
    op.create_table(
        "service_deployments",
        sa.Column("service_id", sa.Uuid(), sa.ForeignKey("services.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("deployed_at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("git_repository", sa.String(512), nullable=False),
        sa.Column("detached_at", sa.DateTime(timezone=True)),
        sa.Column("commit_sha", sa.String(64), nullable=False),
        sa.CheckConstraint("commit_sha ~ '^([a-f0-9]{40}|[a-f0-9]{64})$'", name="ck_service_deployment_sha"),
    )


def downgrade() -> None:
    op.drop_table("service_deployments")
    op.drop_column("evidence_snapshots", "git_context")
    op.drop_column("services", "git_repository_disabled")
    op.drop_column("services", "git_repository")
