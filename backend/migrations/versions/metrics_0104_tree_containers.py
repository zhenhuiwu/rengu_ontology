"""Wave 5 M-5: Metric Tree, Metric Network, Metric Containers & Cross-Container Linkages."""

from alembic import op

revision = "metrics_0104_tree_containers"
down_revision = "ext_0103_connectors_iotdb"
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
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.metric_container (
            id BIGSERIAL PRIMARY KEY,
            ontology_id BIGINT NOT NULL REFERENCES public.ontology_workspace(id) ON DELETE CASCADE,
            code VARCHAR(64) NOT NULL,
            name VARCHAR(128) NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            owner VARCHAR(64) NOT NULL DEFAULT '',
            bound_object_types JSONB NOT NULL DEFAULT '[]'::jsonb,
            headline_metric_codes JSONB NOT NULL DEFAULT '[]'::jsonb,
            default_layout VARCHAR(16) NOT NULL DEFAULT 'tree',
            position_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            status VARCHAR(16) NOT NULL DEFAULT 'active',
            seq INTEGER NOT NULL DEFAULT 0,
            lock_version INTEGER NOT NULL DEFAULT 1,
            created_by VARCHAR(64) NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_metric_container_code UNIQUE (ontology_id, code)
        )
        """
    )
    _rls("metric_container")

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.metric_container_item (
            id BIGSERIAL PRIMARY KEY,
            ontology_id BIGINT NOT NULL REFERENCES public.ontology_workspace(id) ON DELETE CASCADE,
            container_id BIGINT NOT NULL REFERENCES public.metric_container(id) ON DELETE CASCADE,
            metric_code VARCHAR(64) NOT NULL,
            role VARCHAR(16) NOT NULL DEFAULT 'core',
            seq INTEGER NOT NULL DEFAULT 0,
            CONSTRAINT uq_metric_container_item UNIQUE (ontology_id, container_id, metric_code)
        )
        """
    )
    _rls("metric_container_item")

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.metric_relation (
            id BIGSERIAL PRIMARY KEY,
            ontology_id BIGINT NOT NULL REFERENCES public.ontology_workspace(id) ON DELETE CASCADE,
            code VARCHAR(64) NOT NULL,
            from_metric_code VARCHAR(64) NOT NULL,
            to_metric_code VARCHAR(64) NOT NULL,
            relation_kind VARCHAR(24) NOT NULL DEFAULT 'decomposes_into',
            operator VARCHAR(16) NOT NULL DEFAULT '',
            polarity VARCHAR(16) NOT NULL DEFAULT 'positive',
            weight NUMERIC(8, 4) NULL,
            expression_note VARCHAR(300) NOT NULL DEFAULT '',
            auto_derived BOOLEAN NOT NULL DEFAULT false,
            status VARCHAR(16) NOT NULL DEFAULT 'active',
            created_by VARCHAR(64) NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_metric_relation_edge UNIQUE (ontology_id, from_metric_code, to_metric_code, relation_kind)
        )
        """
    )
    _rls("metric_relation")

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.metric_container_link (
            id BIGSERIAL PRIMARY KEY,
            ontology_id BIGINT NOT NULL REFERENCES public.ontology_workspace(id) ON DELETE CASCADE,
            code VARCHAR(64) NOT NULL,
            from_container_id BIGINT NOT NULL REFERENCES public.metric_container(id) ON DELETE CASCADE,
            to_container_id BIGINT NOT NULL REFERENCES public.metric_container(id) ON DELETE CASCADE,
            link_kind VARCHAR(32) NOT NULL DEFAULT 'upstream_supply',
            label VARCHAR(128) NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            polarity VARCHAR(16) NOT NULL DEFAULT 'positive',
            status VARCHAR(16) NOT NULL DEFAULT 'active',
            created_by VARCHAR(64) NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_metric_container_link UNIQUE (ontology_id, from_container_id, to_container_id, link_kind)
        )
        """
    )
    _rls("metric_container_link")


def downgrade():
    op.execute("DROP TABLE IF EXISTS public.metric_container_link CASCADE")
    op.execute("DROP TABLE IF EXISTS public.metric_relation CASCADE")
    op.execute("DROP TABLE IF EXISTS public.metric_container_item CASCADE")
    op.execute("DROP TABLE IF EXISTS public.metric_container CASCADE")
