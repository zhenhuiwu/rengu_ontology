"""Keep object-field search terms current without rebuilding the capability catalog."""

from alembic import op

revision = "qa_0076_resource_properties"
down_revision = "qa_0075_goal_runtime"
branch_labels = depends_on = None


def upgrade():
    op.execute(
        "ALTER TABLE ontology_resource_index ALTER COLUMN ontology_id SET DEFAULT NULLIF(current_setting('rengu.ontology_id',true),'')::bigint"
    )
    op.execute("""
      CREATE FUNCTION rengu_object_search_text(object_pk bigint) RETURNS text LANGUAGE sql STABLE AS $$
        SELECT concat_ws(' ',o.code,o.display_name,o.api_name,o.description,
          (SELECT string_agg(concat_ws(' ',p.api_name,p.display_name,p.description),' ')
           FROM property p WHERE p.object_type_id=o.id AND p.ontology_id=o.ontology_id))
        FROM object_type o WHERE o.id=object_pk
      $$
    """)
    op.execute("""
      CREATE OR REPLACE FUNCTION rengu_index_resource() RETURNS trigger LANGUAGE plpgsql AS $$
      DECLARE item jsonb; title text; search_value text;
      BEGIN
        item := CASE WHEN TG_OP='DELETE' THEN to_jsonb(OLD) ELSE to_jsonb(NEW) END;
        title := COALESCE(item->>'display_name',item->>'title',item->>'name',item->>'code');
        search_value := concat_ws(' ',item->>'code',title,item->>'api',item->>'api_name',item->>'name',item->>'description',item->>'desc');
        IF TG_ARGV[0]='objects' AND TG_OP<>'DELETE' THEN
          search_value := rengu_object_search_text((item->>'id')::bigint);
        END IF;
        INSERT INTO ontology_resource_index(ontology_id,kind,code,label,search_text,retired)
        VALUES ((item->>'ontology_id')::bigint,TG_ARGV[0],item->>'code',left(title,256),search_value,TG_OP='DELETE')
        ON CONFLICT(ontology_id,kind,code) DO UPDATE SET label=EXCLUDED.label,search_text=EXCLUDED.search_text,
          retired=EXCLUDED.retired,revision=ontology_resource_index.revision+1;
        RETURN NULL;
      END $$
    """)
    op.execute("""
      CREATE FUNCTION rengu_index_property() RETURNS trigger LANGUAGE plpgsql AS $$
      DECLARE parent bigint;
      BEGIN
        FOR parent IN SELECT DISTINCT x FROM unnest(ARRAY[
          CASE WHEN TG_OP<>'INSERT' THEN OLD.object_type_id END,
          CASE WHEN TG_OP<>'DELETE' THEN NEW.object_type_id END]) x WHERE x IS NOT NULL LOOP
          UPDATE ontology_resource_index i SET search_text=rengu_object_search_text(parent),revision=i.revision+1
          FROM object_type o WHERE o.id=parent AND i.ontology_id=o.ontology_id AND i.kind='objects' AND i.code=o.code;
        END LOOP;
        RETURN NULL;
      END $$
    """)
    op.execute(
        "CREATE TRIGGER resource_property_change AFTER INSERT OR UPDATE OR DELETE ON property FOR EACH ROW EXECUTE FUNCTION rengu_index_property()"
    )
    op.execute(
        "UPDATE ontology_resource_index i SET search_text=rengu_object_search_text(o.id),revision=i.revision+1 FROM object_type o WHERE i.ontology_id=o.ontology_id AND i.kind='objects' AND i.code=o.code"
    )


def downgrade():
    raise RuntimeError("Resource discovery index changes must be migrated forward")
