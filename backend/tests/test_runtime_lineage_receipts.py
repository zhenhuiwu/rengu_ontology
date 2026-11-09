"""Pure graph-policy checks: no database, business data, or source connection."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import false
from sqlalchemy.dialects import postgresql

from app.core.errors import Forbidden
from app.modules.static.runtime_lineage import RuntimeGraph


def test_runtime_status_is_evidence_not_inferred_success():
    graph = RuntimeGraph(None, None)
    action = graph.node("action", "ACT-1", "动作", status="结果未知")
    receipt = graph.node("function", "FI-1", "函数调用", status="failed")
    graph.edge(action, receipt, "persisted receipt origin")
    assert graph.nodes[action]["status"] == "结果未知"
    assert graph.nodes[receipt]["status"] == "failed"
    assert all(edge["kind"] == "observed" for edge in graph.edges.values())
    for index in range(150):
        graph.node("step", str(index), "步骤", status="pending")
    assert len(graph.nodes) == 100


def test_denied_runtime_neighbor_does_not_reveal_its_id():
    graph = RuntimeGraph(None, None)
    parent = graph.node("function", "FI-visible", "函数调用")

    async def denied(*_args, **_kwargs):
        raise Forbidden("hidden")

    graph.visit = denied
    asyncio.run(graph.related(parent, "automation", "FLOW-hidden-id", "receipt origin", 1))
    assert not graph.edges
    assert "FLOW-hidden-id" not in json.dumps([graph.nodes, graph.issues])
    assert graph.issues[0]["node"] == parent


def human(**changes):
    from app.common.auth import CurrentUser
    return CurrentUser(id="U-visible", name="Reader", ontology_id=10,
        func={"rules": "view", "functions": "view", "action-center": "view", "event-types": "view", "qa-workbench": "view"},
        **changes)


async def test_runtime_records_refuse_machine_preview_and_other_workspace_before_listing(monkeypatch):
    from app.common.pagination import PageParams
    from app.core.errors import AppError
    from app.modules.static import lineage_router, runtime_records

    async def forbidden_query(*_args):
        raise AssertionError("discovery must reject invalid identity before reading records")

    monkeypatch.setattr(runtime_records, "_query", forbidden_query)
    session = SimpleNamespace(info={"ontology_id": 10})
    with pytest.raises(Forbidden, match="已登录"):
        await runtime_records.records(session, human(api_scopes=("meta:read",)), "query", PageParams())
    with pytest.raises(Forbidden, match="已登录"):
        await runtime_records.records(session, human(is_service_account=True), "query", PageParams())
    with pytest.raises(Forbidden, match="工作空间"):
        await runtime_records.records(SimpleNamespace(info={"ontology_id": 11}), human(), "query", PageParams())
    for ctx in (SimpleNamespace(ver="v1", preview_as=None), SimpleNamespace(ver=None, preview_as="U-other")):
        with pytest.raises(AppError) as exc:
            await lineage_router.runtime_records(session, human(), ctx, "query", "", 1, 10)
        assert exc.value.code == "RUNTIME_LINEAGE_CURRENT_ONLY"


async def test_runtime_records_have_database_pagination_and_count_the_same_filtered_query(monkeypatch):
    from app.common.pagination import PageParams
    from app.modules.qa import repo
    from app.modules.static import runtime_records
    from unittest.mock import AsyncMock

    statements = []

    async def scalar(statement):
        statements.append(statement)
        return 23

    async def execute(statement):
        statements.append(statement)
        return SimpleNamespace(mappings=lambda: [{"pk": 99, "run_id": "S1-T099", "name": "x" * 240,
            "status": "failed", "at": None, "sql": "NEVER RETURN", "payload": "NEVER RETURN"}])

    monkeypatch.setattr(repo, "user_pk", AsyncMock(return_value=42))
    monkeypatch.setattr(runtime_records, "_allowed_codes", AsyncMock(return_value=None))
    session = SimpleNamespace(info={"ontology_id": 10}, scalar=scalar, execute=execute)
    result = await runtime_records.records(session, human(), "query", PageParams(page=99, size=10), "50%_")
    assert (result["total"], result["page"], result["size"]) == (23, 3, 10)
    assert result["items"] == [{"kind": "query", "runId": "S1-T099", "name": "x" * 200,
                                "status": "failed", "at": None}]
    assert len(statements) == 2
    compiled = [statement.compile(dialect=postgresql.dialect()) for statement in statements]
    for statement in compiled:
        sql = str(statement)
        assert "qa_session.owner_id =" in sql and "qa_turn.is_seed IS false" in sql
        assert "qa_turn.ontology_id =" in sql and "ILIKE" in sql and "ESCAPE" in sql
        assert "50/%/_" in statement.params.values()
    assert "LIMIT" not in str(compiled[0])
    assert "LIMIT" in str(compiled[1]) and "OFFSET" in str(compiled[1])
    assert 20 in compiled[1].params.values() and 10 in compiled[1].params.values()


async def test_runtime_record_queries_filter_real_receipts_and_reuse_root_row_scope(monkeypatch):
    from unittest.mock import AsyncMock
    from app.modules.dynamic import row_scope
    from app.modules.event import exceptions
    from app.modules.functions import invocations
    from app.modules.governance import dynamic_guard
    from app.modules.qa import repo
    from app.modules.static import runtime_records

    scoped = []

    async def scope(_session, statement, _user, kind, identity):
        scoped.append(kind.class_.__name__)
        return statement.where(identity == "VISIBLE")

    monkeypatch.setattr(row_scope, "scoped_instances", scope)
    monkeypatch.setattr(invocations, "available", AsyncMock(return_value=True))
    async def allowed_codes(_session, _user, kind):
        return {"function": ["FN-visible"], "metric": ["M-visible"], "rule": ["R-visible"]}[kind]

    monkeypatch.setattr(runtime_records, "_allowed_codes", allowed_codes)
    monkeypatch.setattr(exceptions, "visible_events", AsyncMock(return_value=false()))
    monkeypatch.setattr(dynamic_guard, "context", AsyncMock(return_value=None))
    monkeypatch.setattr(runtime_records, "_completion_events", AsyncMock(return_value=false()))
    monkeypatch.setattr(repo, "user_pk", AsyncMock(return_value=42))
    session = SimpleNamespace(info={"ontology_id": 10})
    sql = {}
    for kind in ("automation", "function", "action", "event", "rule", "query"):
        statement = await runtime_records._query(session, human(), kind)
        assert set(statement.selected_columns.keys()) == {"pk", "run_id", "name", "status", "at"}
        sql[kind] = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        assert ".is_seed IS false" in sql[kind] and ".ontology_id = 10" in sql[kind]
    assert "automation_run.actor = 'U-visible'" in sql["automation"]
    assert "'FN-visible'" in sql["function"]
    assert "event.ingested_at IS NOT NULL" in sql["event"]
    assert "UNION ALL" in sql["rule"] and "rule_hit.result" in sql["rule"] and "rule_schedule_run" in sql["rule"]
    assert "rule_schedule_run.created_by = 'U-visible'" in sql["rule"] and "rule.code IN ('R-visible')" in sql["rule"]
    assert "'schedule:'" in sql["rule"] and "coalesce(rule_schedule_run.started_at, rule_schedule_run.scheduled_at)" in sql["rule"]
    assert "规则命中" in sql["rule"] and "定时运行" in sql["rule"]
    assert "qa_turn.status AS status" in sql["query"] and "qa_session.owner_id = 42" in sql["query"]
    assert "qa_turn.metric_code IS NOT NULL" in sql["query"] and "qa_turn.metric_code != ''" in sql["query"]
    assert "qa_turn.status = 'done'" in sql["query"] and "qa_turn.kind IN ('answer', 'empty')" in sql["query"]
    assert "qa_turn.metric_code IN ('M-visible')" in sql["query"] and "NOT (" in sql["query"]
    assert scoped == ["ActionRun", "RuleHit"]


async def test_runtime_record_resource_policy_filters_codes_before_count_with_current_purpose(monkeypatch):
    from unittest.mock import AsyncMock
    from app.modules.governance import policy
    from app.modules.static import runtime_records

    monkeypatch.setattr(policy, "load_definition", AsyncMock(return_value={"resources": [{}]}))
    monkeypatch.setattr(policy, "policy_graph", AsyncMock(return_value={"nodes": [
        {"kind": "function", "code": "FN-visible"}, {"kind": "function", "code": "FN-denied"},
        {"kind": "metric", "code": "M-visible"}, {"kind": "metric", "code": "M-denied"}]}))
    monkeypatch.setattr(policy, "effective_policies", lambda *_args: {})
    monkeypatch.setattr(policy, "policy_roles", AsyncMock(return_value={"reader"}))
    seen = []

    def decide(_definition, _states, _roles, resource, operation, purpose):
        seen.append((resource, operation, purpose))
        return {"allowed": json.loads(resource)[1] in {"FN-visible", "M-visible"}}

    monkeypatch.setattr(policy, "decide", decide)
    session = SimpleNamespace(info={"data_purpose": "operations"})
    assert await runtime_records._allowed_codes(session, human(), "function") == ["FN-visible"]
    assert await runtime_records._allowed_codes(session, human(), "metric") == ["M-visible"]
    assert len(seen) == 4
    assert all(operation == "read" and purpose == "operations" for _, operation, purpose in seen)


async def test_rule_picker_unions_schedules_before_keyword_count_and_real_pagination(monkeypatch):
    from unittest.mock import AsyncMock
    from sqlalchemy import Enum
    from app.common.pagination import PageParams
    from app.modules.dynamic import row_scope
    from app.modules.static import runtime_records

    async def scope(_session, statement, _user, _kind, identity):
        return statement.where(identity == "VISIBLE")

    statements = []

    async def scalar(statement):
        statements.append(statement)
        return 11

    async def execute(statement):
        statements.append(statement)
        return SimpleNamespace(mappings=lambda: [{"pk": 5, "run_id": "schedule:5", "name": "规则 · 定时运行",
                                                  "status": "failed", "at": None}])

    monkeypatch.setattr(row_scope, "scoped_instances", scope)
    monkeypatch.setattr(runtime_records, "_allowed_codes", AsyncMock(return_value=["R-visible"]))
    session = SimpleNamespace(info={"ontology_id": 10}, scalar=scalar, execute=execute)
    statement = await runtime_records._query(session, human(), "rule")
    assert not isinstance(statement.selected_columns["status"].type, Enum)
    result = await runtime_records.records(session, human(), "rule", PageParams(page=2, size=10), "定时运行")
    assert result == {"items": [{"kind": "rule", "runId": "schedule:5", "name": "规则 · 定时运行",
                                  "status": "failed", "at": None}], "total": 11, "page": 2, "size": 10}
    assert len(statements) == 2
    sql = [str(item.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})) for item in statements]
    assert all("UNION ALL" in item and "ILIKE" in item and "rule_schedule_run.is_seed IS false" in item for item in sql)
    assert "LIMIT" not in sql[0] and "LIMIT 10 OFFSET 10" in sql[1]
    assert "run_id DESC" in sql[1] and "rule_schedule_run.created_by = 'U-visible'" in sql[1]
    admin = await runtime_records._query(session, human(is_ontology_admin=True), "rule")
    admin_sql = str(admin.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "rule_schedule_run.created_by =" not in admin_sql and "rule.code IN ('R-visible')" in admin_sql


async def test_runtime_completion_record_scope_checks_envelope_and_original_action_in_sql(monkeypatch):
    from app.modules.dynamic import row_scope
    from app.modules.static import runtime_records

    async def scope(_session, statement, _user, _kind, identity):
        return statement.where(identity == "VISIBLE")

    monkeypatch.setattr(row_scope, "scoped_instances", scope)
    predicate = await runtime_records._completion_events(SimpleNamespace(info={"ontology_id": 10}), human())
    sql = str(predicate.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "EXISTS" in sql and "action_run.obj_id = 'VISIBLE'" in sql
    assert "jsonb_array_elements" in sql and "jsonb_typeof" in sql and "?&" in sql
    assert "action_type_version" in sql and "producer_object_type" in sql and "waitedMs" in sql
    assert "END[" not in sql and "END)[" in sql  # CASE JSONB access must be grouped for PostgreSQL.
