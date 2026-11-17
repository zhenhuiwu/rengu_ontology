"""Author-owned persistent dialogue, with original plans retained across stages."""
import json
from uuid import UUID, uuid4

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import exists, select, text
from sqlalchemy.exc import IntegrityError

from app.common.auth import CurrentUserDep, check_func
from app.core.errors import AppError, Conflict, Forbidden, NotFound, VersionConflict
from app.db.dialects import get_adapter
from app.db.session import SessionDep
from app.modules.auto_ontology import build_plans as plans
from app.modules.auto_ontology.build_conversation import ChatIn, Selection, Turn, converse
from app.modules.auto_ontology.build_jobs import author, plan_out, safe_error, now
from app.modules.auto_ontology.models import BuildConversation, BuildMessage, BuildPlan

router = APIRouter()


class ImportedTurn(Turn):
    planId: str | None = Field(default=None, min_length=1, max_length=64)


class CreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    clientKey: str = Field(pattern=r"^[a-f0-9]{32,64}$")
    title: str = Field(default="新建对话", min_length=1, max_length=120)
    planId: str | None = Field(default=None, min_length=1, max_length=64)
    history: list[ImportedTurn] = Field(default_factory=list)

    @model_validator(mode="after")
    def safe_import(self):
        if len(json.dumps(self.model_dump(), ensure_ascii=False)) > 250000:
            raise ValueError("本次旧对话导入内容过长，请保留原缓存并分开整理")
        plans.clean_json(self.title)
        for turn in self.history:
            plans.clean_json(turn.model_dump())
        return self


class RenameIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=120)
    version: int = Field(ge=1, strict=True)

    @model_validator(mode="after")
    def safe_title(self):
        plans.clean_json(self.title)
        if not self.title.strip():
            raise ValueError("请输入对话名称")
        return self


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1, max_length=4000)
    requestId: UUID
    version: int = Field(ge=1, strict=True)
    selected: Selection | None = None
    planId: str | None = Field(default=None, min_length=1, max_length=64)
    lockVersion: int | None = Field(default=None, ge=1, strict=True)

    @model_validator(mode="after")
    def safe_request(self):
        if (self.planId is None) != (self.lockVersion is None):
            raise ValueError("须同时提供构建计划编号和版本")
        plans.clean_json(self.model_dump(mode="json"))
        return self


async def ready(session):
    if "build_conversations_ready" not in session.info:
        session.info["build_conversations_ready"] = bool(await session.scalar(text("SELECT to_regclass('public.ontology_build_conversation') IS NOT NULL")))
    if not session.info["build_conversations_ready"]:
        raise Conflict("构建对话保存需要完成平台数据库升级", code="BUILD_CONVERSATION_MIGRATION_REQUIRED")


def scope(session, user):
    return (BuildConversation.ontology_id == user.ontology_id, BuildConversation.created_by == user.id,
        BuildConversation.tenant_id.is_not_distinct_from(user.tenant_id),
        BuildConversation.data_purpose.is_not_distinct_from(session.info.get("data_purpose")))


def permitted(user, row):
    return all(plans.can_author(user, target) for target in row.required_targets)


async def owned(session, user, code, *, lock=False, content=True):
    await ready(session)
    check_func(user, "releases", "manage")
    if lock and not await get_adapter(session).try_xact_lock(session, f"build-conversation:{user.ontology_id}:{code}"):
        raise Conflict("本对话正在处理上一条请求，请稍后读取原记录", code="BUILD_CONVERSATION_BUSY")
    query = select(BuildConversation).where(*scope(session, user), BuildConversation.code == code)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = await session.scalar(query)
    if row is None:
        raise NotFound("构建对话不存在或不属于当前账号")
    if content and not permitted(user, row):
        raise Forbidden("当前权限无法读取本对话涉及的定义内容")
    return row


def summary(row):
    return {"id": row.code, "title": row.title, "version": row.lock_version, "messageCount": row.message_count}


def request_id_text(key):
    if isinstance(key, str) and len(key) == 32 and all(c in "0123456789abcdef" for c in key):
        return f"{key[0:8]}-{key[8:12]}-{key[12:16]}-{key[16:20]}-{key[20:32]}"
    return None


def message_out(row, plan_codes, *, pending=False):
    code = plan_codes.get(row.plan_id)
    value = {
        "seq": row.seq, "role": row.role, "content": row.content,
        "planId": code, "source": row.source, "error": row.error,
    }
    if pending:
        value["pending"] = True
        request_id = request_id_text(row.request_key)
        if request_id:
            value["requestId"] = request_id
    return value


