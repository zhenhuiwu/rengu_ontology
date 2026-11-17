"""Budget the measured nested goal/action read path without relaxing fixed inspections."""

from alembic import op

revision = "qa_0070_goal_read_budget"
down_revision = "qa_0069_goal_agent"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint(op.f("ck_qa_task_qa_task_reads"), "qa_task", type_="check")
    op.create_check_constraint(
        "qa_task_reads",
        "qa_task",
        "(task_type='relationship-integrity-v1' AND reads_used BETWEEN 0 AND 8) OR "
        "(task_type='goal-agent-v1' AND reads_used BETWEEN 0 AND 24)",
    )


def downgrade():
    raise RuntimeError("Persisted task budget receipts cannot be reduced automatically")
