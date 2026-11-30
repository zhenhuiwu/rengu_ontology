import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.modules.qa import discovery_answer, ontology_subgraph
from app.modules.qa.aggregate_request import exact_aggregate, exact_result_text, repeated_count_text


def test_exact_repeat_count_uses_this_turn_and_declines_partial_or_grouped_counts():
    question = "沿用上一轮筛选条件，重新查询。只给出本轮实际筛选的编号和匹配条数。"
    record = {"tool": "query_objects", "arguments": {"objectType": "asset", "filters": {"id": "test1"}},
              "result": {"primaryKey": "id", "complete": True, "total": 0, "totalExact": True}}
    assert repeated_count_text(question, [record]) == "本轮按编号 test1 重新查询，匹配 0 条。"
    assert repeated_count_text("解释这项业务", [record]) is None
    record["result"]["sourceComplete"] = False
    assert repeated_count_text(question, [record]) is None
    record["result"]["sourceComplete"] = True
    record["arguments"]["groupBy"] = ["id"]
    assert repeated_count_text(question, [record]) is None

def graph():
    return {
        "objectNames": {"asset": "资产"},
        "subgraph": {"objects": [{
            "id": "asset", "name": "资产", "dataReady": True,
            "properties": [{"api": "state", "name": "阶段", "type": "enum"},
                           {"api": "cost", "name": "金额", "type": "decimal"}],
        }]},
        "preloadedDefinitions": {("objects", "asset")}, "statusLabel": "",
    }


def test_exact_aggregate_declines_filters_ambiguous_names_and_nonnumeric_fields():
    grounded = graph()
    assert exact_aggregate("当前资产共多少条？", grounded)["aggregates"] == [{"op": "count", "name": "recordCount"}]
    assert exact_aggregate("按阶段统计资产的金额均值", grounded)["aggregates"][0]["op"] == "avg"
    assert exact_aggregate("按阶段统计上个月资产的金额合计", grounded) is None
    assert exact_aggregate("按阶段统计资产的阶段合计", grounded) is None
    grounded["objectNames"]["other"] = "资产"
    assert exact_aggregate("当前资产共多少条？", grounded) is None


def test_quoted_filter_preserved_in_count_and_sum():
    grounded = graph()
    props = grounded["subgraph"]["objects"][0]["properties"]
    question = "只统计阶段为「在用」的资产，给出记录数和金额合计。"
    assert exact_aggregate(question, grounded) is None
    props[0]["filterable"] = True
    args = exact_aggregate(question, grounded)
    assert args["filters"] == {"state": "在用"}
    record = {"tool": "query_objects", "arguments": args, "result": {
        "complete": True, "rows": [{"recordCount": 0, "measureValue": None}],
    }}
    text = exact_result_text(record, grounded)
    assert "在用" in text and "0 条记录" in text and "没有可用数值" in text
    record["result"]["sourceComplete"] = False
    assert exact_result_text(record, grounded) is None
    props[0]["enumValues"] = ["ACTIVE(在用)"]
    assert exact_aggregate(question, grounded) is None
    assert exact_aggregate("查看最新资产", grounded) is None


@pytest.mark.asyncio
async def test_first_turn_grouped_question_answers_from_authorized_read(monkeypatch):
    monkeypatch.setattr(ontology_subgraph, "extract_subgraph", AsyncMock(return_value=graph()))
    query = AsyncMock(return_value={"rows": [{"state": "在用", "recordCount": 2, "measureValue": "5.00"}],
                                    "total": 1, "complete": True})
    monkeypatch.setattr(discovery_answer.goal_reads, "objects", query)
    definition = AsyncMock(return_value={"id": "asset"})
    monkeypatch.setattr(discovery_answer.resource_catalog, "definition", definition)
    model = AsyncMock(return_value=json.dumps({"kind": "answer", "basis": "data", "text": "在用资产有两项，共计5元。",
                                                "evidence": [1], "tableFrom": 1}))
    monkeypatch.setattr(discovery_answer, "timed_generate_json", model)
    session, user = SimpleNamespace(info={}), SimpleNamespace(func={}, api_scopes=None)
    result = await discovery_answer.answer(session, None, None, user, "按阶段统计资产的记录数和金额合计。",
                                           first_unscoped_turn=True)
    definition.assert_awaited_once_with(session, user, "objects", "asset", None)
    query.assert_awaited_once_with(session, user, {
        "objectType": "asset", "groupBy": ["state"], "aggregates": [
            {"op": "count", "name": "recordCount"}, {"op": "sum", "field": "cost", "name": "measureValue"},
        ],
    })
    model.assert_not_awaited()
    assert "2 条记录" in result[1]["answer"]["text"]
    assert result[1]["answer"]["table"]["items"] == query.return_value["rows"]
