"""Durable one-shot dispatch for write operations from the connector console."""
import asyncio
from contextvars import ContextVar
from datetime import datetime, timedelta
import hashlib
import json
import re
from uuid import uuid4

from sqlalchemy import select

from app.common.ontology import require_ontology_id
from app.core import clock
from app.core.errors import AppError, Conflict, NotFound
from app.db.dialects import get_adapter
from app.modules.data.secrets import decrypt_password, encrypt_password

delivery_id = ContextVar("connector_delivery_id", default=None)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                     allow_nan=False).encode()).hexdigest()


async def lookup(session, user, *, run_id=None, key=None, lock=False):
    from app.modules.integration.protocol_transports import ExtFetchAudit

    stmt = select(ExtFetchAudit).where(ExtFetchAudit.ontology_id == require_ontology_id(session),
                                       ExtFetchAudit.principal == user.id, ExtFetchAudit.request_key.is_not(None))
    stmt = stmt.where(ExtFetchAudit.trace_id == run_id) if run_id else stmt.where(ExtFetchAudit.request_key == key)
    row = await session.scalar((stmt.with_for_update() if lock else stmt).execution_options(populate_existing=True))
    if row and row.receipt["purposeHash"] != digest(session.info.get("data_purpose")):
        raise NotFound("该用途下没有此执行回执")
    return row


def public(row):
    if row is None:
        raise NotFound("执行回执不存在")
    state = row.status
    if state == "running" and clock.now() >= datetime.fromisoformat(row.receipt["deadline"]):
        state = "unknown"
    payload = {}
    if row.receipt.get("result"):
        decoded = decrypt_password(row.receipt["result"])
        if decoded:
            payload = json.loads(decoded)
    return {"data": None, **payload, "runId": row.trace_id, "status": state, "ok": state == "succeeded",
            "sysCode": row.sys_code, "opCode": row.op_code, "errorCode": row.error_code,
            "reconciliation": row.receipt.get("reconciliation")}


def replay(row, sys_code, op_code, inputs):
    if row.request_digest != digest([sys_code, op_code, inputs]):
        raise Conflict("原请求编号对应不同操作或参数", code="IDEMPOTENCY_CONFLICT")
    return public(row)


async def dispatch(session, user, system, operation, inputs, key):
    from app.modules.integration.protocol_transports import ExtFetchAudit, execute_connector_operation

    if not key or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", key):
        raise AppError("写入操作须携带有效的 Idempotency-Key", code="IDEMPOTENCY_KEY_REQUIRED", status_code=422)
    await get_adapter(session).xact_lock(session, "connector.request." + digest([user.id, key]))
    row = await lookup(session, user, key=key)
    if row:
        return replay(row, system.code, operation.code, inputs)
    started = clock.now()
    timeout = max(1, min(operation.timeout_ms / 1000, 60))
    run_id = "CXR-" + uuid4().hex
    row = ExtFetchAudit(
        ontology_id=require_ontology_id(session), trace_id=run_id, request_key=key, principal=user.id,
        request_digest=digest([system.code, operation.code, inputs]), sys_code=system.code, op_id=operation.id, op_code=operation.code,
        protocol=system.protocol or "http_rest", actor=user.id, caller_kind="api:" + operation.purpose,
        status="running", at=started, elapsed_ms=0, from_cache=False,
        receipt={"purposeHash": digest(session.info.get("data_purpose")),
                 "deadline": (started + timedelta(seconds=timeout + 10)).isoformat()},
    )
    session.add(row)
    await session.commit()  # A retry must find the run even if the process dies after sending.
    try:
        async with asyncio.timeout(timeout):
            result = await execute_connector_operation(
                session, user, system.code, operation.code, inputs,
                definition=(system, operation), allowed_purposes=("action", "emit"), delivery_key=run_id,
            )
        state, error_code = "succeeded", None
    except Exception as exc:
        # Lost responses, remote failures and unparsable receipts require reconciliation.
        upstream = exc.details.get("upstreamStatus") if isinstance(exc, AppError) and isinstance(exc.details, dict) else None
        rejected = isinstance(exc, AppError) and (
            exc.status_code < 500 or exc.code in {"MQ_DRIVER_MISSING", "MQ_HOST_UNRESOLVABLE"}
            or upstream in {401, 403, 404, 405, 413, 415, 422}
        )
        state = "failed" if rejected else "unknown"
        error_code = getattr(exc, "code", None) or type(exc).__name__
        result = {"errorMessage": "需要核对外部执行结果" if state == "unknown" else exc.message}
        await session.rollback()
    row = await lookup(session, user, run_id=run_id, lock=True)
    if row.status == "running":
        row.status, row.error_code = state, str(error_code)[:64] if error_code else None
        row.elapsed_ms = max(0, int((clock.now() - started).total_seconds() * 1000))
        row.receipt = {**row.receipt, "result": encrypt_password(json.dumps(result, ensure_ascii=False))}
        await session.flush()
    return public(row)
