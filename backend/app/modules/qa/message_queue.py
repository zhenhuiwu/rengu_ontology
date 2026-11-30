"""Serialize submitted messages through the assistants' existing entry points."""
from collections import OrderedDict
import json
import re
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select, text

from app.common.auth import CurrentUserDep
from app.core.clock import now
from app.core.errors import AppError, Conflict, NotFound
from app.db.dialects import get_adapter
from app.db.session import SessionDep
from app.modules.qa.queue_models import AssistantMessage, AssistantProgress
from app.modules.qa.resource_catalog import digest

router = APIRouter(prefix="/assistant-queue")
ACTIVE = ("queued", "running", "waiting", "failed")
_MAX_PENDING_CORRECTIONS = 512
_PENDING_CORRECTIONS: OrderedDict[str, dict[str, Any]] = OrderedDict()
_CREDENTIAL_PREFIX = re.compile(r"rg_(?:live|test)_|(?<![a-z0-9_])sk-|\bBearer\s+", re.I)


def store_correction_context(code: str, ctx: dict[str, Any] | None) -> None:
    if not code or not isinstance(ctx, dict) or not ctx:
        return
    _PENDING_CORRECTIONS[code] = dict(ctx)
    _PENDING_CORRECTIONS.move_to_end(code)
    while len(_PENDING_CORRECTIONS) > _MAX_PENDING_CORRECTIONS:
        _PENDING_CORRECTIONS.popitem(last=False)


def peek_correction_context(code: str | None) -> dict[str, Any] | None:
    if not code:
        return None
    value = _PENDING_CORRECTIONS.get(code)
    return dict(value) if isinstance(value, dict) else None


def pop_correction_context(code: str | None) -> dict[str, Any] | None:
    if not code:
        return None
    value = _PENDING_CORRECTIONS.pop(code, None)
    return dict(value) if isinstance(value, dict) else None


class Enqueue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel: Literal["qa", "build"]
    conversationId: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    taskId: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    message: str = Field(min_length=1, max_length=4000)
    requestId: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    mode: Literal["plan", "auto"] = "plan"
    thinking_enabled: bool | None = Field(default=None, alias="thinkingEnabled", strict=True)
    correctionContext: dict[str, Any] | None = None

    @model_validator(mode="after")
    def content(self):
        from app.modules.qa.task_router import valid_unicode
        from app.modules.qa.task_service import contains_credentials
        if self.taskId and (self.channel != "qa" or not self.conversationId):
            raise ValueError("选择已有任务时须指定它所在的问答会话")
        if self.channel != "qa" and self.thinking_enabled is not None:
            raise ValueError("思考模式仅适用于智能助手消息")
        if not self.message.strip() or "\x00" in self.message or self.channel == "qa" and len(self.message) > 500:
            raise ValueError("消息为空或超过当前助手长度限制")
        valid_unicode(self.message)
        if contains_credentials(self.message) or _CREDENTIAL_PREFIX.search(self.message):
            raise ValueError("消息不能包含敏感凭据")
        if self.correctionContext is not None:
            if not isinstance(self.correctionContext, dict):
                raise ValueError("纠偏上下文必须为对象")
            try:
                raw = json.dumps(self.correctionContext, ensure_ascii=False)
            except (TypeError, ValueError) as exc:
                raise ValueError("纠偏上下文包含不支持的数据类型") from exc
            if len(raw) > 4096 or "\x00" in raw:
                raise ValueError("纠偏上下文超长或包含非法字符")
            valid_unicode(raw)
            if contains_credentials(self.correctionContext):
                raise ValueError("纠偏上下文不能包含敏感凭据")
        return self


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1, strict=True)
    operation: Literal["edit", "cancel", "retry"]
    message: str | None = Field(default=None, min_length=1, max_length=4000)


async def ready(session):
    from app.core.schema_probe import relation_exists

    return await relation_exists(session, "public.assistant_message_queue")


