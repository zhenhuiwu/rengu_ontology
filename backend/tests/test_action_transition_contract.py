"""Formal action extraction uses the same bindings and lifecycle semantics as execution."""

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import Boolean, Column, DateTime, Integer, MetaData, String, Table

from app.common.sql_guard import GovernedTable
from app.modules.semantics import action_transition as module


@pytest.fixture
def bindings(monkeypatch):
    table = Table(
        "assets",
        MetaData(),
        Column("phase", String(16), nullable=False),
        Column("count", Integer),
        Column("closed", Boolean),
        Column("finished_at", DateTime(timezone=True)),
    )
    types = {"phase": "string", "count": "integer", "closed": "boolean", "finished_at": "timestamp"}
    properties = [
        NS(
            api_name=key,
            source_column=key,
            backing_column=key,
            is_pk=False,
            is_sensitive=False,
            visibility="visible",
            transform=None,
            data_type=kind,
        )
        for key, kind in types.items()
    ]
    obj = NS(code="Asset", properties=properties)
    governed = GovernedTable(table, "Asset", dict(table.c.items()), write_columns=frozenset(table.c.keys()))
    monkeypatch.setattr(module.action_edits, "object_binding", AsyncMock(return_value=(obj, governed)))
    monkeypatch.setattr(module.action_edits, "object_operation", AsyncMock())
    monkeypatch.setattr(module.action_edits, "row_filter", AsyncMock(return_value=None))
    monkeypatch.setattr(module, "enforce", AsyncMock())
    monkeypatch.setattr(module.lifecycle_runtime, "lifecycle_plan", AsyncMock(return_value=None))
    return obj, governed


def action(edits, conds=None):
    return {
        "id": "A-1",
        "version": "v3",
        "targetKind": "Asset",
        "params": [],
        "conds": conds or [],
        "writeback": {"edits": edits, "effects": []},
    }


def edit(values):
    import json

    return {"op": "修改", "obj": "Asset", "field": json.dumps({"values": values})}


@pytest.mark.asyncio
async def test_literal_and_parameter_effects_share_physical_types_and_declared_scope(bindings):
    definition = action([edit({"phase": {"value": "done"}, "closed": {"param": "accepted"}})])
    original = deepcopy(definition)
    model = await module.extract_action(
        None, None, definition, NS(object_type="Asset", object_id="X", params={"accepted": True})
    )
    assert [effect["value"] for effect in model["effects"]] == ["done", True]
    assert model["writeSet"] == [{"objectType": "Asset", "objectId": "X", "fields": ["closed", "phase"]}]
    assert model["coverage"] == "declared_fields" and not model["unmodelled"]
    assert definition == original
    invalid = await module.extract_action(
        None, None, definition, NS(object_type="Asset", object_id="X", params={"accepted": 1})
    )
    assert [effect["field"] for effect in invalid["effects"]] == ["phase"]
    assert invalid["coverage"] == "partial"


@pytest.mark.asyncio
async def test_readable_field_without_write_grant_is_not_a_complete_effect_model(bindings, monkeypatch):
    obj, governed = bindings
    governed = replace(governed, write_columns=frozenset())
    monkeypatch.setattr(module.action_edits, "object_binding", AsyncMock(return_value=(obj, governed)))
    model = await module.extract_action(
        None,
        None,
        action([edit({"phase": {"value": "done"}})]),
        NS(object_type="Asset", object_id="X", params={}),
    )
    assert model["effects"] == [] and model["coverage"] == "partial"
    assert any("可写范围" in row["reason"] for row in model["unmodelled"])


