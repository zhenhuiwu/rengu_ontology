"""A small metadata token read at the same transaction snapshot as the caller's contracts."""
from sqlalchemy import column, select, table, text

from app.common.ontology import require_ontology_id
from app.modules.qa.resource_models import CatalogRevision

_TOKEN = table("capability_catalog_token", column("ontology_id"), column("token"), schema="public")


async def current(session):
    if "catalog_revision_ready" not in session.info:
        session.info["catalog_revision_ready"] = bool(await session.scalar(
            text("SELECT to_regclass('public.ontology_catalog_revision') IS NOT NULL")))
    if not session.info["catalog_revision_ready"]:
        return None
    return await session.scalar(select(CatalogRevision.revision).where(
        CatalogRevision.ontology_id == require_ontology_id(session))) or 0


async def snapshot_token(session):
    """Version including the MVCC rewrite, so a rolled-back candidate cannot seed a later cache hit."""
    from app.core.schema_probe import relation_exists

    if not await relation_exists(session, "public.capability_catalog_token"):
        return None
    return await session.scalar(select(_TOKEN.c.token).where(_TOKEN.c.ontology_id == require_ontology_id(session)))
