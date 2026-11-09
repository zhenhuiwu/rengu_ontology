"""Add independent mirror-master composition configuration; preserve native CDC generations."""

import sqlalchemy as sa
from alembic import op

from app.db.types import JsonType

revision = "data_0056_mirror_composition"
down_revision = "functions_0055_invocation"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("external_read_binding", sa.Column("supplementary", JsonType, nullable=True))
    op.add_column(
        "external_read_binding",
        sa.Column("composition_version", sa.BigInteger(), nullable=False, server_default="1"),
    )


def downgrade():
    raise RuntimeError("Mirror composition configuration must be retained; automatic destructive downgrade is disabled")
