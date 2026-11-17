"""Metric request validation and deterministic-query handoff without live services."""

from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.modules.qa import semantic
from app.modules.qa.metric_query import MetricQueryIn
from app.modules.static import metric_program
from app.modules.static.metric_trial import MetricTrialIn


@pytest.mark.parametrize("unsupported", [
    {"metricVersion": "v1"},
    {"filters": {"region": ["华东"]}},
    {"groupBy": ["region"]},
])
def test_trial_rejects_conditions_it_cannot_apply(unsupported):
    with pytest.raises(ValidationError):
        MetricTrialIn.model_validate(unsupported)
    assert MetricTrialIn.model_validate({"days": 7}).days == 7


@pytest.mark.parametrize("body", [
    {"snapshot": True, "days": 7},
    {"snapshot": True, "period": "day"},
    {"snapshot": True, "at": "2026-11-07T00:00:00+08:00"},
    {"snapshot": False, "at": "2026-11-07T00:00:00"},
    {"groupBy": ["region", "region"]},
    {"groupBy": [""]},
    {"filter": {"region": ["华东"]}},
    {"filters": {"region": []}},
    {"filters": {"region": [{"unexpected": "object"}]}},
])
def test_query_rejects_conflicting_time_and_invalid_conditions(body):
    with pytest.raises(ValidationError):
        MetricQueryIn.model_validate(body)


def test_query_preserves_aware_cutoff_version_and_typed_values():
    query = MetricQueryIn.model_validate({
        "snapshot": False, "days": 7, "period": "day", "at": "2026-11-07T00:00:00+08:00",
        "metricVersion": "v3", "groupBy": ["region"], "filters": {"region": [None, 1, False, "华东"]},
    })
    assert query.at.utcoffset().total_seconds() == 8 * 3600
    assert query.metric_version == "v3"
    assert query.filters["region"] == [None, 1, False, "华东"]
    assert type(query.filters["region"][1]) is int
    assert type(query.filters["region"][2]) is bool


@pytest.mark.parametrize("unsupported", [
    {"groupBy": ["region"]},
    {"metrics": "orders"},
    {"metrics": [1]},
    {"metrics": [" "]},
    {"dimensions": "region"},
    {"dimensions": [None]},
    {"time": []},
    {"time": {"startDate": "2026-11-01"}},
    {"time": {"start": 20261101}},
    {"time": {"start": ""}},
    {"filters": None},
    {"filters": {}},
    {"filters": [None]},
    {"filters": [{"dimension": "region", "value": "华东", "exclude": True}]},
    {"filters": [{"dimension": "region", "op": [], "value": "华东"}]},
    {"filters": [{"dimension": "", "value": "华东"}]},
    {"filters": [{"dimension": "region", "op": "="}]},
])
def test_semantic_guard_rejects_unknown_or_malformed_conditions(unsupported):
    with pytest.raises(semantic.MetricPlanInvalid):
        semantic.query_body({"metric": {"metrics": ["orders"], **unsupported}})


@pytest.mark.asyncio
async def test_relation_query_handoff_preserves_versions_time_and_typed_null(monkeypatch):
    body = {
        "metrics": ["orders"], "dimensions": ["region"], "versions": {"orders": "v3"},
        "time": {"start": "2026-11-01", "end": "2026-11-08", "grain": "day"},
        "filters": [{"dimension": "region", "op": "in", "value": [None, 1, False, "华东"]}],
    }
    manifest = {"metrics": [{
        "name": "orders", "type": "program", "label": "订单",
        "config": {"meta": {"rengu": {"dimensions": [{"id": "region", "label": "大区"}]}}},
    }]}
    result = {"columns": ["region", "orders"], "rows": [], "dataMode": "current",
              "definitionVersions": [{"id": "orders", "version": "v3"}]}
    execute = AsyncMock(return_value=result)
    monkeypatch.setattr(metric_program, "query_programs", execute)
    session, user = object(), object()
    now = datetime(2026, 11, 7, tzinfo=timezone.utc)
    plan, returned = await semantic.execute_program(session, user, {"metric": body}, manifest, now, 11)
    execute.assert_awaited_once_with(
        session, user, manifest, ["orders"], group_by=["region"], where=body["filters"],
        time_range=body["time"], now=now, limit=11, versions={"orders": "v3"},
    )
    assert plan.echo == body
    assert plan.execution["definitionVersions"] == result["definitionVersions"]
    assert returned is result
    assert execute.await_args.kwargs["where"][0]["value"][0] is None
    assert type(execute.await_args.kwargs["where"][0]["value"][2]) is bool


