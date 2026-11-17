"""Real completed metric buckets; absent history and zero divisors stay unknown."""

import ast
import re
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.contracts.static import evaluate_metric
from app.modules.action.condition_expr import Unavailable
from app.modules.dynamic.rule_runtime import Expression, unavailable


class MetricCalls(ast.NodeTransformer):
    """Normalize only the documented, explicit one-object metric@vN(object, bucket) grammar."""

    def __init__(self, obj):
        self.obj = obj

    def visit_BinOp(self, node):
        if not isinstance(node.op, ast.MatMult):
            return self.generic_visit(node)
        call = node.right
        if not (
            isinstance(node.left, ast.Name)
            and isinstance(call, ast.Call)
            and isinstance(call.func, ast.Name)
            and re.fullmatch(r"v[1-9]\d*", call.func.id)
            and len(call.args) == 2
            and not call.keywords
            and all(isinstance(arg, ast.Name) for arg in call.args)
            and call.args[0].id in (self.obj.code, self.obj.api_name, self.obj.display_name)
            and call.args[1].id in ("day", "week")
        ):
            raise unavailable("指标调用缺少唯一规则对象、明确版本或日/周桶；多维口径没有执行映射")
        return ast.Call(
            ast.Name("metric_value", ast.Load()),
            [
                ast.Constant(node.left.id),
                ast.Constant(int(call.func.id[1:])),
                ast.Constant(call.args[1].id),
                ast.Constant("value"),
            ],
            [],
        )

    def visit_Call(self, node):
        node = self.generic_visit(node)
        if not isinstance(node.func, ast.Name) or node.func.id not in ("prev", "wow"):
            return node
        if (
            node.keywords
            or len(node.args) != 1
            or not isinstance(node.args[0], ast.Call)
            or not isinstance(node.args[0].func, ast.Name)
            or node.args[0].func.id != "metric_value"
            or len(node.args[0].args) != 4
            or not all(isinstance(arg, ast.Constant) for arg in node.args[0].args)
            or node.args[0].args[3].value != "value"
        ):
            raise unavailable("prev/wow必须明确引用完整指标版本、规则对象和时间桶")
        call = node.args[0]
        call.args[3] = ast.Constant(node.func.id)
        return call


def bucket_value(rows, *, at, timezone, period, transform):
    today = at.astimezone(ZoneInfo(timezone)).date()
    current = today - timedelta(days=1) if period == "day" else today - timedelta(days=today.weekday() + 7)
    offset = timedelta(days=1 if period == "day" else 7)
    if transform == "prev":
        current -= offset
    value = rows.get(str(current))
    if value is None:
        raise Unavailable(f"缺少真实时间桶 {current} 的指标数据")
    value = Decimal(value)
    if not value.is_finite():
        raise Unavailable("真实指标桶不是有限数值")
    if transform == "wow":
        prior = rows.get(str(current - timedelta(days=7)))
        if prior is None or not Decimal(prior).is_finite() or Decimal(prior) == 0:
            raise Unavailable("缺少真实上周基线或上周值为零，无法计算周环比")
        value = (value - Decimal(prior)) / Decimal(prior)
    return float(value)


class MetricExpression(Expression):
    def __init__(self, tree, obj, gov, bindings, functions, relations, *, event_fields=None, event_payload_fields=None,
                 metric_identity=None):
        self.bindings = bindings
        self.metric_identity = metric_identity
        super().__init__(tree, obj, gov, event_fields=event_fields, functions=functions, relations=relations,
                         event_payload_fields=event_payload_fields)

    def visit_Call(self, node):  # noqa: N802
        if isinstance(node.func, ast.Name) and node.func.id == "metric_value":
            key = ast.dump(node)
            if key not in self.bindings:
                raise unavailable("指标调用缺少已校验的真实版本和时间桶")
            column, _, label = self.bindings[key]
            ref = ("指标", column)
            self.references[ref], self.labels[ref] = self.metric_column(column), label
            return ast.Attribute(ast.Name("指标", ast.Load()), column, ast.Load())
        return super().visit_Call(node)

    def metric_column(self, column):
        return f"__object__.{column}" if self.event_fields is not None else column

    async def run(self, row, at):
        values = dict(row)
        identity = self.metric_identity if self.metric_identity is not None else row.get("__identity", row.get("code"))
        for column, by_code, _ in self.bindings.values():
            value = by_code.get(identity)
            if isinstance(value, str) or value is None:
                raise Unavailable(value or "该对象缺少真实指标时间桶")
            values[self.metric_column(column)] = value
        return await super().run(values, at)


def metric_calls(tree, obj):
    # Each evaluation owns its AST; replaying another object must retain every original condition.
    tree = MetricCalls(obj).visit(deepcopy(tree))
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "metric_value"
    ]
    for node in calls:
        if node.keywords or len(node.args) != 4 or not all(isinstance(n, ast.Constant) for n in node.args):
            raise unavailable("指标调用需要明确编号、版本、时间桶和变换")
        code, version, period, transform = [n.value for n in node.args]
        if (
            not isinstance(code, str)
            or not 0 < len(code) <= 64
            or type(version) is not int
            or version < 1
            or period not in ("day", "week")
            or transform not in ("value", "prev", "wow")
        ):
            raise unavailable("指标版本或时间桶参数不合法")
    return tree, calls


