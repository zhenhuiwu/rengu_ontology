"""Regression definitions only. Kept unrun for the source-only rule change."""

import ast
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import Column, MetaData, String, Table

from app.core.errors import AppError
from app.modules.action.condition_expr import Unavailable
from app.modules.dynamic import metric_rules
from app.modules.dynamic.event_rule_runtime import bind_event_expression
from app.modules.dynamic.rule_runtime import parse_expression


async def test_event_metrics_share_completed_buckets_without_mutating_conditions(monkeypatch):
    from app.common import object_identity
    from app.modules.dynamic import rule_functions, rule_relations
    from app.modules.functions import executor
    from app.modules.integration import action_edits

    at = datetime(2026, 11, 8, 16, 30, tzinfo=UTC)  # Monday in the selected rule timezone.
    table = Table("orders", MetaData(), Column("id", String), Column("status", String), Column("store_id", String))
    prop = SimpleNamespace(api_name="status", display_name="状态", source_column="status", backing_column=None,
                           is_sensitive=False, visibility="visible", transform=None)
    obj = SimpleNamespace(code="order", api_name="Orders", display_name="订单", properties=[prop])
    gov = SimpleNamespace(table=table, source_sql=None, projection=None)
    fields = [{"api": name, "name": name, "type": kind} for name, kind in (
        ("fromStatus", "字符串"), ("toStatus", "字符串"), ("amount", "整数"))]
    definition = {"objKind": "order", "objectApi": "Orders", "payload": fields}
    snapshot = {"lifecycles": {"order": {"version": 4,
        "states": [{"key": "draft"}, {"key": "paid"}], "transitions": [{"from": "draft", "to": "paid"}]}}}
    tree = parse_expression(
        "score@v2(order, day) == 120 AND prev(score@v2(order, day)) == 110 "
        "AND wow(score@v2(order, day)) >= 0.19 AND event.amount == 5 "
        "AND Orders.status == 'paid' AND related('store', 'status') == 'open' "
        "AND rule_fn('check', 'v1', event.amount) == True "
        "AND (event.fromStatus, event.toStatus) IN lifecycle('Orders', 4).transitions"
    )
    original = ast.dump(tree)
    fn_call = next(node for node in ast.walk(tree) if isinstance(node, ast.Call)
                   and isinstance(node.func, ast.Name) and node.func.id == "rule_fn")
    relation_call = next(node for node in ast.walk(tree) if isinstance(node, ast.Call)
                         and isinstance(node.func, ast.Name) and node.func.id == "related")
    functions = {ast.dump(fn_call): ({"_ontologyId": 6, "_functionCode": "check", "_functionVersion": "v1"}, ["amount"])}
    relations = {ast.dump(relation_call): ("store_id", {"store-1": "open"}, "store.status")}
    monkeypatch.setattr(rule_functions, "bind_rule_functions", AsyncMock(return_value=functions))
    monkeypatch.setattr(rule_relations, "bind_rule_relations", AsyncMock(return_value=relations))
    invoke = AsyncMock(return_value=True)
    monkeypatch.setattr(executor, "invoke_snapshot", invoke)
    evaluate = AsyncMock(return_value={"version": "v2", "rows": [
        {"objectCode": "order-1", "date": day, "value": value}
        for day, value in (("2026-11-08", "120"), ("2026-11-07", "110"), ("2026-11-01", "100"))
    ]})
    monkeypatch.setattr(metric_rules, "evaluate_metric", evaluate)
    monkeypatch.setattr(object_identity, "primary_column", lambda *_: table.c.id)
    monkeypatch.setattr(action_edits, "existing_row", AsyncMock(side_effect=lambda _s, _u, _o, _g, identity, **_: {"id": identity}))
    session, user = SimpleNamespace(), SimpleNamespace()
    inputs = {"fromStatus": "draft", "toStatus": "paid", "amount": 5, "__identity": "spoofed",
              "__object__.status": "paid", "__object__.store_id": "store-1"}
    for _ in range(2):
        expression = await bind_event_expression(session, user, tree, {}, snapshot, definition, obj, gov,
                                                at, "Asia/Shanghai", object_identity="order-1")
        assert (await expression.run(inputs, at))[0] is True
        assert ast.dump(tree) == original
        assert len(expression.bindings) == 3
    assert evaluate.await_count == 2  # One source evaluation per binding, shared by all three transforms.
    assert evaluate.await_args.kwargs == {"days": 93, "period": "day", "at": at,
        "timezone": "Asia/Shanghai", "object_kind": "order", "metric_version": "v2",
        "group_by": [], "object_identity": "order-1"}
    assert invoke.await_args.args[1] == {"amount": 5}
    missing = await bind_event_expression(session, user, tree, {}, snapshot, definition, obj, gov,
                                         at, "Asia/Shanghai", object_identity="another-order")
    with pytest.raises(Unavailable, match="缺少真实指标"):
        await missing.run(inputs, at)


