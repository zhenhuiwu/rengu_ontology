"""Goal reads use the existing governed object, interface and metric services."""

from datetime import timedelta
from decimal import Decimal
from typing import Any, Literal

from pydantic import AwareDatetime, Field
from sqlalchemy import func, select

from app.common import source_read
from app.common.auth import check_func
from app.common.context import ViewContext
from app.core.errors import AppError
from app.modules.data.external_mirror import mirror_sources, read_consistency
from app.modules.qa import task_service
from app.modules.qa.explore_api import ExploreIn, _bind, _governance_access, _object_order, _out
from app.modules.qa.goal_contracts import Code, Input
from app.modules.qa.readonly import shared_local_reads


class Aggregate(Input):
    field: Code | None = None
    op: Literal["count", "countDistinct", "sum", "min", "max", "avg"] = "count"
    name: str = Field(default="value", pattern=r"^[A-Za-z][A-Za-z0-9_]{0,39}$")


class ObjectQuery(Input):
    object_type: Code
    kw: str = Field(default="", max_length=100)
    fields: list[Code] = Field(default_factory=list, max_length=64)
    filters: dict[str, Any] = Field(
        default_factory=dict,
        description="字段API到取值数组、{min,max}或{op,value}；op支持eq/ne/gt/gte/lt/lte/in/notIn/isNull/notNull。",
    )
    object_ids: list[Code] = Field(default_factory=list, max_length=10000)
    as_of: AwareDatetime | None = None
    page: int = Field(1, ge=1, strict=True)
    size: int = Field(50, ge=1, le=200, strict=True)
    sort: str | None = Field(None, max_length=65, description="属性API，前缀-表示倒序；仅用于非聚合明细")
    after_id: str | None = Field(None, min_length=1, max_length=128)
    group_by: list[Code] = Field(default_factory=list, max_length=5)
    aggregates: list[Aggregate] = Field(default_factory=list, max_length=10)


class RelationQuery(Input):
    id: Code
    mode: Literal["integrity", "navigate"] = "integrity"
    object_type: Code | None = None
    object_ids: list[Code] = Field(default_factory=list, max_length=2000)
    source_filters: dict[str, Any] = Field(
        default_factory=dict,
        description="可选：未传 objectIds 时，先对起点对象按此筛选条件形成对象集再沿关系遍历。",
    )
    source_kw: str = Field(default="", max_length=100)
    source_fields: list[Code] = Field(default_factory=list, max_length=64)
    fields: list[Code] = Field(default_factory=list, max_length=64)
    as_of: AwareDatetime | None = None
    direction: str | None = Field(default=None, pattern=r"^(forward|reverse)$")
    page: int = Field(default=1, ge=1, strict=True)
    related_page: int = Field(default=1, ge=1, strict=True)
    start_time: str | int | None = None
    end_time: str | int | None = None
    limit_per_target: int | None = Field(default=None, ge=1, le=200, strict=True)


async def relation(session, user, arguments):
    async with shared_local_reads(session):
        return await _relation(session, user, arguments)


