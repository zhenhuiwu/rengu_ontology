"""Pure/mocked runtime graph evidence checks; no DB, HTTP, dispatch or background tests."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import Forbidden
from app.modules.integration.models import CallKind
from app.modules.static.runtime_lineage import RuntimeGraph, call_state, receipt_summary


@pytest.mark.parametrize(
    "kind,result,phase,attempt,expected",
    [
        (CallKind.write, "结果未知", "queued", 0, "queued"),
        (CallKind.write, "结果未知", "claimed", 1, "running"),
        (CallKind.write, "结果未知", None, 1, "unknown"),
        (CallKind.write, "失败", None, 0, "not_sent"),
        (CallKind.query, "成功", None, 1, "query_completed"),
        (CallKind.query, "失败", None, 1, "query_failed"),
        (CallKind.query, "结果未知", None, 1, "query_unknown"),
    ],
)
def test_call_status_never_confuses_queue_or_query_with_external_success(
    kind, result, phase, attempt, expected
):
    assert call_state(kind, result, phase, attempt) == expected


def test_receipt_summary_rejects_free_text_urls_and_credentials():
    assert receipt_summary("OFFICE-42156373596045cd1b19") == "OFFICE-42156373596045cd1b19"
    for value in ("https://receiver/path?token=secret", "rg_live_secret", "Bearer-secret", "payload secret"):
        assert value not in receipt_summary(value)


def fixture():
    user = SimpleNamespace(
        ontology_id=8,
        api_scopes=None,
        action_allowlist=None,
        func={"action-center": "view", "external-systems": "view"},
    )
    record = dict(
        at=None,
        method="POST",
        elapsed_ms=0,
        http_status=None,
        attempt=0,
        result="结果未知",
        query_outcome=None,
        system_code="EXT-REAL",
        system_name="真实工单",
    )
    calls = [
        SimpleNamespace(**record, code="WC-1", kind=CallKind.write, dispatch_phase="queued"),
        SimpleNamespace(
            **{
                **record,
                "method": "GET",
                "elapsed_ms": 5,
                "http_status": 200,
                "attempt": 1,
                "result": "成功",
                "query_outcome": "查无",
            },
            code="REC-1",
            kind=CallKind.query,
            dispatch_phase=None,
        ),
    ]
    session = SimpleNamespace(
        info={"ontology_id": 8}, execute=AsyncMock(return_value=SimpleNamespace(all=lambda: calls))
    )
    run = SimpleNamespace(id=28, code="ACT-28", ext_ref="OFFICE-42156373596045cd1b19", sys_code="EXT-REAL")
    graph = RuntimeGraph(session, user)
    parent = graph.node("action", run.code, "真实ACT", status="结果未知")
    return graph, parent, run


def test_external_call_graph_uses_real_fk_safe_projection_and_receipt(monkeypatch):
    from app.modules.static import runtime_lineage as module

    graph, parent, run = fixture()
    monkeypatch.setattr(module, "enforce", AsyncMock())
    asyncio.run(graph.external_calls(parent, run))
    nodes = list(graph.nodes.values())
    assert len([node for node in nodes if node["kind"] == "external"]) == 1
    assert next(node for node in nodes if node["kind"] == "external_write_call")["status"] == "queued"
    query = next(node for node in nodes if node["kind"] == "external_query_call")
    assert query["status"] == "query_completed" and query["detail"]["queryOutcome"] == "查无"
    assert next(node for node in nodes if node["kind"] == "receipt")["detail"]["reference"] == run.ext_ref
    statement = graph.session.execute.await_args.args[0]
    columns = set(statement.selected_columns.keys())
    assert {"code", "kind", "method", "elapsed_ms", "http_status", "attempt"} <= columns
    assert not {"path", "msg", "idem_key", "params", "endpoint", "password", "body", "headers"} & columns
    assert run.id in statement.compile().params.values()
    assert all(
        edge["evidence"]
        in {"writeback_call.action_run_id", "writeback_call.sys_id = ext_system.id", "action_run.ext_ref"}
        for edge in graph.edges.values()
    )


def test_external_system_permission_denial_hides_call_and_receipt_ids(monkeypatch):
    from app.modules.static import runtime_lineage as module

    graph, parent, run = fixture()
    monkeypatch.setattr(module, "enforce", AsyncMock(side_effect=Forbidden("not visible")))
    asyncio.run(graph.external_calls(parent, run))
    visible = json.dumps([graph.nodes, graph.edges, graph.issues])
    for hidden in ("EXT-REAL", "WC-1", "REC-1", run.ext_ref):
        assert hidden not in visible


def test_missing_external_page_permission_does_not_query_calls():
    graph, parent, run = fixture()
    graph.user.func["external-systems"] = "none"
    asyncio.run(graph.external_calls(parent, run))
    graph.session.execute.assert_not_awaited()


def test_action_visibility_guard_masks_call_graph_and_receipt(monkeypatch):
    from app.modules.dynamic import row_scope, run_visibility
    from app.modules.governance import dynamic_guard

    graph, _, run = fixture()
    run.is_seed, run.action_type_code, run.type_version = False, "A-1", "v1"
    run.status, run.submitted_at, run.review_snapshot = "成功", None, {}
    run.reconcile_result, run.elapsed_ms = "succeeded", 3
    graph.session.scalar = AsyncMock(return_value=run)
    graph.session.scalars = AsyncMock(return_value=[])
    monkeypatch.setattr(row_scope, "scoped_instances", AsyncMock(return_value=None))
    guard = AsyncMock()
    monkeypatch.setattr(dynamic_guard, "authorize_record", guard)
    monkeypatch.setattr(run_visibility, "parameters_visibility", AsyncMock(return_value={run.id: "hidden"}))
    graph.functions, graph.external_calls = AsyncMock(), AsyncMock()
    asyncio.run(graph.action(run.code, 1))
    guard.assert_awaited_once()
    graph.external_calls.assert_not_awaited()
    assert all(node["kind"] != "receipt" for node in graph.nodes.values())
