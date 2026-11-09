"""Durable deployment-authorized computation jobs, preserving existing function versions."""

import sqlalchemy as sa
from alembic import op

from app.db.types import JsonType

revision = "functions_0060_jobs"
down_revision = "data_0059_mirror_read_snapshot"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "fn_job",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("ontology_id", sa.BigInteger(), sa.ForeignKey("ontology_workspace.id"), nullable=False,
                  server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint")),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("function_code", sa.String(64), nullable=False),
        sa.Column("version", sa.String(32), nullable=False),
        sa.Column("snapshot", JsonType, nullable=False),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("api_key_id", sa.BigInteger(), sa.ForeignKey("api_key.id")),
        sa.Column("data_purpose", sa.String(64)),
        sa.Column("origin", JsonType, nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("request_key", sa.String(64), nullable=False),
        sa.Column("input_enc", sa.Text(), nullable=False),
        sa.Column("output_enc", sa.Text()),
        sa.Column("invocation_id", sa.BigInteger(), sa.ForeignKey("fn_invocation.id"), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("remote_job_id", sa.String(128)),
        sa.Column("progress", sa.Float()),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("claim_token", sa.String(32)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("next_poll_at", sa.DateTime(timezone=True)),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("error_code", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.String(64)),
        sa.Column("is_seed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("lock_version", sa.Integer(), nullable=False, server_default="1"),
        sa.UniqueConstraint("ontology_id", "code"),
        sa.UniqueConstraint("ontology_id", "request_key"),
        sa.CheckConstraint("state IN ('queued','submitting','running','cancel_requested','succeeded','failed','cancelled','unknown')",
                           name="job_state"),
        sa.CheckConstraint("progress IS NULL OR (progress >= 0 AND progress <= 100)", name="job_progress"),
    )
    op.create_index("ix_fn_job_ontology_id", "fn_job", ["ontology_id"])
    op.create_index("ix_fn_job_function_code", "fn_job", ["function_code"])
    op.create_index("ix_fn_job_due", "fn_job", ["ontology_id", "state", "next_poll_at"])
    op.execute("ALTER TABLE fn_job ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE fn_job FORCE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY ontology_scope ON fn_job "
               "USING (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint) "
               "WITH CHECK (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)")
    op.execute("GRANT SELECT, INSERT, UPDATE ON fn_job TO rengu_ontology_scoped")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE fn_job_id_seq TO rengu_ontology_scoped")
    op.add_column("automation_step_run", sa.Column("function_job_id", sa.BigInteger()))
    op.create_foreign_key("fk_automation_step_run_function_job_id_fn_job", "automation_step_run", "fn_job",
                          ["function_job_id"], ["id"])
    op.create_index("ix_automation_step_run_function_job_id", "automation_step_run", ["function_job_id"])


def downgrade():
    raise RuntimeError("持久函数任务与原调用证据不可自动丢弃")