async def _relation(session, user, arguments):
    from app.modules.qa import resource_catalog

    body = RelationQuery.model_validate(arguments)
    definition = await resource_catalog.definition(session, user, "relations", body.id)
    if definition.get("linkMode") in ("dynamic_es_index", "dynamic_iotdb_path"):
        from app.common.ontology import require_ontology_id
        from app.modules.data.dynamic_pointer import DynamicPointerSpec, resolve_dynamic_pointer_link
        from app.modules.static.models import DefStatus, LinkType

        oid = require_ontology_id(session)
        link_row = await session.scalar(
            select(LinkType).where(
                LinkType.ontology_id == oid,
                LinkType.code == body.id,
                LinkType.status == DefStatus.published,
            )
        )
        if link_row is None or not isinstance(getattr(link_row, "pointer_spec_json", None), dict):
            raise AppError("动态指针关系定义不可用", code="VALIDATION_FAILED", status_code=422)
        if body.object_type and body.object_type != link_row.from_code:
            raise AppError(f"动态指针关系须以源对象 {link_row.from_code} 作为起点", code="VALIDATION_FAILED", status_code=422)
        if not body.object_ids and not body.source_filters and not body.source_kw.strip():
            raise AppError("动态指针关系遍历需要明确的起点对象范围（objectIds 或 sourceFilters）", code="VALIDATION_FAILED", status_code=422)
        spec = DynamicPointerSpec.model_validate(link_row.pointer_spec_json)
        extra_props = [
            str(b["sourceProp"])
            for b in (spec.extra_filter_bindings or [])
            if isinstance(b, dict) and b.get("sourceProp")
        ]
        initial = await objects(
            session,
            user,
            {
                "objectType": link_row.from_code,
                **({"objectIds": body.object_ids} if body.object_ids else {}),
                **({"filters": body.source_filters} if body.source_filters else {}),
                **({"kw": body.source_kw} if body.source_kw.strip() else {}),
                "fields": list(dict.fromkeys([spec.source_pointer_prop, *extra_props, *body.source_fields])),
                "asOf": body.as_of,
                "page": body.page,
                "size": min(spec.max_targets_per_query * 2, 100),
            },
        )
        resolved = await resolve_dynamic_pointer_link(
            session,
            user,
            spec,
            initial.get("rows") or [],
            primary_key_prop=initial.get("primaryKey") or "id",
            start_time=body.start_time,
            end_time=body.end_time,
            limit_per_target=body.limit_per_target or 20,
        )
        return {
            "relationId": body.id,
            "mode": "navigate",
            "linkMode": definition["linkMode"],
            "pointerKind": resolved["pointerKind"],
            "resolvedTargets": resolved["resolvedTargets"],
            "root": initial,
            "rows": resolved["items"],
            "total": resolved["total"],
            "truncated": resolved["truncated"],
            "warnings": [*initial.get("warnings", []), *resolved.get("warnings", [])],
            "complete": bool(initial.get("complete")) and not resolved["truncated"],
            "observedAt": initial.get("observedAt"),
            "sources": initial.get("sources", []),
            "evidenceTier": f"dynamic_pointer_{spec.pointer_kind}",
        }
    same_endpoint = definition["from"] == definition["to"]
    if same_endpoint and body.object_type == definition["from"]:
        forward = body.direction != "reverse"
    elif body.object_type == definition["from"]:
        forward = True
    elif body.object_type == definition["to"]:
        forward = False
    else:
        raise AppError("请选择此关系的起点对象类型", code="VALIDATION_FAILED", status_code=422)
    target = definition["to"] if forward else definition["from"]
    left = definition["fromProp"] if forward else definition["toProp"]
    right = definition["toProp"] if forward else definition["fromProp"]
    if not body.object_ids and not body.source_filters and not body.source_kw.strip():
        raise AppError("关系遍历需要明确的起点对象范围（objectIds 或 sourceFilters）", code="VALIDATION_FAILED", status_code=422)
    initial = await objects(
        session,
        user,
        {
            "objectType": body.object_type,
            **({"objectIds": body.object_ids} if body.object_ids else {}),
            **({"filters": body.source_filters} if body.source_filters else {}),
            **({"kw": body.source_kw} if body.source_kw.strip() else {}),
            "fields": list(dict.fromkeys([left, *body.source_fields])),
            "asOf": body.as_of,
            "page": body.page,
            "size": 200,
        },
    )
    if initial.get("nextPage") is not None:
        # OBDA SQL Pushdown: when root exceeds 200 rows, unfold the relation in SQL without truncation!
        from app.modules.ontology_algebra.compiler import evaluate_object_set

        pushed = await evaluate_object_set(
            session,
            user,
            {
                "expression": {
                    "kind": "traverse",
                    "source": {
                        "kind": "filter",
                        "source": {"kind": "base", "objectType": body.object_type},
                        "objectIds": body.object_ids,
                        "filters": body.source_filters,
                        "kw": body.source_kw,
                    },
                    "relationId": body.id,
                    "direction": "forward" if forward else "reverse",
                },
                "fields": list(dict.fromkeys([right, *body.fields])),
                "page": body.related_page,
                "size": 200,
                "asOf": body.as_of,
            },
        )
        if pushed.get("sqlPushdown"):
            return {
                **pushed,
                "relationId": body.id,
                "mode": "navigate",
                "root": initial,
                "traversal": {
                    "fromType": body.object_type,
                    "fromField": left,
                    "relationId": body.id,
                    "relationVersion": definition["resourceVersion"],
                    "toType": target,
                    "toField": right,
                    **({"via": definition["via"]} if definition.get("via") else {}),
                },
                "rootNextPage": initial["nextPage"],
                "relatedNextPage": pushed["nextPage"],
            }

    values = [row[left] for row in initial["rows"] if row.get(left) is not None]
    if any(type(value) not in (str, int) for value in values) or len({type(value) for value in values}) > 1:
        raise AppError(
            "关系键类型不一致，无法可靠遍历", code="FEDERATED_RELATION_TYPE_MISMATCH", status_code=422
        )
    values = list(dict.fromkeys(values))
    via_sources = []
    via_incomplete = False
    if values and definition.get("via"):
        via_in = definition["viaFromProp"] if forward else definition["viaToProp"]
        via_out = definition["viaToProp"] if forward else definition["viaFromProp"]
        via_res = await objects(
            session,
            user,
            {
                "objectType": definition["via"],
                "fields": [via_in, via_out],
                "filters": {via_in: values},
                "asOf": body.as_of,
                "page": 1,
                "size": 200,
            },
        )
        via_sources = via_res["sources"]
        via_incomplete = not via_res["complete"]
        values = list(dict.fromkeys(row[via_out] for row in via_res["rows"] if row.get(via_out) is not None and type(row[via_out]) in (str, int)))
    if not values:
        return {
            "relationId": body.id,
            "mode": "navigate",
            "root": initial,
            "rows": [],
            "total": 0,
            "nextPage": None,
            "rootNextPage": initial["nextPage"],
            "relatedNextPage": None,
            "complete": initial["complete"] and not via_incomplete,
            "observedAt": initial["observedAt"],
            "sources": [*initial["sources"], *via_sources],
        }
    related = await objects(
        session,
        user,
        {
            "objectType": target,
            "fields": list(dict.fromkeys([right, *body.fields])),
            "filters": {right: values},
            "asOf": body.as_of,
            "page": body.related_page,
            "size": 200,
        },
    )
    return {
        **related,
        "relationId": body.id,
        "mode": "navigate",
        "root": initial,
        "traversal": {"fromType": body.object_type, "fromField": left,
                      "relationId": body.id, "relationVersion": definition["resourceVersion"],
                      "toType": target, "toField": right,
                      **({"via": definition["via"]} if definition.get("via") else {})},
        "rootNextPage": initial["nextPage"],
        "relatedNextPage": related["nextPage"],
        "complete": initial["complete"] and related["complete"] and not via_incomplete,
        "sources": [*initial["sources"], *via_sources, *related["sources"]],
    }


