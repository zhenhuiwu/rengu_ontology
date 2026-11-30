"""Interactive page layouts, reusable templates and per-user batch receipts."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "qa_0094_workshop"
down_revision = "ontology_0093_purge_workspace"
branch_labels = depends_on = None


def upgrade():
    for table in ("qa_page", "qa_template"):
        op.add_column(table, sa.Column("workshop", JSONB(), nullable=True))
    op.create_table(
        "qa_workshop_batch",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("ontology_id", sa.BigInteger(), sa.ForeignKey("ontology_workspace.id"), nullable=False,
                  server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint")),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("request_id", sa.String(36), nullable=False),
        sa.Column("page_code", sa.String(80), nullable=False),
        sa.Column("request_digest", sa.String(64), nullable=False),
        sa.Column("receipts", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.UniqueConstraint("ontology_id", "actor", "request_id", name="uq_qa_workshop_batch_request"),
    )
    op.execute("ALTER TABLE qa_workshop_batch ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE qa_workshop_batch FORCE ROW LEVEL SECURITY")
    op.execute("""CREATE POLICY ontology_scope ON qa_workshop_batch
        USING (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)
        WITH CHECK (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)""")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM pg_roles WHERE rolname='rengu_ontology_scoped') THEN
            GRANT SELECT, INSERT, UPDATE, DELETE ON qa_workshop_batch TO rengu_ontology_scoped;
            GRANT USAGE, SELECT ON SEQUENCE qa_workshop_batch_id_seq TO rengu_ontology_scoped;
        END IF;
        END $$""")


def downgrade():
    raise RuntimeError("保留已保存的操作页、模板和幂等回执，需要显式迁移后才能降级")
