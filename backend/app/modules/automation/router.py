from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Query
from pydantic import Field
from sqlalchemy import func, select

from app.common.auth import CurrentUserDep, require_func
from app.common.ontology import require_ontology_id
from app.common.pagination import PageParamsDep
from app.core.errors import Conflict
from app.core.schema import ApiModel, _fmt_dt_seconds
from app.db.session import SessionDep
from app.modules.automation import approvals, service
from app.modules.automation.models import Automation, AutomationRun, AutomationStepRun
from app.modules.automation.plan import Plan
from app.modules.automation.runner import (
    ACTIVE,
    advance,
    action_result,
    action_service,
    compensation_next,
    drive,
    locked_run,
    plan_of,
    step_rows,
)
from app.modules.dynamic.models import ActionRun
from app.modules.integration.execution import CLAIMED, QUEUED
from app.modules.integration.models import CallKind, CallResult, ReconcileState, ReconcileTask, WritebackCall
from app.modules.machine.principal import actor_of

router = APIRouter(tags=["automations"], dependencies=[Depends(require_func("rules", "view"))])


class SaveIn(ApiModel):
    name: str = Field(min_length=1, max_length=120)
    enabled: bool = True
    definition: Plan
    lock_version: int | None = Field(default=None, ge=0)


class CreateIn(SaveIn):
    code: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,47}$")


class StartIn(ApiModel):
    version: int = Field(ge=1)
    inputs: dict = Field(default_factory=dict)


class StepIn(ApiModel):
    step: str = Field(min_length=1, max_length=40)
    phase: Literal["forward", "compensation"] = "forward"


class ApprovalIn(ApiModel):
    step_id: str = Field(min_length=1, max_length=40)
    decision: Literal["approve", "reject"]
    comment: str | None = Field(default=None, max_length=500)


@router.get("/automations/meta")
async def metadata(session: SessionDep, user: CurrentUserDep):
    from app.modules.static.capabilities import capabilities

    catalog = await capabilities(session, user)
    catalog["approvers"] = await approvals.approvers(session) if approvals.has_session(user) and user.func.get("rules") == "manage" else []
    return catalog


@router.get("/automations")
async def definitions(session: SessionDep, user: CurrentUserDep, page: PageParamsDep, kw: str = ""):
    return await service.list_definitions(session, page, kw)


@router.get("/automations/{code}")
async def definition(code: str, session: SessionDep, user: CurrentUserDep):
    row = await service.definition(session, code)
    await service.authorize_read(session, user, row.definition)
    return service.definition_out(row)


@router.post("/automations", status_code=201)
async def create(body: CreateIn, session: SessionDep, user: CurrentUserDep):
    if await session.scalar(select(Automation.id).where(Automation.code == body.code)):
        raise Conflict("流程编码已存在", code="CODE_EXISTS")
    return await service.save(session, user, body.code, body.name, body.enabled, body.definition)


@router.put("/automations/{code}")
async def update(code: str, body: SaveIn, session: SessionDep, user: CurrentUserDep):
    if body.lock_version is None:
        raise service.invalid("保存已有流程需要 lockVersion")
    return await service.save(session, user, code, body.name, body.enabled, body.definition, body.lock_version)


@router.post("/automations/{code}:start", status_code=201)
async def start(code: str, body: StartIn, session: SessionDep, user: CurrentUserDep,
                tasks: BackgroundTasks, idem: Annotated[str, Header(alias="Idempotency-Key")]):
    service.human_control(user)
    run = await service.start(session, user, code, body.version, body.inputs, idem)
    tasks.add_task(drive, run.code, require_ontology_id(session))
    return await service.detail(session, user, run.code)


@router.get("/automation-runs")
async def runs(session: SessionDep, user: CurrentUserDep, page: PageParamsDep,
               automation_id: Annotated[str | None, Query(alias="automationId")] = None, state: str | None = None,
               assigned_to_me: Annotated[bool, Query(alias="assignedToMe")] = False):
    query = select(AutomationRun).where(service.visible_run_predicate(user))
    if assigned_to_me:
        query = query.where(service.assigned_approval_predicate(user, active=True),
                            AutomationRun.data_purpose.is_not_distinct_from(session.info.get("data_purpose")))
    if automation_id:
        query = query.where(AutomationRun.definition["code"].as_string() == automation_id)
    if state:
        query = query.where(AutomationRun.state == state)
    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    page = page.clamp(total)
    rows = await session.scalars(query.order_by(AutomationRun.id.desc()).offset(page.offset).limit(page.size))
    return {"items": [service.run_summary(r) for r in rows], "total": total, "page": page.page, "size": page.size}


