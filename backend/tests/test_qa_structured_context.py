"""Unexecuted, extendable evaluation definitions for structural conversation constraints."""

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.common.sql_guard import assert_single_select
from app.core.errors import AppError
from app.modules.qa import query_context as context

CASES = json.loads(Path(__file__).with_name("qa_context_scenarios.json").read_text(encoding="utf-8"))
BASE_SQL = "SELECT id, name FROM vehicle WHERE status = 'ready' AND score >= 20 ORDER BY score DESC"
OBJECTS = [{"table": "vehicle", "words": ["Vehicle", "车辆"]}, {"table": "store", "words": ["Store", "门店"]}]
FIELDS = [
    {"table": "vehicle", "column": name, "words": words}
    for name, words in [
        ("id", ["id", "编号"]),
        ("name", ["name", "名称"]),
        ("status", ["status", "状态"]),
        ("score", ["Score", "得分"]),
        ("occurred_at", ["occurred_at", "发生时间"]),
    ]
]


def ai_context(**changes):
    return {"mode": "continue", "sourceTurnId": "T001", "replace": [], "remove": [], "values": [],
            "shapeChanged": False, "orderChanged": False, "order": [], "group": [], "limit": None,
            "limitChanged": False, "time": None, **changes}


def ai_plan(value, sql=BASE_SQL, *, query_sql=None):
    fields = [{**field, "fieldId": f"{field['table']}.{field['column']}",
               "type": "integer" if field["column"] in ("id", "score") else "datetime" if field["column"] == "occurred_at" else "string"}
              for field in FIELDS]
    return context.model_context({"sql": sql, "question": "可信上一问", "source": {"turnId": "T001"}}, value,
        fields=fields, time_columns={"occurred_at"}, now=datetime.fromisoformat("2026-11-06T12:00:00+08:00"), sql=query_sql)


def test_ai_declared_negation_is_applied_without_reinterpreting_the_original_language():
    plan, trace = ai_plan(ai_context(replace=["vehicle.status"],
        values=[{"field": "vehicle.status", "op": "ne", "value": "ready"}]))
    tree = assert_single_select("SELECT id, name FROM vehicle")
    context.apply_continuation(tree, plan)
    assert "status <> 'ready'" in tree.sql() and "score >= 20" in tree.sql()
    assert trace["planner"] == "ai-query-v1" and trace["source"]["turnId"] == "T001"
    assert plan["delta"]["unresolvedNumeric"] == []


def test_explicit_new_aggregation_does_not_claim_to_inherit_old_filters():
    plan, _ = ai_plan(ai_context(mode="new", sourceTurnId=None, shapeChanged=True))
    tree = assert_single_select('SELECT COUNT(*) AS "车辆数" FROM vehicle')
    assert context.apply_continuation(tree, plan) == []
    assert tree.args.get("where") is None


UTC_DAY = "CAST(DATE_TRUNC('day', occurred_at AT TIME ZONE 'UTC') AS DATE)"
SHANGHAI_DAY = "CAST(DATE_TRUNC('day', occurred_at AT TIME ZONE 'Asia/Shanghai') AS DATE)"


@pytest.mark.parametrize("old,new", [
    (f'SELECT {UTC_DAY} AS day, COUNT(*) AS total FROM vehicle GROUP BY {UTC_DAY}',
     f'SELECT {SHANGHAI_DAY} AS day, COUNT(*) AS total FROM vehicle GROUP BY {SHANGHAI_DAY}'),
    ("SELECT DATE_TRUNC('day', occurred_at) FROM vehicle GROUP BY DATE_TRUNC('day', occurred_at)",
     "SELECT DATE_TRUNC('month', occurred_at) FROM vehicle GROUP BY DATE_TRUNC('month', occurred_at)"),
    ("SELECT SUM(score) FROM vehicle", "SELECT AVG(score) FROM vehicle"),
    ("SELECT COUNT(*) FROM vehicle", "SELECT COUNT(score) FROM vehicle"),
    ("SELECT COUNT(status) FROM vehicle", "SELECT COUNT(DISTINCT status) FROM vehicle"),
    ("SELECT score FROM vehicle", "SELECT score + 1 FROM vehicle"),
    ("SELECT id, name FROM vehicle", "SELECT id FROM vehicle"),
    ("SELECT status, COUNT(*) FROM vehicle GROUP BY status", "SELECT name, COUNT(*) FROM vehicle GROUP BY name"),
    ("SELECT COUNT(*) FROM vehicle GROUP BY status", "SELECT COUNT(*) FROM vehicle GROUP BY name"),
    ("SELECT status, COUNT(*) FROM vehicle GROUP BY status HAVING COUNT(*) > 2",
     "SELECT status, COUNT(*) FROM vehicle GROUP BY status HAVING COUNT(*) > 3"),
    ("SELECT DISTINCT status FROM vehicle", "SELECT status FROM vehicle"),
    ("SELECT SUM(score) OVER (PARTITION BY status) FROM vehicle",
     "SELECT SUM(score) OVER (PARTITION BY name) FROM vehicle"),
    ("SELECT SUM(score) OVER w FROM vehicle WINDOW w AS (PARTITION BY status)",
     "SELECT SUM(score) OVER w FROM vehicle WINDOW w AS (PARTITION BY name)"),
    ("SELECT id FROM vehicle OFFSET 1", "SELECT id FROM vehicle OFFSET 2"),
])
def test_continue_rejects_undeclared_calculation_shape_changes_before_restoring_old_shape(old, new):
    plan, _ = ai_plan(ai_context(), old)
    tree = assert_single_select(new)
    shape = context._calculation_shape(tree)
    with pytest.raises(AppError, match="SQL计算形状与shapeChanged=false") as exc:
        context.apply_continuation(tree, plan)
    assert exc.value.code == "QA_CONTEXT_INVALID" and exc.value.status_code == 422
    assert context._calculation_shape(tree) == shape


def test_declared_timezone_bucket_change_survives_and_keeps_unmodified_filters():
    old = f'SELECT {UTC_DAY} AS day, COUNT(*) AS total FROM vehicle WHERE score >= 20 GROUP BY {UTC_DAY}'
    new = f'SELECT {SHANGHAI_DAY} AS day, COUNT(*) AS total FROM vehicle GROUP BY {SHANGHAI_DAY}'
    plan, _ = ai_plan(ai_context(shapeChanged=True, group=["vehicle.occurred_at"]), old)
    tree = assert_single_select(new)
    context.apply_continuation(tree, plan)
    actual = tree.sql(dialect="postgres")
    assert "Asia/Shanghai" in actual and "'UTC'" not in actual
    assert "score >= 20" in actual
    assert "日期分桶时区" in context.QUERY_CONTEXT_GUIDE and "物理group字段和输出列名未变" in context.QUERY_CONTEXT_GUIDE


def test_pure_display_and_table_alias_changes_do_not_report_a_calculation_change():
    old = 'SELECT a.status AS "原类别", SUM(a.score) AS "原总分" FROM vehicle a WHERE a.id > 0 GROUP BY a.status'
    new = 'SELECT b.status AS "新类别", SUM(b.score) AS "新总分" FROM vehicle b GROUP BY b.status'
    plan, _ = ai_plan(ai_context(), old)
    tree = assert_single_select(new)
    context.apply_continuation(tree, plan)
    assert [item.alias for item in tree.expressions] == ["新类别", "新总分"]
    assert "b.id > 0" in tree.sql(dialect="postgres")


def test_pure_output_alias_sort_remains_valid_when_computation_is_unchanged():
    old = 'SELECT COUNT(*) AS "原数量" FROM vehicle'
    new = 'SELECT COUNT(*) AS "新数量" FROM vehicle'
    plan, _ = ai_plan(ai_context(orderChanged=True, order=[{"output": "新数量", "desc": True}]), old, query_sql=new)
    tree = assert_single_select(new)
    context.apply_continuation(tree, plan)
    assert tree.args["order"].expressions[0].this.name == "新数量"


def test_replaced_field_contract_includes_its_final_range_and_exclusions():
    sql = "SELECT id, name FROM vehicle WHERE status='ready' AND score>=20 AND score<=80 AND score<>50"
    plan, _ = ai_plan(ai_context(replace=["vehicle.score"], values=[
        {"field": "vehicle.score", "op": "gte", "value": 30},
        {"field": "vehicle.score", "op": "lte", "value": 80},
        {"field": "vehicle.score", "op": "ne", "value": 50}]), sql)
    tree = assert_single_select("SELECT id, name FROM vehicle")
    context.apply_continuation(tree, plan)
    actual = tree.sql()
    assert "score >= 30" in actual and "score <= 80" in actual and "score <> 50" in actual
    assert "status = 'ready'" in actual and "score >= 20" not in actual
    guide = context.QUERY_CONTEXT_GUIDE
    assert "本轮最终全部约束" in guide and "区间上下界、排除项" in guide
    assert all(fragment in guide for fragment in ('"op":"gte","value":30', '"op":"lte","value":80', '"op":"ne","value":50'))