async def bind_metric_values(session, user, tree, obj, at, timezone, *, object_identity=None):
    tree, calls = metric_calls(tree, obj)
    bindings = {}
    results = {}
    for node in calls:
        key = ast.dump(node)
        if key in bindings:
            continue
        code, version, period, transform = [n.value for n in node.args]
        cache_key = (code, version, period)
        if cache_key not in results:
            result = await evaluate_metric(
                session, user, code, days=93, period=period, at=at, timezone=timezone, object_kind=obj.code,
                metric_version=f"v{version}", group_by=[],
                **({"object_identity": object_identity} if object_identity is not None else {})
            )
            if str(result["version"]).lstrip("v") != str(version):
                raise unavailable("指标所选版本没有完整执行映射，不能借用当前版本口径")
            results[cache_key] = result
        series = {}
        for row in results[cache_key]["rows"]:
            series.setdefault(row["objectCode"], {})[row["date"]] = row["value"]
        values = {}
        for code_key, rows in series.items():
            try:
                values[code_key] = bucket_value(
                    rows, at=at, timezone=timezone, period=period, transform=transform
                )
            except Unavailable as exc:
                values[code_key] = str(exc)
        bindings[key] = (f"桶{len(bindings)}", values, f"{code} v{version} {period}/{transform}")
    return tree, bindings


async def bind_metrics(session, user, tree, obj, gov, at, timezone, *, object_identity=None, source_row=None):
    from app.modules.semantics.contracts import expand_rule
    tree = await expand_rule(session, tree, obj, user)
    tree, bindings = await bind_metric_values(session, user, tree, obj, at, timezone, object_identity=object_identity)
    from app.modules.dynamic.rule_functions import bind_rule_functions
    functions = await bind_rule_functions(session, user, tree)
    from app.modules.dynamic.rule_relations import bind_rule_relations
    relations = await bind_rule_relations(session, user, tree, obj, gov, source_row=source_row)
    return MetricExpression(tree, obj, gov, bindings, functions, relations)


async def validate_metric_calls(session, user, tree, obj):
    """Check fixed versions and per-object time mappings without evaluating business rows."""
    from sqlalchemy import select
    from app.common.auth import check_func
    from app.common.ontology import require_ontology_id
    from app.modules.static import metric_program
    from app.modules.static.metric_execution_contract import resolve_metric_revision
    from app.modules.static.metric_relation import _context, parse_relation_plan
    from app.modules.static.metric_trial import compile_metric, execution_bindings, parse_formula, program_details
    from app.modules.static.models import ObjectType

    tree, calls = metric_calls(tree, obj)
    if not calls:
        return tree
    check_func(user, "metrics", "view")
    checked = set()

    async def validate(metric):
        key = metric["id"], metric["version"]
        if key in checked:
            return
        checked.add(key)
        from app.modules.governance.policy import enforce
        from app.modules.static.lineage import identity
        await enforce(session, user, [identity("metric", metric["id"])], "aggregate", unmasked=True)
        plan = parse_relation_plan(metric)
        if plan is not None:
            context = await _context(session, user, metric)
            objects = [item.code for item in context["objects"].values()]
            if context["temporal"] is None or objects.count(obj.code) != 1:
                raise unavailable("关系指标须有明确时间字段和唯一规则对象身份映射")
        elif metric_program.is_program(parse_formula(metric["formula"])):
            details = await program_details(session, user, metric)
            if not details["hasTimeField"]:
                raise unavailable("指标时间桶需要全部引用指标具有明确时间字段")
            for reference, version in metric_program.references(parse_formula(metric["formula"])):
                child = await resolve_metric_revision(session, user, reference, version,
                                                      parent_contract=metric.get("executionContract"))
                await validate(child)
        else:
            objects = list(await session.scalars(select(ObjectType)))
            bound, _, temporal, _, _ = compile_metric(
                metric, objects, require_ontology_id(session), await execution_bindings(session, objects, metric), session,
            )
            if temporal is None or bound.object.code != obj.code:
                raise unavailable("指标时间桶需要明确时间字段和同一规则对象分组映射")
            if getattr(bound.governed, "storage_kind", None) == "elasticsearch":
                raise unavailable("Elasticsearch 原生指标尚不支持规则所需的唯一对象身份分组")
            if getattr(bound.governed, "binding", None) is None:
                from app.common.object_identity import primary_column
                primary_column(bound.object, bound.governed)

    from app.common.sql_guard import ensure_governed_tables
    session.info["composition_viewer"] = user
    await ensure_governed_tables(session)
    for node in calls:
        code, version = [n.value for n in node.args[:2]]
        await validate(await resolve_metric_revision(session, user, code, f"v{version}"))
    return tree
