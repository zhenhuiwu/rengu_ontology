"""Real function metadata, CR writes, and bounded no-side-effect test execution."""

import time

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Query, Request, Response

from app.common.auth import CurrentUserDep, require_func
from app.common.ontology import require_ontology_id
from app.common.pagination import PageParams
from app.core import clock
from app.core.errors import AppError
from app.core.schema import _fmt_dt_seconds
from app.db.session import SessionDep
from app.modules.admin.api_keys import require_api_scope
from app.modules.functions import runtime, service
from app.modules.functions.executor import authorize, invoke_snapshot
from app.modules.functions.remote import targets
from app.modules.functions.schemas import CreateIn, JobCreateIn, JobLookupIn, JobNotAcceptedReview, RollbackIn, SaveIn, TestIn

router = APIRouter(tags=["functions"], dependencies=[Depends(require_func("functions", "view"))])
Manage = Depends(require_func("functions", "manage"))


def path_code(code: str) -> str:
    if len(code) > 64 or not code or "\x00" in code:
        raise AppError("无效函数编号", code="VALIDATION_FAILED", status_code=422)
    runtime.json_value(code)
    return code


@router.get("/functions")
async def list_functions(
    session: SessionDep,
    user: CurrentUserDep,
    request: Request,
    kw: str = Query("", max_length=128),
    status: str = Query("全部", max_length=64),
    page: int = 1,
    size: int = Query(10, ge=1, le=200),
) -> dict:
    runtime.json_value(kw)
    runtime.json_value(status)
    if getattr(request.state, "api_key", None) is not None:
        from app.modules.machine import metadata

        rows = [row for row in await metadata.functions(session, user, request)
                if kw.strip().casefold() in f"{row['name']} {row['title']}".casefold()
                and status in ("", "全部", "已发布", "published")]
        p = PageParams(page=page, size=size).clamp(len(rows))
        return {"items": rows[p.offset:p.offset + p.size], "total": len(rows), "page": p.page, "size": p.size}
    return await service.list_page(session, kw, status, PageParams(page=page, size=size))


@router.post("/functions", status_code=201, dependencies=[Manage])
async def create_function(body: CreateIn, session: SessionDep, user: CurrentUserDep) -> dict:
    return await service.save(session, user, body)


@router.get("/functions/{code}/versions")
async def versions(
    code: str, session: SessionDep, user: CurrentUserDep, request: Request,
    page: int = 1, size: int = Query(10, ge=1, le=200)
) -> dict:
    if getattr(request.state, "api_key", None) is not None:
        from app.modules.machine import metadata
        return await metadata.function_versions(
            session, user, request, path_code(code), PageParams(page=page, size=size)
        )
    return await service.history(session, path_code(code), PageParams(page=page, size=size))


@router.post(
    "/functions/{code}:test",
    dependencies=[Depends(require_api_scope("functions:invoke", function_type="{code}"))],
)
async def test_function(code: str, body: TestIn, session: SessionDep, user: CurrentUserDep) -> dict:
    session.info["function_origin"] = {"kind": "test", "phase": "test"}
    fn = await service.detail(session, path_code(code))
    start = time.perf_counter()
    if body.version:
        from app.contracts.functions import invoke_version
        output = await invoke_version(session, user, code, body.version, body.input, strict_local=False)
    else:
        await authorize(session, user, code)
        output = await invoke_snapshot(fn, body.input, ontology_id=require_ontology_id(session),
                                       code=code, version=fn["version"], session=session, user=user)
    return {
        "output": output,
        "invocationId": session.info.get("last_function_invocation"),
        "ms": max(0, round((time.perf_counter() - start) * 1000)),
        "at": _fmt_dt_seconds(clock.now()),
    }


@router.get("/functions/{code}/invocations", dependencies=[Depends(require_api_scope("functions:invoke", function_type="{code}"))])
async def invocations(code: str, session: SessionDep, user: CurrentUserDep, page: int = Query(1, ge=1),
                      size: int = Query(10, ge=1, le=200), kind: str = Query("", max_length=16),
                      status: str = Query("", max_length=16)):
    from app.modules.functions.invocations import list_page
    return await list_page(session, user, path_code(code), PageParams(page=page, size=size), kind=kind, status=status)


@router.post("/functions/{code}:rollback", dependencies=[Manage])
async def rollback(code: str, body: RollbackIn, session: SessionDep, user: CurrentUserDep) -> dict:
    return await service.rollback(session, user, path_code(code), body)


@router.put("/functions/{code}", dependencies=[Manage])
async def update_function(code: str, body: SaveIn, session: SessionDep, user: CurrentUserDep) -> dict:
    return await service.save(session, user, body, path_code(code))