def test_metric_calls_and_week_buckets_have_explicit_versions_and_timezone():
    obj = SimpleNamespace(code="order", api_name="Orders", display_name="订单")
    for text in ("metric_value('score', 0, 'day', 'value')", "prev(event.amount)",
                 "score@v2(other, day)", "metric_value('score', 2, 'month', 'value')"):
        with pytest.raises(AppError):
            metric_rules.metric_calls(parse_expression(text), obj)
    at = datetime(2026, 11, 8, 16, 30, tzinfo=UTC)
    rows = {"2026-11-02": "120", "2026-10-26": "100"}
    assert metric_rules.bucket_value(rows, at=at, timezone="Asia/Shanghai", period="week", transform="value") == 120
    assert metric_rules.bucket_value(rows, at=at, timezone="UTC", period="week", transform="value") == 100
    assert metric_rules.bucket_value(rows, at=at, timezone="Asia/Shanghai", period="week", transform="prev") == 100
    assert metric_rules.bucket_value(rows, at=at, timezone="Asia/Shanghai", period="week", transform="wow") == 0.2
    with pytest.raises(Unavailable):
        metric_rules.bucket_value({"2026-11-02": "120", "2026-10-26": "0"}, at=at,
                                  timezone="Asia/Shanghai", period="week", transform="wow")


async def test_metric_save_rejects_another_objects_aggregation_without_source_evaluation(monkeypatch):
    from app.common import auth, sql_guard
    from app.modules.governance import policy
    from app.modules.static import metric_execution_contract, metric_trial

    obj = SimpleNamespace(code="order", api_name="Orders", display_name="订单")
    monkeypatch.setattr(auth, "check_func", lambda *_: None)
    monkeypatch.setattr(sql_guard, "ensure_governed_tables", AsyncMock())
    monkeypatch.setattr(policy, "enforce", AsyncMock())
    monkeypatch.setattr(metric_execution_contract, "resolve_metric_revision", AsyncMock(return_value={
        "id": "score", "version": "v2", "formula": "COUNT(order)", "def": []}))
    monkeypatch.setattr(metric_trial, "execution_bindings", AsyncMock(return_value={}))
    monkeypatch.setattr(metric_trial, "compile_metric", lambda *_: (
        SimpleNamespace(object=SimpleNamespace(code="other")), None, object(), None, []))
    evaluate = AsyncMock(side_effect=AssertionError("saving a rule must not evaluate business rows"))
    monkeypatch.setattr(metric_rules, "evaluate_metric", evaluate)
    session = SimpleNamespace(info={"ontology_id": 6}, scalars=AsyncMock(return_value=[]))
    with pytest.raises(AppError, match="同一规则对象"):
        await metric_rules.validate_metric_calls(session, SimpleNamespace(),
            parse_expression("score@v2(order, day) > 0"), obj)
    evaluate.assert_not_awaited()


