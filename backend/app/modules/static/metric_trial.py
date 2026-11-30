"""Execute only explicitly bound metric definitions; never infer missing business semantics."""

from copy import deepcopy
from datetime import datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Literal
from zoneinfo import ZoneInfo

import sqlglot
from pydantic import ConfigDict, Field, model_validator
from sqlalchemy import Date, DateTime, Integer, Numeric, String, case, cast, column, distinct, func, literal, or_, select, values
from sqlalchemy.dialects import postgresql
from sqlglot import exp

from app.common.auth import CurrentUser, check_func, resolve_user
from app.common.context import ViewContext
from app.common.ontology import require_ontology_id
from app.common.sql_guard import governed_tables, run_guarded
from app.core import clock
from app.core.config import get_settings
from app.core.errors import AppError, NotFound
from app.core.schema import ApiModel, display_time
from app.modules.static.models import ChangeRequest, CrItem, CRStatus, CrTarget, Metric, ObjectType
from app.modules.static.permissions import check_cr
from app.modules.static.schemas import ItemIn
from app.modules.static.trials import invalid, valid_context
from app.modules.static.metric_program import bounded


class MetricTrialIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    cr_id: str | None = Field(None, min_length=1, max_length=64)
    range: Literal["30d"] = "30d"
    days: int | None = Field(None, strict=True, ge=1, le=93)
    snapshot: bool = False

    @model_validator(mode="after")
    def valid(self):
        ItemIn.jsonb_text(self.model_dump())
        if self.snapshot and (self.days is not None or "range" in self.model_fields_set):
            raise ValueError("当前快照不能指定日期范围")
        return self


def unavailable(note: str, **details) -> AppError:
    return AppError(note, code="METRIC_TRIAL_UNAVAILABLE", status_code=422, details=details or None)


async def metric_definition(session, code: str, user: CurrentUser, ver=None, cr_id=None) -> dict:
    if not cr_id:
        from app.modules.static.metric_execution_contract import resolve_metric_revision

        return await resolve_metric_revision(session, user, code, release_ver=ver)
    if ver:
        raise unavailable("历史版本不能叠加当前变更单")
    row = await session.scalar(select(Metric).where(Metric.code == code))
    metric = ({"id": code, "name": row.display_name, "version": row.version, "formula": row.formula,
               "status": row.status.value, "def": deepcopy(row.def_rows or [])} if row else None)
    cr = await session.scalar(select(ChangeRequest).where(ChangeRequest.code == cr_id))
    if cr is None:
        raise NotFound("变更单不存在")
    await check_cr(session, cr, user)
    if cr.status == CRStatus.published:
        raise unavailable("已发布变更单不能叠加到当前试算")
    target = await session.scalar(
        select(CrTarget).where(
            CrTarget.cr_id == cr.id, CrTarget.target_kind == "metric", CrTarget.target_id == code
        )
    )
    if target is None:
        raise NotFound("变更单未登记该指标")
    if metric is None:
        if not target.is_new:
            raise NotFound("指标没有已发布基线，且目标未标记为新建")
        metric = {"id": code, "name": target.target_name or code, "def": []}
    rows = await session.scalars(
        select(CrItem)
        .where(
            CrItem.cr_id == cr.id,
            CrItem.target_kind == "metric",
            CrItem.target_id == code,
            CrItem.section == "def",
        )
        .order_by(CrItem.seq, CrItem.id)
    )
    from app.modules.static.metric_versions import EXEC_KEYS, with_exec

    for item in rows:
        if item.item_key in ("name", "formula", "version"):
            metric[item.item_key] = None if item.op == "delete" else item.after
        elif item.item_key in EXEC_KEYS:
            value = None if item.op == "delete" else item.after
            metric["def"] = with_exec(
                metric.get("def"),
                item.item_key,
                value if item.item_key in {"defaultRange", "relationPlan"} or isinstance(value, str) else None,
            )
    return metric


async def execution_bindings(session, objects, metric, *, historical=True):
    """Resolve explicit deployment bindings only; no connection is opened during compilation."""
    from app.modules.qa.explore_api import _bind
    from app.modules.qa.object_source import configured_bindings

    ontology_id = require_ontology_id(session)
    as_of = session.info.get("metric_read_as_of") if historical else None
    codes = {obj.code for obj in objects} if as_of is not None else {row["objectType"] for row in configured_bindings(ontology_id)}
    if not codes:
        return {}
    metadata = {r.get("k"): r.get("v") for r in metric.get("def", []) if isinstance(r, dict)}
    names = set()
    for value in (metric.get("formula"), metadata.get("时间字段"), metadata.get("默认过滤")):
        if not value:
            continue
        try:
            for node in parse_formula(value).find_all(exp.Column):
                names.add(node.name if isinstance(node.parent, exp.Count) and not node.table else node.table)
        except AppError:
            continue  # The compiler reports invalid definitions without contacting unrelated sources.
    result = {}
    for obj in objects:
        if obj.code in codes and any(name in names for name in (obj.code, obj.api_name, obj.display_name)):
            result[obj.code] = (await _bind(session, obj.code, as_of=as_of))[1] if obj.status.value == "已发布" else None
    return result


def metric_governed(obj, ontology_id, bindings, session=None):
    if obj.code in bindings:
        binding = bindings[obj.code]
        return SimpleNamespace(table=binding.base, object_type=obj.code, binding=binding) if binding else None
    return next(
        (g for g in governed_tables(ontology_id, session).values() if g.object_type == obj.code), None
    )


def metric_column(prop, gov):
    if gov is None:
        return None
    binding = getattr(gov, "binding", None)
    if binding is not None:
        return binding.cols.get(prop.api_name) if prop.api_name in binding.out else None
    from app.common.object_identity import property_binding
    column = property_binding(prop, gov)
    projection = getattr(gov, "projection", None)
    return gov.table.c[column] if column and not prop.transform and column in gov.table.c and (projection is None or column in projection) else None


