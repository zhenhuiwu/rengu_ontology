"""Serialize submitted messages through the assistants' existing entry points."""
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Query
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


class Enqueue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel: Literal["qa", "build"]
    conversationId: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    message: str = Field(min_length=1, max_length=4000)
    requestId: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    mode: Literal["plan", "auto"] = "plan"

    @model_validator(mode="after")
    def content(self):
        from app.modules.qa.task_router import valid_unicode
        if not self.message.strip() or "\x00" in self.message or self.channel == "qa" and len(self.message) > 500:
            raise ValueError("消息为空或超过当前助手长度限制")
        valid_unicode(self.message)
        return self


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1, strict=True)
    operation: Literal["edit", "cancel", "retry"]
    message: str | None = Field(default=None, min_length=1, max_length=4000)


async def ready(session):
    return bool(await session.scalar(text("SELECT to_regclass('public.assistant_message_queue') IS NOT NULL")))


def identity(session, user):
    return (AssistantMessage.created_by == user.id, AssistantMessage.ontology_id == user.ontology_id,
        AssistantMessage.tenant_id.is_not_distinct_from(user.tenant_id),
        AssistantMessage.data_purpose.is_not_distinct_from(session.info.get("data_purpose")))


async def conversation(session, user, channel, code):
    if channel == "build":
        from app.modules.auto_ontology.conversations import owned
        from app.modules.auto_ontology.build_jobs import author
        author(user)
        return await owned(session, user, code)
    from app.modules.qa import task_service
    from app.modules.qa.models import QaSession
    from app.modules.qa.repo import user_pk
    task_service.human(user)
    row = await session.scalar(select(QaSession).where(QaSession.code == code,
        QaSession.owner_id == await user_pk(session, user.id), QaSession.ontology_id == user.ontology_id))
    if row is None:
        raise NotFound("原会话不存在")
    return row


def public(row):
    return {"id": row.code, "sequence": row.id, "channel": row.channel, "conversationId": row.conversation_id,
            "message": row.message, "mode": row.mode, "state": row.state, "version": row.lock_version,
            "error": row.error, "result": row.result,
            "editable": row.state in ("queued", "waiting") and not row.execution}


async def own(session, user, code, *, lock=False):
    statement = select(AssistantMessage).where(*identity(session, user), AssistantMessage.code == code)
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    row = await session.scalar(statement)
    if row is None:
        raise NotFound("排队消息不存在")
    await conversation(session, user, row.channel, row.conversation_id)
    return row


def progress(session, row, kind, label):
    session.add(AssistantProgress(message_id=row.id, kind=kind[:40], label=label[:300], at=now()))


@router.post("", status_code=202)
async def enqueue(body: Enqueue, session: SessionDep, user: CurrentUserDep):
    from app.common.context import ViewContext
    from app.modules.qa.task_service import human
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
    fingerprint = digest(body.model_dump())
    if old:
        if old.request_digest != fingerprint:
            raise Conflict("原消息编号对应不同内容", code="IDEMPOTENCY_CONFLICT")
        await conversation(session, user, old.channel, old.conversation_id)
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
    row = AssistantMessage(code="MSG-" + uuid4().hex, channel=body.channel, conversation_id=sid,
        created_by=user.id, tenant_id=user.tenant_id, data_purpose=session.info.get("data_purpose"),
        request_key=key, request_digest=fingerprint, message=body.message.strip(), mode=body.mode,
        state="queued", execution={}, result={})
    session.add(row)
    await session.flush()
    progress(session, row, "queued", "已加入队列，等待前一项结束")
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
            func.row_number().over(partition_by=AssistantProgress.message_id, order_by=AssistantProgress.id.desc()).label("position")
        ).where(AssistantProgress.message_id.in_([row.id for row in items])).subquery()
        events = await session.execute(select(ranked).where(ranked.c.position <= 9).order_by(ranked.c.id.desc()))
        for event in events:
            events_by_message.setdefault(event.message_id, []).append(event)
    result = []
    for row in items:
        events = events_by_message.get(row.id, [])
        result.append({**public(row), "progressHasMore": len(events) > 8,
            "progress": [{"id": e.id, "kind": e.kind, "label": e.label} for e in reversed(events[:8])]})
    return {"items": result, "nextBefore": history[19].id if len(history) > 20 else None}


@router.get("/messages/{code}/progress")
async def progress_history(code: str, session: SessionDep, user: CurrentUserDep, after: int = Query(0, ge=0)):
    row = await own(session, user, code)
    events = list(await session.scalars(select(AssistantProgress).where(AssistantProgress.message_id == row.id,
        AssistantProgress.id > after).order_by(AssistantProgress.id).limit(11)))
    return {"items": [{"id": event.id, "label": event.label, "kind": event.kind} for event in events[:10]],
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
        if row.channel == "qa" and row.execution:
            from app.common.context import ViewContext
            from app.modules.qa.workbench_service import recover
            original = await recover(session, user, ViewContext(), row.execution.get("clientMessageId", row.code))
            if not original["accepted"]:
                row.execution = {"_refreshContext": True}
                progress(session, row, "context_refreshed", "已核对原请求未接收，重试时读取最新会话范围")
        if row.channel == "build" and row.result.get("replyError"):
            # A failed authoring reply has rolled back its proposed plan. Retain that reply and retry generation.
            previous = [*row.execution.get("_priorRequests", []), row.execution.get("requestId")]
            row.execution = {"_retryId": str(uuid4()), "_priorRequests": [value for value in previous if value]}
            row.result = {}
        row.state, row.error = "queued", None
        progress(session, row, "retry", "继续原消息及原请求编号")
    elif body.operation == "cancel" and (row.state in ("queued", "failed") or row.state == "waiting" and not row.execution):
        row.state, row.finished_at = "cancelled", now()
        progress(session, row, "cancelled", "已移出队列")
    elif body.operation == "edit" and row.state in ("queued", "waiting") and not row.execution:
        try:
            value = Enqueue(channel=row.channel, conversationId=row.conversation_id, message=body.message or "", requestId="edit", mode=row.mode)
        except ValueError:
            raise AppError("消息为空、超长或包含不支持的内容", code="VALIDATION_FAILED", status_code=422) from None
        row.message = value.message.strip()
    else:
        raise Conflict("当前消息已开始处理，无法修改排队内容", code="ASSISTANT_QUEUE_STARTED")
    await session.flush()
    return public(row)
