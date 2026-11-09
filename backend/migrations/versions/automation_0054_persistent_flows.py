"""Add persistent automation definitions and bounded step execution without changing existing rows."""

import sqlalchemy as sa
from alembic import op

from app.db.types import JsonType

revision = "automation_0054_persistent_flows"
down_revision = "admin_0053_governance_policy"
branch_labels = None
depends_on = None


def common():
    return [
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("ontology_id", sa.BigInteger(), sa.ForeignKey("ontology_workspace.id"), nullable=False,
                  server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.String(64)),
        sa.Column("is_seed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("lock_version", sa.Integer(), nullable=False, server_default="1"),
    ]


def upgrade():
    op.create_table("automation", *common(),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("definition", JsonType, nullable=False),
        sa.UniqueConstraint("ontology_id", "code"))
    op.create_table("automation_run", *common(),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("automation_id", sa.BigInteger(), sa.ForeignKey("automation.id"), nullable=False),
        sa.Column("release_id", sa.BigInteger(), sa.ForeignKey("ontology_release.id")),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("data_purpose", sa.String(64)),
        sa.Column("request_key", sa.String(128), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("phase", sa.String(16), nullable=False, server_default="forward"),
        sa.Column("definition", JsonType, nullable=False),
        sa.Column("inputs", JsonType, nullable=False),
        sa.Column("origin", JsonType, nullable=False),
        sa.Column("cursor", sa.String(40)),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(80)),
        sa.Column("error_message", sa.Text()),
        sa.UniqueConstraint("ontology_id", "code"),
        sa.UniqueConstraint("ontology_id", "request_key"))
    op.create_table("automation_step_run", *common(),
        sa.Column("run_id", sa.BigInteger(), sa.ForeignKey("automation_run.id"), nullable=False),
        sa.Column("step_key", sa.String(40), nullable=False),
        sa.Column("phase", sa.String(16), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("inputs", JsonType),
        sa.Column("result", JsonType),
        sa.Column("history", JsonType, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("action_run_id", sa.BigInteger(), sa.ForeignKey("action_run.id")),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(80)),
        sa.Column("error_message", sa.Text()),
        sa.UniqueConstraint("ontology_id", "run_id", "step_key", "phase"))
    op.create_index("ix_automation_run_scope_state_id", "automation_run", ["ontology_id", "state", "id"])
    for table in ("automation", "automation_run", "automation_step_run"):
        op.create_index(f"ix_{table}_ontology_id", table, ["ontology_id"])
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY ontology_scope ON {table} USING (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint) WITH CHECK (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO rengu_ontology_scoped")
        op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {table}_id_seq TO rengu_ontology_scoped")
    op.create_index("ix_automation_step_run_run_id", "automation_step_run", ["run_id"])
    op.create_index("ix_automation_step_run_action_run_id", "automation_step_run", ["action_run_id"])
    op.create_index("ix_automation_run_release_id", "automation_run", ["release_id"])


def downgrade():
    raise RuntimeError("Persistent execution receipts must be retained; downgrade requires manual data review")
