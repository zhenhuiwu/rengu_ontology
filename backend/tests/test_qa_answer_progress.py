"""Answer synthesis and planner progress contracts, without business reads."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.modules.qa import chain, definition_answers, task_agent
from tests.test_qa_goal_agent import evidence, task


def test_definition_explanation_is_not_replaced_with_property_dump():
    items = {
        "link:R1": "关系「归属」：平台通过设备编号关联设备。",
        "object:O1": "对象「平台」：属性：名称、状态、位置。",
    }
    explanation = "它核对每个平台的设备引用能否对应到设备记录；这里说明定义，没有检查实际数据。"
    result = definition_answers.snapshot(["link:R1"], items, explanation)["answer"]
    assert result["text"] == explanation
    assert "位置" not in result["text"]
    assert items["link:R1"] in result["table"]["items"][0]["c0"]
    assert definition_answers.snapshot(["hidden"], items, explanation) is None
    assert definition_answers.snapshot(["link:R1"], items, " ") is None
    assert definition_answers.snapshot(["link:R1"], items)["answer"]["text"].startswith(items["link:R1"])


def test_definition_context_accepts_explanation_without_weakening_reset_contract():
    payload = {"ids": ["link:R1"], "resetContext": False, "explanation": "解释"}
    session = SimpleNamespace(info={})
    assert chain._definition_context_snapshot({"answer": {}}, payload, session)["contextReset"] is False
    for invalid in (
        {**payload, "resetContext": "false"},
        {**payload, "sql": "select 1"},
        {**payload, "explanation": []},
    ):
        assert chain._definition_context_snapshot({}, invalid, session) is None


async def test_unbound_explanation_uses_same_single_model_call_and_preserves_evidence(monkeypatch):
    items = {"link:R1": "关系「归属」：平台引用设备。"}
    monkeypatch.setattr(definition_answers, "evidence", AsyncMock(return_value=items))
    model = SimpleNamespace(
        generate_json=AsyncMock(
            return_value=json.dumps(
                {
                    "definition": {
                        "ids": ["link:R1"],
                        "resetContext": False,
                        "explanation": "核对引用是否符合关系定义，不表示已经查过数据。",
                    }
                },
                ensure_ascii=False,
            )
        )
    )
    result = await chain.unbound_definition_answer(
        SimpleNamespace(info={}), None, None, model, "只解释关联检查含义"
    )
    assert result["answer"]["text"].startswith("核对引用")
    assert model.generate_json.await_count == 1


def test_completed_inspection_is_removed_from_action_menu_but_evidence_remains():
    row = task()
    checked = evidence(operation="inspect_relation", relationId="R1")
    checked.params = {"kind": "inspect_relation", "relationId": "R1", "purpose": "检查"}
    messages = task_agent.prompt(row, [checked])
    payload = json.loads(messages[1]["content"])
    assert "inspect_relation" not in payload["availableDecisions"]
    assert '{"kind":"inspect_relation"' not in messages[0]["content"]
    assert payload["inspectableRelationIds"] == []
    assert payload["completedRelationEvidence"] == {"R1": checked.kind}
    assert payload["observations"][0]["result"] == checked.result
    assert "read_objects" in payload["availableDecisions"]
    row.contract["relations"].append({"id": "R2"})
    assert json.loads(task_agent.prompt(row, [checked])[1]["content"])["inspectableRelationIds"] == ["R2"]
    checked.goal_revision = 0
    assert json.loads(task_agent.prompt(row, [checked])[1]["content"])["inspectableRelationIds"] == [
        "R1",
        "R2",
    ]
