"""Read and recheck contributor identities from the original metric grain queries."""

import hashlib
import json
from datetime import date
from typing import Literal

from pydantic import ConfigDict, Field, JsonValue, model_validator
from sqlalchemy import String, cast, func, select
from sqlglot import exp, parse_one

from app.core import clock
from app.core.errors import Forbidden, NotFound
from app.core.schema import ApiModel
from app.modules.qa.metric_query import MetricQueryIn
from app.modules.qa.readonly import shared_local_reads
from app.modules.static import metric_program
from app.modules.static.metric_execution_contract import resolve_metric_revision
from app.modules.static.metric_relation import _expression, _measure_grain, read_relation_statement
from app.modules.static.metric_trial import evaluate_metric
from app.modules.versioning.repo import ReleaseRepo


class DrilldownRow(ApiModel):
    model_config = ConfigDict(extra="forbid")
    date: str = Field(min_length=1, max_length=64)
    object_code: str | None = Field(None, min_length=1, max_length=512)
    dimensions: dict[str, JsonValue] = Field(default_factory=dict, max_length=6)

    @model_validator(mode="after")
    def scalar_dimensions(self):
        if any(not key or len(key) > 260 or isinstance(value, (dict, list)) for key, value in self.dimensions.items()):
            raise ValueError("指标行维度必须使用原显示行的标量值")
        return self


class SemanticPredicate(ApiModel):
    model_config = ConfigDict(extra="forbid")
    column: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
    op: Literal["eq", "neq", "gt", "gte", "lt", "lte"]
    value: str | int | float | bool


class SemanticDrillIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=128)
    group_by: list[str] = Field(default_factory=list, max_length=7)
    where: list[str] = Field(default_factory=list, max_length=64)
    predicates: list[SemanticPredicate] | None = Field(None, max_length=64)

    @model_validator(mode="after")
    def bounded_scope(self):
        if any(not item or len(item) > 4096 for item in [*self.group_by, *self.where]):
            raise ValueError("指标语义筛选过长")
        return self


_COMPARISONS = {node.key: node for node in (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)}


def compiled_predicates(where):
    """Keep the precise window injected after the standard metric compiler ran."""
    if where is None:
        return []
    pending, result = [where.this], []
    while pending:
        node = pending.pop()
        if isinstance(node, exp.Paren):
            pending.append(node.this)
            continue
        if isinstance(node, exp.And):
            pending.extend([node.expression, node.this])
            continue
        if node.key not in _COMPARISONS or not isinstance(node.this, exp.Column):
            return None
        value = node.expression
        if isinstance(value, exp.Neg) and isinstance(value.this, exp.Literal) and not value.this.is_string:
            scalar = "-" + value.this.this
        elif isinstance(value, (exp.Literal, exp.Boolean)):
            scalar = value.this
        else:
            return None
        result.append({"column": node.this.name, "op": node.key, "value": scalar})
    return result if len(result) <= 64 else None


class DrilldownQuery(MetricQueryIn):
    semantic: SemanticDrillIn | None = None


class DrilldownIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    query: DrilldownQuery
    row: DrilldownRow
    component: str | None = Field(None, pattern=r"^m-[a-f0-9]{24}$")
    execution_id: str | None = Field(None, min_length=1, max_length=36)
    page: int = Field(1, strict=True, ge=1)
    size: int = Field(20, strict=True, ge=1, le=100)


def dimension_key(dimensions):
    return json.dumps(dimensions, sort_keys=True, ensure_ascii=False, default=str)


def row_key(row, types):
    from app.modules.qa.federated_query import _typed

    dimensions = tuple(
        (key, _typed(value, types[key]) if key in types else value)
        for key, value in sorted((row.get("dimensions") or {}).items())
    )
    return str(row["date"]), row.get("objectCode"), dimensions


def measure_roles(node, role):
    if isinstance(node, exp.Column):
        return {(node.name, role)}
    if isinstance(node, exp.Div):
        left, right = ("numerator", "denominator") if role == "value" else (role, role)
        return measure_roles(node.this, left) | measure_roles(node.expression, right)
    return {item for child in node.iter_expressions() for item in measure_roles(child, role)}


ROLE_ORDER = {"numerator": 0, "denominator": 1, "value": 2}