async def page(session, user, row, before=0):
    rows = list(await session.scalars(select(BuildMessage).where(BuildMessage.conversation_id == row.id,
        BuildMessage.seq <= row.message_count,
        BuildMessage.seq < before if before else True).order_by(BuildMessage.seq.desc()).limit(31)))
    ids = {m.plan_id for m in rows[:30] if m.plan_id}
    if row.plan_id:
        ids.add(row.plan_id)
    plan_codes = dict((await session.execute(select(BuildPlan.id, BuildPlan.code).where(BuildPlan.id.in_(ids)))).all()) if ids else {}
    visible = list(reversed(rows[:30]))
    user_keys = [item.request_key for item in visible if item.role == "user" and item.request_key]
    answered = set(await session.scalars(select(BuildMessage.request_key).where(
        BuildMessage.conversation_id == row.id, BuildMessage.role == "assistant",
        BuildMessage.seq <= row.message_count, BuildMessage.request_key.in_(user_keys),
    ))) if user_keys else set()
    items = [
        message_out(item, plan_codes, pending=item.role == "user" and item.request_key not in answered)
        for item in visible
    ]
    plan = await plans.get_plan(session, user, plan_codes[row.plan_id]) if row.plan_id else None
    return {**summary(row), "messages": items, "nextBefore": rows[29].seq if len(rows) > 30 else None,
            "plan": await plan_out(session, user, plan) if plan else None,
            "origin": getattr(row, "origin", None) or {}}


@router.post("/assistant/conversations", status_code=201)
async def create(body: CreateIn, session: SessionDep, user: CurrentUserDep):
    author(user)
    await ready(session)
    key = plans.digest([user.id, user.ontology_id, user.tenant_id, session.info.get("data_purpose"), body.clientKey])
    await get_adapter(session).xact_lock(session, f"build-conversation-create:{key}")
    previous = await session.scalar(select(BuildConversation).where(*scope(session, user), BuildConversation.client_key == key))
    fingerprint = plans.digest(body.model_dump(exclude={"clientKey"}))
    if previous:
        if previous.create_digest != fingerprint:
            raise Conflict("原创建标识已用于其他对话内容", code="IDEMPOTENCY_CONFLICT")
        if not permitted(user, previous):
            raise Forbidden()
        return await page(session, user, previous)
    codes = {turn.planId for turn in body.history if turn.planId}
    if body.planId:
        codes.add(body.planId)
    linked = {code: await plans.get_plan(session, user, code) for code in codes}
    row = BuildConversation(code="BUILDCHAT-" + uuid4().hex, title=body.title.strip() or "新建对话",
        created_by=user.id, created_at=now(), updated_at=now(), client_key=key, create_digest=fingerprint, tenant_id=user.tenant_id,
        data_purpose=session.info.get("data_purpose"), plan_id=linked[body.planId].id if body.planId else None,
        required_targets=sorted({s["target"] for plan in linked.values() for s in plan.steps}), message_count=len(body.history))
    session.add(row)
    await session.flush()
    for seq, turn in enumerate(body.history, 1):
        session.add(BuildMessage(conversation_id=row.id, seq=seq, role=turn.role, content=turn.content,
            source="browser_import", request_key=f"import-{seq}", request_digest=plans.digest(turn.model_dump()),
            plan_id=linked[turn.planId].id if turn.planId else None, created_by=user.id))
    await session.flush()
    return await page(session, user, row)


@router.get("/assistant/conversations")
async def listing(session: SessionDep, user: CurrentUserDep, after: int = Query(0, ge=0), planId: str | None = Query(None, max_length=64)):
    await ready(session)
    check_func(user, "releases", "manage")
    query = select(BuildConversation).where(*scope(session, user), BuildConversation.id < after if after else True)
    if planId:
        plan = await plans.get_plan(session, user, planId)
        query = query.where((BuildConversation.plan_id == plan.id) | exists().where(
            BuildMessage.conversation_id == BuildConversation.id, BuildMessage.plan_id == plan.id))
    rows = list(await session.scalars(query.order_by(BuildConversation.id.desc()).limit(26)))
    value = {"items": [summary(row) for row in rows[:25] if permitted(user, row)], "nextAfter": rows[24].id if len(rows) > 25 else None}
    if not after and not planId:
        recent = await session.scalars(select(BuildConversation).where(*scope(session, user))
            .order_by(BuildConversation.updated_at.desc(), BuildConversation.id.desc()).limit(25))
        value["recentId"] = next((row.code for row in recent if permitted(user, row)), None)
    return value


