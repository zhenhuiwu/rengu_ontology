"""Expose only workspace-scoped mirror read evidence to the deployed readonly role."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from app.core.config import get_settings

revision = "data_0059_mirror_read_snapshot"
down_revision = "interfaces_0058_contracts"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE VIEW public.external_mirror_read_snapshot WITH (security_barrier = true) AS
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
                 THEN 'cdc' ELSE 'mirror' END AS read_mode
        FROM public.external_mirror_state AS s
        WHERE s.ontology_id = NULLIF(pg_catalog.current_setting('rengu.ontology_id', true), '')::bigint
    """)
    op.execute("REVOKE ALL ON public.external_mirror_read_snapshot FROM PUBLIC")
    roles = {"rengu_ontology_scoped"}
    configured = get_settings().qa_readonly_database_url
    if configured:
        try:
            role = make_url(configured).username
        except (ArgumentError, ValueError):
            raise RuntimeError("The configured readonly database URL is invalid") from None
        if not role:
            raise RuntimeError("The configured readonly database role must have a username")
        roles.add(role)
    bind = op.get_bind()
    for role in sorted(roles):
        exists = bind.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = :role)"),
                             {"role": role})
        if not exists:
            raise RuntimeError("A required readonly database role does not exist; provision it before applying data_0059")
        quoted = bind.dialect.identifier_preparer.quote_identifier(role)
        op.execute(f"REVOKE ALL ON public.external_mirror_read_snapshot FROM {quoted}")
        op.execute(f"GRANT SELECT ON public.external_mirror_read_snapshot TO {quoted}")


def downgrade():
    raise RuntimeError("Read snapshot access is required by runtime readers; automatic downgrade is disabled")
