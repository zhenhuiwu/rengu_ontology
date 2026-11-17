"""Human-owned current-data tasks with explicit goal, message and confirmation contracts."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Path, Query, Response
from pydantic import ConfigDict, Field, field_validator
from sqlalchemy import func, select, text

from app.common.auth import CurrentUserDep
from app.common.pagination import PageParams
from app.core.errors import AppError
from app.core.schema import ApiModel
from app.db.session import SessionDep
from app.modules.qa import task_service as service
from app.modules.qa.task_models import QaTask, QaTaskStep


async def task_schema_ready(session: SessionDep, user: CurrentUserDep):
    service.human(user)
    columns = await session.execute(
        text("""
        SELECT c.relname, a.attname
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid
        WHERE n.nspname = 'public' AND c.relname IN ('qa_task', 'qa_task_step')
          AND c.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped
    """)
    )
    available = {tuple(row) for row in columns}
    required = {
        (model.__tablename__, column.name)
        for model in (QaTask, QaTaskStep)
        for column in model.__table__.columns
    }
    if not required <= available:
        raise AppError(
            "任务存储尚未就绪，请管理员审核并应用0068-0070任务增量迁移后重试",
            code="QA_TASK_SCHEMA_NOT_READY",
            status_code=503,
        )


router = APIRouter(prefix="/tasks", tags=["qa-read-tasks"], dependencies=[Depends(task_schema_ready)])
TaskCode = Annotated[str, Path(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]


def valid_unicode(value):
    if value is not None:
        try:
            value.encode("utf-8")
        except UnicodeError:
            raise ValueError("内容包含无效Unicode字符") from None
        if service.contains_credentials(value):
            raise ValueError("任务文本不能包含API密钥或Bearer凭据")
    return value


class CreateIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    goal: str = Field(min_length=1, max_length=1000, pattern=r"^[^\x00]+$")
    relation_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[^\x00]+$")
    read_mode: Literal["current"] = "current"
    task_type: Literal["relationship-integrity-v1", "goal-agent-v1"] = "relationship-integrity-v1"
    allow_actions: bool = Field(default=False, strict=True)
    _valid_unicode = field_validator("goal", "relation_id")(valid_unicode)


class ControlIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1, strict=True)


class InputIn(ControlIn):
    question_id: str = Field(min_length=1, max_length=40)
    relation_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[^\x00]+$")
    text: str | None = Field(default=None, min_length=1, max_length=2000, pattern=r"^[^\x00]+$")
    client_message_id: str | None = Field(
        default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"
    )
    _valid_unicode = field_validator("relation_id", "text")(valid_unicode)


class MessageIn(ControlIn):
    client_message_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    text: str = Field(min_length=1, max_length=2000, pattern=r"^[^\x00]+$")
    mode: Literal["followup", "supplement"] = "followup"
    question_id: str | None = Field(default=None, min_length=1, max_length=40)
    _valid_unicode = field_validator("text")(valid_unicode)


class ReviseIn(ControlIn):
    client_message_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    goal: str = Field(min_length=1, max_length=1000, pattern=r"^[^\x00]+$")
    allow_actions: bool = Field(default=False, strict=True)
    _valid_unicode = field_validator("goal")(valid_unicode)


class ConfirmActionIn(ControlIn):
    proposal_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    digest: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


@router.post("", status_code=201)
async def create(
    body: CreateIn,
    session: SessionDep,
    user: CurrentUserDep,
    response: Response,
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    ],
):
    from app.core.errors import AppError

    goal = body.goal.strip()
    if not goal:
        raise AppError("请填写核查说明", code="VALIDATION_FAILED", status_code=422)
    if body.task_type == "relationship-integrity-v1" and body.allow_actions:
        raise AppError(
            "固定关系核查不允许动作，请使用显式AI目标任务", code="VALIDATION_FAILED", status_code=422
        )
    row, created = await service.create(
        session,
        user,
        goal,
        body.relation_id,
        idempotency_key,
        task_type=body.task_type,
        allow_actions=body.allow_actions,
    )
    if not created:
        response.status_code = 200
    return await service.public(session, user, row)


@router.get("")
async def listing(
    session: SessionDep,
    user: CurrentUserDep,
    page: int = Query(1, ge=1),
    size: int = Query(10, ge=1, le=50),
    request_key: str | None = Query(
        None, alias="requestKey", min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$"
    ),
):
    service.human(user)
    query = select(QaTask).where(QaTask.owner_code == user.id)
    if request_key:
        query = query.where(QaTask.request_key == service.scoped_key(user.ontology_id, user.id, request_key))
    total = int(await session.scalar(select(func.count()).select_from(query.subquery())) or 0)
    p = PageParams(page=page, size=size).clamp(total)
    rows = list(await session.scalars(query.order_by(QaTask.id.desc()).offset(p.offset).limit(p.size)))
    return {
        "items": [await service.public(session, user, row) for row in rows],
        "total": total,
        "page": p.page,
        "size": p.size,
    }


@router.get("/{code}")
async def detail(code: TaskCode, session: SessionDep, user: CurrentUserDep):
    return await service.public(session, user, await service.own(session, user, code))


@router.post("/{code}:input")
async def input_relation(code: TaskCode, body: InputIn, session: SessionDep, user: CurrentUserDep):
    row = await service.own(session, user, code, lock=True)
    if row.task_type == "goal-agent-v1":
        from app.core.errors import AppError

        text = body.text or body.relation_id
        if not text:
            raise AppError("请补充当前问题所缺的信息", code="VALIDATION_FAILED", status_code=422)
        await service.message(
            session,
            user,
            row,
            body.expected_version,
            body.client_message_id or "input-" + body.question_id,
            text,
            "supplement",
            body.question_id,
        )
    else:
        if not body.relation_id:
            from app.core.errors import AppError

            raise AppError("固定核查仍须提供关系编号", code="VALIDATION_FAILED", status_code=422)
        await service.input_relation(
            session, user, row, body.expected_version, body.question_id, body.relation_id
        )
    return await service.public(session, user, row)


@router.post("/{code}:resume")
async def resume(code: TaskCode, body: ControlIn, session: SessionDep, user: CurrentUserDep):
    row = await service.own(session, user, code, lock=True)
    await service.resume(session, user, row, body.expected_version)
    return await service.public(session, user, row)


@router.post("/{code}:cancel")
async def cancel(code: TaskCode, body: ControlIn, session: SessionDep, user: CurrentUserDep):
    row = await service.own(session, user, code, lock=True)
    await service.cancel(session, row, body.expected_version)
    return await service.public(session, user, row)


@router.post("/{code}:message")
async def message(code: TaskCode, body: MessageIn, session: SessionDep, user: CurrentUserDep):
    row = await service.own(session, user, code, lock=True)
    await service.message(
        session,
        user,
        row,
        body.expected_version,
        body.client_message_id,
        body.text,
        body.mode,
        body.question_id,
    )
    return await service.public(session, user, row)


@router.post("/{code}:revise")
async def revise(code: TaskCode, body: ReviseIn, session: SessionDep, user: CurrentUserDep):
    row = await service.own(session, user, code, lock=True)
    await service.revise(
        session, user, row, body.expected_version, body.client_message_id, body.goal, body.allow_actions
    )
    return await service.public(session, user, row)


@router.post("/{code}:pause")
async def pause(code: TaskCode, body: ControlIn, session: SessionDep, user: CurrentUserDep):
    row = await service.own(session, user, code, lock=True)
    await service.pause(session, row, body.expected_version)
    return await service.public(session, user, row)


@router.post("/{code}:confirm-action", status_code=202)
async def confirm_action(code: TaskCode, body: ConfirmActionIn, session: SessionDep, user: CurrentUserDep):
    row = await service.own(session, user, code, lock=True)
    await service.confirm_action(session, user, row, body.expected_version, body.proposal_id, body.digest)
    return await service.public(session, user, row)


@router.post("/{code}:action-status")
async def action_status(code: TaskCode, body: ControlIn, session: SessionDep, user: CurrentUserDep):
    row = await service.own(session, user, code)
    await service.action_status(session, user, row, body.expected_version)
    return await service.public(session, user, row)