def dimension_repair_requests():
    original = {"metric": {
        "metrics": ["orders"], "dimensions": ["store__city", "store__region"],
        "filters": [
            {"dimension": "store__city", "op": "in", "value": ["杭州", None, False, 1, 1.5]},
            {"dimension": "store__region", "op": "=", "value": "华东"},
        ],
        "versions": {"orders": "v3"},
        "time": {"start": "2026-11-01", "end": "2026-11-08", "grain": "day"},
        "context": {"mode": "new", "sourceTurnId": None},
    }}
    candidate = deepcopy(original)
    candidate["metric"]["dimensions"] = ["city", "region"]
    candidate["metric"]["filters"][0]["dimension"] = "city"
    candidate["metric"]["filters"][1]["dimension"] = "region"
    return original["metric"], candidate["metric"]


def test_dimension_repair_only_renames_declared_reference_positions():
    original, candidate = dimension_repair_requests()
    before = deepcopy(original)
    assert semantic.metric_dimension_repair_preserves(original, candidate)
    assert original == before
    assert semantic.metric_dimension_repair_preserves(original, deepcopy(original))


@pytest.mark.parametrize("change", [
    {"metrics": ["other_metric"]},
    {"versions": {"orders": "v4"}},
    {"time": {"start": "2026-10-01", "end": "2026-11-08", "grain": "day"}},
    {"context": {"mode": "continue", "sourceTurnId": "old-turn"}},
    {"dimensions": []},
    {"dimensions": ["city"]},
    {"dimensions": ["city", "region", "store"]},
    {"dimensions": "city"},
    {"filters": []},
    {"unexpected": "ignored"},
])
def test_dimension_repair_rejects_changed_scope_or_missing_conditions(change):
    original, candidate = dimension_repair_requests()
    candidate.update(change)
    assert not semantic.metric_dimension_repair_preserves(original, candidate)


@pytest.mark.parametrize(("index", "replacement"), [(0, "上海"), (1, "null"), (2, 0), (3, True), (3, 1.0)])
def test_dimension_repair_preserves_filter_json_types_and_values(index, replacement):
    original, candidate = dimension_repair_requests()
    candidate["filters"][0]["value"][index] = replacement
    assert not semantic.metric_dimension_repair_preserves(original, candidate)


def test_dimension_repair_preserves_filter_order_operator_and_key_presence():
    original, candidate = dimension_repair_requests()
    candidate["filters"].reverse()
    assert not semantic.metric_dimension_repair_preserves(original, candidate)
    original, candidate = dimension_repair_requests()
    candidate["filters"][0]["op"] = "="
    assert not semantic.metric_dimension_repair_preserves(original, candidate)
    original, candidate = dimension_repair_requests()
    del candidate["filters"][1]["op"]
    assert not semantic.metric_dimension_repair_preserves(original, candidate)
    original, candidate = dimension_repair_requests()
    del candidate["dimensions"]
    assert not semantic.metric_dimension_repair_preserves(original, candidate)


def test_dimension_repair_rejects_malformed_original_and_sql_substitution():
    original, candidate = dimension_repair_requests()
    assert not semantic.metric_dimension_repair_preserves(original, {"query": {"sql": "SELECT 1"}})
    candidate["query"] = {"sql": "SELECT 1"}
    assert not semantic.metric_dimension_repair_preserves(original, candidate)
    original, candidate = dimension_repair_requests()
    original["time"] = {"startDate": "2026-11-01"}
    assert not semantic.metric_dimension_repair_preserves(original, candidate)


