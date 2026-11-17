"""Retain the original question when assistants collaborate on ontology engineering."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "auto_ontology_0087_handoff"
down_revision = "auto_ontology_0086_coverage"
branch_labels = depends_on = None


def upgrade():
    op.add_column("ontology_build_conversation", sa.Column("origin", postgresql.JSONB(), nullable=False, server_default="{}"))


def downgrade():
    op.drop_column("ontology_build_conversation", "origin")
