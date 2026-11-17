"""Durable pure-compute jobs. Transactions claim work, HTTP runs after commit."""

import hashlib
import json
import logging
import traceback
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select, text

from app.common.auth import check_func
from app.common.ontology import require_ontology_id, require_workers_enabled, set_ontology_scope
from app.core.errors import AppError, Conflict, Forbidden, NotFound
from app.core.schema import _fmt_dt_seconds
from app.db.session import get_sessionmaker
from app.modules.data.secrets import decrypt_password, encrypt_password
from app.modules.functions import invocations, remote, runtime
from app.modules.functions.executor import authorize
from app.modules.functions.models import FnInvocation, FnJob, FnVersion, Function
from app.modules.functions.remote_schema import validate_value
from app.modules.machine.principal import actor_of, resolve_actor

TERMINAL = {"succeeded", "failed", "cancelled"}
ACTIVE = {"queued", "submitting", "running", "cancel_requested", "unknown"}
ERROR_MESSAGES = {
    "FUNCTION_JOB_NOT_ACCEPTED":"已由原办理人核对：计算服务未受理，原记录保留；如需计算请明确重新发起",
    "FUNCTION_JOB_EXPIRED": "任务期限已到，已停止派发或请求取消原任务",
    "FUNCTION_JOB_ACCESS_CHANGED": "执行授权已变化，请核对原任务和当前权限",
    "FUNCTION_JOB_TARGET_CHANGED": "固定计算目标不可用，请保留原部署修订后查询原任务",
    "FUNCTION_JOB_NOT_FOUND": "计算服务未找到原请求，提交结果仍未知，未重新提交",
    "FUNCTION_JOB_INVALID_RESPONSE": "计算服务响应与固定任务合同不一致，请核对原任务",
    "FUNCTION_JOB_TIMEOUT": "计算服务控制请求超时，后续仅查询原任务",
    "FUNCTION_JOB_UNAVAILABLE": "计算服务连接中断，后续仅查询原任务",
    "FUNCTION_JOB_HTTP_ERROR": "计算服务控制请求未成功，请查询原任务",
    "FUNCTION_JOB_REMOTE_FAILED": "计算服务已确认任务失败",
    "FUNCTION_JOB_CANCELLED": "任务已确认取消",
    "FUNCTION_JOB_INTERRUPTED": "控制请求中断，请查询原任务确认实际状态",
    "FUNCTION_JOB_PAYLOAD_UNAVAILABLE": "任务密文无法解密，请恢复原加密密钥后核对任务",
}


def now():
    # Leases must advance while the demonstration business clock is frozen.
    return datetime.now(UTC)


def encode(value):
    runtime.json_value(value)
    return encrypt_password(canonical(value))


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


async def available(session):
    return bool(await session.scalar(text("SELECT to_regclass('public.fn_job') IS NOT NULL")))


async def key_for_user(session, user):
    if not user.api_key_prefix:
        return None
    key_id = session.info.get("function_job_api_key_id")
    if key_id is not None:
        return key_id
    from app.modules.admin.models import ApiKey
    matches = list(await session.scalars(select(ApiKey.id).where(ApiKey.prefix == user.api_key_prefix)))
    if len(matches) != 1:
        raise Forbidden("无法唯一核验原机器密钥的任务授权")
    return matches[0]


def scoped_key(ontology_id, actor, api_key_id, request_key):
    return hashlib.sha256(canonical([ontology_id, actor, api_key_id, request_key]).encode()).hexdigest()


def decode(value):
    try:
        plain = decrypt_password(value)
        if plain is None:
            raise ValueError
        return runtime.json_value(json.loads(plain, object_pairs_hook=remote.unique_object))
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise AppError(ERROR_MESSAGES["FUNCTION_JOB_PAYLOAD_UNAVAILABLE"],
                       code="FUNCTION_JOB_PAYLOAD_UNAVAILABLE", status_code=503) from None


def result(row):
    if row.state != "succeeded" or row.output_enc is None:
        raise Conflict("任务尚无已确认的成功结果", code="FUNCTION_JOB_RESULT_UNAVAILABLE")
    value = decode(row.output_enc)
    validate_value(value, row.snapshot["remote"]["outputSchema"], "output")
    return value