def identity(session, user):
    return (AssistantMessage.created_by == user.id, AssistantMessage.ontology_id == user.ontology_id,
        AssistantMessage.tenant_id.is_not_distinct_from(user.tenant_id),
        AssistantMessage.data_purpose.is_not_distinct_from(session.info.get("data_purpose")))


async def preview_scope(session, user):
    from app.core.config import get_settings
    from app.modules.governance.policy import policy_roles
    from app.modules.qa.catalog_revision import current
    from app.modules.qa.ontology_subgraph import _auth_signature

    revision = await current(session)
    return digest([user.ontology_id, _auth_signature(session, user), sorted(user.roles),
                   sorted(await policy_roles(session, user)), revision or "unreleased",
                   get_settings().effective_governance_enabled])


async def conversation(session, user, channel, code):
    if channel == "build":
        from app.modules.auto_ontology.conversations import owned
        from app.modules.auto_ontology.build_jobs import author
        author(user)
        return await owned(session, user, code)
    from app.modules.qa.workbench_service import human
    from app.modules.qa.models import QaSession
    from app.modules.qa.repo import user_pk
    human(user)
    row = await session.scalar(select(QaSession).where(QaSession.code == code,
        QaSession.owner_id == await user_pk(session, user.id), QaSession.ontology_id == user.ontology_id))
    if row is None:
        raise NotFound("原会话不存在")
    return row


def _has_started_execution(execution: dict | None) -> bool:
    if not isinstance(execution, dict):
        return False
    return any(not str(k).startswith("_") for k in execution)


def public(row):
    return {"id": row.code, "sequence": row.id, "channel": row.channel, "conversationId": row.conversation_id,
            "message": row.message, "mode": row.mode, "state": row.state, "version": row.lock_version,
            **({"thinkingEnabled": row.execution["_thinkingEnabled"]} if "_thinkingEnabled" in (row.execution or {}) else {}),
            "startedAt": row.started_at.isoformat() if row.started_at else None,
            "error": row.error, "result": row.result,
            "editable": row.state in ("queued", "waiting") and not _has_started_execution(row.execution)}


async def own(session, user, code, *, lock=False):
    statement = select(AssistantMessage).where(*identity(session, user), AssistantMessage.code == code)
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    row = await session.scalar(statement)
    if row is None:
        raise NotFound("排队消息不存在")
    await conversation(session, user, row.channel, row.conversation_id)
    return row


def progress(session, row, kind, label, detail=None):
    session.add(AssistantProgress(message_id=row.id, kind=kind[:40], label=label[:300], detail=detail, at=now()))


