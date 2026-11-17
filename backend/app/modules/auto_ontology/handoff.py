"""User-initiated, idempotent handoff from a retained answer to the authoring conversation."""
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.common.auth import CurrentUserDep
from app.core.errors import Conflict, NotFound
from app.db.dialects import get_adapter
from app.db.session import SessionDep
from app.modules.auto_ontology import build_plans as plans, conversations
from app.modules.auto_ontology.build_jobs import author, now
from app.modules.auto_ontology.models import BuildConversation, BuildMessage

router = APIRouter()


class FromAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sessionId: str = Field(min_length=1, max_length=64)
    turnId: str = Field(min_length=1, max_length=64)


@router.post("/assistant/conversations:from-answer")
async def from_answer(body: FromAnswer, session: SessionDep, user: CurrentUserDep):
    from app.modules.qa.models import QaSession, QaTurn
    from app.modules.qa.retained import authorize_history

    author(user)
    await conversations.ready(session)
    turn = await session.scalar(select(QaTurn).join(QaSession, QaSession.id == QaTurn.session_id).where(
        QaSession.code == body.sessionId, QaTurn.code == body.turnId,
        QaTurn.ontology_id == user.ontology_id, QaSession.ontology_id == user.ontology_id))
    if turn is None or turn.is_seed:
        raise NotFound("原问题不存在")
    await authorize_history(session, user, turn)
    needs = ((turn.snapshot or {}).get("answer") or {}).get("engineeringNeeds", [])
    return await create_handoff(session, user, {"kind": "qa_answer", "sessionId": body.sessionId,
        "turnId": body.turnId}, turn.question or "", needs)


class FromGoal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    taskId: str = Field(min_length=1, max_length=64)


@router.post("/assistant/conversations:from-goal")
async def from_goal(body: FromGoal, session: SessionDep, user: CurrentUserDep):
    from app.modules.qa import task_service
    author(user)
    await conversations.ready(session)
    task = await task_service.own(session, user, body.taskId)
    needs = (task.context.get("goalRuntime") or {}).get("engineeringNeeds", [])
    return await create_handoff(session, user, {"kind": "qa_goal", "taskId": task.code}, task.goal, needs)


async def create_handoff(session, user, source, question, needs):
    from app.modules.qa.ontology_readiness import inspect, ReadinessQuery
    client_key = plans.digest(["ontology-engineering", source])
    key = plans.digest([user.id, user.ontology_id, user.tenant_id, session.info.get("data_purpose"), client_key])
    await get_adapter(session).xact_lock(session, f"build-conversation-create:{key}")
    existing = await session.scalar(select(BuildConversation).where(*conversations.scope(session, user), BuildConversation.client_key == key))
    if existing:
        return await conversations.page(session, user, await conversations.owned(session, user, existing.code))
    if not isinstance(needs, list) or not 1 <= len(needs) <= 20:
        raise Conflict("原记录没有可交接的工程缺口，请重新核对原问题", code="BUILD_HANDOFF_UNAVAILABLE")
    diagnoses = []
    for need in needs:
        try:
            query = ReadinessQuery.model_validate({"objectType": need["objectType"], "fields": need.get("fields", [])})
        except (ValueError, KeyError, TypeError):
            raise Conflict("原缺口记录不完整，请在智能助手中重新核对", code="BUILD_HANDOFF_UNAVAILABLE") from None
        diagnoses.append(await inspect(session, user, query.model_dump(mode="json", by_alias=True), authoring=True))
    unresolved = [item for item in diagnoses if item["readiness"] != "configured"]
    if not unresolved:
        raise Conflict("相关工程配置已补齐，请回到原问题重新读取实际数据", code="BUILD_HANDOFF_ALREADY_READY")
    prompt = "请继续处理关联的原问题，沿已有对象补齐本体工程配置，并保留原业务范围。"
    prompt += "\n需核对的对象\n" + "\n".join(
        f"- {item['name']}"
        for item in unresolved)
    prompt += "\n请先重新检查当前配置、读取真实来源定义，形成补齐方案。保存后核对可用性，再回到原问题验证。"
    if len(prompt) > 4000:
        raise Conflict("原问题涉及的对象范围较大，请从构建助手按对象分阶段接续", code="BUILD_HANDOFF_SCOPE_TOO_LARGE")
    created = await conversations.create(conversations.CreateIn(clientKey=client_key, title="补齐本体工程"), session, user)
    row = await conversations.owned(session, user, created["id"], lock=True)
    origin = {**source, "question": question, "objects": [item["objectType"] for item in unresolved],
              "requests": [{"objectType": item["objectType"], "fields": item["requestedFields"]} for item in unresolved]}
    plans.clean_json(origin)
    row.origin = origin
    row.required_targets = ["object"]
    request_id = UUID(plans.digest([row.code, "initial-engineering-request"])[:32])
    message = conversations.MessageIn(prompt=prompt, requestId=request_id, version=row.lock_version)
    row.message_count = 1
    session.add(BuildMessage(conversation_id=row.id, seq=1, role="user", content=prompt, source="qa_handoff",
        request_key=request_id.hex, request_digest=plans.digest(message.model_dump(mode="json", exclude={"requestId", "version", "lockVersion"})),
        created_by=user.id, created_at=now()))
    await session.flush()
    return await conversations.page(session, user, row)
