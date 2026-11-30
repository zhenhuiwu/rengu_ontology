"""Regression source for whole-ontology authoring. Execution requires user permission."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.modules.auto_ontology import build_conversation as conversation
from app.modules.auto_ontology import build_plans as plans


def test_conversation_requires_paired_plan_version_and_keeps_saved_receipts():
    with pytest.raises(ValidationError):
        conversation.ChatIn(prompt="补充维修规则", planId="BUILD-existing")
    candidate = plans.PlanIn.model_validate({"title": "设备维修", "steps": [
        {"key": "asset", "target": "object", "patch": {"api": "Asset", "name": "设备"}},
        {"key": "repair", "target": "action", "dependsOn": ["asset"], "patch": {"api": "Repair", "targetKind": "${asset}"}},
    ]})
    applied = {**candidate.steps[0].model_dump(), "state": "applied", "receipt": {"targetId": "Asset-actual", "ver": "v8"}, "appliedDigest": "a" * 64}
    previous = [deepcopy(applied)]
    result = conversation.revised_steps(previous, candidate, {})
    assert result[0] == applied and result[1]["state"] == "pending"
    assert previous == [applied]
    changed = candidate.model_copy(deep=True)
    changed.steps[0].patch["name"] = "被替换的设备"
    with pytest.raises(ValueError, match="已保存步骤"):
        conversation.revised_steps(previous, changed, {})


async def test_explanation_does_not_create_or_revise_plan(monkeypatch):
    from app.modules.auto_ontology.llm import FakeLLM

    model = FakeLLM('{"kind":"answer","message":"关系用于连接业务对象。"}')

    async def configured(session):
        return model

    async def forbidden(*args, **kwargs):
        raise AssertionError("解释问题不能创建计划")

    monkeypatch.setattr(conversation, "get_configured_llm", configured)
    monkeypatch.setattr(plans, "persist_plan", forbidden)
    user = SimpleNamespace(func={"releases": "manage", "object-types": "manage"})
    value = await conversation.converse(conversation.ChatIn(prompt="关系是什么意思"), None, user)
    assert value == {"message": "关系用于连接业务对象。"}
    assert "catalog" not in model.calls[0][1]["content"]


async def test_batch_resume_skips_saved_steps_and_preserves_failures(monkeypatch):
    from unittest.mock import AsyncMock
    from app.modules.auto_ontology import build_jobs
    row = SimpleNamespace(code="BUILD-one", title="设备维修", state="failed", lock_version=4, steps=[
        {"key": "asset", "state": "applied", "receipt": {"targetId": "Asset", "ver": "v8"}},
        {"key": "repair", "state": "failed"},
    ])
    calls = []

    async def get_plan(*args, **kwargs):
        return row

    async def locks(*args, **kwargs):
        return None

    async def review(code, key, body, session, user):
        calls.append(("review", key))
        row.steps[1]["review"] = {"digest": "b" * 64, "patch": {"api": "Repair"}}
        return plans.public(row)

    async def apply(code, key, body, session, user, request):
        calls.append(("apply", key))
        row.steps[1].update(state="failed", error={"code": "MISSING_FIELD", "message": "补充办理字段"})
        return plans.public(row)

    monkeypatch.setattr(plans, "get_plan", get_plan)
    monkeypatch.setattr(build_jobs, "ensure_idle", AsyncMock())
    monkeypatch.setattr(plans, "definition_write_locks", locks)
    monkeypatch.setattr(plans, "review_step", review)
    monkeypatch.setattr(plans, "apply_step", apply)
    result = await plans.apply_plan("BUILD-one", plans.VersionIn(lockVersion=4), None, SimpleNamespace(func={"releases": "manage"}))
    assert calls == [("review", "repair"), ("apply", "repair")]
    assert result["steps"][0]["receipt"]["targetId"] == "Asset"
    assert result["steps"][1]["error"]["code"] == "MISSING_FIELD"


def test_completed_stage_continues_with_new_keys_and_existing_ledger():
    row = SimpleNamespace(state="completed", steps=[{"key": "asset", "state": "applied", "receipt": {"targetId": "Asset"}}])
    candidate = plans.PlanIn.model_validate({"title": "补充维修", "steps": [
        {"key": "repair_next", "target": "action", "patch": {"api": "Repair", "targetKind": "Asset"}},
    ]})
    assert conversation.next_stage(row, candidate)
    row.state = "pending"
    assert not conversation.next_stage(row, candidate)


async def test_optional_definition_failure_can_be_reported_without_bypassing_permission():
    from app.core.errors import AppError, Forbidden, NotFound

    async def missing():
        raise NotFound("定义已经删除")

    async def denied():
        raise Forbidden()

    async def sensitive():
        raise AppError("Bearer private", code="SOURCE_FAILURE")

    assert (await conversation.tool_result(missing()))["error"]["code"] == "NOT_FOUND"
    with pytest.raises(Forbidden):
        await conversation.tool_result(denied())
    assert "private" not in str(await conversation.tool_result(sensitive()))


def test_binding_snapshot_requires_current_compound_authoring_permission():
    from app.core.errors import Forbidden

    user = SimpleNamespace(func={"connections": "manage", "object-types": "view"}, ontology_role="owner")
    assert not plans.can_author(user, "source_mapping")
    with pytest.raises(Forbidden):
        plans.check_target(user, "read_binding")
    user.func["object-types"] = "manage"
    assert plans.can_author(user, "source_mapping") and plans.can_author(user, "read_binding")
    user.ontology_role = "editor"
    assert plans.can_author(user, "read_binding")
    user.ontology_role = "viewer"
    assert not plans.can_author(user, "read_binding")
