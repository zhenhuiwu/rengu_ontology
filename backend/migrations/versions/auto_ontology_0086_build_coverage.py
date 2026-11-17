"""Persist authoring requirements separately from execution receipts."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "auto_ontology_0086_coverage"
down_revision = "qa_0085_ontology_scale"
branch_labels = depends_on = None


def upgrade():
    op.add_column("ontology_build_plan", sa.Column("specification", postgresql.JSONB(), nullable=False, server_default="{}"))


def downgrade():
    op.drop_column("ontology_build_plan", "specification")
