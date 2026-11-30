"""Allow autonomous goal trigger notifications (source_kind='goal') in the workspace notification inbox."""

from alembic import op

revision = "notifications_0111_goal_source"
down_revision = "integration_0110_reconcile_owner"
branch_labels = None
depends_on = None

_NEW_EXPR = (
    "(source_kind='cr' AND source_event_id IS NOT NULL AND cr_id IS NOT NULL "
    "AND source_outbox_id IS NULL) OR (source_kind IN ('page','rule','goal') AND source_event_id IS NULL "
    "AND cr_id IS NULL AND source_outbox_id IS NOT NULL AND target_code IS NOT NULL)"
)
_OLD_EXPR = (
    "(source_kind='cr' AND source_event_id IS NOT NULL AND cr_id IS NOT NULL "
    "AND source_outbox_id IS NULL) OR (source_kind IN ('page','rule') AND source_event_id IS NULL "
    "AND cr_id IS NULL AND source_outbox_id IS NOT NULL AND target_code IS NOT NULL)"
)


def upgrade():
    op.drop_constraint("notification_source", "notification", type_="check")
    op.create_check_constraint("notification_source", "notification", _NEW_EXPR)


def downgrade():
    op.execute("DELETE FROM notification WHERE source_kind = 'goal'")
    op.drop_constraint("notification_source", "notification", type_="check")
    op.create_check_constraint("notification_source", "notification", _OLD_EXPR)
