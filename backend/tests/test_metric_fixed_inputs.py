"""Targeted definitions for retained-input replay. Intentionally not run during UI acceptance."""

from datetime import UTC, date, datetime
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import Column, Integer, MetaData, Numeric, Table, literal, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import quoted_name

from app.common.auth import CurrentUser
from app.core.errors import AppError
from app.modules.static.metric_inputs import authorization, canonical, decode_value, materialize, prepare_inputs
from app.modules.static.metric_relation import Plan, _measure_query


def test_input_codec_retains_money_dates_and_native_scalar_types():
    source = {"amount": Decimal("10.010"), "date": date(2026, 11, 8),
              "at": datetime(2026, 11, 8, tzinfo=UTC), "number": 3, "text": "3", "boolean": True}
    decoded = decode_value(json.loads(canonical(source)))
    assert decoded == source
    assert type(decoded["number"]) is int and type(decoded["text"]) is str
    assert json.loads(canonical({"columns": [quoted_name("amount", True)]})) == {"columns": ["amount"]}
    with pytest.raises(AppError):
        canonical({"value": float("nan")})


def test_replay_authorization_changes_with_actor_purpose_and_row_scope():
    user = CurrentUser(id="u1", name="reader", ontology_id=1)
    assert authorization(user, "analysis") != authorization(user, "export")
    other = CurrentUser(id="u1", name="reader", ontology_id=1, row_filters={"order": {"deny": True}})
    assert authorization(user, "analysis") != authorization(other, "analysis")


@pytest.mark.asyncio
async def test_missing_retained_input_fails_before_reading_current_rows():
    session = SimpleNamespace(info={"metric_input_replay": {}})
    context = {"mappings": {}}
    with pytest.raises(AppError, match="不能读取当前行"):
        await prepare_inputs(session, None, {"id": "metric", "version": "v1"}, context)


@pytest.mark.parametrize("role", ["base", "r_sales", "u_sales", "m_sales"])
def test_materialized_grain_query_contains_exact_inputs_and_no_live_source(role):
    table = Table("current_business_table", MetaData(), Column("id", Integer), Column("amount", Numeric))
    alias = table.alias(role)
    measure = {"id": "sales", "aggregation": "sum", "grain": [role], "allocation": "exclusive",
               "value": alias.c.amount, "references": {(role, "amount")}}
    context = {"aliases": {role: alias}, "objects": {role: SimpleNamespace(code="order")},
               "mappings": {role: SimpleNamespace(storage_kind="local", object_type="order", name=table.name)},
               "primary": {role: alias.c.id}, "temporal": None, "predicate": None, "dimensions": [],
               "measures": [measure], "joins": {}, "plan": Plan({"alias": role}, [], [], [])}
    inputs = {role: {"objectType": "order", "columns": ["id", "amount"], "complete": True,
                       "rows": [{"id": 1, "amount": Decimal("11.25")}], "source": {"objectType": "order"}}}
    captured = materialize(context, inputs)
    aggregate, checks = _measure_query(captured, captured["measures"][0], [literal("当前")], [], None,
                                       constant_bucket=True)
    sql = str(select(aggregate).compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "current_business_table" not in sql
    assert "VALUES" in sql and "11.25" in sql and "NUMERIC" in sql
    assert captured["inputProof"]["sources"][0]["rowCount"] == 1
    assert checks
