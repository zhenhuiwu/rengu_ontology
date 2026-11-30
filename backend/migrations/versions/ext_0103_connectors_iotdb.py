"""Wave 4 M-4: Focused 4-Protocol Connectors (http_rest, mcp_client, message_queue, knowledge_graph) + IoTDB + Dynamic Index Pointers."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "ext_0103_connectors_iotdb"
down_revision = "models_0102_hub_functions"
branch_labels = depends_on = None


def _rls(table_name: str) -> None:
    op.execute(f"ALTER TABLE public.{table_name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{table_name} FORCE ROW LEVEL SECURITY")
    op.execute(f"DROP POLICY IF EXISTS ontology_scope ON public.{table_name}")
    op.execute(
        f"""
        CREATE POLICY ontology_scope ON public.{table_name}
        AS PERMISSIVE FOR ALL TO PUBLIC
        USING (ontology_id = NULLIF(current_setting('rengu.ontology_id', true), '')::bigint)
        WITH CHECK (ontology_id = NULLIF(current_setting('rengu.ontology_id', true), '')::bigint)
        """
    )
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rengu_ontology_scoped') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.{table_name} TO rengu_ontology_scoped;
                IF EXISTS (SELECT 1 FROM pg_class WHERE relname = '{table_name}_id_seq') THEN
                    GRANT USAGE, SELECT ON SEQUENCE public.{table_name}_id_seq TO rengu_ontology_scoped;
                END IF;
            END IF;
        END $$;
        """
    )


def upgrade():
    # 1. Extend ext_system for 4 focused protocols: http_rest, mcp_client, message_queue, knowledge_graph
    op.add_column("ext_system", sa.Column("protocol", sa.String(32), nullable=False, server_default="http_rest"))
    op.add_column("ext_system", sa.Column("protocol_config_json", postgresql.JSONB(), nullable=True))
    op.add_column("ext_system", sa.Column("auth_cipher", sa.Text(), nullable=True))
    op.add_column("ext_system", sa.Column("network_allowlist_json", postgresql.JSONB(), nullable=True))
    op.add_column("ext_system", sa.Column("data_boundary", sa.String(24), nullable=False, server_default="internal_only"))

    # 2. First-class external operations supporting probe / fetch / action / emit
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.ext_operation (
            id BIGSERIAL PRIMARY KEY,
            ontology_id BIGINT NOT NULL REFERENCES public.ontology_workspace(id) ON DELETE CASCADE,
            sys_id BIGINT NOT NULL REFERENCES public.ext_system(id) ON DELETE CASCADE,
            code VARCHAR(64) NOT NULL,
            name VARCHAR(128) NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            purpose VARCHAR(16) NOT NULL DEFAULT 'fetch',
            protocol_op_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            input_schema JSONB NOT NULL DEFAULT '{}'::jsonb,
            output_schema JSONB NOT NULL DEFAULT '{}'::jsonb,
            request_mapping JSONB NULL,
            response_extract JSONB NULL,
            cache_ttl_s INTEGER NOT NULL DEFAULT 0,
            timeout_ms INTEGER NOT NULL DEFAULT 8000,
            fallback_policy VARCHAR(24) NOT NULL DEFAULT 'return_degraded_null',
            bound_object_types JSONB NOT NULL DEFAULT '[]'::jsonb,
            ai_usage_hint VARCHAR(300) NOT NULL DEFAULT '',
            status VARCHAR(16) NOT NULL DEFAULT 'active',
            lock_version INTEGER NOT NULL DEFAULT 1,
            created_by VARCHAR(64) NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_ext_operation_sys_code UNIQUE (ontology_id, sys_id, code)
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_ext_operation_purpose ON public.ext_operation (ontology_id, purpose, status)")
    _rls("ext_operation")

    # 3. Separate read-only fetch audit table (never pollutes writeback_call / reconcile_task)
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.ext_fetch_audit (
            id BIGSERIAL PRIMARY KEY,
            ontology_id BIGINT NOT NULL REFERENCES public.ontology_workspace(id) ON DELETE CASCADE,
            op_id BIGINT NULL REFERENCES public.ext_operation(id) ON DELETE SET NULL,
            sys_code VARCHAR(64) NOT NULL,
            op_code VARCHAR(64) NOT NULL,
            protocol VARCHAR(32) NOT NULL,
            actor VARCHAR(128) NOT NULL,
            caller_kind VARCHAR(32) NOT NULL,
            trace_id VARCHAR(64) NULL,
            elapsed_ms INTEGER NOT NULL DEFAULT 0,
            from_cache BOOLEAN NOT NULL DEFAULT false,
            status VARCHAR(16) NOT NULL DEFAULT 'ok',
            error_code VARCHAR(64) NULL,
            at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_ext_fetch_audit_at ON public.ext_fetch_audit (ontology_id, at DESC)")
    _rls("ext_fetch_audit")

    # 4. IoTDB & Time-Series + Dynamic Index/Path Pointer extensions
    op.add_column("datasource", sa.Column("tsdb_config_json", postgresql.JSONB(), nullable=True))
    op.add_column("external_read_binding", sa.Column("binding_mode", sa.String(24), nullable=False, server_default="static"))
    op.add_column("external_read_binding", sa.Column("template_spec_json", postgresql.JSONB(), nullable=True))
    op.add_column("link_type", sa.Column("link_mode", sa.String(24), nullable=False, server_default="value_join"))
    op.add_column("link_type", sa.Column("pointer_spec_json", postgresql.JSONB(), nullable=True))
    op.add_column("property", sa.Column("timeseries_spec_json", postgresql.JSONB(), nullable=True))
    op.add_column("action_type", sa.Column("prefetch_enrichments_json", postgresql.JSONB(), nullable=True))


def downgrade():
    op.drop_column("action_type", "prefetch_enrichments_json")
    op.drop_column("property", "timeseries_spec_json")
    op.drop_column("link_type", "pointer_spec_json")
    op.drop_column("link_type", "link_mode")
    op.drop_column("external_read_binding", "template_spec_json")
    op.drop_column("external_read_binding", "binding_mode")
    op.drop_column("datasource", "tsdb_config_json")
    op.execute("DROP TABLE IF EXISTS public.ext_fetch_audit CASCADE")
    op.execute("DROP TABLE IF EXISTS public.ext_operation CASCADE")
    op.drop_column("ext_system", "data_boundary")
    op.drop_column("ext_system", "network_allowlist_json")
    op.drop_column("ext_system", "auth_cipher")
    op.drop_column("ext_system", "protocol_config_json")
    op.drop_column("ext_system", "protocol")
