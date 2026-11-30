"""Composite lookup and JSONB GIN indexes for external mirror and history scale."""

from alembic import op

revision = "data_0091_mirror_perf_indexes"
down_revision = "data_0090_managed_table_ddl"
branch_labels = depends_on = None


def upgrade():
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_external_mirror_row_current_lookup
        ON public.external_mirror_row (ontology_id, object_code, binding_signature, is_current, id)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_external_mirror_row_scan_lookup
        ON public.external_mirror_row (ontology_id, object_code, binding_signature, last_seen_scan, id)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_external_mirror_row_payload_gin
        ON public.external_mirror_row USING gin (payload jsonb_path_ops)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_mirror_history_row_lookup
        ON public.mirror_history_row (ontology_id, object_code, binding_signature, valid_from, valid_to)
        """
    )


def downgrade():
    op.execute("DROP INDEX IF EXISTS public.ix_mirror_history_row_lookup")
    op.execute("DROP INDEX IF EXISTS public.ix_external_mirror_row_payload_gin")
    op.execute("DROP INDEX IF EXISTS public.ix_external_mirror_row_scan_lookup")
    op.execute("DROP INDEX IF EXISTS public.ix_external_mirror_row_current_lookup")
