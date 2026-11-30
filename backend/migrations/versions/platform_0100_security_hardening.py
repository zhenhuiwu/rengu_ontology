"""Wave 0 M-1: Protect default workspace in rengu_purge_workspace and prevent managed table index truncation collisions."""

from alembic import op

revision = "platform_0100_security_hardening"
down_revision = "versioning_0099_working_saves"
branch_labels = depends_on = None


def upgrade():
    # 1. Fix B-03: hash-suffixed unique index name prevents silent truncation collisions on long managed table names.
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

            v_idx := format('uq_%s_%s_pk', left(p_table, 40), substr(md5(p_table), 1, 8));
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

    # 2. Fix S-06: refuse purging default workspace inside the SECURITY DEFINER purge procedure itself.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.rengu_purge_workspace(p_ontology_id bigint)
        RETURNS jsonb
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
        DECLARE
            v_scope text;
            v_is_default boolean;
            v_remaining oid[];
            v_next_remaining oid[];
            v_broken_fks oid[] := ARRAY[]::oid[];
            v_oid oid;
            v_tbl text;
            v_col text;
            v_fk_oid oid;
            v_progress boolean;
            v_cycle_broke boolean;
            v_row_count bigint;
            v_deleted_rows bigint := 0;
            v_deleted_tables integer := 0;
            v_dropped_tables text[] := ARRAY[]::text[];
            v_updated_api_keys bigint := 0;
            v_deleted_jobs bigint := 0;
            v_remaining_names text;
        BEGIN
            IF p_ontology_id IS NULL OR p_ontology_id <= 0 THEN
                RAISE EXCEPTION 'invalid ontology_id';
            END IF;
            v_scope := nullif(current_setting('rengu.ontology_id', true), '');
            IF v_scope IS NULL OR v_scope <> p_ontology_id::text THEN
                RAISE EXCEPTION 'ontology scope mismatch for workspace purge';
            END IF;
            IF NOT pg_catalog.pg_try_advisory_xact_lock(
                pg_catalog.hashtextextended('ontology-lifecycle:' || p_ontology_id::text, 0)
            ) THEN
                RAISE EXCEPTION 'workspace lifecycle lock is busy';
            END IF;

            SELECT is_default INTO v_is_default
            FROM public.ontology_workspace
            WHERE id = p_ontology_id
            FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'ontology workspace % not found', p_ontology_id;
            END IF;
            IF COALESCE(v_is_default, false) THEN
                RAISE EXCEPTION 'default ontology workspace % cannot be purged', p_ontology_id;
            END IF;

            PERFORM pg_catalog.set_config('rengu.workspace_purge_id', p_ontology_id::text, true);
            BEGIN
                IF pg_catalog.to_regclass('public.audit_export_row') IS NOT NULL
                   AND pg_catalog.to_regclass('public.audit_log') IS NOT NULL THEN
                    DELETE FROM public.audit_export_row
                    WHERE audit_id IN (
                        SELECT id FROM public.audit_log WHERE ontology_id = p_ontology_id
                    );
                    GET DIAGNOSTICS v_row_count = ROW_COUNT;
                    v_deleted_rows := v_deleted_rows + v_row_count;
                END IF;

                FOR v_tbl IN
                    SELECT c.relname
                    FROM pg_catalog.pg_class c
                    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public'
                      AND c.relkind IN ('r', 'p')
                      AND c.relname ~ ('^ont_m_' || p_ontology_id::text || '_[a-z0-9_]{1,48}$')
                    ORDER BY c.relname
                LOOP
                    EXECUTE format('DROP TABLE IF EXISTS public.%I CASCADE', v_tbl);
                    v_dropped_tables := array_append(v_dropped_tables, v_tbl);
                END LOOP;

                SELECT COALESCE(array_agg(c.oid ORDER BY c.relname), ARRAY[]::oid[])
                INTO v_remaining
                FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relkind IN ('r', 'p')
                  AND c.relname <> 'ontology_workspace'
                  AND NOT c.relispartition
                  AND EXISTS (
                      SELECT 1
                      FROM pg_catalog.pg_constraint con
                      JOIN pg_catalog.pg_attribute a
                        ON a.attrelid = con.conrelid
                       AND a.attnum = con.conkey[1]
                      WHERE con.contype = 'f'
                        AND con.conrelid = c.oid
                        AND con.confrelid = 'public.ontology_workspace'::regclass
                        AND array_length(con.conkey, 1) = 1
                        AND a.attname = 'ontology_id'
                        AND NOT a.attisdropped
                  );

                WHILE COALESCE(array_length(v_remaining, 1), 0) > 0 LOOP
                    v_progress := false;
                    v_next_remaining := ARRAY[]::oid[];

                    FOREACH v_oid IN ARRAY v_remaining LOOP
                        IF NOT EXISTS (
                            SELECT 1
                            FROM pg_catalog.pg_constraint con
                            WHERE con.contype = 'f'
                              AND con.confrelid = v_oid
                              AND con.conrelid <> v_oid
                              AND con.conrelid = ANY(v_remaining)
                              AND NOT (con.oid = ANY(v_broken_fks))
                        ) THEN
                            SELECT c.relname INTO v_tbl FROM pg_catalog.pg_class c WHERE c.oid = v_oid;
                            EXECUTE format('DELETE FROM public.%I WHERE ontology_id = $1', v_tbl)
                            USING p_ontology_id;
                            GET DIAGNOSTICS v_row_count = ROW_COUNT;
                            v_deleted_rows := v_deleted_rows + v_row_count;
                            v_deleted_tables := v_deleted_tables + 1;
                            v_progress := true;
                        ELSE
                            v_next_remaining := array_append(v_next_remaining, v_oid);
                        END IF;
                    END LOOP;

                    v_remaining := v_next_remaining;

                    IF NOT v_progress AND COALESCE(array_length(v_remaining, 1), 0) > 0 THEN
                        v_cycle_broke := false;
                        FOR v_fk_oid, v_tbl, v_col IN
                            SELECT con.oid, c.relname, a.attname
                            FROM pg_catalog.pg_constraint con
                            JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
                            JOIN pg_catalog.pg_attribute a
                              ON a.attrelid = con.conrelid
                             AND a.attnum = con.conkey[1]
                            WHERE con.contype = 'f'
                              AND con.conrelid = ANY(v_remaining)
                              AND con.confrelid = ANY(v_remaining)
                              AND con.conrelid <> con.confrelid
                              AND NOT (con.oid = ANY(v_broken_fks))
                              AND array_length(con.conkey, 1) = 1
                              AND NOT a.attnotnull
                              AND NOT EXISTS (
                                  SELECT 1
                                  FROM pg_catalog.pg_trigger t
                                  JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid
                                  WHERE t.tgrelid = con.conrelid
                                    AND NOT t.tgisinternal
                                    AND p.proname IN ('append_only_guard', 'metric_input_snapshot_immutable')
                              )
                            ORDER BY c.relname, a.attname
                        LOOP
                            EXECUTE format(
                                'UPDATE public.%I SET %I = NULL WHERE ontology_id = $1 AND %I IS NOT NULL',
                                v_tbl, v_col, v_col
                            ) USING p_ontology_id;
                            v_broken_fks := array_append(v_broken_fks, v_fk_oid);
                            v_cycle_broke := true;
                        END LOOP;

                        IF NOT v_cycle_broke THEN
                            SELECT string_agg(c.relname, ', ' ORDER BY c.relname)
                            INTO v_remaining_names
                            FROM pg_catalog.pg_class c
                            WHERE c.oid = ANY(v_remaining);
                            RAISE EXCEPTION 'cannot break FK cycle while purging workspace %: %',
                                p_ontology_id, v_remaining_names;
                        END IF;
                    END IF;
                END LOOP;

                IF pg_catalog.to_regclass('public.procrastinate_jobs') IS NOT NULL THEN
                    IF pg_catalog.to_regclass('public.procrastinate_events') IS NOT NULL THEN
                        DELETE FROM public.procrastinate_events
                        WHERE job_id IN (
                            SELECT id
                            FROM public.procrastinate_jobs
                            WHERE jsonb_typeof(args) = 'object'
                              AND args ->> 'ontology_id' = p_ontology_id::text
                        );
                    END IF;
                    DELETE FROM public.procrastinate_jobs
                    WHERE jsonb_typeof(args) = 'object'
                      AND args ->> 'ontology_id' = p_ontology_id::text;
                    GET DIAGNOSTICS v_deleted_jobs = ROW_COUNT;
                END IF;

                IF pg_catalog.to_regclass('public.api_key') IS NOT NULL THEN
                    UPDATE public.api_key
                    SET ontology_ids = COALESCE(
                            (
                                SELECT jsonb_agg(elem)
                                FROM jsonb_array_elements(ontology_ids) AS elem
                                WHERE elem <> to_jsonb(p_ontology_id)
                            ),
                            '[]'::jsonb
                        ),
                        revoked_at = CASE
                            WHEN revoked_at IS NULL AND NOT EXISTS (
                                SELECT 1
                                FROM jsonb_array_elements(ontology_ids) AS elem
                                WHERE elem <> to_jsonb(p_ontology_id)
                            ) THEN now()
                            ELSE revoked_at
                        END,
                        revoked_by = CASE
                            WHEN revoked_at IS NULL AND NOT EXISTS (
                                SELECT 1
                                FROM jsonb_array_elements(ontology_ids) AS elem
                                WHERE elem <> to_jsonb(p_ontology_id)
                            ) THEN 'workspace-purge'
                            ELSE revoked_by
                        END,
                        updated_at = now(),
                        lock_version = lock_version + 1
                    WHERE jsonb_typeof(ontology_ids) = 'array'
                      AND ontology_ids @> jsonb_build_array(p_ontology_id);
                    GET DIAGNOSTICS v_updated_api_keys = ROW_COUNT;
                END IF;

                DELETE FROM public.ontology_workspace WHERE id = p_ontology_id;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'ontology workspace % disappeared during purge', p_ontology_id;
                END IF;
            EXCEPTION WHEN OTHERS THEN
                PERFORM pg_catalog.set_config('rengu.workspace_purge_id', '', true);
                RAISE;
            END;

            PERFORM pg_catalog.set_config('rengu.workspace_purge_id', '', true);
            RETURN jsonb_build_object(
                'ontologyId', p_ontology_id,
                'deletedTables', v_deleted_tables,
                'deletedRows', v_deleted_rows,
                'droppedManagedTables', to_jsonb(v_dropped_tables),
                'updatedApiKeys', v_updated_api_keys,
                'deletedQueueJobs', v_deleted_jobs
            );
        END;
        $$;
        """
    )
    op.execute("REVOKE ALL ON FUNCTION public.rengu_provision_managed_table(text, text, jsonb, text[]) FROM PUBLIC")
    op.execute("REVOKE ALL ON FUNCTION public.rengu_purge_workspace(bigint) FROM PUBLIC")
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rengu_ontology_scoped') THEN
                GRANT EXECUTE ON FUNCTION public.rengu_provision_managed_table(text, text, jsonb, text[]) TO rengu_ontology_scoped;
                GRANT EXECUTE ON FUNCTION public.rengu_purge_workspace(bigint) TO rengu_ontology_scoped;
            END IF;
        END $$;
        """
    )


def downgrade():
    # Safe no-op downgrade; prior migration definitions remain compatible.
    pass
