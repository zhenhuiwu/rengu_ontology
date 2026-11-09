"""Saved revision selection never borrows a newly published or renamed dependency."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError
from app.modules.static import metric_execution_contract as contracts
from app.modules.static.metric_versions import FIELDS, exec_def


def saved_definition(formula="COUNT(order)"):
    saved = {key: "" for key in FIELDS}
    saved.update(api="OldMetricApi", name="旧口径", formula=formula, status="已发布",
                 dims=[], variants=[], execDef={"timeField": "order.created_at"})
    return saved


def test_revision_requires_real_unambiguous_execution_contract():
    saved = saved_definition()
    row = {"ver": "v1", "definition": saved}
    with pytest.raises(AppError) as missing:
        contracts._saved_revision("metric", "v1", [row])
    assert missing.value.code == "METRIC_VERSION_UNAVAILABLE"
    row["executionContract"] = {"schema": 1, "digest": "real-saved-contract"}
    resolved = contracts._saved_revision("metric", "v1", [row, deepcopy(row)])
    assert resolved["formula"] == saved["formula"]
    assert exec_def(resolved["def"])["timeField"] == "order.created_at"
    conflicting = deepcopy(row)
    conflicting["definition"]["formula"] = "SUM(order.amount)"
    with pytest.raises(AppError) as ambiguous:
        contracts._saved_revision("metric", "v1", [row, conflicting])
    assert ambiguous.value.code == "METRIC_VERSION_AMBIGUOUS"


@pytest.mark.asyncio
async def test_parent_contract_preserves_canonical_dependency_after_api_reuse(monkeypatch):
    saved = saved_definition()
    execution = {"normalizedDefinition": {**saved, "formula": 'COUNT("order")'}, "digest": "saved"}
    parent = {"dependencies": [{"reference": "OldMetricApi", "id": "original_metric", "version": "v1",
                                "definition": saved, "executionContract": execution}]}
    monkeypatch.setattr(contracts, "check_func", lambda *args: None)
    current = AsyncMock(return_value=SimpleNamespace(id=42))
    monkeypatch.setattr(contracts, "_current", current)
    monkeypatch.setattr(contracts, "validate_execution_contract", AsyncMock())
    session = SimpleNamespace()
    resolved = await contracts.resolve_metric_revision(
        session, object(), "OldMetricApi", "v1", parent_contract=parent,
    )
    current.assert_awaited_once_with(session, "original_metric")
    assert resolved["id"] == "original_metric"
    assert resolved["version"] == "v1"
    assert resolved["formula"] == 'COUNT("order")'
    assert resolved["savedFormula"] == "COUNT(order)"
    assert resolved["dataMode"] == "current"


def test_relation_plan_is_an_execution_definition_not_display_text():
    plan = {"schema": 1, "root": {"alias": "o", "objectType": "order"}, "joins": [],
            "measures": [{"id": "orders", "aggregation": "count", "grain": ["o"], "allocation": "exclusive"}],
            "dimensions": []}
    assert exec_def([{"k": "关系聚合", "v": plan}])["relationPlan"] == plan
    assert exec_def([])["relationPlan"] is None


@pytest.mark.asyncio
async def test_missing_contract_only_allows_unpinned_current_definition():
    metric = {"id": "legacy", "version": "v1"}
    assert await contracts.validate_execution_contract(SimpleNamespace(), object(), metric) is None
    with pytest.raises(AppError) as missing:
        await contracts.validate_execution_contract(
            SimpleNamespace(), object(), {**metric, "requiresExecutionContract": True},
        )
    assert missing.value.code == "METRIC_VERSION_UNAVAILABLE"