async def check_access(session, user, code, *, write=False, consume_input=False):
    check_func(user, "functions", "view")
    if user.api_scopes is not None and "functions:invoke" not in user.api_scopes:
        raise Forbidden("API 密钥没有函数调用权限")
    if user.function_allowlist is not None and code not in user.function_allowlist:
        raise Forbidden("API 密钥不允许调用此函数")
    if write and user.ontology_role not in ("owner", "editor", "service"):
        raise Forbidden("当前本体工作空间为只读，不能提交或取消任务")
    if consume_input:
        await authorize(session, user, code)
    else:
        from app.modules.governance.policy import enforce
        from app.modules.static.lineage import identity

        await enforce(session, user, [identity("function", code)], "invoke")


async def retained_access(session, user, row, *, strict=False):
    from app.modules.governance.retained_functions import authorize_function_record

    try:
        await authorize_function_record(session, user, row.function_code, row.version,
                                        getattr(row, "created_at", None), snapshot=row.snapshot)
    except Forbidden as error:
        if error.code not in {"GOVERNANCE_DENIED", "GOVERNANCE_DYNAMIC_DENIED"} or strict:
            raise
        row._result_unavailable = "原输入与结果的来源、版本或当前明文权限无法核验，请通过原任务查询或取消"
    else:
        row._result_unavailable = None


async def original_actor(session, row, *, consume_result=True):
    """Recheck the original machine grant without retaining or reconstructing its token."""
    from app.modules.admin.api_keys import clamp_permissions, normalize_scopes, security_now
    from app.modules.admin.models import ApiKey, SysUser

    user = await resolve_actor(session, row.actor)
    if row.api_key_id is not None:
        key = await session.get(ApiKey, row.api_key_id)
        if (key is None or key.revoked_at is not None
            or key.expires_at is not None and key.expires_at <= security_now()
            or require_ontology_id(session) not in key.ontology_ids
            or "functions:invoke" not in normalize_scopes(key.scopes)
            or key.function_types is not None and row.function_code not in key.function_types):
            raise Forbidden("原机器密钥的任务授权已变化")
        if key.principal_kind == "service":
            if not user.is_service_account or user.service_account_id != key.service_account_id:
                raise Forbidden("原机器主体已变化")
        else:
            owner = await session.get(SysUser, key.user_id)
            if user.is_service_account or owner is None or owner.code != row.actor:
                raise Forbidden("原机器主体已变化")
        user = replace(user, func=clamp_permissions(key.func_snapshot, user.func), is_ontology_admin=False,
                       api_scopes=tuple(normalize_scopes(key.scopes)), api_key_prefix=key.prefix,
                       function_allowlist=None if key.function_types is None else tuple(key.function_types))
    session.info["data_purpose"] = row.data_purpose
    session.info["governance_user"] = user
    await check_access(session, user, row.function_code, write=True, consume_input=consume_result)
    if consume_result:
        await retained_access(session, user, row, strict=True)
    return user


