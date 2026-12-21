import sqlalchemy as sa
from alembic import op

revision = "57b4de3a7f12"
down_revision = "2b94ace506df"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "model_profiles",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("provider_id", sa.Uuid(), nullable=False),
        sa.Column("model_name", sa.String(200), nullable=False),
        sa.Column("temperature", sa.Float()),
        sa.Column("max_output_tokens", sa.Integer()),
        sa.Column("is_enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["provider_id"], ["provider_configurations.id"], name="fk_model_profiles_provider", ondelete="RESTRICT",
        ),
        sa.CheckConstraint("name = btrim(name) AND name <> ''", name="ck_model_profiles_name"),
        sa.CheckConstraint("model_name = btrim(model_name) AND model_name <> ''", name="ck_model_profiles_model"),
        sa.CheckConstraint("temperature BETWEEN 0 AND 2", name="ck_model_profiles_temperature"),
        sa.CheckConstraint("max_output_tokens > 0", name="ck_model_profiles_tokens"),
    )
    op.create_index("uq_model_profiles_name", "model_profiles", [sa.text("lower(name)")], unique=True)
    op.create_index("ix_model_profiles_provider_id", "model_profiles", ["provider_id"])
    op.add_column("investigations", sa.Column("model_profile", sa.JSON(none_as_null=True)))


def downgrade() -> None:
    op.drop_column("investigations", "model_profile")
    op.drop_table("model_profiles")
