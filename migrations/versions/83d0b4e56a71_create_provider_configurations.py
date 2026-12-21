import sqlalchemy as sa
from alembic import op

revision = "83d0b4e56a71"
down_revision = "0a536c82ea17"
branch_labels = None
depends_on = None

TABLE = "provider_configurations"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("provider_type", sa.String(32), nullable=False),
        sa.Column("base_url", sa.String(2048)),
        sa.Column("output_mode", sa.String(16)),
        sa.Column("is_enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("is_default", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "provider_type IN ('openrouter', 'ollama', 'openai-compatible')", name="ck_provider_configurations_type",
        ),
        sa.CheckConstraint("name = btrim(name) AND name <> ''", name="ck_provider_configurations_name"),
        sa.CheckConstraint(
            "(provider_type = 'openrouter' AND base_url IS NULL) OR "
            "(provider_type <> 'openrouter' AND base_url IS NOT NULL AND "
            "base_url ~ '^https?://[^/@?#[:space:]]+(/[^?#[:space:]]*)?$')",
            name="ck_provider_configurations_url",
        ),
        sa.CheckConstraint(
            "(provider_type = 'openai-compatible' AND output_mode IS NOT NULL "
            "AND output_mode IN ('native', 'tool', 'prompted')) OR "
            "(provider_type <> 'openai-compatible' AND output_mode IS NULL)",
            name="ck_provider_configurations_mode",
        ),
    )
    op.create_index("uq_provider_configurations_name", TABLE, [sa.text("lower(name)")], unique=True)
    op.create_index(
        "uq_provider_configurations_default", TABLE, ["provider_type"], unique=True,
        postgresql_where=sa.text("is_default"),
    )


def downgrade() -> None:
    op.drop_table(TABLE)
