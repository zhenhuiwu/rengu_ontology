"""Transactional catalog tokens, assistant delivery leases and connector receipts."""
from alembic import op

revision = "platform_0108_execution"
down_revision = "viz_0107_cardviz_names"
branch_labels = None
depends_on = None

EXTRA = (
    "action_type_version", "business_condition_version", "ext_operation", "metric_container",
    "metric_container_item", "metric_relation", "metric_container_link", "dimension", "dim_level",
    "dim_value", "dim_mapping", "knowledge", "knowledge_apply", "onto_qa_path", "onto_qa_path_step",
    "onto_qa_path_example", "object_view", "link_quality", "quality_check", "qa_cert", "qa_cert_variant",
    "qa_synonym_link",
)


def upgrade():
    for table in EXTRA:
        op.execute(f'CREATE TRIGGER catalog_revision_change AFTER INSERT OR UPDATE OR DELETE ON public."{table}" '
                   'FOR EACH ROW EXECUTE FUNCTION public.rengu_catalog_changed()')
    op.execute("""CREATE TABLE public.catalog_global_revision (
        singleton boolean PRIMARY KEY CHECK(singleton), revision bigint NOT NULL)""")
    op.execute("INSERT INTO public.catalog_global_revision VALUES (true, 1)")
    op.execute("GRANT SELECT ON public.catalog_global_revision TO rengu_ontology_scoped")
    op.execute("""CREATE FUNCTION public.bump_global_catalog() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path=pg_catalog AS $$ BEGIN
        UPDATE public.catalog_global_revision SET revision=revision+1 WHERE singleton;
        PERFORM pg_notify('rengu_wakeup', '{"kind":"catalog_invalidate"}');
        RETURN NULL; END $$""")
    for table in ("sys_role", "sys_role_scope", "sys_role_member", "ontology_member", "ontology_role_binding"):
        op.execute(f"CREATE TRIGGER catalog_role_change AFTER INSERT OR UPDATE OR DELETE ON public.{table} "
                   "FOR EACH STATEMENT EXECUTE FUNCTION public.bump_global_catalog()")
    op.execute("""CREATE FUNCTION public.notify_catalog_commit() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
        PERFORM pg_notify('rengu_wakeup', json_build_object('kind','catalog_invalidate','oid',NEW.ontology_id)::text);
        RETURN NULL; END $$""")
    op.execute("""CREATE TRIGGER catalog_commit AFTER INSERT OR UPDATE ON public.ontology_catalog_revision
        FOR EACH ROW EXECUTE FUNCTION public.notify_catalog_commit()""")
    op.execute("""CREATE VIEW public.capability_catalog_token WITH (security_invoker=true) AS
        SELECT r.ontology_id, concat_ws(':',r.revision,r.xmin::text,g.revision,g.xmin::text) AS token
        FROM public.ontology_catalog_revision r CROSS JOIN public.catalog_global_revision g""")
    op.execute("GRANT SELECT ON public.capability_catalog_token TO rengu_ontology_scoped")
    op.execute("""CREATE TABLE public.assistant_delivery_lease (
        ontology_id bigint NOT NULL REFERENCES public.ontology_workspace(id) ON DELETE CASCADE,
        thread_key text NOT NULL, owner text NOT NULL, expires_at timestamptz NOT NULL,
        PRIMARY KEY (ontology_id,thread_key))""")
    op.execute("ALTER TABLE public.assistant_delivery_lease ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.assistant_delivery_lease FORCE ROW LEVEL SECURITY")
    op.execute("""CREATE POLICY ontology_scope ON public.assistant_delivery_lease
        USING (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)""")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.assistant_delivery_lease TO rengu_ontology_scoped")
    op.execute("""ALTER TABLE public.ext_fetch_audit ADD COLUMN request_key varchar(128),
        ADD COLUMN principal varchar(64), ADD COLUMN request_digest varchar(64), ADD COLUMN receipt jsonb""")
    op.execute("""CREATE UNIQUE INDEX uq_ext_write_request ON public.ext_fetch_audit(ontology_id,principal,request_key)
        WHERE request_key IS NOT NULL""")
    op.execute("""CREATE UNIQUE INDEX uq_ext_write_run ON public.ext_fetch_audit(ontology_id,trace_id)
        WHERE request_key IS NOT NULL""")


def downgrade():
    op.execute("DROP INDEX public.uq_ext_write_run, public.uq_ext_write_request")
    op.execute("ALTER TABLE public.ext_fetch_audit DROP COLUMN receipt, DROP COLUMN request_digest, DROP COLUMN principal, DROP COLUMN request_key")
    op.execute("DROP TABLE public.assistant_delivery_lease")
    op.execute("DROP VIEW public.capability_catalog_token")
    op.execute("DROP TRIGGER catalog_commit ON public.ontology_catalog_revision")
    op.execute("DROP FUNCTION public.notify_catalog_commit()")
    for table in ("sys_role", "sys_role_scope", "sys_role_member", "ontology_member", "ontology_role_binding"):
        op.execute(f"DROP TRIGGER catalog_role_change ON public.{table}")
    op.execute("DROP FUNCTION public.bump_global_catalog()")
    op.execute("DROP TABLE public.catalog_global_revision")
    for table in EXTRA:
        op.execute(f'DROP TRIGGER catalog_revision_change ON public."{table}"')
