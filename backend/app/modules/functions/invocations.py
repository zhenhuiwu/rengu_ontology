"""Invocation receipts survive the caller's rollback; records contain shapes, never payload values."""

import asyncio
import re
from contextlib import contextmanager
from datetime import timedelta
from functools import wraps
from uuid import uuid4

from sqlalchemy import case, func, select, text, update

from app.common.ontology import require_ontology_id, set_ontology_scope
from app.core import clock
from app.core.errors import AppError
from app.core.schema import _fmt_dt_seconds
from app.db.session import get_sessionmaker
from app.modules.functions.models import FnInvocation

PRODUCTION = ("api", "action", "rule", "automation", "goal")
NONPRODUCTION_PHASES = {"test", "trial", "dry-run", "dry_run", "preflight", "preview", "validate"}


def summary(value, depth=0):
    """No raw strings, numbers, keys or hashes: low-entropy secrets must not be recoverable."""
    kind = {
        type(None): "null",
        bool: "boolean",
        int: "number",
        float: "number",
        str: "string",
        dict: "object",
        list: "array",
        tuple: "array",
    }.get(type(value), "other")
    result = {"type": kind}
    if isinstance(value, dict):
        result["fields"] = len(value)
        if depth < 2:
            result["types"] = sorted({summary(item, depth + 1)["type"] for item in value.values()})
    elif isinstance(value, (list, tuple)):
        result["items"] = len(value)
        if depth < 2:
            result["types"] = sorted({summary(item, depth + 1)["type"] for item in value[:32]})
    elif isinstance(value, str):
        result["length"] = len(value)
    return result


def safe_origin(value):
    if not isinstance(value, dict):
        return {"kind": "internal"}
    origin = {
        "kind": value.get("kind")
        if value.get("kind") in (*PRODUCTION, "test", "trial", "internal")
        else "internal"
    }
    for key in (
        "runId",
        "stepId",
        "phase",
        "eventId",
        "ruleId",
        "actionId",
        "queryId",
        "metricId",
        "parentInvocationId",
    ):
        item = value.get(key)
        if (
            isinstance(item, str)
            and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", item)
            and not re.search(r"rg_(?:live|test)_|bearer|password|secret", item, re.I)
        ):
            origin[key] = item
    from app.common.source_read import sanitize_snapshot
    source_read = sanitize_snapshot(value.get("sourceRead"))
    if source_read:
        origin["sourceRead"] = source_read
    return origin


def invocation_kind(origin):
    if origin.get("phase") in NONPRODUCTION_PHASES:
        return "test" if origin["phase"] == "test" else "trial"
    return origin["kind"]