@router.get("/function-targets", dependencies=[Depends(require_api_scope("meta:read"))])
async def function_targets(session: SessionDep) -> dict:
    return {"items": [target.public() for target in targets(require_ontology_id(session))]}


def bind_job_key(session, request):
    context = getattr(request.state, "api_key", None)
    if context is not None:
        session.info["function_job_api_key_id"] = context.key_id


@router.post("/functions/{code}/jobs", status_code=201,
             dependencies=[Depends(require_api_scope("functions:invoke", function_type="{code}"))])
async def create_job(code: str, body: JobCreateIn, session: SessionDep, user: CurrentUserDep,
                     request: Request, response: Response, background: BackgroundTasks,
                     idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=200)):
    from app.modules.functions import jobs
    bind_job_key(session, request)
    row = await jobs.create(session, user, path_code(code), body.version, body.input, idempotency_key, kind=body.kind)
    if not session.info["function_job_created"]:
        response.status_code = 200
    if row.state == "queued":
        background.add_task(jobs.dispatch, row.code, require_ontology_id(session))
    return jobs.public(row)


@router.post("/functions/{code}/jobs:lookup",
             dependencies=[Depends(require_api_scope("functions:invoke", function_type="{code}"))])
async def lookup_job(code: str, body: JobLookupIn, session: SessionDep, user: CurrentUserDep, request: Request):
    from app.modules.functions import jobs
    bind_job_key(session, request)
    row = await jobs.lookup(session, user, path_code(code), body.request_key)
    return {"job": jobs.public(row) if row is not None else None}


@router.get("/functions/{code}/jobs",
            dependencies=[Depends(require_api_scope("functions:invoke", function_type="{code}"))])
async def list_jobs(code: str, session: SessionDep, user: CurrentUserDep, page: int = Query(1, ge=1),
                    size: int = Query(10, ge=1, le=200), status: str = Query("", max_length=32)):
    from app.modules.functions import jobs
    return await jobs.list_page(session, user, path_code(code), PageParams(page=page, size=size), status=status)


@router.get("/function-jobs/{job_id}", dependencies=[Depends(require_api_scope("functions:invoke"))])
async def job_detail(job_id: str, session: SessionDep, user: CurrentUserDep):
    from app.modules.functions import jobs
    return jobs.public(await jobs.get(session, user, path_code(job_id)))


@router.post("/function-jobs/{job_id}:query", dependencies=[Depends(require_api_scope("functions:invoke"))])
async def query_job(job_id: str, session: SessionDep, user: CurrentUserDep):
    from app.modules.functions import jobs
    row = await jobs.get(session, user, path_code(job_id))
    oid, code = require_ontology_id(session), row.code
    # Commit authorization/quota work before opening an independent network-control round.
    await session.commit()
    await jobs.dispatch(code, oid, query_only=True)
    session.expire_all()
    return jobs.public(await jobs.get(session, user, code))


@router.post("/function-jobs/{job_id}:cancel", dependencies=[Depends(require_api_scope("functions:invoke"))])
async def cancel_job(job_id: str, session: SessionDep, user: CurrentUserDep, background: BackgroundTasks):
    from app.modules.functions import jobs
    row = await jobs.request_cancel(session, user, await jobs.get(session, user, path_code(job_id)))
    if row.state not in jobs.TERMINAL:
        background.add_task(jobs.dispatch, row.code, require_ontology_id(session), query_only=True)
    return jobs.public(row)


@router.post("/function-jobs/{job_id}:resume", dependencies=[Depends(require_api_scope("functions:invoke"))])
async def resume_job(job_id: str, session: SessionDep, user: CurrentUserDep, background: BackgroundTasks):
    from app.modules.functions import jobs
    row = await jobs.resume(session, user, await jobs.get(session, user, path_code(job_id)))
    background.add_task(jobs.dispatch, row.code, require_ontology_id(session))
    return jobs.public(row)


@router.post("/function-jobs/{job_id}:confirm-not-accepted",dependencies=[Manage])
async def review_not_accepted(job_id:str,body:JobNotAcceptedReview,session:SessionDep,user:CurrentUserDep):
    from app.modules.functions import jobs
    if not body.confirmed_not_accepted:
        raise AppError("须先在服务端核对原请求未被受理",code="FUNCTION_JOB_REVIEW_REQUIRED",status_code=422)
    return jobs.public(await jobs.confirm_not_accepted(session,user,path_code(job_id),body.expected_version,body.note))


@router.get("/functions/{code}")
async def detail(code: str, session: SessionDep, user: CurrentUserDep, request: Request) -> dict:
    if getattr(request.state, "api_key", None) is not None:
        from app.modules.machine import metadata
        return await metadata.function(session, user, request, path_code(code))
    return await service.detail(session, path_code(code))
