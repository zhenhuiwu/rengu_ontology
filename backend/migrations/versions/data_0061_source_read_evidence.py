"""Append safe CDC observations to the workspace-scoped readonly snapshot."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "data_0061_source_read_evidence"
down_revision = "functions_0060_jobs"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("rule_hit", sa.Column("source_read", postgresql.JSONB(), nullable=True))
    op.execute("""
        CREATE OR REPLACE VIEW public.external_mirror_read_snapshot WITH (security_barrier = true) AS
        SELECT
            s.ontology_id, s.object_code, s.lock_version, s.binding_signature,
            s.active_run_id, s.status, s.complete,
            CASE WHEN pg_catalog.jsonb_typeof(s.cursor_value->'scanId') = 'number'
                      AND s.cursor_value->>'scanId' ~ '^[0-9]{1,19}$'
                 THEN (s.cursor_value->>'scanId')::numeric
                 ELSE NULL END AS scan_id,
            CASE WHEN pg_catalog.jsonb_typeof(s.cursor_value->'previousBindingSignature') = 'string'
                 THEN s.cursor_value->>'previousBindingSignature'
                 ELSE NULL END AS previous_binding_signature,
            COALESCE(s.cursor_value->'restartRequired' = 'true'::jsonb, false) AS restart_required,
            COALESCE(s.cursor_value->'binlogCatchupPending' = 'true'::jsonb, false) AS binlog_catchup_pending,
            COALESCE(s.cursor_value->'viewValidationPending' = 'true'::jsonb, false) AS view_validation_pending,
            COALESCE(s.cursor_value->'deletionsAligned' = 'true'::jsonb, false) AS deletions_aligned,
            s.cursor_value->>'dataUpdatedAt' AS data_updated_at,
            s.cursor_value->>'dataCheckedAt' AS data_checked_at,
            s.cursor_value->>'dataPublishedAt' AS data_published_at,
            CASE WHEN pg_catalog.jsonb_typeof(s.cursor_value->'cdc') = 'object'
                      AND s.cursor_value->'cdc' <> '{}'::jsonb
                 THEN 'cdc' ELSE 'mirror' END AS read_mode,
            CASE WHEN pg_catalog.jsonb_typeof(s.cursor_value->'cdc') = 'object' THEN
                (SELECT COALESCE(pg_catalog.jsonb_object_agg(entry.key, entry.value), '{}'::jsonb)
                 FROM pg_catalog.jsonb_each(s.cursor_value->'cdc') AS entry
                 WHERE entry.key IN (
                     'mode', 'phase', 'captureMode', 'enabled', 'generation', 'schemaVersion',
                     'lastSourceEventAt', 'lastObservedAt', 'lastAppliedAt', 'heartbeatAt',
                     'pendingCount', 'pendingAckCount', 'restartRequired', 'sourcePositionObservedAt',
                     'lastObservedEventId', 'appliedCount'
                 ) AND pg_catalog.jsonb_typeof(entry.value) IN ('string', 'number', 'boolean'))
                || pg_catalog.jsonb_strip_nulls(pg_catalog.jsonb_build_object(
                    'binlogCursor', CASE WHEN pg_catalog.jsonb_typeof(s.cursor_value->'cdc'->'binlogCursor') = 'object'
                        THEN pg_catalog.jsonb_build_object(
                            'file', CASE WHEN pg_catalog.jsonb_typeof(s.cursor_value->'cdc'->'binlogCursor'->'file') = 'string'
                                THEN s.cursor_value->'cdc'->'binlogCursor'->'file' END,
                            'position', CASE WHEN pg_catalog.jsonb_typeof(s.cursor_value->'cdc'->'binlogCursor'->'position') = 'number'
                                THEN s.cursor_value->'cdc'->'binlogCursor'->'position' END) END,
                    'observedSourcePosition', CASE WHEN pg_catalog.jsonb_typeof(s.cursor_value->'cdc'->'observedSourcePosition') = 'object'
                        THEN pg_catalog.jsonb_build_object(
                            'file', CASE WHEN pg_catalog.jsonb_typeof(s.cursor_value->'cdc'->'observedSourcePosition'->'file') = 'string'
                                THEN s.cursor_value->'cdc'->'observedSourcePosition'->'file' END,
                            'position', CASE WHEN pg_catalog.jsonb_typeof(s.cursor_value->'cdc'->'observedSourcePosition'->'position') = 'number'
                                THEN s.cursor_value->'cdc'->'observedSourcePosition'->'position' END) END
                ))
            ELSE '{}'::jsonb END AS cdc_metadata
        FROM public.external_mirror_state AS s
        WHERE s.ontology_id = NULLIF(pg_catalog.current_setting('rengu.ontology_id', true), '')::bigint
    """)


def downgrade():
    raise RuntimeError("Retained source evidence requires the appended snapshot column; automatic downgrade is disabled")