@router.get("/automation-runs/{code}")
async def run_detail(code: str, session: SessionDep, user: CurrentUserDep):
    detail = await service.detail(session, user, code)
    run = await service.get_run(session, user, code)
    rows = await step_rows(session, run)
    if run.state == "expired" and run.phase == "forward":
        detail["expiredCompensation"] = await expired_compensation(session, run, rows)
    recovery = next((item for row in rows.values() for item in row.history or []
                     if isinstance(item, dict) and item.get("kind") == "compensationRecovery"), None)
    if recovery:
        detail["compensationRecovery"] = recovery
    return detail


@router.post("/automation-runs/{code}:decide-approval")
async def decide_approval(code: str, body: ApprovalIn, session: SessionDep, user: CurrentUserDep, tasks: BackgroundTasks):
    await service.get_run(session, user, code)
    run = await locked_run(session, code)
    if run is None:
        raise Conflict("流程运行已变化，请刷新", code="STATE_INVALID")
    if await approvals.decide(session, user, run, body.step_id, body.decision, body.comment):
        tasks.add_task(drive, run.code, require_ontology_id(session))
    return await service.detail(session, user, code)


async def expired_compensation(session, run, rows, *, lock=False):
    """A deadline is not proof that a submitted action stopped; check every retained attempt."""
    if run.state != "expired" or run.phase != "forward":
        return {"available": False, "reason": "只有正向已过期的流程可以使用过期补偿入口"}
    return await compensation_safety(session, run, rows, lock=lock)


