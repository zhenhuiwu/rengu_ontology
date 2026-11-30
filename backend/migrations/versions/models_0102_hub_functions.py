"""Wave 3 M-3: Unified Model Hub (ml_model_endpoint, ml_model_route), Function Evals, Derived Properties."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "models_0102_hub_functions"
down_revision = "qa_0101_embeddings_trace"
branch_labels = depends_on = None


def _enable_workspace_rls(table_name: str, *, allow_platform_null: bool = False) -> None:
    op.execute(f"ALTER TABLE public.{table_name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{table_name} FORCE ROW LEVEL SECURITY")
    op.execute(f"DROP POLICY IF EXISTS ontology_scope ON public.{table_name}")
    if allow_platform_null:
        op.execute(
            f"""
            CREATE POLICY ontology_scope ON public.{table_name}
            AS PERMISSIVE FOR ALL TO PUBLIC
            USING (
                ontology_id IS NULL
                OR ontology_id = NULLIF(current_setting('rengu.ontology_id', true), '')::bigint
            )
            WITH CHECK (
                ontology_id IS NULL
                OR ontology_id = NULLIF(current_setting('rengu.ontology_id', true), '')::bigint
            )
            """
        )
    else:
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
    # 1. Unified Model Hub registry (platform-shared + workspace-private)
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.ml_model_endpoint (
            id BIGSERIAL PRIMARY KEY,
            code VARCHAR(64) NOT NULL,
            model_key VARCHAR(128) NOT NULL,
            name VARCHAR(128) NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            scope VARCHAR(16) NOT NULL DEFAULT 'ontology',
            ontology_id BIGINT NULL REFERENCES public.ontology_workspace(id) ON DELETE CASCADE,
            model_kind VARCHAR(32) NOT NULL,
            adapter_type VARCHAR(32) NOT NULL,
            provider VARCHAR(64) NOT NULL DEFAULT '',
            base_url VARCHAR(512) NOT NULL,
            model_name VARCHAR(160) NOT NULL DEFAULT '',
            capabilities_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            adapter_config_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            auth_type VARCHAR(32) NOT NULL DEFAULT 'none',
            auth_header VARCHAR(64) NOT NULL DEFAULT 'Authorization',
            auth_cipher TEXT NULL,
            network_allowlist_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            data_boundary VARCHAR(24) NOT NULL DEFAULT 'internal_only',
            fallback_model_key VARCHAR(128) NULL,
            health_status VARCHAR(16) NOT NULL DEFAULT 'unknown',
            last_latency_ms INTEGER NULL,
            last_checked_at TIMESTAMPTZ NULL,
            last_error VARCHAR(300) NULL,
            status VARCHAR(16) NOT NULL DEFAULT 'active',
            lock_version INTEGER NOT NULL DEFAULT 1,
            created_by VARCHAR(64) NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_ml_model_key_scope ON public.ml_model_endpoint (COALESCE(ontology_id, 0), model_key)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_ml_model_kind ON public.ml_model_endpoint (ontology_id, model_kind, status)"
    )
    _enable_workspace_rls("ml_model_endpoint", allow_platform_null=True)

    # 2. Model routing profiles (default slots: qa, ontology, fast, reasoning, vision, embedding, rerank)
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.ml_model_route (
            id BIGSERIAL PRIMARY KEY,
            ontology_id BIGINT NULL REFERENCES public.ontology_workspace(id) ON DELETE CASCADE,
            slot VARCHAR(32) NOT NULL,
            primary_model_key VARCHAR(128) NOT NULL,
            fallback_model_keys_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            policy_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            lock_version INTEGER NOT NULL DEFAULT 1,
            created_by VARCHAR(64) NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_ml_model_route_slot ON public.ml_model_route (COALESCE(ontology_id, 0), slot)"
    )
    _enable_workspace_rls("ml_model_route", allow_platform_null=True)

    # 3. Function-Backed Derived Property value cache / materialization table
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.object_derived_value (
            id BIGSERIAL PRIMARY KEY,
            ontology_id BIGINT NOT NULL REFERENCES public.ontology_workspace(id) ON DELETE CASCADE,
            object_type_code VARCHAR(64) NOT NULL,
            object_pk VARCHAR(255) NOT NULL,
            property_api VARCHAR(64) NOT NULL,
            fn_code VARCHAR(64) NOT NULL,
            fn_version VARCHAR(32) NOT NULL,
            value_json JSONB NULL,
            computed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at TIMESTAMPTZ NULL,
            CONSTRAINT uq_object_derived_value UNIQUE (ontology_id, object_type_code, object_pk, property_api)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_object_derived_lookup ON public.object_derived_value (ontology_id, object_type_code, property_api)"
    )
    _enable_workspace_rls("object_derived_value", allow_platform_null=False)

    # 4. Lightweight AIP Evals tables for Functions
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.fn_eval_case (
            id BIGSERIAL PRIMARY KEY,
            ontology_id BIGINT NOT NULL REFERENCES public.ontology_workspace(id) ON DELETE CASCADE,
            function_code VARCHAR(64) NOT NULL,
            name VARCHAR(128) NOT NULL,
            input_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            expected_json JSONB NULL,
            assertion_rule_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            tags_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            lock_version INTEGER NOT NULL DEFAULT 1,
            created_by VARCHAR(64) NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_fn_eval_case_fn ON public.fn_eval_case (ontology_id, function_code)")
    _enable_workspace_rls("fn_eval_case", allow_platform_null=False)

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.fn_eval_run (
            id BIGSERIAL PRIMARY KEY,
            ontology_id BIGINT NOT NULL REFERENCES public.ontology_workspace(id) ON DELETE CASCADE,
            code VARCHAR(64) NOT NULL,
            function_code VARCHAR(64) NOT NULL,
            function_version VARCHAR(32) NOT NULL,
            model_key VARCHAR(128) NULL,
            total_cases INTEGER NOT NULL DEFAULT 0,
            passed_cases INTEGER NOT NULL DEFAULT 0,
            pass_rate NUMERIC(6, 4) NOT NULL DEFAULT 0,
            avg_score NUMERIC(6, 4) NOT NULL DEFAULT 0,
            p95_ms INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            results_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            created_by VARCHAR(64) NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_fn_eval_run_fn ON public.fn_eval_run (ontology_id, function_code, id DESC)")
    _enable_workspace_rls("fn_eval_run", allow_platform_null=False)

    # 5. Extend `property` with optional `derivation_json` for Function-Backed / Live Derived Properties
    op.add_column("property", sa.Column("derivation_json", postgresql.JSONB(), nullable=True))


def downgrade():
    op.drop_column("property", "derivation_json")
    op.execute("DROP TABLE IF EXISTS public.fn_eval_run CASCADE")
    op.execute("DROP TABLE IF EXISTS public.fn_eval_case CASCADE")
    op.execute("DROP TABLE IF EXISTS public.object_derived_value CASCADE")
    op.execute("DROP TABLE IF EXISTS public.ml_model_route CASCADE")
    op.execute("DROP TABLE IF EXISTS public.ml_model_endpoint CASCADE")
