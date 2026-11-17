"""Metric and relation predicates require real service evidence and complete declared ranges."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.modules.semantics import engine, service
from app.modules.semantics.schemas import Condition


AT = datetime(2026, 11, 15, 8, tzinfo=UTC)
VERSION = "a" * 64


def proof(rows, **extra):
    return {
        "rows": rows,
        "sources": [{"objectType": "Asset", "sourceType": "PostgreSQL"}],
        "observedAt": AT.isoformat(),
        "complete": True,
        **extra,
    }


@pytest.fixture
def readers(monkeypatch):
    metric = {"name": "设备数量", "unit": "台", "resourceVersion": VERSION}
    relation = {"name": "所属工单", "from": "Asset", "to": "Ticket", "resourceVersion": VERSION}
    objects = {
        "rowAccess": "all",
        "primaryKey": "code",
        "resourceVersion": "b" * 64,
        "properties": [{"api": "status", "type": "string"}],
    }

    async def definition(session, user, kind, code):
        return {"metrics": metric, "relations": relation, "objects": objects}[kind]

    metadata = AsyncMock(side_effect=definition)
    monkeypatch.setattr(service.resource_catalog, "definition", metadata)
    monkeypatch.setattr(service, "now", lambda: AT)
    return SimpleNamespace(metric=metric, relation=relation, objects=objects, metadata=metadata)


@pytest.mark.asyncio
async def test_metric_uses_fixed_version_and_single_exact_result(readers, monkeypatch):
    read = AsyncMock(return_value=proof([{"value": "0.10000000000000001"}]))
    monkeypatch.setattr(service.goal_reads, "metric", read)
    node = Condition(kind="metric", metric="M-count", metric_version="v1", op="eq", value=0.1)
    fact, dependencies = await service.read_resource_fact(None, None, node, "Asset", "A1", 300)
    assert engine.evaluate(node, {engine.evidence_key(node): fact})["truth"] == "false"
    assert dependencies == {"Asset"}
    assert read.await_args.args[3]["metricVersion"] == "v1"
    assert fact["unit"] == "台"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result",
    [
        proof([]),
        proof([{"value": 1}, {"value": 2}]),
        proof([{"value": True}]),
        proof([{"value": 1}], complete=False),
        proof([{"value": 1}], observedAt=(AT - timedelta(hours=1)).isoformat()),
        proof([{"value": 1}], sources=[]),
    ],
)
async def test_metric_incomplete_missing_stale_or_ambiguous_is_unverifiable(readers, monkeypatch, result):
    monkeypatch.setattr(service.goal_reads, "metric", AsyncMock(return_value=result))
    with pytest.raises(ValueError):
        await service.read_resource_fact(
            None,
            None,
            Condition(kind="metric", metric="M-count", metric_version="v1", value=0),
            "Asset",
            "A1",
            300,
        )


def relation_page(rows, total, page=1, following=None, complete=True):
    return proof(
        rows,
        root=proof([{"code": "A1"}]),
        primaryKey="code",
        fieldTypes={"status": "string"},
        total=total,
        page=page,
        size=200,
        relatedNextPage=following,
        complete=complete,
    )


@pytest.mark.asyncio
async def test_relation_counts_all_pages_then_applies_explicit_target_condition(readers, monkeypatch):
    pages = [
        relation_page(
            [{"code": f"T{i}", "status": "open"} for i in range(200)], 201, following=2, complete=False
        ),
        relation_page([{"code": "T200", "status": "closed"}], 201, page=2, complete=False),
    ]
    read = AsyncMock(side_effect=pages)
    monkeypatch.setattr(service.goal_reads, "relation", read)
    node = Condition(
        kind="relation",
        relation="L-ticket",
        resource_version=VERSION,
        measure="count",
        match={"status": {"op": "eq", "value": "closed"}},
        value=1,
    )
    reserve = AsyncMock()
    fact, dependencies = await service.read_resource_fact(
        None, None, node, "Asset", "A1", 300, reserve_read=reserve
    )
    assert fact["value"] == 1 and fact["rangeTotal"] == 201 and fact["pages"] == 2
    assert dependencies == {"Asset", "Ticket"}
    assert read.await_args_list[0].args[2]["relatedPage"] == 1
    assert read.await_args_list[1].args[2]["relatedPage"] == 2
    assert engine.evaluate(node, {engine.evidence_key(node): fact})["truth"] == "true"
    assert reserve.await_count == 4


@pytest.mark.asyncio
async def test_relation_zero_is_only_proven_for_fully_authorized_complete_range(readers, monkeypatch):
    read = AsyncMock(return_value=relation_page([], 0))
    monkeypatch.setattr(service.goal_reads, "relation", read)
    node = Condition(kind="relation", relation="L-ticket", measure="exists", value=False)
    fact, _ = await service.read_resource_fact(None, None, node, "Asset", "A1", 300)
    assert fact["value"] is False
    readers.objects["rowAccess"] = "scoped"
    read.reset_mock()
    with pytest.raises(ValueError, match="行权限"):
        await service.read_resource_fact(None, None, node, "Asset", "A1", 300)
    read.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "page",
    [
        relation_page([], 1),
        relation_page([], 0, complete=False),
        relation_page([{"code": "T1"}, {"code": "T1"}], 2),
        relation_page([{"code": "T1"}], 1, following=3),
        None,
    ],
)
async def test_relation_partial_or_duplicate_identity_never_proves_count(readers, monkeypatch, page):
    if page is None:
        page = relation_page([], 0)
        page["root"] = proof([])
    monkeypatch.setattr(service.goal_reads, "relation", AsyncMock(return_value=page))
    with pytest.raises(ValueError):
        await service.read_resource_fact(
            None,
            None,
            Condition(kind="relation", relation="L-ticket", measure="count", value=0),
            "Asset",
            "A1",
            300,
        )


def test_schema_rejects_unfixed_versions_pagination_unsupported_or_unbounded_literals():
    for raw in [
        {"kind": "metric", "metric": "M", "value": 0},
        {"kind": "metric", "metric": "M", "metricVersion": "v1", "query": {"page": 1}, "value": 0},
        {"kind": "relation", "relation": "L", "measure": "exists", "value": 1},
        {"kind": "relation", "relation": "L", "match": {"status": "open"}, "value": 0},
        {"kind": "field", "field": "amount", "value": 1 << 257},
        {"kind": "field", "field": "name", "value": "A\x00B"},
    ]:
        with pytest.raises(ValidationError):
            Condition.model_validate(raw)


@pytest.mark.asyncio
async def test_save_pins_chosen_resource_contract_and_old_pin_cannot_silently_move(readers):
    definition = {
        "name": "无工单设备",
        "objectType": "Asset",
        "description": "",
        "expression": {"kind": "relation", "relation": "L-ticket", "measure": "count", "value": 0},
    }
    pinned = await service.pin_resources(None, None, definition)
    assert pinned["expression"]["resourceVersion"] == VERSION
    readers.relation["resourceVersion"] = "c" * 64
    from app.core.errors import Conflict

    with pytest.raises(Conflict):
        await service.pin_resources(None, None, pinned)


@pytest.mark.asyncio
async def test_relation_match_null_is_known_null_and_missing_property_is_unverifiable(readers, monkeypatch):
    read = AsyncMock(return_value=relation_page([{"code": "T1", "status": None}], 1))
    monkeypatch.setattr(service.goal_reads, "relation", read)
    node = Condition(
        kind="relation", relation="L", measure="count", value=1, match={"status": {"op": "isNull"}}
    )
    fact, _ = await service.read_resource_fact(None, None, node, "Asset", "A1", 300)
    assert fact["value"] == 1
    read.return_value = relation_page([{"code": "T1"}], 1)
    with pytest.raises(ValueError, match="属性事实"):
        await service.read_resource_fact(None, None, node, "Asset", "A1", 300)


@pytest.mark.asyncio
async def test_relation_read_limit_returns_unknown_and_never_uses_first_page_count(readers, monkeypatch):
    async def page(session, user, args):
        number = args["relatedPage"]
        return relation_page(
            [{"code": f"T{number}-{i}"} for i in range(200)],
            2001,
            page=number,
            following=number + 1,
            complete=False,
        )

    read = AsyncMock(side_effect=page)
    monkeypatch.setattr(service.goal_reads, "relation", read)
    with pytest.raises(ValueError, match="2000"):
        await service.read_resource_fact(
            None,
            None,
            Condition(kind="relation", relation="L", measure="count", value=2000),
            "Asset",
            "A1",
            300,
        )
    assert read.await_count == 10
