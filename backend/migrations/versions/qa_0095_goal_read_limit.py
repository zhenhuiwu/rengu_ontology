"""Keep runtime-goal read accounting beyond the former fixed ceiling."""

from alembic import op

revision = "qa_0095_goal_read_limit"
down_revision = "qa_0094_workshop"
branch_labels = depends_on = None


def _replace_read_constraint(goal_limit):
    op.drop_constraint(op.f("ck_qa_task_qa_task_reads"), "qa_task", type_="check")
    op.create_check_constraint(
        "qa_task_reads", "qa_task",
        "(task_type='relationship-integrity-v1' AND reads_used BETWEEN 0 AND 8) OR "
        f"(task_type='goal-agent-v1' AND reads_used >= 0 AND {goal_limit})",
    )


def upgrade():
    _replace_read_constraint("(context ? 'goalRuntime' OR reads_used <= 24)")


def downgrade():
    _replace_read_constraint("reads_used <= CASE WHEN context ? 'goalRuntime' THEN 512 ELSE 24 END")
