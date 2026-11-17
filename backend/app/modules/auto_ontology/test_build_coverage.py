"""Requirement coverage and repair regression source, pending execution authorization."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.modules.auto_ontology import build_conversation as chat, build_plans as plans


def candidate(**updates):
    return plans.PlanIn.model_validate({"title": "构建业务对象", "steps": [
        {"key": "subject", "target": "object", "patch": {"name": "主体", "api": "Subject"}}],
        "questions": [{"id": "q1", "question": "管理哪些主体", "steps": ["subject"]}], **updates})


def test_missing_requirements_and_partial_save_remain_unresolved():
    value = candidate()
    step = {**value.steps[0].model_dump(), "state": "applied", "appliedFields": ["name"]}
    specification = {"questions": [question.model_dump() for question in value.questions]}
    result = plans.coverage([step], specification)
    assert result["questions"][0]["state"] == "unresolved" and not result["complete"]
    step["appliedFields"] = ["name", "api"]
    assert plans.coverage([step], specification)["complete"]
    assert not plans.coverage([step], specification)["behaviorVerified"]
    with pytest.raises(ValidationError):
        candidate(questions=[{"id": "q1", "question": "未覆盖问题", "steps": ["missing"]}])


def test_followup_cannot_silently_drop_a_requirement():
    value = candidate()
    row = SimpleNamespace(specification={"questions": [q.model_dump() for q in value.questions]})
    changed = candidate(questions=[{"id": "q2", "question": "替代问题", "steps": ["subject"]}])
    with pytest.raises(ValueError, match="原构建问题"):
        chat.question_contract(row, changed, False)


def test_relation_cannot_bind_an_action_as_an_object():
    with pytest.raises(ValidationError, match="必须引用对象"):
        candidate(steps=[{"key": "act", "target": "action", "patch": {"name": "操作", "api": "Act"}},
            {"key": "link", "target": "relation", "dependsOn": ["act"], "patch": {"name": "错误关系", "from": "${act}", "to": "Other"}}],
            questions=[{"id": "q1", "question": "关系", "steps": ["link"]}])


@pytest.mark.asyncio
async def test_invalid_plan_is_repaired_in_the_same_conversation(monkeypatch):
    import json
    model = SimpleNamespace(complete=AsyncMock(side_effect=[
        json.dumps({"kind": "plan", "plan": {"title": "有误方案", "steps": []}}),
        json.dumps({"kind": "answer", "message": "还需确认主体的唯一标识。"}),
    ]))
    monkeypatch.setattr(chat, "get_configured_llm", AsyncMock(return_value=model))
    actor = SimpleNamespace(func={"releases": "manage", "object-types": "manage"})
    result = await chat.converse(chat.ChatIn(prompt="建立业务对象"), None, actor)
    assert result["message"] == "还需确认主体的唯一标识。"
    assert model.complete.await_count == 2
    messages = model.complete.await_args.args[0]
    assert "BUILD_PLAN_INVALID" in messages[-1]["content"]


@pytest.mark.asyncio
async def test_saved_receipts_are_not_a_substitute_for_definition_readback(monkeypatch):
    from app.core.errors import NotFound
    value = candidate()
    step = {**value.steps[0].model_dump(), "state": "applied", "appliedFields": ["name", "api"], "receipt": {"targetId": "Subject"}}
    row = SimpleNamespace(steps=[step], specification={"questions": [q.model_dump() for q in value.questions]})
    monkeypatch.setattr(plans, "original_definition", AsyncMock(side_effect=NotFound("对象已不存在")))
    result = await plans.verify_saved(None, None, row)
    assert not result["available"]
    assert result["definitions"][0]["state"] == "unverifiable"
