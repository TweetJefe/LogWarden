import sqlalchemy as sa
from alembic import op

revision = "35c2901437fa"
down_revision = "91dc42f8b613"
branch_labels = None
depends_on = None

TABLE = "provider_configurations"
RESOURCES = ("http_attempts", "input_bytes", "output_tokens")


def upgrade() -> None:
    for resource in RESOURCES:
        column = f"max_{resource}_per_run"
        op.add_column(TABLE, sa.Column(column, sa.Integer()))
        op.create_check_constraint(f"ck_provider_{resource}", TABLE, f"{column} > 0")
    op.add_column(TABLE, sa.Column("max_cost_per_run", sa.Numeric(24, 12)))
    op.create_check_constraint(
        "ck_provider_cost", TABLE,
        "max_cost_per_run IS NULL OR (provider_type = 'openrouter' AND max_cost_per_run >= 0 "
        "AND max_cost_per_run <> 'NaN'::numeric)",
    )
    op.add_column("investigations", sa.Column("provider_costs", sa.JSON(none_as_null=True)))


def downgrade() -> None:
    op.drop_column("investigations", "provider_costs")
    op.drop_constraint("ck_provider_cost", TABLE, type_="check")
    op.drop_column(TABLE, "max_cost_per_run")
    for resource in RESOURCES:
        op.drop_constraint(f"ck_provider_{resource}", TABLE, type_="check")
        op.drop_column(TABLE, f"max_{resource}_per_run")
