"""Admit source-backed rule inbox deliveries without replacing existing history."""

from alembic import op

revision = "notify_0063_rule_sources"
down_revision = "ops_0062_observability"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint(op.f("ck_notification_notification_source"), "notification", type_="check")
    op.create_check_constraint(
        "notification_source", "notification",
        "(source_kind='cr' AND source_event_id IS NOT NULL AND cr_id IS NOT NULL "
        "AND source_outbox_id IS NULL) OR (source_kind IN ('page','rule') AND source_event_id IS NULL "
        "AND cr_id IS NULL AND source_outbox_id IS NOT NULL AND target_code IS NOT NULL)",
    )


def downgrade():
    raise RuntimeError("Preserve rule notification history; destructive downgrade is blocked")
