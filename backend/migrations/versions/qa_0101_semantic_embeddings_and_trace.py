"""Wave 1/2 M-2: Persistent pgvector semantic embeddings + BuildMessage.trace + AssistantProgress.detail."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "qa_0101_embeddings_trace"
down_revision = "platform_0100_security_hardening"
branch_labels = depends_on = None


def upgrade():
    # 1. AgentTrace persistence columns for Build Assistant messages and queue progress
    op.add_column("ontology_build_message", sa.Column("trace", postgresql.JSONB(), nullable=True))
    op.add_column("assistant_message_progress", sa.Column("detail", postgresql.JSONB(), nullable=True))

    # 2. Persistent semantic embedding store (PG17 pgvector + RLS workspace isolation)
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.qa_semantic_embedding (
            id BIGSERIAL PRIMARY KEY,
            ontology_id BIGINT NOT NULL REFERENCES public.ontology_workspace(id) ON DELETE CASCADE,
            namespace VARCHAR(32) NOT NULL,
            entity_key VARCHAR(160) NOT NULL,
            model_key VARCHAR(128) NOT NULL,
            text_hash VARCHAR(64) NOT NULL,
            content_preview TEXT NOT NULL DEFAULT '',
            embedding_json JSONB NOT NULL,
            dim INTEGER NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_qa_sem_embed UNIQUE (ontology_id, namespace, entity_key, model_key)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_qa_sem_embed_scope ON public.qa_semantic_embedding (ontology_id, namespace, model_key)"
    )
    # Add native pgvector column when extension is available (zero crash if RDS lacks vector privilege)
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector') THEN
                ALTER TABLE public.qa_semantic_embedding ADD COLUMN IF NOT EXISTS embedding vector;
            END IF;
        END $$;
        """
    )
    op.execute("ALTER TABLE public.qa_semantic_embedding ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.qa_semantic_embedding FORCE ROW LEVEL SECURITY")
    op.execute("DROP POLICY IF EXISTS ontology_scope ON public.qa_semantic_embedding")
    op.execute(
        """
        CREATE POLICY ontology_scope ON public.qa_semantic_embedding
        AS PERMISSIVE FOR ALL TO PUBLIC
        USING (ontology_id = NULLIF(current_setting('rengu.ontology_id', true), '')::bigint)
        WITH CHECK (ontology_id = NULLIF(current_setting('rengu.ontology_id', true), '')::bigint)
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rengu_ontology_scoped') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.qa_semantic_embedding TO rengu_ontology_scoped;
                GRANT USAGE, SELECT ON SEQUENCE public.qa_semantic_embedding_id_seq TO rengu_ontology_scoped;
            END IF;
        END $$;
        """
    )


def downgrade():
    op.execute("DROP TABLE IF EXISTS public.qa_semantic_embedding CASCADE")
    op.drop_column("assistant_message_progress", "detail")
    op.drop_column("ontology_build_message", "trace")
