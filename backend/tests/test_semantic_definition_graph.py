"""Definition DAG and observation checks use no database or external model."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError
from app.modules.semantics import engine, service


def definition(expression):
    return {"name": "测试条件", "description": "", "objectType": "Asset",
            "expression": expression, "freshnessSeconds": 300}


def ref(code):
    return {"kind": "condition", "condition": code, "version": 1}


@pytest.mark.asyncio
async def test_shared_definition_dag_retains_transitive_fields_and_reads_versions_once(monkeypatch):
    definitions = {
        "BC-leaf": definition({"kind": "field", "field": "location", "op": "notNull"}),
        "BC-left": definition(ref("BC-leaf")),
        "BC-right": definition({"kind": "all", "children": [ref("BC-leaf"),
            {"kind": "field", "field": "archived", "value": False}]}),
    }
    async def snapshot(session, user, code, revision, *, inactive=False):
        assert revision == 1
        return definitions[code]
    load = AsyncMock(side_effect=snapshot)
    monkeypatch.setattr(service, "snapshot", load)
    monkeypatch.setattr(service.resource_catalog, "definition", AsyncMock(return_value={
        "properties": [{"api": "location", "type": "string"},
                       {"api": "archived", "type": "boolean"}], "resourceVersion": "v1"}))
    snapshots = {}
    fields, _ = await service.compile_definition(None, None, definition({"kind": "all", "children": [
        ref("BC-left"), ref("BC-right"), ref("BC-leaf")]}), snapshots=snapshots)
    assert fields == {"location", "archived"}
    assert load.await_count == 3
    assert set(snapshots) == {"BC-leaf:1", "BC-left:1", "BC-right:1"}


@pytest.mark.asyncio
async def test_preloaded_dependency_is_validated_and_cycles_remain_rejected(monkeypatch):
    definitions = {"BC-b:1": definition(ref("BC-c")), "BC-c:1": definition(ref("BC-b"))}
    with pytest.raises(AppError, match="循环"):
        await service.compile_definition(None, None, definition(ref("BC-b")), snapshots=definitions)


def test_typed_numeric_null_comparison_matches_compiled_adapters():
    from app.modules.action.condition_expr import evaluate
    from app.modules.semantics.contracts import expression
    for operator, expected in (("eq", "false"), ("ne", "true")):
        node = {"kind": "field", "field": "amount", "op": operator, "value": None}
        result = engine.evaluate(node, {"amount": {"status": "observed", "value": "2.0", "dataType": "decimal"}})
        assert result["truth"] == expected
        assert evaluate(expression(node, "Asset"), {("Asset", "amount"): 2}, semantics=2) == (expected == "true")


def test_shared_subtrees_emit_evidence_reference_instead_of_repeated_expansion():
    definitions = {}
    for i in range(8):
        child = ref(f"BC-{i + 1}") if i < 7 else {"kind": "field", "field": "ready", "value": True}
        definitions[f"BC-{i}:1"] = definition({"kind": "all", "children": [child] * 20})
    result = engine.evaluate(ref("BC-0"), {"ready": {"status": "observed", "value": True}}, definitions)
    assert result["truth"] == "true"
    import json
    assert len(json.dumps(result)) < 25000


def test_history_validity_rechecks_source_definition_without_rewriting_receipt():
    at = datetime(2026, 11, 15, tzinfo=UTC)
    row = SimpleNamespace(invalidated_at=None, invalidation_reason=None,
                          result={"sourceDefinition": "before", "truth": "true"},
                          expires_at=at + timedelta(minutes=5))
    assert service.observation_validity(row, {"resourceVersion": "after"}, at=at)[0] == "invalidated"
    assert row.result == {"sourceDefinition": "before", "truth": "true"}
    assert service.observation_validity(row, {"resourceVersion": "before"}, at=at)[0] == "observed"
    assert service.observation_validity(row, {"resourceVersion": "before"}, at=at + timedelta(minutes=6))[0] == "expired"
    current = {"resourceVersion": "before", "compositionStamp": "abc"}
    assert service.observation_validity(row, current, at=at) == ("invalidated", "补充来源组合已变化，需要重新核验")
    assert service.observation_validity(row, {"resourceVersion": "before", "compositionStamp": "0"}, at=at)[0] == "observed"
    row.result["compositionStamp"] = "abc"
    assert service.observation_validity(row, {"resourceVersion": "before", "compositionStamp": "0"}, at=at)[0] == "invalidated"
    row.result["compositionStamp"] = "abc"
    assert service.observation_validity(row, current, at=at)[0] == "observed"


@pytest.mark.asyncio
async def test_read_and_invalidation_take_the_same_object_lock(monkeypatch):
    from app.db import dialects
    from app.modules.qa import readonly

    events = []
    async def lock(session, key):
        events.append(("lock", key))
    async def read(session, user, arguments):
        events.append(("read", arguments["objectIds"][0]))
        return {"rows": [{"location": "A"}], "fieldTypes": {"location": "string"},
                "complete": True, "sources": [], "observedAt": datetime.now(UTC).isoformat()}
    async def update(statement):
        events.append(("invalidate",))
    @asynccontextmanager
    async def reads(session):
        yield
    monkeypatch.setattr(dialects, "get_adapter", lambda session: SimpleNamespace(xact_lock=lock))
    monkeypatch.setattr(readonly, "shared_local_reads", reads)
    monkeypatch.setattr(service, "snapshot", AsyncMock(return_value=definition(
        {"kind": "field", "field": "location", "op": "notNull"})))
    monkeypatch.setattr(service.resource_catalog, "definition", AsyncMock(return_value={
        "properties": [{"api": "location", "name": "位置", "type": "string"}], "resourceVersion": "v1"}))
    monkeypatch.setattr(service.goal_reads, "objects", read)
    session = SimpleNamespace(info={"business_conditions_ready": True, "condition_facts_ready": False}, execute=update)
    await service.evaluate(session, SimpleNamespace(id="U1"), "BC-one", 1, "A", retain=False)
    await service.invalidate(session, "Asset", "A")
    assert events == [("lock", "condition.observation.dependencies"),
                      ("lock", "condition.observation.Asset.A"), ("read", "A"),
                      ("lock", "condition.observation.dependencies"),
                      ("lock", "condition.observation.Asset.A"), ("invalidate",)]


@pytest.mark.asyncio
async def test_v2_rule_preserves_exact_decimal_while_legacy_behavior_is_retained():
    from decimal import Decimal

    from sqlalchemy import Column, MetaData, Numeric, Table

    from app.modules.dynamic.rule_runtime import Expression, parse_expression

    table = Table("asset_amounts", MetaData(), Column("amount", Numeric))
    prop = SimpleNamespace(api_name="amount", display_name="金额", source_column="amount",
                           backing_column="amount", is_sensitive=False, visibility="normal", transform="")
    obj = SimpleNamespace(code="Asset", api_name="Asset", display_name="资产", properties=[prop])
    governed = SimpleNamespace(table=table, source_sql=None, projection=None)
    row = {"amount": Decimal("0.10000000000000001")}
    at = datetime(2026, 11, 15, tzinfo=UTC)
    legacy_tree = parse_expression("Asset.amount == 0.1")
    assert (await Expression(legacy_tree, obj, governed).run(row, at))[0] is True
    tree = parse_expression("Asset.amount == 0.1")
    tree.condition_semantics = 2
    assert (await Expression(tree, obj, governed).run(row, at))[0] is False
