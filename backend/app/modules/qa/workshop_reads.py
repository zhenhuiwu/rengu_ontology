"""Page-scoped table and action membership reads under the current viewer."""
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import ConfigDict, Field, ValidationError
from sqlalchemy import func

from app.common.auth import CurrentUserDep, check_func, require_func
from app.common.context import ViewContextDep, readonly_extra
from app.core.errors import AppError, Forbidden, NotFound
from app.core.schema import ApiModel
from app.db.session import SessionDep
from app.modules.delivery import collections
from app.modules.governance.catalog import filter_catalog
from app.modules.governance.policy import mask_properties
from app.modules.ontology_algebra.compiler import evaluate_object_set
from app.modules.qa import service
from app.modules.qa.explore_api import ExploreIn, _bind, _governance_access, _object_order, _safe_item, keyword_fallback
from app.modules.qa.goal_reads import predicates, split_filters
from app.modules.qa.object_source import primary_property
from app.modules.qa.readonly import shared_local_reads
from app.modules.qa.workshop_config import check_filters
from app.modules.qa.workshop_history import WorkshopHistory, WorkshopHistoryUnavailable, history_gap
from app.modules.versioning.repo import ReleaseRepo

router = APIRouter(dependencies=[Depends(require_func("qa-pages", "view"))])


class TableQuery(ApiModel):
    model_config = ConfigDict(extra="forbid")
    kw: str = Field("", max_length=100, pattern=r"^[^\x00]*$")
    filters: dict[str, Any] = Field(default_factory=dict, max_length=64)
    sort: str | None = Field(None, max_length=65)
    page: int = Field(1, ge=1)
    size: int = Field(20, ge=1, le=100)
    object_id: str | None = Field(None, min_length=1, max_length=512)
    include_pending_overlay: bool = False