def provenance(session, *, complete=True):
    from app.core.config import get_settings

    snapshot = source_read.snapshot(session) or {}
    sources = snapshot.get("dataSources", [])
    warnings = []
    if any(s.get("cdc") and s["cdc"].get("phase") != "streaming" for s in mirror_sources(sources)):
        warnings.append({"code": "REALTIME_FRESHNESS_UNKNOWN", "message": "来源实时新鲜度未知"})
    return {
        "sourceRead": snapshot,
        "sources": sources,
        "consistency": read_consistency(sources),
        "warnings": warnings,
        "complete": complete,
        "observedAt": task_service.now().isoformat(),
        "timeZone": get_settings().display_tz,
    }


_FILTER_OP_ALIASES = {
    "=": "eq",
    "==": "eq",
    "!=": "ne",
    "<>": "ne",
    ">": "gt",
    ">=": "gte",
    "<": "lt",
    "<=": "lte",
    "not_in": "notIn",
    "is_null": "isNull",
    "is_not_null": "notNull",
    "not_null": "notNull",
}


def split_filters(filters):
    from app.modules.qa.interface_query import InterfaceFilter

    ordinary, conditions = {}, []
    for field, value in filters.items():
        if isinstance(value, dict) and "op" in value:
            if value.keys() - {"op", "value"}:
                raise AppError("筛选条件仅接受操作符和比较值", code="VALIDATION_FAILED", status_code=422)
            norm = dict(value)
            if isinstance(norm.get("op"), str):
                norm["op"] = _FILTER_OP_ALIASES.get(norm["op"].strip(), norm["op"].strip())
            if norm.get("op") in ("in", "notIn") and "value" in norm and not isinstance(norm["value"], list):
                norm["value"] = [norm["value"]] if norm["value"] is not None else []
            conditions.append(InterfaceFilter.model_validate({"propertyId": field, **norm}))
        elif value is None:
            conditions.append(InterfaceFilter.model_validate({"propertyId": field, "op": "isNull"}))
        elif isinstance(value, (str, int, float, bool)):
            conditions.append(InterfaceFilter.model_validate({"propertyId": field, "op": "eq", "value": value}))
        else:
            ordinary[field] = value
    return ordinary, conditions


