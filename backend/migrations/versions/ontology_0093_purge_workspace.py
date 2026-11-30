"""Sanctioned full physical workspace purge procedure and purge-aware triggers."""

from alembic import op

revision = "ontology_0093_purge_workspace"
down_revision = "ontology_0092_bitemporal_overlay"
branch_labels = depends_on = None


def upgrade() -> None:
    # 1. Permit append-only DELETE only inside the privileged SECURITY DEFINER workspace purge
    #    for rows belonging to the exact ontology currently being purged.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.append_only_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
          v_purge_id text;
        BEGIN
          IF TG_OP = 'UPDATE' AND NEW IS NOT DISTINCT FROM OLD THEN
            RETURN NEW;
          END IF;
          IF TG_OP = 'DELETE' AND current_user <> 'rengu_ontology_scoped' THEN
            v_purge_id := nullif(current_setting('rengu.workspace_purge_id', true), '');
            IF v_purge_id IS NOT NULL AND v_purge_id ~ '^[0-9]+$' THEN
              IF TG_TABLE_NAME = 'audit_export_row' THEN
                IF EXISTS (
                  SELECT 1 FROM public.audit_log a
                  WHERE a.id = (to_jsonb(OLD) ->> 'audit_id')::bigint
                    AND a.ontology_id = v_purge_id::bigint
                ) THEN
                  RETURN OLD;
                END IF;
              ELSIF (to_jsonb(OLD) ->> 'ontology_id') = v_purge_id THEN
                RETURN OLD;
              END IF;
            END IF;
          END IF;
          RAISE EXCEPTION '% 只追加，不允许 %', TG_TABLE_NAME, TG_OP USING ERRCODE = 'raise_exception';
        END $$
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.metric_input_snapshot_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
          v_purge_id text;
        BEGIN
          IF TG_OP = 'DELETE' AND current_user <> 'rengu_ontology_scoped' THEN
            v_purge_id := nullif(current_setting('rengu.workspace_purge_id', true), '');
            IF v_purge_id IS NOT NULL AND v_purge_id ~ '^[0-9]+$'
               AND (to_jsonb(OLD) ->> 'ontology_id') = v_purge_id THEN
              RETURN OLD;
            END IF;
          END IF;
          RAISE EXCEPTION 'metric execution input is immutable';
        END $$
        """
    )

    # 2. Prevent AFTER DELETE side-effect triggers from re-inserting index/revision/maintenance rows
    #    while a workspace is being purged.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.rengu_catalog_changed() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE old_scope bigint; new_scope bigint; scope_id bigint;
          ignored text[] := ARRAY['updated_at','lock_version'];
        BEGIN
          IF TG_OP = 'DELETE' AND current_user <> 'rengu_ontology_scoped'
             AND nullif(current_setting('rengu.workspace_purge_id', true), '') = (to_jsonb(OLD) ->> 'ontology_id') THEN
            RETURN NULL;
          END IF;
          IF TG_OP='UPDATE' THEN
            IF TG_TABLE_NAME='ontology_resource_index' THEN ignored:=ignored||ARRAY['revision']; END IF;
            IF TG_TABLE_NAME='function' THEN ignored:=ignored||ARRAY['avg_ms','calls_7d']; END IF;
            IF TG_TABLE_NAME IN ('rule','event_type','event_subscription') THEN ignored:=ignored||ARRAY['weekly']; END IF;
            IF TG_TABLE_NAME='datasource' THEN ignored:=ignored||ARRAY['status','last_test','sync_next_run','table_count']; END IF;
            IF (to_jsonb(NEW)-ignored) IS NOT DISTINCT FROM (to_jsonb(OLD)-ignored) THEN RETURN NULL; END IF;
          END IF;
          IF TG_OP <> 'INSERT' THEN old_scope := OLD.ontology_id; END IF;
          IF TG_OP <> 'DELETE' THEN new_scope := NEW.ontology_id; END IF;
          FOR scope_id IN SELECT DISTINCT v FROM unnest(ARRAY[old_scope,new_scope]) AS s(v) WHERE v IS NOT NULL LOOP
            INSERT INTO public.ontology_catalog_revision(ontology_id,revision) VALUES(scope_id,1)
            ON CONFLICT(ontology_id) DO UPDATE SET revision=public.ontology_catalog_revision.revision+1;
          END LOOP;
          RETURN NULL;
        END $$
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.rengu_index_resource() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE item jsonb; title text; search_value text;
        BEGIN
          IF TG_OP = 'DELETE' AND current_user <> 'rengu_ontology_scoped'
             AND nullif(current_setting('rengu.workspace_purge_id', true), '') = (to_jsonb(OLD) ->> 'ontology_id') THEN
            RETURN NULL;
          END IF;
          item := CASE WHEN TG_OP='DELETE' THEN to_jsonb(OLD) ELSE to_jsonb(NEW) END;
          title := COALESCE(item->>'display_name',item->>'title',item->>'name',item->>'code');
          search_value := concat_ws(' ',item->>'code',title,item->>'api',item->>'api_name',item->>'name',item->>'description',item->>'desc');
          IF TG_ARGV[0]='objects' AND TG_OP<>'DELETE' THEN
            search_value := public.rengu_object_search_text((item->>'id')::bigint);
          END IF;
          INSERT INTO public.ontology_resource_index(ontology_id,kind,code,label,search_text,retired)
          VALUES ((item->>'ontology_id')::bigint,TG_ARGV[0],item->>'code',left(title,256),search_value,TG_OP='DELETE')
          ON CONFLICT(ontology_id,kind,code) DO UPDATE SET label=EXCLUDED.label,search_text=EXCLUDED.search_text,
            retired=EXCLUDED.retired,revision=public.ontology_resource_index.revision+1;
          RETURN NULL;
        END $$
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.rengu_index_property() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE parent bigint;
        BEGIN
          IF TG_OP = 'DELETE' AND current_user <> 'rengu_ontology_scoped'
             AND nullif(current_setting('rengu.workspace_purge_id', true), '') = (to_jsonb(OLD) ->> 'ontology_id') THEN
            RETURN NULL;
          END IF;
          FOR parent IN SELECT DISTINCT x FROM unnest(ARRAY[
            CASE WHEN TG_OP<>'INSERT' THEN OLD.object_type_id END,
            CASE WHEN TG_OP<>'DELETE' THEN NEW.object_type_id END]) x WHERE x IS NOT NULL LOOP
            UPDATE public.ontology_resource_index i SET search_text=public.rengu_object_search_text(parent),revision=i.revision+1
            FROM public.object_type o WHERE o.id=parent AND i.ontology_id=o.ontology_id AND i.kind='objects' AND i.code=o.code;
          END LOOP;
          RETURN NULL;
        END $$
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.rengu_invalidate_condition_facts() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE k text; c text; oid bigint;
        BEGIN
          IF TG_OP = 'DELETE' AND current_user <> 'rengu_ontology_scoped'
             AND nullif(current_setting('rengu.workspace_purge_id', true), '') = (to_jsonb(OLD) ->> 'ontology_id') THEN
            RETURN NULL;
          END IF;
          IF TG_OP='DELETE' THEN k:=OLD.kind; c:=OLD.code; oid:=OLD.ontology_id;
          ELSE k:=NEW.kind; c:=NEW.code; oid:=NEW.ontology_id; END IF;
          UPDATE public.condition_observation SET invalidated_at=clock_timestamp(), invalidation_reason='依赖定义已变化'
            WHERE ontology_id=oid AND invalidated_at IS NULL AND id IN (
              SELECT f.observation_id FROM public.condition_maintained_fact f JOIN public.condition_fact_dependency d ON d.fact_id=f.id
              WHERE f.ontology_id=oid AND d.ontology_id=oid AND (d.kind=k OR (k='objects' AND d.kind='objectDefinitions')) AND d.resource_code=c);
          UPDATE public.condition_maintained_fact SET state='pending', due_at=clock_timestamp(), error='依赖定义已变化'
            WHERE ontology_id=oid AND id IN (SELECT fact_id FROM public.condition_fact_dependency
              WHERE ontology_id=oid AND (kind=k OR (k='objects' AND kind='objectDefinitions')) AND resource_code=c);
          IF k IN ('conditions','objects') THEN
            UPDATE public.condition_fact_maintenance SET condition_cursor=0, object_cursor=NULL, scan_complete=false,
              next_run_at=clock_timestamp() WHERE ontology_id=oid AND enabled;
          END IF;
          RETURN NULL;
        END; $$
        """
    )

    # 3. Create the workspace-scoped physical purge procedure.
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

            PERFORM 1 FROM public.ontology_workspace WHERE id = p_ontology_id FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'ontology workspace % not found', p_ontology_id;
            END IF;

            PERFORM pg_catalog.set_config('rengu.workspace_purge_id', p_ontology_id::text, true);
            BEGIN
                -- Remove audit_export_row entries referencing this workspace's audit_log rows.
                IF pg_catalog.to_regclass('public.audit_export_row') IS NOT NULL
                   AND pg_catalog.to_regclass('public.audit_log') IS NOT NULL THEN
                    DELETE FROM public.audit_export_row
                    WHERE audit_id IN (
                        SELECT id FROM public.audit_log WHERE ontology_id = p_ontology_id
                    );
                    GET DIAGNOSTICS v_row_count = ROW_COUNT;
                    v_deleted_rows := v_deleted_rows + v_row_count;
                END IF;

                -- Drop workspace-isolated physical managed object tables (`public.ont_m_<oid>_*`).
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

                -- Discover every platform table in `public` referencing `public.ontology_workspace(id)` via `ontology_id`.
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

                -- Topologically delete child tables before parent tables.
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

                    -- Break nullable FK cycles (e.g. alert.action_run_id <-> action_run.alert_id).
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

                -- Clean up queued/historical Procrastinate jobs belonging to this workspace.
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

                -- Detach workspace from API keys; revoke keys whose only workspace was this one.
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

                -- Remove the workspace master row itself.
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

    op.execute("REVOKE ALL ON FUNCTION public.rengu_purge_workspace(bigint) FROM PUBLIC")
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rengu_ontology_scoped') THEN
                GRANT EXECUTE ON FUNCTION public.rengu_purge_workspace(bigint) TO rengu_ontology_scoped;
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.rengu_purge_workspace(bigint)")
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.append_only_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'UPDATE' AND NEW IS NOT DISTINCT FROM OLD THEN
            RETURN NEW;
          END IF;
          RAISE EXCEPTION '% 只追加，不允许 %', TG_TABLE_NAME, TG_OP USING ERRCODE = 'raise_exception';
        END $$
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.metric_input_snapshot_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'metric execution input is immutable'; END $$
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.rengu_catalog_changed() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE old_scope bigint; new_scope bigint; scope_id bigint;
          ignored text[] := ARRAY['updated_at','lock_version'];
        BEGIN
          IF TG_OP='UPDATE' THEN
            IF TG_TABLE_NAME='ontology_resource_index' THEN ignored:=ignored||ARRAY['revision']; END IF;
            IF TG_TABLE_NAME='function' THEN ignored:=ignored||ARRAY['avg_ms','calls_7d']; END IF;
            IF TG_TABLE_NAME IN ('rule','event_type','event_subscription') THEN ignored:=ignored||ARRAY['weekly']; END IF;
            IF TG_TABLE_NAME='datasource' THEN ignored:=ignored||ARRAY['status','last_test','sync_next_run','table_count']; END IF;
            IF (to_jsonb(NEW)-ignored) IS NOT DISTINCT FROM (to_jsonb(OLD)-ignored) THEN RETURN NULL; END IF;
          END IF;
          IF TG_OP <> 'INSERT' THEN old_scope := OLD.ontology_id; END IF;
          IF TG_OP <> 'DELETE' THEN new_scope := NEW.ontology_id; END IF;
          FOR scope_id IN SELECT DISTINCT v FROM unnest(ARRAY[old_scope,new_scope]) AS s(v) WHERE v IS NOT NULL LOOP
            INSERT INTO public.ontology_catalog_revision(ontology_id,revision) VALUES(scope_id,1)
            ON CONFLICT(ontology_id) DO UPDATE SET revision=public.ontology_catalog_revision.revision+1;
          END LOOP;
          RETURN NULL;
        END $$
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.rengu_index_resource() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE item jsonb; title text; search_value text;
        BEGIN
          item := CASE WHEN TG_OP='DELETE' THEN to_jsonb(OLD) ELSE to_jsonb(NEW) END;
          title := COALESCE(item->>'display_name',item->>'title',item->>'name',item->>'code');
          search_value := concat_ws(' ',item->>'code',title,item->>'api',item->>'api_name',item->>'name',item->>'description',item->>'desc');
          IF TG_ARGV[0]='objects' AND TG_OP<>'DELETE' THEN
            search_value := public.rengu_object_search_text((item->>'id')::bigint);
          END IF;
          INSERT INTO public.ontology_resource_index(ontology_id,kind,code,label,search_text,retired)
          VALUES ((item->>'ontology_id')::bigint,TG_ARGV[0],item->>'code',left(title,256),search_value,TG_OP='DELETE')
          ON CONFLICT(ontology_id,kind,code) DO UPDATE SET label=EXCLUDED.label,search_text=EXCLUDED.search_text,
            retired=EXCLUDED.retired,revision=public.ontology_resource_index.revision+1;
          RETURN NULL;
        END $$
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.rengu_index_property() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE parent bigint;
        BEGIN
          FOR parent IN SELECT DISTINCT x FROM unnest(ARRAY[
            CASE WHEN TG_OP<>'INSERT' THEN OLD.object_type_id END,
            CASE WHEN TG_OP<>'DELETE' THEN NEW.object_type_id END]) x WHERE x IS NOT NULL LOOP
            UPDATE public.ontology_resource_index i SET search_text=public.rengu_object_search_text(parent),revision=i.revision+1
            FROM public.object_type o WHERE o.id=parent AND i.ontology_id=o.ontology_id AND i.kind='objects' AND i.code=o.code;
          END LOOP;
          RETURN NULL;
        END $$
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.rengu_invalidate_condition_facts() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE k text; c text; oid bigint;
        BEGIN
          IF TG_OP='DELETE' THEN k:=OLD.kind; c:=OLD.code; oid:=OLD.ontology_id;
          ELSE k:=NEW.kind; c:=NEW.code; oid:=NEW.ontology_id; END IF;
          UPDATE public.condition_observation SET invalidated_at=clock_timestamp(), invalidation_reason='依赖定义已变化'
            WHERE ontology_id=oid AND invalidated_at IS NULL AND id IN (
              SELECT f.observation_id FROM public.condition_maintained_fact f JOIN public.condition_fact_dependency d ON d.fact_id=f.id
              WHERE f.ontology_id=oid AND d.ontology_id=oid AND (d.kind=k OR (k='objects' AND d.kind='objectDefinitions')) AND d.resource_code=c);
          UPDATE public.condition_maintained_fact SET state='pending', due_at=clock_timestamp(), error='依赖定义已变化'
            WHERE ontology_id=oid AND id IN (SELECT fact_id FROM public.condition_fact_dependency
              WHERE ontology_id=oid AND (kind=k OR (k='objects' AND kind='objectDefinitions')) AND resource_code=c);
          IF k IN ('conditions','objects') THEN
            UPDATE public.condition_fact_maintenance SET condition_cursor=0, object_cursor=NULL, scan_complete=false,
              next_run_at=clock_timestamp() WHERE ontology_id=oid AND enabled;
          END IF;
          RETURN NULL;
        END; $$
        """
    )
