"""Shared property contracts and concrete object interface mappings, with workspace RLS."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "interfaces_0058_contracts"
down_revision = "data_0057_elasticsearch"
branch_labels = None
depends_on = None

SCOPE = "NULLIF(current_setting('rengu.ontology_id', true), '')::bigint"


def upgrade():
    for name in ("shared_property", "object_interface"):
        fields = ([sa.Column("type", sa.String(32), nullable=False),
                   sa.Column("unit", sa.String(32), nullable=False, server_default="")]
                  if name == "shared_property" else
                  [sa.Column(field, JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb"))
                   for field in ("properties", "implementations", "rules")])
        op.create_table(
            name,
            sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
            sa.Column("ontology_id", sa.BigInteger(), sa.ForeignKey("ontology_workspace.id"), nullable=False,
                      server_default=sa.text(SCOPE)),
            sa.Column("code", sa.String(64), nullable=False),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("description", sa.Text(), nullable=False, server_default=""),
            *fields,
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("created_by", sa.String(64)),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("is_seed", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("lock_version", sa.Integer(), nullable=False, server_default="1"),
            sa.UniqueConstraint("ontology_id", "code"),
        )
        op.create_index(f"ix_{name}_ontology_id", name, ["ontology_id"])
        op.execute(f"CREATE TRIGGER trg_{name}_scope_immutable BEFORE UPDATE ON {name} "
                   f"FOR EACH ROW EXECUTE FUNCTION ontology_reference_guard('id', '{name}')")
        op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY ontology_scope ON {name} USING (ontology_id={SCOPE}) WITH CHECK (ontology_id={SCOPE})")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {name} TO rengu_ontology_scoped")
        op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {name}_id_seq TO rengu_ontology_scoped")


def downgrade():
    raise RuntimeError("Interface definitions must be retained; destructive downgrade is disabled")
