"""Keep bounded recent operation buckets and long-lived cumulative audit counts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "qa_0097_goal_read_window"
down_revision = "qa_0096_virtual_scenarios"
branch_labels = depends_on = None


def _replace_constraints(restore=False):
    for name, column, prior_limit in (
        ("qa_task_models", "model_calls_used", 64),
        ("qa_task_tools", "tool_calls_used", 256),
    ):
        op.drop_constraint(op.f(f"ck_qa_task_{name}"), "qa_task", type_="check")
        expression = (
            f"{column} BETWEEN 0 AND CASE WHEN context ? 'goalRuntime' THEN {prior_limit} ELSE 12 END"
            if restore else f"{column} >= 0 AND (context ? 'goalRuntime' OR {column} <= 12)"
        )
        op.create_check_constraint(name, "qa_task", expression)


def upgrade():
    op.add_column("qa_task", sa.Column("operation_windows", JSONB(), nullable=False, server_default="{}"))
    op.execute("ALTER TABLE qa_task ALTER COLUMN reads_used TYPE bigint, "
               "ALTER COLUMN model_calls_used TYPE bigint, ALTER COLUMN tool_calls_used TYPE bigint")
    _replace_constraints()


def downgrade():
    _replace_constraints(restore=True)
    op.execute("ALTER TABLE qa_task ALTER COLUMN reads_used TYPE integer, "
               "ALTER COLUMN model_calls_used TYPE integer, ALTER COLUMN tool_calls_used TYPE integer")
    op.drop_column("qa_task", "operation_windows")
