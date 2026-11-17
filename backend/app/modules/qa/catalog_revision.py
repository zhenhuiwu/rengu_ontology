"""A small metadata token read at the same transaction snapshot as the caller's contracts."""
from sqlalchemy import select, text

from app.common.ontology import require_ontology_id
from app.modules.qa.resource_models import CatalogRevision


async def current(session):
    if "catalog_revision_ready" not in session.info:
        session.info["catalog_revision_ready"] = bool(await session.scalar(
            text("SELECT to_regclass('public.ontology_catalog_revision') IS NOT NULL")))
    if not session.info["catalog_revision_ready"]:
        return None
    return await session.scalar(select(CatalogRevision.revision).where(
        CatalogRevision.ontology_id == require_ontology_id(session))) or 0
