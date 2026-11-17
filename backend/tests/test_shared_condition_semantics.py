"""The same versioned business predicate must mean the same thing in every adapter."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.core.errors import AppError
from app.modules.action.condition_expr import Unavailable, evaluate as expression_evaluate
from app.modules.dynamic.lifecycle_contract import guard_passed
from app.modules.qa.goal_acceptance import evaluate as acceptance_evaluate
from app.modules.semantics import engine
from app.modules.semantics.contracts import expression


CASES = [
    ({"kind": "field", "field": "value", "value": True}, {"value": True}, "true"),
    ({"kind": "field", "field": "value", "value": True}, {"value": 1}, "unknown"),
    ({"kind": "field", "field": "value", "value": 2.0}, {"value": 2}, "true"),
    ({"kind": "field", "field": "value", "op": "gte", "value": 0.1}, {"value": Decimal("0.1")}, "true"),
    ({"kind": "field", "field": "value", "value": "1"}, {"value": 1}, "unknown"),
    ({"kind": "field", "field": "value", "op": "isNull"}, {"value": None}, "true"),
    ({"kind": "field", "field": "value", "op": "isNull"}, {}, "unknown"),
    ({"kind": "field", "field": "value", "value": "verified"}, {"value": "closed"}, "false"),
    (
        {"kind": "field", "field": "value", "op": "in", "value": ["normal", "fault"]},
        {"value": "normal"},
        "true",
    ),
    ({"kind": "field", "field": "value", "op": "between", "value": [1, 3]}, {"value": 2}, "true"),
    (
        {
            "kind": "any",
            "children": [
                {"kind": "field", "field": "missing", "value": True},
                {"kind": "field", "field": "value", "value": True},
            ],
        },
        {"value": True},
        "true",
    ),
    ({"kind": "not", "children": [{"kind": "field", "field": "value", "value": True}]}, {}, "unknown"),
]


@pytest.mark.parametrize("node,values,expected", CASES)
@pytest.mark.asyncio
async def test_same_condition_across_expression_lifecycle_goal(node, values, expected):
    facts = {key: {"status": "observed", "value": value} for key, value in values.items()}
    result = engine.evaluate(node, facts)
    assert result["truth"] == expected
    for prefix in ("上下文对象API", "Asset"):
        try:
            passed = expression_evaluate(
                expression(node, prefix), {(prefix, k): v for k, v in values.items()}, semantics=2
            )
            actual = "true" if passed else "false"
        except Unavailable:
            actual = "unknown"
        assert actual == expected
    try:
        passed = guard_passed({"condition": {"id": "BC-test", "version": 1}}, values, {"BC-test:1": node})
        actual = "true" if passed else "false"
    except AppError:
        actual = "unknown"
    assert actual == expected
    at = datetime(2026, 11, 15, tzinfo=timezone.utc)

    async def read(kind, arguments):
        assert kind == "condition"
        return {**result, "observedAt": at.isoformat(), "complete": True, "sources": []}

    checked = await acceptance_evaluate(
        {"kind": "condition", "conditionId": "BC-test", "conditionVersion": 1, "objectId": "A"}, {}, read, at
    )
    assert checked["status"] == {"true": "satisfied", "false": "pending", "unknown": "unverifiable"}[expected]


def test_legacy_text_semantics_are_not_silently_upgraded():
    assert expression_evaluate("Asset.value = 1", {("Asset", "value"): True})
    with pytest.raises(Unavailable):
        expression_evaluate("Asset.value = 1", {("Asset", "value"): True}, semantics=2)


def test_conflicts_and_hypotheses_cannot_become_observed_truth():
    node = {"kind": "not", "children": [{"kind": "field", "field": "value", "value": True}]}
    assert (
        engine.evaluate(node, {"value": {"status": "conflict", "reason": "sources disagree"}})["truth"]
        == "conflict"
    )
    assert engine.evaluate(node, {"value": {"status": "hypothesis", "value": False}})["truth"] == "unknown"


def test_numeric_text_requires_declared_source_type():
    node = {"kind": "field", "field": "amount", "op": "gte", "value": 0.1}
    assert engine.evaluate(node, {"amount": {"status": "observed", "value": "0.1"}})["truth"] == "unknown"
    assert (
        engine.evaluate(node, {"amount": {"status": "observed", "value": "0.1", "dataType": "decimal"}})[
            "truth"
        ]
        == "true"
    )


def test_condition_claim_needs_evaluator_receipt_for_the_same_version():
    from app.modules.qa.discovery_answer import condition_checks

    definition = {
        "tool": "read_definition",
        "arguments": {"kind": "conditions", "id": "BC-one"},
        "result": {"definitionVersion": 2},
    }
    raw = {"tool": "query_objects", "arguments": {}, "result": {"rows": [{"status": "normal"}]}}
    with pytest.raises(ValueError, match="核验器"):
        condition_checks([definition, raw], [1, 2], "data")
    receipt = {
        "tool": "evaluate_condition",
        "arguments": {},
        "result": {
            "condition": "BC-one",
            "version": 1,
            "objectId": "A",
            "truth": "true",
            "observedAt": "now",
            "observationId": "CO-one",
            "definitionVersions": [{"id": "BC-one", "version": 1}],
        },
    }
    with pytest.raises(ValueError, match="所读版本"):
        condition_checks([definition, raw, receipt], [1, 3], "data")
    receipt["result"].update(version=2, definitionVersions=[{"id": "BC-one", "version": 2}], truth="unknown")
    assert condition_checks([definition, receipt], [1, 2], "data")[0]["truth"] == "unknown"
    assert condition_checks([definition], [1], "definition") == []


@pytest.mark.asyncio
async def test_explicit_reference_does_not_capture_legacy_function_names(monkeypatch):
    import ast
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.modules.semantics import contracts

    legacy = ast.parse("condition('custom', 1)", mode="eval")
    assert contracts.reference("condition('custom', 1)") is None
    assert await contracts.expand_rule(None, legacy, None) is legacy
    resolver = AsyncMock(return_value={"kind": "field", "field": "healthy", "value": True})
    monkeypatch.setattr(contracts, "resolve", resolver)
    raw = '{"v":2,"condition":{"id":"BC-one","version":1}}'
    expanded = await contracts.expand_rule(
        None, ast.parse(raw + " == True", mode="eval"), SimpleNamespace(code="Asset", api_name="Asset")
    )
    assert expanded.condition_semantics == 2
    assert expression_evaluate(ast.unparse(expanded), {("Asset", "healthy"): True}, semantics=2)
