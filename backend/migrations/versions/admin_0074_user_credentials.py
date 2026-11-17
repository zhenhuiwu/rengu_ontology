"""Opt-in login credentials for real members; existing accounts and sessions remain valid."""

import sqlalchemy as sa
from alembic import op

revision = "admin_0074_user_credentials"
down_revision = "qa_0073_resource_index"
branch_labels = depends_on = None


def upgrade():
    op.add_column("auth_credential", sa.Column("must_change_password", sa.Boolean(), nullable=False,
                                             server_default=sa.false()))


def downgrade():
    raise RuntimeError("Credential activation state must be retained")