def test_ai_declared_filter_and_later_sort_are_authoritative_not_background_value_hits():
    plan, _ = ai_plan(ai_context(replace=["vehicle.status"], values=[{"field": "vehicle.status", "op": "eq", "value": "ready"}],
        orderChanged=True, order=[{"field": "vehicle.name", "desc": True}]))
    tree = assert_single_select("SELECT id, name FROM vehicle")
    context.apply_continuation(tree, plan)
    assert "status = 'ready'" in tree.sql() and "standby" not in tree.sql()
    assert "name DESC" in tree.sql() and "score >= 20" in tree.sql()


@pytest.mark.parametrize("mode", ["new", "continue"])
@pytest.mark.parametrize("descending,nulls_first", [(False, False), (False, True), (True, False), (True, True)])
def test_structured_sort_null_placement_survives_delta_sql_save_and_next_turn(mode, descending, nulls_first):
    ordering = {"field": "vehicle.score", "desc": descending, "nullsFirst": nulls_first}
    plan, trace = ai_plan(ai_context(mode=mode, sourceTurnId="T001" if mode == "continue" else None,
        orderChanged=True, order=[ordering]))
    assert plan["delta"]["order"] == [ordering]
    assert trace["delta"]["order"] == [ordering]
    tree = assert_single_select("SELECT id, name FROM vehicle ORDER BY score DESC NULLS FIRST")
    context.apply_continuation(tree, plan)
    ordered = tree.args["order"].expressions[0]
    assert ordered.args["desc"] is descending and ordered.args["nulls_first"] is nulls_first
    saved_sql = tree.sql(dialect="postgres")
    assert context.saved_constraints(saved_sql)["shape"]["order"] == tree.args["order"].sql(dialect="postgres")
    continued, _ = ai_plan(ai_context(), saved_sql)
    next_tree = assert_single_select("SELECT id, name FROM vehicle ORDER BY id")
    context.apply_continuation(next_tree, continued)
    inherited = next_tree.args["order"].expressions[0]
    assert inherited.args["desc"] is descending and inherited.args["nulls_first"] is nulls_first


@pytest.mark.parametrize("mode", ["new", "continue"])
def test_sort_without_null_declaration_keeps_generated_sql_same_field_and_direction(mode):
    plan, _ = ai_plan(ai_context(mode=mode, sourceTurnId="T001" if mode == "continue" else None,
        shapeChanged=True, orderChanged=True, order=[{"field": "vehicle.score", "desc": True}]))
    tree = assert_single_select('SELECT v.score AS "分数" FROM vehicle v ORDER BY "分数" DESC NULLS LAST')
    context.apply_continuation(tree, plan)
    ordered = tree.args["order"].expressions[0]
    assert ordered.this.name == "score" and ordered.this.table == "v"
    assert ordered.args["desc"] is True and ordered.args["nulls_first"] is False


@pytest.mark.parametrize("descending,sql_order", [(False, ""), (True, ""), (True, " ORDER BY score ASC NULLS FIRST"),
                                                 (True, " ORDER BY name DESC NULLS LAST")])
def test_sort_without_matching_sql_null_position_uses_postgres_default(descending, sql_order):
    plan, _ = ai_plan(ai_context(orderChanged=True, order=[{"field": "vehicle.score", "desc": descending}]))
    tree = assert_single_select("SELECT id, name FROM vehicle" + sql_order)
    context.apply_continuation(tree, plan)
    assert tree.args["order"].expressions[0].args["nulls_first"] is descending


@pytest.mark.parametrize("mode", ["new", "continue"])
@pytest.mark.parametrize("output_order", ['"文档数"', 'COUNT(*)'])
def test_aggregate_output_and_group_sort_keep_requested_priority_nulls_and_next_turn(mode, output_order):
    sql = ('SELECT status AS "类别", COUNT(*) AS "文档数" FROM vehicle GROUP BY status '
           f'ORDER BY {output_order} DESC NULLS LAST, "类别" DESC NULLS FIRST')
    requested = [{"output": "文档数", "desc": True},
                 {"field": "vehicle.status", "desc": True, "nullsFirst": False}]
    plan, trace = ai_plan(ai_context(mode=mode, sourceTurnId="T001" if mode == "continue" else None,
        shapeChanged=True, group=["vehicle.status"], orderChanged=True, order=requested), sql, query_sql=sql)
    assert plan["delta"]["order"] == trace["delta"]["order"] == requested
    tree = assert_single_select(sql)
    context.apply_continuation(tree, plan)
    first, second = tree.args["order"].expressions
    assert first.this.name == "文档数" and first.this.args["this"].args["quoted"] is True
    assert second.this.name == "status" and second.this.table == "vehicle"
    assert first.args["desc"] is second.args["desc"] is True
    assert first.args["nulls_first"] is second.args["nulls_first"] is False
    saved_sql = tree.sql(dialect="postgres")
    assert '"文档数" DESC NULLS LAST' in context.saved_constraints(saved_sql)["shape"]["order"]
    continued, _ = ai_plan(ai_context(), saved_sql)
    next_tree = assert_single_select('SELECT status AS "类别", COUNT(*) AS "文档数" FROM vehicle GROUP BY status')
    context.apply_continuation(next_tree, continued)
    inherited = next_tree.args["order"].expressions
    assert isinstance(inherited[0].this, context.exp.Count) and inherited[1].this.name == "status"
    assert all(item.args["desc"] is True and item.args["nulls_first"] is False for item in inherited)


@pytest.mark.parametrize("output,nulls_first", [("文档数", False), ("类别", True)])
def test_output_sort_explicit_null_position_overrides_sql(output, nulls_first):
    sql = 'SELECT status AS "类别", COUNT(*) AS "文档数" FROM vehicle GROUP BY status'
    plan, _ = ai_plan(ai_context(mode="new", sourceTurnId=None, shapeChanged=True, orderChanged=True,
        order=[{"output": output, "desc": True, "nullsFirst": nulls_first}]), query_sql=sql)
    tree = assert_single_select(sql)
    context.apply_continuation(tree, plan)
    assert tree.args["order"].expressions[0].this.name == output
    assert tree.args["order"].expressions[0].args["nulls_first"] is nulls_first


def test_output_sort_preserves_unquoted_projection_alias_case_folding():
    sql = 'SELECT COUNT(*) AS TOTAL FROM vehicle'
    plan, _ = ai_plan(ai_context(mode="new", sourceTurnId=None, orderChanged=True,
        order=[{"output": "TOTAL", "desc": True}]), query_sql=sql)
    tree = assert_single_select(sql)
    context.apply_continuation(tree, plan)
    assert tree.args["order"].expressions[0].this.args["this"].args.get("quoted") is False


@pytest.mark.parametrize("ordering,sql", [
    ([{"output": "missing", "desc": True}], 'SELECT COUNT(*) AS total FROM vehicle'),
    ([{"output": "COUNT(*)", "desc": True}], 'SELECT COUNT(*) AS total FROM vehicle'),
    ([{"output": "total", "field": "vehicle.score", "desc": True}], 'SELECT COUNT(*) AS total FROM vehicle'),
    ([{"output": "total", "desc": True}], 'SELECT COUNT(*) AS total, SUM(score) AS total FROM vehicle'),
    ([{"output": "total", "desc": True}], 'SELECT COUNT(*) AS total, SUM(score) AS TOTAL FROM vehicle'),
    ([{"output": "total", "desc": True}], None),
    ([{"output": "total", "desc": True}, {"output": "total", "desc": False}], 'SELECT COUNT(*) AS total FROM vehicle'),
])
def test_output_sort_requires_one_real_current_projection_alias(ordering, sql):
    with pytest.raises(AppError):
        ai_plan(ai_context(mode="new", sourceTurnId=None, orderChanged=True, order=ordering), query_sql=sql)


def test_output_sort_cannot_reference_projection_removed_by_inherited_shape():
    sql = 'SELECT COUNT(*) AS total FROM vehicle'
    plan, _ = ai_plan(ai_context(orderChanged=True, order=[{"output": "total", "desc": True}]), query_sql=sql)
    with pytest.raises(AppError, match="shapeChanged=false"):
        context.apply_continuation(assert_single_select(sql), plan)


def test_structured_clear_sort_and_limit_are_distinct_from_keep():
    plan, _ = ai_plan(ai_context(orderChanged=True, limitChanged=True), BASE_SQL + " LIMIT 2")
    tree = assert_single_select("SELECT id, name FROM vehicle ORDER BY id LIMIT 1")
    context.apply_continuation(tree, plan)
    assert tree.args.get("order") is None and tree.args.get("limit") is None
    assert [item.name for item in tree.expressions] == ["id", "name"]
    assert "score >= 20" in tree.sql() and "status = 'ready'" in tree.sql()