@pytest.mark.asyncio
async def test_property_execute_denial_prevents_projected_effect(bindings, monkeypatch):
    from app.core.errors import AppError

    monkeypatch.setattr(module, "enforce", AsyncMock(side_effect=AppError("字段禁止执行", code="FORBIDDEN")))
    model = await module.extract_action(
        None,
        None,
        action([edit({"phase": {"value": "done"}})]),
        NS(object_type="Asset", object_id="X", params={}),
    )
    assert model["effects"] == [] and model["coverage"] == "partial"
    assert any("字段禁止执行" in row["reason"] for row in model["unmodelled"])
    assert module.enforce.await_args.args[3] == "execute"
    assert module.enforce.await_args.kwargs["unmasked"] is True


@pytest.mark.asyncio
async def test_row_scope_remains_unverifiable_until_resulting_state_is_modelled(bindings, monkeypatch):
    monkeypatch.setattr(module.action_edits, "row_filter", AsyncMock(return_value={"condition": "scoped"}))
    model = await module.extract_action(
        None,
        None,
        action([edit({"phase": {"value": "done"}})]),
        NS(object_type="Asset", object_id="X", params={}),
    )
    assert model["coverage"] == "partial"
    assert any(row["operation"] == "authorization" for row in model["unmodelled"])


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{"unknown": True}, {"lockVersion": {"value": 2}}])
async def test_unmodelled_edit_constraints_cannot_receive_complete_coverage(bindings, extra):
    import json

    mapping = {"values": {"phase": {"value": "done"}}, **extra}
    model = await module.extract_action(
        None,
        None,
        action([{"op": "修改", "obj": "Asset", "field": json.dumps(mapping)}]),
        NS(object_type="Asset", object_id="X", params={}),
    )
    assert model["effects"] == [] and model["coverage"] == "partial"
    assert model["unmodelled"]


@pytest.mark.asyncio
async def test_timestamp_effect_does_not_compare_raw_iso_to_display_timezone(bindings):
    model = await module.extract_action(
        None,
        None,
        action([edit({"finished_at": {"value": "2026-11-15T06:00:00Z"}})]),
        NS(object_type="Asset", object_id="X", params={}),
    )
    assert model["effects"] == [] and model["coverage"] == "partial"
    assert any("时区" in row["reason"] for row in model["unmodelled"])


@pytest.mark.asyncio
async def test_physical_aliases_cannot_be_projected_as_independent_fields(bindings):
    obj, _ = bindings
    alias = deepcopy(obj.properties[0])
    alias.api_name = "phase_alias"
    obj.properties.append(alias)
    model = await module.extract_action(
        None,
        None,
        action([edit({"phase": {"value": "done"}})]),
        NS(object_type="Asset", object_id="X", params={}),
    )
    assert model["effects"] == [] and model["coverage"] == "partial"
    assert any("物理列" in row["reason"] for row in model["unmodelled"])


@pytest.mark.asyncio
async def test_dynamic_inputs_and_legacy_guards_stay_explicitly_unmodelled(bindings):
    definition = action(
        [edit({"count": {"param": "computed"}, "phase": {"function": "FN", "version": "v1", "inputs": {}}})],
        [{"name": "legacy", "expr": "Asset.count > 0"}],
    )
    definition["params"] = [{"api": "computed", "def": '{"function":"FN","version":"v1","inputs":{}}'}]
    model = await module.extract_action(
        None, None, definition, NS(object_type="Asset", object_id="X", params={"computed": 2})
    )
    assert model["effects"] == [] and model["coverage"] == "partial"
    assert {item["operation"] for item in model["unmodelled"]} == {"precondition", "effect"}


@pytest.mark.asyncio
async def test_shared_preconditions_pin_version_and_include_read_dependencies(bindings, monkeypatch):
    monkeypatch.setattr(
        module.contracts,
        "resolve",
        AsyncMock(return_value={"kind": "field", "field": "closed", "value": False}),
    )
    definition = action([], [{"name": "open", "expr": '{"v":2,"condition":{"id":"BC-1","version":2}}'}])
    model = await module.extract_action(
        None, None, definition, NS(object_type="Asset", object_id="X", params={})
    )
    assert model["preconditions"][0]["id"] == "BC-1"
    assert model["preconditions"][0]["version"] == 2
    assert model["readSet"] == [{"objectType": "Asset", "objectId": "X", "fields": ["closed"]}]