async def test_event_replay_binds_each_event_and_shares_the_preflight_budget(monkeypatch):
    from sqlalchemy import Integer, select
    from app.common import object_identity, sql_guard, source_read
    from app.modules.dynamic import event_rule_runtime, rule_functions, rule_runtime
    from app.modules.functions import executor
    from app.modules.governance import dynamic_guard, policy
    from app.modules.integration import action_edits
    from app.modules.versioning import repo

    at = datetime(2026, 11, 9, 10, tzinfo=UTC)
    table = Table("replay_orders", MetaData(), Column("id", Integer), Column("code", String), Column("status", String))
    obj = SimpleNamespace(code="order", api_name="Orders")
    gov = SimpleNamespace(table=table, row_identity="id", columns={c.name: c for c in table.c},
                          projection=None, links={}, storage_kind="local", source_sql=None, inherit=None,
                          object_type="order")
    fields = [{"api": "amount", "name": "amount", "type": "整数"}]
    event_type = SimpleNamespace(id=1, code="changed", status=SimpleNamespace(value="已发布"), payload=fields)
    events = [SimpleNamespace(id=index, code=f"event-{index}", object_id=f"order-{index}", obj_label=None,
        occurred_at=datetime(2026, 11, index, 10, tzinfo=UTC), payload={"amount": index},
        definition_snapshot={"id": "changed", "objKind": "order", "objectApi": "Orders", "payload": fields})
        for index in (7, 8)]
    session = SimpleNamespace(info={"ontology_id": 6}, scalar=AsyncMock(side_effect=[obj, event_type]),
                              scalars=AsyncMock(return_value=events))
    user = SimpleNamespace(id="reader", ontology_id=6, row_filters={}, attrs={})
    monkeypatch.setattr(policy, "enforce", AsyncMock())
    monkeypatch.setattr(sql_guard, "ensure_governed_tables", AsyncMock())
    monkeypatch.setattr(rule_runtime, "governed_tables", lambda *_: {"orders": gov})
    monkeypatch.setattr(rule_runtime, "apply_row_filter", AsyncMock(side_effect=lambda statement, *_: statement))
    monkeypatch.setattr(rule_runtime, "read_anchor", lambda *_: (at, None))
    monkeypatch.setattr(object_identity, "primary_column", lambda *_: table.c.code)
    monkeypatch.setattr(object_identity, "identity_rows", lambda *_: select(
        table.c.id.label("row_id"), table.c.code.label("identity")))
    monkeypatch.setattr(dynamic_guard, "event_fields", AsyncMock())
    monkeypatch.setattr(dynamic_guard, "event_payload", AsyncMock())
    monkeypatch.setattr(dynamic_guard, "scope", AsyncMock(side_effect=lambda _s, _u, statement, *_: statement))
    monkeypatch.setattr(repo.ReleaseRepo, "latest", AsyncMock(return_value=SimpleNamespace(snapshot={})))
    monkeypatch.setattr(source_read, "record", lambda *_: None)
    functions = {"fixed": ({"runtimeMode": "remote_http"}, [])}
    monkeypatch.setattr(rule_functions, "bind_rule_functions", AsyncMock(return_value=functions))
    budget = SimpleNamespace(require_capacity=Mock())
    create_budget = Mock(return_value=budget)
    monkeypatch.setattr(executor, "InvocationBudget", create_budget)
    expressions = []

    async def bind(*args, **kwargs):
        assert args[8] == events[len(expressions)].occurred_at
        assert kwargs["object_identity"] == events[len(expressions)].object_id
        expression = SimpleNamespace(columns={} if not expressions else {"status": table.c.status},
                                     run=AsyncMock(return_value=(True, f"event={len(expressions)}")))
        expressions.append(expression)
        return expression

    monkeypatch.setattr(event_rule_runtime, "bind_event_expression", bind)
    current_row = AsyncMock(return_value={"status": "paid"})
    monkeypatch.setattr(action_edits, "existing_row", current_row)
    definition = {"id": "rule", "objKind": "order", "version": 1, "conds": [],
        "expr": "rule_fn('check', 'v1', event.amount) > 0 AND rule_fn('check', 'v1', event.amount) < 10",
        "trigger": {"kind": "事件", "eventId": "changed", "timezone": "Asia/Shanghai"}}
    body = SimpleNamespace(mode="events", range="7d", anchor=None, page=1, size=100)
    result = await rule_runtime._run_rule(session, user, definition, definition, body, internal=True)
    assert result["evaluated"] == result["would"] == 2
    assert result["metricDataMode"] == "current" and result["metricAnchor"] == "event.occurred_at"
    create_budget.assert_called_once_with(remote_calls=True)
    budget.require_capacity.assert_called_once_with(4)
    assert all(expression.function_budget is budget for expression in expressions)
    current_row.assert_awaited_once_with(session, user, obj, gov, "order-8", lock=False)
    assert expressions[0].run.await_args.args == ({"amount": 7}, events[0].occurred_at)
    assert expressions[1].run.await_args.args == ({"amount": 8, "__object__.status": "paid"}, events[1].occurred_at)


