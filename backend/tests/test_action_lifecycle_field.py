"""Declared lifecycle parameter checks must use the bound state's property API."""

from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table

from app.core.errors import AppError
from app.modules.action import checker as module
from app.modules.action.condition_expr import Unavailable
from app.modules.versioning.repo import ReleaseRepo


def snapshot(field="phi"):
    return {
        "objectTypes": {"Device": {"api": "Device"}},
        "properties": {"Device": {"phi": {"api": "phi", "name": "阶段"}}},
        "actionTypes": {"move": {"version": "v1"}},
        "lifecycles": {"Device": {"field": field, "version": 2,
            "states": [{"key": "ready"}, {"key": "done"}],
            "transitions": [{"from": "ready", "to": "done"}]}},
    }


ACTION = {"id": "move", "targetKind": "Device", "targetApi": "Device", "version": "v1"}


@pytest.mark.parametrize("field", ["phi", "阶段（phi）", "Device.phi", "阶段"])
async def test_non_status_field_uses_exact_bound_property(field):
    refs = {("上下文对象API", "phi"): "ready", ("上下文对象", "phi"): "wrong-label",
            ("上下文对象API", "status"): "wrong-status", ("参数", "next"): "done"}
    with patch.object(ReleaseRepo, "by_ver", AsyncMock(return_value=NS(snapshot=snapshot(field)))) as read, \
         patch("app.modules.governance.policy.enforce", AsyncMock()) as enforce:
        checker = module.DatabaseSubmissionChecker(object(), object())
        assert await checker.lifecycle_parameter({**ACTION, "_releaseVer": "fixed"}, {"api": "next"}, 2, refs) is None
        read.assert_awaited_once_with("fixed")
        assert enforce.await_args.kwargs["unmasked"] is True
        assert await checker.lifecycle_parameter({**ACTION, "_releaseVer": "fixed"}, {"api": "next"}, 2,
            {**refs, ("参数", "next"): "ready"}) is not None


@pytest.mark.parametrize("invalid", ["unreadable", "version", "missing-field", "missing-properties", "wrong-action"])
async def test_missing_context_or_bound_definition_never_uses_status(invalid):
    data = deepcopy(snapshot())
    refs = {("上下文对象API", "phi"): "ready", ("上下文对象API", "status"): "ready", ("参数", "next"): "done"}
    if invalid == "unreadable":
        refs.pop(("上下文对象API", "phi"))
    elif invalid == "version":
        data["lifecycles"]["Device"]["version"] = 3
    elif invalid == "missing-field":
        data["lifecycles"]["Device"].pop("field")
    elif invalid == "missing-properties":
        data.pop("properties")
    else:
        data["actionTypes"]["move"]["version"] = "v2"
    with patch.object(ReleaseRepo, "latest", AsyncMock(return_value=NS(snapshot=data))):
        with pytest.raises(Unavailable):
            await module.DatabaseSubmissionChecker(object(), object()).lifecycle_parameter(ACTION, {"api": "next"}, 2, refs)


async def test_governance_denial_cannot_use_unmasked_state():
    with patch.object(ReleaseRepo, "latest", AsyncMock(return_value=NS(snapshot=snapshot()))), \
         patch("app.modules.governance.policy.enforce", AsyncMock(side_effect=AppError("状态字段不可读"))):
        with pytest.raises(Unavailable, match="状态字段不可读"):
            await module.DatabaseSubmissionChecker(object(), object()).lifecycle_parameter(ACTION, {"api": "next"}, 2,
                {("上下文对象API", "phi"): "ready", ("参数", "next"): "done"})


@pytest.mark.parametrize("source_sql", [None, "SELECT id, ontology_id, phi, status FROM authorized_mirror"])
async def test_context_reads_custom_field_for_local_and_mirror_bindings(source_sql):
    table = Table("inert_device", MetaData(), Column("id", Integer), Column("ontology_id", Integer),
                  Column("phi", String), Column("status", String))
    props = [NS(api_name=key, display_name="phi" if key == "status" else "阶段", source_column=key,
                backing_column=key, is_sensitive=False, visibility="normal", transform="") for key in ("phi", "status")]
    governed = NS(table=table, columns={c.name: c for c in table.c}, object_type="Device", inherit=False,
                  source_sql=source_sql, projection={"id", "ontology_id", "phi", "status"}, scope_column="ontology_id",
                  row_identity="id", links={})
    result = Mock()
    result.mappings.return_value.all.return_value = [{"phi": "ready", "status": "different"}]
    session = NS(info={"ontology_id": 9}, execute=AsyncMock(return_value=result))
    with patch("app.common.sql_guard.ensure_governed_tables", AsyncMock()), \
         patch.object(module, "governed_tables", return_value={"device": governed}), \
         patch.object(module.StaticRepo, "object_type", AsyncMock(return_value=NS(status=NS(value="已发布"),
             properties=props, display_name="设备", api_name="Device"))), \
         patch.object(module, "row_filter", AsyncMock(return_value=None)):
        refs = await module.DatabaseSubmissionChecker(session, NS(id="user", attrs={})).context_references(
            ACTION, {"objKind": "Device", "objId": "1"}, [])
    assert refs[("上下文对象API", "phi")] == "ready"
    assert refs[("上下文对象API", "status")] == "different"
    assert "phi" in str(session.execute.await_args.args[0])


async def test_webhook_unreadable_lifecycle_is_a_failure_not_human_review():
    session = NS(info={"ontology_id": 9}, scalars=AsyncMock(return_value=[]))
    user = NS(is_service_account=False, id="user")
    checker = module.DatabaseSubmissionChecker(session, user)
    checker.context_references = AsyncMock(return_value={})
    checker.lifecycle_parameter = AsyncMock(side_effect=Unavailable("状态字段不可读"))
    action = {**ACTION, "conds": [], "params": [{"api": "next", "name": "目标阶段", "type": "字符串",
               "required": True, "rule": "必须是生命周期 v2 中的合法迁移"}]}
    with patch("app.modules.integration.action_edits.resolved_params", AsyncMock(return_value={"next": "done"})), \
         patch("app.modules.integration.action_edits.external_webhook", AsyncMock(return_value=True)), \
         patch.object(module.RoleService, "effective_access", AsyncMock(return_value=([], None))):
        result = await checker.run(action, {"params": {"next": "done"}})
    assert result["passed"] is False and "状态字段不可读" in result["failed"][0]["fail"]
    assert not result.get("humanChecks")