@pytest.mark.parametrize("clause", ["LIMIT 1", "FETCH FIRST 1 ROW ONLY", "FETCH NEXT 1 ROWS ONLY", "FETCH FIRST ROW ONLY"])
def test_constraints_read_limit_and_fetch_counts_without_dropping_top_one(clause):
    state = context.constraints("SELECT id FROM vehicle ORDER BY score DESC " + clause)
    assert state["shape"]["limit"] == "1"


@pytest.mark.parametrize("mode", ["new", "continue"])
def test_top_one_after_filtered_aggregate_clears_requested_filters_and_keeps_current_shape(mode):
    previous = ("SELECT COUNT(*), SUM(score) FROM vehicle WHERE status = 'ready' "
                "AND occurred_at >= '2026-01-01' FETCH FIRST 2 ROWS ONLY")
    plan, _ = ai_plan(ai_context(mode=mode, sourceTurnId="T001" if mode == "continue" else None,
        remove=["vehicle.status", "vehicle.occurred_at"], shapeChanged=True,
        orderChanged=True, order=[{"field": "vehicle.score", "desc": True}],
        limitChanged=True, limit=1), previous)
    tree = assert_single_select("SELECT id, name, score FROM vehicle WHERE status = 'ready' "
        "AND occurred_at >= '2026-01-01' ORDER BY score DESC FETCH FIRST 1 ROW ONLY")
    context.apply_continuation(tree, plan)
    assert tree.args.get("where") is None
    assert [item.name for item in tree.expressions] == ["id", "name", "score"]
    assert tree.args["order"].expressions[0].this.name == "score"
    assert tree.args["order"].expressions[0].args["desc"] is True
    assert int(tree.args["limit"].expression.this) == 1


@pytest.mark.parametrize("limit_changed,expected", [(False, "2"), (True, None)])
def test_fetch_limit_is_preserved_or_removed_only_as_declared(limit_changed, expected):
    plan, _ = ai_plan(ai_context(limitChanged=limit_changed), BASE_SQL + " FETCH FIRST 2 ROWS ONLY")
    tree = assert_single_select("SELECT id, name FROM vehicle FETCH FIRST 1 ROW ONLY")
    context.apply_continuation(tree, plan)
    assert context.constraints(tree.sql(dialect="postgres"))["shape"]["limit"] == expected
    assert "score >= 20" in tree.sql() and "status = 'ready'" in tree.sql()


@pytest.mark.parametrize("value", [
    ai_context(sourceTurnId="OTHER"), ai_context(mode="new", sourceTurnId="T001"),
    ai_context(replace=["score"], values=[{"field": "score", "op": "gt", "value": 30}]),
    ai_context(replace=["vehicle.score"], remove=["vehicle.score"], values=[{"field": "vehicle.score", "op": "gt", "value": 30}]),
    ai_context(replace=["vehicle.score"], values=[{"field": "vehicle.score", "op": "gt", "value": True}]),
    ai_context(replace=["vehicle.score"], values=[{"field": "vehicle.score", "op": "gt", "value": "30"}]),
    ai_context(replace=["vehicle.status"], values=[{"field": "vehicle.status", "op": "regex", "value": "ready"}]),
    ai_context(replace=["vehicle.status"], values=[{"field": "vehicle.status", "op": "gt", "value": "ready"}]),
    ai_context(replace=["vehicle.score"], values=[{"field": "vehicle.score", "op": "gte", "value": 20}, {"field": "vehicle.score", "op": "gte", "value": 30}]),
    ai_context(replace=["vehicle.score"], values=[{"field": "vehicle.score", "op": "eq", "value": 30}, {"field": "vehicle.score", "op": "eq", "value": 30}]),
    ai_context(limitChanged=True, limit=True), ai_context(orderChanged="true"),
    ai_context(orderChanged=True, order=[{"field": "vehicle.score", "desc": "false"}]),
    ai_context(orderChanged=True, order=[{"field": "vehicle.score", "desc": True, "nullsFirst": "false"}]),
    ai_context(orderChanged=True, order=[{"field": "vehicle.score", "desc": True, "nullsFirst": None}]),
    ai_context(orderChanged=True, order=[{"field": "vehicle.score", "desc": True, "unknown": False}]),
    ai_context(group=["vehicle.status"]),
    ai_context(replace=["vehicle.occurred_at"], time={"field": "vehicle.occurred_at", "start": "2026-02-01", "end": "2026-01-01"}),
    ai_context(replace=["vehicle.status"], time={"field": "vehicle.status", "start": "2026-01-01", "end": "2026-02-01"}),
])
def test_ai_context_rejects_unknown_fields_types_and_conflicts(value):
    with pytest.raises(AppError):
        ai_plan(value)


@pytest.mark.parametrize("field,comparisons,expected", [
    ("vehicle.score", [("gte", 50), ("lte", 45), ("ne", 40)], ["score >= 50", "score <= 45", "score <> 40"]),
    ("vehicle.score", [("gt", 30), ("lt", 20)], ["score > 30", "score < 20"]),
    ("vehicle.status", [("eq", "ready"), ("ne", "ready")], ["status = 'ready'", "status <> 'ready'"]),
    ("vehicle.score", [("eq", 10), ("gt", 20)], ["score = 10", "score > 20"]),
    ("vehicle.score", [("eq", 20), ("eq", 30), ("ne", 20)], ["score IN (20, 30)", "score <> 20"]),
    ("vehicle.occurred_at", [("gte", "2026-03-01T00:00:00+08:00"), ("lt", "2026-01-01T00:00:00+08:00")],
     ["2026-03-01T00:00:00+08:00", "2026-01-01T00:00:00+08:00"]),
])
def test_typed_and_filters_preserve_empty_sets_and_in_exclusion_intersections(field, comparisons, expected):
    values = [{"field": field, "op": op, "value": value} for op, value in comparisons]
    plan, _ = ai_plan(ai_context(replace=[field], values=values))
    assert plan["delta"]["values"] == values
    tree = assert_single_select("SELECT id, name FROM vehicle")
    context.apply_continuation(tree, plan)
    actual = tree.sql()
    assert all(fragment in actual for fragment in expected)
    assert "用户明确接受空结果后" in context.QUERY_CONTEXT_GUIDE
    assert "time时间窗本身仍必须start早于end" in context.QUERY_CONTEXT_GUIDE


@pytest.mark.parametrize("mode", ["new", "continue"])
@pytest.mark.parametrize("predicate,comparisons", [
    ("score < 20 OR score > 42", [("lt", 20), ("gt", 42)]),
    ("score IN (10, 40) AND score <> 10", [("ne", 10)]),
    ("score IN (10, 40)", [("eq", 40)]),
    ("score <> 10 AND score <> 40", [("ne", 10)]),
    ("score >= 20", [("gte", 30)]),
    ("COALESCE(score, 0) < 20", [("lt", 20)]),
    ("score IN (10, NULL)", [("eq", 10), ("eq", None)]),
    ("NOT(score = 10 AND score = 40)", [("ne", 10)]),
    ("NOT(((score = 10 AND score = 40)))", [("ne", 10)]),
    ("NOT(score IS NULL AND score = 10)", [("ne", 10)]),
    ("NOT(score IS NULL AND score IS NOT NULL)", [("ne", None)]),
    ("NOT(score > 50 AND score < 45)", [("lte", 50)]),
    ("NOT(score = 10 OR score = 40)", [("ne", 10), ("ne", 40)]),
    ("NOT(NOT(score = 10 AND score = 40))", [("ne", 10)]),
])
def test_generated_sql_cannot_be_silently_narrowed_or_widened_by_incomplete_values(mode, predicate, comparisons):
    # The old IN must not exempt a generated IN from the consistency check.
    previous = "SELECT id, name FROM vehicle WHERE score IN (10, 40)"
    values = [{"field": "vehicle.score", "op": op, "value": value} for op, value in comparisons]
    plan, _ = ai_plan(ai_context(mode=mode, sourceTurnId="T001" if mode == "continue" else None,
        replace=["vehicle.score"], values=values), previous)
    tree = assert_single_select("SELECT id, name FROM vehicle WHERE " + predicate)
    before = tree.sql(dialect="postgres")
    with pytest.raises(AppError, match="SQL筛选与完整values不一致") as exc:
        context.apply_continuation(tree, plan)
    assert exc.value.code == "QA_CONTEXT_INVALID" and exc.value.status_code == 422
    assert tree.sql(dialect="postgres") == before


