"""Independent office assets, tickets, and transactionally idempotent receipts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "office_0072_maintenance"
down_revision = "qa_0071_quality_triggers"
branch_labels = None
depends_on = None


def common(code=False):
    columns = [
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "ontology_id",
            sa.BigInteger(),
            sa.ForeignKey("ontology_workspace.id"),
            nullable=False,
            server_default=sa.text("NULLIF(current_setting('rengu.ontology_id',true),'')::bigint"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.String(64)),
        sa.Column("is_seed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("lock_version", sa.Integer(), nullable=False, server_default="1"),
    ]
    if code:
        columns.extend(
            [sa.Column("code", sa.String(64), nullable=False), sa.UniqueConstraint("ontology_id", "code")]
        )
    return columns


def upgrade():
    op.create_table("office_profile", *common(), sa.UniqueConstraint("ontology_id"))
    op.create_table(
        "office_asset",
        *common(True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("location", sa.String(200), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("archived", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "office_ticket",
        *common(True),
        sa.Column("asset_id", sa.BigInteger(), sa.ForeignKey("office_asset.id"), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("priority", sa.String(16), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("assignee", sa.String(64)),
        sa.Column("repair_report", sa.Text(), nullable=False),
        sa.Column("reported_by", sa.String(64)),
        sa.Column("accepted_by", sa.String(64)),
        sa.Column("accepted_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "uq_office_ticket_active_asset",
        "office_ticket",
        ["ontology_id", "asset_id"],
        unique=True,
        postgresql_where=sa.text("status NOT IN ('closed','cancelled')"),
    )
    op.create_table(
        "office_operation",
        *common(True),
        sa.Column("request_key", sa.String(64), nullable=False),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("operation", sa.String(32), nullable=False),
        sa.Column("request", JSONB(), nullable=False),
        sa.Column("result", JSONB(), nullable=False),
        sa.UniqueConstraint("ontology_id", "request_key"),
    )
    for table in ("office_profile", "office_asset", "office_ticket", "office_operation"):
        op.create_index(f"ix_{table}_ontology_id", table, ["ontology_id"])
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY ontology_scope ON {table} USING "
            "(ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint) WITH CHECK "
            "(ontology_id=NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)"
        )
        op.execute(f"GRANT SELECT,INSERT,UPDATE,DELETE ON {table} TO rengu_ontology_scoped")
        op.execute(f"GRANT USAGE,SELECT ON SEQUENCE {table}_id_seq TO rengu_ontology_scoped")


def downgrade():
    raise RuntimeError("Office work orders and receipts must be retained")
