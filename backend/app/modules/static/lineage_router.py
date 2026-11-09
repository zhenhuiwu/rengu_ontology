"""Read-only current-definition lineage; history never borrows current definitions."""

from fastapi import APIRouter, Depends, Query, Request
from typing import Literal

from app.common.auth import CurrentUserDep, require_func
from app.common.context import ViewContextDep
from app.common.pagination import Page, PageParams
from app.core.errors import AppError
from app.db.session import SessionDep
from app.modules.admin.api_keys import require_api_scope
from app.modules.static.lineage import current_lineage
from app.modules.static.runtime_records import RuntimeKind, RuntimeRecord

router = APIRouter(tags=["lineage"])


@router.get(
    "/ontology/lineage",
    dependencies=[
        Depends(require_api_scope("meta:read")),
        Depends(require_func("ontology-overview", "view")),
    ],
)
async def lineage(session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep, request: Request):
    if ctx.ver or ctx.preview_as:
        raise AppError(
            "血缘当前仅支持当前身份的当前定义，请退出历史或身份预览",
            code="LINEAGE_CURRENT_ONLY",
            status_code=422,
        )
    return await current_lineage(session, user, request)


@router.get("/ontology/runtime-lineage", dependencies=[Depends(require_api_scope("meta:read"))])
async def runtime_lineage(session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep,
                          kind: RuntimeKind,
                          runId: str = Query(min_length=1, max_length=128)):
    if ctx.ver or ctx.preview_as:
        raise AppError("运行血缘使用当前身份读取保留的真实运行记录", code="RUNTIME_LINEAGE_CURRENT_ONLY", status_code=422)
    from app.modules.static.runtime_lineage import runtime_lineage as build
    return await build(session, user, kind, runId)


@router.get("/ontology/runtime-lineage/records", response_model=Page[RuntimeRecord])
async def runtime_records(session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep,
                          kind: RuntimeKind, kw: str = Query("", max_length=200),
                          page: int = Query(1, ge=1), size: int = Query(10, ge=1, le=200)):
    if ctx.ver or ctx.preview_as:
        raise AppError("运行记录选择使用当前身份的当前工作空间", code="RUNTIME_LINEAGE_CURRENT_ONLY", status_code=422)
    from app.modules.static.runtime_records import records
    return await records(session, user, kind, PageParams(page=page, size=size), kw)
