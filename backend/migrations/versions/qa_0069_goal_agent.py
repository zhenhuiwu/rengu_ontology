"""Extend owned task checkpoints for bounded goal decisions, preserving fixed inspections."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "qa_0069_goal_agent"
down_revision = "qa_0068_read_tasks"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "qa_task",
        sa.Column("task_type", sa.String(32), nullable=False, server_default="relationship-integrity-v1"),
    )
    op.add_column("qa_task", sa.Column("goal_revision", sa.Integer(), nullable=False, server_default="1"))
    op.add_column(
        "qa_task", sa.Column("context", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb"))
    )
    op.add_column("qa_task", sa.Column("model_calls_used", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("qa_task", sa.Column("tool_calls_used", sa.Integer(), nullable=False, server_default="0"))
    op.drop_constraint(op.f("ck_qa_task_qa_task_state"), "qa_task", type_="check")
    op.create_check_constraint(
        "qa_task_state",
        "qa_task",
        "state IN ('queued','running','waiting_input','blocked','budget_exhausted',"
        "'completed','failed','cancelled','paused','waiting_confirmation','waiting_action','unknown')",
    )
    op.create_check_constraint("qa_task_models", "qa_task", "model_calls_used BETWEEN 0 AND 12")
    op.create_check_constraint("qa_task_tools", "qa_task", "tool_calls_used BETWEEN 0 AND 12")
    op.add_column("qa_task_step", sa.Column("operation", sa.String(32)))
    op.add_column("qa_task_step", sa.Column("params", JSONB()))
    op.add_column(
        "qa_task_step", sa.Column("goal_revision", sa.Integer(), nullable=False, server_default="1")
    )


def downgrade():
    raise RuntimeError(
        "Goal decisions and original action links must be retained; review data before rollback"
    )