@router.post("", status_code=202)
async def enqueue(body: Enqueue, session: SessionDep, user: CurrentUserDep):
    from app.common.context import ViewContext
    from app.modules.qa.workbench_service import human
    if body.channel == "qa":
        human(user)
    else:
        from app.modules.auto_ontology.build_jobs import author
        author(user)
    if not await ready(session):
        raise AppError("消息队列需要完成平台升级", code="ASSISTANT_QUEUE_MIGRATION_REQUIRED", status_code=503)
    key = digest([user.id, user.ontology_id, user.tenant_id, session.info.get("data_purpose"), body.requestId])
    await get_adapter(session).xact_lock(session, "assistant.enqueue." + key)
    old = await session.scalar(select(AssistantMessage).where(*identity(session, user), AssistantMessage.request_key == key))
    omitted = {field for field in ("taskId", "thinking_enabled") if getattr(body, field) is None}
    fingerprint = digest(body.model_dump(by_alias=True, exclude=omitted))
    if old:
        if old.request_digest != fingerprint:
            raise Conflict("原消息编号对应不同内容", code="IDEMPOTENCY_CONFLICT")
        await conversation(session, user, old.channel, old.conversation_id)
        if body.correctionContext and old.state in ("queued", "waiting"):
            if peek_correction_context(old.code) is None:
                store_correction_context(old.code, body.correctionContext)
            if not (old.execution or {}).get("_correctionContext"):
                old.execution = {**(old.execution or {}), "_correctionContext": dict(body.correctionContext)}
        return public(old)
    sid = body.conversationId
    if sid is None:
        if body.channel == "qa":
            from app.modules.qa.router import create_session
            from app.modules.qa.schemas import SessionCreateIn
            sid = (await create_session(SessionCreateIn(), session, user, ViewContext())).id
        else:
            from app.modules.auto_ontology.conversations import create, CreateIn
            sid = (await create(CreateIn(clientKey=key), session, user))["id"]
    await conversation(session, user, body.channel, sid)
    initial_exec = {"_correctionContext": dict(body.correctionContext)} if body.correctionContext else {}
    if body.thinking_enabled is not None:
        initial_exec["_thinkingEnabled"] = body.thinking_enabled
    if body.taskId:
        from app.modules.qa.workbench_service import queue_context
        await queue_context(session, user, sid, task_id=body.taskId)
        initial_exec["_selectedTaskId"] = body.taskId
    row = AssistantMessage(code="MSG-" + uuid4().hex, channel=body.channel, conversation_id=sid,
        created_by=user.id, tenant_id=user.tenant_id, data_purpose=session.info.get("data_purpose"),
        request_key=key, request_digest=fingerprint, message=body.message.strip(), mode=body.mode,
        state="queued", execution=initial_exec, result={})
    session.add(row)
    await session.flush()
    if body.correctionContext:
        store_correction_context(row.code, body.correctionContext)
    progress(session, row, "queued", "已加入队列，等待前一项结束")
    from app.modules.qa.wakeup import notify_queue

    notify_queue(user.ontology_id, sid)
    return public(row)


@router.get("")
async def listing(session: SessionDep, user: CurrentUserDep, channel: Literal["qa", "build"], conversationId: str,
                  before: int = Query(0, ge=0)):
    await conversation(session, user, channel, conversationId)
    statement = select(AssistantMessage).where(*identity(session, user), AssistantMessage.channel == channel,
        AssistantMessage.conversation_id == conversationId)
    pending = list(await session.scalars(statement.where(AssistantMessage.state.in_(ACTIVE)).order_by(AssistantMessage.id)))
    history = list(await session.scalars(statement.where(AssistantMessage.state.not_in(ACTIVE),
        AssistantMessage.id < before if before else True).order_by(AssistantMessage.id.desc()).limit(21)))
    items = sorted([*pending, *history[:20]], key=lambda row: row.id)
    events_by_message = {}
    if items:
        ranked = select(AssistantProgress.id, AssistantProgress.message_id, AssistantProgress.kind, AssistantProgress.label,
            AssistantProgress.detail,
            func.row_number().over(partition_by=AssistantProgress.message_id, order_by=AssistantProgress.id.desc()).label("position")
        ).where(AssistantProgress.message_id.in_([row.id for row in items])).subquery()
        events = await session.execute(select(ranked).where(ranked.c.position <= 9).order_by(ranked.c.id.desc()))
        for event in events:
            events_by_message.setdefault(event.message_id, []).append(event)
    result = []
    scope = None
    for row in items:
        events = events_by_message.get(row.id, [])
        item = {**public(row), "progressHasMore": len(events) > 8,
            "progress": [
                {"id": e.id, "kind": e.kind, "label": e.label, **({"detail": e.detail} if e.detail else {})}
                for e in reversed(events[:8])
            ]}
        preview = (row.execution or {}).get("_answerPreview") if channel in ("qa", "build") and row.state == "running" else None
        if (isinstance(preview, dict) and isinstance(preview.get("text"), str)
                and isinstance(preview.get("expiresAt"), (int, float)) and preview["expiresAt"] > now().timestamp()):
            scope = scope or await preview_scope(session, user)
            if scope and preview.get("scope") == scope:
                item["previewText"] = preview["text"]
        result.append(item)
    return {"items": result, "nextBefore": history[19].id if len(history) > 20 else None}


