"""Unexecuted PostgreSQL regressions for retained aggregate source authorization."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import Column, literal, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql.visitors import replacement_traverse

from app.core.errors import Forbidden
from app.modules.dynamic import row_scope
from app.modules.dynamic.rules_models import RuleHit


def proof(*sources):
    return {"schemaVersion": 1, "dataSources": list(sources)}


DEVICE = {"objectType": "Device", "mode": "event-payload", "eventId": "EV-1"}
OBSERVATION = {"objectType": "Observation", "table": "observations", "readMode": "sql"}
COMPOSITION = {"objectType": "Device", "kind": "composition", "dataSources": [
    {"objectType": "Observation", "kind": "composition", "dataSources": [OBSERVATION]},
]}


@pytest.mark.asyncio
@pytest.mark.parametrize("scope,source,expected", [
    (None, proof(DEVICE, OBSERVATION), True),
    (None, proof(COMPOSITION), True),
    ({"field": "device_id", "op": "=", "value": "device-1"}, proof(DEVICE, OBSERVATION), False),
    ({"denyAll": True}, proof(DEVICE, OBSERVATION), False),
    ({"field": "device_id", "op": "=", "value": "device-1"}, proof(COMPOSITION), False),
    ({"denyAll": True}, proof(COMPOSITION), False),
    (None, None, False),
    (None, {}, False),
    (None, [], False),
    (None, "invalid", False),
    (None, {"schemaVersion": "1", "dataSources": [DEVICE]}, False),
    (None, {"schemaVersion": 2, "dataSources": [DEVICE]}, False),
    (None, proof(), False),
    (None, {"schemaVersion": 1, "dataSources": DEVICE}, False),
    (None, {"schemaVersion": 1, "dataSources": 3}, False),
    (None, proof(DEVICE, None), False),
    (None, proof(DEVICE, {}), False),
    (None, proof({"objectType": 1}), False),
    (None, proof({"objectType": "Unknown"}), False),
    (None, proof({**DEVICE, "dataSources": OBSERVATION}), False),
    (None, proof({**DEVICE, "dataSources": None}), False),
    (None, proof({**DEVICE, "dataSources": [False]}), False),
])
async def test_rule_hit_source_proof_filters_every_nested_source_safely(conn, monkeypatch, scope, source, expected):
    from app.modules.governance import policy, query_guard

    session = SimpleNamespace(info={"ontology_id": 8})
    user = SimpleNamespace(ontology_id=8, row_filters={"Device": None, "Observation": scope})
    mappings = {code: SimpleNamespace(object_type=code, inherit=None) for code in user.row_filters}
    monkeypatch.setattr(row_scope, "governed_tables", lambda *_: mappings)
    monkeypatch.setattr(query_guard, "property_resources", AsyncMock(return_value={
        (code, "id"): {f"property:{code}:id"} for code in user.row_filters}))
    enforce = AsyncMock()
    monkeypatch.setattr(policy, "enforce", enforce)
    predicate = await row_scope.rule_hit_sources(session, user)
    source_column = RuleHit.__table__.c.source_read
    predicate = replacement_traverse(predicate, {}, lambda node:
        literal(source, JSONB) if isinstance(node, Column) and node.shares_lineage(source_column) else None)
    # Execute only a constant JSON predicate in the isolated test database, with no business rows.
    visible = await conn.scalar(select(literal(True)).where(predicate))
    assert (visible is True) is expected
    assert all(call.args[3] == "read" and call.kwargs["unmasked"] is True for call in enforce.await_args_list)


@pytest.mark.asyncio
async def test_rule_hit_source_policy_denial_excludes_otherwise_unrestricted_source(monkeypatch):
    from app.modules.governance import policy, query_guard

    session = SimpleNamespace(info={"ontology_id": 8})
    user = SimpleNamespace(ontology_id=8, row_filters={"Observation": None})
    monkeypatch.setattr(row_scope, "governed_tables", lambda *_: {
        "observations": SimpleNamespace(object_type="Observation", inherit=None)})
    monkeypatch.setattr(policy, "enforce", AsyncMock(side_effect=Forbidden("source denied")))
    monkeypatch.setattr(query_guard, "property_resources", AsyncMock(return_value={
        ("Observation", "reading"): {"property:Observation:reading"}}))
    assert str(await row_scope.rule_hit_sources(session, user)) == "false"


@pytest.mark.asyncio
async def test_source_without_column_proof_requires_every_property_unmasked(monkeypatch):
    from app.modules.governance import policy, query_guard

    session = SimpleNamespace(info={"ontology_id": 8})
    user = SimpleNamespace(ontology_id=8, row_filters={"Observation": None})
    monkeypatch.setattr(row_scope, "governed_tables", lambda *_: {
        "observations": SimpleNamespace(object_type="Observation", inherit=None)})
    monkeypatch.setattr(query_guard, "property_resources", AsyncMock(return_value={
        ("Observation", "id"): {"property:Observation:id"},
        ("Observation", "reading"): {"property:Observation:reading"}}))
    enforce = AsyncMock(side_effect=Forbidden("reading is masked"))
    monkeypatch.setattr(policy, "enforce", enforce)
    assert str(await row_scope.rule_hit_sources(session, user)) == "false"
    assert set(enforce.await_args.args[2]) >= {"property:Observation:id", "property:Observation:reading"}
    assert enforce.await_args.kwargs["unmasked"] is True


@pytest.mark.asyncio
async def test_rule_hit_common_scope_adds_source_gate_before_count_and_page(monkeypatch):
    from sqlalchemy import func, false
    from app.modules.dynamic import rule_notifications
    from app.modules.governance import dynamic_guard

    session, user = SimpleNamespace(info={"ontology_id": 8}), SimpleNamespace(ontology_id=8)
    monkeypatch.setattr(dynamic_guard, "scope", AsyncMock(side_effect=lambda _s, _u, statement, _m: statement))
    monkeypatch.setattr(row_scope, "ensure_governed_tables", AsyncMock())
    monkeypatch.setattr(row_scope, "governed_tables", lambda *_: {})
    gate = AsyncMock(return_value=false())
    monkeypatch.setattr(row_scope, "rule_hit_sources", gate)
    statement = await row_scope.scoped_instances(session, select(RuleHit), user, RuleHit.obj_kind, RuleHit.obj_id)
    assert "WHERE false" in str(select(func.count()).select_from(statement.subquery()))
    assert "WHERE false" in str(statement.limit(10).offset(10))
    notification_hits = await rule_notifications.visible_notification_hits(session, user)
    assert "WHERE false" in str(notification_hits)
    assert gate.await_count == 2
    assert all(call.args == (session, user) for call in gate.await_args_list)