@pytest.mark.parametrize(("sources", "completeness", "expected"), [
    pytest.param([], None, [], id="no-sources"),
    pytest.param(
        [{"sourceType": "PostgreSQL", "readMode": "sql"}], None, [], id="local-sql",
    ),
    pytest.param(
        [{"sourceType": "PostgreSQL", "mirrorCompleteness": "full"}], "full",
        ["数据来自最近完整扫描的外部镜像，后续源变更仍需同步。"], id="complete-mirror",
    ),
    pytest.param(
        [{"sourceType": "MySQL", "mirrorCompleteness": "partial"}], "partial",
        ["外部镜像同步尚未完整完成，结果包含已保留与已提交的数据。"], id="partial-mirror",
    ),
    pytest.param(
        [{"sourceType": "Elasticsearch", "readMode": "native"}], None,
        ["数据直接查询 Elasticsearch，未复制到平台镜像。"], id="native-elasticsearch",
    ),
    pytest.param(
        [{"sourceType": "Elasticsearch", "readMode": "mirror", "mirrorCompleteness": "full"}], "full",
        ["数据来自最近完整扫描的外部镜像，后续源变更仍需同步。"], id="mirrored-elasticsearch",
    ),
    pytest.param(
        [{"sourceType": "PostgreSQL", "readMode": "sql"},
         {"sourceType": "MySQL", "mirrorCompleteness": "partial"},
         {"sourceType": "Elasticsearch", "readMode": "native"}], "partial",
        ["外部镜像同步尚未完整完成，结果包含已保留与已提交的数据。",
         "数据直接查询 Elasticsearch，未复制到平台镜像。"], id="mixed-sources",
    ),
])
def test_source_notes_match_actual_read_modes(sources, completeness, expected):
    from app.modules.qa.chain import _source_notes

    before = deepcopy(sources)
    assert _source_notes(sources, completeness) == expected
    assert sources == before


@pytest.mark.parametrize("operator", ["IN", "NOT IN"])
def test_metric_membership_filter_uses_typed_bounded_scalar_values(operator):
    from sqlalchemy import BigInteger, column
    from sqlalchemy.dialects import postgresql
    from app.modules.static.metric_trial import BoundFormula, parse_formula

    bound = BoundFormula([], 1)
    bound.column = lambda node: column("device_id", BigInteger())
    tree = parse_formula(f"1 WHERE Device.device_id {operator} (1, -2, 9007199254740993)")
    compiled = bound.predicate(tree.args["where"].this).compile(dialect=postgresql.dialect())
    assert list(compiled.params.values()) == [[1, -2, 9007199254740993]]
    assert operator in str(compiled)


@pytest.mark.parametrize("value", ["SELECT device_id FROM other", "Device.other_id", "1 + 2", "NULL", "TRUE",
                                   "9223372036854775808", ",".join("1" for _ in range(101))])
def test_metric_membership_rejects_queries_dynamic_values_invalid_types_and_unbounded_lists(value):
    from sqlalchemy import BigInteger, column
    from app.core.errors import AppError
    from app.modules.static.metric_trial import BoundFormula, parse_formula

    bound = BoundFormula([], 1)
    bound.column = lambda node: column("device_id", BigInteger())
    tree = parse_formula(f"1 WHERE Device.device_id IN ({value})")
    with pytest.raises(AppError):
        bound.predicate(tree.args["where"].this)


@pytest.mark.parametrize("predicate", ["Device.device_id IS NULL", "Device.device_id IS NOT NULL",
                                       "Device.device_id IN (1, 2, 3)", "Device.device_id NOT IN (1, 2, 3)",
                                       "Device.device_id = 1 OR Device.device_id = 2"])
