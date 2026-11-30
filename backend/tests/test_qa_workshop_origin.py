from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.modules.qa import workshop_origin as origin
from app.modules.qa.models import TurnKind, TurnStatus


@pytest.mark.asyncio
async def test_selected_read_drives_page_even_when_next_read_is_broader(monkeypatch):
    first = {"tool": "query_objects", "arguments": {"objectType": "item", "filters": {"state": "open"}}}
    second = {"tool": "query_objects", "arguments": {"objectType": "item"}}
    turn = SimpleNamespace(is_seed=False, status=TurnStatus.done, kind=TurnKind.answer,
                           snapshot={"answer": {"workshopReadIndex": 0, "discoveryReads": [first, second]}})
    monkeypatch.setattr(origin.retained, "authorize_history", AsyncMock())
    session = SimpleNamespace(scalar=AsyncMock(return_value=turn))
    user = SimpleNamespace(ontology_id=41)
    assert await origin.from_turn(session, user, "T", {}) == first["arguments"]
    origin.retained.authorize_history.assert_awaited_once_with(session, user, turn)


@pytest.mark.asyncio
async def test_selected_federated_plan_never_falls_back_to_auxiliary_unfiltered_read(monkeypatch):
    from app.modules.qa import workshop_query_source

    turn = SimpleNamespace(is_seed=False, status=TurnStatus.done, kind=TurnKind.answer,
        snapshot={"answer": {"workshopReadIndex": 1, "discoveryReads": [
            {"tool": "query_objects", "arguments": {"objectType": "probe"}},
            {"tool": "query_plan", "arguments": {}}]}})
    monkeypatch.setattr(origin.retained, "authorize_history", AsyncMock())
    monkeypatch.setattr(workshop_query_source, "legacy_turn_source", AsyncMock(return_value=None))
    assert await origin.from_turn(SimpleNamespace(scalar=AsyncMock(return_value=turn)),
                                  SimpleNamespace(ontology_id=19), "T", {}) is None


def test_generated_algebra_preserves_filter_and_identity_intersection():
    expr = {"kind": "filter", "source": {"kind": "base", "objectType": "line"},
            "filters": {"quantity": {"op": "gte", "value": 0}}, "kw": "A", "objectIds": ["003"]}
    assert origin.read_source("query_object_set", {"expression": expr}, {}) == {
        "objectType": "line", "kw": "A", "filters": {"quantity": {"op": "gte", "value": 0}}, "objectIds": ["003"]}


@pytest.mark.asyncio
async def test_dynamic_goal_handoff_retains_the_pinned_collection_predicate(monkeypatch):
    from app.modules.delivery import collections

    predicate = {"status": ["open"]}
    get = AsyncMock(return_value=SimpleNamespace(definition={"mode": "dynamic", "query": {"filters": predicate}}))
    monkeypatch.setattr(collections, "definition", get)
    scope = {"objectType": "item", "dynamic": True, "collection": {"id": "queue", "version": 2}}
    expression = await origin.dynamic_goal_expression(None, None, "item", [scope])
    assert expression == {"kind": "filter", "source": {"kind": "base", "objectType": "item"}, "filters": predicate,
                          "kw": "", "objectIds": []}
    get.assert_awaited_once_with(None, None, "queue", version=2, object_type="item")