class BoundFormula:
    """Small SQL-expression subset compiled to SQLAlchemy, with no user SQL execution."""

    def __init__(self, objects, ontology_id: int, bindings=None, session=None):
        self.objects = objects
        self.ontology_id = ontology_id
        self.session = session
        self.bindings = bindings or {}
        self.object = None
        self.governed = None
        self.aggregates = 0
        self.count_times = {}

    def resolve_object(self, name):
        matches = [o for o in self.objects if name in (o.code, o.api_name, o.display_name)]
        if not matches:
            raise unavailable(
                f"对象「{name}」未在当前本体中定义，请使用已定义对象的编号或 API 名",
                reason="OBJECT_NOT_FOUND",
                reference=name,
            )
        if len(matches) > 1:
            raise unavailable(
                f"对象「{name}」对应多个定义，请使用唯一对象 API 名",
                reason="OBJECT_AMBIGUOUS",
                reference=name,
            )
        obj = matches[0]
        if obj.status.value != "已发布":
            raise unavailable(f"对象「{name}」尚未发布")
        return obj

    def property(self, obj, name):
        props = [p for p in obj.properties if name in (p.api_name, p.display_name)]
        reference = f"{obj.code}.{name}"
        if not props:
            gov = metric_governed(obj, self.ontology_id, self.bindings, self.session)
            candidates = [
                {
                    "reference": f"{obj.code}.{p.api_name}",
                    "name": p.display_name,
                    "type": p.data_type,
                    "mapped": metric_column(p, gov) is not None,
                }
                for p in obj.properties
                if not p.is_sensitive
                and p.visibility != "hidden"
                and sum(p.api_name in (q.api_name, q.display_name) for q in obj.properties) == 1
            ]
            raise unavailable(
                f"属性「{obj.display_name}.{name}」未在已发布对象中定义；"
                "请在指标变更单中使用已定义属性的 API 名或完整名称",
                reason="PROPERTY_NOT_FOUND",
                reference=reference,
                candidates=candidates,
            )
        if len(props) > 1:
            raise unavailable(
                f"属性「{obj.display_name}.{name}」对应多个定义，请使用唯一属性 API 名",
                reason="PROPERTY_AMBIGUOUS",
                reference=reference,
            )
        prop = props[0]
        if prop.is_sensitive or prop.visibility == "hidden":
            raise unavailable(
                f"属性「{reference}」不能用于试算", reason="PROPERTY_RESTRICTED", reference=reference
            )
        return prop

    def bind_object(self, name):
        obj = self.resolve_object(name)
        if self.object is not None and self.object.id != obj.id:
            raise unavailable(
                "当前试算引擎仅支持单个受治理对象，暂不支持跨对象聚合或过滤",
                reason="CROSS_OBJECT_UNSUPPORTED",
            )
        gov = metric_governed(obj, self.ontology_id, self.bindings, self.session)
        if gov is None:
            raise unavailable(
                f"对象「{name}」尚未绑定受治理业务表，当前不能试算",
                reason="OBJECT_UNBOUND",
                reference=obj.code,
            )
        self.object, self.governed = obj, gov
        return gov

    def column(self, node):
        if not isinstance(node, exp.Column) or node.db or node.catalog:
            raise unavailable("公式中的属性引用不合法")
        obj = self.resolve_object(node.table) if node.table else self.object
        if obj is None:
            raise unavailable("属性引用必须明确所属对象")
        prop = self.property(obj, node.name)
        if node.table:
            self.bind_object(node.table)
        column = metric_column(prop, self.governed)
        if column is None:
            raise unavailable(
                f"属性「{obj.code}.{prop.api_name}」尚未绑定真实业务列，当前不能试算",
                reason="PROPERTY_UNBOUND",
                reference=f"{obj.code}.{prop.api_name}",
            )
        return column

    @staticmethod
    def numeric(value):
        from sqlalchemy import Integer
        from sqlalchemy.sql.elements import BindParameter
        from sqlalchemy.sql.sqltypes import NullType
        is_null = isinstance(value, BindParameter) and value.value is None and isinstance(value.type, NullType)
        if not isinstance(value.type, (Numeric, Integer)) and not is_null:
            raise unavailable("数值运算的全部参数必须来自数值列或数值表达式，不能将文本强制转换为数值")
        return value

    @staticmethod
    def compatible(values):
        from sqlalchemy import Boolean, Integer
        from sqlalchemy.sql.elements import BindParameter
        from sqlalchemy.sql.sqltypes import NullType
        kinds = set()
        for value in values:
            if isinstance(value.type, NullType) and isinstance(value, BindParameter) and value.value is None:
                continue
            if isinstance(value.type, NullType):
                raise unavailable("表达式没有可验证的返回类型，不能据此推断分支类型兼容")
            kinds.add("number" if isinstance(value.type, (Numeric, Integer)) else
                      "text" if isinstance(value.type, String) else
                      "boolean" if isinstance(value.type, Boolean) else type(value.type).__name__)
        if len(kinds) > 1:
            raise unavailable("CASE与COALESCE的全部返回分支必须类型兼容，不能混合文本、数值和日期")

    def expression(self, node, *, row=False):
        if isinstance(node, exp.Paren):
            return self.expression(node.this, row=row)
        if isinstance(node, (exp.Sum, exp.Count, exp.Avg, exp.Min, exp.Max)):
            if row:
                raise unavailable("不能在聚合函数内部再次聚合")
            self.aggregates += 1
            if isinstance(node, exp.Count) and isinstance(node.this, exp.Column) and not node.this.table:
                gov = self.bind_object(node.this.name)
                binding = getattr(gov, "binding", None)
                from app.common.object_identity import primary_column

                if binding is not None:
                    return func.count(binding.id_col)
                projection = getattr(gov, "projection", None)
                if (not gov.source_sql and getattr(gov, "storage_kind", "local") == "local"
                        and projection is not None and "id" not in projection):
                    return func.count()
                return func.count(primary_column(self.object, gov)
                    if gov.source_sql or getattr(gov, "storage_kind", None) == "elasticsearch" else gov.table.c.id)
            arg = node.this
            dedup = isinstance(arg, exp.Distinct)
            if dedup:
                if len(arg.expressions) != 1 or not isinstance(node, exp.Count):
                    raise unavailable("去重聚合只支持 COUNT(DISTINCT 对象.属性)")
                arg = arg.expressions[0]
            col = self.expression(arg, row=True)
            if isinstance(node, exp.Count) and isinstance(arg, exp.Column) and isinstance(col.type, (Date, DateTime)):
                self.count_times[col.key] = (f"{self.object.code}.{arg.name}", col)
            if not isinstance(node, exp.Count) and not isinstance(col.type, Numeric):
                if not isinstance(col.type, Integer):
                    raise unavailable("聚合属性必须绑定数值列")
            return {
                exp.Sum: func.sum,
                exp.Count: func.count,
                exp.Avg: func.avg,
                exp.Min: func.min,
                exp.Max: func.max,
            }[type(node)](distinct(col) if dedup else col,
                          type_=Numeric() if isinstance(node, exp.Avg) else
                          Integer() if isinstance(node, exp.Count) else col.type)
        if row and isinstance(node, exp.Column):
            return self.column(node)
        if row and isinstance(node, exp.Null):
            return literal(None)
        if row and isinstance(node, exp.Boolean):
            return literal(bool(node.this))
        if row and isinstance(node, exp.Literal) and node.is_string:
            if len(node.this) > 256:
                raise unavailable("公式文本常量最多256字")
            return literal(node.this)
        if isinstance(node, exp.Literal) and not node.is_string:
            value = Decimal(node.this)
            if not value.is_finite() or abs(value) > Decimal("1e20"):
                raise unavailable("公式常量超过可试算范围")
            return literal(value)
        if isinstance(node, exp.Neg):
            return -self.numeric(self.expression(node.this, row=row))
        if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div)):
            left, right = self.expression(node.this, row=row), self.expression(node.expression, row=row)
            self.numeric(left)
            self.numeric(right)
            if isinstance(node, exp.Add):
                return left + right
            if isinstance(node, exp.Sub):
                return left - right
            if isinstance(node, exp.Mul):
                return left * right
            return cast(left, Numeric) / func.nullif(cast(right, Numeric), 0, type_=Numeric())
        if isinstance(node, exp.Case):
            if not row or node.this is not None or not 1 <= len(node.args.get("ifs") or []) <= 16:
                raise unavailable("CASE 需使用1至16项显式 WHEN 条件")
            clauses = [(self.predicate(item.this), self.expression(item.args["true"], row=row))
                       for item in node.args["ifs"]]
            default = self.expression(node.args["default"], row=row) if node.args.get("default") is not None else literal(None)
            self.compatible([value for _, value in clauses] + [default])
            return case(*clauses, else_=default)
        if isinstance(node, exp.Coalesce):
            args = [node.this, *node.expressions]
            if not 2 <= len(args) <= 8:
                raise unavailable("COALESCE 需2至8项")
            values = [self.expression(item, row=row) for item in args]
            self.compatible(values)
            return func.coalesce(*values)
        if isinstance(node, exp.Abs):
            value = self.numeric(self.expression(node.this, row=row))
            return func.abs(value, type_=value.type)
        if isinstance(node, exp.Round):
            from app.modules.static.metric_program import integer
            precision = integer(node.args.get("decimals") or exp.Literal.number(0), 0, 12)
            return func.round(cast(self.numeric(self.expression(node.this, row=row)), Numeric), precision, type_=Numeric())
        raise unavailable("公式支持受控聚合、去重计数、CASE、COALESCE、ABS、ROUND与四则运算；跨对象请引用固定版本指标")

    def predicate(self, node):
        if isinstance(node, exp.Paren):
            return self.predicate(node.this)
        if isinstance(node, exp.And):
            return self.predicate(node.this) & self.predicate(node.expression)
        if isinstance(node, exp.Or):
            return self.predicate(node.this) | self.predicate(node.expression)
        if isinstance(node, exp.Not):
            return ~self.predicate(node.this)
        if isinstance(node, exp.Is) and isinstance(node.expression, exp.Null):
            col = self.column(node.this)
            return col.is_not(None) if node.args.get("negate") else col.is_(None)
        if not isinstance(node, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.In)):
            raise unavailable("默认过滤尚不能确定执行含义；支持显式属性比较、IS NULL或有界IN列表")
        col = self.column(node.this)
        listed = isinstance(node, exp.In)
        values = node.expressions if listed else [node.expression]
        if listed and (set(node.args) - {"this", "expressions"} or not 1 <= len(values) <= 100):
            raise unavailable("IN过滤必须为1至100项显式标量列表，不能使用子查询或动态表达式")
        from app.modules.static.explorer import scalar_filter

        converted = []
        for value in values:
            if isinstance(value, (exp.Literal, exp.Boolean)):
                raw = value.this
            elif isinstance(value, exp.Neg) and isinstance(value.this, exp.Literal) and not value.this.is_string:
                raw = "-" + value.this.this
            elif not listed and isinstance(value, exp.Column) and not value.table:
                raw = value.name
            else:
                raise unavailable("过滤值必须是明确的标量")
            if raw in ("是", "否") and col.type.python_type is bool:
                raw = raw == "是"
            converted.append(scalar_filter(col, raw, "formula"))
        if listed:
            return col.in_(converted)
        converted = converted[0]
        if isinstance(node, exp.EQ):
            return col == converted
        if isinstance(node, exp.NEQ):
            return col != converted
        if isinstance(node, exp.GT):
            return col > converted
        if isinstance(node, exp.GTE):
            return col >= converted
        if isinstance(node, exp.LT):
            return col < converted
        return col <= converted


