"""Normal UI/API entry points for bounded data-quality goals and event bindings."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import Field, field_validator
from sqlalchemy import func, select

from app.common.auth import CurrentUserDep
from app.common.ontology import require_ontology_id, require_workers_enabled
from app.core.errors import AppError, Conflict, IdempotencyConflict, NotFound
from app.db.dialects import get_adapter
from app.db.session import SessionDep
from app.modules.admin.repo import insert_audit
from app.modules.event.models import Event, EventSource, EventType
from app.modules.qa import quality_goals, quality_triggers, resource_discovery, task_agent, task_service
from app.modules.qa.quality_trigger_models import QualityGoalEvent, QualityGoalTrigger
from app.modules.qa.task_models import QaTask
from app.modules.qa.task_router import ControlIn, TaskCode, task_schema_ready, valid_unicode


async def schema_ready(session: SessionDep, user: CurrentUserDep):
    await task_schema_ready(session, user)
    if not await quality_triggers.ready(session):
        raise AppError(
            "数据质量目标存储尚未就绪，请应用0071增量迁移", code="QA_TASK_SCHEMA_NOT_READY", status_code=503
        )


router = APIRouter(prefix="/quality-goals", dependencies=[Depends(schema_ready)])
Nonce = Annotated[
    str, Header(alias="Idempotency-Key", min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
]


class TriggerIn(quality_goals.QualityGoalIn):
    name: str = Field(min_length=1, max_length=128, pattern=r"^[^\x00]+$")
    event_type: str = Field(min_length=1, max_length=64, pattern=r"^[^\x00]+$")
    enabled: bool = True
    lock_version: int | None = Field(default=None, ge=1, strict=True)
    _valid_text = field_validator("name", "event_type")(valid_unicode)


def config_of(body):
    return {
        "relationIds": body.relation_ids,
        "requireClean": body.require_clean,
        "requireStreaming": body.require_streaming,
        **({"timeBudgetMinutes": body.time_budget_minutes} if body.time_budget_minutes is not None else {}),
    }


def public_trigger(row, event_code):
    return {
        "id": row.code,
        "name": row.name,
        "eventType": event_code,
        **row.config,
        "enabled": row.enabled,
        "lockVersion": row.lock_version,
        "error": row.last_error,
    }


@router.get("/resources")
async def resources(
    session: SessionDep,
    user: CurrentUserDep,
    section: str = Query(pattern="^(relations|events)$"),
    q: str = Query(default="", max_length=200),
    offset: int = Query(default=0, ge=0, le=1000000),
    relation_ids: list[str] = Query(default=[], alias="relationId", max_length=12),
):
    catalog = await task_agent.contract(session, user)
    if section == "events":
        endpoints = {
            r[side] for r in catalog["relations"] if r["id"] in relation_ids for side in ("from", "to")
        }
        eligible = set(
            await session.scalars(
                select(EventType.code).where(
                    EventType.source.in_((EventSource.sync, EventSource.external)),
                    EventType.obj_kind.in_(endpoints) if relation_ids else True,
                )
            )
        )
        catalog["events"] = [item for item in catalog.get("events", []) if item["id"] in eligible]
    return resource_discovery.search(catalog, q, section=section, offset=offset)


@router.post("", status_code=201)
async def create_goal(
    body: quality_goals.QualityGoalIn,
    session: SessionDep,
    user: CurrentUserDep,
    response: Response,
    idempotency_key: Nonce,
):
    config = config_of(body)
    row, created = await task_service.create(
        session,
        user,
        quality_goals.description(config),
        None,
        idempotency_key,
        task_type="goal-agent-v1",
        quality_goal=config,
    )
    if not created:
        response.status_code = 200
    return await task_service.public(session, user, row)


@router.get("/triggers")
async def triggers(session: SessionDep, user: CurrentUserDep):
    rows = await session.execute(
        select(QualityGoalTrigger, EventType.code)
        .join(EventType)
        .where(
            QualityGoalTrigger.owner_code == user.id,
            QualityGoalTrigger.retired_at.is_(None),
        )
        .order_by(QualityGoalTrigger.id.desc())
    )
    return {"items": [public_trigger(row, code) for row, code in rows]}


async def save_trigger(session, user, request, row, body):
    if body.enabled:
        await require_workers_enabled(session)
    event, config, contract = await quality_triggers.binding(session, user, body.event_type, config_of(body))
    await quality_triggers.close_waiting(session, row.id)
    row.name, row.event_type_id, row.config = body.name.strip(), event.id, config
    if not row.name:
        raise AppError("请输入触发名称", code="VALIDATION_FAILED", status_code=422)
    row.enabled, row.enabled_at = body.enabled, task_service.now()
    row.contract_fingerprint, row.release_id = contract["fingerprint"], contract["releaseId"]
    row.data_purpose, row.last_error = session.info.get("data_purpose"), None
    await session.flush()
    await insert_audit(
        session,
        actor=f"{user.name}（{user.id}）",
        action="保存数据质量触发",
        target=row.code,
        ip=request.client.host if request.client else "",
        created_by=user.id,
    )
    return public_trigger(row, event.code)


@router.post("/triggers", status_code=201)
async def create_trigger(
    body: TriggerIn,
    session: SessionDep,
    user: CurrentUserDep,
    request: Request,
    response: Response,
    idempotency_key: Nonce,
):
    if body.lock_version is not None:
        raise Conflict("新建触发不应包含已有版本")
    code = "QGT-" + task_service.scoped_key(require_ontology_id(session), user.id, idempotency_key)[:48]
    await get_adapter(session).xact_lock(session, code)
    old = await session.scalar(select(QualityGoalTrigger).where(QualityGoalTrigger.code == code))
    if old:
        event = await session.get(EventType, old.event_type_id)
        if (
            old.owner_code != user.id
            or old.retired_at
            or old.name != body.name.strip()
            or old.config != config_of(body)
            or old.enabled != body.enabled
            or event.code != body.event_type
        ):
            raise IdempotencyConflict("该创建请求已用于另一份触发配置")
        response.status_code = 200
        return public_trigger(old, event.code)
    row = QualityGoalTrigger(code=code, owner_code=user.id, tenant_id=user.tenant_id, created_by=user.id)
    # Validate before attaching the incomplete row to avoid autoflush during capability discovery.
    result = await save_trigger(session, user, request, row, body)
    session.add(row)
    await session.flush()
    return {**result, "lockVersion": row.lock_version}


async def owned(session, user, code):
    row = await session.scalar(
        select(QualityGoalTrigger)
        .where(
            QualityGoalTrigger.code == code,
            QualityGoalTrigger.owner_code == user.id,
            QualityGoalTrigger.retired_at.is_(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise NotFound("触发配置不存在或无权维护")
    return row


@router.put("/triggers/{code}")
async def edit_trigger(
    code: TaskCode, body: TriggerIn, session: SessionDep, user: CurrentUserDep, request: Request
):
    row = await owned(session, user, code)
    if row.lock_version != body.lock_version:
        raise Conflict("配置已变化，请刷新后编辑", code="VERSION_CONFLICT")
    return await save_trigger(session, user, request, row, body)


@router.delete("/triggers/{code}", status_code=204)
async def retire_trigger(
    code: TaskCode,
    session: SessionDep,
    user: CurrentUserDep,
    request: Request,
    lock_version: int = Query(alias="lockVersion", ge=1),
):
    row = await owned(session, user, code)
    if row.lock_version != lock_version:
        raise Conflict("配置已变化，请刷新后删除", code="VERSION_CONFLICT")
    row.enabled, row.retired_at = False, task_service.now()
    await quality_triggers.close_waiting(session, row.id)
    await insert_audit(
        session,
        actor=f"{user.name}（{user.id}）",
        action="删除数据质量触发",
        target=row.code,
        ip=request.client.host if request.client else "",
        created_by=user.id,
    )
    return Response(status_code=204)


@router.post("/triggers/{code}:pause")
async def pause_trigger(
    code: TaskCode, body: ControlIn, session: SessionDep, user: CurrentUserDep, request: Request
):
    row = await owned(session, user, code)
    if row.lock_version != body.expected_version:
        raise Conflict("配置已变化，请刷新后暂停", code="VERSION_CONFLICT")
    row.enabled = False
    await quality_triggers.close_waiting(session, row.id)
    await session.flush()
    await insert_audit(
        session,
        actor=f"{user.name}（{user.id}）",
        action="暂停数据质量触发",
        target=row.code,
        ip=request.client.host if request.client else "",
        created_by=user.id,
    )
    event = await session.get(EventType, row.event_type_id)
    return public_trigger(row, event.code)


@router.get("/triggers/{code}/runs")
async def runs(
    code: TaskCode,
    session: SessionDep,
    user: CurrentUserDep,
    page: int = Query(default=1, ge=1),
    size: int = Query(default=10, ge=1, le=50),
):
    row = await owned(session, user, code)
    total = await session.scalar(
        select(func.count()).select_from(QualityGoalEvent).where(QualityGoalEvent.trigger_id == row.id)
    )
    records = await session.execute(
        select(QualityGoalEvent, Event.code, QaTask.code, QaTask.state)
        .join(Event, QualityGoalEvent.event_id == Event.id)
        .outerjoin(QaTask, QualityGoalEvent.task_id == QaTask.id)
        .where(QualityGoalEvent.trigger_id == row.id)
        .order_by(QualityGoalEvent.id.desc())
        .offset((page - 1) * size)
        .limit(size)
    )
    return {
        "items": [
            {"eventId": event, "taskId": task, "state": state or receipt.state, "error": receipt.error}
            for receipt, event, task, state in records
        ],
        "total": total,
        "page": page,
        "size": size,
    }