@pytest.mark.parametrize("mode", ["new", "continue"])
@pytest.mark.parametrize("predicate,field,comparisons", [
    ("score IN (40, 10) AND score <> 10", "score", [("eq", 10), ("eq", 40), ("ne", 10)]),
    ("(score = 10 OR score = 40) AND score <> 10", "score", [("eq", 10), ("eq", 40), ("ne", 10)]),
    ("score != 10 AND (40 = score OR 10 = score)", "score", [("ne", 10), ("eq", 40), ("eq", 10)]),
    ("score BETWEEN 10 AND 40 AND score <> 20", "score", [("gte", 10), ("lte", 40), ("ne", 20)]),
    ("score > 50 AND score < 45", "score", [("lt", 45), ("gt", 50)]),
    ("score = 10 AND score <> 10", "score", [("eq", 10), ("ne", 10)]),
    ("score IN (10, 40) AND score NOT IN (20, 30)", "score", [("eq", 10), ("eq", 40), ("ne", 30), ("ne", 20)]),
    ("score = 20.0", "score", [("eq", 20)]),
    ("NOT(score = 10)", "score", [("ne", 10)]),
    ("NOT((score IN (40, 10)))", "score", [("ne", 10), ("ne", 40)]),
    ("NOT(score <= 20)", "score", [("gt", 20)]),
    ("NOT(NOT(score = 10))", "score", [("eq", 10)]),
    ("'ready' = status", "status", [("eq", "ready")]),
    ("status IS NULL", "status", [("eq", None)]),
    ("status IS NOT NULL", "status", [("ne", None)]),
    ("NOT(status IS NULL)", "status", [("ne", None)]),
    ("NOT(status IS NOT NULL)", "status", [("eq", None)]),
    ("status = 'ready' OR status IS NULL", "status", [("eq", "ready"), ("eq", None)]),
    ("status IS NOT NULL AND status NOT IN ('ready')", "status", [("ne", None), ("ne", "ready")]),
])
def test_values_preserve_supported_sql_boolean_and_null_semantics(mode, predicate, field, comparisons):
    canonical = "vehicle." + field
    values = [{"field": canonical, "op": op, "value": value} for op, value in comparisons]
    plan, _ = ai_plan(ai_context(mode=mode, sourceTurnId="T001" if mode == "continue" else None,
        replace=[canonical], values=values))
    tree = assert_single_select("SELECT id, name FROM vehicle WHERE " + predicate)
    original = context._predicate_values(context._canonical(tree.args["where"].this, context._aliases(tree)))
    context.apply_continuation(tree, plan)
    final = context._predicate_values(context._canonical(tree.args["where"].this, context._aliases(tree)))
    assert original is not None and final is not None
    assert {key: value for key, value in final.items() if key[0] == canonical} == original


@pytest.mark.parametrize("predicate", ["", "score >= 30", "score >= 30 AND score <> 50"])
def test_complete_values_can_fill_sql_omissions_without_dropping_existing_constraints(predicate):
    plan, _ = ai_plan(ai_context(replace=["vehicle.score"], values=[
        {"field": "vehicle.score", "op": "gte", "value": 30},
        {"field": "vehicle.score", "op": "lte", "value": 80},
        {"field": "vehicle.score", "op": "ne", "value": 50},
    ]))
    tree = assert_single_select("SELECT id, name FROM vehicle" + (" WHERE " + predicate if predicate else ""))
    context.apply_continuation(tree, plan)
    actual = tree.sql(dialect="postgres")
    assert "score >= 30" in actual and "score <= 80" in actual and "score <> 50" in actual
    assert "status = 'ready'" in actual


def test_ai_context_rejects_missing_or_extra_keys_and_non_finite_numbers():
    for value in ({"mode": "continue"}, ai_context(extra="guess")):
        with pytest.raises(AppError):
            ai_plan(value)
    with pytest.raises(AppError):
        context.model_context(None, ai_context(mode="new", sourceTurnId=None, replace=["vehicle.score"],
            values=[{"field": "vehicle.score", "op": "eq", "value": float("inf")}]),
            fields=[{"fieldId": "vehicle.score", "table": "vehicle", "column": "score", "type": "number"}],
            time_columns=(), now=datetime.fromisoformat("2026-11-06T12:00:00+08:00"))


def test_first_ai_query_validates_and_applies_declared_values_without_history():
    fields = [{"fieldId": "vehicle.status", "table": "vehicle", "column": "status", "type": "string"}]
    plan, trace = context.model_context(None, ai_context(mode="new", sourceTurnId=None,
        replace=["vehicle.status"], values=[{"field": "vehicle.status", "op": "eq", "value": "ready"}]),
        fields=fields, time_columns=(), now=datetime.fromisoformat("2026-11-06T12:00:00+08:00"))
    tree = assert_single_select("SELECT id FROM vehicle")
    context.apply_continuation(tree, plan)
    assert "status = 'ready'" in tree.sql() and "standby" not in tree.sql()
    assert trace["planner"] == "ai-query-v1" and trace["source"] is None


def test_declared_null_and_time_window_use_ast_semantics_and_preserve_other_filters():
    plan, _ = ai_plan(ai_context(replace=["vehicle.status"], values=[{"field": "vehicle.status", "op": "eq", "value": None}]))
    tree = assert_single_select("SELECT id, name FROM vehicle")
    context.apply_continuation(tree, plan)
    assert "status IS NULL" in tree.sql() and "score >= 20" in tree.sql()
    plan, _ = ai_plan(ai_context(replace=["vehicle.occurred_at"],
        time={"field": "vehicle.occurred_at", "start": "2025-01-01", "end": "2026-01-01"}))
    tree = assert_single_select("SELECT id, name FROM vehicle")
    context.apply_continuation(tree, plan)
    assert "2025-01-01" in tree.sql() and "2026-01-01" in tree.sql() and "score >= 20" in tree.sql()


def clarification(scope, source=None, card_hash=None):
    return {"term": "参数值", "question": "这个参数需要字符串，请给出新名称", "options": ["保留原值", "换成其他字符串"],
            "context": {"scope": scope, "sourceTurnId": source, "sourceCardHash": card_hash}}


def test_ai_action_clarification_keeps_the_same_trusted_draft_for_the_later_correction():
    from app.modules.qa import action_context, chain, intent

    catalog = [{"id": "set_name", "name": "调整名称", "version": "v1", "targetKind": "Device",
                "params": [{"api": "target_name", "name": "目标名称", "type": "字符串", "required": True}]}]
    proposal = {"type": "set_name", "typeVersion": "v1", "name": "调整名称", "objKind": "Device",
                "objId": "2", "objLabel": "fixture-device-2", "params": {"target_name": "old_name"}}
    snapshot = intent.action_snapshot(proposal, {"passed": True, "checked": 1})
    fields = {"kind": "answer", "status": "done", "is_seed": False, "session_id": 3, "ontology_id": 8,
              "release_id": 7, "answered_ver": "v7", "sql_text": None}
    boundary = context.session_context(8, 4, None, None)
    source = SimpleNamespace(**fields, code="S1-T001", snapshot=snapshot,
        sem_plan={"conversation": boundary, "runtime": "r1"})
    conversation = SimpleNamespace(id=3, owner_id=4, ontology_id=8, scope=None, caliber=None, turns=[source])
    release = SimpleNamespace(id=7, ver="v7", ontology_id=8)
    previous = action_context.previous_action(conversation, release, 8, 4, runtime="r1")
    wire = {"clarify": clarification("action", previous["sourceTurnId"], previous["sourceCardHash"])}
    kind, value = chain.parse_intent(json.dumps(wire, ensure_ascii=False))
    assert kind == "clarify" and value["context"] == wire["clarify"]["context"]
    body, scope, trace = context.model_clarification(value, previous_action=previous)
    answer = chain.clarify_snapshot(body)
    answer["answer"]["clarify"]["context"] = scope
    conversation.turns.append(SimpleNamespace(**fields, code="S1-T002", snapshot=answer,
        sem_plan={"conversation": boundary, "runtime": "r1", "actionContext": trace}))
    restored = action_context.previous_action(conversation, release, 8, 4, runtime="r1")
    corrected, error = action_context.revision_plan({"sourceTurnId": restored["sourceTurnId"],
        "sourceCardHash": restored["sourceCardHash"], "changes": {"target_name": "ai_intent_corrected"}}, restored, catalog)
    assert error is None and corrected["objId"] == "2"
    assert corrected["params"] == {"target_name": "ai_intent_corrected"}
    assert restored["sourceCardHash"] == action_context.card_hash(snapshot["answer"]["action"])
    assert snapshot["answer"]["action"]["params"] == {"target_name": "old_name"}


