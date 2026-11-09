"""Add Elasticsearch datasource metadata without copying source documents."""

import sqlalchemy as sa
from alembic import op

revision = "data_0057_elasticsearch"
down_revision = "data_0056_mirror_composition"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint(op.f("ck_datasource_dstype"), "datasource", type_="check")
    op.create_check_constraint(
        op.f("ck_datasource_dstype"), "datasource",
        "type IN ('postgresql', 'dm8', 'kingbase', 'mysql', 'erp', 'elasticsearch')",
    )
    op.alter_column("datasource", "database", existing_type=sa.String(128), type_=sa.String(255))
    op.alter_column("datasource_table", "name", existing_type=sa.String(128), type_=sa.String(255))
    op.alter_column("external_read_binding", "table_name", existing_type=sa.String(128), type_=sa.String(255))
    op.alter_column("object_type", "source_table", existing_type=sa.String(128), type_=sa.String(512))


def downgrade():
    raise RuntimeError("Elasticsearch definitions must be retained; destructive downgrade is disabled")