def parse_formula(value, *, normalize_separators=False):
    if not isinstance(value, str) or not value.strip() or len(value) > 4000:
        raise unavailable("没有可执行的指标公式")
    try:
        replacements = str.maketrans(
            {"−": "-", "≠": "<>", **({"；": " AND ", ";": " AND "} if normalize_separators else {})}
        )
        parts, cursor = [], 0
        for token in sqlglot.Dialect.get_or_raise("postgres").tokenize(value):
            if token.token_type.name.endswith("STRING") or token.token_type.name == "IDENTIFIER":
                parts.extend(
                    (value[cursor : token.start].translate(replacements), value[token.start : token.end + 1])
                )
                cursor = token.end + 1
        parts.append(value[cursor:].translate(replacements))
        trees = sqlglot.parse("SELECT " + "".join(parts), read="postgres")
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError, RecursionError):
        raise unavailable("公式包含尚不支持的自然语言或语法，无法可靠试算") from None
    if (
        len(trees) != 1
        or not isinstance(trees[0], exp.Select)
        or len(trees[0].expressions) != 1
        or any(
            value is not None for key, value in trees[0].args.items() if key not in ("expressions", "where")
        )
    ):
        raise unavailable("指标公式不能包含查询、子查询、表或多条语句")
    if sum(1 for _ in trees[0].walk()) > 128:
        raise unavailable("公式过于复杂，请拆分口径后再试算")
    return trees[0]


