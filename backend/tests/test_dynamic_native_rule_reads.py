"""Native runtime-record scope and rule reads must never reference an index in PostgreSQL."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlglot
from sqlalchemy import Column, Float, MetaData, String, Table, select
from sqlalchemy.dialects import postgresql

from app.common.auth import CurrentUser
from app.core.errors import AppError
from app.modules.dynamic import row_scope, rule_runtime
from app.modules.dynamic.rules_models import RuleHit


def native_contract():
    table = Table("native_index_source", MetaData(), Column("_id", String), Column("reading", Float))
    mapping = SimpleNamespace(table=table, object_type="Observation", inherit=None,
        row_identity="_id", columns=dict(table.c.items()), projection=frozenset(table.c.keys()),
        source_sql=None, source_metadata={}, storage_kind="elasticsearch")
    primary = SimpleNamespace(api_name="document_id", source_column="_id", backing_column=None,
        is_pk=True, is_title=False, is_sensitive=False, visibility="normal", transform="")
    obj = SimpleNamespace(code="Observation", api_name="Observation", pk_property="document_id", properties=[primary])
    return obj, mapping


async def test_native_system_records_only_use_explicit_unrestricted_kind_grants(monkeypatch):
    from app.modules.governance import dynamic_guard, policy, query_guard

    _, mapping = native_contract()
    session = SimpleNamespace(info={"ontology_id": 10})
    user = CurrentUser(id="reader", name="Reader", ontology_id=10, row_filters={"Observation": None})
    monkeypatch.setattr(row_scope, "ensure_governed_tables", AsyncMock())
    monkeypatch.setattr(row_scope, "governed_tables", lambda *_: {mapping.table.name: mapping})
    monkeypatch.setattr(policy, "plain_reference", AsyncMock(return_value=True))
    monkeypatch.setattr(policy, "enforce", AsyncMock())
    monkeypatch.setattr(query_guard, "property_resources", AsyncMock(return_value={
        ("Observation", "reading"): {"property:Observation:reading"}}))

    async def keep_scope(_session, _user, statement, _model):
        return statement

    monkeypatch.setattr(dynamic_guard, "scope", keep_scope)
    statement = await row_scope.scoped_instances(session, select(RuleHit.code), user, RuleHit.obj_kind, RuleHit.obj_id)
    sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "native_index_source" not in sql and "Observation" in sql
    assert await row_scope.visible_references(session, user, [("Observation", "retained-document")]) == {("Observation", "retained-document")}

    user.row_filters["Observation"] = {"field": "reading", "op": ">", "value": 40}
    statement = await row_scope.scoped_instances(session, select(RuleHit.code), user, RuleHit.obj_kind, RuleHit.obj_id)
    sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "native_index_source" not in sql and "WHERE false" in sql
    assert not await row_scope.visible_references(session, user, [("Observation", "retained-document")])

    user.row_filters["Observation"] = None
    monkeypatch.setattr(policy, "plain_reference", AsyncMock(return_value=False))
    statement = await row_scope.scoped_instances(session, select(RuleHit.code), user, RuleHit.obj_kind, RuleHit.obj_id)
    assert "WHERE false" in str(statement.compile(dialect=postgresql.dialect()))
    assert not await row_scope.visible_references(session, user, [("Observation", "retained-document")])


async def test_native_rule_reads_keep_flat_projection_limits_and_exact_target(monkeypatch):
    from app.common import sql_guard

    obj, mapping = native_contract()
    session = SimpleNamespace(info={"ontology_id": 10}, execute=AsyncMock(side_effect=AssertionError("native inputs reached PostgreSQL")))
    user = CurrentUser(id="reader", name="Reader", ontology_id=10, row_filters={"Observation": None})
    queries = []

    async def guarded(conn, sql, principal, *, session):
        assert conn is None and principal is user
        queries.append(sqlglot.parse_one(sql, read="postgres"))
        return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: [
            {"reading": 45.5, "__row_id": "doc-1", "__identity": "doc-1"}
        ]))

    monkeypatch.setattr(sql_guard, "run_guarded", guarded)
    rows = await rule_runtime.native_rule_rows(session, user, obj, mapping, {"reading": mapping.table.c.reading})
    assert rows[0]["reading"] == 45.5 and rows[0]["_identity_unique"] is True
    tree = queries[-1]
    assert len(list(tree.find_all(sqlglot.exp.Table))) == 1
    assert not tree.find(sqlglot.exp.Join, sqlglot.exp.Subquery, sqlglot.exp.Cast)
    assert tree.args.get("order") is None and tree.args["limit"].expression.this == "10001"
    await rule_runtime.native_rule_rows(session, user, obj, mapping, {"reading": mapping.table.c.reading}, identity="doc-1")
    tree = queries[-1]
    assert tree.args["limit"].expression.this == "2"
    assert tree.args["where"].this.left.name == "_id" and tree.args["where"].this.right.this == "doc-1"
    session.execute.assert_not_awaited()


async def test_native_target_missing_or_ambiguous_never_becomes_false_success(monkeypatch):
    from app.common import sql_guard

    obj, mapping = native_contract()
    session, user = SimpleNamespace(info={"ontology_id": 10}), SimpleNamespace(ontology_id=10)
    for values in ([], [{"__row_id": "doc-1"}, {"__row_id": "doc-1"}]):
        response = SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: values))
        monkeypatch.setattr(sql_guard, "run_guarded", AsyncMock(return_value=response))
        with pytest.raises(AppError) as caught:
            await rule_runtime.native_rule_rows(session, user, obj, mapping, {}, identity="doc-1")
        assert caught.value.code == "RULE_EVALUATION_UNAVAILABLE"


async def test_native_source_failure_propagates_instead_of_reporting_zero_candidates(monkeypatch):
    from app.common import sql_guard

    obj, mapping = native_contract()
    failure = AppError("source unavailable", code="ES_READ_FAILED", status_code=503)
    monkeypatch.setattr(sql_guard, "run_guarded", AsyncMock(side_effect=failure))
    with pytest.raises(AppError) as caught:
        await rule_runtime.native_rule_rows(SimpleNamespace(info={"ontology_id": 10}), SimpleNamespace(ontology_id=10), obj, mapping, {})
    assert caught.value is failure


async def test_native_rule_target_recheck_uses_exact_adapter_and_needed_columns(monkeypatch):
    from app.common import sql_guard
    from app.modules.dynamic import metric_rules
    from app.modules.governance import policy
    from app.modules.integration import action_edits

    obj, mapping = native_contract()
    session = SimpleNamespace(info={"ontology_id": 10, "function_batch": object()}, scalar=AsyncMock(return_value=obj))
    user = CurrentUser(id="reader", name="Reader", ontology_id=10)
    expression = SimpleNamespace(columns={"reading": mapping.table.c.reading}, run=AsyncMock(return_value=(True, "45.5")))
    native = AsyncMock(return_value=[{"reading": 45.5, "__identity": "doc-1", "__row_id": "doc-1"}])
    pg_row = AsyncMock(side_effect=AssertionError("native target reached PostgreSQL identity lookup"))
    monkeypatch.setattr(policy, "enforce", AsyncMock())
    monkeypatch.setattr(sql_guard, "ensure_governed_tables", AsyncMock())
    monkeypatch.setattr(rule_runtime, "governed_tables", lambda *_: {mapping.table.name: mapping})
    monkeypatch.setattr(rule_runtime, "native_rule_rows", native)
    monkeypatch.setattr(metric_rules, "bind_metrics", AsyncMock(return_value=expression))
    monkeypatch.setattr(action_edits, "existing_row", pg_row)
    matched = await rule_runtime.evaluate_target(session, user,
        {"id": "IR-test", "objKind": "Observation", "expr": "Observation.reading >= 40", "trigger": {}}, "doc-1")
    assert matched is True
    assert native.await_args.kwargs["identity"] == "doc-1"
    assert set(native.await_args.args[4]) == {"reading"}
    pg_row.assert_not_awaited()


async def test_native_snapshot_rejects_ids_that_cannot_be_saved_as_rule_hits(monkeypatch):
    from app.common import sql_guard

    obj, mapping = native_contract()
    session, user = SimpleNamespace(info={"ontology_id": 10}), SimpleNamespace(ontology_id=10)
    for code in (None, "", 123, "x" * 65, "doc\x00id"):
        response = SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: [
            {"__row_id": code, "__identity": code}
        ]))
        monkeypatch.setattr(sql_guard, "run_guarded", AsyncMock(return_value=response))
        with pytest.raises(AppError) as caught:
            await rule_runtime.native_rule_rows(session, user, obj, mapping, {})
        assert caught.value.code == "RULE_EVALUATION_UNAVAILABLE"
