from fastapi import APIRouter, Depends, Query, Request

from app.common.auth import CurrentUserDep
from app.core.errors import AppError
from app.db.session import SessionDep
from app.modules.admin.api_keys import require_api_scope
from app.modules.qa import resource_catalog


def current_definitions(request: Request):
    if request.query_params.get("ver") or request.query_params.get("previewAs"):
        raise AppError(
            "能力发现使用当前本人授权；历史定义请在版本页面查询",
            code="RESOURCE_CURRENT_ONLY",
            status_code=422,
        )


router = APIRouter(
    prefix="/meta/resources",
    dependencies=[Depends(require_api_scope("meta:read")), Depends(current_definitions)],
)


@router.get("")
async def search(
    session: SessionDep,
    user: CurrentUserDep,
    request: Request,
    q: str = Query("", max_length=200),
    kind: str | None = None,
    cursor: str | None = Query(None, max_length=1024),
    size: int = Query(10, ge=1, le=50),
    object_type: str | None = Query(None, alias="objectType", min_length=1, max_length=64),
):
    return await resource_catalog.search(
        session, user, q, kind=kind, cursor=cursor, size=size, request=request, object_type=object_type
    )


@router.get("/{kind}/{code}")
async def definition(
    kind: str,
    code: str,
    session: SessionDep,
    user: CurrentUserDep,
    request: Request,
    path: list[str] = Query(default=[]),
    offset: int = Query(0, ge=0),
    version: str | None = Query(None, max_length=32),
):
    if kind == "conditions" and version is not None:
        if not version.isascii() or not version.isdecimal():
            raise AppError("业务条件版本须为正整数", code="CONDITION_INVALID", status_code=422)
        version = int(version)
    return await resource_catalog.read(session, user, kind, code, path=path, offset=offset, version=version, request=request)


@router.get("/objects/{code}/readiness")
async def readiness(code: str, session: SessionDep, user: CurrentUserDep, fields: list[str] = Query(default=[])):
    from app.modules.qa.ontology_readiness import inspect
    return await inspect(session, user, {"objectType": code, "fields": fields})
