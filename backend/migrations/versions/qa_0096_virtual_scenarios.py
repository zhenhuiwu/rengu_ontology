"""Persist private multi-step virtual scenarios and their execution checkpoints."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "qa_0096_virtual_scenarios"
down_revision = "qa_0095_goal_read_limit"
branch_labels = depends_on = None


def common_columns():
    return (
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("ontology_id", sa.BigInteger(), sa.ForeignKey("ontology_workspace.id"), nullable=False,
                  server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint")),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.String(64)),
        sa.Column("lock_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("is_seed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.UniqueConstraint("ontology_id", "code"),
    )


def upgrade():
    op.create_table(
        "qa_virtual_scenario", *common_columns(),
        sa.Column("owner_code", sa.String(64), nullable=False),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("data_purpose", sa.String(128), nullable=False, server_default=""),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("steps", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("result", JSONB()), sa.Column("result_access", sa.String(64)),
    )
    op.create_table(
        "qa_virtual_scenario_batch", *common_columns(),
        sa.Column("scenario_id", sa.BigInteger(), sa.ForeignKey("qa_virtual_scenario.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("scenario_version", sa.Integer(), nullable=False),
        sa.Column("request_key", sa.String(36), nullable=False),
        sa.Column("release_version", sa.String(64), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("next_poll_at", sa.DateTime(timezone=True)),
        sa.Column("steps", JSONB(), nullable=False),
        sa.UniqueConstraint("ontology_id", "scenario_id", "request_key"),
        sa.UniqueConstraint("ontology_id", "scenario_id", "scenario_version"),
    )
    op.create_index("ix_qa_virtual_scenario_owner", "qa_virtual_scenario", ["ontology_id", "owner_code", "updated_at"])
    op.create_index("ix_qa_virtual_scenario_batch_due", "qa_virtual_scenario_batch", ["ontology_id", "state", "next_poll_at"])
    for table in ("qa_virtual_scenario", "qa_virtual_scenario_batch"):
        op.create_index(f"ix_{table}_ontology_id", table, ["ontology_id"])
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""CREATE POLICY ontology_scope ON {table}
            USING (ontology_id = NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)
            WITH CHECK (ontology_id = NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)""")
        op.execute(f"""DO $$ BEGIN
            IF EXISTS (SELECT FROM pg_roles WHERE rolname='rengu_ontology_scoped') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO rengu_ontology_scoped;
                GRANT USAGE, SELECT ON SEQUENCE {table}_id_seq TO rengu_ontology_scoped;
            END IF;
            END $$""")


def downgrade():
    raise RuntimeError("先显式归档已保存的推演方案与真实运行回执，再降级")
