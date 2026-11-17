"""Give the configured SQL reader access to office business records, preserving workspace RLS."""

from alembic import op
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.core.config import get_settings

revision = "office_0078_read_access"
down_revision = "qa_0077_event_consumption"
branch_labels = depends_on = None


def upgrade():
    settings=get_settings()
    if not settings.qa_readonly_database_url:
        return
    source=make_url(settings.qa_readonly_database_url)
    platform=make_url(settings.database_url)
    if (source.host,source.port,source.database)!=(platform.host,platform.port,platform.database):
        return
    role=source.username
    connection=op.get_bind()
    if role and connection.scalar(text("SELECT 1 FROM pg_roles WHERE rolname=:role"),{"role":role}):
        quoted=connection.dialect.identifier_preparer.quote(role)
        op.execute(f"GRANT SELECT ON office_asset,office_ticket TO {quoted}")


def downgrade():
    raise RuntimeError("Office read permissions must be changed through a reviewed forward migration")
