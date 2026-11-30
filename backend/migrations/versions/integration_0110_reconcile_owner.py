"""Record the accountable workspace member independently of automated reconciliation."""
from alembic import op
import sqlalchemy as sa

revision = "integration_0110_reconcile_owner"
down_revision = "qa_0109_business_baselines"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("reconcile_task", sa.Column("assignee_code", sa.String(64)))
    op.add_column("reconcile_task", sa.Column("assigned_at", sa.DateTime(timezone=True)))


def downgrade():
    op.drop_column("reconcile_task", "assigned_at")
    op.drop_column("reconcile_task", "assignee_code")
