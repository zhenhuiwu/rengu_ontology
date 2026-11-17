"""Published business conditions and private observation receipts; no business data reset."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "semantics_0080_conditions"
down_revision = "functions_0079_control_evidence"
branch_labels = depends_on = None


def common(code=False):
    result = [sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
              sa.Column("ontology_id", sa.BigInteger(), sa.ForeignKey("ontology_workspace.id"), nullable=False,
                        server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint"))]
    if code:
        result.extend([sa.Column("code", sa.String(64), nullable=False), sa.UniqueConstraint("ontology_id", "code")])
    return result


def upgrade():
    op.create_table("business_condition", *common(True),
        sa.Column("name", sa.String(120), nullable=False), sa.Column("object_code", sa.String(64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("retired", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("published_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("draft", JSONB(), nullable=False), sa.Column("created_by", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("is_seed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("lock_version", sa.Integer(), nullable=False, server_default="1"))
    op.create_table("business_condition_version", *common(),
        sa.Column("condition_id", sa.BigInteger(), sa.ForeignKey("business_condition.id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False), sa.Column("definition", JSONB(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_by", sa.String(64), nullable=False), sa.UniqueConstraint("ontology_id", "condition_id", "version"))
    op.create_table("condition_observation", *common(True),
        sa.Column("condition_code", sa.String(64), nullable=False), sa.Column("condition_version", sa.Integer(), nullable=False),
        sa.Column("object_code", sa.String(64), nullable=False), sa.Column("object_id", sa.String(128), nullable=False),
        sa.Column("actor", sa.String(64), nullable=False), sa.Column("purpose", sa.String(64)),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("invalidated_at", sa.DateTime(timezone=True)), sa.Column("invalidation_reason", sa.String(160)),
        sa.Column("result", JSONB(), nullable=False))
    op.create_index("ix_condition_observation_subject", "condition_observation", ["ontology_id", "object_code", "object_id", "id"])
    for table in ("business_condition", "business_condition_version", "condition_observation"):
        op.create_index(f"ix_{table}_ontology_id", table, ["ontology_id"])
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY ontology_scope ON {table} USING "
                   "(ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint) WITH CHECK "
                   "(ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)")
        op.execute(f"GRANT SELECT,INSERT,UPDATE,DELETE ON {table} TO rengu_ontology_scoped")
        op.execute(f"GRANT USAGE,SELECT ON SEQUENCE {table}_id_seq TO rengu_ontology_scoped")
    op.execute("CREATE TRIGGER resource_index_change AFTER INSERT OR UPDATE OR DELETE ON business_condition "
               "FOR EACH ROW EXECUTE FUNCTION rengu_index_resource('conditions')")


def downgrade():
    raise RuntimeError("业务条件版本与观察证据必须保留")
