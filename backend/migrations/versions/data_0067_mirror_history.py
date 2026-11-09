"""Retain published mirror states without rewriting existing records."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import make_url

revision = "data_0067_mirror_history"
down_revision = "interfaces_0066_inheritance"
branch_labels = None
depends_on = None


def upgrade():
    def common():
        return [sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
                sa.Column("ontology_id", sa.BigInteger(), sa.ForeignKey("ontology_workspace.id"), nullable=False,
                          server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint")),
                sa.Column("object_code", sa.String(64), nullable=False),
                sa.Column("binding_signature", sa.String(64), nullable=False)]
    op.create_table("mirror_history_snapshot", *common(),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source_digest", sa.String(64), nullable=False),
        sa.Column("definition_digest", sa.String(64), nullable=False),
        sa.Column("source_metadata", JSONB(), nullable=False))
    op.create_index("ix_mirror_history_snapshot_time", "mirror_history_snapshot", ["ontology_id", "object_code", "observed_at", "id"])
    op.create_table("mirror_history_row", *common(),
        sa.Column("source_key", sa.String(512), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("valid_from", sa.BigInteger(), sa.ForeignKey("mirror_history_snapshot.id"), nullable=False),
        sa.Column("valid_to", sa.BigInteger(), sa.ForeignKey("mirror_history_snapshot.id")))
    op.create_index("ix_mirror_history_row_time", "mirror_history_row", ["ontology_id", "object_code", "valid_from", "valid_to"])
    op.create_index("uq_mirror_history_row_open", "mirror_history_row", ["ontology_id", "object_code", "source_key"], unique=True,
                    postgresql_where=sa.text("valid_to IS NULL"))
    for name in ("mirror_history_snapshot", "mirror_history_row"):
        op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY ontology_scope ON {name} USING (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint) WITH CHECK (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)")
        op.execute(f"GRANT SELECT,INSERT,UPDATE,DELETE ON {name} TO rengu_ontology_scoped")
        op.execute(f"GRANT USAGE,SELECT ON SEQUENCE {name}_id_seq TO rengu_ontology_scoped")
    from app.core.config import get_settings
    configured = get_settings().qa_readonly_database_url
    if configured:
        role = make_url(configured).username
        if not role:
            raise RuntimeError("Readonly database role is required")
        quoted = op.get_bind().dialect.identifier_preparer.quote_identifier(role)
        op.execute(f"GRANT SELECT ON mirror_history_snapshot, mirror_history_row TO {quoted}")


def downgrade():
    raise RuntimeError("Retained history cannot be discarded by automatic downgrade")