@pytest.mark.asyncio
async def test_lifecycle_effects_are_conditional_and_independently_observed(bindings, monkeypatch):
    import json
    from app.core.clock import now
    from app.modules.qa import goal_reads

    plan = {
        "version": 7,
        "field": "phase",
        "states": [{"key": "ready", "kind": "初始"}, {"key": "done", "kind": "终态"}],
        "transitions": [
            {
                "id": "T",
                "from": "ready",
                "to": "done",
                "trigger": "动作",
                "actionId": "A-1",
                "guard": json.dumps({"v": 1, "all": [{"field": "count", "op": "gte", "value": 2}]}),
                "effect": json.dumps({"v": 1, "set": {"closed": {"value": True}}}),
            }
        ],
    }
    original = deepcopy(plan)
    monkeypatch.setattr(module.lifecycle_runtime, "lifecycle_plan", AsyncMock(return_value=plan))
    model = await module.extract_action(
        None,
        None,
        action([edit({"phase": {"value": "done"}})]),
        NS(object_type="Asset", object_id="X", params={}),
    )
    assert [effect["field"] for effect in model["effects"]] == ["phase"]
    assert model["lifecycle"][0]["transitions"][0]["effects"][0]["field"] == "closed"
    assert model["readSet"][0]["fields"] == ["closed", "count", "phase"]
    read = AsyncMock(
        return_value={
            "objectType": "Asset",
            "rows": [{"phase": "ready", "count": 2, "closed": False}],
            "fieldTypes": {"count": "integer", "closed": "boolean"},
            "complete": True,
            "observedAt": now().isoformat(),
            "sources": [],
        }
    )
    monkeypatch.setattr(goal_reads, "objects", read)
    expected, missing, observations = await module.observe_effects(None, None, model, {})
    assert {row["criterion"]["field"]: row["after"] for row in expected} == {"phase": "done", "closed": True}
    assert not missing and observations[("Asset", "X")]["rows"][0]["phase"] == "ready"
    assert plan == original
    read.return_value["rows"][0]["count"] = 1
    _, missing, _ = await module.observe_effects(None, None, model, {})
    assert any(row["operation"] == "lifecycle" for row in missing)


@pytest.mark.asyncio
async def test_external_and_create_effects_never_look_like_complete_field_changes(bindings):
    definition = action([{"op": "新建", "obj": "Asset", "field": "{}"}])
    definition["sysId"] = "external-system"
    definition["writeback"]["effects"] = [{"kind": "Webhook"}]
    model = await module.extract_action(
        None, None, definition, NS(object_type="Asset", object_id="X", params={})
    )
    assert model["coverage"] == "partial"
    assert {entry["operation"] for entry in model["unmodelled"]} == {"新建", "Webhook", "external"}


@pytest.mark.asyncio
async def test_planning_uses_published_pure_function_for_the_normal_action_mapping(bindings, monkeypatch):
    from app.modules.semantics import function_preview
    from app.modules.qa.goal_tools import ActionCall
    monkeypatch.setattr(function_preview, "version_snapshot", AsyncMock(return_value={
        "runtimeMode": "local", "name": "scale", "code": "def scale(x: int) -> int:\n    return x * 3", "timeoutS": 1}))
    definition = action([edit({"count": {"function": "F-one", "version": "v1", "inputs": {"x": {"value": 4}}}})])
    call = ActionCall(id="A-1", version="v3", object_type="Asset", object_id="X", params={})
    model = await module.extract_action(None, None, definition, call, planning=True)
    assert model["effects"][0]["value"] == 12
    assert model["functionVersions"] == [{"kind": "functions", "id": "F-one", "version": "v1"}]
    assert model["coverage"] == "declared_fields"