def programs(trace, node, dates, object_code, dimensions, extra=0, role="value", path=(), label=""):
    """Follow the evaluated operand paths, including the precise comparison buckets."""
    points = trace["values"].get((id(node), extra))
    if isinstance(points, dict):
        dates = {day for day in dates if points.get((day, object_code, dimensions)) is not None}
    if not dates:
        return
    name, args = metric_program.function_name(node), metric_program.arguments(node)
    if name == "METRIC":
        reference, version = (arg.this for arg in args)
        yield trace["children"][(reference, version, extra)], dates, role, (*path, reference, version), label
    elif name in metric_program.WINDOWS:
        period = trace["period"]
        size = metric_program.window_size(name, args, period)
        padding = extra + metric_program.window_padding(name, size, period)
        if name in metric_program.LAG_WINDOWS:
            if name != "PREV":
                yield from programs(trace, args[0], dates, object_code, dimensions, padding, role,
                                    (*path, "current"), "当前期")
            previous = {prior.isoformat() for day in dates
                        if (prior := metric_program.previous_bucket(name, date.fromisoformat(day), period, size)) is not None}
            yield from programs(trace, args[0], previous, object_code, dimensions, padding, role,
                                (*path, "previous"), "对照期")
        else:
            evaluated = trace["values"][(id(args[0]), padding)]
            windows = [(trace["start"] if name == "RUNNING_SUM" else
                        metric_program.shift(date.fromisoformat(day), -(size - 1), period), date.fromisoformat(day))
                       for day in dates]
            selected = {day for day, code, group in evaluated if code == object_code and group == dimensions
                        and any(start <= date.fromisoformat(day) <= stop for start, stop in windows)}
            yield from programs(trace, args[0], selected, object_code, dimensions, padding, role, (*path, "window"), "窗口")
    elif name == "COALESCE":
        unresolved = set(dates)
        for index, child in enumerate(args):
            value = trace["values"][(id(child), extra)]
            selected = ({day for day in unresolved if value.get((day, object_code, dimensions)) is not None}
                        if isinstance(value, dict) else unresolved.copy() if value is not None else set())
            yield from programs(trace, child, selected, object_code, dimensions, extra, role, (*path, index), label)
            unresolved -= selected
    elif isinstance(node, exp.Div):
        left, right = ("numerator", "denominator") if role == "value" else (role, role)
        yield from programs(trace, node.this, dates, object_code, dimensions, extra, left, (*path, 0), label)
        yield from programs(trace, node.expression, dates, object_code, dimensions, extra, right, (*path, 1), label)
    else:
        children = args if name else node.iter_expressions()
        for index, child in enumerate(children):
            yield from programs(trace, child, dates, object_code, dimensions, extra, role, (*path, index), label)


def contributor_parts(trace, dates, selected, *, role="value", path=(), label=""):
    if "tree" in trace:
        dimensions = dimension_key(selected.get("dimensions") or {})
        for child, child_dates, child_role, child_path, child_label in programs(
            trace, trace["tree"].expressions[0], dates, selected.get("objectCode"), dimensions, role=role, path=path, label=label,
        ):
            yield from contributor_parts(child, child_dates, selected, role=child_role, path=child_path, label=child_label)
        return
    context = trace["context"]
    roles = measure_roles(_expression(trace["formula"]), role)
    labels = {"numerator": "分子", "denominator": "分母"}
    metric = trace["metric"]
    for measure in context["measures"]:
        for kind in sorted({kind for name, kind in roles if name == measure["id"]}):
            for index, alias in enumerate(measure["grain"]):
                obj = context["objects"][alias]
                key = json.dumps([*path, metric["id"], metric["version"], measure["id"], kind, alias], ensure_ascii=False)
                public = {"id": "m-" + hashlib.sha256(key.encode()).hexdigest()[:24], "objectType": obj.code,
                          "label": " · ".join(filter(None, (labels.get(kind), label,
                              (metric.get("name") or metric["id"]) if len(context["measures"]) == 1
                              else (measure.get("expression") or measure["id"]), obj.display_name))),
                          "role": kind}
                yield public, trace, measure, index, dates


def contributor_statement(part, selected, ids=None):
    _, trace, measure, index, dates = part
    context, groups = trace["context"], trace["groups"]
    cohort, _ = _measure_grain(context, measure, groups, trace["conditions"], trace["temporal"])
    from app.modules.qa.federated_query import _typed

    dimensions = {dimension["id"]: dimension["type"] for dimension in context["dimensions"]}
    filters = [cohort.c.g0.in_(sorted(dates)), cohort.c.v.is_not(None)]
    for position, key in enumerate(trace["group_by"], start=1):
        filters.append(cohort.c[f"g{position}"].is_not_distinct_from(
            _typed(selected["dimensions"][key], dimensions[key])))
    if trace["object_alias"] is not None:
        filters.append(cohort.c[f"g{len(groups) - 1}"] == selected["objectCode"])
    identity = cohort.c[f"k{index}"]
    aggregations = {"min": func.min, "max": func.max}
    if extreme := aggregations.get(measure["aggregation"]):
        filtered = select(*cohort.c, extreme(cohort.c.v).over(
            partition_by=[cohort.c[f"g{position}"] for position in range(len(groups))]
        ).label("extreme")).where(*filters).subquery()
        identity = filtered.c[f"k{index}"]
        filters = [filtered.c.v == filtered.c.extreme]
    if ids is not None:
        filters.append(cast(identity, String).in_(ids))
    return select(identity.label("object_id")).where(*filters).distinct().cte()


