"""Unified Writeback Overlay and Bi-Temporal Object Instance Version Ledger."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import make_url

revision = "ontology_0092_bitemporal_overlay"
down_revision = "data_0091_mirror_perf_indexes"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "ontology_writeback_overlay",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "ontology_id",
            sa.BigInteger(),
            sa.ForeignKey("ontology_workspace.id"),
            nullable=False,
            server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint"),
        ),
        sa.Column("object_code", sa.String(64), nullable=False),
        sa.Column("object_pk", sa.String(256), nullable=False),
        sa.Column("storage_kind", sa.String(24), nullable=False, server_default="local"),
        sa.Column("op", sa.String(24), nullable=False),
        sa.Column("field_values", JSONB(), nullable=False),
        sa.Column("base_values", JSONB(), nullable=False),
        sa.Column("action_type_code", sa.String(64), nullable=True),
        sa.Column("action_run_code", sa.String(64), nullable=True),
        sa.Column("actor_code", sa.String(128), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "ontology_id",
            "object_code",
            "object_pk",
            name="uq_ontology_writeback_overlay_ontology_id_object_code_object_pk",
        ),
    )
    op.create_index(
        "ix_ontology_writeback_overlay_lookup",
        "ontology_writeback_overlay",
        ["ontology_id", "object_code", "updated_at"],
    )

    op.create_table(
        "ontology_bitemporal_version",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "ontology_id",
            sa.BigInteger(),
            sa.ForeignKey("ontology_workspace.id"),
            nullable=False,
            server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint"),
        ),
        sa.Column("object_code", sa.String(64), nullable=False),
        sa.Column("object_pk", sa.String(256), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("changed_fields", JSONB(), nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source_kind", sa.String(32), nullable=False),
        sa.Column("op", sa.String(24), nullable=False),
        sa.Column("action_type_code", sa.String(64), nullable=True),
        sa.Column("source_ref", sa.String(128), nullable=True),
        sa.Column("actor_code", sa.String(128), nullable=True),
    )
    op.create_index(
        "uq_ontology_bitemporal_open",
        "ontology_bitemporal_version",
        ["ontology_id", "object_code", "object_pk"],
        unique=True,
        postgresql_where=sa.text("valid_to IS NULL"),
    )
    op.create_index(
        "ix_ontology_bitemporal_asof",
        "ontology_bitemporal_version",
        ["ontology_id", "object_code", "is_deleted", "valid_from", "valid_to"],
    )
    op.create_index(
        "ix_ontology_bitemporal_pk",
        "ontology_bitemporal_version",
        ["ontology_id", "object_code", "object_pk", "valid_from"],
    )
    op.create_index(
        "ix_ontology_bitemporal_recent",
        "ontology_bitemporal_version",
        ["ontology_id", "object_code", "recorded_at", "id"],
    )

    for name in ("ontology_writeback_overlay", "ontology_bitemporal_version"):
        op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY ontology_scope ON {name} "
            f"USING (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint) "
            f"WITH CHECK (ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)"
        )
        op.execute(
            f"""
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rengu_ontology_scoped') THEN
                    EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON {name} TO rengu_ontology_scoped';
                    EXECUTE 'GRANT USAGE, SELECT ON SEQUENCE {name}_id_seq TO rengu_ontology_scoped';
                END IF;
            END $$;
            """
        )

    from app.core.config import get_settings

    configured = get_settings().qa_readonly_database_url
    if configured:
        role = make_url(configured).username
        if not role:
            raise RuntimeError("Readonly database role is required")
        quoted = op.get_bind().dialect.identifier_preparer.quote_identifier(role)
        op.execute(f"GRANT SELECT ON ontology_writeback_overlay, ontology_bitemporal_version TO {quoted}")


def downgrade():
    raise RuntimeError("Retained bi-temporal history cannot be discarded by automatic downgrade")