@router.get("/assistant/conversations/{code}")
async def detail(code: str, session: SessionDep, user: CurrentUserDep, before: int = Query(0, ge=0)):
    return await page(session, user, await owned(session, user, code), before)


@router.patch("/assistant/conversations/{code}")
async def rename(code: str, body: RenameIn, session: SessionDep, user: CurrentUserDep):
    row = await owned(session, user, code, lock=True)
    if body.version != row.lock_version:
        raise VersionConflict()
    row.title = body.title.strip()
    row.updated_at = now()
    await session.flush()
    return summary(row)


@router.delete("/assistant/conversations/{code}", status_code=204)
async def remove(code: str, session: SessionDep, user: CurrentUserDep):
    row = await owned(session, user, code, lock=True, content=False)
    await session.delete(row)


async def recall(session, row, decision, *, user=None):
    kind = decision["kind"]
    if kind == "history_plan":
        from app.modules.auto_ontology.build_conversation import plan_context
        code, key = decision.get("planId"), decision.get("stepKey")
        if set(decision) - {"kind", "planId", "stepKey"} or not isinstance(code, str) or not 1 <= len(code) <= 64:
            raise ValueError("历史阶段参数无效")
        if key is not None and (not isinstance(key, str) or not 1 <= len(key) <= 40):
            raise ValueError("历史步骤参数无效")
        plan = await plans.get_plan(session, user, code)
        attached = plan.id == row.plan_id or await session.scalar(select(exists().where(
            BuildMessage.conversation_id == row.id, BuildMessage.plan_id == plan.id, BuildMessage.seq <= row.message_count)))
        if not attached:
            raise ValueError("历史阶段不属于本对话")
        value = plan_context(plan)
        if key is not None:
            value["steps"] = [step for step in value["steps"] if step["key"] == key]
            if not value["steps"]:
                raise ValueError("历史步骤不存在")
        else:
            value["steps"] = [{**{field: step[field] for field in ("key", "target", "targetId", "dependsOn", "state")},
                "name": step["patch"].get("name") or step["patch"].get("title"),
                "fields": list(step["patch"]), "receipt": step.get("receipt")} for step in value["steps"]]
        return value
    if kind == "history_search":
        if set(decision) - {"kind", "query", "after"}:
            raise ValueError("历史搜索参数无效")
        query, after = decision.get("query", ""), decision.get("after", 0)
        if not isinstance(query, str) or not query.strip() or len(query) > 200 or type(after) is not int or after < 0:
            raise ValueError("历史搜索须提供关键词和有效游标")
        statement = select(BuildMessage).where(BuildMessage.conversation_id == row.id,
            BuildMessage.seq > after, BuildMessage.seq <= row.message_count,
            BuildMessage.content.icontains(query.strip(), autoescape=True)).order_by(BuildMessage.seq).limit(11)
        rows = list(await session.scalars(statement))
        return {"items": [{"seq": m.seq, "role": m.role, "excerpt": m.content[:800]} for m in rows[:10]],
            "previewOnly": True, "nextAfter": rows[9].seq if len(rows) > 10 else None}
    if set(decision) - {"kind", "before"}:
        raise ValueError("历史读取参数无效")
    before = decision.get("before", row.message_count + 1)
    if type(before) is not int or before < 1:
        raise ValueError("历史读取游标无效")
    rows = list(await session.scalars(select(BuildMessage).where(BuildMessage.conversation_id == row.id,
        BuildMessage.seq < min(before, row.message_count + 1)).order_by(BuildMessage.seq.desc()).limit(6)))
    ids = {m.plan_id for m in rows[:5] if m.plan_id}
    codes = dict((await session.execute(select(BuildPlan.id, BuildPlan.code).where(BuildPlan.id.in_(ids)))).all()) if ids else {}
    return {"items": [{"seq": m.seq, "role": m.role, "content": m.content, "source": m.source, "planId": codes.get(m.plan_id)} for m in reversed(rows[:5])],
        "nextBefore": rows[4].seq if len(rows) > 5 else None}