@pytest.mark.parametrize("value", [
    clarification("action", "Q-1", "H-1"), clarification("action", "A-1", "wrong"),
    clarification("query", "A-1"), clarification("query", "Q-1", "H-1"),
    clarification("none", "Q-1"), clarification("none", None, "H-1"),
    {**clarification("action", "A-1", "H-1"), "extra": "guess"},
    {**clarification("none"), "context": {"scope": "none"}},
])
def test_clarification_cannot_mix_query_and_action_sources_or_invent_one(value):
    with pytest.raises(AppError):
        context.model_clarification(value, previous_query={"source": {"turnId": "Q-1"}},
            previous_action={"sourceTurnId": "A-1", "sourceCardHash": "H-1"})


def test_query_and_independent_clarification_preserve_only_the_declared_source():
    query = {"source": {"turnId": "Q-1", "releaseId": 7}}
    _, scope, bound = context.model_clarification(clarification("query", "Q-1"), previous_query=query)
    assert scope == "query" and bound == query["source"]
    for value in (clarification("none"), clarification("query")):
        _, _, bound = context.model_clarification(value, previous_query=query)
        assert bound is None


def test_ordinary_filter_and_projection_followups_keep_the_proven_query_context():
    for question in (
        "只看ready状态，其他不变。", "仅保留ready状态", "只显示编号和名称", "按得分降序，其余要求保持不变。",
    ):
        assert context.is_follow_up(question)
    previous = {"sql": BASE_SQL, "question": "上一查询", "source": {"turnId": "T001"}}
    continued, trace = context.continuation(previous, "只看ready状态，其他不变。", objects=OBJECTS,
        fields=FIELDS, time_columns=set(), value_hits=[SimpleNamespace(
            col=SimpleNamespace(table="vehicle", column="status"), phrase="ready", value="ready")],
        actions=[], now=datetime.fromisoformat("2026-11-06T03:00:00+08:00"))
    assert trace["decision"] == "continued"
    assert not continued["delta"]["shapeChanged"]
    tree = assert_single_select("SELECT id FROM vehicle WHERE status='ready'")
    context.apply_continuation(tree, continued)
    assert [item.name for item in tree.expressions] == ["id", "name"]
    assert "score >= 20" in tree.sql(dialect="postgres")
    assert "ORDER BY score DESC" in tree.sql(dialect="postgres")


@pytest.mark.parametrize("question", [
    "改成得分大于5或编号大于2，其他不变。",
    "改成得分大于5 OR 编号大于2，其他不变。",
    "只看ready状态或者得分大于5，其他不变。",
    "只看状态不是ready或不是standby，其他不变。",
])
def test_disjunctive_filter_edits_cannot_silently_become_conjunctions(question):
    hits = [SimpleNamespace(col=SimpleNamespace(table="vehicle", column="status"),
                            phrase=value, value=value) for value in ("ready", "standby") if value in question]
    with pytest.raises(AppError) as exc:
        context.continuation(
            {"sql": BASE_SQL, "question": "baseline"}, question, objects=OBJECTS,
            fields=FIELDS, time_columns=(), value_hits=hits,
            now=datetime.fromisoformat("2026-11-06T03:00:00+08:00"),
        )
    assert exc.value.code == "QA_CONTEXT_AMBIGUOUS"


def test_conjunctive_filter_edits_keep_their_explicit_values():
    normalized, _ = context.continuation(
        {"sql": BASE_SQL, "question": "baseline"}, "改成得分大于5且编号大于2，其他不变。",
        objects=OBJECTS, fields=FIELDS, time_columns=(),
        now=datetime.fromisoformat("2026-11-06T03:00:00+08:00"),
    )
    tree = assert_single_select("SELECT id, name FROM vehicle")
    context.apply_continuation(tree, normalized)
    sql = tree.sql(dialect="postgres")
    assert "score > 5" in sql and "id > 2" in sql and "status = 'ready'" in sql
    assert "score >= 20" not in sql


def test_same_field_positive_choices_still_form_an_in_filter():
    normalized, _ = context.continuation(
        {"sql": BASE_SQL, "question": "baseline"}, "只看ready或standby，其他条件不变。",
        objects=OBJECTS, fields=FIELDS, time_columns=(), value_hits=[SimpleNamespace(
            col=SimpleNamespace(table="vehicle", column="status"), phrase=value, value=value)
            for value in ("ready", "standby")],
        now=datetime.fromisoformat("2026-11-06T03:00:00+08:00"),
    )
    tree = assert_single_select("SELECT id, name FROM vehicle")
    context.apply_continuation(tree, normalized)
    sql = tree.sql(dialect="postgres")
    assert "status IN ('ready', 'standby')" in sql and "score >= 20" in sql


def test_query_scoped_values_replace_latest_in_filter_despite_an_unqueried_view():
    from app.modules.qa import value_index as vi

    index = vi.build([
        vi.Col(table, "status", values=["ready", "standby"])
        for table in ("vehicle", "vehicle_view")
    ], [])
    sql = BASE_SQL
    for question, expected in [
        ("只看ready或standby，其他不变。", "status IN ('ready', 'standby')"),
        ("只看ready状态，其他不变。", "status = 'ready'"),
        ("状态不是ready，其他不变。", "status <> 'ready'"),
    ]:
        resolved = index.resolve(question)
        assert resolved.hits and resolved.unique() == []
        normalized, _ = context.continuation(
            {"sql": sql, "question": "baseline"}, question, objects=OBJECTS,
            fields=FIELDS, time_columns=(), value_hits=[*resolved.hits, *resolved.hits],
            now=datetime.fromisoformat("2026-11-06T03:00:00+08:00"),
        )
        tree = assert_single_select(sql)
        context.apply_continuation(tree, normalized)
        sql = tree.sql(dialect="postgres")
        assert expected in sql and "score >= 20" in sql
        assert "vehicle_view" not in sql


@pytest.mark.parametrize("other_table,other_column,sql", [
    ("vehicle", "other_status", BASE_SQL),
    ("store", "status", "SELECT v.id FROM vehicle v JOIN store s ON v.id=s.id WHERE v.status='ready'"),
])
def test_same_phrase_within_the_proven_objects_remains_ambiguous(other_table, other_column, sql):
    from app.modules.qa import value_index as vi

    index = vi.build([
        vi.Col("vehicle", "status", values=["ready"]),
        vi.Col(other_table, other_column, values=["ready"]),
    ], [])
    with pytest.raises(AppError) as exc:
        context.continuation(
            {"sql": sql, "question": "baseline"}, "只看ready状态，其他不变。", objects=OBJECTS,
            fields=FIELDS, time_columns=(), value_hits=index.resolve("ready").hits,
            now=datetime.fromisoformat("2026-11-06T03:00:00+08:00"),
        )
    assert exc.value.code == "QA_CONTEXT_AMBIGUOUS"


def test_query_scoped_path_hit_cannot_become_a_whole_column_equality():
    from app.modules.qa import value_index as vi

    with pytest.raises(AppError) as exc:
        context.continuation(
            {"sql": BASE_SQL, "question": "baseline"}, "只看ready，其他不变。", objects=OBJECTS,
            fields=FIELDS, time_columns=(), value_hits=[vi.Hit(
                "ready", vi.Col("vehicle", "status"), "ready", seg=1)],
            now=datetime.fromisoformat("2026-11-06T03:00:00+08:00"),
        )
    assert exc.value.code == "QA_CONTEXT_AMBIGUOUS"


@pytest.mark.parametrize("question", [
    "不要状态ready，其他条件不变。", "不要状态是ready的，其他不变。",
    "取消状态ready筛选，其他不变。", "不要得分大于20，其他条件不变。",
])
@pytest.mark.parametrize("hit_table", [None, "vehicle", "other_vehicle"])
def test_cancellation_with_a_specific_condition_does_not_clear_the_whole_filter(question, hit_table):
    with pytest.raises(AppError) as exc:
        context.continuation(
            {"sql": BASE_SQL, "question": "baseline"}, question,
            objects=OBJECTS, fields=FIELDS, time_columns=(), value_hits=[SimpleNamespace(
                col=SimpleNamespace(table=hit_table, column="status"), phrase="ready", value="ready")]
                if hit_table and "ready" in question else [],
            now=datetime.fromisoformat("2026-11-06T03:00:00+08:00"),
        )
    assert exc.value.code == "QA_CONTEXT_AMBIGUOUS"