async def create(session, user, code, version, inputs, request_key, origin=None, kind="api"):
    """Create in the caller's transaction. This function never commits or contacts a target."""
    await check_access(session, user, code, write=True)
    session.info["function_job_created"] = False
    if not await available(session):
        raise AppError("请先应用 functions_0060_jobs 增量迁移", code="FUNCTION_JOBS_UNAVAILABLE", status_code=503)
    if (not isinstance(version, str) or not version or version == "current" or len(version) > 32
        or not isinstance(request_key, str) or not 1 <= len(request_key) <= 200
        or not isinstance(inputs, dict) or kind not in ("api", "test", "automation")):
        raise AppError("任务须提供固定版本、有效输入与幂等键", code="VALIDATION_FAILED", status_code=422)
    runtime.json_value(inputs)
    oid, actor = require_ontology_id(session), actor_of(user)
    api_key_id = await key_for_user(session, user)
    origin = invocations.safe_origin(origin or {"kind": kind, "phase": "test" if kind == "test" else "execute"})
    key = scoped_key(oid, actor, api_key_id, request_key)
    from app.db.dialects import get_adapter
    await get_adapter(session).xact_lock(session, f"functions.job.{key}")
    old = await session.scalar(select(FnJob).where(FnJob.request_key == key))
    if old is not None:
        if (old.function_code != code or old.version != version
            or old.kind != kind or old.origin != origin or old.data_purpose != session.info.get("data_purpose")):
            raise Conflict("同一任务幂等键对应的请求内容不同", code="IDEMPOTENCY_CONFLICT")
        # Equality is an internal idempotency check and never returns the retained input.
        if canonical(decode(old.input_enc)) != canonical(inputs):
            raise Conflict("同一任务幂等键对应的请求内容不同", code="IDEMPOTENCY_CONFLICT")
        await retained_access(session, user, old)
        return old
    await authorize(session, user, code)
    await require_workers_enabled(session)
    record = (await session.execute(select(Function, FnVersion).join(FnVersion, FnVersion.function_id == Function.id)
                                    .where(Function.code == code, Function.status == "published", FnVersion.ver == version)
                                    .with_for_update(read=True))).one_or_none()
    if record is None:
        raise Conflict("函数固定发布版本不可用", code="FUNCTION_VERSION_UNAVAILABLE")
    snapshot = record[1].snapshot
    if not isinstance(snapshot, dict) or snapshot.get("runtimeMode") != "remote_job":
        raise Conflict("该版本不是持久任务函数，请使用同步调用入口", code="FUNCTION_JOB_REQUIRED")
    target = remote.resolve(oid, snapshot["remote"])
    if target.mode != "remote_job":
        raise remote.unavailable("固定目标不是异步计算服务")
    validate_value(inputs, snapshot["remote"]["inputSchema"], "input")
    seconds = snapshot["remote"].get("jobTimeoutS")
    if type(seconds) is not int or not 1 <= seconds <= target.job_timeout_s:
        raise Conflict("固定任务期限不可用", code="FUNCTION_VERSION_UNAVAILABLE")
    stamp = now()
    invocation = FnInvocation(code=f"FI-{uuid4().hex}", ontology_id=oid, function_code=code,
                              version=version, runtime_mode="remote_job", kind=kind, origin=origin,
                              actor=actor, created_by=actor, status="running", started_at=stamp,
                              input_summary=invocations.summary(inputs), call_count=1,
                              success_count=0, failure_count=0)
    session.add(invocation)
    await session.flush()
    row = FnJob(code=f"FJ-{uuid4().hex}", ontology_id=oid, function_code=code, version=version,
                snapshot=snapshot, actor=actor, api_key_id=api_key_id,
                data_purpose=session.info.get("data_purpose"), origin=origin, kind=kind, request_key=key,
                input_enc=encode(inputs), invocation=invocation, state="queued", cancel_requested=False,
                started_at=stamp, deadline_at=stamp + timedelta(seconds=seconds), next_poll_at=stamp,
                created_by=actor)
    session.add(row)
    await session.flush()
    session.info["function_job_created"] = True
    return row


async def lookup(session, user, code, request_key):
    await check_access(session, user, code)
    if not await available(session):
        raise AppError("请先应用 functions_0060_jobs 增量迁移", code="FUNCTION_JOBS_UNAVAILABLE", status_code=503)
    if not isinstance(request_key, str) or not 1 <= len(request_key) <= 200:
        raise AppError("无效原请求幂等键", code="VALIDATION_FAILED", status_code=422)
    key = scoped_key(require_ontology_id(session), actor_of(user), await key_for_user(session, user), request_key)
    row = await session.scalar(select(FnJob).where(FnJob.request_key == key, FnJob.function_code == code,
                                                  FnJob.actor == actor_of(user)))
    if row is not None:
        await retained_access(session, user, row)
    return row


async def get(session, user, job_id, *, lock=False):
    if not isinstance(job_id, str) or not 1 <= len(job_id) <= 64:
        raise NotFound("函数任务不存在")
    query = select(FnJob).where(FnJob.code == job_id)
    if lock:
        query = query.with_for_update(of=FnJob).execution_options(populate_existing=True)
    row = await session.scalar(query)
    if row is None or row.actor != actor_of(user) and not user.is_ontology_admin:
        raise NotFound("函数任务不存在或无权查看")
    await check_access(session, user, row.function_code)
    await retained_access(session, user, row)
    return row


