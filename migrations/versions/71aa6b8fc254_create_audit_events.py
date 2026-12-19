import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "71aa6b8fc254"
down_revision = "ebc421fd7117"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("uuidv7()")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("target_user_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(48), nullable=False),
        sa.Column("details", JSONB(), nullable=False),
    )
    op.create_index("ix_audit_events_time", "audit_events", ["created_at", "id"])
    op.create_index("ix_audit_events_actor_time", "audit_events", ["actor_id", "created_at", "id"])
    op.create_index("ix_audit_events_target_time", "audit_events", ["target_user_id", "created_at", "id"])
    op.create_index("ix_audit_events_action_time", "audit_events", ["action", "created_at", "id"])


def downgrade() -> None:
    op.drop_table("audit_events")