@pytest.mark.parametrize("question,column", [
    ("不要状态，其他不变。", "status"), ("取消状态的筛选条件，其他不变。", "status"),
    ("状态筛选不限制", "status"), ("不限制得分，其他不变。", "score"),
])
def test_plain_field_cancellation_still_removes_only_that_field(question, column):
    normalized, _ = context.continuation(
        {"sql": BASE_SQL, "question": "baseline"}, question, objects=OBJECTS,
        fields=FIELDS, time_columns=(), value_hits=(),
        now=datetime.fromisoformat("2026-11-06T03:00:00+08:00"),
    )
    assert normalized["delta"]["remove"] == [f"vehicle.{column}"]
    tree = assert_single_select(BASE_SQL)
    context.apply_continuation(tree, normalized)
    actual = {item.name for item in tree.args["where"].find_all(context.exp.Column)}
    assert column not in actual and actual == ({"status", "score"} - {column})


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_context_evaluation_case(case):
    sql = case.get("previous", BASE_SQL)
    if case.get("previousTime"):
        sql = sql.replace(
            " ORDER BY", " AND occurred_at >= '2026-11-01' AND occurred_at < '2026-11-05' ORDER BY"
        )
    previous = {
        "sql": sql,
        "question": "上一查询",
        "source": {"turnId": "T001", "releaseId": 1},
        "time": {"provenance": {"sourceTurnId": "T001", "anchor": "2026-11-05T10:00:00+08:00"}},
    }
    hits = [
        SimpleNamespace(
            col=SimpleNamespace(table="vehicle", column=hit["column"]),
            phrase=hit["phrase"],
            value=hit["value"],
        )
        for hit in case.get("hits", [])
    ]
    expected = case["expect"]

    def execute():
        normalized, trace = context.continuation(
            previous,
            case["question"],
            objects=OBJECTS,
            fields=FIELDS,
            time_columns={"occurred_at"},
            value_hits=hits,
            actions=[{"id": "fix_score", "name": "评分修正"}],
            now=datetime.fromisoformat("2026-11-05T12:00:00+08:00"),
        )
        if expected.get("decision"):
            assert normalized is None and trace["decision"] == expected["decision"]
            return
        assert normalized is not None
        tree = assert_single_select(case["generated"])
        context.apply_continuation(tree, normalized)
        actual = tree.sql(dialect="postgres")
        for fragment in expected.get("keep", []):
            assert fragment in actual
        for fragment in expected.get("drop", []):
            assert fragment not in actual
        for name in expected.get("absentColumns", []):
            assert name not in {c.name for c in tree.args["where"].find_all(context.exp.Column)}
        if "limit" in expected:
            assert int(tree.args["limit"].expression.this) == expected["limit"]
        if "projection" in expected:
            assert [e.name for e in tree.expressions] == expected["projection"]
        if "order" in expected:
            assert [c.name for c in tree.args["order"].find_all(context.exp.Column)] == expected["order"]
        if "group" in expected:
            assert [c.name for c in tree.args["group"].find_all(context.exp.Column)] == expected["group"]
        if "timeProvenance" in expected:
            assert trace["time"]["sourceTurnId"] == expected["timeProvenance"]

    if expected.get("error"):
        with pytest.raises(AppError) as exc:
            execute()
        assert exc.value.code == expected["error"]
    else:
        execute()


def test_clock_is_frozen_in_executed_select_and_later_provenance_is_bounded():
    tree = assert_single_select(
        "SELECT id FROM vehicle WHERE occurred_at >= CURRENT_DATE - INTERVAL '7 days'"
    )
    context.freeze_clock(tree, datetime.fromisoformat("2026-11-05T12:00:00+08:00"))
    assert "CURRENT_DATE" not in tree.sql() and "2026-11-05" in tree.sql()


def test_scope8_s0008_live_failure_sequence_preserves_latest_filters_and_limit():
    """The real UI returned id=3/score=45 on the last request; SQL here is a synthetic reproduction."""
    from sqlglot.executor import execute as execute_sql

    release = SimpleNamespace(id=1, ver="v1", ontology_id=8)
    conversation = SimpleNamespace(id=3, owner_id=4, ontology_id=8, scope=None, caliber=None, turns=[])
    sql = (
        "SELECT id, name, status, score FROM vehicle "
        "WHERE score > 20 AND status = 'ready' ORDER BY score DESC"
    )
    data = [
        {"id": 1, "name": "fixture-1", "status": "ready", "score": 10},
        {"id": 2, "name": "fixture-2", "status": "ready", "score": 40},
        {"id": 3, "name": "fixture-3", "status": "standby", "score": 45},
    ]
    requests = [
        ("只看前1个", "SELECT id FROM vehicle WHERE score > 20 AND status = 'ready' LIMIT 1", 2),
        ("不限制状态，其他条件保持不变。", "SELECT id FROM vehicle WHERE score > 20 LIMIT 1", 3),
        (
            "改成评分小于30，其他条件不变。",
            "SELECT id FROM vehicle WHERE score > 20 AND score < 30 LIMIT 1",
            1,
        ),
    ]
    previous_question = (
        "列出评分大于20的合成设备的编号、名称、状态和评分，只要状态是ready的，按评分从高到低排序，不限时间。"
    )
    for seq, (question, generated, expected_id) in enumerate(requests, 1):
        conversation.turns.append(
            SimpleNamespace(
                code=f"T{seq:03d}",
                kind="answer",
                status="done",
                is_seed=False,
                session_id=3,
                ontology_id=8,
                release_id=1,
                answered_ver="v1",
                sql_text=sql,
                question=previous_question,
                sem_plan={
                    "conversation": context.session_context(8, 4, None, None),
                    "execution": {
                        "kind": "guarded-sql-v1",
                        "sql": sql,
                        "releaseId": 1,
                        "releaseVer": "v1",
                        "scope": None,
                    },
                },
            )
        )
        previous = context.previous_query(conversation, release, 8, 4)
        assert previous["source"]["turnId"] == f"T{seq:03d}"
        normalized, trace = context.continuation(
            previous,
            question,
            objects=OBJECTS,
            fields=FIELDS,
            time_columns=(),
            now=datetime.fromisoformat("2026-11-05T12:00:00+08:00"),
        )
        tree = assert_single_select(generated)
        context.apply_continuation(tree, normalized)
        assert trace["source"]["turnId"] == f"T{seq:03d}"
        assert [row["id"] for row in execute_sql(tree, tables={"vehicle": data}).to_pylist()] == [expected_id]
        assert int(tree.args["limit"].expression.this) == 1
        sql, previous_question = tree.sql(dialect="postgres"), question


def test_property_aliases_prefer_longer_labels_and_ambiguous_same_names_fail():
    previous = {
        "sql": "SELECT id, score AS 评分, risk AS 风险评分 FROM vehicle WHERE score > 20 AND risk > 1",
        "question": "baseline",
    }
    fields = [*FIELDS, {"table": "vehicle", "column": "risk", "words": ["Risk", "风险评分"]}]
    normalized, _ = context.continuation(
        previous,
        "改成风险评分小于30，其他条件不变。",
        objects=OBJECTS,
        fields=fields,
        time_columns=(),
        now=datetime.fromisoformat("2026-11-05T12:00:00+08:00"),
    )
    assert normalized["delta"]["replace"] == ["vehicle.risk"]
    assert context.retained_enum_codes(normalized) == set()
    tree = assert_single_select("SELECT id FROM vehicle WHERE risk < 30")
    context.apply_continuation(tree, normalized)
    assert "score > 20" in tree.sql() and "risk < 30" in tree.sql()
    previous["sql"] = "SELECT id, score AS 评分, risk AS 评分 FROM vehicle WHERE score > 20 AND risk > 1"
    with pytest.raises(AppError) as exc:
        context.continuation(
            previous,
            "改成评分小于30，其他条件不变。",
            objects=OBJECTS,
            fields=fields,
            time_columns=(),
            now=datetime.fromisoformat("2026-11-05T12:00:00+08:00"),
        )
    assert exc.value.code == "QA_CONTEXT_AMBIGUOUS"


def test_unique_threshold_cancellation_and_multiple_threshold_ambiguity():
    previous = {"sql": "SELECT id, score FROM vehicle WHERE score > 20", "question": "baseline"}
    normalized, _ = context.continuation(
        previous,
        "解除阈值，其他条件不变。",
        objects=OBJECTS,
        fields=FIELDS,
        time_columns=(),
        now=datetime.fromisoformat("2026-11-05T12:00:00+08:00"),
    )
    assert normalized["delta"]["remove"] == ["vehicle.score"]
    previous["sql"] = "SELECT id, score FROM vehicle WHERE score > 20 AND id > 1"
    with pytest.raises(AppError) as exc:
        context.continuation(
            previous,
            "解除阈值，其他条件不变。",
            objects=OBJECTS,
            fields=FIELDS,
            time_columns=(),
            now=datetime.fromisoformat("2026-11-05T12:00:00+08:00"),
        )
    assert exc.value.code == "QA_CONTEXT_AMBIGUOUS"


