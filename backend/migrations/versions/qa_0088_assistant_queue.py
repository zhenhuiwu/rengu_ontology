"""Durable assistant message queues and operation progress."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
revision = "qa_0088_assistant_queue"
down_revision = "auto_ontology_0087_handoff"
branch_labels = depends_on = None


def scope_columns():
    return [sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("ontology_id", sa.BigInteger(), sa.ForeignKey("ontology_workspace.id"), nullable=False,
                  server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint"))]


def upgrade():
    op.create_table("assistant_message_queue", *scope_columns(),
        sa.Column("code", sa.String(64), nullable=False), sa.UniqueConstraint("ontology_id", "code"),
        sa.Column("created_by", sa.String(64)), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("lock_version", sa.Integer(), nullable=False, server_default="1"), sa.Column("is_seed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("channel", sa.String(16), nullable=False), sa.Column("conversation_id", sa.String(64), nullable=False),
        sa.Column("tenant_id", sa.String(64)), sa.Column("data_purpose", sa.String(64)),
        sa.Column("request_key", sa.String(64), nullable=False), sa.Column("request_digest", sa.String(64), nullable=False),
        sa.Column("message", sa.Text(), nullable=False), sa.Column("mode", sa.String(16), nullable=False, server_default="plan"),
        sa.Column("state", sa.String(24), nullable=False, server_default="queued"),
        sa.Column("execution", JSONB(), nullable=False, server_default="{}"), sa.Column("result", JSONB(), nullable=False, server_default="{}"),
        sa.Column("error", sa.Text()), sa.Column("started_at", sa.DateTime(timezone=True)), sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("ontology_id", "created_by", "request_key"))
    op.create_index("ix_assistant_queue_thread", "assistant_message_queue", ["ontology_id", "created_by", "channel", "conversation_id", "id"])
    op.create_table("assistant_message_progress", *scope_columns(),
        sa.Column("message_id", sa.BigInteger(), sa.ForeignKey("assistant_message_queue.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False), sa.Column("label", sa.String(300), nullable=False), sa.Column("at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_assistant_progress_message", "assistant_message_progress", ["ontology_id", "message_id", "id"])
    for table in ("assistant_message_queue", "assistant_message_progress"):
        op.create_index(f"ix_{table}_ontology_id", table, ["ontology_id"])
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY ontology_scope ON {table} USING (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint) WITH CHECK (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)")
        op.execute(f"GRANT SELECT,INSERT,UPDATE,DELETE ON {table} TO rengu_ontology_scoped")
        op.execute(f"GRANT USAGE,SELECT ON SEQUENCE {table}_id_seq TO rengu_ontology_scoped")


def downgrade():
    raise RuntimeError("对话队列与执行记录需要保留")
