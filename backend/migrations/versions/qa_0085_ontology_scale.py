"""Indexed discovery, live dependency lookups and transactionally versioned metadata."""
import sqlalchemy as sa
from alembic import op

revision = "qa_0085_ontology_scale"
down_revision = "auto_ontology_0084_conversations"
branch_labels = depends_on = None

SOURCES = (
    "ontology_resource_index", "property", "link_type", "metric", "function", "fn_version", "fn_param", "fn_use",
    "action_type", "action_type_rule", "action_param", "submission_criterion", "ontology_edit_rule", "side_effect",
    "rule", "event_type", "event_payload_field", "event_subscription", "governance_policy",
    "ext_system", "source_write_binding", "datasource", "governed_binding", "external_read_binding",
    "object_type", "object_interface", "shared_property", "automation", "business_condition", "ontology_release", "office_profile",
    "lifecycle", "lifecycle_version", "lifecycle_state", "lifecycle_transition",
)


def upgrade():
    op.create_table("ontology_catalog_revision",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("ontology_id", sa.BigInteger(), sa.ForeignKey("ontology_workspace.id"), nullable=False,
            server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint")),
        sa.Column("revision", sa.BigInteger(), nullable=False, server_default="1"), sa.UniqueConstraint("ontology_id"))
    op.create_index("ix_ontology_catalog_revision_ontology_id", "ontology_catalog_revision", ["ontology_id"])
    op.execute("INSERT INTO ontology_catalog_revision(ontology_id) SELECT id FROM ontology_workspace")
    op.execute("ALTER TABLE ontology_catalog_revision ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE ontology_catalog_revision FORCE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY ontology_scope ON ontology_catalog_revision USING (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint) WITH CHECK (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)")
    op.execute("GRANT SELECT,INSERT,UPDATE,DELETE ON ontology_catalog_revision TO rengu_ontology_scoped")
    op.execute("GRANT USAGE,SELECT ON SEQUENCE ontology_catalog_revision_id_seq TO rengu_ontology_scoped")
    op.execute("""CREATE FUNCTION rengu_catalog_changed() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE old_scope bigint; new_scope bigint; scope_id bigint;
      ignored text[] := ARRAY['updated_at','lock_version'];
    BEGIN
      IF TG_OP='UPDATE' THEN
        IF TG_TABLE_NAME='ontology_resource_index' THEN ignored:=ignored||ARRAY['revision']; END IF;
        IF TG_TABLE_NAME='function' THEN ignored:=ignored||ARRAY['avg_ms','calls_7d']; END IF;
        IF TG_TABLE_NAME IN ('rule','event_type','event_subscription') THEN ignored:=ignored||ARRAY['weekly']; END IF;
        IF TG_TABLE_NAME='datasource' THEN ignored:=ignored||ARRAY['status','last_test','sync_next_run','table_count']; END IF;
        IF (to_jsonb(NEW)-ignored) IS NOT DISTINCT FROM (to_jsonb(OLD)-ignored) THEN RETURN NULL; END IF;
      END IF;
      IF TG_OP <> 'INSERT' THEN old_scope := OLD.ontology_id; END IF;
      IF TG_OP <> 'DELETE' THEN new_scope := NEW.ontology_id; END IF;
      FOR scope_id IN SELECT DISTINCT v FROM unnest(ARRAY[old_scope,new_scope]) AS s(v) WHERE v IS NOT NULL LOOP
        INSERT INTO ontology_catalog_revision(ontology_id,revision) VALUES(scope_id,1)
        ON CONFLICT(ontology_id) DO UPDATE SET revision=ontology_catalog_revision.revision+1;
      END LOOP;
      RETURN NULL;
    END $$""")
    for table in SOURCES:
        op.execute(f'CREATE TRIGGER catalog_revision_change AFTER INSERT OR UPDATE OR DELETE ON "{table}" FOR EACH ROW EXECUTE FUNCTION rengu_catalog_changed()')
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.add_column("condition_fact_dependency", sa.Column("selector_field", sa.String(128)))
    op.add_column("condition_fact_dependency", sa.Column("selector_token", sa.String(32)))
    op.execute("""UPDATE condition_fact_dependency d SET selector_field=s.key,
        selector_token=md5(convert_to(CASE jsonb_typeof(s.value)
          WHEN 'string' THEN 'str:' || (s.value #>> '{}')
          WHEN 'boolean' THEN 'bool:' || (s.value #>> '{}')
          ELSE 'int:' || (s.value #>> '{}') END,'UTF8'))
      FROM (SELECT f.id,v.key,v.value FROM condition_fact_dependency f
        CROSS JOIN LATERAL jsonb_each(CASE WHEN jsonb_typeof(f.selector)='object' THEN f.selector ELSE '{}'::jsonb END) v
        WHERE (SELECT count(*) FROM jsonb_object_keys(CASE WHEN jsonb_typeof(f.selector)='object' THEN f.selector ELSE '{}'::jsonb END))=1
          AND (jsonb_typeof(v.value) IN ('string','boolean')
            OR (jsonb_typeof(v.value)='number' AND (v.value #>> '{}') ~ '^-?(0|[1-9][0-9]*)$'))) s
      WHERE d.id=s.id""")
    op.create_index("ix_fact_dependency_selector", "condition_fact_dependency",
        ["ontology_id", "kind", "resource_code", "selector_field", "selector_token", "id"])
    op.execute("CREATE INDEX ix_resource_search_terms ON ontology_resource_index USING gin(lower(search_text) gin_trgm_ops) WHERE retired IS FALSE")
    op.execute("CREATE INDEX ix_fact_dependency_fields ON condition_fact_dependency USING gin(fields)")
    op.execute("CREATE INDEX ix_observation_global_live ON condition_observation USING gin((result->'globalDependencyObjectTypes')) WHERE invalidated_at IS NULL")
    op.execute("CREATE INDEX ix_observation_fields_live ON condition_observation USING gin((result->'facts')) WHERE invalidated_at IS NULL")
    op.create_index("ix_fact_by_observation", "condition_maintained_fact", ["ontology_id", "observation_id"])
    op.create_index("ix_fact_dependency_by_fact", "condition_fact_dependency", ["ontology_id", "fact_id"])
    op.execute("CREATE INDEX ix_fact_maintenance_due ON condition_fact_maintenance(ontology_id,next_run_at,id) WHERE enabled IS TRUE")


def downgrade():
    for table in SOURCES:
        op.execute(f'DROP TRIGGER catalog_revision_change ON "{table}"')
    op.execute("DROP FUNCTION rengu_catalog_changed()")
    op.drop_table("ontology_catalog_revision")
    for table, name in (("ontology_resource_index", "ix_resource_search_terms"),
        ("condition_fact_dependency", "ix_fact_dependency_fields"),
        ("condition_observation", "ix_observation_global_live"), ("condition_observation", "ix_observation_fields_live"),
        ("condition_maintained_fact", "ix_fact_by_observation"), ("condition_fact_dependency", "ix_fact_dependency_by_fact"),
        ("condition_fact_maintenance", "ix_fact_maintenance_due"), ("condition_fact_dependency", "ix_fact_dependency_selector")):
        op.drop_index(name, table_name=table)
    op.drop_column("condition_fact_dependency", "selector_token")
    op.drop_column("condition_fact_dependency", "selector_field")
