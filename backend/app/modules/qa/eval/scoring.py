"""Conservative assertions over executed metricQuery / simple SQL and action suggestion data.

Never inspect answer prose, chart labels or arbitrary text to prove a filter/time/parameter.
Complex SQL is unknown, not a fabricated semantic match. No runtime, DB or LLM access here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction
from math import isfinite
from typing import Any, Literal

import sqlglot
from pydantic import ValidationError
from sqlglot import exp

from app.modules.qa.eval.contracts import ExpectedPlan

UNKNOWN_PREFIX = "[不可判定] "


@dataclass
class Evaluation:
    status: Literal["pass", "fail", "unknown"]
    code: str
    message: str
    dimension: str = "filters"
    checks: list[dict[str, str]] = field(default_factory=list)

    @property
    def actual(self):
        return (UNKNOWN_PREFIX if self.status == "unknown" else "") + f"{self.code}: {self.message}"


def equal(a: Any, b: Any) -> bool:
    """JSON comparison: booleans never equal numbers; object keys are unordered, arrays ordered."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, int | float) and isinstance(b, int | float):
        return a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(equal(x, y) for x, y in zip(a, b, strict=True))
    return a == b


def _date(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError("date evidence must be text")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt.astimezone(UTC).isoformat() if dt.tzinfo else dt.isoformat()


def _op(value):
    return "!=" if value == "<>" else str(value).lower()


def _time_equal(actual, wanted):
    """A date-only bound denotes midnight, with the same timezone requirements as a time."""
    return _date(actual) == _date(wanted)


def _same(a, b):
    if a[0] != b[0] or _op(a[1]) != _op(b[1]):
        return False
    if _op(a[1]) in ("in", "not in"):
        return all(any(equal(x, y) for y in b[2]) for x in a[2]) and all(
            any(equal(x, y) for y in a[2]) for x in b[2]
        )
    return equal(a[2], b[2])


_MISSING = object()


def _literal(node):
    if isinstance(node, exp.Literal):
        if node.is_string:
            return node.this
        try:
            return (
                int(node.this) if "." not in node.this and "e" not in node.this.lower() else float(node.this)
            )
        except ValueError:
            return _MISSING
    if isinstance(node, exp.Boolean):
        return node.this
    if isinstance(node, exp.Null):
        return None
    if isinstance(node, exp.Neg):
        value = _literal(node.this)
        return -value if isinstance(value, int | float) and not isinstance(value, bool) else _MISSING
    return _MISSING


def _sql_predicates(sql):
    """Only a single, flat SELECT with literal AND predicates has complete evidence."""
    if not isinstance(sql, str) or not sql.strip():
        return None
    try:
        trees = sqlglot.parse(sql, read="postgres")
        if len(trees) != 1 or not isinstance(trees[0], exp.Select):
            return None
        tree = trees[0]
        if not tree.find(exp.Table) or any(
            tree.find(cls) is not None
            for cls in (
                exp.Subquery,
                exp.With,
                exp.Join,
                exp.Union,
                exp.Case,
                exp.Filter,
            )
        ):
            return None
        if tree.args.get("having") or tree.args.get("qualify"):
            return None
        predicates = []

        def walk(node, negated=False):
            if isinstance(node, exp.Paren):
                return walk(node.this, negated)
            if isinstance(node, exp.Not):
                return walk(node.this, not negated)
            if isinstance(node, exp.And) and not negated:
                return walk(node.this) and walk(node.expression)
            column = node.this
            if not isinstance(column, exp.Column):
                return False
            ref = f"{column.table}.{column.name}" if column.table else column.name
            if isinstance(node, exp.In) and not node.args.get("query"):
                values = [_literal(x) for x in node.expressions]
                if not values or any(x is _MISSING for x in values):
                    return False
                predicates.append((ref, "not in" if negated else "in", values))
                return True
            if isinstance(node, exp.Is) and isinstance(node.expression, exp.Null):
                predicates.append((ref, "is not null" if negated else "is null", None))
                return True
            operators = {exp.EQ: "=", exp.NEQ: "!=", exp.GT: ">", exp.GTE: ">=", exp.LT: "<", exp.LTE: "<="}
            op = operators.get(type(node))
            if not op:
                return False
            value = _literal(node.expression)
            if value is _MISSING or value is None:
                return False
            if negated:
                op = {"=": "!=", "!=": "=", ">": "<=", ">=": "<", "<": ">=", "<=": ">"}[op]
            predicates.append((ref, op, value))
            return True

        where = tree.args.get("where")
        if where is not None and not walk(where.this):
            return None
        return predicates
    except (sqlglot.errors.ParseError, AttributeError, ValueError):
        return None


def score_result(plan, snap):
    expected = plan.result
    if expected is None:
        return None
    table = (snap.get("answer") or {}).get("table") or snap.get("table") or {}
    rows = table.get("items", table.get("rows"))
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        return Evaluation("unknown", "RESULT_EVIDENCE_MISSING", "回答缺少已执行的类型化结果行", "result")
    limit = snap.get("_evaluationResultLimit")
    if ((snap.get("answer") or {}).get("truncated") or table.get("total", len(rows)) != len(rows)
            or (isinstance(limit, int) and len(rows) >= limit)):
        return Evaluation("unknown", "RESULT_TRUNCATED", "结果达到展示上限或已截断，无法证明完整集合", "result")
    columns = {c.get("key"): c for c in table.get("columns") or [] if isinstance(c, dict)}
    fields = set().union(*(row.keys() for row in expected.rows)) if expected.rows else set(columns)
    if any(fields != row.keys() for row in rows):
        return Evaluation("fail", "RESULT_COLUMN_MISMATCH", "结果缺少期望字段", "result")
    def cell_matches(actual, wanted):
        if isinstance(actual, int | float | Decimal) and not isinstance(actual, bool) and isinstance(wanted, int | float) and not isinstance(wanted, bool):
            if isinstance(actual, Decimal) and not actual.is_finite():
                return False
            if any(isinstance(value, float) and not isfinite(value) for value in (actual, wanted)):
                return False
            # Float coercion can collapse distinct 64-bit integers before tolerances are checked.
            wanted = Fraction(str(wanted)) if isinstance(actual, Decimal) else Fraction(wanted)
            actual = Fraction(actual)
            tolerance = max(Fraction(expected.absolute_tolerance), Fraction(expected.relative_tolerance) * max(abs(actual), abs(wanted)))
            return abs(actual - wanted) <= tolerance
        return equal(actual, wanted)
    def row_matches(actual, wanted):
        return all(key in actual and cell_matches(actual[key], value) for key, value in wanted.items())
    if len(rows) != len(expected.rows):
        return Evaluation("fail", "RESULT_COUNT_MISMATCH", "实际行数与期望不符", "result")
    matched = {}
    def assign(index, seen):
        # Overlapping tolerances need one-to-one matching, a greedy pairing can reject valid sets.
        for actual_index, row in enumerate(rows):
            if actual_index in seen or not row_matches(row, expected.rows[index]):
                continue
            seen.add(actual_index)
            if actual_index not in matched or assign(matched[actual_index], seen):
                matched[actual_index] = index
                return True
        return False
    agrees = (all(row_matches(actual, wanted) for actual, wanted in zip(rows, expected.rows, strict=True))
              if expected.mode == "ordered" else all(assign(index, set()) for index in range(len(expected.rows))))
    if not agrees:
        return Evaluation("fail", "RESULT_VALUE_MISMATCH", "类型化行、集合、顺序或聚合值与容差期望不符", "result")
    for left, right in zip(rows, rows[1:]):
        for order in expected.order:
            a, b = left.get(order.field), right.get(order.field)
            if equal(a, b):
                continue
            numeric = isinstance(a, int | float | Decimal) and not isinstance(a, bool) and isinstance(b, int | float | Decimal) and not isinstance(b, bool)
            if a is None or b is None or (type(a) is not type(b) and not numeric):
                return Evaluation("unknown", "SORT_VALUE_UNSUPPORTED", "排序值缺失或类型不可比较", "result")
            try:
                ordered = a < b if order.direction == "asc" else a > b
            except TypeError:
                return Evaluation("unknown", "SORT_VALUE_UNSUPPORTED", "排序值不可比较", "result")
            if not ordered:
                return Evaluation("fail", "SORT_MISMATCH", "实际结果排序与期望不符", "result")
            break
    return Evaluation("pass", "RESULT_MATCH", "类型化结果行、聚合值、容差和排序通过", "result")


def score(expect: dict, snap: dict, sql: Any) -> Evaluation:
    if expect.get("scenario"):
        return Evaluation("unknown", "MULTITURN_NOT_EXECUTED", "单轮评分不能证明多轮场景已执行")
    if expect.get("schemaVersion") != 2:
        return Evaluation(
            "unknown", "LEGACY_EXPECTATION", "旧题未声明结构化时间/过滤或完整动作目标与参数；请人工配置期望"
        )
    # Older presentation fields are retained in storage, but never counted as assertions.
    fields = {f.alias or name for name, f in ExpectedPlan.model_fields.items()}
    try:
        plan = ExpectedPlan.model_validate({k: v for k, v in expect.items() if k in fields})
    except ValidationError:
        return Evaluation("unknown", "INVALID_EXPECTATION", "结构化期望不完整或类型无效")
    if expect.get("sort") and not plan.result and not plan.expected_sql:
        return Evaluation("unknown", "SORT_NOT_SCORED", "旧排序期望仍存在，本评分器尚不能证明该语义")
    answer = snap.get("answer") or {}
    result = score_result(plan, snap)
    if result is not None and result.status != "pass":
        return result
    if plan.expected_sql:
        if not isinstance(sql, str) or not sql:
            return Evaluation("unknown", "SQL_EVIDENCE_MISSING", "缺少实际执行 SQL", "result")
        try:
            wanted_trees = sqlglot.parse(plan.expected_sql, read="postgres")
            actual_trees = sqlglot.parse(sql, read="postgres")
        except sqlglot.errors.ParseError:
            return Evaluation("unknown", "SQL_EXPECTATION_INVALID", "SQL 期望或证据无法解析", "result")
        if len(wanted_trees) != 1 or len(actual_trees) != 1:
            return Evaluation("unknown", "SQL_EXPECTATION_INVALID", "SQL 合同须为单条只读查询", "result")
        wanted, actual = wanted_trees[0], actual_trees[0]
        if not isinstance(wanted, exp.Select) or wanted != actual:
            return Evaluation("fail", "SQL_PLAN_MISMATCH", "实际执行 SQL 的结构、时间、过滤、排序或聚合与固定期望不符", "result")
        if result is None:
            return Evaluation("unknown", "RESULT_EXPECTATION_MISSING", "复杂 SQL 还须声明类型化结果期望", "result")
        return Evaluation("pass", "SQL_RESULT_MATCH", "实际执行 SQL 合同与类型化结果通过", "result")
    if plan.action:
        action = answer.get("action") or {}
        if not action:
            inspected = next(
                (
                    ev.get("result")
                    for ev in (answer.get("evidence") or [])
                    if isinstance(ev, dict) and ev.get("tool") == "inspect_action" and isinstance(ev.get("result"), dict)
                ),
                None,
            )
            if inspected is not None:
                action = {
                    "type": inspected.get("actionId") or inspected.get("id"),
                    "stage": {
                        "typeId": inspected.get("actionId") or inspected.get("id"),
                        "objKind": inspected.get("objectType"),
                        "objId": inspected.get("objectId"),
                    },
                    "params": inspected.get("params") if isinstance(inspected.get("params"), dict) else {},
                }
        if action.get("type") != plan.action:
            return Evaluation("fail", "ACTION_TYPE_MISMATCH", "建议卡的动作类型不符", "action")
        stage = action.get("stage")
        if not isinstance(stage, dict):
            return Evaluation("unknown", "ACTION_TARGET_UNAVAILABLE", "动作卡未提供可信 stage 目标", "action")
        target = plan.target.model_dump(by_alias=True)
        if not all(equal(stage.get(k), v) for k, v in target.items()):
            return Evaluation("fail", "ACTION_TARGET_MISMATCH", "动作目标类型或对象编号不符", "action")
        if not isinstance(action.get("params"), dict):
            return Evaluation("unknown", "ACTION_PARAMS_UNAVAILABLE", "动作卡未提供类型化参数", "action")
        if not equal(action["params"], plan.params):
            return Evaluation("fail", "ACTION_PARAMS_MISMATCH", "动作完整参数集合、值或类型不符", "action")
        if stage.get("typeId") != plan.action:
            return Evaluation("fail", "ACTION_STAGE_TYPE_MISMATCH", "提交合同的动作类型不符", "action")
        return Evaluation("pass", "ACTION_MATCH", "动作类型、目标与完整类型化参数一致", "action")
    query = answer.get("metricQuery")
    semantic = isinstance(query, dict)
    if semantic:
        if not plan.metric_api:
            return Evaluation(
                "unknown",
                "METRIC_IDENTITY_UNAVAILABLE",
                "期望未绑定能力目录指标 API，请重新保存期望",
                "metric",
            )
        names = [m.get("name") if isinstance(m, dict) else m for m in query.get("metrics") or []]
        if names != [plan.metric_api]:
            return Evaluation("fail", "METRIC_IDENTITY_MISMATCH", "执行指标 API 集合与期望不符", "metric")
        dimensions = query.get("dimensions") or []
        if len(dimensions) != len(plan.dims) or any(
            not any(
                isinstance(got, dict) and wanted in (got.get("name"), got.get("label")) for got in dimensions
            )
            for wanted in plan.dims
        ):
            return Evaluation("fail", "DIMENSION_MISMATCH", "指标计划维度集合不符", "dimensions")
        actual = [
            (f.get("dimension"), _op(f.get("op", "=")), f.get("value"))
            for f in query.get("filters") or []
            if isinstance(f, dict)
        ]
        time = query.get("time")
        actual_time = time if isinstance(time, dict) else {}
        if plan.time_range and plan.time_range.field:
            return Evaluation(
                "unknown",
                "TIME_FIELD_UNAVAILABLE",
                "指标计划回显未携带底层时间字段，无法核对指定字段",
                "time",
            )
    else:
        actual = _sql_predicates(sql)
        if actual is None:
            return Evaluation(
                "unknown",
                "SQL_EVIDENCE_UNSUPPORTED",
                "无结构化指标计划；SQL 仅支持单层 SELECT 的字面量 AND 比较",
            )
        if plan.time_range is None or not plan.time_range.field:
            return Evaluation(
                "unknown",
                "TIME_FIELD_UNDECLARED",
                "SQL 路径须声明精确时间字段，才能证明有界或不限时间",
                "time",
            )
        ref = plan.time_range.field

        # A qualified reference is exact; an unqualified one is safe in the supported single-table query.
        def matches(field):
            return field == ref or ("." not in ref and field.rsplit(".", 1)[-1] == ref)

        temporal = [p for p in actual if matches(p[0])]
        actual = [p for p in actual if not matches(p[0])]
        if any(p[1] not in (">=", "<") for p in temporal) or len({p[1] for p in temporal}) != len(temporal):
            return Evaluation(
                "unknown", "TIME_EXPRESSION_UNSUPPORTED", "时间仅支持精确 >= start 与 < end 边界", "time"
            )
        actual_time = {"start" if p[1] == ">=" else "end": p[2] for p in temporal}
    wanted_time = plan.time_range.model_dump() if plan.time_range else {}
    try:
        if any(not _time_equal(actual_time.get(k), wanted_time.get(k)) for k in ("start", "end")):
            return Evaluation("fail", "TIME_RANGE_MISMATCH", "实际时间上下界与期望不符（左闭右开）", "time")
    except (ValueError, TypeError):
        return Evaluation(
            "unknown", "TIME_VALUE_UNSUPPORTED", "实际时间边界不是可核对的 ISO 日期/时间", "time"
        )
    wanted = [(p.field, p.op, p.value) for p in plan.filters]
    # For a SQL column, permit its unqualified name only when the expectation was unqualified.
    if not semantic:
        refs = {p[0] for p in wanted}
        actual = [
            (r.rsplit(".", 1)[-1] if r.rsplit(".", 1)[-1] in refs else r, op, val) for r, op, val in actual
        ]
    if any(not any(_same(p, got) for got in actual) for p in wanted):
        return Evaluation("fail", "FILTER_MISMATCH", "缺少期望过滤，或否定/阈值/值类型不符")
    if plan.filter_mode == "exact" and any(not any(_same(p, got) for p in wanted) for got in actual):
        return Evaluation("fail", "EXTRA_FILTER", "出现未声明的额外过滤（包括未取消的状态条件）")
    if not semantic:
        return Evaluation(
            "unknown",
            "SQL_METRIC_IDENTITY_UNPROVEN",
            "SQL 时间/过滤断言通过，但列标题不能证明指标公式正确",
            "metric",
            checks=[{"dimension": "time", "status": "pass"}, {"dimension": "filters", "status": "pass"}],
        )
    return Evaluation(
        "pass",
        "QUERY_MATCH",
        "指标/维度及已声明的时间、过滤断言均通过",
        checks=[{"dimension": "time", "status": "pass"}, {"dimension": "filters", "status": "pass"}]
        + ([{"dimension": "result", "status": "pass"}] if result else []),
    )