def public(row, *, include_result=True):
    binding = row.snapshot["remote"]
    unavailable = getattr(row, "_result_unavailable", None)
    operations = []
    if row.state not in TERMINAL:
        operations = ["query", "cancel"]
        if row.state == "queued" and row.submitted_at is None and not row.cancel_requested:
            operations.append("resume")
    return {"id": row.code, "jobId": row.code, "functionId": row.function_code, "version": row.version,
            "lockVersion":row.lock_version,"controlEvidence":row.control_evidence if not unavailable else {},
            "runtimeMode": "remote_job", "targetKey": binding["targetKey"], "revision": binding["revision"],
            "resourceLabels": binding.get("resourceLabels", []), "status": row.state,
            "remoteJobId": row.remote_job_id, "invocationId": row.invocation.code, "progress": row.progress,
            "cancelRequested": row.cancel_requested,
            "result": result(row) if include_result and not unavailable and row.state == "succeeded" else None,
            "resultUnavailable": unavailable,
            "errorCode": row.error_code, "errorMessage": ERROR_MESSAGES.get(row.error_code),
            "startedAt": _fmt_dt_seconds(row.started_at),
            "finishedAt": _fmt_dt_seconds(row.finished_at) if row.finished_at else None,
            "deadlineAt": _fmt_dt_seconds(row.deadline_at), "allowedOperations": operations}


async def list_page(session, user, code, page, *, status=""):
    await check_access(session, user, code)
    where = [FnJob.function_code == code]
    if not user.is_ontology_admin:
        where.append(FnJob.actor == actor_of(user))
    if status:
        if status not in ACTIVE | TERMINAL:
            raise AppError("任务状态无效", code="VALIDATION_FAILED", status_code=422)
        where.append(FnJob.state == status)
    total = await session.scalar(select(func.count()).select_from(FnJob).where(*where)) or 0
    actual = page.clamp(total)
    rows = await session.scalars(select(FnJob).where(*where).order_by(FnJob.id.desc())
                                .offset(actual.offset).limit(actual.size))
    return {"items": [public(row, include_result=False) for row in rows], "total": total,
            "page": actual.page, "size": actual.size}


def update_receipt(row):
    receipt = row.invocation
    status = {"succeeded": "succeeded", "failed": "failed", "cancelled": "failed", "unknown": "unknown"}.get(row.state, "running")
    receipt.status = status
    receipt.finished_at = now() if status == "unknown" else row.finished_at
    receipt.elapsed_ms = None
    if status != "running":
        # Unknown jobs may be reconciled months later; the existing receipt uses a 32-bit duration.
        receipt.elapsed_ms = min(2_147_483_647, max(0, round((now() - row.started_at).total_seconds() * 1000)))
    receipt.success_count = int(status == "succeeded")
    receipt.failure_count = int(status == "failed")
    receipt.result_summary = invocations.summary(result(row)) if status == "succeeded" else None
    receipt.error_code = row.error_code


async def request_cancel(session, user, row):
    row = await get(session, user, row.code, lock=True)
    await check_access(session, user, row.function_code, write=True)
    if row.state in TERMINAL:
        return row
    row.cancel_requested = True
    if row.submitted_at is None:
        row.state, row.finished_at = "cancelled", now()
        row.next_poll_at, row.error_code = None, "FUNCTION_JOB_CANCELLED"
        update_receipt(row)
    else:
        row.state, row.next_poll_at = "cancel_requested", now()
    await session.flush()
    return row


async def resume(session, user, row):
    row = await get(session, user, row.code, lock=True)
    await check_access(session, user, row.function_code, write=True)
    if row.state != "queued" or row.submitted_at is not None or row.cancel_requested:
        raise Conflict("仅能恢复服务端确认从未外发的排队任务；未知提交只能查询原任务",
                       code="FUNCTION_JOB_QUERY_ONLY")
    await require_workers_enabled(session)
    row.next_poll_at, row.error_code = now(), None
    await session.flush()
    return row


