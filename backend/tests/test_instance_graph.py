from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import Column, String

from app.modules.ontology_algebra.instance_graph import Graph, bind_value, join_token, trace_path


def test_relationship_keys_preserve_large_numeric_ids_and_timezone_equivalence():
    code = 9_007_199_254_740_997
    assert join_token(code, "number") == join_token(Decimal(f"{code}.0"), "number")
    assert join_token(code, "number") != join_token(code + 1, "number")
    assert join_token("2026-11-20T20:00:00+08:00", "datetime") == datetime(2026, 11, 20, 12, tzinfo=UTC)
    assert bind_value(Column("id", String(256)), "x" * 200, "id") == "x" * 200


@pytest.mark.asyncio
async def test_many_to_many_edges_retain_each_authorized_instance_endpoint(monkeypatch):
    graph = Graph(None, None)
    columns = {name: object() for name in ("source_key", "bridge_in", "bridge_out", "target_key")}
    bound = SimpleNamespace(cols=columns, props={key: SimpleNamespace(data_type="string") for key in columns})
    left, other, right = ("parent", "A"), ("parent", "B"), ("child", "C")

    async def binding(kind):
        return kind, bound, "id", list(columns)

    async def read(kind, lookup, values, fields=(), **kwargs):
        if kind == "parent":
            return [(left, {}, {"source_key": "a"}), (other, {}, {"source_key": "b"})]
        if kind == "bridge":
            return [(('bridge', 'e'), {}, {"bridge_in": "a", "bridge_out": "c"})]
        return [(right, {"objectType": "child", "objectId": "C"}, {"target_key": "c"})]

    monkeypatch.setattr(graph, "binding", binding)
    monkeypatch.setattr(graph, "read", read)
    link = {"id": "link", "name": "标签", "from": "parent", "to": "child", "fromProp": "source_key",
            "toProp": "target_key", "via": "bridge", "viaFromProp": "bridge_in", "viaToProp": "bridge_out"}
    [(source, target, edge)] = [item async for item in graph.neighbors(link, True, ["A", "B"])]
    assert (source, target) == (left, right)
    assert trace_path({source: (None, None), target: (source, edge)}, target) == {
        "nodes": [{"objectType": "parent", "objectId": "A"}, {"objectType": "child", "objectId": "C"}],
        "edges": [edge],
    }