@pytest.mark.parametrize("inline", [False, True])
def test_metricflow_membership_uses_existing_controlled_program_export(monkeypatch, predicate, inline):
    from types import SimpleNamespace
    from sqlalchemy import DateTime, column
    from app.modules.static import metricflow_export

    governed = SimpleNamespace(binding=None)
    monkeypatch.setattr(metricflow_export, "compile_metric", lambda *args: (
        SimpleNamespace(governed=governed), None, column("observed_at", DateTime()), None, []))
    metric = {"formula": "SUM(Device.amount)" + (" WHERE " + predicate if inline else ""),
              "def": [] if inline else [{"k": "默认过滤", "v": predicate}]}
    row = SimpleNamespace(api_name="amount_api", display_name="合计", code="M-amount", version="v2",
                          unit="", status=SimpleNamespace(value="已发布"))
    models = {}
    exported = metricflow_export._export_metric(metric, row, [], 1, models)
    assert len(exported) == 1 and exported[0]["type"] == "program"
    assert exported[0]["config"]["meta"]["rengu"]["id"] == row.code
    assert exported[0]["config"]["meta"]["rengu"]["version"] == "v2"
    assert models == {}


@pytest.mark.parametrize("formula", ["SUM(Observation.temperature) + 1",
    "SUM(Observation.temperature) / COUNT(Observation.device_id)",
    "SUM(Observation.temperature) / 0", "SUM(Observation.temperature) + 9007199254740993"])
def test_es_metric_calculation_projects_only_native_aggregates(formula):
    from types import SimpleNamespace
    from sqlalchemy import Integer, Numeric, column, select, table
    from sqlalchemy.dialects import postgresql
    from app.modules.data.elasticsearch_native import Plan
    from app.modules.static.metric_trial import BoundFormula, native_calculation, parse_formula
    import sqlglot

    source = table("observations", column("temperature", Numeric()), column("device_id", Integer()))
    bound = BoundFormula([], 1)
    bound.governed = SimpleNamespace(storage_kind="elasticsearch")
    bound.column = lambda node: source.c[node.name]
    calculation = native_calculation(parse_formula(formula), bound)
    assert calculation and not set(calculation["measures"]) & {"date", "cutoff", "code", "value"}
    query = select(*(value.label(key) for key, value in calculation["measures"].items())).select_from(source)
    tree = sqlglot.parse_one(str(query.compile(dialect=postgresql.dialect())), read="postgres")
    plan = Plan(SimpleNamespace(name="observations", projection={"temperature", "device_id"}),
        {"temperature": {"kind": "decimal", "exact": "temperature"},
         "device_id": {"kind": "integer", "exact": "device_id"}}, tree)
    for item in tree.selects:
        plan.aggregate(item.this, item.alias)
    assert "9007199254740993" not in str(query)


async def test_es_metric_local_combination_preserves_groups_source_proof_null_and_exact_values():
    from datetime import datetime, timezone
    from decimal import Decimal
    from types import SimpleNamespace
    from app.modules.static.metric_trial import combine_native_calculation, parse_formula

    moment = datetime(2026, 11, 9, tzinfo=timezone.utc)
    proof = [{"sourceType": "Elasticsearch", "readAt": "original-pit"}]
    rows = [{"date": "2026-11-09", "cutoff": moment, "code": "device-1", "__metric_aggregate_0": "50"},
            {"date": "2026-11-10", "cutoff": moment, "code": "device-2", "__metric_aggregate_0": None}]

    async def execute(sql):
        assert "observations" not in sql and "9007199254740993" in sql and "VALUES" in sql
        return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: [
            {"__row": 0, "value": Decimal("9007199254741043")}, {"__row": 1, "value": None}]))

    async def connection():
        return SimpleNamespace(exec_driver_sql=execute)

    session = SimpleNamespace(info={"last_guarded_sources": proof}, connection=connection)
    result = await combine_native_calculation(session, rows, {"measures": {"__metric_aggregate_0": None},
        "formula": parse_formula("__metric_aggregate_0 + 9007199254740993").expressions[0]})
    assert result == [{"date": row["date"], "cutoff": moment, "code": row["code"], "value": value}
        for row, value in zip(rows, [Decimal("9007199254741043"), None], strict=True)]
    assert session.info["last_guarded_sources"] is proof
    assert "__metric_aggregate_0" in rows[0]