def definition_issues(metric, objects, ontology_id, bindings=None, session=None):
    """Validate all explicit references; candidates describe definitions, never alias substitutions."""
    issues, references, object_codes = [], [], set()
    metadata = {r.get("k"): r.get("v") for r in metric.get("def", []) if isinstance(r, dict)}
    tree = parse_formula(metric.get("formula"))
    trees = [("formula", tree)]
    if metadata.get("时间字段"):
        try:
            trees.append(("time", sqlglot.parse_one(metadata["时间字段"], read="postgres")))
        except (sqlglot.errors.ParseError, sqlglot.errors.TokenError, TypeError):
            issues.append({"reason": "TIME_FIELD_INVALID", "message": "指标时间字段不是明确的对象属性"})
    if metadata.get("默认过滤"):
        try:
            trees.append(
                ("filter", parse_formula("1 WHERE " + metadata["默认过滤"], normalize_separators=True))
            )
        except (AppError, TypeError) as error:
            issues.append({"reason": "FILTER_INVALID", "message": str(error)})
    resolver = BoundFormula(objects, ontology_id, bindings, session)
    base = None
    for area, part in trees:
        for node in part.find_all(exp.Column):
            # Bare right-hand identifiers are existing scalar filter values, not property references.
            if (
                isinstance(node.parent, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE))
                and node is node.parent.expression
            ):
                continue
            references.append((area, node))
            name = node.name if isinstance(node.parent, exp.Count) and not node.table else node.table
            if name:
                try:
                    obj = resolver.resolve_object(name)
                    object_codes.add(obj.code)
                    if metric_governed(obj, ontology_id, bindings or {}, session) is None:
                        issue = {
                            "reason": "OBJECT_UNBOUND",
                            "reference": obj.code,
                            "message": f"对象「{obj.display_name}」尚未绑定受治理业务表，当前不能试算",
                        }
                        if not any(
                            old.get("reference") == obj.code and old["reason"] == issue["reason"]
                            for old in issues
                        ):
                            issues.append(issue)
                    if area == "formula" and base is None:
                        base = obj
                except AppError:
                    pass
    for area, node in references:
        bound = BoundFormula(objects, ontology_id, bindings, session)
        try:
            if isinstance(node.parent, exp.Count) and not node.table:
                bound.bind_object(node.name)
            else:
                if not node.table and base is not None:
                    bound.bind_object(base.code)
                bound.column(node)
        except AppError as error:
            issue = {
                "reason": error.details.get("reason", error.code) if error.details else error.code,
                "message": error.message,
                **(error.details or {}),
            }
            if issue.get("candidates"):
                kinds = (
                    {"timestamp", "date"}
                    if area == "time"
                    else (
                        {"int", "integer", "decimal"}
                        if isinstance(node.parent, (exp.Sum, exp.Avg, exp.Min, exp.Max))
                        else None
                    )
                )
                if kinds:
                    issue["candidates"] = [p for p in issue["candidates"] if p["type"] in kinds]
            if not any(
                (old["reason"], old.get("reference")) == (issue["reason"], issue.get("reference"))
                for old in issues
            ):
                issues.append(issue)
    if len(object_codes) > 1:
        issues.append(
            {
                "reason": "CROSS_OBJECT_UNSUPPORTED",
                "objects": sorted(object_codes),
                "message": "当前试算引擎暂不支持跨对象聚合或过滤；可拆分为单对象口径，不能省略原有跨对象条件",
            }
        )
    return issues


def native_calculation(tree, bound):
    """Keep each ES aggregate in one source read, then reuse the relation result formula."""
    if getattr(bound.governed, "storage_kind", None) != "elasticsearch":
        return None
    root = tree.expressions[0].copy()
    while isinstance(root, exp.Paren):
        root = root.this
    aggregates = list(root.find_all(exp.AggFunc))
    for aggregate in aggregates:
        argument = aggregate.this
        if isinstance(argument, exp.Distinct) and isinstance(aggregate, exp.Count) and len(argument.expressions) == 1:
            argument = argument.expressions[0]
        if not isinstance(argument, exp.Column) and not (
                isinstance(aggregate, exp.Count) and isinstance(argument, (exp.Literal, exp.Boolean))):
            raise unavailable("ES指标聚合入参须为明确属性或COUNT常量；行内计算请使用已声明关系聚合口径",
                              reason="ES_METRIC_AGGREGATE_UNSUPPORTED")
    if isinstance(root, exp.AggFunc):
        return None
    measures = {}
    for index, aggregate in enumerate(aggregates):
        name = f"__metric_aggregate_{index}"
        measures[name] = bound.expression(aggregate)
        aggregate.replace(exp.column(name))
    from app.modules.static.metric_relation import ResultFormula

    resolver = ResultFormula({name: literal(0, type_=Numeric()) for name in measures})
    resolver.numeric(resolver.expression(root))
    return {"measures": measures, "formula": root}


