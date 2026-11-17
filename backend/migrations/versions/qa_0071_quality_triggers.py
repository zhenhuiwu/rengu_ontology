"""Persist event-triggered quality goals without changing any ontology definition."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "qa_0071_quality_triggers"
down_revision = "qa_0070_goal_read_budget"
branch_labels = None
depends_on = None


def common():
    return [
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "ontology_id",
            sa.BigInteger(),
            sa.ForeignKey("ontology_workspace.id"),
            nullable=False,
            server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.String(64)),
        sa.Column("is_seed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("lock_version", sa.Integer(), nullable=False, server_default="1"),
    ]


def upgrade():
    op.create_table(
        "qa_quality_trigger",
        *common(),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("owner_code", sa.String(64), nullable=False),
        sa.Column("tenant_id", sa.String(64)),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("event_type_id", sa.BigInteger(), sa.ForeignKey("event_type.id"), nullable=False),
        sa.Column("config", JSONB(), nullable=False),
        sa.Column("contract_fingerprint", sa.String(64), nullable=False),
        sa.Column("release_id", sa.BigInteger(), sa.ForeignKey("ontology_release.id"), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("retired_at", sa.DateTime(timezone=True)),
        sa.Column("data_purpose", sa.String(64)),
        sa.Column("last_error", sa.Text()),
        sa.UniqueConstraint("ontology_id", "code"),
    )
    op.create_table(
        "qa_quality_event",
        *common(),
        sa.Column("trigger_id", sa.BigInteger(), sa.ForeignKey("qa_quality_trigger.id"), nullable=False),
        sa.Column("event_id", sa.BigInteger(), sa.ForeignKey("event.id"), nullable=False),
        sa.Column("task_id", sa.BigInteger(), sa.ForeignKey("qa_task.id")),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("error", sa.Text()),
        sa.UniqueConstraint("ontology_id", "trigger_id", "event_id"),
    )
    op.create_index("ix_qa_quality_event_task", "qa_quality_event", ["task_id"])
    for table in ("qa_quality_trigger", "qa_quality_event"):
        op.create_index(f"ix_{table}_ontology_id", table, ["ontology_id"])
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY ontology_scope ON {table} USING "
            "(ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint) WITH CHECK "
            "(ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)"
        )
        op.execute(f"GRANT SELECT,INSERT,UPDATE,DELETE ON {table} TO rengu_ontology_scoped")
        op.execute(f"GRANT USAGE,SELECT ON SEQUENCE {table}_id_seq TO rengu_ontology_scoped")


def downgrade():
    raise RuntimeError("Retain quality task/event evidence; rollback requires data review")