def test_explicit_sort_wins_and_display_change_retains_limit_and_previous_order():
    previous = {"sql": BASE_SQL + " LIMIT 2", "question": "baseline"}
    normalized, _ = context.continuation(
        previous, "按Score升序排序，其他条件不变", objects=OBJECTS, fields=FIELDS,
        time_columns=(), now=datetime.fromisoformat("2026-11-05T12:00:00+08:00"),
    )
    tree = assert_single_select("SELECT id FROM vehicle ORDER BY score DESC")
    context.apply_continuation(tree, normalized)
    assert tree.args["order"].expressions[0].args["desc"] is False
    assert int(tree.args["limit"].expression.this) == 2
    previous["sql"] = tree.sql(dialect="postgres")
    normalized, _ = context.continuation(
        previous, "再看名称", objects=OBJECTS, fields=FIELDS,
        time_columns=(), now=datetime.fromisoformat("2026-11-05T12:00:00+08:00"),
    )
    tree = assert_single_select("SELECT name FROM vehicle")
    context.apply_continuation(tree, normalized)
    assert tree.args["order"].expressions[0].args["desc"] is False
    assert int(tree.args["limit"].expression.this) == 2


def test_group_filters_survive_top_request_and_join_contract_cannot_change():
    previous = {"sql": "SELECT status, COUNT(*) AS total FROM vehicle GROUP BY status HAVING COUNT(*) > 2 ORDER BY total DESC", "question": "baseline"}
    normalized, _ = context.continuation(
        previous, "只要前5", objects=OBJECTS, fields=FIELDS,
        time_columns=(), now=datetime.fromisoformat("2026-11-05T12:00:00+08:00"),
    )
    tree = assert_single_select("SELECT id FROM vehicle LIMIT 5")
    context.apply_continuation(tree, normalized)
    assert "COUNT(*) > 2" in tree.args["having"].sql()
    assert "COUNT(*) DESC" in tree.args["order"].sql()
    normalized["sql"] = "SELECT v.id FROM vehicle v JOIN store s ON v.id = s.id"
    normalized["constraints"] = context.constraints(normalized["sql"])
    with pytest.raises(AppError) as exc:
        context.apply_continuation(assert_single_select("SELECT v.id FROM vehicle v JOIN store s ON v.name = s.name"), normalized)
    assert exc.value.code == "QA_CONTEXT_AMBIGUOUS"
    previous = {"sql": "SELECT DISTINCT status FROM vehicle", "question": "baseline"}
    normalized, _ = context.continuation(
        previous, "只要前5", objects=OBJECTS, fields=FIELDS,
        time_columns=(), now=datetime.fromisoformat("2026-11-05T12:00:00+08:00"),
    )
    tree = assert_single_select("SELECT status FROM vehicle LIMIT 5")
    context.apply_continuation(tree, normalized)
    assert tree.args["distinct"] is not None


@pytest.mark.parametrize("question", [
    "只看ready或standby，其他不变。", "只要ready", "仅看ready", "仅要ready", "只取前5", "仅前5",
    "只保留ready", "只显示编号", "仅展示编号", "只输出名称", "仅返回名称",
    "按状态分组", "按状态汇总", "按得分升序排序", "移除状态筛选", "不要状态", "不限状态",
    "得分调整为大于5，其他不变", "状态切换为standby，其他不变",
])
def test_explicit_edit_replaces_a_source_bound_failed_question(question):
    pending = {"question": "不要状态ready，其他不变。", "sourceTurnId": "T001", "options": ["Score"]}
    assert context.clarification_question(question, pending) == question


@pytest.mark.parametrize("question", ["去年呢", "今年呢", "上月呢", "Score", "只看ready"])
def test_time_supplement_and_displayed_choice_still_resume_the_pending_question(question):
    pending = {"question": "按得分筛选的车辆", "sourceTurnId": "T001", "options": ["Score", "只看ready"]}
    assert context.clarification_question(question, pending) == pending["question"] + "；本轮补充：" + question
    del pending["sourceTurnId"]
    assert context.clarification_question("只看ready或standby", pending).startswith(pending["question"])


def test_saved_clarification_restores_exact_source_and_rejects_runtime_changes():
    release = SimpleNamespace(id=1, ver="v1", ontology_id=8)
    boundary = context.session_context(8, 4, None, None)
    fields = dict(status="done", is_seed=False, session_id=3, ontology_id=8, release_id=1, answered_ver="v1")
    source = SimpleNamespace(**fields, code="T001", kind="answer", question="列出车辆", sql_text=BASE_SQL,
        sem_plan={"runtime": "a", "conversation": boundary, "execution": {
            "kind": "guarded-sql-v1", "sql": BASE_SQL, "releaseId": 1, "releaseVer": "v1", "scope": None}})
    pending = {"kind": "query-clarification-v1", "question": "改成得分小于30，其他条件不变", "options": ["Score"], "sourceTurnId": "T001"}
    clarification = SimpleNamespace(**fields, code="T002", kind="answer", question=pending["question"], sql_text=None,
        snapshot={"answer": {"card": "clarify"}}, sem_plan={"runtime": "a", "conversation": boundary, "pending": pending})
    conversation = SimpleNamespace(id=3, owner_id=4, ontology_id=8, scope=None, caliber=None, turns=[source, clarification])
    restored = context.pending_clarification(conversation, release, 8, 4, runtime="a")
    assert context.clarification_question("Score", restored).startswith(pending["question"])
    assert context.clarification_question("开始新的问题", restored) == "开始新的问题"
    assert context.clarification_question("列出门店", restored) == "列出门店"
    assert context.previous_query(conversation, release, 8, 4, runtime="a")["source"]["turnId"] == "T001"
    assert context.previous_query(conversation, release, 8, 4, runtime="b") is None
    pending["question"] = "不要状态ready，其他不变。"
    question = "只看ready或standby，其他不变。"
    effective = context.clarification_question(question, restored)
    assert effective == question
    normalized, _ = context.continuation(
        context.previous_query(conversation, release, 8, 4, runtime="a"), effective,
        objects=OBJECTS, fields=FIELDS, time_columns=(), value_hits=[SimpleNamespace(
            col=SimpleNamespace(table="vehicle", column="status"), phrase=value, value=value)
            for value in ("ready", "standby")],
        now=datetime.fromisoformat("2026-11-06T03:00:00+08:00"),
    )
    tree = assert_single_select(BASE_SQL)
    context.apply_continuation(tree, normalized)
    assert "status IN ('ready', 'standby')" in tree.sql() and "score >= 20" in tree.sql()
    clarification.snapshot = {"answer": {"card": "action"}}
    assert context.previous_query(conversation, release, 8, 4, runtime="a") is None


@pytest.mark.parametrize("changed", ["owner", "ontology", "release", "scope", "caliber", "proof", "action"])
def test_context_isolation(changed):
    release = SimpleNamespace(id=1, ver="v1", ontology_id=2)
    turn = SimpleNamespace(
        code="T001",
        kind="answer",
        status="done",
        is_seed=False,
        session_id=3,
        ontology_id=2,
        release_id=1,
        answered_ver="v1",
        sql_text=BASE_SQL,
        question="上一查询",
        sem_plan={
            "execution": {
                "kind": "guarded-sql-v1",
                "sql": BASE_SQL,
                "releaseId": 1,
                "releaseVer": "v1",
                "scope": None,
            },
            "conversation": context.session_context(2, 4, None, None),
        },
    )
    conversation = SimpleNamespace(id=3, owner_id=4, ontology_id=2, scope=None, caliber=None, turns=[turn])
    if changed == "owner":
        conversation.owner_id = 5
    elif changed == "ontology":
        conversation.ontology_id = 7
    elif changed == "release":
        release.id = 9
    elif changed in ("scope", "caliber"):
        setattr(conversation, changed, "new")
    elif changed == "proof":
        turn.sem_plan["execution"]["sql"] = "SELECT id FROM store"
    else:
        conversation.turns.append(SimpleNamespace(kind="answer", sql_text=None))
    assert context.previous_query(conversation, release, 2, 4) is None


def proven_conversation():
    release = SimpleNamespace(id=7, ver="v7", ontology_id=8)
    boundary = context.session_context(8, 4, None, None)
    source = SimpleNamespace(code="T001", kind="answer", status="done", is_seed=False, session_id=3,
        ontology_id=8, release_id=7, answered_ver="v7", question="列出车辆编号和名称", sql_text=BASE_SQL,
        snapshot={"answer": {"card": "table"}}, sem_plan={"conversation": boundary, "runtime": "r1",
            "execution": {"kind": "guarded-sql-v1", "sql": BASE_SQL, "releaseId": 7,
                          "releaseVer": "v7", "scope": None}})
    conversation = SimpleNamespace(id=3, owner_id=4, ontology_id=8, scope=None, caliber=None, turns=[source])
    return conversation, release, source


