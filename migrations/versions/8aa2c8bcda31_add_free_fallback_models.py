import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "8aa2c8bcda31"
down_revision = "0e84c7ab52d1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "model_profiles",
        sa.Column("free_fallback_models", postgresql.ARRAY(sa.String(200)), nullable=False, server_default=sa.text("'{}'")),
    )
    op.create_check_constraint(
        "ck_model_profiles_free_fallbacks", "model_profiles", "cardinality(free_fallback_models) <= 3",
    )


def downgrade() -> None:
    op.drop_constraint("ck_model_profiles_free_fallbacks", "model_profiles", type_="check")
    op.drop_column("model_profiles", "free_fallback_models")
