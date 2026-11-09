"""Bounded shared process heartbeats and safe minute observations."""

import sqlalchemy as sa
from alembic import op

from app.db.types import JsonType

revision = "ops_0062_observability"
down_revision = "data_0061_source_read_evidence"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "ops_process",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("queues", JsonType, nullable=False),
        sa.Column("concurrency", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("stopped_at", sa.DateTime(timezone=True)),
        sa.Column("metrics", JsonType, nullable=False),
        sa.Column("pools", JsonType, nullable=False),
        sa.CheckConstraint("kind IN ('api','worker')", name="ops_process_kind"),
        sa.CheckConstraint("concurrency >= 0", name="ops_process_concurrency"),
    )
    op.create_index("ix_ops_process_heartbeat_at", "ops_process", ["heartbeat_at"])
    op.create_table(
        "ops_sample",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("process_id", sa.String(36), sa.ForeignKey("ops_process.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("bucket_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("metrics", JsonType, nullable=False),
        sa.Column("pools", JsonType, nullable=False),
        sa.Column("queues", JsonType, nullable=False),
        sa.UniqueConstraint("process_id", "bucket_at"),
    )
    op.create_index("ix_ops_sample_observed_at_id", "ops_sample", ["observed_at", "id"])
    # Only the application's scoped role receives telemetry access, not a business readonly role.
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ops_process, ops_sample TO rengu_ontology_scoped")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE ops_sample_id_seq TO rengu_ontology_scoped")
    op.execute("""
        DO $$ BEGIN
          IF to_regclass('public.procrastinate_jobs') IS NOT NULL
             AND to_regclass('public.procrastinate_workers') IS NOT NULL
             AND to_regclass('public.procrastinate_events') IS NOT NULL THEN
            GRANT SELECT, UPDATE ON public.procrastinate_jobs, public.procrastinate_workers TO rengu_ontology_scoped;
            GRANT SELECT, INSERT ON public.procrastinate_events TO rengu_ontology_scoped;
            GRANT USAGE, SELECT ON SEQUENCE public.procrastinate_events_id_seq TO rengu_ontology_scoped;
            GRANT USAGE ON TYPE public.procrastinate_job_status, public.procrastinate_job_event_type TO rengu_ontology_scoped;
            GRANT EXECUTE ON FUNCTION public.procrastinate_finish_job_v1(bigint, public.procrastinate_job_status, boolean) TO rengu_ontology_scoped;
          END IF;
          IF to_regclass('public.procrastinate_events') IS NOT NULL THEN
            CREATE INDEX IF NOT EXISTS ix_procrastinate_events_ops_recent
            ON public.procrastinate_events(at,job_id)
            WHERE type IN ('succeeded','failed','cancelled','aborted');
          END IF;
        END $$
    """)


def downgrade():
    op.execute("DROP INDEX IF EXISTS public.ix_procrastinate_events_ops_recent")
    op.drop_table("ops_sample")
    op.drop_table("ops_process")