def safe_error(error):
    if isinstance(error, asyncio.CancelledError):
        return "FUNCTION_CANCELLED"
    code = error.code if isinstance(error, AppError) else "FUNCTION_EXECUTION_FAILED"
    return (
        code
        if isinstance(code, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", code)
        else "FUNCTION_EXECUTION_FAILED"
    )


@contextmanager
def invocation_origin(session, fallback):
    previous = session.info.get("function_origin")
    session.info["function_origin"] = {**fallback, **(previous or {})}
    try:
        yield
    finally:
        if previous is None:
            session.info.pop("function_origin", None)
        else:
            session.info["function_origin"] = previous


async def available(session):
    return bool(await session.scalar(text("SELECT to_regclass('public.fn_invocation') IS NOT NULL")))


def unavailable(invocation_id=None):
    return AppError(
        "函数调用记录不可写，请应用 functions_0055_invocation 增量迁移或核对服务状态",
        code="FUNCTION_INVOCATION_LOG_UNAVAILABLE",
        status_code=503,
        details={"invocationId": invocation_id} if invocation_id else None,
    )


async def begin(session, user, *, ontology_id, code, version, mode, inputs, origin=None):
    if session is not None and require_ontology_id(session) != ontology_id:
        raise AppError("函数调用工作空间不一致", code="ONTOLOGY_CONTEXT_REQUIRED", status_code=403)
    if session is not None and not await available(session):
        raise unavailable()
    origin = safe_origin(
        origin if origin is not None else session.info.get("function_origin") if session is not None else None
    )
    invocation_id = f"FI-{uuid4().hex}"
    actor = getattr(user, "id", None)
    try:
        async with get_sessionmaker()() as journal:
            await set_ontology_scope(journal, ontology_id)
            journal.add(
                FnInvocation(
                    code=invocation_id,
                    ontology_id=ontology_id,
                    function_code=code,
                    version=version,
                    runtime_mode=mode,
                    kind=invocation_kind(origin),
                    origin=origin,
                    actor=actor,
                    created_by=actor,
                    status="running",
                    started_at=clock.now(),
                    input_summary=summary(inputs),
                )
            )
            await journal.commit()
    except Exception:
        raise unavailable() from None
    if session is not None:
        session.info["last_function_invocation"] = invocation_id
    return invocation_id


async def finish(
    ontology_id,
    invocation_id,
    *,
    status,
    elapsed_ms,
    result=None,
    error=None,
    call_count=1,
    success_count=None,
    failure_count=None,
    result_summary=None,
    source_read=None,
):
    try:
        async with get_sessionmaker()() as journal:
            await set_ontology_scope(journal, ontology_id)
            origin_patch = {}
            if isinstance(source_read, dict) and source_read.get("dataSources"):
                current_origin = await journal.scalar(
                    select(FnInvocation.origin).where(FnInvocation.code == invocation_id)
                )
                if isinstance(current_origin, dict) and "sourceRead" not in current_origin:
                    origin_patch["origin"] = {**current_origin, "sourceRead": source_read}
            result_write = await journal.execute(
                update(FnInvocation)
                .where(FnInvocation.code == invocation_id, FnInvocation.status == "running")
                .values(
                    status=status,
                    finished_at=clock.now(),
                    elapsed_ms=elapsed_ms,
                    call_count=call_count,
                    success_count=int(status == "succeeded") if success_count is None else success_count,
                    failure_count=int(status == "failed") if failure_count is None else failure_count,
                    result_summary=result_summary
                    if result_summary is not None
                    else summary(result)
                    if status == "succeeded"
                    else None,
                    error_code=safe_error(error) if error else None,
                    lock_version=FnInvocation.lock_version + 1,
                    **origin_patch,
                )
            )
            if result_write.rowcount != 1:
                raise ValueError
            await journal.commit()
    except Exception:
        raise unavailable(invocation_id) from None


async def stats(session, codes):
    if not codes or not await available(session):
        return {}
    records = await session.execute(
        select(
            FnInvocation.function_code,
            func.sum(FnInvocation.call_count),
            func.sum(FnInvocation.elapsed_ms)
            / func.nullif(
                func.sum(case((FnInvocation.elapsed_ms.is_not(None), FnInvocation.call_count), else_=0)), 0
            ),
            func.count().filter(FnInvocation.status == "running"),
        )
        .where(
            FnInvocation.function_code.in_(codes),
            FnInvocation.kind.in_(PRODUCTION),
            FnInvocation.started_at >= clock.now() - timedelta(days=7),
        )
        .group_by(FnInvocation.function_code)
    )
    return {
        code: {
            "calls7d": count,
            "avgMs": round(average) if average is not None else 0,
            "calls7dIncomplete": pending > 0,
        }
        for code, count, average, pending in records
    }


def public(row):
    return {
        "id": row.code,
        "invocationId": row.code,
        "functionId": row.function_code,
        "version": row.version,
        "runtimeMode": row.runtime_mode,
        "kind": row.kind,
        "origin": {key: value for key, value in row.origin.items() if key != "sourceRead"},
        "actor": row.actor,
        "status": row.status,
        "startedAt": _fmt_dt_seconds(row.started_at),
        "finishedAt": _fmt_dt_seconds(row.finished_at) if row.finished_at else None,
        "elapsedMs": row.elapsed_ms,
        "inputSummary": row.input_summary,
        "callCount": row.call_count,
        "successCount": row.success_count,
        "failureCount": row.failure_count,
        "countFinal": row.finished_at is not None,
        "resultSummary": row.result_summary,
        "errorCode": row.error_code,
    }


async def list_page(session, user, code, page, *, kind="", status=""):
    from app.modules.functions.service import detail
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity

    await detail(session, code)
    await enforce(session, user, [identity("function", code)], "read")
    if not await available(session):
        raise unavailable()
    where = [FnInvocation.function_code == code]
    if kind:
        where.append(FnInvocation.kind == kind)
    if status:
        where.append(FnInvocation.status == status)
    total = await session.scalar(select(func.count()).select_from(FnInvocation).where(*where)) or 0
    actual = page.clamp(total)
    rows = await session.scalars(
        select(FnInvocation)
        .where(*where)
        .order_by(FnInvocation.id.desc())
        .offset(actual.offset)
        .limit(actual.size)
    )
    return {"items": [public(row) for row in rows], "total": total, "page": actual.page, "size": actual.size}


class InvocationBatch:
    """One durable receipt per function/version/origin, with real attempted/completed counts."""

    def __init__(self, session, user):
        self.session, self.user, self.records, self.attempts = session, user, {}, 0

    async def begin(self, *, ontology_id, code, version, mode, inputs, origin):
        if self.attempts >= 40_004:
            raise AppError("规则函数调用记录超过整轮容量", code="FUNCTION_RULE_LIMIT", status_code=422)
        key = (code, version, mode, repr(sorted(safe_origin(origin).items())))
        if key not in self.records:
            invocation_id = await begin(
                self.session,
                self.user,
                ontology_id=ontology_id,
                code=code,
                version=version,
                mode=mode,
                inputs=inputs,
                origin=origin,
            )
            self.records[key] = {
                "id": invocation_id,
                "ontology_id": ontology_id,
                "count": 0,
                "success": 0,
                "failure": 0,
                "elapsed": 0,
                "error": None,
                "result": None,
                "unknown": False,
                "source_read": None,
            }
        row = self.records[key]
        row["count"] += 1
        self.attempts += 1
        self.session.info["last_function_invocation"] = row["id"]
        return row

    def complete(self, row, *, elapsed_ms, result=None, error=None, source_read=None):
        row["elapsed"] += elapsed_ms
        if isinstance(source_read, dict) and source_read.get("dataSources") and row["source_read"] is None:
            row["source_read"] = source_read
        if error is not None:
            row["failure"] += 1
            row["error"] = error
            row["unknown"] = row["unknown"] or safe_error(error) in {
                "FUNCTION_REMOTE_TIMEOUT",
                "FUNCTION_REMOTE_UNAVAILABLE",
                "FUNCTION_CANCELLED",
            }
        else:
            row["success"] += 1
            row["result"] = summary(result)

    async def close(self):
        for row in self.records.values():
            status = (
                "unknown"
                if row["unknown"] or row["success"] + row["failure"] != row["count"]
                else "failed"
                if row["failure"]
                else "succeeded"
            )
            await finish(
                row["ontology_id"],
                row["id"],
                status=status,
                elapsed_ms=row["elapsed"],
                result_summary={
                    "batch": True,
                    "attempted": row["count"],
                    "succeeded": row["success"],
                    "failed": row["failure"],
                    "resultShape": row["result"],
                },
                error=row["error"],
                call_count=row["count"],
                success_count=row["success"],
                failure_count=row["failure"],
                source_read=row["source_read"],
            )


def batch_invocations(function):
    """Rule loops keep pooled journal writes out of the per-object calculation path."""

    @wraps(function)
    async def wrapped(session, user, *args, **kwargs):
        if session.info.get("function_batch") is not None:
            return await function(session, user, *args, **kwargs)
        batch = InvocationBatch(session, user)
        session.info["function_batch"] = batch
        try:
            index = 1 if function.__name__ == "run_rule" else 0
            definition = kwargs.get("definition") or (
                args[index] if len(args) > index and isinstance(args[index], dict) else {}
            )
            fallback = {
                "kind": "rule",
                "ruleId": definition.get("id", ""),
                "phase": "execute" if kwargs.get("internal") or function.__name__ == "dispatch" else "trial",
            }
            if function.__name__ == "dispatch":
                fallback.update(
                    ruleId=kwargs.get("rule_code"),
                    eventId=kwargs.get("event_id"),
                    runId=kwargs.get("event_id"),
                )
            with invocation_origin(session, fallback):
                return await function(session, user, *args, **kwargs)
        finally:
            session.info.pop("function_batch", None)
            await asyncio.shield(batch.close())

    return wrapped


def action_invocations(function):
    @wraps(function)
    async def wrapped(session, user, *args, **kwargs):
        if function.__name__ == "business_edits":
            run, definition = args[:2]
            fallback = {
                "kind": "action",
                "runId": getattr(run, "code", None) if getattr(run, "code", None) != "DRY-RUN" else None,
                "actionId": getattr(run, "action_type_code", definition.get("id", "")),
                "phase": "execute" if kwargs.get("apply") else "preflight",
            }
        else:
            definition = args[0]
            fallback = {"kind": "action", "actionId": definition.get("id", ""), "phase": "preflight"}
        with invocation_origin(session, fallback):
            return await function(session, user, *args, **kwargs)

    return wrapped
