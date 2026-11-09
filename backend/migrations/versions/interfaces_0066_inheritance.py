"""Add explicit parent interface contracts without rewriting existing definitions."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "interfaces_0066_inheritance"
down_revision = "qa_0065_session_origin"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("object_interface", sa.Column("parents", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")))


def downgrade():
    op.drop_column("object_interface", "parents")
