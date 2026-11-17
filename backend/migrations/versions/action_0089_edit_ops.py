"""Expand ontology_edit_rule.op CHECK constraint for delete and unlink operations."""

from alembic import op

revision = "action_0089_edit_ops"
down_revision = "qa_0088_assistant_queue"
branch_labels = depends_on = None


def upgrade():
    op.execute(
        """
        DO $$
        DECLARE
            cname text;
        BEGIN
            FOR cname IN
                SELECT c.conname
                FROM pg_constraint c
                JOIN pg_class t ON t.oid = c.conrelid
                JOIN pg_namespace n ON n.oid = t.relnamespace
                WHERE n.nspname = 'public'
                  AND t.relname = 'ontology_edit_rule'
                  AND c.contype = 'c'
                  AND pg_get_constraintdef(c.oid) LIKE '%modify%'
            LOOP
                EXECUTE format('ALTER TABLE public.ontology_edit_rule DROP CONSTRAINT %I', cname);
            END LOOP;
            ALTER TABLE public.ontology_edit_rule
                ADD CONSTRAINT editop CHECK (op IN ('modify', 'create', 'delete', 'link', 'unlink', 'function'));
        END $$;
        """
    )


def downgrade():
    raise RuntimeError("本体动作编辑操作约束不支持回退")
