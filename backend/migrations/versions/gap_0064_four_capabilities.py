"""Persist build plans, quality gates, immutable metric inputs and delivery artifacts."""

import sqlalchemy as sa
from alembic import op

from app.db.types import JsonType

revision = "gap_0064_four_capabilities"
down_revision = "notify_0063_rule_sources"
branch_labels = None
depends_on = None


def scope():
    return sa.Column("ontology_id", sa.BigInteger(), sa.ForeignKey("ontology_workspace.id"),
                     nullable=False, server_default=sa.text("NULLIF(current_setting('rengu.ontology_id', true), '')::bigint"))


def mutable():
    return [sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("created_by", sa.String(64)),
            sa.Column("is_seed", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("lock_version", sa.Integer(), nullable=False, server_default="1")]


def table(name, *columns, coded=True):
    common = [sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True), scope(), *mutable()]
    if coded:
        common.extend([sa.Column("code", sa.String(64), nullable=False), sa.UniqueConstraint("ontology_id", "code")])
    op.create_table(name, *common, *columns)
    secure(name)
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {name} TO rengu_ontology_scoped")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {name}_id_seq TO rengu_ontology_scoped")


def secure(name):
    op.create_index(f"ix_{name}_ontology_id", name, ["ontology_id"])
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY ontology_scope ON {name} USING (ontology_id=NULLIF(current_setting('rengu.ontology_id', true), '')::bigint) WITH CHECK (ontology_id=NULLIF(current_setting('rengu.ontology_id', true), '')::bigint)")


def upgrade():
    table("ontology_build_plan", sa.Column("title", sa.String(120), nullable=False),
          sa.Column("state", sa.String(24), nullable=False, server_default="pending"),
          sa.Column("steps", JsonType, nullable=False))
    op.create_index("ix_ontology_build_plan_scope_author", "ontology_build_plan", ["ontology_id", "created_by", "id"])
    table("qa_eval_gate", sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
          sa.Column("config", JsonType, nullable=False), sa.UniqueConstraint("ontology_id"), coded=False)
    table("object_collection", sa.Column("name", sa.String(120), nullable=False),
          sa.Column("object_type", sa.String(64), nullable=False), sa.Column("definition", JsonType, nullable=False))
    table("definition_branch", sa.Column("name", sa.String(120), nullable=False),
          sa.Column("state", sa.String(24), nullable=False, server_default="open"),
          sa.Column("base", JsonType, nullable=False), sa.Column("changes", JsonType, nullable=False), sa.Column("receipt", JsonType))
    table("definition_package_install", sa.Column("name", sa.String(120), nullable=False),
          sa.Column("state", sa.String(24), nullable=False, server_default="pending"),
          sa.Column("manifest", JsonType, nullable=False), sa.Column("mapping", JsonType, nullable=False),
          sa.Column("receipts", JsonType, nullable=False), sa.Column("error", JsonType))
    op.create_table("metric_input_snapshot", sa.Column("id", sa.String(36), primary_key=True), scope(),
                    sa.Column("metric_code", sa.String(128), nullable=False),
                    sa.Column("metric_version", sa.String(32), nullable=False),
                    sa.Column("actor_id", sa.String(128), nullable=False), sa.Column("purpose", sa.String(128)),
                    sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("input_digest", sa.String(64), nullable=False),
                    sa.Column("payload_cipher", sa.Text(), nullable=False), sa.Column("proof", JsonType, nullable=False))
    secure("metric_input_snapshot")
    op.create_index("ix_metric_input_snapshot_metric_code", "metric_input_snapshot", ["metric_code"])
    op.create_index("ix_metric_input_snapshot_scope_metric_at", "metric_input_snapshot", ["ontology_id", "metric_code", "captured_at"])
    op.execute("GRANT SELECT, INSERT ON metric_input_snapshot TO rengu_ontology_scoped")
    op.execute("""CREATE FUNCTION metric_input_snapshot_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN RAISE EXCEPTION 'metric execution input is immutable'; END $$""")
    op.execute("CREATE TRIGGER metric_input_snapshot_immutable BEFORE UPDATE OR DELETE ON metric_input_snapshot FOR EACH ROW EXECUTE FUNCTION metric_input_snapshot_immutable()")


def downgrade():
    raise RuntimeError("Build receipts and historical metric inputs must be preserved; destructive downgrade is disabled")
