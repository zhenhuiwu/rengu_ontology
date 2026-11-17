from copy import deepcopy
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy import func, or_, select

from app.common.auth import CurrentUserDep
from app.common.ontology import require_workers_enabled
from app.core.errors import Conflict, NotFound
from app.db.dialects import get_adapter
from app.db.session import SessionDep
from app.modules.office import agent, schemas, service
from app.modules.office.models import OfficeAsset, OfficeOperation, OfficeTicket
from app.modules.qa import task_service
from app.modules.qa.task_actions import digest
from app.modules.qa.task_models import QaTask
from app.modules.qa.task_router import ControlIn, TaskCode, task_schema_ready

router = APIRouter(prefix="/office", dependencies=[Depends(task_schema_ready)])
Nonce = Annotated[
    str, Header(alias="Idempotency-Key", min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
]


@router.get("/status")
async def status(session: SessionDep, user: CurrentUserDep):
    from app.modules.qa.task_health import office_status

    installed = await service.enabled(session)
    return {
        "installed": installed,
        "canWrite": user.func.get("action-center") == "manage",
        "capability": await service.capability(session, user) if installed else None,
        "runtime": await office_status(session, user) if installed else None,
    }


@router.post("/install")
async def install(session: SessionDep, user: CurrentUserDep):
    await service.install(session, user)
    return await status(session, user)


@router.get("/assets")
async def assets(
    session: SessionDep,
    user: CurrentUserDep,
    q: str = Query(default="", max_length=100),
    page: int = Query(default=1, ge=1),
    archived: bool = False,
):
    await service.authorize(session, user)
    query = select(OfficeAsset).where(OfficeAsset.archived == archived)
    if q:
        query = query.where(OfficeAsset.name.ilike(f"%{q}%") | OfficeAsset.code.ilike(f"%{q}%"))
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await session.scalars(query.order_by(OfficeAsset.id.desc()).offset((page - 1) * 20).limit(20))
    return {"items": [service.asset_out(a) for a in rows], "total": total, "page": page, "size": 20}


@router.post("/assets", status_code=201)
async def add_asset(
    body: schemas.AssetIn,
    session: SessionDep,
    user: CurrentUserDep,
    idempotency_key: Nonce,
    response: Response,
):
    await service.authorize(session, user, write=True)
    code = "OA-" + task_service.scoped_key(user.ontology_id, user.id, idempotency_key)[:24]
    await get_adapter(session).xact_lock(session, code)
    row = await session.scalar(select(OfficeAsset).where(OfficeAsset.code == code))
    values = body.model_dump(exclude={"lock_version"})
    if row:
        if any(getattr(row, key) != value for key, value in values.items()):
            raise Conflict("原创建设备请求内容已变化", code="IDEMPOTENCY_CONFLICT")
        response.status_code = 200
    else:
        if not body.name.strip():
            raise Conflict("请输入设备名称")
        row = OfficeAsset(code=code, **values, created_by=user.id)
        session.add(row)
        await session.flush()
        await service.emit_asset(session, row, ["name", "kind", "location", "health", "archived"])
        await service.audit(session, user, "登记办公设备", row.code)
    return service.asset_out(row)


@router.put("/assets/{code}")
async def edit_asset(code: TaskCode, body: schemas.AssetIn, session: SessionDep, user: CurrentUserDep):
    await service.authorize(session, user, write=True)
    row = await session.scalar(select(OfficeAsset).where(OfficeAsset.code == code).with_for_update())
    if row is None:
        raise NotFound("办公设备不存在")
    if row.lock_version != body.lock_version:
        raise Conflict("设备已修改，请刷新", code="VERSION_CONFLICT")
    if body.archived and await session.scalar(
        select(OfficeTicket.id)
        .where(OfficeTicket.asset_id == row.id, OfficeTicket.status.not_in(("closed", "cancelled")))
        .limit(1)
    ):
        raise Conflict("请先处理该设备的在办工单")
    if not body.name.strip():
        raise Conflict("请输入设备名称")
    changed = []
    for key, value in body.model_dump(exclude={"lock_version"}).items():
        if getattr(row, key) != value:
            changed.append(key)
        setattr(row, key, value)
    await session.flush()
    await service.emit_asset(session, row, changed)
    await service.audit(session, user, "维护办公设备", row.code)
    return service.asset_out(row)


@router.get("/members")
async def members(
    session: SessionDep,
    user: CurrentUserDep,
    q: str = Query(default="", max_length=100),
    page: int = Query(default=1, ge=1),
):
    await service.authorize(session, user)
    return await service.member_page(session, q, page)


@router.get("/tickets")
async def tickets(session: SessionDep, user: CurrentUserDep, page: int = Query(default=1, ge=1)):
    await service.authorize(session, user)
    query = select(OfficeTicket, OfficeAsset.code, OfficeAsset.name).join(OfficeAsset)
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    rows = list(
        await session.execute(query.order_by(OfficeTicket.id.desc()).offset((page - 1) * 20).limit(20))
    )
    reasons = await service.rejection_reasons(
        session, [t.code for t, _, _ in rows if t.status == "in_progress"]
    )
    return {
        "items": [
            {**service.ticket_out(t, code), "assetName": name, "rejectionReason": reasons.get(t.code)}
            for t, code, name in rows
        ],
        "total": total,
        "page": page,
        "size": 20,
    }


@router.post("/tickets/{code}/feedback")
async def feedback(
    code: TaskCode,
    body: schemas.TicketFeedback,
    session: SessionDep,
    user: CurrentUserDep,
    idempotency_key: Nonce,
):
    await service.authorize(session, user, write=True)
    pair = (
        await session.execute(
            select(OfficeTicket, OfficeAsset.code).join(OfficeAsset).where(OfficeTicket.code == code)
        )
    ).first()
    if pair is None:
        raise NotFound("工单不存在")
    ticket, asset_code = pair
    result = await service.execute(
        session,
        user,
        body.operation,
        {
            "assetId": asset_code,
            "ticketId": code,
            "expectedVersion": body.expected_version,
            "report": body.report,
        },
        idempotency_key,
        human=True,
    )
    if not result.get("replayed"):
        await agent.wake(session, asset_code, ticket.code)
    return result


@router.get("/operations/{code}")
async def operation(code: TaskCode, session: SessionDep, user: CurrentUserDep):
    await service.authorize(session, user)
    receipt = await session.scalar(select(OfficeOperation).where(OfficeOperation.code == code))
    if receipt is None:
        raise NotFound("办公操作回执不存在")
    return {"runId": receipt.code, "status": "succeeded", "operation": receipt.operation, **receipt.result}


@router.post("/goals", status_code=201)
async def create_goal(
    body: schemas.GoalIn,
    session: SessionDep,
    user: CurrentUserDep,
    response: Response,
    idempotency_key: Nonce,
):
    from app.modules.qa import goal_runtime
    from app.modules.qa.goal_models import GoalProfile
    profile = await session.scalar(select(GoalProfile)) if await goal_runtime.schema_ready(session) else None
    options = {"office_goal":body.model_dump(mode="json",by_alias=True,exclude={"goal"})}
    if profile and profile.enabled:
        options = {"runtime_goal":{"mode":body.mode,"deliverable":"business",
            "scope":[{"objectType":"office.asset","objectIds":body.asset_ids}],
            "officeRequirement":{"outcome":body.outcome,"assignee":body.preferred_assignee},
            "acceptance":{"kind":"office_ticket","assetIds":body.asset_ids,"outcome":body.outcome,
                          "assignee":body.preferred_assignee}}}
    row, created = await task_service.create(
        session,
        user,
        body.goal.strip(),
        None,
        idempotency_key,
        task_type="goal-agent-v1",
        **options,
    )
    if not created:
        response.status_code = 200
    return await task_service.public(session, user, row)


@router.get("/goals")
async def goals(session: SessionDep, user: CurrentUserDep, page: int = Query(default=1, ge=1)):
    from app.modules.qa.task_health import legacy_office_tasks
    await service.authorize(session, user)
    query = select(QaTask).where(
        QaTask.owner_code == user.id, legacy_office_tasks()
    )
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    rows = list(await session.scalars(query.order_by(QaTask.id.desc()).offset((page - 1) * 10).limit(10)))
    return {
        "items": [await task_service.public(session, user, row) for row in rows],
        "total": total,
        "page": page,
        "size": 10,
    }


async def own(session, user, code):
    from app.modules.qa.goal_runtime import uses_legacy_office
    await service.authorize(session, user)
    row = await task_service.own(session, user, code, lock=True)
    if not (row.context or {}).get("officeGoal") and not uses_legacy_office(row.context.get("goalRuntime") or {}):
        raise NotFound("不是办公维修任务")
    return row


@router.get("/goals/{code}")
async def goal_detail(code: TaskCode, session: SessionDep, user: CurrentUserDep):
    return await task_service.public(session, user, await own(session, user, code))


@router.post("/goals/{code}:approve")
async def approve(code: TaskCode, body: schemas.Approval, session: SessionDep, user: CurrentUserDep):
    await service.authorize(session, user, write=True)
    await require_workers_enabled(session)
    row = await own(session, user, code)
    if row.context.get("goalRuntime"):
        from app.modules.qa.goal_runtime import approve as approve_goal
        await approve_goal(session,user,row,body.expected_version,body.plan_hash)
        return await task_service.public(session,user,row)
    task_service.version(row, body.expected_version)
    config = deepcopy(row.context["officeGoal"])
    if (
        row.state != "waiting_input"
        or config["stage"] != "plan_ready"
        or body.plan_hash != config["planHash"]
    ):
        raise Conflict("方案已变化，请核对当前版本", code="OFFICE_PLAN_CHANGED")
    await task_service.current_contract(session, user, row)
    observed = await service.scope(session, user, config, config["targets"])
    old = config["plannedObservation"]
    assignees = {s["assignee"] for s in config["plan"]["steps"] if s["operation"] == "assign_ticket"}
    if assignees != {m["id"] for m in await service.members(session, codes=assignees)}:
        raise Conflict("方案中的维修人已不能办理工单，请重新规划", code="OFFICE_PLAN_CHANGED")
    if digest({k: observed[k] for k in ("assets", "tickets")}) != digest(
        {k: old[k] for k in ("assets", "tickets")}
    ):
        raise Conflict("设备或工单在规划后变化，请重新规划", code="OFFICE_PLAN_CHANGED")
    config["mode"], config["authorization"] = "auto", "approved_plan"
    row.expires_at = task_service.now() + timedelta(seconds=config.get("remainingSeconds", 1800))
    await agent.advance(session, user, row, config)
    row.context = {**row.context, "officeGoal": config}
    await session.flush()
    await service.audit(session, user, "批准办公维修方案", row.code)
    return await task_service.public(session, user, row)


@router.post("/goals/{code}:answer")
async def answer(code: TaskCode, body: schemas.Answer, session: SessionDep, user: CurrentUserDep):
    row = await own(session, user, code)
    if row.context.get("goalRuntime"):
        from app.modules.qa.goal_runtime import answer as answer_goal
        await answer_goal(session,user,row,body.text,body.expected_version)
        return await task_service.public(session,user,row)
    task_service.version(row, body.expected_version)
    await require_workers_enabled(session)
    config = deepcopy(row.context["officeGoal"])
    if config["stage"] != "clarifying" or row.state != "waiting_input":
        raise Conflict("当前任务没有待补充问题")
    config["answers"] = [*config.get("answers", []), body.text][-4:]
    config.pop("planningObservation", None)
    config["stage"], config["question"] = "planning", None
    row.expires_at = task_service.now() + timedelta(seconds=config.get("remainingSeconds", 1800))
    row.context, row.state = {**row.context, "officeGoal": config}, "queued"
    await task_service.add_agent_step(session, row, "office_plan")
    await session.flush()
    return await task_service.public(session, user, row)


@router.post("/goals/{code}:replan")
async def replan(code: TaskCode, body: ControlIn, session: SessionDep, user: CurrentUserDep):
    row = await own(session, user, code)
    if row.context.get("goalRuntime"):
        from app.modules.qa.goal_runtime import replan as replan_goal
        await replan_goal(session,user,row,body.expected_version)
        return await task_service.public(session,user,row)
    task_service.version(row, body.expected_version)
    await require_workers_enabled(session)
    if row.state not in ("blocked", "failed", "waiting_input") or task_service.budget_error(row):
        raise Conflict("当前状态不能重新规划")
    config = deepcopy(row.context["officeGoal"])
    config["previousPlans"] = [
        *config.get("previousPlans", []),
        {
            "plan": config.get("plan"),
            "done": config.get("done", {}),
            "planHash": config.get("planHash"),
        },
    ][-4:]
    if config.get("authorization") == "approved_plan":
        config["mode"], config["authorization"] = "plan", "plan"
    for step in await task_service.steps(session, row.id):
        if step.state not in ("completed", "cancelled"):
            step.state = "cancelled"
    config["stage"] = "planning"
    config.pop("planningObservation", None)
    config["memberSearches"] = []
    if row.expires_at is None:
        row.expires_at = task_service.now() + timedelta(seconds=config.get("remainingSeconds", 1800))
    row.context, row.state = {**row.context, "officeGoal": config}, "queued"
    row.error_code, row.error_message = None, None
    await task_service.add_agent_step(session, row, "office_plan")
    await session.flush()
    return await task_service.public(session, user, row)
