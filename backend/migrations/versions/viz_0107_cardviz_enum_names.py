"""Widen CardViz columns to VARCHAR(24) and align CHECK constraints with SQLAlchemy Enum member names."""

import sqlalchemy as sa
from alembic import op

revision = "viz_0107_cardviz_names"
down_revision = "viz_0106_cardviz_pgvec"
branch_labels = None
depends_on = None

_ALLOWED_VIZ = (
    "viz IN ("
    "'kpi', 'line', 'bar', 'table', 'metric_tree', 'metric_network', 'metric_container_map', 'timeseries', "
    "'指标卡', '折线图', '柱状图', '表格', '指标树', '指标网络', '指标容器图', '时序图'"
    ")"
)


def upgrade():
    for tbl in ("qa_page_card", "qa_template_card"):
        op.execute(f"ALTER TABLE public.{tbl} DROP CONSTRAINT IF EXISTS ck_{tbl}_cardviz")
        op.execute(f"ALTER TABLE public.{tbl} DROP CONSTRAINT IF EXISTS ck_{tbl}_ck_{tbl}_cardviz")
        op.execute(f"ALTER TABLE public.{tbl} DROP CONSTRAINT IF EXISTS cardviz")
        op.alter_column(tbl, "viz", existing_type=sa.String(16), type_=sa.String(24))
        op.execute(f"ALTER TABLE public.{tbl} ADD CONSTRAINT ck_{tbl}_cardviz CHECK ({_ALLOWED_VIZ})")


def downgrade():
    for tbl in ("qa_page_card", "qa_template_card"):
        op.execute(f"ALTER TABLE public.{tbl} DROP CONSTRAINT IF EXISTS ck_{tbl}_cardviz")
        op.alter_column(tbl, "viz", existing_type=sa.String(24), type_=sa.String(16))