@router.get("/messages/{code}/progress")
async def progress_history(code: str, session: SessionDep, user: CurrentUserDep, after: int = Query(0, ge=0)):
    row = await own(session, user, code)
    events = list(await session.scalars(select(AssistantProgress).where(AssistantProgress.message_id == row.id,
        AssistantProgress.id > after).order_by(AssistantProgress.id).limit(11)))
    return {"items": [{"id": event.id, "label": event.label, "kind": event.kind,
                       **({"detail": event.detail} if event.detail else {})} for event in events[:10]],
            "nextAfter": events[9].id if len(events) > 10 else None}


@router.get("/requests/{nonce}")
async def recover(nonce: str, session: SessionDep, user: CurrentUserDep):
    key = digest([user.id, user.ontology_id, user.tenant_id, session.info.get("data_purpose"), nonce])
    await get_adapter(session).xact_lock(session, "assistant.enqueue." + key)
    row = await session.scalar(select(AssistantMessage).where(*identity(session, user), AssistantMessage.request_key == key))
    if row is None:
        return {"found": False}
    await conversation(session, user, row.channel, row.conversation_id)
    return {"found": True, "item": public(row)}


@router.patch("/{code}")
async def change(code: str, body: Change, session: SessionDep, user: CurrentUserDep):
    row = await own(session, user, code, lock=True)
    if row.lock_version != body.version:
        raise Conflict("消息状态已变化，请读取最新队列", code="VERSION_CONFLICT")
    if body.operation == "retry" and row.state == "failed":
        saved_correction = (
            dict(row.execution["_correctionContext"])
            if isinstance(row.execution, dict)
            and isinstance(row.execution.get("_correctionContext"), dict)
            and row.execution["_correctionContext"]
            else peek_correction_context(row.code)
        )
        if row.channel == "qa" and row.execution:
            from app.common.context import ViewContext
            from app.modules.qa.workbench_service import recover
            original = await recover(session, user, ViewContext(), row.execution.get("clientMessageId", row.code))
            if not original["accepted"]:
                row.execution = {
                    "_refreshContext": True,
                    **{key: row.execution[key] for key in ("_selectedTaskId", "_thinkingEnabled") if key in row.execution},
                    **({"_correctionContext": saved_correction} if saved_correction else {}),
                }
                progress(session, row, "context_refreshed", "已核对原请求未接收，重试时读取最新会话范围")
        if row.channel == "build" and row.result.get("replyError"):
            # A failed authoring reply has rolled back its proposed plan. Retain that reply and retry generation.
            previous = [*row.execution.get("_priorRequests", []), row.execution.get("requestId")]
            row.execution = {
                "_retryId": str(uuid4()),
                "_priorRequests": [value for value in previous if value],
                **({"_correctionContext": saved_correction} if saved_correction else {}),
            }
            row.result = {}
        if saved_correction:
            store_correction_context(row.code, saved_correction)
        from app.modules.qa.wakeup import clear_cancel

        clear_cancel(row.code)
        row.state, row.error = "queued", None
        progress(session, row, "retry", "继续原消息及原请求编号")
    elif body.operation == "cancel" and row.state in ("queued", "running", "waiting", "failed"):
        was_active = row.state in ("running", "waiting")
        row.state, row.finished_at = "cancelled", now()
        prev_exec = dict(row.execution) if isinstance(row.execution, dict) else {}
        prev_exec.pop("_answerPreview", None)
        prev_exec["_cancelRequested"] = True
        row.execution = prev_exec
        pop_correction_context(row.code)
        progress(session, row, "cancelled", "已取消执行" if was_active else "已移出队列")
        from app.modules.qa.wakeup import request_cancel

        request_cancel(
            row.code,
            ontology_id=getattr(user, "ontology_id", None),
            conversation_id=row.conversation_id,
        )
    elif body.operation == "edit" and row.state in ("queued", "waiting") and not _has_started_execution(row.execution):
        try:
            value = Enqueue(channel=row.channel, conversationId=row.conversation_id, message=body.message or "", requestId="edit", mode=row.mode)
        except ValueError:
            raise AppError("消息为空、超长或包含不支持的内容", code="VALIDATION_FAILED", status_code=422) from None
        row.message = value.message.strip()
    else:
        raise Conflict("当前消息已开始处理，无法修改排队内容", code="ASSISTANT_QUEUE_STARTED")
    await session.flush()
    from app.modules.qa.wakeup import notify_queue

    notify_queue(getattr(user, "ontology_id", None), row.conversation_id)
    return public(row)


