"""Extend CardViz check constraints for metric tree/network/container/timeseries cards and add pgvector helper index."""

import sqlalchemy as sa
from alembic import op

revision = "viz_0106_cardviz_pgvec"
down_revision = "ext_0105_iotdb_dstype"
branch_labels = None
depends_on = None

_NEW_VIZ = (
    "viz IN ("
    "'kpi', 'line', 'bar', 'table', 'metric_tree', 'metric_network', 'metric_container_map', 'timeseries', "
    "'指标卡', '单值卡', '折线图', '柱状图', '表格', '指标树', '指标网络', '指标容器图', '时序图'"
    ")"
)
_OLD_VIZ = "viz IN ('kpi', 'line', 'bar', 'table', '指标卡', '单值卡', '折线图', '柱状图', '表格')"


def upgrade():
    for tbl in ("qa_page_card", "qa_template_card"):
        op.execute(f"ALTER TABLE public.{tbl} DROP CONSTRAINT IF EXISTS ck_{tbl}_cardviz")
        op.execute(f"ALTER TABLE public.{tbl} DROP CONSTRAINT IF EXISTS ck_{tbl}_ck_{tbl}_cardviz")
        op.execute(f"ALTER TABLE public.{tbl} DROP CONSTRAINT IF EXISTS cardviz")
        op.alter_column(tbl, "viz", existing_type=sa.String(8), type_=sa.String(24))
        op.execute(f"ALTER TABLE public.{tbl} ADD CONSTRAINT ck_{tbl}_cardviz CHECK ({_NEW_VIZ})")

    # Ensure pgvector embedding column exists on qa_semantic_embedding when extension is installed
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector') THEN
                IF NOT EXISTS (
                    SELECT 1 FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'qa_semantic_embedding'
                      AND column_name = 'embedding'
                ) THEN
                    ALTER TABLE public.qa_semantic_embedding ADD COLUMN embedding vector;
                END IF;
            END IF;
        END $$;
        """
    )


def downgrade():
    for tbl in ("qa_page_card", "qa_template_card"):
        op.execute(f"ALTER TABLE public.{tbl} DROP CONSTRAINT IF EXISTS ck_{tbl}_cardviz")
        op.execute(f"ALTER TABLE public.{tbl} DROP CONSTRAINT IF EXISTS ck_{tbl}_ck_{tbl}_cardviz")
        op.execute(f"ALTER TABLE public.{tbl} DROP CONSTRAINT IF EXISTS cardviz")
        op.alter_column(tbl, "viz", existing_type=sa.String(24), type_=sa.String(8))
        op.execute(f"ALTER TABLE public.{tbl} ADD CONSTRAINT ck_{tbl}_cardviz CHECK ({_OLD_VIZ})")