def object_filter_type(kind):
    from app.modules.interfaces.service import canonical_type

    name = kind.strip().lower()
    if name in ("ref", "reference", "对象引用", "enumeration", "码表") or name.startswith("对象引用 ·"):
        return "string"
    return canonical_type(kind)


async def predicates(session, user, bound, conditions):
    from app.modules.governance.policy import enforce
    from app.modules.qa.interface_query import _predicate, validate_filters
    from app.modules.static.lineage import identity

    fields = {key: {"type": prop.data_type} for key, prop in bound.props.items()}
    validate_filters(conditions, fields, object_filter_type)
    await enforce(
        session,
        user,
        [identity("property", bound.code, c.property_id) for c in conditions],
        "filter",
        unmasked=True,
    )
    return [
        _predicate(bound.cols[c.property_id], c, object_filter_type(fields[c.property_id]["type"]))
        for c in conditions
    ]


async def objects(session, user, arguments, *, include_total=True):
    body = ObjectQuery.model_validate(arguments)
    check_func(user, "object-search", "view")
    _, bound = await _bind(session, body.object_type, as_of=body.as_of)
    if bound is None:
        raise AppError("对象尚未绑定可读取来源", code="DATA_NOT_CONFIGURED", status_code=422)
    from app.modules.qa.object_source import primary_property
    from app.modules.static.models import ObjectType

    obj = await session.scalar(select(ObjectType).where(ObjectType.code == body.object_type))
    primary = primary_property(obj)
    if primary is None:
        raise AppError("对象缺少明确主键", code="OBJECT_PRIMARY_KEY_REQUIRED", status_code=422)
    primary = primary.api_name
    if not include_total and (body.aggregates or body.page != 1 or body.sort != primary):
        raise AppError("无总数扫描仅用于按主键升序续读明细", code="VALIDATION_FAILED", status_code=422)
    fields = list(dict.fromkeys([primary, *(body.fields or [bound.title])]))
    fields = [f for f in fields if f]
    selected = list(dict.fromkeys([*fields, *body.group_by, *(a.field for a in body.aggregates if a.field)]))
    bound.check(selected, "查询字段")
    ordinary, advanced = split_filters(body.filters)
    request = ExploreIn(kw=body.kw, filters=ordinary, sort=body.sort, with_facets=False, as_of=body.as_of)
    bound.check(body.filters, "筛选")
    if body.sort:
        if body.aggregates:
            raise AppError("分组结果按分组字段排序，不能使用明细排序参数", code="VALIDATION_FAILED", status_code=422)
        bound.check([body.sort.removeprefix("-")], "排序")
    await _governance_access(
        session,
        user,
        bound,
        request,
        operation="aggregate" if body.aggregates else "read",
        property_keys=selected,
    )
    statement = bound.where(await bound.stmt(user), request)
    statement = statement.where(*await predicates(session, user, bound, advanced))
    if body.object_ids:
        statement = statement.where(bound.id_col.in_([bound.id_value(value) for value in body.object_ids]))
    if body.after_id is not None:
        if body.aggregates or body.page != 1 or body.sort != primary:
            raise AppError("对象游标仅用于主键升序的明细续读", code="VALIDATION_FAILED", status_code=422)
        statement = statement.where(bound.id_col > bound.id_value(body.after_id))
    if body.group_by and not body.aggregates:
        raise AppError("分组查询需要聚合项", code="VALIDATION_FAILED", status_code=422)
    if body.aggregates:
        expressions = [bound.cols[f].label(f) for f in body.group_by]
        if len({a.name for a in body.aggregates}) != len(body.aggregates) or set(body.group_by) & {
            a.name for a in body.aggregates
        }:
            raise AppError("聚合名称不能重复", code="VALIDATION_FAILED", status_code=422)
        for aggregate in body.aggregates:
            if aggregate.op != "count" and not aggregate.field:
                raise AppError("聚合项缺少字段", code="VALIDATION_FAILED", status_code=422)
            column = bound.cols[aggregate.field] if aggregate.field else None
            if aggregate.op == "countDistinct":
                expression = func.count(column.distinct())
            elif aggregate.op == "count" and column is None:
                expression = func.count()
            else:
                expression = getattr(func, aggregate.op)(column)
            expressions.append(expression.label(aggregate.name))
        statement = statement.with_only_columns(*expressions, maintain_column_froms=True).order_by(None)
        if body.group_by:
            statement = statement.group_by(*(bound.cols[f] for f in body.group_by)).order_by(
                *(bound.cols[f] for f in body.group_by)
            )
    else:
        statement = _object_order(
            statement.with_only_columns(
                *[bound.cols[f].label(f) for f in fields], maintain_column_froms=True
            ),
            bound,
            body.sort,
        )
    with source_read.capture(session):
        async with shared_local_reads(session), bound.read(session) as reader:
            total = None
            if body.aggregates and not body.group_by:
                # An ungrouped aggregate returns one result row even when its input is empty.
                total = 1
            elif include_total:
                total = (await reader.execute(select(func.count()).select_from(statement.order_by(None).subquery()))).scalar_one()
            rows = (
                (await reader.execute(statement.offset((body.page - 1) * body.size).limit(body.size if include_total else body.size + 1)))
                .mappings()
                .all()
            )
            more = body.page * body.size < total if total is not None else len(rows) > body.size
            rows = rows[:body.size]
            proof = provenance(session, complete=not more and body.page == 1 and body.after_id is None)
            from app.modules.qa.task_checks import _complete
            try:
                metadata = getattr(bound.source, "source_metadata", None) or {}
                sources = proof["sources"] or [metadata]
                if getattr(bound.source, "storage_kind", None) == "mirror" and not list(mirror_sources(sources)):
                    raise AppError("镜像来源缺少完整发布依据", code="QA_TASK_SOURCE_INCOMPLETE", status_code=409)
                _complete(sources)
                source_complete = True
            except AppError:
                source_complete = False
            proof["complete"] = proof["complete"] and source_complete
    values = [
        {
            key: str(value)
            if isinstance(value, Decimal)
            else _out(value, bound.props[key].data_type if key in bound.props else None)
            for key, value in row.items()
        }
        for row in rows
    ]
    from app.modules.qa.service import humanize_prop_label

    _op_cn = {
        "count": "计数",
        "countDistinct": "去重数",
        "sum": "合计",
        "avg": "均值",
        "min": "最小值",
        "max": "最大值",
    }
    agg_title_map = {
        a.name: (
            a.name
            if any("\u4e00" <= ch <= "\u9fff" for ch in (a.name or ""))
            else "记录数"
            if a.op == "count" and not a.field
            else f"{humanize_prop_label(a.field, bound.props[a.field].display_name)}（{_op_cn.get(a.op, a.op)}）"
            if a.field and a.field in bound.props
            else ("记录数" if a.op == "count" else _op_cn.get(a.op, a.name))
        )
        for a in body.aggregates
    }
    return {
        "objectType": body.object_type,
        "primaryKey": primary,
        "fieldTypes": {key: prop.data_type for key, prop in bound.props.items() if key in selected},
        "columns": [
            {
                "key": key,
                "title": humanize_prop_label(key, bound.props[key].display_name)
                if key in bound.props
                else agg_title_map.get(key, key),
            }
            for key in (
                list(values[0])
                if values
                else [a.name for a in body.aggregates]
                if body.aggregates
                else fields
            )
        ],
        "rows": values,
        "total": total,
        "totalExact": include_total,
        "sourceComplete": source_complete,
        "page": body.page,
        "size": body.size,
        "nextPage": body.page + 1 if more else None,
        "readMode": "historical" if body.as_of else "current",
        "asOf": body.as_of.isoformat() if body.as_of else None,
        **proof,
    }


