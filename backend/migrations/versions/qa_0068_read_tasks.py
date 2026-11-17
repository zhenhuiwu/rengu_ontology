"""Add bounded owned read-task checkpoints without altering QA sessions or business records."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "qa_0068_read_tasks"
down_revision = "data_0067_mirror_history"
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
        "qa_task",
        *common(),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("owner_id", sa.BigInteger(), sa.ForeignKey("sys_user.id"), nullable=False),
        sa.Column("owner_code", sa.String(64), nullable=False),
        sa.Column("tenant_id", sa.String(64)),
        sa.Column("goal", sa.Text(), nullable=False),
        sa.Column("relation_id", sa.String(64)),
        sa.Column("read_mode", sa.String(16), nullable=False, server_default="current"),
        sa.Column("request_key", sa.String(64), nullable=False),
        sa.Column("request_payload", JSONB(), nullable=False),
        sa.Column("data_purpose", sa.String(64)),
        sa.Column("contract", JSONB()),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("question_id", sa.String(40)),
        sa.Column("reads_used", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("lease_token", sa.String(32)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(80)),
        sa.Column("error_message", sa.Text()),
        sa.UniqueConstraint("ontology_id", "code"),
        sa.UniqueConstraint("ontology_id", "owner_id", "request_key"),
        sa.CheckConstraint(
            "state IN ('queued','running','waiting_input','blocked','budget_exhausted','completed','failed','cancelled')",
            name="qa_task_state",
        ),
        sa.CheckConstraint("reads_used BETWEEN 0 AND 8", name="qa_task_reads"),
    )
    op.create_table(
        "qa_task_step",
        *common(),
        sa.Column("task_id", sa.BigInteger(), sa.ForeignKey("qa_task.id"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("result", JSONB()),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(80)),
        sa.Column("error_message", sa.Text()),
        sa.UniqueConstraint("ontology_id", "task_id", "kind"),
    )
    op.create_index("ix_qa_task_owner_created", "qa_task", ["ontology_id", "owner_id", "id"])
    op.create_index("ix_qa_task_claim", "qa_task", ["ontology_id", "state", "lease_until", "id"])
    op.create_index("ix_qa_task_step_task_id", "qa_task_step", ["task_id"])
    for table in ("qa_task", "qa_task_step"):
        op.create_index(f"ix_{table}_ontology_id", table, ["ontology_id"])
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY ontology_scope ON {table} USING (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint) WITH CHECK (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)"
        )
        op.execute(f"GRANT SELECT,INSERT,UPDATE,DELETE ON {table} TO rengu_ontology_scoped")
        op.execute(f"GRANT USAGE,SELECT ON SEQUENCE {table}_id_seq TO rengu_ontology_scoped")


def downgrade():
    raise RuntimeError("Read-task evidence must be retained; rollback requires explicit data review")
