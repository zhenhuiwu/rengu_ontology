"""Authored regression cases for persistent derived facts. Run only with user authorization."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import Conflict
from app.modules.semantics import maintenance
from app.modules.semantics.engine import evidence_key
from app.modules.semantics.fact_dependencies import dependencies, matches, metric_dependencies

AT = datetime(2026, 11, 16, tzinfo=UTC)


def dependency(object_id="A1", fields=("health",), selector=None):
    return SimpleNamespace(object_id=object_id, fields=list(fields), selector=selector or {})


def test_only_affected_object_and_fields_are_invalidated():
    value = dependency()
    assert matches(value, "A1", ["health"])
    assert not matches(value, "A2", ["health"])
    assert not matches(value, "A1", ["location"])
    assert not matches(dependency(fields=("*",)), "A1", [])
    assert matches(value, "A1", None)


def test_relation_membership_covers_both_sides_of_reparenting_and_new_rows():
    value = dependency("*", ("assetId", "status"), {"assetId": "A1"})
    assert matches(value, "W1", ["assetId"], {"assetId": "A1"}, {"assetId": "A2"})
    assert matches(value, "W1", ["assetId"], {"assetId": "A2"}, {"assetId": "A1"})
    assert not matches(value, "W1", ["status"], {"assetId": "A2"}, {"assetId": "A2"})
    assert matches(value, "W1", None, None, {"assetId": "A1"})
    assert matches(value, "W1", None, {"assetId": "A1"}, None)
    assert matches(value, "W1", ["status"], {}, {})


def test_metric_equality_replaces_the_whole_source_edge():
    node = {"kind": "metric", "metric": "open-tickets", "metricVersion": "v1", "op": "gte", "value": 1,
            "query": {"filters": {"site": ["east"]}, "snapshot": True, "period": "none"}}
    key = evidence_key(node)
    detail = metric_dependencies(node["query"], ["Ticket"])
    assert detail == [{"kind": "objects", "code": "Ticket", "objectId": "*", "fields": ["*"], "selector": {"site": "east"}}]
    result = {"objectType": "Asset", "objectId": "A1", "rowAccess": "all",
              "definitionVersions": [{"id": "C-root", "version": 1}], "globalDependencyObjectTypes": ["Ticket"],
              "facts": {key: {"maintenanceDependencies": detail}}}
    graph = dependencies(result, {"expression": node}, {})
    ticket = [item for item in graph if item["kind"] == "objects" and item["code"] == "Ticket"]
    assert ticket == detail
    coarse = {**result, "facts": {key: {}}}
    widened = [item for item in dependencies(coarse, {"expression": node}, {}) if item["kind"] == "objects" and item["code"] == "Ticket"]
    assert widened == [{"kind": "objects", "code": "Ticket", "objectId": "*", "fields": ["*"], "selector": {}}]
    assert metric_dependencies({"filters": {"site": ["east", "west"]}}, ["Ticket"])[0]["selector"] == {}
    assert metric_dependencies({"groupBy": ["site"]}, ["Ticket"])[0]["selector"] == {}


def test_dependency_graph_includes_fixed_transitive_conditions():
    definition = {"expression": {"kind": "condition", "condition": "C-child", "version": 2}}
    child = {"expression": {"kind": "field", "field": "location", "op": "notNull"}}
    result = {"objectType": "Asset", "objectId": "A1", "facts": {},
              "definitionVersions": [{"id": "C-root", "version": 1}, {"id": "C-child", "version": 2}]}
    graph = dependencies(result, definition, {"C-child:2": child})
    assert any(d["code"] == "Asset" and d["fields"] == ["location"] for d in graph)
    assert {d["code"] for d in graph if d["kind"] == "conditions"} == {"C-root", "C-child"}


def actor():
    return SimpleNamespace(id="U1", tenant_id=None, func={"rules": "manage"}, row_filters={}, attrs={},
        ontology_role="owner", api_scopes=None, function_allowlist=None, action_allowlist=None,
        event_allowlist=None, is_service_account=False)


def test_permission_and_purpose_signatures_cannot_reuse_another_context():
    user = actor()
    original = maintenance.signature(user, "repair")
    assert original != maintenance.signature(user, "inventory")
    user.row_filters = {"Asset": "restricted"}
    assert original != maintenance.signature(user, "repair")
    user = actor(); user.api_scopes = ["objects:read"]
    assert original != maintenance.signature(user, "repair")


@pytest.mark.asyncio
async def test_pause_and_resume_use_original_configuration_version(monkeypatch):
    user = actor()
    policy = SimpleNamespace(id=4, lock_version=3, enabled=True, purpose=None,
        access_signature=maintenance.signature(user, None))
    session = SimpleNamespace(info={}, execute=AsyncMock(), flush=AsyncMock())
    monkeypatch.setattr(maintenance, "ready", AsyncMock(return_value=True))
    monkeypatch.setattr(maintenance, "own", AsyncMock(return_value=policy))
    monkeypatch.setattr(maintenance, "get_adapter", lambda session: SimpleNamespace(xact_lock=AsyncMock()))
    monkeypatch.setattr(maintenance.service, "audit", AsyncMock())
    monkeypatch.setattr(maintenance, "status", AsyncMock(return_value={"enabled": False, "version": 4}))
    await maintenance.configure(session, user, False, 3)
    assert policy.enabled is False and policy.lock_version == 4
    with pytest.raises(Conflict):
        await maintenance.configure(session, user, True, 3)
    assert policy.enabled is False


@pytest.mark.asyncio
async def test_recompute_preserves_old_evidence_and_replaces_dependency_edges(monkeypatch):
    from app.common import outbox
    condition = SimpleNamespace(code="C1", enabled=True, retired=False, published_version=2)
    observation = SimpleNamespace(id=88, code="CO-new", expires_at=AT + timedelta(minutes=5))
    fact = SimpleNamespace(id=5, condition_code="C1", object_code="Asset", object_id="A1", observation_id=50, state="pending")
    result = {"condition": "C1", "observationId": "CO-new", "complete": True, "truth": "false",
        "objectType": "Asset", "objectId": "A1", "facts": {}, "definitionVersions": [{"id": "C1", "version": 2}]}
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[condition, observation]),
        get=AsyncMock(return_value=SimpleNamespace(result={"truth": "true"})), execute=AsyncMock(), add=lambda row: edges.append(row))
    edges = []
    monkeypatch.setattr(maintenance, "now", lambda: AT)
    monkeypatch.setattr(maintenance.service, "evaluate", AsyncMock(return_value=result))
    monkeypatch.setattr(maintenance.service, "snapshot", AsyncMock(return_value={"expression": {"kind": "field", "field": "health", "value": "normal"}}))
    monkeypatch.setattr(maintenance.service, "compile_definition", AsyncMock())
    emit = AsyncMock(); monkeypatch.setattr(outbox, "emit", emit)
    await maintenance.recompute(session, actor(), fact)
    assert fact.observation_id == 88 and fact.condition_version == 2
    assert fact.state == "current" and fact.due_at == observation.expires_at
    assert session.execute.await_count == 1
    assert any(edge.resource_code == "Asset" for edge in edges)
    assert emit.await_args.kwargs["event_id"] == "semantics.fact:CO-new"
    assert emit.await_args.args[2]["owner"] == "U1"


@pytest.mark.asyncio
async def test_uninstalled_schema_has_a_readable_status_without_enabling_work(monkeypatch):
    monkeypatch.setattr(maintenance, "ready", AsyncMock(return_value=False))
    assert await maintenance.status(None, actor()) == {"available": False, "enabled": False, "version": 0}


@pytest.mark.asyncio
async def test_initial_coverage_is_paged_and_continues_after_process_restart(monkeypatch):
    condition = SimpleNamespace(id=9, code="C1", object_code="Asset")
    policy = SimpleNamespace(id=3, scan_complete=False, condition_cursor=0, object_cursor="A50")
    session = SimpleNamespace(scalar=AsyncMock(return_value=condition))
    monkeypatch.setattr(maintenance.service, "snapshot", AsyncMock(return_value={}))
    monkeypatch.setattr(maintenance.service, "compile_definition", AsyncMock())
    monkeypatch.setattr(maintenance.resource_catalog, "definition", AsyncMock(return_value={"primaryKey": "id"}))
    read = AsyncMock(return_value={"rows": [{"id": "A51"}], "primaryKey": "id", "complete": True, "nextPage": 3})
    monkeypatch.setattr(maintenance.goal_reads, "objects", read)
    enqueue = AsyncMock(); monkeypatch.setattr(maintenance, "enqueue", enqueue)
    await maintenance.discover_page(session, actor(), policy)
    assert read.await_args.args[2]["page"] == 1
    assert read.await_args.args[2]["afterId"] == "A50"
    assert policy.object_cursor == "A51" and policy.condition_cursor == 0
    read.return_value["nextPage"] = None
    await maintenance.discover_page(session, actor(), policy)
    assert policy.condition_cursor == 9 and policy.object_cursor is None


@pytest.mark.asyncio
@pytest.mark.parametrize("state,enabled,expired,permission_changed,expected", [
    ("current", True, False, False, "true"),
    ("pending", True, False, False, "unknown"),
    ("current", False, False, False, "unknown"),
    ("current", True, True, False, "unknown"),
    ("current", True, False, True, "unknown"),
])
async def test_read_never_promotes_stale_paused_or_restricted_evidence(monkeypatch, state, enabled, expired, permission_changed, expected):
    user = actor()
    policy = SimpleNamespace(id=3, enabled=enabled, purpose=None, scan_complete=True,
        access_signature="old" if permission_changed else maintenance.signature(user, None))
    fact = SimpleNamespace(id=5, code="CF-1", condition_code="C1", condition_version=1,
        object_code="Asset", object_id="A1", state=state, observation_id=88, error=None)
    observation = SimpleNamespace(id=88, code="CO-88", observed_at=AT,
        expires_at=AT + timedelta(seconds=-1 if expired else 60), invalidated_at=None,
        result={"truth": "true", "sourceDefinition": "v1", "conditionCodes": ["C1"]})
    session = SimpleNamespace(scalars=AsyncMock(side_effect=[[fact], ["C1"]]), get=AsyncMock(return_value=observation))
    monkeypatch.setattr(maintenance, "ready", AsyncMock(return_value=True))
    monkeypatch.setattr(maintenance, "own", AsyncMock(return_value=policy))
    monkeypatch.setattr(maintenance.service, "now", lambda: AT)
    monkeypatch.setattr(maintenance.service, "snapshot", AsyncMock(return_value={}))
    monkeypatch.setattr(maintenance.service, "compile_definition", AsyncMock(return_value=(
        {"health"}, {"primaryKey": "id", "resourceVersion": "v1", "properties": [{"api": "id"}]})))
    monkeypatch.setattr(maintenance.service, "row_for", AsyncMock(return_value=SimpleNamespace(
        enabled=True, retired=False, published_version=1)))
    monkeypatch.setattr(maintenance.goal_reads, "objects", AsyncMock(return_value={"rows": [{"id": "A1", "health": "normal"}]}))
    reply = await maintenance.facts(session, user, "C1")
    assert reply["items"][0]["truth"] == expected
    assert (reply["items"][0]["result"] is not None) == (expected == "true")
    assert observation.result == {"truth": "true", "sourceDefinition": "v1", "conditionCodes": ["C1"]}
    assert reply["complete"] == (expected == "true")