def test_proven_query_crosses_chat_definition_and_its_own_clarification():
    from copy import deepcopy

    conversation, release, source = proven_conversation()
    for answer in ({"card": "text", "text": "不客气"},
                   {"card": "table", "definition": {"ids": ["object:Vehicle"]}}):
        turn = deepcopy(source)
        turn.code, turn.question, turn.sql_text, turn.snapshot = "neutral", "解释一下", None, {"answer": answer}
        conversation.turns.append(turn)
    assert context.previous_query(conversation, release, 8, 4, runtime="r1")["source"]["turnId"] == "T001"
    pending = {"kind": "query-clarification-v1", "question": "取消门槛", "sourceTurnId": "T001", "options": []}
    clarification = deepcopy(turn)
    clarification.code, clarification.question = "T004", "取消门槛"
    clarification.snapshot = {"answer": {"card": "clarify"}}
    clarification.sem_plan["pending"] = pending
    conversation.turns.append(clarification)
    conversation.turns.append(turn)
    assert context.pending_clarification(conversation, release, 8, 4, runtime="r1") == pending
    assert context.previous_query(conversation, release, 8, 4, runtime="r1")["source"]["turnId"] == "T001"


@pytest.mark.parametrize("barrier", ["action", "rule", "unproven", "reset", "runtime", "system", "pending-task"])
def test_query_history_stops_at_business_tasks_and_trust_boundaries(barrier):
    from copy import deepcopy

    conversation, release, source = proven_conversation()
    turn = deepcopy(source)
    turn.code, turn.question, turn.sql_text = "T002", "我们换个话题" if barrier == "reset" else "下一问", None
    turn.snapshot = {"answer": {"card": barrier if barrier in ("action", "rule") else "text"}}
    if barrier == "unproven":
        turn.sql_text = "SELECT id FROM store"
        turn.sem_plan.pop("execution")
    elif barrier == "runtime":
        turn.sem_plan["runtime"] = "changed"
    elif barrier == "system":
        turn.kind = "system"
    elif barrier == "reset":
        turn.sem_plan["contextReset"] = True
    elif barrier == "pending-task":
        turn.snapshot = {"answer": {"card": "action"}}
    conversation.turns.append(turn)
    if barrier == "pending-task":
        clarification = deepcopy(turn)
        clarification.code = "T003"
        clarification.snapshot = {"answer": {"card": "clarify"}}
        clarification.sem_plan["pending"] = {"kind": "query-clarification-v1", "question": "继续",
                                              "sourceTurnId": "T001"}
        conversation.turns.append(clarification)
    assert context.previous_query(conversation, release, 8, 4, runtime="r1") is None


@pytest.mark.parametrize("question", ["只看名称", "只要名称", "仅保留名称", "只输出名称", "仅返回名称"])
def test_projection_followups_keep_the_requested_columns(question):
    normalized, trace = context.continuation({"sql": BASE_SQL, "question": "baseline"}, question,
        objects=OBJECTS, fields=FIELDS, time_columns=(), now=datetime.fromisoformat("2026-11-06T12:00:00+08:00"))
    assert trace["decision"] == "continued" and normalized["delta"]["shapeChanged"]
    tree = assert_single_select("SELECT name FROM vehicle")
    context.apply_continuation(tree, normalized)
    assert [item.name for item in tree.expressions] == ["name"]
    assert "score >= 20" in tree.sql() and "status = 'ready'" in tree.sql()


@pytest.mark.parametrize("question", ["那一共有多少个？", "还有多少条？", "这批有几个？", "那么数量呢？", "有几件？"])
def test_ordinary_count_followups_change_aggregation_and_keep_filters(question):
    assert context.is_follow_up(question)
    normalized, trace = context.continuation({"sql": BASE_SQL, "question": "baseline"}, question,
        objects=OBJECTS, fields=FIELDS, time_columns=(), now=datetime.fromisoformat("2026-11-06T12:00:00+08:00"))
    assert trace["decision"] == "continued" and normalized["delta"]["shapeChanged"]
    tree = assert_single_select("SELECT COUNT(*) FROM vehicle")
    context.apply_continuation(tree, normalized)
    assert tree.find(context.exp.Count) is not None
    assert "score >= 20" in tree.sql() and "status = 'ready'" in tree.sql()


def test_natural_filter_correction_is_not_treated_as_an_action_request():
    normalized, trace = context.continuation({"sql": BASE_SQL, "question": "baseline"}, "把得分改为大于30",
        objects=OBJECTS, fields=FIELDS, time_columns=(), now=datetime.fromisoformat("2026-11-06T12:00:00+08:00"))
    assert trace["decision"] == "continued" and not normalized["delta"]["shapeChanged"]
    tree = assert_single_select("SELECT name FROM vehicle WHERE score > 30")
    context.apply_continuation(tree, normalized)
    assert [item.name for item in tree.expressions] == ["id", "name"]
    assert "score > 30" in tree.sql() and "status = 'ready'" in tree.sql()


def test_conversational_time_prefix_keeps_an_explicit_validated_year_window():
    assert context.is_follow_up("那去年呢？")
    normalized, _ = context.continuation({"sql": BASE_SQL, "question": "baseline"}, "那去年呢？",
        objects=OBJECTS, fields=FIELDS, time_columns={"occurred_at"},
        now=datetime.fromisoformat("2026-11-06T12:00:00+08:00"))
    assert normalized["delta"]["time"] == {
        "field": "vehicle.occurred_at", "start": "2025-01-01", "end": "2026-01-01"}


def test_count_replaces_a_source_bound_failed_edit_instead_of_repeating_it():
    pending = {"question": "取消门槛", "sourceTurnId": "T001", "options": []}
    assert context.clarification_question("那一共有多少个？", pending) == "那一共有多少个？"


@pytest.mark.parametrize("question", ["第二个呢？", "第2行评分是多少？", "它呢？", "这个呢？"])
def test_row_references_require_an_explicit_identity_instead_of_guessing_old_rows(question):
    with pytest.raises(AppError) as error:
        context.continuation({"sql": BASE_SQL, "question": "baseline"}, question,
            objects=OBJECTS, fields=FIELDS, time_columns=(), now=datetime.fromisoformat("2026-11-06T12:00:00+08:00"))
    assert error.value.code == "QA_CONTEXT_AMBIGUOUS"


@pytest.mark.parametrize("question", ["它呢？", "第二个概念是什么？", "第二季度呢？", "第2个月呢？"])
def test_row_reference_guard_does_not_intercept_chat_or_calendar_and_definition_questions(question):
    normalized, trace = context.continuation(None, question,
        objects=OBJECTS, fields=FIELDS, time_columns=(), now=datetime.fromisoformat("2026-11-06T12:00:00+08:00"))
    assert normalized is None and trace["decision"] == "new-question"
    if question != "它呢？":
        normalized, trace = context.continuation({"sql": BASE_SQL, "question": "baseline"}, question,
            objects=OBJECTS, fields=FIELDS, time_columns=(), now=datetime.fromisoformat("2026-11-06T12:00:00+08:00"))
        assert normalized is None and trace["decision"] == "new-question"


async def test_unbound_runtime_fingerprint_skips_sql_filters_and_keeps_principal_isolation(monkeypatch):
    """Unexecuted regression: ordinary chat in an unbound ontology must reach its fallback."""
    from app.common import sql_guard
    from app.modules.governance import policy
    from app.modules.qa import page_execution

    async def definition(_session):
        return {"resources": []}

    async def forbidden_sql_fingerprint(*_args):
        raise AssertionError("unbound memory must not invoke SQL row filtering")

    monkeypatch.setattr(sql_guard, "governed_tables", lambda *_args: {})
    monkeypatch.setattr(policy, "load_definition", definition)
    monkeypatch.setattr(page_execution, "fingerprint", forbidden_sql_fingerprint)
    session = SimpleNamespace(info={})
    user = SimpleNamespace(id="U1", ontology_id=9, func={"qa-workbench": "manage"}, roles=("owner",),
        attrs={"region": "east"}, api_scopes=("meta:read",), action_allowlist=())
    baseline = await context.runtime_fingerprint(session, user)
    assert len(baseline) == 64 and "east" not in baseline
    user.api_scopes = ("objects:read",)
    assert await context.runtime_fingerprint(session, user) != baseline
    user.api_scopes = ("meta:read",)
    user.action_allowlist = None
    assert await context.runtime_fingerprint(session, user) != baseline
    user.action_allowlist = ()
    session.info["data_purpose"] = "operations"
    assert await context.runtime_fingerprint(session, user) != baseline

    monkeypatch.setattr(sql_guard, "governed_tables", lambda *_args: {"bound": object()})
    with pytest.raises(AssertionError, match="unbound memory"):
        await context.runtime_fingerprint(session, user)
