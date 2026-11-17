"""Regression definitions for existing condition and workflow authoring adapters."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.modules.auto_ontology import plan_targets


def test_extended_target_contracts_validate_nested_business_shapes():
    condition = {"expression": {"kind": "field", "field": "status", "op": "eq", "value": "open"}}
    assert plan_targets.clean("condition", condition) == condition
    workflow = {"definition": {"inputs": [], "steps": [
        {"id": "check", "name": "诊断", "kind": "function", "target": "FN-diagnose", "version": "v1"}
    ]}}
    assert plan_targets.clean("automation", workflow) == workflow
    with pytest.raises(ValidationError):
        plan_targets.clean("automation", {"definition": {"steps": []}})
    with pytest.raises(ValidationError):
        plan_targets.clean("condition", {"expression": {"kind": "not", "children": []}})
    with pytest.raises(ValueError):
        plan_targets.clean("condition", {"publish": "true"})


def test_nested_definition_references_keep_numeric_versions_literal():
    from app.modules.auto_ontology.build_plans import PlanIn

    body = {"title": "维修本体", "steps": [
        {"key": "asset", "target": "object", "patch": {"name": "办公资产", "api": "OfficeAsset"}},
        {"key": "fault", "target": "condition", "dependsOn": ["asset"], "patch": {
            "name": "需要维修", "objectType": "${asset}", "publish": True,
            "expression": {"kind": "field", "field": "status", "value": "fault"},
        }},
        {"key": "urgent", "target": "condition", "dependsOn": ["asset", "fault"], "patch": {
            "name": "故障持续", "objectType": "${asset}",
            "expression": {"kind": "condition", "condition": "${fault}", "version": 1},
        }},
    ]}
    assert PlanIn.model_validate(body).steps[-1].patch["expression"]["version"] == 1
    body["steps"][-1]["patch"]["expression"]["version"] = "${fault}"
    with pytest.raises(ValidationError):
        PlanIn.model_validate(body)


@pytest.mark.asyncio
async def test_workflow_adapter_uses_original_writer_and_fixed_lock(monkeypatch):
    from app.modules.automation import service

    original = {"baseDigest": "original", "lockVersion": 4, "base": {
        "id": "OfficeRepair", "name": "办公维修", "enabled": False,
        "definition": {"steps": [{"id": "check", "name": "诊断", "kind": "function", "target": "FN-diagnose", "version": "v1"}]},
    }}
    monkeypatch.setattr(plan_targets, "check_func", lambda *_: None)
    monkeypatch.setattr(plan_targets, "base", AsyncMock(return_value=original))
    save = AsyncMock(return_value={"id": "OfficeRepair", "version": 3})
    monkeypatch.setattr(service, "save", save)
    result = await plan_targets.apply(None, object(), "automation", "OfficeRepair", {"name": "维修流程"}, {"edit": {"baseDigest": "original"}})
    assert result["targetId"] == "OfficeRepair"
    assert save.call_args.args[2:5] == ("OfficeRepair", "维修流程", False)
    assert save.call_args.args[-1] == 4
    assert save.call_args.args[-2].steps[0].target == "FN-diagnose"


@pytest.mark.asyncio
async def test_condition_publication_is_explicit_and_keeps_normal_version(monkeypatch):
    from app.modules.semantics import router, service

    original = {"baseDigest": "original", "lockVersion": 7, "base": {
        "name": "需要维修", "description": "原说明", "objectType": "OfficeAsset",
        "expression": {"kind": "field", "field": "status", "value": "fault"}, "freshnessSeconds": 300, "enabled": True,
    }}
    user = SimpleNamespace()
    monkeypatch.setattr(plan_targets, "check_func", lambda *_: None)
    monkeypatch.setattr(plan_targets, "base", AsyncMock(return_value=original))
    monkeypatch.setattr(router, "human_editor", lambda *_: None)
    save = AsyncMock(return_value={"id": "BC-fault", "version": 8, "enabled": True})
    publish = AsyncMock(return_value={"id": "BC-fault", "version": 9, "publishedVersion": 2, "enabled": True})
    monkeypatch.setattr(service, "save", save)
    monkeypatch.setattr(service, "publish", publish)
    review = {"edit": {"baseDigest": "original"}}
    await plan_targets.apply(None, user, "condition", "BC-fault", {"description": "更新说明"}, review)
    publish.assert_not_awaited()
    assert save.call_args.args[2].expected_version == 7
    assert save.call_args.args[2].expression.field == "status"
    result = await plan_targets.apply(None, user, "condition", "BC-fault", {"description": "更新说明", "publish": True}, review)
    publish.assert_awaited_once_with(None, user, "BC-fault", 8)
    assert result["targetId"] == "BC-fault" and result["publishedVersion"] == 2
