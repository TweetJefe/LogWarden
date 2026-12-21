import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "ab41d8276e53"
down_revision = "35c2901437fa"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("investigations", sa.Column("fallback_profiles", JSONB(none_as_null=True)))


def downgrade() -> None:
    op.drop_column("investigations", "fallback_profiles")
