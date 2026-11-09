"""Unexecuted regressions for actual rule input observations and nested source evidence."""

import ast
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table, literal, select

from app.common.source_read import capture, snapshot


def metadata():
    return {"objectType": "Composite", "kind": "composition", "sourceType": "PostgreSQL",
            "dataVersion": 7, "password": "must-drop", "dataSources": [
                {"objectType": "Child", "table": "child_rows", "dataVersion": 11,
                 "dataSources": [{"objectType": "Nested", "table": "nested_rows", "host": "must-drop"}]}]}


def assert_observation(observed, code):
    source = observed["dataSources"][0]
    assert source["objectType"] == code and source["mode"] == "current-object"
    assert source["sourceType"] == "PostgreSQL" and source["dataVersion"] == 7
    child = source["dataSources"][0]
    assert child["objectType"] == "Child" and child["dataVersion"] == 11
    assert child["dataSources"][0]["objectType"] == "Nested"
    assert child["readAt"] == source["readAt"]
    assert "must-drop" not in json.dumps(observed)


@pytest.mark.asyncio
@pytest.mark.parametrize("storage", ["local", "mirror"])
@pytest.mark.parametrize("read_succeeded", [False, True])
async def test_related_target_records_successful_actual_nested_sources(monkeypatch, storage, read_succeeded):
    from app.modules.dynamic import rule_relations

    tables = MetaData()
    root = Table("device", tables, Column("child_id", String))
    target = Table("child", tables, Column("id", String), Column("reading", Integer))
    obj = SimpleNamespace(code="Device")
    gov = SimpleNamespace(table=root)
    prop = SimpleNamespace(api_name="reading", backing_column="reading", source_column="reading",
                           is_sensitive=False, visibility="visible", transform=None)
    dst = SimpleNamespace(code="Target", properties=[prop])
    dg = SimpleNamespace(table=target, columns=dict(target.c.items()), links={}, projection=None,
                         storage_kind=storage, source_metadata=metadata())
    session = SimpleNamespace(info={}, execute=AsyncMock(return_value=SimpleNamespace(all=lambda: [("c1", 5)])))
    if not read_succeeded:
        session.execute.side_effect = RuntimeError("read failed")
    monkeypatch.setattr(rule_relations, "check_object_read", lambda *_: None)
    monkeypatch.setattr(rule_relations, "read_relation_binding", AsyncMock(return_value=(
        SimpleNamespace(api_name="target"), obj, gov, dst, dg, root.c.child_id, target.c.id)))
    monkeypatch.setattr(rule_relations, "apply_row_filter", AsyncMock(side_effect=lambda statement, *_: statement))
    with capture(session):
        if read_succeeded:
            result = await rule_relations.bind_rule_relations(session, object(),
                ast.parse("related('target', 'reading')", mode="eval"), obj, gov, source_row={"child_id": "c1"})
            assert next(iter(result.values()))[1] == {"c1": 5}
            assert_observation(snapshot(session), "Target")
        else:
            with pytest.raises(RuntimeError, match="read failed"):
                await rule_relations.bind_rule_relations(session, object(),
                    ast.parse("related('target', 'reading')", mode="eval"), obj, gov)
            assert snapshot(session) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("read_succeeded", [False, True])
async def test_existing_row_keeps_composition_proof_only_after_success(monkeypatch, read_succeeded):
    from app.modules.integration import action_edits

    table = Table("composite", MetaData(), Column("id", Integer))
    governed = SimpleNamespace(table=table, storage_kind="local", source_sql=None, projection=None,
                               row_identity="id", columns=dict(table.c.items()), links={}, source_metadata=metadata())
    session = SimpleNamespace(info={}, scalars=AsyncMock(return_value=[1]), execute=AsyncMock(
        return_value=SimpleNamespace(mappings=lambda: SimpleNamespace(one_or_none=lambda: {"id": 1}))))
    if not read_succeeded:
        session.execute.side_effect = RuntimeError("read failed")
    monkeypatch.setattr(action_edits, "identity_rows", lambda _: select(literal(1).label("row_id"), literal("1").label("identity")))
    monkeypatch.setattr(action_edits, "row_filter", AsyncMock(return_value=None))
    with capture(session):
        if read_succeeded:
            assert await action_edits.existing_row(session, SimpleNamespace(ontology_id=8),
                SimpleNamespace(code="Composite"), governed, "1", lock=False) == {"id": 1}
            assert_observation(snapshot(session), "Composite")
        else:
            with pytest.raises(RuntimeError, match="read failed"):
                await action_edits.existing_row(session, SimpleNamespace(ontology_id=8),
                    SimpleNamespace(code="Composite"), governed, "1", lock=False)
            assert snapshot(session) is None


@pytest.mark.asyncio
async def test_scheduled_root_read_carries_nested_sources_into_internal_matches(monkeypatch):
    from app.common import object_identity, sql_guard
    from app.modules.dynamic import metric_rules, rule_runtime
    from app.modules.governance import policy

    table = Table("composite", MetaData(), Column("id", Integer))
    obj = SimpleNamespace(code="Composite", properties=[])
    gov = SimpleNamespace(table=table, storage_kind="local", source_sql=None, projection=None,
                          inherit=None, object_type="Composite", row_identity="id",
                          columns=dict(table.c.items()), links={}, source_metadata=metadata())
    row = {"id": 1, "__row_id": 1, "__identity": "1", "_identity_unique": True}
    session = SimpleNamespace(info={"ontology_id": 8, "function_batch": object()},
        scalar=AsyncMock(return_value=obj), execute=AsyncMock(return_value=SimpleNamespace(
            mappings=lambda: SimpleNamespace(all=lambda: [row]))))
    user = SimpleNamespace(id="U1", ontology_id=8, row_filters={}, attrs={})
    body = SimpleNamespace(mode="snapshot", range="30d", anchor=None, page=1, size=10)
    expression = SimpleNamespace(columns={"id": table.c.id}, bindings={}, has_remote_functions=False,
                                 run=AsyncMock(return_value=(True, "1")))
    monkeypatch.setattr(policy, "enforce", AsyncMock())
    monkeypatch.setattr(sql_guard, "ensure_governed_tables", AsyncMock())
    monkeypatch.setattr(rule_runtime, "governed_tables", lambda *_: {"composite": gov})
    monkeypatch.setattr(rule_runtime, "apply_row_filter", AsyncMock(side_effect=lambda statement, *_: statement))
    monkeypatch.setattr(object_identity, "primary_column", lambda *_: table.c.id)
    monkeypatch.setattr(metric_rules, "bind_metrics", AsyncMock(return_value=expression))
    definition = {"id": "R1", "objKind": "Composite", "expr": "Composite.id >= 1", "trigger": {"kind": "定时"}}
    result = await rule_runtime.run_rule(session, user, definition, definition, body, internal=True)
    assert result["would"] == 1 and result["_matches"][0]["sourceRead"] == result["sourceRead"]
    assert_observation(result["sourceRead"], "Composite")
