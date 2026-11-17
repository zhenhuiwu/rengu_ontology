"""Regression source for ontology navigation. Run only with user authorization."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.modules.qa import discovery_answer, goal_reads, goal_runtime, ontology_exploration, resource_catalog


@pytest.mark.asyncio
async def test_answer_explores_definition_then_traverses_real_relation(monkeypatch):
    actor = SimpleNamespace(api_scopes=None)
    state = {"definitions": set(), "records": []}
    monkeypatch.setattr(resource_catalog, "definition", AsyncMock(return_value={"name": "类型甲", "resourceVersion": "v1"}))
    search = AsyncMock(return_value={"items": [{"kind": "relations", "id": "edge",
        "endpoints": {"from": "TypeA", "to": "TypeB", "fromProp": "fk", "toProp": "pk"}}],
        "nextCursor": "next", "complete": False})
    monkeypatch.setattr(resource_catalog, "search", search)
    explored = await discovery_answer.call(None, None, None, actor, "explore_ontology", {"objectType": "TypeA"}, state, None, "有哪些关联", None)
    assert explored["adjacentObjectTypes"] == ["TypeB"]
    assert explored["nextCursor"] == "next" and not explored["complete"]
    arguments = {"id": "edge", "mode": "navigate", "objectType": "TypeA", "objectIds": ["row1"]}
    with pytest.raises(ValueError, match="先读取关系定义"):
        await discovery_answer.call(None, None, None, actor, "query_relation", arguments, state, None, "查关联对象", None)
    monkeypatch.setattr(resource_catalog, "read", AsyncMock(return_value={"id": "edge"}))
    await discovery_answer.call(None, None, None, actor, "read_definition", {"kind": "relations", "id": "edge"}, state, None, "", None)
    navigate = AsyncMock(return_value={"rows": [{"id": "b1"}], "complete": True})
    monkeypatch.setattr(goal_reads, "relation", navigate)
    result = await discovery_answer.call(None, None, None, actor, "query_relation", arguments, state, None, "查关联对象", None)
    assert result["rows"] == [{"id": "b1"}]
    navigate.assert_awaited_once_with(None, actor, arguments)


def test_relation_followup_retains_origin_and_time():
    original = {"id": "edge", "mode": "navigate", "objectType": "TypeA", "objectIds": ["row1"], "asOf": "2026-01-01T00:00:00Z", "relatedPage": 1}
    turn = {"turnId": "T1", "discoveryReads": [{"tool": "query_relation", "arguments": original}]}
    decision = discovery_answer.Tool(kind="tool", name="query_relation", arguments={"relatedPage": 2},
        context={"mode": "continue", "turnId": "T1", "replace": ["relatedPage"]})
    result = discovery_answer.continued_arguments(decision, [turn])
    assert result == {**original, "relatedPage": 2}
    assert original["relatedPage"] == 1


@pytest.mark.asyncio
async def test_goal_relation_tracks_both_sides_for_future_changes(monkeypatch):
    monkeypatch.setattr(resource_catalog, "definition", AsyncMock(return_value={"from": "TypeA", "to": "TypeB", "fromProp": "fk", "toProp": "id"}))
    remember = AsyncMock()
    monkeypatch.setattr(goal_runtime, "remember_dependency", remember)
    config = {"scope": [{"objectType": "TypeA", "objectIds": ["row1"]}]}
    await goal_runtime.remember_tool(None, None, config, "query_relation", {"id": "edge", "objectType": "TypeA", "fields": ["state"]})
    assert config["observationObjectTypes"] == ["TypeA", "TypeB"]
    assert config["scope"] == [{"objectType": "TypeA", "objectIds": ["row1"]}]
    assert remember.await_count == 3
