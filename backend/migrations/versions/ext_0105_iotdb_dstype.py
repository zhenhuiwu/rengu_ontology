"""Add 'iotdb' to datasource type check constraint."""

from alembic import op

revision = "ext_0105_iotdb_dstype"
down_revision = "metrics_0104_tree_containers"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE public.datasource DROP CONSTRAINT IF EXISTS ck_datasource_dstype")
    op.create_check_constraint(
        op.f("ck_datasource_dstype"),
        "datasource",
        "type IN ('postgresql', 'dm8', 'kingbase', 'mysql', 'erp', 'elasticsearch', 'iotdb')",
    )


def downgrade():
    op.execute("ALTER TABLE public.datasource DROP CONSTRAINT IF EXISTS ck_datasource_dstype")
    op.create_check_constraint(
        op.f("ck_datasource_dstype"),
        "datasource",
        "type IN ('postgresql', 'dm8', 'kingbase', 'mysql', 'erp', 'elasticsearch')",
    )
