from uuid import uuid4

import pytest
from sqlalchemy import select

from app.common.auth import resolve_user
from app.modules.qa import resource_catalog, task_service
from app.modules.qa.resource_models import ResourceIndex
from app.modules.static.models import ConflictStrategy, Lifecycle, ObjectStatus, ObjectType
from tests.test_office_plan_auto import office  # noqa: F401


async def test_index_updates_with_definition_and_search_rechecks_visibility(office):  # noqa: F811
    codes = ["IDX-" + uuid4().hex[:12] for _ in range(12)]
    async with task_service.sessions(office.oid) as session:
        from app.modules.admin.models import SysRole, SysRoleMember, SysUser
        from app.modules.ontology.models import OntologyRoleBinding
        role = SysRole(code="RI-" + uuid4().hex[:12], name="资源索引测试-" + codes[0], func={"object-types": "view"},
                       objs=[{"api": c.replace("-", "_"), "view": True} for c in codes],
                       default_deny=False, changed_at=task_service.now(), changed_by="fixture")
        session.add(role)
        await session.flush()
        user_id = await session.scalar(select(SysUser.id).where(SysUser.code == "U010001"))
        session.add_all([SysRoleMember(role_id=role.id, user_id=user_id, seq=1),
                         OntologyRoleBinding(ontology_id=office.oid, role_id=role.id)])
        for index, code in enumerate(codes):
            session.add(ObjectType(code=code, api_name=code.replace("-", "_"), display_name=f"索引测试设备{index}",
                                   status=ObjectStatus.published, obj_group="测试",
                                   conflict_strategy=ConflictStrategy.user_edit_wins, lifecycle=Lifecycle.active))
    async with task_service.sessions(office.oid) as session:
        user = await resolve_user(session, "U010001")
        first = await resource_catalog.search(session, user, "索引测试设备", kind="objects")
        assert len(first["items"]) == 10 and first["nextCursor"]
        last = await resource_catalog.search(session, user, "索引测试设备", kind="objects", cursor=first["nextCursor"])
        assert len(last["items"]) == 2 and not last["nextCursor"]
        original = await session.scalar(select(ResourceIndex).where(ResourceIndex.code == codes[0]))
        revision = original.revision
        obj = await session.scalar(select(ObjectType).where(ObjectType.code == codes[0]))
        obj.display_name = "索引修改后的设备"
        await session.flush()
        await session.refresh(original)
        assert original.revision > revision and "修改后" in original.label
        obj.status = ObjectStatus.draft
    async with task_service.sessions(office.oid) as session:
        user = await resolve_user(session, "U010001")
        hidden = await resource_catalog.search(session, user, codes[0], kind="objects")
        assert hidden["items"] == []


def test_cursor_cannot_cross_workspace_or_query():
    import base64
    import json
    from app.core.errors import AppError

    token = base64.urlsafe_b64encode(json.dumps({"after": 1, "context": "other-workspace"}).encode()).decode()
    with pytest.raises(AppError):
        resource_catalog._cursor(token, "current-workspace")
