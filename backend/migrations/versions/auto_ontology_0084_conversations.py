"""Persist authoring conversations, messages and links to original plans."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "auto_ontology_0084_conversations"
down_revision = "auto_ontology_0083_build_jobs"
branch_labels = depends_on = None


def common(mutable=False):
    columns = [sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("ontology_id", sa.BigInteger(), sa.ForeignKey("ontology_workspace.id"), nullable=False,
                  server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint")),
        sa.Column("created_by", sa.String(64)), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("is_seed", sa.Boolean(), nullable=False, server_default=sa.false())]
    if mutable:
        columns += [sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
                    sa.Column("lock_version", sa.Integer(), nullable=False, server_default="1")]
    return columns


def upgrade():
    op.create_table("ontology_build_conversation", *common(True),
        sa.Column("code", sa.String(64), nullable=False), sa.Column("title", sa.String(120), nullable=False),
        sa.Column("client_key", sa.String(64), nullable=False), sa.Column("create_digest", sa.String(64), nullable=False),
        sa.Column("tenant_id", sa.String(64)), sa.Column("data_purpose", sa.String(64)),
        sa.Column("plan_id", sa.BigInteger(), sa.ForeignKey("ontology_build_plan.id")),
        sa.Column("message_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("required_targets", JSONB(), nullable=False, server_default="[]"),
        sa.UniqueConstraint("ontology_id", "code"), sa.UniqueConstraint("ontology_id", "created_by", "client_key"))
    op.create_index("ix_build_conversation_author", "ontology_build_conversation", ["ontology_id", "created_by", "id"])
    op.create_table("ontology_build_message", *common(),
        sa.Column("conversation_id", sa.BigInteger(), sa.ForeignKey("ontology_build_conversation.id", ondelete="CASCADE"), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False), sa.Column("role", sa.String(12), nullable=False),
        sa.Column("content", sa.Text(), nullable=False), sa.Column("source", sa.String(20), nullable=False, server_default="chat"),
        sa.Column("request_key", sa.String(64), nullable=False), sa.Column("request_digest", sa.String(64), nullable=False),
        sa.Column("plan_id", sa.BigInteger(), sa.ForeignKey("ontology_build_plan.id")), sa.Column("error", JSONB()),
        sa.UniqueConstraint("ontology_id", "conversation_id", "seq"),
        sa.UniqueConstraint("ontology_id", "conversation_id", "request_key", "role"))
    op.create_index("ix_build_message_plan", "ontology_build_message", ["ontology_id", "plan_id", "conversation_id"])
    for table in ("ontology_build_conversation", "ontology_build_message"):
        op.create_index(f"ix_{table}_ontology_id", table, ["ontology_id"])
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY ontology_scope ON {table} USING (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint) WITH CHECK (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)")
        op.execute(f"GRANT SELECT,INSERT,UPDATE,DELETE ON {table} TO rengu_ontology_scoped")
        op.execute(f"GRANT USAGE,SELECT ON SEQUENCE {table}_id_seq TO rengu_ontology_scoped")


def downgrade():
    raise RuntimeError("构建对话全文需要保留，请先安排归档")
