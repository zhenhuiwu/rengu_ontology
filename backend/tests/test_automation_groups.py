"""Focused regression cases; frontend acceptance remains the runtime validation."""
import pytest
from pydantic import ValidationError

from app.modules.automation.groups import expand
from app.modules.automation.plan import Plan, Step


def test_collection_items_keep_order_and_exact_ids():
    step = Step.model_validate({
        "id": "each", "name": "逐项", "kind": "foreach",
        "collection": {"id": "SET-test", "version": 1},
        "calls": [{"target": "child", "version": 1,
                   "inputs": {"objectId": {"source": "context", "path": "item"}}}],
    })
    result = expand(step, {"input": {}, "step": {}, "context": {}}, ["0002", "A-1"])
    assert [entry["inputs"] for entry in result["resolved"]] == [{"objectId": "0002"}, {"objectId": "A-1"}]
    assert result["children"] == []
    assert expand(step, {"input": {}, "step": {}, "context": {}}, [])["resolved"] == []


def test_groups_cannot_read_skipped_results_or_have_two_iteration_sources():
    with pytest.raises(ValidationError):
        Step.model_validate({"id": "each", "name": "逐项", "kind": "foreach",
            "collection": {"id": "SET-test", "version": 1}, "items": {"value": [1]},
            "calls": [{"target": "child", "version": 1}]})
    with pytest.raises(ValidationError):
        Plan.model_validate({"steps": [
            {"id": "choice", "name": "分支", "kind": "branch", "condition": {"left": {"value": True}, "op": "eq", "right": {"value": True}}, "otherwise": "join"},
            {"id": "calculation", "name": "计算", "kind": "function", "target": "fn", "version": "v1"},
            {"id": "join", "name": "并行", "kind": "parallel",
             "calls": [{"target": "child", "version": 1, "inputs": {"value": {"source": "step", "path": "calculation.output"}}}]},
        ]})


def test_repeat_is_finite_and_index_is_an_integer():
    step = Step.model_validate({"id": "repeat", "name": "循环", "kind": "repeat", "repeatCount": 3,
        "calls": [{"target": "child", "version": 1, "inputs": {"n": {"source": "context", "path": "itemIndex"}}}]})
    result = expand(step, {"input": {}, "step": {}, "context": {}})
    assert [entry["inputs"]["n"] for entry in result["resolved"]] == [0, 1, 2]
    with pytest.raises(ValidationError):
        Step.model_validate({**step.model_dump(), "repeat_count": 0})


@pytest.mark.asyncio
async def test_confirmed_child_wakes_join_without_recursing_into_own_parent(monkeypatch):
    from app.modules.automation import runner

    visited = []

    class Session:
        origin = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def begin(self):
            return self

        async def scalar(self, statement):
            return self.origin

    async def advance(session, code):
        visited.append(code)
        session.origin = {"parentRunId": "parent"} if code == "child" else {}
        return None

    monkeypatch.setattr(runner, "scoped_sessions", lambda ontology: Session)
    monkeypatch.setattr(runner, "advance", advance)
    await runner.drive("child", 21)
    assert visited == ["child", "parent"]
    visited.clear()
    await runner.drive("child", 21, ancestors=("parent",))
    assert visited == ["child"]
