"""Keep original query receipts and explicit human non-acceptance review on function jobs."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "functions_0079_control_evidence"
down_revision = "office_0078_read_access"
branch_labels = depends_on = None


def upgrade():
    op.add_column("fn_job",sa.Column("control_evidence",JSONB(),nullable=False,server_default=sa.text("'{}'")))


def downgrade():
    raise RuntimeError("Original control receipts and human review must be retained")
