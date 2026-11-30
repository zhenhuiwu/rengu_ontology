"""Reclassify save_mode definition saves from formal back to working scope."""

import sqlalchemy as sa
from alembic import op

from app.db.ddl import disable_append_only, enable_append_only

revision = "versioning_0099_working_saves"
down_revision = "integration_0098_pending_overlay"
branch_labels = depends_on = None


def upgrade():
    for sql in disable_append_only("ontology_release"):
        op.execute(sql)
    try:
        op.execute(
            sa.text(
                """
                UPDATE ontology_release r
                SET scope = 'working'
                WHERE r.scope = 'formal'
                  AND r.kind = 'publish'
                  AND (r.change_summary ->> 'snapshot') IS NULL
                  AND (r.change_summary ->> 'seeded') IS NULL
                  AND EXISTS (
                    SELECT 1
                    FROM change_request cr
                    JOIN cr_event ev
                      ON ev.cr_id = cr.id
                     AND ev.ontology_id = cr.ontology_id
                    WHERE cr.ontology_id = r.ontology_id
                      AND cr.release_id = r.id
                      AND ev.action = 'publish'
                      AND ev.text LIKE '% 保存生效为 %'
                  )
                """
            )
        )
    finally:
        for sql in enable_append_only("ontology_release"):
            op.execute(sql)


def downgrade():
    # Working saves cannot be safely promoted back to formal publications.
    pass