async def test_event_target_uses_original_event_time_for_shared_metric_binding(monkeypatch):
    from app.common import sql_guard
    from app.modules.dynamic import event_rule_runtime, rule_runtime
    from app.modules.governance import dynamic_guard, policy
    from app.modules.integration import action_edits

    occurred_at = datetime(2026, 11, 7, 10, tzinfo=UTC)
    obj, gov = SimpleNamespace(code="order"), SimpleNamespace(object_type="order", inherit=None, storage_kind="local")
    session = SimpleNamespace(info={"ontology_id": 6, "function_batch": object()}, scalar=AsyncMock(return_value=obj))
    user = SimpleNamespace()
    monkeypatch.setattr(policy, "enforce", AsyncMock())
    monkeypatch.setattr(dynamic_guard, "event_payload", AsyncMock())
    monkeypatch.setattr(sql_guard, "ensure_governed_tables", AsyncMock())
    monkeypatch.setattr(rule_runtime, "governed_tables", lambda *_: {"order": gov})
    monkeypatch.setattr(action_edits, "existing_row", AsyncMock(return_value={}))
    expression = SimpleNamespace(columns={}, run=AsyncMock(return_value=(True, "metric=120")))
    bind = AsyncMock(return_value=expression)
    monkeypatch.setattr(event_rule_runtime, "bind_event_expression", bind)
    event = SimpleNamespace(occurred_at=occurred_at, payload={"amount": 5}, definition_snapshot={"payload": []})
    assert await rule_runtime.evaluate_target(session, user,
        {"id": "rule", "objKind": "order", "expr": "metric_value('m', 1, 'day', 'value') > 0", "trigger": {}},
        "order-1", event=event, at=datetime(2026, 11, 9, tzinfo=UTC))
    assert bind.await_args.args[8] == occurred_at
    assert bind.await_args.kwargs["object_identity"] == "order-1"
    expression.run.assert_awaited_once_with({"amount": 5}, occurred_at)


async def test_legacy_event_alias_uses_authorized_primary_only_for_metric_groups(monkeypatch):
    from sqlalchemy import Integer
    from app.common import object_identity
    from app.core.errors import Forbidden
    from app.modules.dynamic import rule_functions, rule_relations
    from app.modules.integration import action_edits

    at = datetime(2026, 11, 9, 10, tzinfo=UTC)
    table = Table("legacy_devices", MetaData(), Column("id", Integer), Column("code", String))
    obj = SimpleNamespace(code="Device", api_name="Device", display_name="设备")
    gov = SimpleNamespace(table=table, storage_kind="local")
    session, user = SimpleNamespace(), SimpleNamespace()
    tree = parse_expression("metric_value('amount', 2, 'day', 'value') == 10")
    event = SimpleNamespace(object_id="DEV-001", payload={"amount": 999},
                            definition_snapshot={"objKind": "Device", "payload": []})
    source = {"id": 7, "code": "DEV-001"}
    current_row = AsyncMock(return_value=source)
    monkeypatch.setattr(action_edits, "existing_row", current_row)
    monkeypatch.setattr(object_identity, "primary_column", lambda *_: table.c.id)
    monkeypatch.setattr(rule_functions, "bind_rule_functions", AsyncMock(return_value={}))
    monkeypatch.setattr(rule_relations, "bind_rule_relations", AsyncMock(return_value={}))
    evaluate = AsyncMock(return_value={"version": "v2", "rows": [
        {"objectCode": "7", "date": "2026-11-08", "value": "10"}]})
    monkeypatch.setattr(metric_rules, "evaluate_metric", evaluate)
    for source_row in (None, source):
        expression = await bind_event_expression(session, user, tree, {}, {}, event.definition_snapshot,
            obj, gov, at, "Asia/Shanghai", object_identity=event.object_id, source_row=source_row)
        assert (await expression.run(event.payload, at))[0] is True
        assert expression.metric_identity == "7"
        assert evaluate.await_args.kwargs["object_identity"] == "7"
        assert event.object_id == "DEV-001" and event.payload == {"amount": 999}
    current_row.assert_awaited_once_with(session, user, obj, gov, "DEV-001", lock=False)
    current_row.side_effect = Forbidden("对象不存在、不唯一或超出行权限")
    evaluate.reset_mock()
    with pytest.raises(Forbidden):
        await bind_event_expression(session, user, tree, {}, {}, event.definition_snapshot,
            obj, gov, at, "Asia/Shanghai", object_identity="ambiguous-alias")
    evaluate.assert_not_awaited()