async def display_objects(session, user, object_type, ids, *, release_version=None, as_of=None, retained=None,
                          identity_only=False):
    if not ids:
        return [], []
    from app.modules.governance.catalog import filter_catalog
    from app.modules.governance.policy import mask_properties
    from app.modules.qa.explore_api import _bind, _governance_access, _safe_item
    from app.modules.qa.object_source import object_definition, primary_property

    if retained is not None:
        _, trace, measure, index, _ = retained
        context = trace["context"]
        alias = measure["grain"][index]
        obj, source, pk = context["objects"][alias], context["aliases"][alias], context["primary"][alias]
        primary = primary_property(obj)
        fields = {prop.api_name: prop for prop in obj.properties
                  if not prop.is_sensitive and prop.visibility != "hidden" and not prop.transform}
        visible = await filter_catalog(session, user, {"objects": [
            {"id": object_type, "properties": [{"api": key} for key in fields]},
        ]})
        grants = {prop["api"]: prop.get("governanceMask", "none") for item in visible["objects"] for prop in item["properties"]}
        if primary is None or grants.get(primary.api_name) != "none":
            raise Forbidden("当前身份无法读取贡献对象的主键")
        binding = {key: next((col for col in (key, fields[key].backing_column, fields[key].source_column)
                              if isinstance(col, str) and col in source.c), None)
                   for key in grants}
        keys = [key for key, col in binding.items() if col is not None]
        statement = select(pk.label("__id"), *(source.c[binding[key]].label(key) for key in keys)
                           ).where(pk.in_(ids))
        projected = await read_relation_statement(session, user, context, statement, trace["timezone"])
        title = next((prop.api_name for prop in obj.properties if prop.is_title), None)
        items = []
        for row in projected:
            values = await mask_properties(session, user, object_type, {key: row[key] for key in keys})
            items.append({"id": str(row["__id"]), "title": str(values.get(title) or row["__id"]), "values": values})
    else:
        obj, bd = await _bind(session, object_type, allow_dm=True, as_of=as_of)
        if bd is None:
            raise NotFound("贡献对象没有当前可读取的数据源")
        fields = bd.props
        candidate_keys = bd.out
        if release_version:
            original = await object_definition(session, object_type, release_version)
            original_fields = {prop.api_name: prop for prop in original.properties
                               if not prop.is_sensitive and prop.visibility != "hidden"}
            candidate_keys = [key for key in candidate_keys if key in original_fields
                              and fields[key].data_type == original_fields[key].data_type
                              and fields[key].source_column == original_fields[key].source_column]
        visible = await filter_catalog(session, user, {"objects": [
            {"id": object_type, "properties": [{"api": key} for key in candidate_keys]},
        ]})
        grants = {prop["api"]: prop.get("governanceMask", "none") for item in visible["objects"] for prop in item["properties"]}
        primary_keys = [key for key, grant in grants.items() if bd.cols[key].compare(bd.id_col) and grant == "none"]
        if not primary_keys:
            raise Forbidden("当前身份无法读取贡献对象的主键")
        keys = primary_keys if identity_only else list(grants)
        await _governance_access(session, user, bd, property_keys=keys)
        statement = (await bd.stmt(user)).where(bd.id_col.in_([bd.id_value(str(value)) for value in ids]))
        async with bd.read(session) as reader:
            projected = (await reader.execute(statement)).mappings().all()
        items = [await _safe_item(session, user, bd, row) for row in projected]
    by_id = {item["id"]: item for item in items}
    ordered = [by_id[str(value)] for value in ids if str(value) in by_id]
    return ordered, [{"key": key, "title": fields[key].display_name, "type": fields[key].data_type} for key in keys]