async def combine_native_calculation(session, rows, calculation):
    if calculation is None or not rows:
        return rows
    from app.modules.static.metric_program import number
    from app.modules.static.metric_relation import ResultFormula

    names = list(calculation["measures"])
    retained = values(column("__row", Integer), *(column(name, Numeric()) for name in names)).data([
        (index, *(number(row[name]) for name in names)) for index, row in enumerate(rows)
    ]).cte()
    resolver = ResultFormula({name: retained.c[name] for name in names})
    expression = resolver.numeric(resolver.expression(calculation["formula"]))
    statement = select(retained.c.__row, expression.label("value"))
    # Match fixed-input materialization without a bind parameter for every group and measure.
    sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    result = (await (await session.connection()).exec_driver_sql(sql)).mappings().all()
    combined = {row["__row"]: row["value"] for row in result}
    return [{**{key: value for key, value in row.items() if key not in names}, "value": combined[index]}
            for index, row in enumerate(rows)]


def compile_metric(metric, objects, ontology_id, bindings=None, session=None):
    issues = definition_issues(metric, objects, ontology_id, bindings, session)
    if issues:
        raise unavailable("；".join(issue["message"] for issue in issues), issues=issues)
    bound = BoundFormula(objects, ontology_id, bindings, session)
    tree = parse_formula(metric.get("formula"))
    expression = bound.expression(tree.expressions[0])
    if not bound.aggregates or bound.object is None:
        raise unavailable("公式未绑定可聚合的真实业务对象")
    bound.native_calculation = native_calculation(tree, bound)
    metadata = {r.get("k"): r.get("v") for r in metric.get("def", []) if isinstance(r, dict)}
    time_field = metadata.get("时间字段")
    if not time_field and len(bound.count_times) == 1:
        # Counting an explicit date property already states its event time; do not choose a business date.
        time_field, temporal = next(iter(bound.count_times.values()))
    elif time_field:
        if not isinstance(time_field, str) or not time_field.strip():
            raise unavailable("指标时间字段不是明确的对象属性")
        try:
            time_node = sqlglot.parse_one(time_field, read="postgres")
        except (sqlglot.errors.ParseError, RecursionError):
            raise unavailable("指标时间字段不是明确的对象属性") from None
        temporal = bound.column(time_node)
    else:
        temporal = None
    if temporal is not None and not isinstance(temporal.type, (Date, DateTime)):
        raise unavailable("指标时间字段没有绑定日期或时间列")
    conds = []
    if tree.args.get("where"):
        conds.append(bound.predicate(tree.args["where"].this))
    default_filter = metadata.get("默认过滤")
    if default_filter:
        if not isinstance(default_filter, str):
            raise unavailable("默认过滤不是明确的文本表达式")
        filters = parse_formula("1 WHERE " + default_filter, normalize_separators=True)
        conds.append(bound.predicate(filters.args["where"].this))
    return bound, expression, temporal, time_field, conds


async def metric_readiness(session, user: CurrentUser, code: str, *, ver=None, cr_id=None, metric_version=None):
    check_func(user, "metrics", "view")
    try:
        from app.modules.static.metric_execution_contract import resolve_metric_revision
        from app.modules.static.metric_relation import parse_relation_plan, relation_details

        if metric_version is not None:
            if cr_id:
                raise unavailable("固定口径版本不能叠加当前草稿")
            metric = await resolve_metric_revision(session, user, code, metric_version, release_ver=ver)
        else:
            metric = await metric_definition(session, code, user, ver, cr_id)
        if parse_relation_plan(metric) is not None:
            details = await relation_details(session, user, metric)
            return {"id": code, "ready": True, "relation": True, **details, "issues": []}
        from app.modules.static import metric_program
        if metric_program.is_program(parse_formula(metric.get("formula"))):
            details = await program_details(session, user, metric)
            return {"id": code, "ready": True, "hasTimeField": details["hasTimeField"],
                    "program": True, "dependencies": details["dependencies"],
                    "dimensions": details.get("dimensions", []), "issues": []}
        objects = list(await session.scalars(select(ObjectType)))
        from app.common.sql_guard import ensure_governed_tables

        session.info["composition_viewer"] = user
        await ensure_governed_tables(session)
        bound, _, temporal, _, _ = compile_metric(
            metric,
            objects,
            require_ontology_id(session),
            await execution_bindings(session, objects, metric),
            session=session,
        )
    except AppError as error:
        if not error.code.startswith(("METRIC_", "OBJECT_DATA_")) and error.code not in {
            "GOVERNANCE_DENIED", "FORBIDDEN", "NO_PERMISSION",
        }:
            raise
        return {
            "id": code,
            "ready": False,
            "issues": (error.details or {}).get("issues")
            or [{"reason": (error.details or {}).get("reason", error.code), "message": error.message}],
        }
    return {"id": code, "ready": True, "hasTimeField": temporal is not None, "issues": [],
            **({"inputCapture": {"ready": False, "reason": "RELATION_ES_REQUIRES_PARENT",
                "message": "普通ES根来源不能捕获全量原始行；固定输入仍须沿真实关系取得有界父键"}}
               if getattr(bound.governed, "storage_kind", None) == "elasticsearch" else {})}


