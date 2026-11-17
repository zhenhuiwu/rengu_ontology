"""Record consumed event identities; sequence allocation is not commit order."""

import sqlalchemy as sa
from alembic import op

revision = "qa_0077_event_consumption"
down_revision = "qa_0076_resource_properties"
branch_labels = depends_on = None


def upgrade():
    op.create_table("qa_goal_event_seen",
        sa.Column("id",sa.BigInteger(),sa.Identity(),primary_key=True),
        sa.Column("ontology_id",sa.BigInteger(),sa.ForeignKey("ontology_workspace.id"),nullable=False,
                  server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint")),
        sa.Column("source",sa.String(16),nullable=False),
        sa.Column("source_id",sa.BigInteger(),nullable=False),
        sa.Column("observed_at",sa.DateTime(timezone=True),nullable=False),
        sa.UniqueConstraint("ontology_id","source","source_id"))
    op.create_index("ix_qa_goal_event_seen_ontology_id","qa_goal_event_seen",["ontology_id"])
    op.execute("ALTER TABLE qa_goal_event_seen ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE qa_goal_event_seen FORCE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY ontology_scope ON qa_goal_event_seen USING "
               "(ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint) WITH CHECK "
               "(ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)")
    op.execute("GRANT SELECT,INSERT ON qa_goal_event_seen TO rengu_ontology_scoped")
    op.execute("GRANT USAGE,SELECT ON SEQUENCE qa_goal_event_seen_id_seq TO rengu_ontology_scoped")


def downgrade():
    raise RuntimeError("Event consumption identities must not be discarded or replayed")
