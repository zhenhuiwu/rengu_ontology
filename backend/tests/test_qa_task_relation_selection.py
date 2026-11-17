"""Parallel relationships need an actual user choice; action facts are not generic permission questions."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr

from app.core.errors import AppError
from app.modules.qa import task_agent as agent
from tests.test_qa_goal_agent import evidence, finish, task


def relational_task(**patch):
    row = task(goal="检查资产和设备之间有没有关联错误。只读。", **patch)
    row.contract["relations"] = [
        {"id": "L-1", "name": "资产归属设备", "from": "O1", "to": "O2"},
        {"id": "L-2", "name": "资产搭载设备", "from": "O1", "to": "O2"},
    ]
    return row


def inspect(code="L-1"):
    return {"kind": "inspect_relation", "relationId": code, "purpose": "核查关联错误"}


def test_prompt_parallel_groups_come_from_actual_catalog_without_mutating_fingerprint():
    row = relational_task()
    before = json.dumps(row.contract)
    payload = json.loads(agent.prompt(row, [])[1]["content"])
    group = payload["parallelRelationGroups"][0]
    assert (group["from"], group["to"]) == ("O1", "O2")
    assert [item["name"] for item in group["relations"]] == ["资产归属设备", "资产搭载设备"]
    assert json.dumps(row.contract) == before


def test_short_goal_cannot_default_to_first_parallel_relation_or_finish_its_old_check():
    row = relational_task()
    with pytest.raises(AppError) as error:
        agent.validate(inspect(), row, [])
    assert error.value.code == "QA_TASK_RELATION_AMBIGUOUS"
    checked = evidence("checked", "inspect_relation", relationId="L-1")
    checked.params = inspect()
    with pytest.raises(AppError):
        agent.validate(finish(refs=["checked"]), row, [checked])


@pytest.mark.parametrize("reference,chosen", [("资产归属设备", "L-1"), ("L-2", "L-2")])
def test_actual_relation_name_or_id_can_be_selected_directly(reference, chosen):
    row = relational_task()
    row.goal = "检查" + reference + "是否存在关联错误"
    # ASCII ids need a real token boundary rather than matching an unrelated longer id.
    if reference.isascii():
        row.goal = "检查 " + reference + " 关系"
    assert agent.validate(inspect(chosen), row, []) == inspect(chosen)
    with pytest.raises(AppError):
        agent.validate(inspect("L-1" if chosen == "L-2" else "L-2"), row, [])


def test_hint_and_current_user_supplement_are_choices_but_assistant_and_old_revision_are_not():
    row = relational_task(relation_id="L-1")
    assert agent.validate(inspect(), row, [])
    row.relation_id = None
    row.context["messages"] = [
        {"role": "assistant", "mode": "reply", "text": "资产归属设备", "goalRevision": 1},
        {"role": "user", "mode": "supplement", "text": "资产归属设备", "goalRevision": 0},
    ]
    with pytest.raises(AppError):
        agent.validate(inspect(), row, [])
    row.context["messages"].append(
        {"role": "user", "mode": "supplement", "text": "资产搭载设备", "goalRevision": 1}
    )
    assert agent.validate(inspect("L-2"), row, [])


@pytest.mark.parametrize("text", ["不要检查资产归属设备", "资产归属设备不查了", "不是资产归属设备"])
def test_user_negating_old_selection_does_not_authorize_it(text):
    row = relational_task()
    row.goal = "检查资产归属设备关系"
    row.context["messages"] = [{"role": "user", "mode": "supplement", "text": text, "goalRevision": 1}]
    with pytest.raises(AppError) as error:
        agent.validate(inspect(), row, [])
    assert error.value.code == "QA_TASK_RELATION_AMBIGUOUS"


def test_single_relationship_remains_selectable_without_an_extra_question():
    row = relational_task()
    row.contract["relations"] = row.contract["relations"][:1]
    assert agent.validate(inspect(), row, [])


async def mocked_plan(monkeypatch, row, decisions, records=None, *, mode=None, seen=None):
    replies = iter(json.dumps(value) for value in decisions)
    reserve = AsyncMock()

    class Model:
        def __init__(self, *args, before_dispatch=None):
            self.before = before_dispatch
            self._client = SimpleNamespace(close=AsyncMock())

        async def generate_json(self, messages):
            await self.before()
            if seen is not None:
                seen.append(messages)
            return next(replies)

    monkeypatch.setattr(agent, "DashScopeLLM", Model)
    monkeypatch.setattr(
        agent,
        "load_model_runtime",
        AsyncMock(
            return_value=SimpleNamespace(
                value=SimpleNamespace(
                    enabled=True, auth_mode="key", model="unit", base_url="http://unit", timeout_sec=5
                ),
                api_key=SecretStr("unit"),
            )
        ),
    )
    result = await agent.plan(None, row, records or [], reserve, mode=mode)
    return result, reserve


async def test_ambiguous_model_pick_becomes_two_real_buttons_without_an_extra_model_call(monkeypatch):
    decision, reserve = await mocked_plan(monkeypatch, relational_task(), [inspect()])
    assert decision["kind"] == "clarify" and decision["options"] == ["L-1", "L-2"]
    assert "资产归属设备" in decision["question"] and "资产搭载设备" in decision["question"]
    assert reserve.await_count == 1


async def test_followup_cannot_use_ambiguity_handling_to_dispatch_a_relationship_tool(monkeypatch):
    row = relational_task(context={"pendingFollowupId": "followup"})
    decision, reserve = await mocked_plan(
        monkeypatch,
        row,
        [inspect(), {"kind": "respond", "text": "说明原结论", "evidenceStepIds": []}],
        mode="followup",
    )
    assert decision["kind"] == "respond" and reserve.await_count == 2


@pytest.mark.parametrize("next_kind", ["read_objects", "finish"])
async def test_completed_inspection_is_repaired_to_a_new_read_or_report_with_two_budgeted_calls(
    monkeypatch, next_kind
):
    row = relational_task()
    row.goal = "检查资产归属设备关联错误，必要时补查状态并报告"
    checked = evidence("checked", "inspect_relation", relationId="L-1")
    checked.params = {**inspect(), "purpose": "private-original-purpose"}
    next_step = (
        {
            "kind": "read_objects",
            "objectType": "O1",
            "fields": ["state"],
            "filters": {"id": ["private-object"]},
            "purpose": "尚未完成的状态补查",
        }
        if next_kind == "read_objects"
        else finish(refs=[checked.kind])
    )
    monkeypatch.setattr(agent, "authorize_observations", AsyncMock())
    seen = []
    decision, reserve = await mocked_plan(monkeypatch, row, [inspect(), next_step], [checked], seen=seen)
    assert decision["kind"] == next_kind and reserve.await_count == 2
    feedback = json.dumps(seen[1][-2:], ensure_ascii=False)
    assert checked.kind in feedback and "private-original-purpose" not in feedback
    if next_kind == "read_objects":
        assert decision["filters"] == {"id": ["private-object"]}


def test_proven_user_addressed_action_target_hides_undeclared_unrelated_relations():
    row = relational_task()
    row.goal = "读取 d-known 的状态，提出调整建议，等具体确认后再改"
    row.contract["actions"] = [
        {
            "id": "A1",
            "object": "Device",
            "version": "v1",
            "conds": [],
            "writeback": {"edits": [{"obj": "Device"}], "effects": []},
        }
    ]
    seen = evidence(objectType="Device", primaryKey="id", rows=[{"id": "d-known", "enabled": False}])
    payload = json.loads(agent.prompt(row, [seen])[1]["content"])
    assert payload["observedActionTargets"][0]["objectIds"] == ["d-known"]
    assert payload["catalog"]["relations"] == [] and payload["parallelRelationGroups"] == []
    with pytest.raises(AppError, match="不涉及已读取的动作目标"):
        agent.validate(inspect(), row, [seen])
    # A condition expression is not parsed or guessed into a dependency graph.
    row.contract["actions"][0]["conds"] = [{"expr": "已登记的复杂条件"}]
    assert len(json.loads(agent.prompt(row, [seen])[1]["content"])["catalog"]["relations"]) == 2


def test_target_read_evidence_still_required_and_generic_preconfirmation_is_discouraged():
    row = relational_task()
    row.context = {"actionSuggestions": "confirm-required"}
    proposal = {
        "kind": "propose_action",
        "actionType": "A1",
        "objKind": "O1",
        "objId": "d-known",
        "params": {},
        "expectedTypeVersion": "v1",
        "evidenceStepIds": ["r1s002"],
    }
    wrong = evidence(objectType="Other", primaryKey="id", rows=[{"id": "d-known"}])
    with pytest.raises(AppError, match="真实主键"):
        agent.validate(proposal, row, [wrong])
    guide = agent.prompt(row, [])[0]["content"]
    assert "用户给出的对象编号是读取线索" in guide and "不用clarify再次问" in guide