async def program_details(session, user, metric, trail=(), _state=None):
    """Resolve fixed versions recursively without executing source queries."""
    from app.modules.static import metric_program
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity
    from app.modules.static.metric_execution_contract import resolve_metric_revision
    from app.modules.static.metric_relation import parse_relation_plan, relation_details
    code = metric["id"]
    revision = (code, metric.get("version"))
    await enforce(session, user, [identity("metric", code)], "read")
    if revision in trail or len(trail) >= metric_program.MAX_DEPTH:
        raise metric_program.invalid("指标依赖存在循环或超过8层")
    state = _state if _state is not None else {"calls": 0, "cache": {}}
    if revision in state["cache"]:
        return state["cache"][revision]
    state["calls"] += 1
    if state["calls"] > metric_program.MAX_CALLS:
        raise metric_program.invalid("指标依赖超过32项，请拆分公式")
    tree = parse_formula(metric["formula"])
    metadata = {r.get("k"): r.get("v") for r in metric.get("def", []) if isinstance(r, dict)}
    if metadata.get("时间字段") or metadata.get("默认过滤"):
        raise metric_program.invalid("组合指标的时间字段和默认过滤由被引用口径定义，请在各引用指标中维护，不能在组合层忽略或覆盖")
    refs = metric_program.references(tree)
    objects = list(await session.scalars(select(ObjectType)))
    from app.common.sql_guard import ensure_governed_tables
    session.info["composition_viewer"] = user
    await ensure_governed_tables(session)
    temporal, dependencies, dimension_sets = True, [], []
    for reference, version in refs:
        child = await resolve_metric_revision(session, user, reference, version,
                                              parent_contract=metric.get("executionContract"))
        dependencies.append({"id": child["id"], "api": child.get("api"), "version": version,
                             "contractDigest": (child.get("executionContract") or {}).get("digest")})
        child_tree = parse_formula(child["formula"])
        if parse_relation_plan(child) is not None:
            info = await relation_details(session, user, child)
            temporal = temporal and info["hasTimeField"]
            dimension_sets.append(info.get("dimensions", []))
        elif metric_program.is_program(child_tree):
            info = await program_details(session, user, child, (*trail, revision), state)
            temporal = temporal and info["hasTimeField"]
            dimension_sets.append(info.get("dimensions", []))
        else:
            _, _, time_col, _, _ = compile_metric(
                child, objects, require_ontology_id(session),
                await execution_bindings(session, objects, child), session=session,
            )
            temporal = temporal and time_col is not None
            dimension_sets.append([])
    if not temporal and any(metric_program.function_name(n) in metric_program.WINDOWS for n in tree.walk()):
        raise metric_program.invalid("窗口指标的全部引用必须有明确时间字段")
    dimensions = [item for item in dimension_sets[0]
                  if all(item in candidates for candidates in dimension_sets[1:])] if dimension_sets else []
    result = {"hasTimeField": temporal, "dependencies": dependencies, "dimensions": dimensions}
    state["cache"][revision] = result
    return result


READINESS_BATCH_MAX = 200


async def metrics_readiness(session, user: CurrentUser, codes=None, *, ver=None, cr_id=None) -> dict:
    """批量只读就绪检查：codes 为空时检查当前空间全部指标（按 code 排序，至多 200 个）。

    逐个复用 metric_readiness 的口径；不存在的指标记 NOT_FOUND，不中断整批。
    """
    check_func(user, "metrics", "view")
    if not codes:
        codes = list(await session.scalars(select(Metric.code).order_by(Metric.code)))
    codes = list(dict.fromkeys(codes))
    if len(codes) > READINESS_BATCH_MAX:
        raise unavailable(f"一次至多检查{READINESS_BATCH_MAX}个指标")
    items = []
    for code in codes:
        try:
            try:
                items.append(await metric_readiness(session, user, code, ver=ver, cr_id=cr_id))
            except NotFound as error:
                # 变更单没登记的指标按基线检查；变更单本身不存在则整批报错。
                if not cr_id or error.message != "变更单未登记该指标":
                    raise
                items.append(await metric_readiness(session, user, code, ver=ver))
        except NotFound as error:
            if error.message == "变更单不存在":
                raise
            items.append(
                {"id": code, "ready": False, "issues": [{"reason": "NOT_FOUND", "message": error.message}]}
            )
    return {"total": len(items), "ready": sum(1 for x in items if x["ready"]), "items": items}


def metric_window(days, *, at=None, timezone=None, max_days=93):
    """The same inclusive local-calendar window used by trial and QA published defaults."""
    if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= max_days:
        raise unavailable(f"计算范围须为1至{max_days}天")
    tz = ZoneInfo(timezone or get_settings().display_tz)
    cutoff_at = at or clock.now()
    if cutoff_at.tzinfo is None:
        raise unavailable("指标计算时间必须带时区")
    end = cutoff_at.astimezone(tz).date()
    start = end - timedelta(days=days - 1)
    return (
        start,
        end,
        datetime.combine(start, time.min, tz),
        datetime.combine(end + timedelta(days=1), time.min, tz),
    )


