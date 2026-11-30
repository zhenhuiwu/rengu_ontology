"""Retain the checked field projection of a claimed external write."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "integration_0098_pending_overlay"
down_revision = "qa_0097_goal_read_window"
branch_labels = depends_on = None


def upgrade():
    op.add_column("writeback_call", sa.Column("pending_overlay", JSONB()))
    op.create_index("ix_writeback_call_pending_overlay_at", "writeback_call", ["ontology_id", "at"],
                    postgresql_where=sa.text("pending_overlay IS NOT NULL"))


def downgrade():
    op.drop_index("ix_writeback_call_pending_overlay_at", table_name="writeback_call")
    op.drop_column("writeback_call", "pending_overlay")
