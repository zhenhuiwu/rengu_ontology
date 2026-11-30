"""Owner-default access regression source. Execution requires explicit user authorization."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.common.auth import CurrentUser, ONTOLOGY_OWNER_PAGES, is_ontology_owner, ontology_permissions, row_filter
from app.core.errors import Forbidden
from app.modules.admin import permissions
from app.modules.admin.models import SysUser
from app.modules.governance import catalog, policy
from app.modules.ontology.models import OntologyMember


def owner():
    return CurrentUser(id="owner", name="所有者", ontology_id=9, ontology_role="owner", func={},
        platform_func={}, row_filters={"Asset": {"deny": True}})


def test_owner_business_pages_do_not_require_platform_roles():
    user = owner()
    result = ontology_permissions(user)
    assert all(result[page] == "manage" for page in ONTOLOGY_OWNER_PAGES)
    assert user.func == {} and user.platform_func == {}
    assert "users" not in result and "settings" not in result
    assert ontology_permissions(replace(user, ontology_id=10, ontology_role="viewer")) == {}


async def test_owner_reads_without_role_scopes_or_purpose_configuration(monkeypatch):
    user = owner()
    session = SimpleNamespace(info={"ontology_id": 9})
    load = AsyncMock(side_effect=AssertionError("Optional policy configuration cannot gate its owner"))
    monkeypatch.setattr(policy, "load_definition", load)
    assert await row_filter(user, "Asset") is None
    result = await policy.enforce(session, user, ["object:Asset", "property:Asset:amount"], "aggregate", unmasked=True)
    assert all(item["allowed"] and item["mask"] == "none" for item in result.values())
    assert (await policy.access_definition(session, user))["resources"] == []
    assert await catalog.visible_roots(session, user) is None
    document = {"objects": [{"id": "Asset", "properties": []}]}
    assert await catalog.filter_catalog(session, user, document) is document
    load.assert_not_awaited()
    with pytest.raises(Forbidden):
        await policy.enforce(SimpleNamespace(info={"ontology_id": 10}), user, "object:Asset")


async def test_owner_object_directory_has_no_extra_role_lookup():
    session = SimpleNamespace(info={"ontology_id": 9}, scalars=AsyncMock(return_value=["Asset", "Ticket"]),
                              execute=AsyncMock(side_effect=AssertionError("Owner needs no role grants")))
    member = SimpleNamespace(role="owner", ontology_id=9, user_id=7)
    assert await permissions.object_row_access(session, 7, member=member) == {"Asset": None, "Ticket": None}
    session.execute.assert_not_awaited()


async def test_owner_can_use_a_named_role_gate_without_assigning_itself_a_role():
    from app.modules.action.checker import DatabaseSubmissionChecker
    session = SimpleNamespace(info={"ontology_id": 9}, execute=AsyncMock(side_effect=AssertionError("No role setup is needed")))
    checker = DatabaseSubmissionChecker(session, owner())
    assert await checker.source_role_condition("当前用户.角色 ∈ {维修组, 运营组}", []) == (True, "")
    passed, _ = await checker.source_role_condition("当前用户.角色 ∈ {规则 R-001}", [])
    assert passed is False


async def test_owner_can_read_runtime_receipts_without_a_live_object_binding(monkeypatch):
    from app.modules.dynamic import row_scope
    from app.modules.dynamic.models import ActionRun
    session = SimpleNamespace(info={"ontology_id": 9})
    query = select(ActionRun)
    monkeypatch.setattr(row_scope, "ensure_governed_tables", AsyncMock(side_effect=AssertionError("Owner receipts do not need row grants")))
    visible = await row_scope.scoped_instances(session, query, owner(), ActionRun.obj_kind, ActionRun.obj_id)
    assert visible is not None


async def test_member_and_machine_permissions_keep_their_explicit_configuration(monkeypatch):
    session = SimpleNamespace(info={"ontology_id": 9})
    member = replace(owner(), ontology_role="editor", func={"object-search": "view"})
    assert not is_ontology_owner(member)
    assert (await row_filter(member, "Asset"))["deny"]
    monkeypatch.setattr("app.core.config.get_settings", lambda: SimpleNamespace(governance_policy_enabled=True))
    monkeypatch.setattr(policy, "load_definition", AsyncMock(return_value={"resources": [{}], "levels": [], "grants": []}))
    monkeypatch.setattr(policy, "policy_states", AsyncMock(return_value={}))
    monkeypatch.setattr(policy, "policy_roles", AsyncMock(return_value=set()))
    with pytest.raises(Forbidden):
        await policy.enforce(session, member, "object:Asset")
    key = replace(owner(), api_scopes=("meta:read",), ontology_ids=(9,), func={"object-types": "view"},
                  platform_func={"users": "manage", "releases": "manage"})
    assert is_ontology_owner(key)
    assert ontology_permissions(key) == {"object-types": "view"}
    assert (await row_filter(key, "Asset"))["deny"]
    assert await row_filter(replace(key, api_scopes=("meta:read", "objects:read")), "Asset") is None
    assert not is_ontology_owner(replace(key, ontology_ids=(10,)))
    assert not is_ontology_owner(replace(owner(), is_service_account=True))


def test_owner_assignee_predicate_is_safe_inside_a_membership_join():
    query = select(SysUser.id).join(OntologyMember, OntologyMember.user_id == SysUser.id).where(
        permissions.function_access_predicate(SysUser.id, "action-center", "manage", ontology_id=9))
    sql = str(query)
    assert "ontology_member AS" in sql and "EXISTS" in sql


async def test_creator_without_platform_role_can_create_an_owned_workspace(monkeypatch):
    from app.modules.ontology import router
    from app.modules.event import workspace_defaults
    records = []

    async def flush():
        for row in records:
            if isinstance(row, router.OntologyWorkspace):
                row.id, row.lock_version = 90, 1

    session = SimpleNamespace(add=records.append, flush=AsyncMock(side_effect=flush), scalar=AsyncMock(return_value=7))
    initialize = AsyncMock()
    monkeypatch.setattr(workspace_defaults, "initialize_workspace_events", initialize)
    result = await router.create_workspace(router.WorkspaceIn(code="owner-workspace", name="所有者本体"),
                                           session, CurrentUser(id="creator", name="创建者"))
    assert result["role"] == "owner" and result["id"] == 90
    membership = next(row for row in records if isinstance(row, OntologyMember))
    assert membership.role == "owner" and membership.user_id == 7
    initialize.assert_awaited_once_with(session, 90, "creator")


async def test_workspace_owner_management_does_not_require_global_release_permissions():
    from app.modules.ontology.router import require_owner
    user = CurrentUser(id="owner", name="所有者")
    workspace = SimpleNamespace(deleted_at=None)
    session = SimpleNamespace(get=AsyncMock(return_value=workspace), scalar=AsyncMock(side_effect=[7, "owner"]))
    await require_owner(session, 90, user)
    session.scalar.side_effect = [7, "viewer"]
    with pytest.raises(Forbidden):
        await require_owner(session, 91, user)
