"""Scale-path regression sources. User authorization is required before execution."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.common.auth import CurrentUser
from app.modules.governance import policy, catalog
from app.modules.qa import page_execution, query_context, task_worker
from app.modules.semantics import maintenance
from app.modules.semantics.fact_dependencies import matches, scalar_token, selector_index


def rule(resource, classes=(), level=None, purposes=("repair",), **extras):
    return {"resource": resource, "classes": list(classes), "level": level, "purposes": list(purposes), **extras}


def test_policy_worklist_handles_a_deep_reverse_ordered_graph_without_recursion():
    size = 5000
    definition = {"resources": [rule(f"n{size:05}", ("private",))], "classes": [{"code": "private"}], "levels": []}
    graph = {"nodes": [{"id": f"n{i:05}"} for i in range(size + 1)],
             "edges": [{"source": f"n{i:05}", "target": f"n{i - 1:05}"} for i in range(1, size + 1)]}
    states = policy.effective_policies(definition, graph)
    assert len(states) == size + 1
    assert states["n00000"]["classes"] == ["private"]
    assert states["n00000"]["purposes"] == ["repair"]


def test_policy_cycles_intersections_masks_and_explicit_unknowns_are_preserved():
    definition = {"resources": [rule("A", ("c1",), "L1", ("repair", "inventory"), mask="redact"),
        rule("B", ("c2",), "L2", ("repair",), mask="null")],
        "classes": [{"code": "c1"}, {"code": "c2"}], "levels": [{"code": "L1"}, {"code": "L2"}]}
    graph = {"nodes": [{"id": code} for code in ("A", "B", "C", "D", "X", "Y")],
        "edges": [{"source": left, "target": right} for left, right in
            (("A", "C"), ("B", "C"), ("C", "D"), ("D", "C"), ("X", "Y"))],
        "unresolved": [{"node": "X"}]}
    states = policy.effective_policies(definition, graph)
    assert states["D"]["classes"] == ["c1", "c2"]
    assert states["D"]["level"] == "L2" and states["D"]["purposes"] == ["repair"]
    assert states["C"]["mask"] == "null" and states["D"]["mask"] == "null"
    assert states["X"]["unresolved"] and states["Y"]["unresolved"]


def test_policy_downgrade_still_requires_its_exact_declared_source_level():
    downgrade = {"from_level": "L2", "to_level": "L1", "remove_classes": ["private"]}
    definition = {"resources": [rule("A", ("private",), "L2"), rule("B", downgrade=downgrade)],
        "levels": [{"code": "L1"}, {"code": "L2"}], "downgrades": [downgrade]}
    graph = {"nodes": [{"id": "A"}, {"id": "B"}], "edges": [{"source": "A", "target": "B"}]}
    states = policy.effective_policies(definition, graph)
    assert states["B"]["classes"] == [] and states["B"]["level"] == "L1"
    definition["downgrades"] = []
    assert policy.effective_policies(definition, graph)["B"]["unresolved"]


async def test_policy_compilation_is_reused_only_inside_the_current_definition_context(monkeypatch):
    session = SimpleNamespace(info={})
    definition = {"resources": [rule("A")], "levels": []}
    monkeypatch.setattr(policy, "policy_graph", AsyncMock(return_value={"nodes": [{"id": "A"}], "edges": []}))
    compile_states = Mock(wraps=policy.effective_policies)
    monkeypatch.setattr(policy, "effective_policies", compile_states)
    first = await policy.policy_states(session, definition)
    assert await policy.policy_states(session, definition) is first
    assert compile_states.call_count == 1
    await policy.policy_states(session, {**definition})
    assert compile_states.call_count == 2


async def test_root_prefilter_uses_the_same_operation_and_purpose_grants(monkeypatch):
    definition = {"resources": [rule("function:F")], "levels": [], "grants": [
        {"role": "operator", "purposes": ["repair"], "operations": ["invoke"], "classes": [], "level": None, "unmask": True}]}
    states = {code: {"protected": True, "unresolved": False, "classes": [], "level": None,
        "purposes": ["repair"], "mask": "none"} for code in ("function:F", "action:A")}
    monkeypatch.setattr(catalog, "load_definition", AsyncMock(return_value=definition))
    monkeypatch.setattr(catalog, "policy_states", AsyncMock(return_value=states))
    monkeypatch.setattr(catalog, "policy_roles", AsyncMock(return_value={"operator"}))
    monkeypatch.setattr(catalog, "policy_graph", AsyncMock(return_value={"nodes": [
        {"id": "function:F", "kind": "function", "code": "F"}, {"id": "action:A", "kind": "action", "code": "A"}]}))
    session = SimpleNamespace(info={"data_purpose": "repair"})
    roots = await catalog.visible_roots(session, object())
    assert roots["functions"] == ["F"] and roots["actions"] == []
    session.info["data_purpose"] = "inventory"
    assert (await catalog.visible_roots(session, object()))["functions"] == []


def test_source_contract_digest_is_rebuilt_when_the_binding_snapshot_is_replaced():
    calls = []

    class ColumnType:
        def __str__(self):
            calls.append(1)
            return "INTEGER"

    binding = SimpleNamespace(object_type="Asset", source_sql="SELECT id FROM source_a", storage_kind="local",
        columns={"id": SimpleNamespace(type=ColumnType())}, projection={"id"}, scope_column="ontology_id", row_identity="id")
    session = SimpleNamespace(info={"governance_relations": (1, {})})
    first = query_context.source_signature(session, {"asset": binding})
    assert query_context.source_signature(session, {"asset": binding}) == first and len(calls) == 1
    binding.source_sql = "SELECT id FROM source_b"
    session.info["governance_relations"] = (1, {})
    assert query_context.source_signature(session, {"asset": binding}) != first and len(calls) == 2


async def test_metadata_token_avoids_full_lineage_and_rechecks_the_live_principal(monkeypatch):
    from app.common import sql_guard
    from app.modules.qa import catalog_revision
    user = CurrentUser(id="U1", name="User", ontology_id=1, row_filters={"Asset": None}, roles=("reader",))
    session = SimpleNamespace(info={"ontology_id": 1})
    monkeypatch.setattr(sql_guard, "ensure_governed_tables", AsyncMock())
    monkeypatch.setattr(catalog_revision, "current", AsyncMock(return_value=7))
    monkeypatch.setattr(policy, "load_definition", AsyncMock(return_value={"resources": []}))
    monkeypatch.setattr(policy, "policy_roles", AsyncMock(return_value={"reader"}))
    graph = AsyncMock(side_effect=AssertionError("A full graph is not needed for this fingerprint"))
    monkeypatch.setattr(policy, "policy_graph", graph)
    baseline = await page_execution.fingerprint(session, user)
    user.row_filters["Asset"] = {"deny": True}
    assert await page_execution.fingerprint(session, user) != baseline
    graph.assert_not_awaited()


def test_typed_selector_index_preserves_numeric_boolean_and_unicode_equality():
    assert scalar_token(1) != scalar_token(True)
    assert scalar_token("1") != scalar_token(1)
    assert scalar_token(1.0) is None
    assert selector_index({"asset_id": "资产甲"}) == ("asset_id", scalar_token("资产甲"))
    assert selector_index({"a": 1, "b": 2}) == (None, None)
    dependency = SimpleNamespace(object_id="*", fields=["status"], selector={"asset_id": 1})
    assert matches(dependency, "row", ["status"], {"asset_id": 1}, {"asset_id": 2})
    assert not matches(dependency, "row", ["status"], {"asset_id": True}, {"asset_id": 1.0})
    assert matches(dependency, "row", ["status"], {}, {"asset_id": 2})


async def test_unimaged_dependency_changes_use_set_updates_without_loading_all_edges(monkeypatch):
    session = SimpleNamespace(info={"ontology_id": 1}, execute=AsyncMock(), scalars=AsyncMock())
    monkeypatch.setattr(maintenance, "ready", AsyncMock(return_value=True))
    await maintenance.invalidate(session, "Asset", None, fields=["status"])
    session.scalars.assert_not_awaited()
    assert session.execute.await_count == 4
    sql = str(session.execute.call_args_list[1].args[0])
    assert "condition_fact_dependency" in sql and "fields" in sql


async def test_fact_discovery_continues_a_partial_page_from_a_complete_source(monkeypatch):
    condition = SimpleNamespace(id=3, code="C1", object_code="Asset", published_version=1)
    progress = SimpleNamespace(id=8, scan_complete=False, condition_cursor=0, object_cursor=None)
    session = SimpleNamespace(scalar=AsyncMock(return_value=condition))
    monkeypatch.setattr(maintenance.service, "snapshot", AsyncMock(return_value={}))
    monkeypatch.setattr(maintenance.service, "compile_definition", AsyncMock())
    monkeypatch.setattr(maintenance.resource_catalog, "definition", AsyncMock(return_value={"primaryKey": "id"}))
    reader = AsyncMock(return_value={"complete": False, "sourceComplete": True, "primaryKey": "id",
        "rows": [{"id": 1}, {"id": 2}], "nextPage": 2, "total": None})
    monkeypatch.setattr(maintenance.goal_reads, "objects", reader)
    enqueue = AsyncMock()
    monkeypatch.setattr(maintenance, "enqueue", enqueue)
    await maintenance.discover_page(session, object(), progress)
    assert progress.object_cursor == "2" and progress.condition_cursor == 0
    assert reader.call_args.kwargs["include_total"] is False
    assert enqueue.call_args.args[-1] == [1, 2]
    reader.return_value = {"complete": False, "sourceComplete": False, "rows": [], "nextPage": None}
    with pytest.raises(ValueError):
        await maintenance.discover_page(session, object(), progress)


async def test_worker_bounds_parallel_drives_and_keeps_the_original_queue(monkeypatch):
    from app.modules.qa import goal_events
    candidates = [(i, f"TASK-{i}") for i in range(20)]
    session = SimpleNamespace(execute=AsyncMock(return_value=candidates), commit=AsyncMock())

    @asynccontextmanager
    async def scope():
        yield session

    monkeypatch.setattr(task_worker, "scoped_sessions", lambda *_: scope)
    monkeypatch.setattr(goal_events, "discover", AsyncMock())
    active = peak = 0
    visited = []

    async def drive(code, ontology_id, *, read_only=False):
        nonlocal active, peak
        assert ontology_id == 1 and not read_only
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        visited.append(code)
        active -= 1
        return True

    monkeypatch.setattr(task_worker, "drive", drive)
    count = await task_worker.sweep(ontology_id=1, queue="office", concurrency=4, include_maintenance=False)
    assert count == 20 and peak == 4 and len(set(visited)) == 20
    cursor = {}
    session.execute.side_effect = [candidates, [(i, f"TASK-{i}") for i in range(20, 40)]]
    await task_worker.sweep(ontology_id=1, queue="office", concurrency=4, include_maintenance=False, after_by_ontology=cursor)
    assert cursor[1] == 19
    await task_worker.sweep(ontology_id=1, queue="office", concurrency=4, include_maintenance=False, after_by_ontology=cursor)
    assert cursor[1] == 39