@router.get("/stream")
async def stream_queue(
    request: Request,
    session: SessionDep,
    user: CurrentUserDep,
    channel: Literal["qa", "build"],
    conversationId: str,
):
    """Real-time 4-track SSE stream (`snapshot`, `answer_delta`, `reasoning_delta`, `trace_step`, `build_job_progress`).

    A-07 & QA-2: Does NOT close FastAPI's SessionDep prematurely, and serves live token/reasoning/trace
    deltas directly from the in-process stream queue without 350ms DB polling.
    """
    import asyncio
    from fastapi.responses import StreamingResponse
    from app.common.auth import resolve_user
    from app.jobs.scope import scoped_sessions
    from app.modules.admin.login import fixture_identity_enabled, session_user
    from app.modules.qa.stream import HEADERS, MEDIA_TYPE, sse
    from app.modules.qa.wakeup import subscribe_stream

    await conversation(session, user, channel, conversationId)
    oid = user.ontology_id
    uid = user.id
    tenant_id = user.tenant_id
    purpose = session.info.get("data_purpose")
    initial = await listing(session, user, channel, conversationId, before=0)

    async def read_snapshot() -> dict:
        async with scoped_sessions(oid, worker=False)() as read_sess:
            read_sess.info["data_purpose"] = purpose
            if not fixture_identity_enabled() and (await session_user(read_sess, request)).code != uid:
                raise NotFound("会话身份已变化")
            actor = await resolve_user(read_sess, uid, tenant_id)
            return await listing(read_sess, actor, channel, conversationId, before=0)

    async def generate():
        async with subscribe_stream(oid, conversationId) as stream_q:
            snapshot = initial
            yield sse("snapshot", snapshot)
            while True:
                if await request.is_disconnected():
                    return
                try:
                    active = any(item["state"] in ("running", "queued") for item in snapshot["items"])
                    wait_s = 2.5 if active else 15.0
                    need_refresh = False
                    try:
                        pkt = await asyncio.wait_for(stream_q.get(), timeout=wait_s)
                        if pkt["event"] == "refresh":
                            need_refresh = True
                        else:
                            yield sse(pkt["event"], pkt["data"])
                            # Drain any immediately queued incremental events before yielding control.
                            for _ in range(16):
                                if stream_q.empty():
                                    break
                                nxt = stream_q.get_nowait()
                                if nxt["event"] == "refresh":
                                    need_refresh = True
                                else:
                                    yield sse(nxt["event"], nxt["data"])
                    except TimeoutError:
                        need_refresh = active
                        if not active:
                            yield ": keepalive\n\n"
                    if need_refresh:
                        latest = await read_snapshot()
                        if latest != snapshot:
                            snapshot = latest
                            yield sse("snapshot", snapshot)
                        else:
                            yield ": keepalive\n\n"
                except asyncio.CancelledError:
                    return
                except AppError:
                    yield sse("snapshot", {"items": [], "nextBefore": None})
                    return
                except Exception:
                    return

    return StreamingResponse(generate(), media_type=MEDIA_TYPE, headers=HEADERS)
