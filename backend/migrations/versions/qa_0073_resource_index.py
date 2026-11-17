"""Incremental, workspace-scoped discovery pointers without credentials or definition payloads."""

import sqlalchemy as sa
from alembic import op

revision = "qa_0073_resource_index"
down_revision = "office_0072_maintenance"
branch_labels = depends_on = None

SOURCES = {
    "object_type": "objects", "link_type": "relations", "metric": "metrics", "function": "functions",
    "action_type": "actions", "rule": "rules", "event_type": "events",
    "object_interface": "interfaces", "shared_property": "sharedProperties", "automation": "automations",
}


def upgrade():
    op.create_table(
        "ontology_resource_index",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("ontology_id", sa.BigInteger(), sa.ForeignKey("ontology_workspace.id"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("label", sa.String(256), nullable=False),
        sa.Column("search_text", sa.Text(), nullable=False),
        sa.Column("revision", sa.BigInteger(), nullable=False, server_default="1"),
        sa.Column("retired", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.UniqueConstraint("ontology_id", "kind", "code"),
    )
    op.create_index("ix_ontology_resource_index_ontology_id", "ontology_resource_index", ["ontology_id"])
    op.create_index("ix_resource_search_scope", "ontology_resource_index", ["ontology_id", "kind", "retired", "id"])
    op.execute("""
        CREATE FUNCTION rengu_index_resource() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE item jsonb; title text;
        BEGIN
          item := CASE WHEN TG_OP='DELETE' THEN to_jsonb(OLD) ELSE to_jsonb(NEW) END;
          title := COALESCE(item->>'display_name',item->>'title',item->>'name',item->>'code');
          INSERT INTO ontology_resource_index(ontology_id,kind,code,label,search_text,retired)
          VALUES ((item->>'ontology_id')::bigint,TG_ARGV[0],item->>'code',left(title,256),
            concat_ws(' ',item->>'code',title,item->>'api',item->>'api_name',item->>'name',
                      item->>'description',item->>'desc'),TG_OP='DELETE')
          ON CONFLICT(ontology_id,kind,code) DO UPDATE SET
            label=EXCLUDED.label,search_text=EXCLUDED.search_text,retired=EXCLUDED.retired,
            revision=ontology_resource_index.revision+1;
          RETURN NULL;
        END $$
    """)
    for table, kind in SOURCES.items():
        op.execute(f'''INSERT INTO ontology_resource_index(ontology_id,kind,code,label,search_text)
          SELECT ontology_id,'{kind}',code,left(COALESCE(j->>'display_name',j->>'title',j->>'name',code),256),
            concat_ws(' ',code,j->>'display_name',j->>'title',j->>'name',j->>'api',j->>'api_name',
                      j->>'description',j->>'desc')
          FROM (SELECT *,to_jsonb(t) AS j FROM "{table}" t) s''')
        op.execute(f'''CREATE TRIGGER resource_index_change AFTER INSERT OR UPDATE OR DELETE ON "{table}"
          FOR EACH ROW EXECUTE FUNCTION rengu_index_resource('{kind}')''')
    op.execute("ALTER TABLE ontology_resource_index ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE ontology_resource_index FORCE ROW LEVEL SECURITY")
    op.execute("""CREATE POLICY ontology_scope ON ontology_resource_index USING
      (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint) WITH CHECK
      (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)""")
    op.execute("GRANT SELECT,INSERT,UPDATE,DELETE ON ontology_resource_index TO rengu_ontology_scoped")
    op.execute("GRANT USAGE,SELECT ON SEQUENCE ontology_resource_index_id_seq TO rengu_ontology_scoped")


def downgrade():
    for table in SOURCES:
        op.execute(f'DROP TRIGGER resource_index_change ON "{table}"')
    op.execute("DROP FUNCTION rengu_index_resource()")
    op.drop_table("ontology_resource_index")
