"""Durable maintained condition facts, scoped dependencies and definition invalidation."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "semantics_0081_facts"
down_revision = "semantics_0080_conditions"
branch_labels = depends_on = None


def common(code=False):
    columns = [sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
               sa.Column("ontology_id", sa.BigInteger(), sa.ForeignKey("ontology_workspace.id"), nullable=False,
                         server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint"))]
    if code:
        columns += [sa.Column("code", sa.String(64), nullable=False), sa.UniqueConstraint("ontology_id", "code")]
    return columns


def upgrade():
    op.create_table("condition_fact_maintenance", *common(),
        sa.Column("actor", sa.String(64), nullable=False), sa.Column("tenant_id", sa.String(64)),
        sa.Column("purpose", sa.String(64)), sa.Column("purpose_key", sa.String(64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("access_signature", sa.String(64), nullable=False),
        sa.Column("condition_cursor", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("object_cursor", sa.String(128)),
        sa.Column("next_scan_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("scan_complete", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True)), sa.Column("last_error", sa.String(256)),
        sa.Column("created_by", sa.String(64)), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("lock_version", sa.Integer(), nullable=False, server_default="1"),
        sa.UniqueConstraint("ontology_id", "actor", "purpose_key"))
    op.create_table("condition_maintained_fact", *common(True),
        sa.Column("maintenance_id", sa.BigInteger(), sa.ForeignKey("condition_fact_maintenance.id"), nullable=False),
        sa.Column("condition_code", sa.String(64), nullable=False), sa.Column("condition_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("object_code", sa.String(64), nullable=False), sa.Column("object_id", sa.String(128), nullable=False),
        sa.Column("state", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("observation_id", sa.BigInteger(), sa.ForeignKey("condition_observation.id")),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False), sa.Column("checked_at", sa.DateTime(timezone=True)),
        sa.Column("error", sa.String(256)), sa.UniqueConstraint("ontology_id", "maintenance_id", "condition_code", "object_id"))
    op.create_table("condition_fact_dependency", *common(),
        sa.Column("fact_id", sa.BigInteger(), sa.ForeignKey("condition_maintained_fact.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False), sa.Column("resource_code", sa.String(64), nullable=False),
        sa.Column("object_id", sa.String(128), nullable=False, server_default="*"),
        sa.Column("fields", JSONB(), nullable=False), sa.Column("selector", JSONB(), nullable=False))
    op.create_index("ix_condition_fact_due", "condition_maintained_fact", ["ontology_id", "maintenance_id", "due_at", "id"])
    op.create_index("ix_condition_fact_subject", "condition_maintained_fact", ["ontology_id", "object_code", "object_id"])
    op.create_index("ix_condition_fact_dependency_lookup", "condition_fact_dependency", ["ontology_id", "kind", "resource_code", "object_id", "id"])
    for table in ("condition_fact_maintenance", "condition_maintained_fact", "condition_fact_dependency"):
        op.create_index(f"ix_{table}_ontology_id", table, ["ontology_id"])
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY ontology_scope ON {table} USING (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint) WITH CHECK (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)")
        op.execute(f"GRANT SELECT,INSERT,UPDATE,DELETE ON {table} TO rengu_ontology_scoped")
        op.execute(f"GRANT USAGE,SELECT ON SEQUENCE {table}_id_seq TO rengu_ontology_scoped")
    # The resource index already receives every supported definition writer's changes in its transaction.
    op.execute("""CREATE FUNCTION rengu_invalidate_condition_facts() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE k text; c text; oid bigint;
    BEGIN
      IF TG_OP='DELETE' THEN k:=OLD.kind; c:=OLD.code; oid:=OLD.ontology_id;
      ELSE k:=NEW.kind; c:=NEW.code; oid:=NEW.ontology_id; END IF;
      UPDATE condition_observation SET invalidated_at=clock_timestamp(), invalidation_reason='依赖定义已变化'
        WHERE ontology_id=oid AND invalidated_at IS NULL AND id IN (
          SELECT f.observation_id FROM condition_maintained_fact f JOIN condition_fact_dependency d ON d.fact_id=f.id
          WHERE f.ontology_id=oid AND d.ontology_id=oid AND (d.kind=k OR (k='objects' AND d.kind='objectDefinitions')) AND d.resource_code=c);
      UPDATE condition_maintained_fact SET state='pending', due_at=clock_timestamp(), error='依赖定义已变化'
        WHERE ontology_id=oid AND id IN (SELECT fact_id FROM condition_fact_dependency
          WHERE ontology_id=oid AND (kind=k OR (k='objects' AND kind='objectDefinitions')) AND resource_code=c);
      IF k IN ('conditions','objects') THEN
        UPDATE condition_fact_maintenance SET condition_cursor=0, object_cursor=NULL, scan_complete=false,
          next_run_at=clock_timestamp() WHERE ontology_id=oid AND enabled;
      END IF;
      RETURN NULL;
    END; $$""")
    op.execute("CREATE TRIGGER condition_fact_definition_change AFTER INSERT OR UPDATE OR DELETE ON ontology_resource_index FOR EACH ROW EXECUTE FUNCTION rengu_invalidate_condition_facts()")


def downgrade():
    raise RuntimeError("持续维护的事实及其历史证据必须保留")
