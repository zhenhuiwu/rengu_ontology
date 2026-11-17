"""Versioned action simulation contract stored with the original action definition."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
revision = "semantics_0082_simulation"
down_revision = "semantics_0081_facts"
branch_labels = depends_on = None


def upgrade():
    op.add_column("action_type", sa.Column("simulation", JSONB(), nullable=True))


def downgrade():
    raise RuntimeError("动作推演合同随历史版本保留")
