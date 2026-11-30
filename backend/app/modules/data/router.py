"""data 模块路由（负责人：本体小白）。挂载在 /api/data/v1（见 app/api.py）。

数据连接页 src/pages/data/Connections.vue（api-index §3.1）：/datasources*。
外部系统 /ext-systems*、/writeback-calls* 归 integration 模块（Palantir），这里不碰。
功能权限页面 key：connections（view / manage），基于数据库角色聚合权限。
"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, Query, Response
from pydantic import ConfigDict, Field, field_validator
from sqlalchemy import and_, func, or_, select

from app.common.auth import CurrentUser, CurrentUserDep, check_func, require_func, resolve_user
from app.common.context import ViewContext, ViewContextDep, readonly_extra
from app.common.ontology import require_ontology_id
from app.common.pagination import Page, PageParamsDep
from app.core import clock
from app.core.errors import AppError, Forbidden, NotFound
from app.core.schema import ApiModel
from app.db.session import SessionDep
from app.modules.data.models import Datasource, DatasourceRun, DatasourceTable, DsStatus, DsSyncMode, DsType
from app.modules.data.schemas import (
    DatasourceCreate,
    DatasourceOut,
    DatasourceUpdate,
    DsMeta,
    DsRun,
    DsTableOut,
    DsTest,
    DsTestIn,
)
from app.modules.data.secrets import encrypt_password
from app.modules.data.service import META, DatasourceService, PasswordRequired, table_out, to_out
from app.modules.static.models import LinkType, ObjectType

router = APIRouter(tags=["data"])

VIEW = [Depends(require_func("connections", "view"))]
MANAGE = [Depends(require_func("connections", "manage"))]
IOTDB_DEFAULT_PORT = 18080


class DsIoTDBIntrospectIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)

    scope_prefix: str = Field(default="root.**", max_length=200)
    table_name: str | None = Field(default=None, max_length=64)
    limit: int = Field(default=50, ge=1, le=200)


class DsIoTDBQueryIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)

    path_or_table: str = Field(min_length=1, max_length=255)
    measurements: list[str] = Field(default_factory=list, max_length=32)
    mode: Literal["latest", "aggregate", "downsample", "raw_points"] = "downsample"
    agg: str = Field(default="AVG", max_length=24)
    start_time: str | None = None
    end_time: str | None = None
    interval: str | None = None
    tag_filters: dict[str, Any] = Field(default_factory=dict)
    limit: int = Field(default=500, ge=1, le=2000)


class LinkResolvePointerIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)

    source_row: dict[str, Any] | None = None
    source_rows: list[dict[str, Any]] | None = None
    source_object_id: str | None = Field(default=None, max_length=128)
    primary_key_prop: str | None = Field(default=None, max_length=64)
    start_time: str | None = None
    end_time: str | None = None
    limit: int = Field(default=20, ge=1, le=200)


class RefreshTablesIn(ApiModel):
    schemas: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(min_length=1, max_length=32)

    @field_validator("schemas")
    @classmethod
    def valid_schemas(cls, values: list[str]) -> list[str]:
        from app.modules.data.connector import SYSTEM_SCHEMAS

        if len(values) != len(set(values)) or any(
            name != name.strip() or any(ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF for char in name)
            or name.lower() in SYSTEM_SCHEMAS or name.lower().startswith("pg_") for name in values
        ):
            raise ValueError("schema 名称无效、重复或属于系统 schema")
        return values


@router.get("/datasources", response_model=Page[DatasourceOut], summary="数据连接列表", dependencies=VIEW)
async def list_datasources(
    session: SessionDep,
    page: PageParamsDep,
    type: Annotated[DsType | None, Query(description="类型（中文，同 DS_TYPES）；不传 = 全部")] = None,
    kw: Annotated[str | None, Query(description="名称 / 主机包含，或库名包含（不区分大小写）")] = None,
) -> Page[DatasourceOut]:
    rows, total = await DatasourceService(session).search(type_=type, kw=kw or None, page=page)
    sources = {key for row in rows for key in (row.code, row.name)}
    mapped = (
        await session.execute(
            select(ObjectType.datasource_name, ObjectType.display_name, ObjectType.source_table)
            .where(ObjectType.datasource_name.in_(sources))
            .order_by(ObjectType.code)
        )
    ).all()
    scoped = [and_(DatasourceTable.datasource_id == row.id, DatasourceTable.schema_name == row.database.strip())
              for row in rows if row.type == DsType.dm8 and row.database.strip()]
    counts = {}
    if scoped:
        counted = await session.execute(
            select(DatasourceTable.datasource_id, func.count())
            .where(or_(*scoped))
            .group_by(DatasourceTable.datasource_id)
        )
        counts = {source_id: total for source_id, total in counted.all()}
    items = [
        to_out(row, []).model_copy(
            update={"object_types": [name for source, name, table in mapped if source in (row.code, row.name)
                    and (row.type != DsType.dm8 or not row.database.strip() or (table or '').startswith(row.database.strip() + '.'))],
                    "table_count": counts.get(row.id, 0) if row.type == DsType.dm8 and row.database.strip() else row.table_count,
                    "tsdb_config": getattr(row, "tsdb_config_json", None)}
        )
        for row in rows
    ]
    return Page[DatasourceOut].of(items, total, page)


@router.get("/datasources/meta", response_model=DsMeta, summary="类型、默认端口等常量", dependencies=VIEW)
async def datasource_meta() -> DsMeta:
    return META


@router.post(
    "/datasources:test", response_model=DsTest, summary="测试未保存的连接参数（不落库）", dependencies=MANAGE
)
async def test_unsaved(body: DsTestIn, session: SessionDep) -> DsTest:
    return await DatasourceService(session).test_unsaved(body)


@router.get("/datasources/{ds_id}", response_model=DatasourceOut, summary="数据连接详情", dependencies=VIEW)
async def get_datasource(ds_id: str, session: SessionDep) -> DatasourceOut:
    return await _out(session, await DatasourceService(session).get(ds_id))


@router.get(
    "/datasources/{ds_id}/tables", response_model=Page[DsTableOut], summary="库表清单", dependencies=VIEW
)
async def list_tables(
    ds_id: str,
    session: SessionDep,
    page: PageParamsDep,
    kw: Annotated[str | None, Query(description="表名（不区分大小写）或说明包含")] = None,
) -> Page[DsTableOut]:
    svc = DatasourceService(session)
    ds = await svc.get(ds_id)
    from app.modules.data.mappings import mapped_objects

    mapped = await mapped_objects(session, ds)
    rows, total = await svc.tables.page_for(
        ds.id, kw, page, [o.source_table for o in mapped if o.source_table],
        schema=ds.database.strip() if ds.type == DsType.dm8 and ds.database.strip() else None,
    )
    items = []
    for t in rows:
        names = [
            o.display_name
            for o in mapped
            if o.source_table in (f"{t.schema_name}.{t.name}", t.name if t.schema_name == "public" else None)
        ]
        items.append(table_out(t).model_copy(update={"object_type": "、".join(names) or None}))
    return Page[DsTableOut].of(items, total, page)


@router.post(
    "/datasources", response_model=DatasourceOut, status_code=201, summary="新建数据连接", dependencies=MANAGE
)
async def create_datasource(
    body: DatasourceCreate, session: SessionDep, user: CurrentUserDep
) -> DatasourceOut:
    if body.type in (DsType.dm8, DsType.mysql) and body.mode != DsSyncMode.manual and user.ontology_role != "owner":
        raise AppError("只有工作空间所有者可启用镜像定时同步或实时（CDC）", code="FORBIDDEN", status_code=403)
    svc = DatasourceService(session)
    ds = await svc.create(body, actor=user.id)
    return await _out(session, await svc.get(ds.code))


@router.put("/datasources/{ds_id}", response_model=DatasourceOut, summary="修改数据连接", dependencies=MANAGE)
async def update_datasource(ds_id: str, body: DatasourceUpdate, session: SessionDep, user: CurrentUserDep) -> DatasourceOut:
    if body.type in (DsType.dm8, DsType.mysql) and body.mode != DsSyncMode.manual and user.ontology_role != "owner":
        raise AppError("只有工作空间所有者可启用镜像定时同步或实时（CDC）", code="FORBIDDEN", status_code=403)
    svc = DatasourceService(session)
    updated = await svc.update(ds_id, body, actor=user.id)
    return await _out(session, updated)


@router.delete("/datasources/{ds_id}", status_code=204, summary="删除数据连接", dependencies=MANAGE)
async def delete_datasource(ds_id: str, session: SessionDep) -> Response:
    await DatasourceService(session).delete(ds_id)
    return Response(status_code=204)


@router.post(
    "/datasources/{ds_id}:test", response_model=DsTest, summary="测试已保存的连接", dependencies=MANAGE
)
async def test_saved(ds_id: str, session: SessionDep) -> DsTest:
    return await DatasourceService(session).test_saved(ds_id)


async def _resolve_preview_viewer(
    session: SessionDep, user: CurrentUser, ctx: ViewContext
) -> CurrentUser:
    if not ctx.preview_as:
        return user
    check_func(user, "roles", "manage")
    return await resolve_user(session, ctx.preview_as)


@router.post(
    "/datasources/{ds_id}:iotdb-introspect",
    summary="内省 Apache IoTDB 数据源设备路径、测点或表结构",
    dependencies=VIEW,
    openapi_extra=readonly_extra("history", "preview"),
)
async def iotdb_introspect_datasource(
    ds_id: str,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    body: DsIoTDBIntrospectIn = Body(default_factory=DsIoTDBIntrospectIn),
) -> dict[str, Any]:
    from app.modules.data.iotdb_source import introspect_iotdb_source

    effective_ctx = ctx if isinstance(ctx, ViewContext) else ViewContext()
    viewer = await _resolve_preview_viewer(session, user, effective_ctx)
    check_func(viewer, "connections", "view")

    info = getattr(session, "info", None)
    had_prev_gov = isinstance(info, dict) and "governance_user" in info
    prev_gov = info.get("governance_user") if isinstance(info, dict) else None
    if isinstance(info, dict) and effective_ctx.preview_as:
        info["governance_user"] = viewer
    try:
        ds = await DatasourceService(session).get(ds_id)
        return await introspect_iotdb_source(
            ds,
            scope_prefix=body.scope_prefix,
            limit=body.limit,
            table_name=body.table_name,
        )
    finally:
        if isinstance(info, dict) and effective_ctx.preview_as:
            if had_prev_gov:
                info["governance_user"] = prev_gov
            else:
                info.pop("governance_user", None)


@router.post(
    "/datasources/{ds_id}:iotdb-query",
    summary="受控只读查询指定 Apache IoTDB 数据源时序数据（latest/aggregate/downsample/raw_points）",
    dependencies=VIEW,
    openapi_extra=readonly_extra("history", "preview"),
)
async def iotdb_query_datasource(
    ds_id: str,
    body: DsIoTDBQueryIn,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
) -> dict[str, Any]:
    from app.modules.data.iotdb_source import query_iotdb_timeseries

    effective_ctx = ctx if isinstance(ctx, ViewContext) else ViewContext()
    viewer = await _resolve_preview_viewer(session, user, effective_ctx)
    check_func(viewer, "connections", "view")

    info = getattr(session, "info", None)
    had_prev_gov = isinstance(info, dict) and "governance_user" in info
    prev_gov = info.get("governance_user") if isinstance(info, dict) else None
    if isinstance(info, dict) and effective_ctx.preview_as:
        info["governance_user"] = viewer
    try:
        ds = await DatasourceService(session).get(ds_id)
        return await query_iotdb_timeseries(
            session,
            ds.code,
            path_or_table=body.path_or_table,
            measurements=body.measurements,
            mode=body.mode,
            agg=body.agg,
            start_time=body.start_time,
            end_time=body.end_time,
            interval=body.interval,
            tag_filters=body.tag_filters,
            limit=body.limit,
        )
    finally:
        if isinstance(info, dict) and effective_ctx.preview_as:
            if had_prev_gov:
                info["governance_user"] = prev_gov
            else:
                info.pop("governance_user", None)


@router.post(
    "/links/{link_id}:resolve-pointer",
    summary="按关系动态指针规格（ES 索引 / IoTDB 路径）解析跨源关联数据",
    openapi_extra=readonly_extra("history", "preview"),
)
async def resolve_link_pointer(
    link_id: str,
    body: LinkResolvePointerIn,
    session: SessionDep,
    user: CurrentUserDep,
) -> dict[str, Any]:
    from app.modules.data.dynamic_pointer import DynamicPointerSpec, resolve_dynamic_pointer_link
    from app.modules.functions.ontology_sdk import OntologySdk

    can_view = (
        user.ontology_role == "owner"
        or user.func.get("link-types") in ("view", "manage")
        or user.func.get("connections") in ("view", "manage")
        or user.func.get("relations") in ("view", "manage")
    )
    if not can_view:
        raise Forbidden("缺少关系类型或数据连接查看权限")

    oid = require_ontology_id(session)
    link = await session.scalar(select(LinkType).where(LinkType.ontology_id == oid, LinkType.code == link_id))
    if link is None:
        raise NotFound("关系类型不存在", details={"id": link_id})
    link_mode = str(getattr(link, "link_mode", "value_join") or "value_join")
    pointer_spec_raw = getattr(link, "pointer_spec_json", None)
    if link_mode in ("value_join", "standard") or not isinstance(pointer_spec_raw, dict):
        raise AppError("该关系未配置动态指针解析规格（pointerSpec）", code="LINK_POINTER_NOT_CONFIGURED", status_code=422)

    spec = DynamicPointerSpec.model_validate(pointer_spec_raw)
    if body.source_rows:
        source_rows = list(body.source_rows)
    elif body.source_row is not None:
        source_rows = [body.source_row]
    elif body.source_object_id:
        loaded = await OntologySdk(session, user).get_object(link.from_code, body.source_object_id)
        if not isinstance(loaded, dict):
            raise NotFound(
                "源对象记录不存在或无权查看",
                details={"objectType": link.from_code, "objectId": body.source_object_id},
            )
        source_rows = [loaded]
    else:
        raise AppError("须提供 sourceRow、sourceRows 或 sourceObjectId", code="VALIDATION_FAILED", status_code=422)

    pk_prop = body.primary_key_prop
    if not pk_prop:
        src_obj = await session.scalar(
            select(ObjectType).where(ObjectType.ontology_id == oid, ObjectType.code == link.from_code)
        )
        pk_prop = (src_obj.pk_property if src_obj and src_obj.pk_property else None) or "id"

    result = await resolve_dynamic_pointer_link(
        session,
        user,
        spec,
        source_rows,
        primary_key_prop=pk_prop,
        start_time=body.start_time,
        end_time=body.end_time,
        limit_per_target=body.limit,
    )
    return {**result, "linkId": link.code, "linkMode": link_mode}


@router.post(
    "/datasources/{ds_id}/tables:refresh",
    summary="连上源库内省，刷新库表清单（需开启真实连接；测试连接成功时也会自动刷新）",
    dependencies=MANAGE,
)
async def refresh_tables(ds_id: str, session: SessionDep, body: Annotated[RefreshTablesIn | None, Body()] = None) -> dict[str, int]:
    return {"count": await DatasourceService(session).refresh_tables(ds_id, schemas=body.schemas if body else None)}


@router.get("/datasources/{ds_id}/schemas", dependencies=MANAGE)
async def list_schemas(ds_id: str, session: SessionDep) -> dict[str, list[str]]:
    return {"items": await DatasourceService(session).list_schemas(ds_id)}


from app.modules.data.ontology_import import router as _import_router  # noqa: E402
from app.modules.data.quality_router import router as _quality_router  # noqa: E402

router.include_router(_quality_router)
router.include_router(_import_router)


@router.get("/datasources/{ds_id}/mirror/runs", dependencies=VIEW)
async def datasource_mirror_runs(ds_id: str, session: SessionDep, page: PageParamsDep):
    from app.modules.data.models import ExternalMirrorRun

    await DatasourceService(session).get(ds_id)
    q = select(ExternalMirrorRun).where(ExternalMirrorRun.datasource_code == ds_id)
    total = await session.scalar(select(func.count()).select_from(ExternalMirrorRun).where(ExternalMirrorRun.datasource_code == ds_id))
    rows = list(await session.scalars(q.order_by(ExternalMirrorRun.id.desc()).offset(page.offset).limit(page.size)))
    return {"items": [{"id": r.id, "objectId": r.object_code, "trigger": r.trigger, "status": r.status,
                       "startedAt": r.started_at, "finishedAt": r.finished_at, "readCount": r.read_count,
                       "writeCount": r.write_count, "complete": r.complete, "error": r.error} for r in rows],
            "total": total, "page": page.page, "size": page.size}


@router.get("/datasources/{ds_id}/runs", response_model=Page[DsRun], dependencies=VIEW)
async def datasource_runs(ds_id: str, session: SessionDep, page: PageParamsDep):
    ds = await DatasourceService(session).get(ds_id)
    query = select(DatasourceRun).where(DatasourceRun.datasource_id == ds.id)
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    p = page.clamp(total)
    rows = list(
        await session.scalars(
            query.order_by(DatasourceRun.run_at.desc(), DatasourceRun.id.desc())
            .offset(p.offset)
            .limit(p.size)
        )
    )
    return Page[DsRun].of(
        [DsRun(time=r.run_at, result=r.result, rows=r.rows, secs=r.secs, msg=r.msg,
               origin="demo" if r.is_seed else "unverified") for r in rows],
        total,
        page,
    )


async def _out(session, ds) -> DatasourceOut:
    from app.modules.data.mappings import mapped_objects

    runs = list(
        await session.scalars(
            select(DatasourceRun)
            .where(DatasourceRun.datasource_id == ds.id)
            .order_by(DatasourceRun.seq, DatasourceRun.id)
            .limit(10)
        )
    )
    mapped = await mapped_objects(session, ds)
    schema = ds.database.strip() if ds.type == DsType.dm8 else ""
    count = await session.scalar(select(func.count()).select_from(DatasourceTable).where(
        DatasourceTable.datasource_id == ds.id, DatasourceTable.schema_name == schema
    )) if schema else ds.table_count
    return to_out(ds, runs).model_copy(update={
        "object_types": [o.display_name for o in mapped if not schema or (o.source_table or "").startswith(schema + ".")],
        "table_count": count,
        "tsdb_config": getattr(ds, "tsdb_config_json", None),
    })
