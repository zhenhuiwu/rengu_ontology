"""Contributor scopes preserve the evaluated operand roles and period coordinates."""

from datetime import date
from decimal import Decimal

from sqlglot import parse_one

from app.modules.qa.metric_query import public_metric_rows
from app.modules.static import metric_program
from app.modules.static.metric_drill import compiled_predicates, measure_roles, programs, row_key
from app.modules.static.metric_trial import parse_formula


def test_relation_ratio_preserves_each_measure_role():
    tree = parse_formula("eligible / total * 100")
    assert measure_roles(tree.expressions[0], "value") == {
        ("eligible", "numerator"), ("total", "denominator"),
    }


def test_rounded_count_ratio_remains_numeric_after_binding():
    from sqlalchemy import Numeric, literal

    from app.modules.static.metric_relation import ResultFormula

    resolver = ResultFormula({"m1": literal(1), "m2": literal(5)})
    result = resolver.expression(parse_formula("ROUND((m1 / m2), 2)").expressions[0])
    assert isinstance(resolver.numeric(result).type, Numeric)


def test_compiler_injected_window_retains_exact_predicates():
    tree = parse_one("SELECT COUNT(amount) FROM source WHERE source.day >= '2026-11-01' AND source.amount > -0.001")
    assert compiled_predicates(tree.args["where"]) == [
        {"column": "day", "op": "gte", "value": "2026-11-01"},
        {"column": "amount", "op": "gt", "value": "-0.001"},
    ]


def test_decimal_group_keeps_exact_value_and_ignores_scale_spelling():
    row = {"date": "当前", "dimensions": {"amount": Decimal("123456789.0000000001")}}
    public = public_metric_rows([row])[0]
    assert public["dimensions"]["amount"] == "123456789.0000000001"
    assert row_key(public, {"amount": "decimal"}) == row_key(row, {"amount": "decimal"})
    public["dimensions"]["amount"] += "0"
    assert row_key(public, {"amount": "decimal"}) == row_key(row, {"amount": "decimal"})


async def test_program_comparison_keeps_current_and_prior_buckets():
    tree = parse_formula("YOY(METRIC('metric','v1'))")
    trace = {"values": {}, "children": {}, "period": "month", "start": date(2026, 11, 1)}

    async def load(reference, version, padding):
        trace["children"][(reference, version, padding)] = {"child": True}
        return {"rows": [{"date": "2025-11-01", "value": "10"}, {"date": "2026-11-01", "value": "15"}]}

    await metric_program.evaluate(tree, load, period="month", snapshot=False, start=trace["start"],
                                  end=trace["start"], trace=trace["values"])
    scoped = list(programs(trace, tree.expressions[0], {"2026-11-01"}, None, "{}"))
    assert [(dates, label) for _, dates, _, _, label in scoped] == [
        ({"2026-11-01"}, "当前期"), ({"2025-11-01"}, "对照期"),
    ]