@pytest.mark.parametrize("formula", ["SUM(Observation.temperature)", "(COUNT(Observation.device_id))"])
def test_es_plain_aggregate_keeps_fast_path(formula):
    from types import SimpleNamespace
    from app.modules.static.metric_trial import native_calculation, parse_formula

    assert native_calculation(parse_formula(formula), SimpleNamespace(
        governed=SimpleNamespace(storage_kind="elasticsearch"))) is None


@pytest.mark.parametrize("formula", ["SUM(Observation.temperature + 1)", "AVG(ABS(Observation.temperature))"])
def test_es_unsupported_row_expressions_cannot_claim_readiness(formula):
    from types import SimpleNamespace
    from app.core.errors import AppError
    from app.modules.static.metric_trial import native_calculation, parse_formula

    with pytest.raises(AppError) as error:
        native_calculation(parse_formula(formula), SimpleNamespace(
            governed=SimpleNamespace(storage_kind="elasticsearch")))
    assert error.value.details["reason"] == "ES_METRIC_AGGREGATE_UNSUPPORTED"


def test_es_bare_object_count_uses_published_primary_instead_of_nullable_business_id(monkeypatch):
    from types import SimpleNamespace
    from sqlalchemy import Integer, String, column, table
    from app.common import object_identity
    from app.modules.static.metric_trial import BoundFormula, parse_formula

    source = table("observations", column("_id", String()), column("id", Integer()))
    governed = SimpleNamespace(source_sql=None, storage_kind="elasticsearch", table=source,
                               projection=frozenset({"_id"}))
    bound = BoundFormula([], 1)
    bound.bind_object = lambda name: governed
    monkeypatch.setattr(object_identity, "primary_column", lambda obj, gov: source.c._id)
    counted = bound.expression(parse_formula("COUNT(Observation)").expressions[0])
    assert str(counted) == "count(observations._id)"


def test_local_object_count_respects_projection_without_storage_id():
    import sqlite3
    from types import SimpleNamespace

    from sqlalchemy import Integer, String, column, select, table

    from app.modules.static.metric_trial import BoundFormula, parse_formula

    source = table("records", column("id", Integer()), column("business_key", String()))
    governed = SimpleNamespace(
        table=source, source_sql=None, storage_kind="local", projection=frozenset({"business_key"})
    )
    bound = BoundFormula([], 1)
    bound.bind_object = lambda name: governed
    counted = bound.expression(parse_formula("COUNT(Records)").expressions[0])
    query = str(select(counted).select_from(source))
    assert "count(*)" in query and "records.id" not in query
    with sqlite3.connect(":memory:") as connection:
        connection.execute("CREATE TABLE records (business_key TEXT)")
        connection.executemany("INSERT INTO records VALUES (?)", [("K-1",), (None,)])
        assert connection.execute(query).fetchone()[0] == 2


@pytest.mark.parametrize("operator, expected", [("IS NULL", 1), ("IS NOT NULL", 2), ("= ''", 1)])
def test_metric_null_and_empty_string_filters_are_distinct(operator, expected):
    import sqlite3

    from sqlalchemy import String, column, func, select, table

    from app.modules.static.metric_trial import BoundFormula, parse_formula

    source = table("records", column("business_key", String()))
    bound = BoundFormula([], 1)
    bound.column = lambda node: source.c[node.name]
    tree = parse_formula("1 WHERE Records.business_key " + operator)
    query = select(func.count()).select_from(source).where(bound.predicate(tree.args["where"].this))
    compiled = query.compile(compile_kwargs={"literal_binds": True})
    with sqlite3.connect(":memory:") as connection:
        connection.execute("CREATE TABLE records (business_key TEXT)")
        connection.executemany("INSERT INTO records VALUES (?)", [(None,), ("",), ("K-1",)])
        assert connection.execute(str(compiled)).fetchone()[0] == expected