async def confirm_not_accepted(session,user,code,version,note):
    check_func(user,"functions","manage")
    if user.api_key_prefix or user.is_service_account or user.ontology_role not in ("owner","editor"):
        raise Forbidden("未受理核对必须由有权限的办理人员使用登录会话提交")
    row=await get(session,user,code,lock=True)
    if row.actor!=actor_of(user):
        raise Forbidden("只能由原办理人核对该计算请求")
    evidence=row.control_evidence or {}
    if (row.lock_version!=version or row.state!="unknown" or row.remote_job_id is not None
        or row.claim_token is not None or row.lease_until is not None and row.lease_until>now()
        or (evidence.get("lastQuery") or {}).get("status")!="not_found"):
        raise Conflict("请先查询原任务；仅在服务未找到原请求且没有远程编号时登记人工核对",code="FUNCTION_JOB_REVIEW_REQUIRED")
    from app.modules.qa.task_service import contains_credentials
    if not isinstance(note,str) or not 20<=len(note.strip())<=2000 or contains_credentials(note):
        raise AppError("请填写服务端核对依据，不能包含访问凭据",code="VALIDATION_FAILED",status_code=422)
    stamp=now()
    row.control_evidence={**evidence,"review":{"outcome":"not_accepted","by":user.id,"at":stamp.isoformat(),"note":note.strip()}}
    row.state,row.error_code,row.finished_at="failed","FUNCTION_JOB_NOT_ACCEPTED",stamp
    row.claim_token,row.lease_until,row.next_poll_at=None,None,None
    update_receipt(row)
    from app.modules.admin.repo import insert_audit
    await insert_audit(session,actor=f"{user.name}（{user.id}）",action="核对计算请求未受理",target=row.code,ip="",created_by=user.id)
    from app.modules.qa.goal_runtime import resource_reviewed
    await resource_reviewed(session,row.actor,"function",row.code)
    await session.flush()
    return row


@asynccontextmanager
async def sessions(ontology_id):
    # Receipt queries and cancellation remain available while new dispatch is paused.
    async with get_sessionmaker()() as session:
        await set_ontology_scope(session, ontology_id)
        yield session


async def locked(session, job_id):
    return await session.scalar(select(FnJob).where(FnJob.code == job_id).with_for_update(of=FnJob)
                                .execution_options(populate_existing=True))


async def claim(session, job_id, *, query_only=False):
    row = await locked(session, job_id)
    if row is None or row.state in TERMINAL or row.lease_until and row.lease_until > now():
        return None
    if row.submitted_at is None and query_only:
        return None
    if row.submitted_at is None:
        try:
            user = await original_actor(session, row, consume_result=False)
            from app.modules.qa.goal_runtime import authorize_function_dispatch
            await authorize_function_dispatch(session,user,row)
            await authorize(session, user, row.function_code)
            await retained_access(session, user, row, strict=True)
            from app.modules.governance.policy import enforce
            from app.modules.static.lineage import identity

            await enforce(session, user, [identity("function", row.function_code)], "external", unmasked=True)
            published = await session.scalar(select(Function.id).where(Function.code == row.function_code,
                                                                        Function.status == "published"))
            if published is None:
                raise Forbidden("固定函数已停用")
        except AppError:
            row.error_code, row.next_poll_at = "FUNCTION_JOB_ACCESS_CHANGED", None
            return None
    try:
        target = remote.resolve(require_ontology_id(session), row.snapshot["remote"])
        if target.mode != "remote_job":
            raise remote.unavailable()
        remote.transport_verify(target)
    except AppError:
        row.error_code, row.next_poll_at = "FUNCTION_JOB_TARGET_CHANGED", None
        if row.submitted_at is not None:
            row.state = "unknown"
            row.claim_token, row.lease_until = None, None
            update_receipt(row)
        return None
    if row.submitted_at is None:
        if now() >= row.deadline_at:
            row.state, row.finished_at = "failed", now()
            row.error_code, row.next_poll_at = "FUNCTION_JOB_EXPIRED", None
            update_receipt(row)
            return None
        try:
            await require_workers_enabled(session)
        except AppError:
            row.next_poll_at = now() + timedelta(seconds=10)
            return None
        try:
            inputs = decode(row.input_enc)
            validate_value(inputs, row.snapshot["remote"]["inputSchema"], "input")
        except AppError:
            row.error_code, row.next_poll_at = "FUNCTION_JOB_PAYLOAD_UNAVAILABLE", None
            return None
        row.submitted_at, row.state = now(), "submitting"
        operation = "submit"
        payload = {"v": 1, "requestId": row.code, "functionId": row.function_code, "version": row.version,
                   "revision": row.snapshot["remote"]["revision"], "input": inputs,
                   "deadlineAt": row.deadline_at.astimezone(UTC).isoformat()}
    else:
        if now() >= row.deadline_at:
            row.cancel_requested = True
            row.error_code = "FUNCTION_JOB_EXPIRED"
        operation = "cancel" if row.cancel_requested and row.remote_job_id else "query"
        payload = None
    row.claim_token = uuid4().hex
    row.lease_until = now() + timedelta(seconds=2 * row.snapshot["timeoutS"] + 15)
    row.next_poll_at = row.lease_until
    return {"token": row.claim_token, "target": target, "request_id": row.code,
            "revision": row.snapshot["remote"]["revision"], "timeout_s": row.snapshot["timeoutS"],
            "operation": operation, "payload": payload, "remote_job_id": row.remote_job_id,
            "cancel": row.cancel_requested}