async def semantic_contributors(session, user, metric, body, release_version, historical, ids):
    """Recompile the same published MetricFlow descriptor and keep its guarded row scope."""
    from app.common.metricflow_engine import METRIC_TIME, _Manifest, _filter_sql, compile_query
    from app.common.sql_guard import run_guarded
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity
    from app.modules.static.metricflow_export import export_metricflow

    scope = body.query.semantic
    manifest = await export_metricflow(session, user, ver=release_version)
    models = _Manifest(manifest)
    definition = models.metric(scope.name)
    release = definition.get("config", {}).get("meta", {}).get("rengu", {})
    if (release.get("id"), release.get("version")) != (metric["id"], metric["version"]):
        raise NotFound("这份问答中的指标口径已变化，请重新查询")
    await enforce(session, user, [identity("metric", metric["id"])], "aggregate", unmasked=True)
    statement = parse_one(compile_query(manifest, [scope.name], scope.group_by, scope.where), read="postgres")
    dim_keys = set(scope.group_by) - {METRIC_TIME}
    if (body.row.object_code is not None or body.row.dimensions.keys() != dim_keys
            or METRIC_TIME not in scope.group_by and body.row.date != "当前"):
        raise NotFound("当前指标行的分组键不匹配")
    conditions = []
    for key in scope.group_by:
        dimension = next(item.this for item in statement.expressions if item.alias == key)
        value = (None if body.row.date == "无日期" else body.row.date) if key == METRIC_TIME else body.row.dimensions[key]
        conditions.append(exp.Is(this=dimension.copy(), expression=exp.Null()) if value is None
                          else exp.EQ(this=dimension.copy(), expression=exp.convert(value)))
    source = statement.copy()
    for condition in conditions:
        source = source.where(condition)
    if definition["type"] == "derived":
        parts = sorted(measure_roles(parse_one(definition["type_params"]["expr"], read="postgres"), "value"))
    else:
        parts = [(scope.name, "value")]
    components = []
    for name, role in parts:
        model, measure, predicate = models.simple(name)
        object_type = model["name"]
        pk = next(entity["expr"] for entity in model["entities"] if entity["type"] == "primary")
        part_key = json.dumps([metric["id"], metric["version"], name, role, object_type])
        component = {"id": "m-" + hashlib.sha256(part_key.encode()).hexdigest()[:24], "objectType": object_type,
                     "label": " · ".join(filter(None, ({"numerator": "分子", "denominator": "分母"}.get(role),
                                 models.metric(name).get("label"), model.get("label")))),
                     "role": role}
        components.append((component, pk, model, measure, predicate))
    components.sort(key=lambda part: ROLE_ORDER[part[0]["role"]])
    selected = next((part for part in components if part[0]["id"] == body.component), None) if body.component else components[0]
    if selected is None:
        raise NotFound("该贡献分项已更新，请刷新指标明细")
    component, pk, model, measure, predicate = selected
    if scope.predicates is not None:
        fields = {item["expr"] for item in model["dimensions"]} | {pk}
        if any(item.column not in fields for item in scope.predicates):
            raise NotFound("原指标时间范围使用的维度已变化")
        source.set("where", None)
        for item in scope.predicates:
            source = source.where(_COMPARISONS[item.op](this=exp.column(item.column, quoted=True),
                                                       expression=exp.convert(item.value)))
        for condition in conditions:
            source = source.where(condition)
    field = exp.column(measure["expr"], quoted=True)
    if predicate:
        source = source.where(_filter_sql(models, model, predicate))
    source = source.where(exp.Not(this=exp.Is(this=field.copy(), expression=exp.Null())))
    for key in ("group", "order", "limit"):
        source.set(key, None)
    if measure["agg"] in ("min", "max"):
        aggregate = exp.Min if measure["agg"] == "min" else exp.Max
        extreme = source.copy().select(aggregate(this=field.copy()), append=False).subquery()
        source = source.where(exp.EQ(this=field.copy(), expression=extreme))
    identity_col = exp.column(pk, quoted=True)
    if ids is not None:
        source = source.where(exp.In(this=exp.cast(identity_col.copy(), "text"),
                                     expressions=[exp.Literal.string(value) for value in ids]))
    members = source.select(exp.alias_(identity_col, "object_id"), append=False).distinct().subquery("metric_contributors")

    async def read(query):
        value = await run_guarded(await session.connection(), query.sql(dialect="postgres"), user, session=session)
        return value.mappings().all()

    if ids is None:
        total = int((await read(exp.select("COUNT(*) AS total").from_(members)))[0]["total"])
        page = min(body.page, max(1, -(-total // body.size)))
        rows = await read(exp.select("object_id").from_(members).order_by("object_id")
                          .offset((page - 1) * body.size).limit(body.size))
    else:
        rows = await read(exp.select("object_id").from_(members))
        total, page = len(rows), 1
    items, columns = await display_objects(session, user, component["objectType"],
        [row["object_id"] for row in rows], release_version=release_version if historical else None,
        identity_only=ids is not None)
    return {"metricId": metric["id"], "metricVersion": metric["version"], "component": component["id"],
            "objectType": component["objectType"], "components": [part[0] for part in components],
            "items": items, "columns": columns, "total": total, "page": page, "size": body.size,
            "historical": historical}


async def run_drilldown(session, user, metric_id, body, *, release_version=None, ids=None):
    from app.modules.qa.object_source import check_object_read

    check_object_read(user)
    query = body.query
    current = await ReleaseRepo(session).latest_metadata()
    release_version = release_version or query.release_version
    historical = bool(body.execution_id or query.as_of or release_version and (current is None or release_version != current.ver))
    if ids is not None and historical:
        raise Forbidden("历史指标贡献明细只读")
    as_of = query.as_of
    payload = None
    if body.execution_id:
        from app.modules.static.metric_execution_api import load_execution

        payload, _ = await load_execution(metric_id, body.execution_id, session, user)
        metric, params, as_of = payload["definition"], payload["params"], payload.get("asOf")
    else:
        metric = await resolve_metric_revision(session, user, metric_id, query.metric_version, release_ver=release_version)
        if query.semantic:
            if query.as_of is not None:
                raise NotFound("该问答口径未记录所选时间点的事实明细")
            async with shared_local_reads(session):
                return await semantic_contributors(session, user, metric, body, release_version, historical, ids)
        params = {"days": query.days, "period": query.period, "snapshot": query.snapshot,
                  "at": query.at or (None if query.snapshot else clock.now()),
                  "group_by": query.group_by, "filters": query.filters}
    trace = {}
    previous = {key: session.info.get(key) for key in ("metric_input_replay", "metric_read_as_of")}
    session.info["metric_read_as_of"] = as_of
    if payload:
        session.info["metric_input_replay"] = payload["inputs"]
    try:
        async with shared_local_reads(session):
            value = await evaluate_metric(session, user, metric["id"], _definition=metric, _drill=trace, **params)
            types = {dim["id"]: dim["type"] for dim in value.get("dimensions", [])}
            key = row_key(body.row.model_dump(by_alias=True), types)
            selected = next((row for row in value["rows"] if row_key(row, types) == key), None)
            if selected is None:
                raise NotFound("当前授权数据中没有这项指标结果，请刷新该数字后重新下钻")
            components = list(contributor_parts(trace, {str(selected["date"])}, selected))
            components.sort(key=lambda part: ROLE_ORDER[part[0]["role"]])
            selected_part = next((part for part in components if part[0]["id"] == body.component), None) if body.component else (
                components[0] if components else None
            )
            if body.component and selected_part is None:
                raise NotFound("该贡献分项已更新，请刷新指标明细")
            if selected_part is None:
                return {"metricId": metric["id"], "metricVersion": metric["version"], "components": [], "items": [],
                        "columns": [], "total": 0, "page": 1, "size": body.size, "historical": historical}
            component, leaf, *_ = selected_part
            cohort = contributor_statement(selected_part, selected, ids)

            async def read(statement):
                return await read_relation_statement(session, user, leaf["context"], statement, leaf["timezone"])

            if ids is None:
                total = int((await read(select(func.count().label("total")).select_from(cohort)))[0]["total"])
                page = min(body.page, max(1, -(-total // body.size)))
                rows = await read(select(cohort.c.object_id).order_by(cohort.c.object_id)
                                  .offset((page - 1) * body.size).limit(body.size))
            else:
                rows = await read(select(cohort.c.object_id))
                total, page = len(rows), 1
            items, columns = await display_objects(session, user, component["objectType"],
                [row["object_id"] for row in rows], release_version=release_version if historical else None, as_of=as_of,
                retained=selected_part if payload else None, identity_only=ids is not None)
            return {"metricId": metric["id"], "metricVersion": metric["version"], "component": component["id"],
                    "objectType": component["objectType"], "components": [part[0] for part in components],
                    "items": items, "columns": columns, "total": total, "page": page, "size": body.size,
                    "historical": historical}
    finally:
        for key, value in previous.items():
            if value is None:
                session.info.pop(key, None)
            else:
                session.info[key] = value


async def verify_contributors(session, user, metric_id, body, ids, *, release_version=None):
    """Authorize selected identities using the current exact governed cohort."""
    result = await run_drilldown(session, user, metric_id, body, release_version=release_version, ids=ids)
    if not result.get("objectType"):
        raise NotFound("所选指标分项已没有可操作的贡献对象")
    return result["objectType"], {item["id"] for item in result["items"]}
