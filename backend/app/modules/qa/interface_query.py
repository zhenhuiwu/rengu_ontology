"""Read one explicit interface through each member's existing authorized source adapter."""

from __future__ import annotations

import math
from contextlib import AsyncExitStack
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import ConfigDict, Field, model_validator
from sqlalchemy import and_, false, func, or_, select, true

from app.common.auth import CurrentUserDep, check_func, row_filter
from app.common.context import ViewContextDep, readonly_extra
from app.common.pagination import MAX_PAGE_SIZE
from app.common.row_filter import is_deny_all
from app.core.errors import AppError
from app.core.schema import ApiModel
from app.db.session import SessionDep
from app.modules.admin.api_keys import require_api_scope
from app.modules.qa import service as qa_service
from app.modules.qa.explore_api import ExploreIn, _bind, _bound, _governance_access, _safe_item, flags
from app.modules.qa.object_source import check_object_read
from app.modules.static.explorer import scalar_filter

router = APIRouter(tags=["object-interfaces"])


class InterfaceFilter(ApiModel):
    model_config = ConfigDict(extra="forbid")
    property_id: str = Field(min_length=1, max_length=64)
    op: Literal["eq", "ne", "gt", "gte", "lt", "lte", "in", "notIn", "isNull", "notNull"]
    value: Any = None

    @model_validator(mode="after")
    def explicit_comparison_value(self):
        if self.op not in ("isNull", "notNull") and "value" not in self.model_fields_set:
            raise ValueError("比较条件必须明确提供value；空值使用显式null或空值判断")
        return self


class InterfaceConditions(ApiModel):
    model_config = ConfigDict(extra="forbid")
    logic: Literal["and", "or"] = "and"
    items: list[InterfaceFilter | InterfaceConditions] = Field(min_length=1, max_length=50)


class InterfaceSort(ApiModel):
    model_config = ConfigDict(extra="forbid")
    property_id: str = Field(min_length=1, max_length=64)
    direction: Literal["asc", "desc"] = "asc"


