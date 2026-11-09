"""Keep persistent evaluation conversations outside the interactive history list."""

import sqlalchemy as sa
from alembic import op

revision = "qa_0065_session_origin"
down_revision = "gap_0064_four_capabilities"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("qa_session", sa.Column("origin", sa.String(12), nullable=False, server_default="user"))
    op.create_check_constraint("qa_session_origin", "qa_session", "origin IN ('user','evaluation')")
    op.execute("""
        UPDATE qa_session AS conversation SET origin='evaluation'
        WHERE EXISTS (
            SELECT 1 FROM qa_eval_run AS evaluation
            CROSS JOIN LATERAL jsonb_each(
                CASE WHEN jsonb_typeof(evaluation.execution_context->'scenarioProgress')='object'
                     THEN evaluation.execution_context->'scenarioProgress' ELSE '{}'::jsonb END
            ) AS scenario
            WHERE evaluation.ontology_id=conversation.ontology_id
              AND scenario.value->>'sessionId'=conversation.code
        )
    """)
    op.create_index("ix_qa_session_interactive_owner", "qa_session", ["ontology_id", "owner_id", "last_at", "code"],
                    postgresql_where=sa.text("origin='user'"))


def downgrade():
    op.drop_index("ix_qa_session_interactive_owner", table_name="qa_session")
    op.drop_constraint("qa_session_origin", "qa_session", type_="check")
    op.drop_column("qa_session", "origin")
