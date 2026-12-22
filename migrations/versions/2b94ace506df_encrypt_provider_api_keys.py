import sqlalchemy as sa
from alembic import op

revision = "2b94ace506df"
down_revision = "83d0b4e56a71"
branch_labels = None
depends_on = None

TABLE = "provider_configurations"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("encrypted_api_key", sa.LargeBinary(), nullable=True))
    op.create_check_constraint(
        "ck_provider_configurations_key_size", TABLE,
        "encrypted_api_key IS NULL OR octet_length(encrypted_api_key) BETWEEN 30 AND 4125",
    )


def downgrade() -> None:
    op.drop_constraint("ck_provider_configurations_key_size", TABLE, type_="check")
    op.drop_column(TABLE, "encrypted_api_key")