class InterfaceAggregate(ApiModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
    op: Literal["count", "sum", "avg", "min", "max"]
    property_id: str | None = Field(None, min_length=1, max_length=64)


class InterfaceSearch(ApiModel):
    model_config = ConfigDict(extra="forbid")
    page: int = Field(1, ge=1)
    size: int = Field(10, ge=1, le=MAX_PAGE_SIZE)
    filters: list[InterfaceFilter] = Field(default_factory=list, max_length=50)
    where: InterfaceConditions | None = None
    sort: list[InterfaceSort] = Field(default_factory=list, max_length=5)
    group_by: list[str] = Field(default_factory=list, max_length=5)
    aggregates: list[InterfaceAggregate] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def bounded_conditions(self):
        def visit(node, depth=0):
            if depth > 6:
                raise ValueError("条件分组最多嵌套6层")
            return sum(visit(item, depth + 1) for item in node.items) if isinstance(node, InterfaceConditions) else 1
        if len(self.filters) + (visit(self.where) if self.where else 0) > 50:
            raise ValueError("最多50个筛选条件")
        if self.group_by and not self.aggregates:
            raise ValueError("分组查询须选择至少一项聚合")
        return self


def leaves(node):
    return [leaf for item in node.items for leaf in leaves(item)] if isinstance(node, InterfaceConditions) else [node]


def predicate_tree(node, mapping, bound, fields):
    if isinstance(node, InterfaceConditions):
        expressions = [predicate_tree(item, mapping, bound, fields) for item in node.items]
        return (and_ if node.logic == "and" else or_)(*expressions)
    api = mapping.get(node.property_id)
    if api is None:
        return true() if node.op == "isNull" or node.op == "eq" and node.value is None else false()
    return _predicate(bound.cols[api], node, fields[node.property_id]["type"])


def _invalid(message):
    raise AppError(message, code="INTERFACE_QUERY_INVALID", status_code=422)


def _literal(column, value, family, field):
    if value is None:
        return None
    if family == "number":
        if type(value) not in (int, float) or type(value) is float and not math.isfinite(value):
            _invalid(f"共享属性「{field}」需要有限数值")
    elif family == "boolean":
        if type(value) is not bool:
            _invalid(f"共享属性「{field}」需要布尔值")
    elif family in ("string", "date", "datetime"):
        if not isinstance(value, str) or len(value) > 2000 or "\x00" in value:
            _invalid(f"共享属性「{field}」需要合法字符串或日期")
    else:
        _invalid(f"共享属性「{field}」不支持标量筛选")
    if family in ("date", "datetime"):
        return _bound(value, "timestamp" if family == "datetime" else "date", False, field)[0]
    return scalar_filter(column, value, field) if column is not None else value


def _predicate(column, condition, family):
    op, value, field = condition.op, condition.value, condition.property_id
    if op in ("isNull", "notNull"):
        if value is not None:
            _invalid("空值判断不能另外提供比较值")
        return column.is_(None) if op == "isNull" else column.is_not(None)
    if op in ("in", "notIn"):
        if not isinstance(value, list) or not 1 <= len(value) <= 100 or any(v is None for v in value):
            _invalid("属于/不属于需要1至100个非空值；空值请使用空值判断")
        values = [_literal(column, item, family, field) for item in value]
        return column.in_(values) if op == "in" else column.not_in(values)
    parsed = _literal(column, value, family, field)
    if op in ("gt", "gte", "lt", "lte") and (parsed is None or family not in ("number", "date", "datetime")):
        _invalid("大小比较仅支持非空数值或时间")
    return {"eq": lambda: column == parsed, "ne": lambda: column != parsed,
            "gt": lambda: column > parsed, "gte": lambda: column >= parsed,
            "lt": lambda: column < parsed, "lte": lambda: column <= parsed}[op]()


def validate_filters(filters, fields, canonical_type):
    for condition in filters:
        if condition.property_id not in fields:
            _invalid("筛选必须使用当前接口声明的共享属性")
        family = canonical_type(fields[condition.property_id]["type"])
        if family in ("json", "array"):
            _invalid("JSON或数组属性只能读取，不能用于标量筛选")
        if condition.op in ("isNull", "notNull"):
            if condition.value is not None:
                _invalid("空值判断不能另外提供比较值")
            continue
        values = condition.value if condition.op in ("in", "notIn") else [condition.value]
        if not isinstance(values, list) or not 1 <= len(values) <= 100:
            _invalid("属于/不属于需要1至100个比较值")
        for value in values:
            _literal(None, value, family, condition.property_id)
            if condition.op in ("in", "notIn") and value is None:
                _invalid("集合筛选不能包含空值，请使用空值判断")
            if condition.op in ("gt", "gte", "lt", "lte") and (value is None or family not in ("number", "date", "datetime")):
                _invalid("大小比较仅支持非空数值或时间")


@router.post("/interfaces/{id}/search", dependencies=[Depends(require_api_scope("objects:read"))],
             summary="按共享属性合同读取所有已授权实现对象", openapi_extra=readonly_extra("preview"))
async def search_interface(id: str, body: InterfaceSearch, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    async with AsyncExitStack() as readers:
        return await _search_interface(id, body, session, user, ctx, readers)


async def _search_interface(id, body, session, user, ctx, readers):
    from app.common.ontology import require_ontology_id
    from app.common.sql_guard import ensure_governed_tables, governed_tables
    from app.modules.interfaces.service import canonical_type, get_interface, interface_detail

    _, _, viewer = await qa_service.effective_viewer(session, user, ctx)
    check_object_read(viewer)
    check_func(viewer, "object-search", "view")
    if ctx.ver:
        _invalid("历史接口绑定不能用于当前数据读取，请切换当前版本")
    row = await get_interface(session, id)
    version = row.lock_version
    from app.modules.versioning.repo import ReleaseRepo
    release = await ReleaseRepo(session).latest_metadata()
    release_id = release.id if release else 0
    contract = await interface_detail(session, id)
    fields = {p["id"]: p for p in contract["resolvedProperties"]}
    conditions = [*body.filters, *(leaves(body.where) if body.where else [])]
    validate_filters(conditions, fields, canonical_type)
    from app.modules.qa.interface_results import _can_pushdown_pg, materialize, validate_query
    query_keys = validate_query(body, fields)
    await ensure_governed_tables(session)
    governed = governed_tables(require_ontology_id(session), session)
    segments, sources = [], []
    filterable = {key: True for key in fields}
    sortable = {key: True for key in fields}
    for implementation in sorted(contract["implementations"], key=lambda value: value["objectType"]):
        code, mapping = implementation["objectType"], implementation["mapping"]
        if is_deny_all(await row_filter(viewer, code)):
            continue
        bindings = [g for g in governed.values() if g.object_type == code and not g.inherit]
        if len(bindings) != 1:
            raise AppError("接口实现对象缺少唯一可用的数据绑定", code="INTERFACE_BINDING_UNAVAILABLE", status_code=409,
                           details={"objectType": code})
        _, bound = await _bind(session, code, allow_dm=True)
        if bound is None:
            raise AppError("接口实现对象尚未接入数据", code="INTERFACE_BINDING_UNAVAILABLE", status_code=409,
                           details={"objectType": code})
        if any(api not in bound.out for api in mapping.values()):
            raise AppError("接口映射属性当前不可读取，请更新映射或数据授权", code="INTERFACE_BINDING_UNAVAILABLE", status_code=409,
                           details={"objectType": code})
        primary = [key for key in bound.out if bound.cols[key].compare(bound.id_col)]
        projection = list(dict.fromkeys([*mapping.values(), *primary]))
        filter_keys = {mapping[key]: None for key in {*query_keys, *(c.property_id for c in conditions)} if key in mapping}
        await _governance_access(session, viewer, bound, ExploreIn(filters=filter_keys), property_keys=projection)
        if body.aggregates:
            from app.modules.governance.policy import enforce
            from app.modules.static.lineage import identity
            aggregated = {*body.group_by, *(item.property_id for item in body.aggregates)}
            resources = [identity("object", code), *[identity("property", code, mapping[key])
                         for key in aggregated if key in mapping]]
            await enforce(session, viewer, resources, "aggregate", unmasked=True)
        bound.check([mapping[c.property_id] for c in conditions if c.property_id in mapping], "筛选")
        bound.check([mapping[c.property_id] for c in body.sort if c.property_id in mapping], "排序")
        for key, api in mapping.items():
            filterable[key] = filterable[key] and flags(bound.props[api])["filterable"]
            sortable[key] = sortable[key] and flags(bound.props[api])["sortable"]
        stmt = await bound.stmt(viewer)
        for condition in body.filters:
            stmt = stmt.where(predicate_tree(condition, mapping, bound, fields))
        if body.where:
            stmt = stmt.where(predicate_tree(body.where, mapping, bound, fields))
        if not getattr(bound.source, "is_elasticsearch", False):
            stmt = stmt.order_by(bound.id_col)
        reader = await readers.enter_async_context(bound.read(session))
        segments.append((code, mapping, bound, stmt, reader))
        sources.append({"objectType": code, **(getattr(bound.source, "source_metadata", None)
                                              or getattr(bound.source, "mirror_metadata", None) or {})})
    cross_source = len(segments) > 1 and not _can_pushdown_pg(segments, fields, query_keys)
    if body.sort or body.aggregates or cross_source:
        result = await materialize(session, viewer, body, fields, segments)
        for column in result["columns"]:
            column["filterable"] = bool(segments) and filterable.get(column["key"], False)
            column["sortable"] = bool(segments) and sortable.get(column["key"], True)
        await session.refresh(row)
        current_release = await ReleaseRepo(session).latest_metadata()
        if row.lock_version != version or (current_release.id if current_release else 0) != release_id:
            raise AppError("接口在查询期间已变化，请刷新后重试", code="VERSION_CONFLICT", status_code=409)
        from app.modules.data.external_mirror import display_source_metadata, read_consistency
        sources = [{"objectType": code, **(getattr(reader, "source_metadata", None) or source)} for (code, _, _, _, reader), source in zip(segments, sources, strict=True)]
        if result.get("executionEngine") == "duckdb":
            from app.modules.ontology_algebra.federated import sources_complete

            complete = sources_complete(sources, [segment[2] for segment in segments])
            result.update(sourceComplete=complete, totalExact=complete)
        return {**result, "interfaceId": id, "interfaceVersion": version,
                "sources": [display_source_metadata(source) for source in sources], "consistency": read_consistency(sources)}
    counts = [int((await reader.execute(select(func.count()).select_from(stmt.order_by(None).subquery()))).scalar_one())
              for _, _, _, stmt, reader in segments]
    total = sum(counts)
    page = min(body.page, max(1, -(-total // body.size)))
    offset, remaining, items = (page - 1) * body.size, body.size, []
    for (code, mapping, bound, stmt, reader), count in zip(segments, counts, strict=True):
        if offset >= count:
            offset -= count
            continue
        take = min(remaining, count - offset)
        rows = (await reader.execute(stmt.offset(offset).limit(take))).mappings().all()
        if len(rows) != take:
            raise AppError("来源数据在分页期间已变化，请刷新后重试", code="INTERFACE_DATA_CHANGED", status_code=409)
        for record in rows:
            item = await _safe_item(session, viewer, bound, record)
            items.append({"objectType": code, "id": item["id"],
                          "values": {key: item["values"].get(mapping.get(key)) for key in fields}})
        remaining -= len(rows)
        offset = 0
        if not remaining:
            break
    await session.refresh(row)
    current_release = await ReleaseRepo(session).latest_metadata()
    if row.lock_version != version or (current_release.id if current_release else 0) != release_id:
        raise AppError("接口在查询期间已变化，请刷新后重试", code="VERSION_CONFLICT", status_code=409)
    from app.modules.data.external_mirror import display_source_metadata, read_consistency
    sources = [{"objectType": code, **(getattr(reader, "source_metadata", None) or source)} for (code, _, _, _, reader), source in zip(segments, sources, strict=True)]
    return {"interfaceId": id, "interfaceVersion": version, "items": items, "total": total, "page": page, "size": body.size,
            "columns": [{"key": key, "title": field["name"], "type": field["type"],
                         "filterable": bool(segments) and filterable[key], "sortable": bool(segments) and sortable[key]} for key, field in fields.items()],
            "sources": [display_source_metadata(source) for source in sources], "consistency": read_consistency(sources)}
