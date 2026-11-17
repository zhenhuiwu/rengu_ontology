"""Scoped civilian goal profiles, trigger receipts and resumable waits; preserve legacy task contracts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "qa_0075_goal_runtime"
down_revision = "admin_0074_user_credentials"
branch_labels = depends_on = None


def common(code=False):
    columns = [
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("ontology_id", sa.BigInteger(), sa.ForeignKey("ontology_workspace.id"), nullable=False,
                  server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.String(64)),
        sa.Column("is_seed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("lock_version", sa.Integer(), nullable=False, server_default="1"),
    ]
    if code:
        columns += [sa.Column("code", sa.String(64), nullable=False), sa.UniqueConstraint("ontology_id", "code")]
    return columns


def upgrade():
    op.add_column("office_asset", sa.Column("health", sa.String(16), nullable=False, server_default="unknown"))
    op.create_check_constraint("ck_office_asset_health", "office_asset", "health IN ('unknown','normal','fault')")
    op.add_column("qa_task", sa.Column("next_wake_at", sa.DateTime(timezone=True)))
    op.create_index("ix_qa_task_wake", "qa_task", ["ontology_id", "state", "next_wake_at", "id"])
    constraints = {
        "qa_task_reads": "(task_type='relationship-integrity-v1' AND reads_used BETWEEN 0 AND 8) OR "
                         "(task_type='goal-agent-v1' AND reads_used BETWEEN 0 AND CASE WHEN context ? 'goalRuntime' THEN 512 ELSE 24 END)",
        "qa_task_models": "model_calls_used BETWEEN 0 AND CASE WHEN context ? 'goalRuntime' THEN 64 ELSE 12 END",
        "qa_task_tools": "tool_calls_used BETWEEN 0 AND CASE WHEN context ? 'goalRuntime' THEN 256 ELSE 12 END",
    }
    for name, expression in constraints.items():
        op.drop_constraint(op.f("ck_qa_task_" + name), "qa_task", type_="check")
        op.create_check_constraint(name, "qa_task", expression)
    op.create_table("qa_goal_profile", *common(),
                    sa.Column("domain", sa.String(32), nullable=False),
                    sa.Column("enabled", sa.Boolean(), nullable=False),
                    sa.Column("definition", JSONB(), nullable=False), sa.UniqueConstraint("ontology_id"))
    op.create_table("qa_goal_trigger", *common(True),
                    sa.Column("owner_code", sa.String(64), nullable=False),
                    sa.Column("name", sa.String(128), nullable=False),
                    sa.Column("event_type", sa.String(64), nullable=False),
                    sa.Column("enabled", sa.Boolean(), nullable=False),
                    sa.Column("retired_at", sa.DateTime(timezone=True)),
                    sa.Column("definition", JSONB(), nullable=False),
                    sa.Column("contract", JSONB(), nullable=False),
                    sa.Column("data_purpose", sa.String(64)), sa.Column("last_error", sa.Text()))
    op.create_table("qa_goal_trigger_receipt", *common(),
                    sa.Column("trigger_id", sa.BigInteger(), sa.ForeignKey("qa_goal_trigger.id"), nullable=False),
                    sa.Column("event_key", sa.String(200), nullable=False),
                    sa.Column("business_key", sa.String(256), nullable=False),
                    sa.Column("task_id", sa.BigInteger(), sa.ForeignKey("qa_task.id")),
                    sa.Column("state", sa.String(24), nullable=False),
                    sa.Column("payload", JSONB(), nullable=False), sa.Column("error", sa.Text()),
                    sa.UniqueConstraint("ontology_id", "trigger_id", "event_key"))
    op.create_index("ix_goal_trigger_business", "qa_goal_trigger_receipt",
                    ["ontology_id", "trigger_id", "business_key", "id"])
    op.create_table("qa_goal_event_cursor",
                    sa.Column("id",sa.BigInteger(),sa.Identity(),primary_key=True),
                    sa.Column("ontology_id",sa.BigInteger(),sa.ForeignKey("ontology_workspace.id"),nullable=False,
                              server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint")),
                    sa.Column("source",sa.String(16),nullable=False),
                    sa.Column("last_id",sa.BigInteger(),nullable=False,server_default="0"),
                    sa.UniqueConstraint("ontology_id","source"))
    for table in ("qa_goal_profile", "qa_goal_trigger", "qa_goal_trigger_receipt", "qa_goal_event_cursor"):
        op.create_index(f"ix_{table}_ontology_id", table, ["ontology_id"])
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY ontology_scope ON {table} USING "
                   "(ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint) WITH CHECK "
                   "(ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)")
        op.execute(f"GRANT SELECT,INSERT,UPDATE,DELETE ON {table} TO rengu_ontology_scoped")
        op.execute(f"GRANT USAGE,SELECT ON SEQUENCE {table}_id_seq TO rengu_ontology_scoped")


def downgrade():
    raise RuntimeError("Goal waits and event receipts must be retained")
