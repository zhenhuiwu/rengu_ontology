"""Admin pages that read per-ontology data (role row scopes, object permissions, /me/row-scope).

Admin routes are "discovery" routes in app/common/auth.py and do not get a workspace scope there.
This dependency requires X-Ontology-Id, checks the workspace
exists and binds the session to it, so FORCE RLS tables such as sys_role_scope read one workspace.
"""

from typing import Annotated

from fastapi import Depends, Header
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.ontology import parse_ontology_id, set_ontology_scope
from app.core.errors import NotFound
from app.db.session import SessionDep


def parse_ontology_header(raw: str | None) -> int:
    return parse_ontology_id(raw)


async def bind_admin_workspace(session: AsyncSession, raw: str | None) -> int:
    from app.modules.ontology.models import OntologyWorkspace

    ontology_id = parse_ontology_header(raw)
    workspace = await session.get(OntologyWorkspace, ontology_id)
    if workspace is None or workspace.deleted_at is not None:
        raise NotFound("本体工作空间不存在")
    await set_ontology_scope(session, ontology_id)
    return ontology_id


async def admin_workspace_scope(
    session: SessionDep,
    x_ontology_id: Annotated[str | None, Header(description="本体工作空间编号")] = None,
) -> int:
    return await bind_admin_workspace(session, x_ontology_id)


AdminWorkspaceDep = Annotated[int, Depends(admin_workspace_scope)]