async def collection_counts(session, user, object_type, query, match):
    body = ObjectQuery.model_validate({**query, "objectType": object_type})
    if body.after_id is not None:
        raise AppError("集合验收需要固定完整范围，不能使用明细游标", code="VALIDATION_FAILED", status_code=422)
    check_func(user, "object-search", "view")
    _, bound = await _bind(session, object_type, as_of=body.as_of)
    if bound is None:
        raise AppError("对象尚未绑定可读取来源", code="DATA_NOT_CONFIGURED", status_code=422)
    base_filters, base_conditions = split_filters(body.filters)
    match_filters, match_conditions = split_filters(match)
    bound.check([*body.filters, *match], "验收筛选")
    base_input = ExploreIn(kw=body.kw, filters=base_filters, with_facets=False, as_of=body.as_of)
    match_input = ExploreIn(filters=match_filters, with_facets=False, as_of=body.as_of)
    for request in (base_input, match_input):
        bound.check(request.filters, "筛选")
        await _governance_access(
            session, user, bound, request, operation="aggregate", property_keys=list(request.filters)
        )
    base = bound.where(await bound.stmt(user), base_input)
    base = base.where(*await predicates(session, user, bound, base_conditions))
    if body.object_ids:
        base = base.where(bound.id_col.in_([bound.id_value(value) for value in body.object_ids]))
    matched = bound.where(base, match_input)
    matched = matched.where(*await predicates(session, user, bound, match_conditions))
    with source_read.capture(session):
        async with shared_local_reads(session), bound.read(session) as reader:
            total = (await reader.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
            count = (await reader.execute(select(func.count()).select_from(matched.subquery()))).scalar_one()
            proof = provenance(session)
            if body.object_ids:
                identities = (await bound.stmt(user)).where(bound.id_col.in_(
                    [bound.id_value(value) for value in body.object_ids]))
                visible = (await reader.execute(select(func.count()).select_from(identities.subquery()))).scalar_one()
                if visible != len(set(body.object_ids)):
                    proof["complete"] = False
                    proof["warnings"] = [*proof.get("warnings", []), {
                        "code": "PARTIAL_VISIBILITY", "message": "部分固定目标不存在或不可见，不能缩小分母后宣布全部满足"}]
    return {"total": total, "matched": count, **proof}


async def metric(session, user, code, arguments, *, retain_query=False):
    from app.modules.qa.metric_query import MetricQueryIn, public_metric_rows
    from app.modules.static.metric_trial import evaluate_metric, metric_window

    body = MetricQueryIn.model_validate(arguments)
    check_func(user, "metrics", "view")
    at = body.at
    if retain_query and not body.snapshot and at is None:
        # Freeze the existing inclusive calendar window for later drilldown.
        at = metric_window(body.days)[3] - timedelta(microseconds=1)
    previous = session.info.get("metric_read_as_of")
    session.info["metric_read_as_of"] = body.as_of
    try:
        with source_read.capture(session):
            try:
                result = await evaluate_metric(
                    session,
                    user,
                    code,
                    ver=body.release_version,
                    metric_version=body.metric_version,
                    days=body.days,
                    period=body.period,
                    at=at,
                    snapshot=body.snapshot,
                    group_by=body.group_by,
                    filters=body.filters,
                )
            except AppError as error:
                if (body.group_by or body.filters) and "未声明关系分组合同" in error.message:
                    raise AppError(
                        "此指标为普通公式指标，不支持 groupBy/filters 分组或筛选；"
                        "请去掉 groupBy 和 filters 重新调用 query_metric 获取总体指标值，或改用 query_objects 查明细分组",
                        code="GOAL_TOOL_ARGUMENTS",
                        status_code=422,
                    ) from None
                raise
            proof = provenance(session)
    finally:
        session.info["metric_read_as_of"] = previous
    rows = result.get("rows", [])
    start = (body.page - 1) * body.size
    proof["warnings"] = [*result.get("warnings", []), *proof["warnings"]]
    if not proof["sources"]:
        proof["sources"] = result.get("sources", result.get("dataSources", []))
    from app.modules.qa.task_checks import _complete

    try:
        _complete(proof["sources"])
        source_complete = result.get("sourceComplete") is not False
    except AppError:
        source_complete = False
    page_rows = rows[start : start + body.size]
    retained = {}
    if retain_query:
        query = body.model_dump(mode="json", by_alias=True, exclude_none=True)
        defaults = [dimension["id"] for dimension in result.get("dimensions", [])]
        groups = body.group_by if body.group_by is not None else (result.get("execution") or {}).get("groupBy", defaults)
        query.update(metricVersion=result["definitionVersion"], groupBy=groups, filters=body.filters or {})
        if body.snapshot:
            query.pop("days")
        else:
            query["at"] = at.isoformat()
        retained["exactMetricQuery"] = query
        page_rows = public_metric_rows(page_rows)
    return {
        **result,
        "rows": page_rows,
        "total": len(rows),
        "page": body.page,
        "size": body.size,
        "nextPage": body.page + 1 if start + body.size < len(rows) else None,
        **proof,
        "sourceComplete": source_complete,
        "complete": source_complete and result.get("complete") is not False and len(rows) <= body.size and body.page == 1,
        **retained,
    }


async def object_set(session, user, arguments):
    from app.modules.ontology_algebra.compiler import evaluate_object_set

    async with shared_local_reads(session):
        return await evaluate_object_set(session, user, arguments)


async def interface(session, user, code, arguments):
    from app.modules.qa.interface_query import InterfaceSearch, search_interface

    with source_read.capture(session):
        result = await search_interface(
            code, InterfaceSearch.model_validate(arguments), session, user, ViewContext()
        )
        proof = provenance(session)
    total = result.get("total")
    rows = result.get("items", result.get("rows", []))
    proof["sources"] = result.get("sources") or proof["sources"]
    proof["warnings"] = [*result.get("warnings", []), *proof["warnings"]]
    return {
        **result,
        **proof,
        "consistency": result.get("consistency") or proof["consistency"],
        "nextPage": result["page"] + 1
        if type(total) is int and result["page"] * result["size"] < total
        else None,
        "complete": type(total) is int and total <= len(rows),
    }