async def read_table(session, user, config, body, *, identity_only=False, history=None):
    check_func(user, "object-search", "view")
    code = config["objectType"]
    obj, binding = (await history.bind(session, user, code) if history is not None else
                    await _bind(session, code, allow_dm=True))
    primary = primary_property(obj)
    if not binding or not primary:
        raise AppError("主表缺少可读取的数据源或主键", code="DATA_NOT_CONFIGURED", status_code=422)
    pk = primary.api_name
    props = [{"api": key, "type": binding.props[key].data_type, "filterable": binding.props[key].filterable,
              "sortable": binding.props[key].sortable, "pk": key == pk} for key in binding.out]
    visible = await filter_catalog(session, user, {"objects": [{"id": code, "properties": props}]})
    fields = [p["api"] for item in visible["objects"] for p in item["properties"]]
    if not any(prop["api"] == pk and prop.get("governanceMask", "none") == "none"
               for item in visible["objects"] for prop in item["properties"]):
        raise Forbidden("当前身份无法读取主表主键")
    visible_object = visible["objects"][0]
    saved_filters = config.get("filters", {})
    if history is not None and saved_filters.keys() - binding.cols.keys():
        raise WorkshopHistoryUnavailable("该版本缺少操作页预设筛选使用的属性")
    check_filters(saved_filters, visible_object)
    check_filters(body.filters, visible_object)
    if body.sort and not any(p["api"] == body.sort.removeprefix("-") and p["sortable"]
                             and p.get("governanceMask", "none") == "none" for p in visible_object["properties"]):
        raise AppError("当前字段不能用于排序", code="VALIDATION_FAILED", status_code=422)
    # Saved constraints and interactive constraints are conjunctive even when they use the same field.
    constraints = [
        (config.get("kw", ""), config.get("filters", {}), config.get("objectIds", [])),
        (body.kw, body.filters, [body.object_id] if body.object_id is not None else []),
    ]
    pending = body.include_pending_overlay and history is None and not identity_only
    pending_rows = []
    if config.get("expression"):
        extra = [{"kw": kw, "filters": filters, "objectIds": ids} for kw, filters, ids in constraints
                 if kw or filters or ids]
        value = await evaluate_object_set(session, user, {"expression": config["expression"],
            "sort": body.sort, "page": body.page, "size": body.size, "asOf": history.as_of if history else None,
            "includePendingOverlay": pending},
            projection_fields=[pk] if identity_only else fields, selection_filters=extra, history=history)
        if value.get("objectType") != code:
            raise AppError("当前关系已改变操作页的结果对象类型", code="WORKSHOP_SOURCE_CHANGED", status_code=409)
        if identity_only and value["total"] != 1:
            raise NotFound("所选对象已不在当前操作页范围内")
        if identity_only:
            return None
        pending_rows = value.get("rowPendingFields", [])
        rows = [await mask_properties(session, user, code, r) for r in value["rows"]]
        for row in rows:
            row[pk] = str(row[pk])
        total, page = value["total"], value["page"]
    else:
        collection = config.get("collectionId")
        sort = body.sort
        if collection:
            source = await collections.definition(session, user, collection, object_type=code)
            binding, stmt = await collections.query(session, user, source,
                ExploreIn(sort=sort, include_pending_overlay=pending), fields=fields, binding=binding)
            sort = sort or (source.definition.get("query") or {}).get("sort")
        else:
            await _governance_access(session, user, binding, ExploreIn(sort=sort, with_facets=False), property_keys=fields)
            if pending:
                await binding.use_pending(session, user)
            stmt = await binding.stmt(user)
        for kw, filters, ids in constraints:
            if kw or filters:
                ordinary, advanced = split_filters(filters)
                binding.check(filters, "筛选")
                request = ExploreIn(kw=kw, filters=ordinary, with_facets=False)
                await _governance_access(session, user, binding, request, property_keys=fields)
                stmt = binding.where(stmt, request)
                if advanced:
                    stmt = stmt.where(*await predicates(session, user, binding, advanced))
                stmt = await keyword_fallback(session, user, stmt, binding, pk, kw)
            if ids:
                stmt = stmt.where(binding.id_col.in_([binding.id_value(i) for i in ids]))
        if sort:
            binding.check([sort.removeprefix("-")], "排序")
        stmt = _object_order(stmt.order_by(None), binding, sort)
        async with shared_local_reads(session), binding.read(session) as reader:
            if identity_only:
                selected = stmt.with_only_columns(binding.id_col, maintain_column_froms=True).order_by(None).limit(2)
                matches = (await reader.execute(selected)).all()
                if len(matches) != 1:
                    raise NotFound("所选对象已不在当前操作页范围内")
                return None
            count = stmt.with_only_columns(func.count(), maintain_column_froms=True).order_by(None)
            total = int((await reader.execute(count)).scalar_one())
            page = min(body.page, max(1, (total + body.size - 1) // body.size))
            values = (await reader.execute(stmt.offset((page - 1) * body.size).limit(body.size))).mappings().all()
        rows = []
        for value in values:
            item = await _safe_item(session, user, binding, value)
            # Preserve exact object identity in JavaScript, including 64-bit numeric keys.
            rows.append({**item["values"], pk: item["id"]})
            pending_rows.append(item.get("pendingFields", []))
    result = {"rows": rows, "columns": [{"key": key, "title": service.humanize_prop_label(key, binding.props[key].display_name),
              "type": binding.props[key].data_type} for key in fields], "primaryKey": pk, "total": total,
              "page": page, "size": body.size}
    if any(pending_rows):
        result["rowPendingFields"] = pending_rows
    if history is not None:
        result["historyAsOf"] = history.as_of.isoformat()
        result["historyCoverage"] = "recorded" if history.recorded_objects else "snapshot"
        result["historyProperties"] = [
            {**prop, "name": binding.props[prop["api"]].display_name,
             "enumName": binding.props[prop["api"]].enum_name}
            for prop in visible_object["properties"]
        ]
    return result


async def require_target(session, user, config, object_id, *, history=None):
    if not isinstance(config, dict):
        config = config.model_dump(mode="json", by_alias=True, exclude_none=True)
    await read_table(session, user, config, TableQuery(object_id=object_id, size=1), identity_only=True, history=history)


async def workshop_history(session, ctx):
    return WorkshopHistory(await ReleaseRepo(session).by_ver_or_404(ctx.ver)) if ctx.ver else None


def unavailable_rows(history, error, size):
    return {"rows": [], "columns": [], "primaryKey": "", "total": 0, "page": 1, "size": size,
            "historyAsOf": history.as_of.isoformat(), "unavailable": error.message}


@router.post("/pages/{pid}/objects:query", openapi_extra=readonly_extra("history", "preview"))
async def page_objects(pid: str, body: TableQuery, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    from app.modules.qa.pages_api import visible_workshop_page

    page, viewer = await visible_workshop_page(session, user, ctx, pid)
    history = await workshop_history(session, ctx)
    try:
        return await read_table(session, viewer, page.workshop, body, history=history)
    except AppError as exc:
        if history is not None and history_gap(exc):
            return unavailable_rows(history, exc, body.size)
        raise
    except ValidationError as exc:
        raise AppError("对象表格筛选或排序参数无效", code="VALIDATION_FAILED", status_code=422) from exc


class LinkedQuery(ApiModel):
    model_config = ConfigDict(extra="forbid")
    object_id: str = Field(min_length=1, max_length=512)
    page: int = Field(1, ge=1)
    size: int = Field(20, ge=1, le=100)


@router.post("/pages/{pid}/relations/{rid}:query", openapi_extra=readonly_extra("history", "preview"))
async def page_relation(pid: str, rid: str, body: LinkedQuery, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    from app.modules.qa.pages_api import visible_workshop_page
    from app.modules.qa.resource_catalog import definition

    page, viewer = await visible_workshop_page(session, user, ctx, pid)
    history = await workshop_history(session, ctx)
    config = page.workshop
    if rid not in config.get("relationIds", []) or "linked_detail" not in config["widgets"]:
        raise NotFound("此操作页未配置该关系")
    try:
        relation = (await history.relation(session, viewer, rid) if history is not None else
                    await definition(session, viewer, "relations", rid))
        root = config["objectType"]
        if root not in (relation["from"], relation["to"]):
            raise AppError("关系端点已变化，请重新编排操作页", code="WORKSHOP_SOURCE_CHANGED", status_code=409)
        forward = root == relation["from"]
        target = relation["to"] if forward else relation["from"]
        async with shared_local_reads(session):
            await require_target(session, viewer, config, body.object_id, history=history)
            scope = {"kind": "filter", "source": {"kind": "base", "objectType": root}, "objectIds": [body.object_id]}
            detail = {"objectType": target, "expression": {"kind": "traverse", "source": scope,
                      "relationId": rid, "direction": "forward" if forward else "reverse"}}
            return await read_table(session, viewer, detail, TableQuery(page=body.page, size=body.size), history=history)
    except AppError as exc:
        if history is not None and history_gap(exc):
            return unavailable_rows(history, exc, body.size)
        raise


@router.post("/pages/{pid}/cards:query", openapi_extra=readonly_extra("history", "preview"))
async def page_cards(pid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    from app.modules.qa.page_execution import projected_cards
    from app.modules.qa.pages_api import visible_workshop_page

    page, viewer = await visible_workshop_page(session, user, ctx, pid)
    return {"cards": await projected_cards(session, viewer, page, ctx, temporary=True, fresh=True)}
