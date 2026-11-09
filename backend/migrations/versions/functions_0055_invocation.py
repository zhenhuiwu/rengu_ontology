"""Durable function invocation receipts; existing definitions and counters are preserved."""

import sqlalchemy as sa
from alembic import op

from app.db.types import JsonType

revision = "functions_0055_invocation"
down_revision = "automation_0054_persistent_flows"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "fn_invocation",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "ontology_id",
            sa.BigInteger(),
            sa.ForeignKey("ontology_workspace.id"),
            nullable=False,
            server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint"),
        ),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("function_code", sa.String(64), nullable=False),
        sa.Column("version", sa.String(32), nullable=False),
        sa.Column("runtime_mode", sa.String(32), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("origin", JsonType, nullable=False),
        sa.Column("actor", sa.String(64)),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("elapsed_ms", sa.Integer()),
        sa.Column("call_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("success_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failure_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("input_summary", JsonType, nullable=False),
        sa.Column("result_summary", JsonType),
        sa.Column("error_code", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.String(64)),
        sa.Column("is_seed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("lock_version", sa.Integer(), nullable=False, server_default="1"),
        sa.UniqueConstraint("ontology_id", "code"),
        sa.CheckConstraint("status IN ('running','succeeded','failed','unknown')", name="invocation_status"),
        sa.CheckConstraint(
            "call_count > 0 AND success_count >= 0 AND failure_count >= 0 "
            "AND success_count + failure_count <= call_count",
            name="invocation_counts",
        ),
    )
    op.create_index("ix_fn_invocation_ontology_id", "fn_invocation", ["ontology_id"])
    op.create_index("ix_fn_invocation_function_code", "fn_invocation", ["function_code"])
    op.create_index(
        "ix_fn_invocation_recent", "fn_invocation", ["ontology_id", "function_code", "started_at"]
    )
    op.execute("ALTER TABLE fn_invocation ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE fn_invocation FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY ontology_scope ON fn_invocation "
        "USING (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint) "
        "WITH CHECK (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON fn_invocation TO rengu_ontology_scoped")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE fn_invocation_id_seq TO rengu_ontology_scoped")


def downgrade():
    raise RuntimeError("函数运行证据不可自动丢弃")
