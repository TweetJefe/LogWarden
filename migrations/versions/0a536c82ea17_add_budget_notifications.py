import sqlalchemy as sa
from alembic import op

revision = "0a536c82ea17"
down_revision = "89b3cfa9d9f4"
branch_labels = None
depends_on = None

ORIGINAL_KINDS = (
    "'incident.created', 'incident.acknowledged', 'incident.resolved', 'incident.reopened', "
    "'investigation.completed', 'investigation.failed'"
)
BUDGET_KINDS = "'budget.warning', 'budget.exhausted', 'budget.blocked'"


def upgrade() -> None:
    op.add_column("notifications", sa.Column("budget_period", sa.String(5)))
    op.add_column("notifications", sa.Column("budget_start", sa.Date()))
    op.add_column("notifications", sa.Column("budget_limit", sa.Numeric()))
    op.add_column("notifications", sa.Column("budget_used", sa.Numeric()))
    op.add_column("notifications", sa.Column("budget_requested", sa.Numeric()))
    op.alter_column("notifications", "incident_id", nullable=True)
    op.drop_constraint("ck_notifications_kind", "notifications", type_="check")
    op.create_check_constraint("ck_notifications_kind", "notifications", f"kind IN ({ORIGINAL_KINDS}, {BUDGET_KINDS})")
    op.create_unique_constraint("uq_notifications_budget", "notifications", ["kind", "budget_period", "budget_start"])
    op.create_check_constraint(
        "ck_notifications_budget", "notifications",
        "((kind IN ('budget.warning', 'budget.exhausted', 'budget.blocked') "
        "AND incident_id IS NULL AND budget_period IS NOT NULL AND budget_period IN ('day', 'month') "
        "AND budget_start IS NOT NULL AND budget_limit IS NOT NULL AND budget_limit >= 0 "
        "AND budget_used IS NOT NULL AND budget_used >= 0 "
        "AND ((kind = 'budget.blocked') = (budget_requested IS NOT NULL)) "
        "AND (budget_requested IS NULL OR budget_requested > 0)) OR "
        "(kind NOT IN ('budget.warning', 'budget.exhausted', 'budget.blocked') "
        "AND incident_id IS NOT NULL AND budget_period IS NULL AND budget_start IS NULL "
        "AND budget_limit IS NULL AND budget_used IS NULL AND budget_requested IS NULL))",
    )


def downgrade() -> None:
    op.execute(f"DELETE FROM notifications WHERE kind IN ({BUDGET_KINDS})")
    op.drop_constraint("ck_notifications_budget", "notifications", type_="check")
    op.drop_constraint("uq_notifications_budget", "notifications", type_="unique")
    op.drop_constraint("ck_notifications_kind", "notifications", type_="check")
    op.create_check_constraint("ck_notifications_kind", "notifications", f"kind IN ({ORIGINAL_KINDS})")
    op.alter_column("notifications", "incident_id", nullable=False)
    for name in ("budget_requested", "budget_used", "budget_limit", "budget_start", "budget_period"):
        op.drop_column("notifications", name)
