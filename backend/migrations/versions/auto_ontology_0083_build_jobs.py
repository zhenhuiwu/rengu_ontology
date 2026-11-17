"""Durable definition authoring jobs and immutable progress/control events."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
revision = "auto_ontology_0083_build_jobs"
down_revision = "semantics_0082_simulation"
branch_labels = depends_on = None


def common(code=False, mutable=False):
    columns = [sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("ontology_id", sa.BigInteger(), sa.ForeignKey("ontology_workspace.id"), nullable=False,
                  server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint")),
        sa.Column("created_by", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("is_seed", sa.Boolean(), nullable=False, server_default=sa.false())]
    if code:
        columns += [sa.Column("code", sa.String(64), nullable=False), sa.UniqueConstraint("ontology_id", "code")]
    if mutable:
        columns += [sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
                    sa.Column("lock_version", sa.Integer(), nullable=False, server_default="1")]
    return columns


def upgrade():
    op.create_table("ontology_build_job", *common(True, True),
        sa.Column("plan_id", sa.BigInteger(), sa.ForeignKey("ontology_build_plan.id"), nullable=False),
        sa.Column("tenant_id", sa.String(64)), sa.Column("data_purpose", sa.String(64)),
        sa.Column("request_key", sa.String(64), nullable=False),
        sa.Column("submitted_version", sa.Integer(), nullable=False),
        sa.Column("expected_plan_version", sa.Integer(), nullable=False),
        sa.Column("contract_digest", sa.String(64), nullable=False), sa.Column("snapshot", JSONB(), nullable=False),
        sa.Column("state", sa.String(24), nullable=False, server_default="queued"),
        sa.Column("epoch", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("completed_steps", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("current_step", sa.String(40)), sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lease_token", sa.String(64)), sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)), sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("error", JSONB()), sa.UniqueConstraint("ontology_id", "created_by", "request_key"))
    op.create_index("ix_build_job_due", "ontology_build_job", ["ontology_id", "state", "next_run_at", "id"])
    op.create_index("uq_build_job_active", "ontology_build_job", ["ontology_id", "plan_id"], unique=True,
                    postgresql_where=sa.text("state IN ('queued','running','cancel_requested')"))
    op.create_table("ontology_build_job_event", *common(),
        sa.Column("job_id", sa.BigInteger(), sa.ForeignKey("ontology_build_job.id"), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False), sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("step_key", sa.String(40)), sa.Column("message", sa.String(512), nullable=False), sa.Column("error", JSONB()))
    op.create_index("ix_build_job_event_job", "ontology_build_job_event", ["ontology_id", "job_id", "id"])
    op.create_index("uq_build_job_cancel_epoch", "ontology_build_job_event", ["ontology_id", "job_id", "epoch"], unique=True,
                    postgresql_where=sa.text("kind = 'cancel_requested'"))
    for table in ("ontology_build_job", "ontology_build_job_event"):
        op.create_index(f"ix_{table}_ontology_id", table, ["ontology_id"])
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY ontology_scope ON {table} USING (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint) WITH CHECK (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)")
        op.execute(f"GRANT SELECT,INSERT,UPDATE,DELETE ON {table} TO rengu_ontology_scoped")
        op.execute(f"GRANT USAGE,SELECT ON SEQUENCE {table}_id_seq TO rengu_ontology_scoped")


def downgrade():
    raise RuntimeError("后台构建作业及原回执需要保留")
