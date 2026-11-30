"""Sanctioned SECURITY DEFINER procedure for workspace-isolated managed table DDL."""

from alembic import op

revision = "data_0090_managed_table_ddl"
down_revision = "action_0089_edit_ops"
branch_labels = depends_on = None


def upgrade():
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.rengu_provision_managed_table(
            p_table text,
            p_pk_col text,
            p_cols jsonb,
            p_ro_roles text[]
        ) RETURNS void
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
        DECLARE
            v_oid text;
            v_match text[];
            v_col jsonb;
            v_name text;
            v_type text;
            v_idx text;
            v_role text;
        BEGIN
            v_oid := nullif(current_setting('rengu.ontology_id', true), '');
            IF v_oid IS NULL OR v_oid !~ '^[0-9]+$' THEN
                RAISE EXCEPTION 'ontology context is required';
            END IF;
            v_match := regexp_match(p_table, '^ont_m_([0-9]+)_[a-z0-9_]{1,48}$');
            IF v_match IS NULL OR v_match[1] <> v_oid THEN
                RAISE EXCEPTION 'invalid or cross-workspace managed table name: %', p_table;
            END IF;
            IF p_pk_col IS NULL OR p_pk_col !~ '^[a-z][a-z0-9_]{0,61}$' THEN
                RAISE EXCEPTION 'invalid managed primary key column: %', p_pk_col;
            END IF;

            EXECUTE format(
                'CREATE TABLE IF NOT EXISTS public.%I ('
                'id SERIAL PRIMARY KEY, '
                'ontology_id BIGINT NOT NULL, '
                'lock_version INTEGER NOT NULL DEFAULT 1, '
                'created_at TIMESTAMPTZ NOT NULL DEFAULT now(), '
                'updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), '
                'created_by VARCHAR(64)'
                ')',
                p_table
            );

            IF jsonb_typeof(p_cols) <> 'array' THEN
                RAISE EXCEPTION 'p_cols must be a jsonb array';
            END IF;
            FOR v_col IN SELECT * FROM jsonb_array_elements(p_cols) LOOP
                v_name := v_col ->> 'name';
                v_type := v_col ->> 'type';
                IF v_name IS NULL OR v_name !~ '^[a-z][a-z0-9_]{0,61}$' THEN
                    RAISE EXCEPTION 'invalid managed column name: %', v_name;
                END IF;
                IF v_type NOT IN ('TEXT', 'INTEGER', 'VARCHAR(255)', 'NUMERIC(18, 4)', 'BOOLEAN', 'DATE', 'TIMESTAMPTZ', 'JSONB') THEN
                    RAISE EXCEPTION 'unsupported managed column type: %', v_type;
                END IF;
                EXECUTE format('ALTER TABLE public.%I ADD COLUMN IF NOT EXISTS %I %s', p_table, v_name, v_type);
            END LOOP;

            v_idx := format('uq_%s_pk', left(p_table, 52));
            EXECUTE format(
                'CREATE UNIQUE INDEX IF NOT EXISTS %I ON public.%I (ontology_id, %I)',
                v_idx, p_table, p_pk_col
            );
            EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', p_table);
            EXECUTE format('ALTER TABLE public.%I FORCE ROW LEVEL SECURITY', p_table);
            EXECUTE format('DROP POLICY IF EXISTS workspace_isolation ON public.%I', p_table);
            EXECUTE format(
                'CREATE POLICY workspace_isolation ON public.%I '
                'AS PERMISSIVE FOR ALL TO PUBLIC '
                'USING (ontology_id = NULLIF(current_setting(''rengu.ontology_id'', true), '''')::bigint) '
                'WITH CHECK (ontology_id = NULLIF(current_setting(''rengu.ontology_id'', true), '''')::bigint)',
                p_table
            );

            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rengu_ontology_scoped') THEN
                EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.%I TO rengu_ontology_scoped', p_table);
                EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE public.%I TO rengu_ontology_scoped', p_table || '_id_seq');
            END IF;

            IF p_ro_roles IS NOT NULL THEN
                FOREACH v_role IN ARRAY p_ro_roles LOOP
                    IF v_role ~ '^[a-zA-Z_][a-zA-Z0-9_]{0,62}$'
                       AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = v_role) THEN
                        EXECUTE format('GRANT SELECT ON TABLE public.%I TO %I', p_table, v_role);
                    END IF;
                END LOOP;
            END IF;
        END;
        $$;
        """
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.rengu_provision_managed_table(text, text, jsonb, text[]) FROM PUBLIC"
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rengu_ontology_scoped') THEN
                GRANT EXECUTE ON FUNCTION public.rengu_provision_managed_table(text, text, jsonb, text[]) TO rengu_ontology_scoped;
            END IF;
        END $$;
        """
    )


def downgrade():
    op.execute("DROP FUNCTION IF EXISTS public.rengu_provision_managed_table(text, text, jsonb, text[])")