@bounded
async def evaluate_metric(
    session,
    user: CurrentUser,
    code: str,
    *,
    ver=None,
    cr_id=None,
    days=30,
    period="day",
    at=None,
    timezone=None,
    object_kind=None,
    object_identity=None,
    snapshot=False,
    _history=False,
    _visible_start=None,
    metric_version=None,
    group_by=None,
    filters=None,
    _definition=None,
    _drill=None,
) -> dict:
    """Public evaluator: exact saved definition + governed live rows, inclusive local calendar days."""
    check_func(user, "metrics", "view")
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity
    from app.modules.static import metric_program

    await enforce(session, user, [identity("metric", code)], "aggregate", unmasked=True)
    max_days = metric_program.MAX_HISTORY_DAYS if _history else 93
    if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= max_days:
        raise unavailable(f"计算范围须为1至{max_days}天")
    if period not in ("day", "week", "month", "none"):
        raise unavailable("试算分组仅支持整体、日、周或月")
    if object_identity is not None and (not object_kind or not isinstance(object_identity, str) or not 0 < len(object_identity) <= 64 or "\x00" in object_identity):
        raise unavailable("单对象指标复核须指定真实对象类型和唯一业务编号")
    if object_identity is not None and snapshot:
        raise unavailable("单对象指标复核须使用明确时间桶，不能退回整体快照")
    from app.modules.static.metric_execution_contract import resolve_metric_revision
    from app.modules.static.metric_relation import evaluate_relation_metric, parse_relation_plan

    if metric_version is not None and cr_id:
        raise unavailable("固定口径版本不能叠加当前草稿")
    metric = _definition or (await resolve_metric_revision(session, user, code, metric_version, release_ver=ver)
                            if metric_version is not None else await metric_definition(session, code, user, ver, cr_id))
    if _drill is not None:
        _drill["metric"] = metric
    as_of = session.info.get("metric_read_as_of")
    execution_meta = {"definitionVersion": metric.get("version"), "dataMode": "history" if as_of else "current",
                      **({"asOf": as_of.isoformat()} if as_of else {}),
                      "executionContractDigest": (metric.get("executionContract") or {}).get("digest")}
    if parse_relation_plan(metric) is not None:
        result = await evaluate_relation_metric(
            session, user, metric, days=days, period=period, at=at, timezone=timezone, snapshot=snapshot,
            object_kind=object_kind, object_identity=object_identity, _history=_history,
            _visible_start=_visible_start, group_by=group_by, filters=filters, _drill=_drill,
        )
        return {**result, "crId": cr_id, **execution_meta}
    program_tree = parse_formula(metric.get("formula"))
    if metric_program.is_program(program_tree):
        details = await program_details(session, user, metric)
        if group_by is None:
            group_by = [dimension["id"] for dimension in details.get("dimensions", [])]
        requested_dimensions = set(group_by or ()) | set(filters or {})
        if requested_dimensions - {dimension["id"] for dimension in details.get("dimensions", [])}:
            raise metric_program.invalid("组合指标的分组和筛选必须由每个引用指标提供同一维度合同")
        if snapshot and at is not None:
            raise unavailable("当前快照不能计算历史状态")
        window = metric_window(days, at=at, timezone=timezone, max_days=max_days)
        if _drill is not None:
            start = window[0]
            if period == "week":
                start -= timedelta(days=start.weekday())
            elif period == "month":
                start = start.replace(day=1)
            _drill.update(tree=program_tree, period=period, start=start, children={}, values={})

        async def load(reference, version, padding):
            child = await resolve_metric_revision(session, user, reference, version,
                                                  parent_contract=metric.get("executionContract"))
            history_days = days + padding
            if not snapshot and period in {"week", "month"}:
                lower = window[0] - timedelta(days=padding)
                first = lower - timedelta(days=lower.weekday()) if period == "week" else lower.replace(day=1)
                history_days += (lower - first).days
            child_drill = {} if _drill is not None else None
            if _drill is not None:
                _drill["children"][(reference, version, padding)] = child_drill
            return await evaluate_metric(
                session, user, child["id"], days=history_days, period=period, at=at,
                timezone=timezone, object_kind=object_kind, object_identity=object_identity,
                snapshot=snapshot, _history=True, _visible_start=_visible_start or window[2],
                metric_version=version, group_by=group_by, filters=filters, _definition=child, _drill=child_drill,
            )

        from app.modules.qa.readonly import shared_local_reads
        async with shared_local_reads(session):
            result = await metric_program.evaluate(
                program_tree, load, period=period, snapshot=snapshot, start=window[0], end=window[1],
                trace=_drill["values"] if _drill is not None else None,
            )
        return {"id": code, "version": metric.get("version") or "草稿", "formula": metric["formula"],
                "scope": ("历史平台快照 · " if as_of else "当前快照 · ") + "固定版本指标组合" if snapshot else f"{window[0]} 至 {window[1]} · {'历史平台快照 · ' if as_of else ''}固定版本指标组合",
                "crId": cr_id, **result, **execution_meta, "dependencies": details["dependencies"],
                "dimensions": details.get("dimensions", [])}
    if (_drill is not None or session.info.get("metric_input_capture") is not None
            or session.info.get("metric_input_replay") is not None):
        from app.modules.static.metric_inputs import single_object_relation

        relation_metric = await single_object_relation(session, metric, user)
        result = await evaluate_relation_metric(
            session, user, relation_metric, days=days, period=period, at=at, timezone=timezone, snapshot=snapshot,
            object_kind=object_kind, object_identity=object_identity, _history=_history,
            _visible_start=_visible_start, group_by=group_by, filters=filters, _drill=_drill,
        )
        return {**result, "formula": metric["formula"], "crId": cr_id, **execution_meta}
    if group_by or filters:
        raise unavailable("此普通公式未声明关系分组合同，请使用关系聚合指标配置维度")
    objects = list(await session.scalars(select(ObjectType)))
    from app.common.sql_guard import ensure_governed_tables

    session.info["composition_viewer"] = user
    await ensure_governed_tables(session)
    bound, expression, temporal, time_field, conds = compile_metric(
        metric,
        objects,
        require_ontology_id(session),
        await execution_bindings(session, objects, metric),
        session=session,
    )
    if temporal is None and not snapshot:
        raise unavailable("日期筛选或时序试算需要明确的时间字段")
    if snapshot and at is not None:
        raise unavailable("当前快照不能计算历史状态")
    from app.modules.data.external_mirror import source_metadata_fields
    source_binding = getattr(bound.governed, 'binding', None)
    source_info = getattr(bound.governed, 'source_metadata', None) or getattr(getattr(source_binding, 'source', None), 'mirror_metadata', None)
    source_metadata = source_metadata_fields([dict(source_info)] if source_info else [])
    calculation = getattr(bound, "native_calculation", None)
    projection = ([measure.label(name) for name, measure in calculation["measures"].items()]
                  if calculation is not None else [expression.label("value")])
    if snapshot:
        stmt = select(*projection).select_from(bound.governed.table).where(*conds)
        binding = getattr(bound.governed, "binding", None)
        if binding is not None:
            from app.common.row_filter import apply_row_filter
            stmt = await apply_row_filter(stmt, user, bound.object.code, {col.name: col for col in binding.cols.values()})
            async with binding.read(session) as reader:
                value = (await reader.execute(stmt)).scalar_one()
            source_metadata = source_metadata_fields(session.info.get('last_guarded_sources', []))
        else:
            sql = str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
            result = await run_guarded(await session.connection(), sql, user, session=session)
            source_metadata = source_metadata_fields(session.info.get('last_guarded_sources', []))
            if calculation is None:
                value = result.scalar_one()
            else:
                rows = await combine_native_calculation(session, result.mappings().all(), calculation)
                value = rows[0]["value"]
        return {"id": code, "version": metric.get("version") or "草稿", "formula": metric["formula"],
                "rows": [{"date": display_time(as_of, "timestamp") if as_of else "当前", "value": str(value) if value is not None else None}],
                "dataCutoff": None, "scope": "历史平台快照 · 当前用户可见数据" if as_of else "当前快照 · 当前用户可见数据", "crId": cr_id,
                **source_metadata, **execution_meta}
    cutoff_at = at or clock.now()
    start, end, lo, hi = metric_window(days, at=cutoff_at, timezone=timezone, max_days=max_days)
    tz = lo.tzinfo
    if isinstance(temporal.type, DateTime):
        day = cast(temporal.op("AT TIME ZONE")(str(tz)), Date)
    else:
        day, lo, hi = temporal, start, end + timedelta(days=1)
    if period in ("month", "week"):
        day = cast(func.date_trunc(period, day), Date)
        if _visible_start is not None:
            visible = _visible_start.astimezone(tz)
            first = visible.replace(day=1) if period == "month" else visible - timedelta(days=visible.weekday())
            first = first.replace(hour=0, minute=0, second=0, microsecond=0)
            conds.append(or_(temporal < (first if isinstance(temporal.type, DateTime) else first.date()),
                             temporal >= (visible if isinstance(temporal.type, DateTime) else visible.date())))
    grouping = []
    binding = getattr(bound.governed, "binding", None)
    if object_kind:
        if bound.object.code != object_kind:
            raise unavailable("指标没有明确的规则对象分组映射，不能把汇总值分摊给各对象")
        from app.common.object_identity import primary_column
        grouping = [cast(binding.id_col if binding is not None else primary_column(bound.object, bound.governed), String).label("code")]
        if object_identity is not None:
            conds.append(grouping[0] == object_identity)
    if at is not None and isinstance(temporal.type, DateTime):
        conds.append(temporal <= cutoff_at)
    time_group = [] if period == "none" else [day]
    stmt = (
        select(
            (literal(start) if period == "none" else day).label("date"),
            *projection,
            func.max(temporal).label("cutoff"),
            *grouping,
        )
        .select_from(bound.governed.table)
        .where(temporal >= lo, temporal < hi, *conds)
        .group_by(*time_group, *grouping)
        .order_by(*time_group)
    )
    if binding is not None:
        from app.common.row_filter import apply_row_filter

        stmt = await apply_row_filter(stmt, user, bound.object.code, {col.name: col for col in binding.cols.values()})
        async with binding.read(session) as reader:
            rows = (await reader.execute(stmt)).mappings().all()
        source_metadata = source_metadata_fields(session.info.get('last_guarded_sources', []))
    else:
        sql = str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        # Shared SQL guard supplies inherited row scopes, including order_line -> order -> store.
        rows = (await run_guarded(await session.connection(), sql, user, session=session)).mappings().all()
        source_metadata = source_metadata_fields(session.info.get('last_guarded_sources', []))
    rows = await combine_native_calculation(session, rows, calculation)
    values = [
        {
            "date": str(row["date"]),
            "value": str(row["value"]) if row["value"] is not None else None,
            **({"objectCode": str(row["code"])} if grouping else {}),
        }
        for row in rows
    ]
    cutoff = max((row["cutoff"] for row in rows if row["cutoff"] is not None), default=None)
    return {
        "id": code,
        "version": metric.get("version") or "草稿",
        "formula": metric["formula"],
        "rows": values,
        "dataCutoff": display_time(cutoff, "timestamp") if cutoff is not None else None,
        "scope": f"{start} 至 {end} · 时间字段 {time_field} · {'历史平台快照 · ' if as_of else ''}当前用户可见数据",
        "crId": cr_id,
        **source_metadata,
        **execution_meta,
    }


async def trial_metric(session, ctx: ViewContext, user: CurrentUser, code: str, body: MetricTrialIn):
    valid_context(ctx)
    try:
        ItemIn.jsonb_text(code)
    except ValueError:
        raise invalid("id", "指标编号含无效字符") from None
    if not code or len(code) > 64:
        raise unavailable("指标编号不合法")
    effective = await resolve_user(session, ctx.preview_as) if ctx.preview_as else user
    if body.cr_id and effective.id != user.id:
        await metric_definition(session, code, user, ctx.ver, body.cr_id)
    return await evaluate_metric(
        session,
        effective,
        code,
        ver=ctx.ver,
        cr_id=body.cr_id,
        days=body.days if body.days is not None else 30,
        snapshot=body.snapshot,
    )