async def compensation_safety(session, run, rows, *, lock=False):
    def blocked(reason):
        return {"available": False, "reason": reason}

    from app.modules.automation.groups import KINDS, SETTLED, children
    plan = plan_of(run)
    eligible = [spec for spec in plan.steps if spec.compensation
                and rows[("forward", spec.id)].state == "succeeded"
                or spec.kind in KINDS and (rows[("forward", spec.id)].inputs or {}).get("children")]
    if any(phase == "compensation" and (row.state != "pending" or row.action_run_id)
           for (phase, _), row in rows.items()):
        return blocked("已有补偿步骤执行痕迹，需核查原补偿结果")
    for spec in eligible:
        if spec.kind not in KINDS:
            continue
        for child in await children(session, rows[("forward", spec.id)]):
            if lock:
                child = await locked_run(session, child.code)
            if child.state not in SETTLED:
                return blocked("子流程尚未终结，需先核查原子流程")
            if child.state in ("compensated", "compensation_incomplete"):
                continue
            child_rows = await step_rows(session, child)
            safety = await compensation_safety(session, child, child_rows, lock=lock)
            if not safety["available"] and safety.get("reason") != "已过期流程没有已成功且配置补偿的步骤":
                return safety
    ids, codes = set(), set()
    for row in rows.values():
        if row.action_run_id:
            ids.add(row.action_run_id)
        for item in row.history or []:
            if isinstance(item, dict) and item.get("actionRunId"):
                codes.add(item["actionRunId"])
    query = select(ActionRun).where(ActionRun.id.in_(ids) | ActionRun.code.in_(codes)).order_by(ActionRun.id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    actions = list(await session.scalars(query)) if ids or codes else []
    by_id = {record.id: record for record in actions}
    if ids - by_id.keys() or codes - {record.code for record in actions}:
        return blocked("原动作记录缺失，需先核查执行结果")
    if any(record.deleted_at is not None or (record.retried_as_id and record.retried_as_id not in by_id)
           or action_result(record) not in ("succeeded", "failed") for record in actions):
        return blocked("存在在途、结果未知、本体效果待恢复或独立重提的动作，不能开始补偿")
    if any(rows[("forward", spec.id)].action_run_id
           and action_result(by_id[rows[("forward", spec.id)].action_run_id]) != "succeeded"
           for spec in eligible):
        return blocked("成功步骤与原动作结论不一致，需先核查")
    if actions:
        action_ids = list(by_id)
        calls_query = select(WritebackCall).where(
            WritebackCall.action_run_id.in_(action_ids), WritebackCall.kind == CallKind.write
        ).order_by(WritebackCall.id)
        if lock:
            calls_query = calls_query.with_for_update().execution_options(populate_existing=True)
        calls = list(await session.scalars(calls_query))
        tasks = {task.action_run_id: task for task in await session.scalars(
            select(ReconcileTask).where(ReconcileTask.action_run_id.in_(action_ids)))}
        for call in calls:
            task = tasks.get(call.action_run_id)
            if call.msg in (QUEUED, CLAIMED) or (call.result == CallResult.unknown
                    and (task is None or task.state != ReconcileState.resolved)):
                return blocked("存在已排队、已提交或待对账的外部调用，不能开始补偿")
    if not eligible:
        return blocked("已过期流程没有已成功且配置补偿的步骤")
    return {"available": True, "reason": "仅补偿已成功的步骤；原正向流程保持过期，不再继续"}


async def control(session, user, code, *, execute=True):
    service.human_control(user)
    await service.get_run(session, user, code)
    if execute:
        await service.require_execution_enabled(session)
    run = await locked_run(session, code)
    if run.actor != actor_of(user):
        raise Conflict("只能以原流程身份继续执行", code="AUTOMATION_ACTOR_CHANGED")
    return run


@router.post("/automation-runs/{code}:resume")
async def resume(code: str, session: SessionDep, user: CurrentUserDep, tasks: BackgroundTasks):
    run = await control(session, user, code)
    group_failure = run.state == "failed" and run.error_code == "AUTOMATION_CHILD_FAILED"
    if run.state == "cancel_requested" or not group_failure and run.state not in (*ACTIVE, "blocked_unknown", "blocked_effects", "blocked_access"):
        raise Conflict("该运行不能直接继续；失败步骤需显式重试或补偿", code="STATE_INVALID")
    rows = await step_rows(session, run)
    step = rows.get((run.phase, run.cursor))
    run.state = "compensating" if run.phase == "compensation" else "running"
    if step is not None and getattr(step, "function_job_id", None):
        run.state = "waiting_function"
    tasks.add_task(drive, run.code, require_ontology_id(session))
    return await service.detail(session, user, code)


@router.post("/automation-runs/{code}:retry-step")
async def retry_step(code: str, session: SessionDep, user: CurrentUserDep, tasks: BackgroundTasks):
    run = await control(session, user, code)
    rows = await step_rows(session, run)
    step = rows.get((run.phase, run.cursor))
    retryable_state = "failed"
    if run.state == "compensation_incomplete":
        retryable_state = "compensation_incomplete"
        for spec in reversed(plan_of(run).steps):
            candidate = rows.get(("compensation", spec.id))
            if candidate and candidate.kind == "action" and candidate.state == retryable_state and candidate.attempts < 3:
                step = candidate
                break
    if run.state != retryable_state or step is None or step.state != retryable_state or step.attempts >= 3:
        raise Conflict("仅可显式重试当前明确失败步骤，最多三次；未知结果不能重试", code="STATE_INVALID")
    if step.kind == "approval":
        raise Conflict("原人工审批已结束，重新申请需发起新流程", code="STATE_INVALID")
    if step.kind in ("parallel", "foreach", "repeat"):
        raise Conflict("请先继续父流程，再在原子流程中处置失败步骤；不会重建已经执行过的整组目标", code="AUTOMATION_CHILD_REVIEW")
    retry_job = bool(getattr(step, "function_job_id", None))
    if step.action_run_id:
        record = await session.get(ActionRun, step.action_run_id)
        if record is None or action_result(record) != "failed":
            raise Conflict("原动作没有明确失败结论，不能再次发出", code="ACTION_RESULT_UNKNOWN")
        step.history = [*step.history, {"actionRunId": record.code, "state": step.state, "attempt": step.attempts}]
    elif step.kind == "function":
        if getattr(step, "function_job_id", None):
            from app.modules.functions.models import FnJob

            job = await session.get(FnJob, step.function_job_id)
            if job is None or job.state not in ("failed", "cancelled"):
                raise Conflict("原函数任务尚无明确失败或取消结论，不能创建新任务", code="FUNCTION_JOB_UNRESOLVED")
        step.history = [*step.history, {"kind": "function", "state": step.state, "attempt": step.attempts,
            "result": step.result, "errorCode": step.error_code, "startedAt": step.started_at.isoformat() if step.started_at else None,
            "finishedAt": step.finished_at.isoformat() if step.finished_at else None}]
    step.function_job_id = None
    step.action_run_id, step.state, step.result = None, "pending", None
    step.error_code = step.error_message = None
    run.error_code = run.error_message = None
    run.finished_at = None
    run.phase, run.cursor = step.phase, step.step_key
    run.state = "compensating" if run.phase == "compensation" else "running"
    if retry_job:
        await advance(session, code)
    tasks.add_task(drive, run.code, require_ontology_id(session))
    return await service.detail(session, user, code)


@router.post("/automation-runs/{code}:cancel")
async def cancel(code: str, session: SessionDep, user: CurrentUserDep, tasks: BackgroundTasks):
    run = await control(session, user, code, execute=False)
    if run.state == "cancelled":
        return await service.detail(session, user, code)
    if run.state not in (*ACTIVE, "blocked_access", "blocked_unknown", "blocked_effects"):
        raise Conflict("该流程已终结，不能取消", code="STATE_INVALID")
    rows = await step_rows(session, run)
    step = rows.get((run.phase, run.cursor))
    if step is None:
        raise Conflict("当前步骤不存在，需核查原运行", code="STATE_INVALID")
    if step.kind in ("parallel", "foreach", "repeat"):
        from app.modules.automation.groups import children, SETTLED
        if any(child.state not in SETTLED for child in await children(session, step)):
            raise Conflict("仍有未结束的子流程，请先在原子流程中停止或对账；未取消在途业务动作", code="AUTOMATION_CHILD_UNRESOLVED")
    if step.action_run_id:
        record = await session.get(ActionRun, step.action_run_id)
        if record is None or action_result(record) not in ("succeeded", "failed"):
            raise Conflict("原业务动作仍待确认、在途或待对账，请先处置原动作", code="ACTION_RESULT_UNKNOWN")
    if getattr(step, "function_job_id", None):
        from app.modules.automation.runner import linked_function_job
        from app.modules.functions import jobs

        spec = next(item for item in plan_of(run).steps if item.id == step.step_key)
        job = await linked_function_job(session, run, step, spec)
        await jobs.request_cancel(session, user, job)
        if job.state not in ("succeeded", "failed", "cancelled"):
            run.state = step.state = "cancel_requested"
            tasks.add_task(jobs.dispatch, job.code, require_ontology_id(session), query_only=True)
            return await service.detail(session, user, code)
    run.state = "cancelled"
    if step.state != "succeeded":
        step.state = "cancelled"
        step.finished_at = service.execution_now()
    run.finished_at = service.execution_now()
    return await service.detail(session, user, code)


@router.post("/automation-runs/{code}:compensate")
async def compensate(code: str, session: SessionDep, user: CurrentUserDep, tasks: BackgroundTasks):
    run = await control(session, user, code)
    if run.state not in ("failed", "expired") or run.phase != "forward":
        raise Conflict("只有明确失败或安全过期且尚未进入补偿的流程可启动业务补偿", code="STATE_INVALID")
    rows = await step_rows(session, run)
    was_expired = run.state == "expired"
    if was_expired:
        availability = await expired_compensation(session, run, rows, lock=True)
        if not availability["available"]:
            raise Conflict(availability["reason"], code="AUTOMATION_COMPENSATION_UNSAFE")
    compensation_next(run, plan_of(run), rows)
    if was_expired:
        repair = rows[("compensation", run.cursor)]
        repair.history = [*(repair.history or []), {
            "kind": "compensationRecovery", "state": "expired",
            "expiresAt": _fmt_dt_seconds(run.expires_at) if run.expires_at else None,
        }]
    tasks.add_task(drive, run.code, require_ontology_id(session))
    return await service.detail(session, user, code)


async def active_action(session, user, code, body, *, execute=True):
    run = await control(session, user, code, execute=execute)
    if run.cursor != body.step or run.phase != body.phase:
        raise Conflict("该步骤已不是当前步骤，请刷新", code="VERSION_CONFLICT")
    step = await session.scalar(select(AutomationStepRun).where(
        AutomationStepRun.run_id == run.id, AutomationStepRun.step_key == body.step, AutomationStepRun.phase == body.phase))
    if step is None or step.action_run_id is None:
        raise Conflict("当前步骤没有可处置的动作", code="STATE_INVALID")
    svc = await action_service(session, user)
    action = await session.get(ActionRun, step.action_run_id)
    if action is None:
        raise Conflict("原动作不存在，需核查", code="STATE_INVALID")
    await svc.get(action.code)
    return run, svc, action


@router.post("/automation-runs/{code}:confirm-action")
async def confirm(code: str, body: StepIn, session: SessionDep, user: CurrentUserDep, tasks: BackgroundTasks):
    run, svc, action = await active_action(session, user, code, body)
    await svc.confirm(action.code)
    run.state = "compensating" if run.phase == "compensation" else "running"
    tasks.add_task(drive, run.code, require_ontology_id(session))
    return await service.detail(session, user, code)


@router.post("/automation-runs/{code}:query-action")
async def query_action(code: str, body: StepIn, session: SessionDep, user: CurrentUserDep, tasks: BackgroundTasks):
    run, svc, action = await active_action(session, user, code, body, execute=False)
    from app.modules.dynamic.router import query_action_result
    await query_action_result(action.code, svc)
    if await service.execution_enabled(session):
        run.state = "compensating" if run.phase == "compensation" else "running"
        tasks.add_task(drive, run.code, require_ontology_id(session))
    return await service.detail(session, user, code)


@router.post("/automation-runs/{code}:restore-effects")
async def restore_effects(code: str, body: StepIn, session: SessionDep, user: CurrentUserDep, tasks: BackgroundTasks):
    run, svc, action = await active_action(session, user, code, body, execute=False)
    await svc.restore_local_effects(action.code)
    if await service.execution_enabled(session):
        run.state = "compensating" if run.phase == "compensation" else "running"
        tasks.add_task(drive, run.code, require_ontology_id(session))
    return await service.detail(session, user, code)