def merge_response(row, response):
    """A verified remote terminal state wins a racing local cancellation request."""
    if row.state in TERMINAL:
        return
    state = response["status"]
    if state == "not_found":
        row.state, row.error_code, row.next_poll_at = "unknown", "FUNCTION_JOB_NOT_FOUND", None
        return
    if row.remote_job_id is not None and response["jobId"] != row.remote_job_id:
        raise AppError("原任务编号发生变化", code="FUNCTION_JOB_INVALID_RESPONSE", status_code=502)
    row.remote_job_id, row.progress = response["jobId"], response.get("progress")
    row.error_code = None
    if state in TERMINAL:
        row.state, row.finished_at, row.next_poll_at = state, now(), None
        if state == "succeeded":
            row.output_enc = encode(response["output"])
        elif state == "failed":
            row.error_code = "FUNCTION_JOB_REMOTE_FAILED"
        else:
            row.error_code = "FUNCTION_JOB_CANCELLED"
    else:
        row.state = "cancel_requested" if row.cancel_requested else state
        row.next_poll_at = now() + timedelta(seconds=5)


async def dispatch(job_id, ontology_id, *, query_only=False):
    """One bounded control round. A crashed submission is subsequently queried, never replayed."""
    async with sessions(ontology_id) as session:
        work = await claim(session, job_id, query_only=query_only)
        await session.commit()
    if work is None:
        return
    response, error = None, None
    try:
        response = await remote.job_request(work["target"], ontology_id=ontology_id,
                                            request_id=work["request_id"], revision=work["revision"],
                                            timeout_s=work["timeout_s"], operation=work["operation"],
                                            payload=work["payload"], remote_job_id=work["remote_job_id"])
        if (work["cancel"] and work["operation"] == "query"
            and response["status"] in {"queued", "running"}):
            response = await remote.job_request(work["target"], ontology_id=ontology_id,
                                                request_id=work["request_id"], revision=work["revision"],
                                                timeout_s=work["timeout_s"], operation="cancel",
                                                remote_job_id=response["jobId"])
    except Exception as exc:
        error = invocations.safe_error(exc)
        logging.getLogger(__name__).error("Function job %s control interrupted (%s, code=%s, frames=%s)",
            job_id,type(exc).__name__,error," > ".join(f"{frame.filename.rsplit(chr(92),1)[-1]}:{frame.lineno}:{frame.name}"
                for frame in traceback.extract_tb(exc.__traceback__) if "app" in frame.filename))
        if error not in ERROR_MESSAGES:
            error = "FUNCTION_JOB_INTERRUPTED"
    async with sessions(ontology_id) as session:
        row = await locked(session, job_id)
        if row is None or row.claim_token != work["token"] or row.state in TERMINAL:
            return
        if error is None:
            if work["operation"]=="query":
                row.control_evidence={**(row.control_evidence or {}),"lastQuery":{
                    "at":now().isoformat(),"status":response["status"],"requestId":response["requestId"],
                    "revision":response["revision"],"jobId":response["jobId"]}}
            try:
                merge_response(row, response)
            except AppError:
                error = "FUNCTION_JOB_INVALID_RESPONSE"
        if error:
            row.state, row.error_code, row.next_poll_at, row.finished_at = "unknown", error, None, None
        row.claim_token, row.lease_until = None, None
        update_receipt(row)
        await session.commit()