@router.post("/assistant/conversations/{code}/messages")
async def send(code: str, body: MessageIn, session: SessionDep, user: CurrentUserDep):
    author(user)
    row = await owned(session, user, code, lock=True)
    request_key = body.requestId.hex
    fingerprint = plans.digest(body.model_dump(mode="json", exclude={"requestId", "version", "lockVersion"}))
    previous = await session.scalar(select(BuildMessage).where(BuildMessage.conversation_id == row.id,
        BuildMessage.request_key == request_key, BuildMessage.role == "assistant"))
    if previous:
        if previous.request_digest != fingerprint:
            raise Conflict("该消息标识已用于其他内容", code="IDEMPOTENCY_CONFLICT")
        value = await page(session, user, row)
        return {**value, "replyError": previous.error}
    saved_user = await session.scalar(select(BuildMessage).where(BuildMessage.conversation_id == row.id,
        BuildMessage.request_key == request_key, BuildMessage.role == "user"))
    if saved_user and saved_user.request_digest != fingerprint:
        raise Conflict("该消息标识已用于其他内容", code="IDEMPOTENCY_CONFLICT")

    async def linked_plan(explicit=None):
        chosen = explicit
        if chosen:
            linked = await plans.get_plan(session, user, chosen)
            attached = row.plan_id == linked.id or await session.scalar(select(exists().where(
                BuildMessage.conversation_id == row.id, BuildMessage.plan_id == linked.id)))
            if not attached:
                raise Conflict("请选择本对话关联的构建阶段", code="BUILD_CONVERSATION_PLAN_MISMATCH")
            return linked
        if row.plan_id:
            return await plans.get_plan(session, user, await session.scalar(
                select(BuildPlan.code).where(BuildPlan.id == row.plan_id)))
        return None

    if saved_user is None:
        if body.version != row.lock_version:
            raise VersionConflict("对话已在其他页面更新，请重新读取后继续")
        plan = await linked_plan(body.planId)
        row.message_count += 1
        session.add(BuildMessage(conversation_id=row.id, seq=row.message_count, role="user", content=body.prompt,
            request_key=request_key, request_digest=fingerprint, plan_id=plan.id if plan else None, created_by=user.id))
        row.updated_at = now()
        try:
            await session.flush()
            await session.commit()
        except IntegrityError:
            await session.rollback()
            row = await owned(session, user, code, lock=True)
            saved_user = await session.scalar(select(BuildMessage).where(BuildMessage.conversation_id == row.id,
                BuildMessage.request_key == request_key, BuildMessage.role == "user"))
            if saved_user is None or saved_user.request_digest != fingerprint:
                raise Conflict("该消息标识已用于其他内容", code="IDEMPOTENCY_CONFLICT")
            plan = await plans.get_plan(session, user, await session.scalar(
                select(BuildPlan.code).where(BuildPlan.id == saved_user.plan_id))) if saved_user.plan_id else await linked_plan()
        else:
            row = await owned(session, user, code, lock=True)
    elif saved_user.plan_id:
        plan = await plans.get_plan(session, user, await session.scalar(
            select(BuildPlan.code).where(BuildPlan.id == saved_user.plan_id)))
    else:
        plan = await linked_plan()
    recent = list(await session.scalars(select(BuildMessage).where(BuildMessage.conversation_id == row.id,
        BuildMessage.request_key != request_key).order_by(BuildMessage.seq.desc()).limit(8)))
    history = [Turn(role=m.role, content=m.content) for m in reversed(recent)]
    while len(json.dumps([m.model_dump() for m in history], ensure_ascii=False)) > 55000:
        history.pop(0)
    request = ChatIn(prompt=body.prompt, history=history, selected=body.selected,
        planId=plan.code if plan else None, lockVersion=(body.lockVersion or plan.lock_version) if plan else None)
    accessed = set(row.required_targets)
    error = None
    original_code = plan.code if plan else None
    try:
        async with session.begin_nested():
            reply = await converse(request, session, user, conversation=row, accessed=accessed)
            plans.clean_json(reply["message"])
    except AppError as cause:
        if cause.status_code in (401, 403):
            raise
        error = safe_error(cause)
        reply = {"message": error["message"]}
        plan = await plans.get_plan(session, user, original_code) if original_code else None
    if reply.get("plan"):
        plan = await plans.get_plan(session, user, reply["plan"]["id"])
        accessed.update(step["target"] for step in plan.steps)
    if plan:
        row.plan_id = plan.id
    row.message_count += 1
    session.add(BuildMessage(conversation_id=row.id, seq=row.message_count, role="assistant", content=reply["message"],
        request_key=request_key, request_digest=fingerprint, plan_id=plan.id if plan else None,
        created_by=user.id, error=error))
    row.required_targets = sorted(accessed)
    row.updated_at = now()
    await session.flush()
    value = await page(session, user, row)
    return {**value, "replyError": error}
