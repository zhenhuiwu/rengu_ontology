"""Durable authoring submissions, cancellation signals and one-definition checkpoints."""
from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

from fastapi import APIRouter, Header, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import exists, select, text
from sqlalchemy.dialects.postgresql import insert

from app.common.auth import CurrentUserDep, check_func, resolve_user
from app.common.ontology import require_ontology_id
from app.core.errors import AppError, Conflict, Forbidden, NotFound, VersionConflict
from app.db.session import SessionDep
from app.jobs.observability import now
from app.modules.auto_ontology import build_plans as plans
from app.modules.auto_ontology.models import BuildJob, BuildJobEvent, BuildPlan

router = APIRouter()
ACTIVE = ("queued", "running", "cancel_requested")
LEASE_SECONDS = 120


async def ready(session):
    from app.core.schema_probe import relation_exists
    if "build_jobs_ready" not in session.info:
        session.info["build_jobs_ready"] = await relation_exists(session, "public.ontology_build_job")
    return session.info["build_jobs_ready"]


def contract(row):
    return [{**{key: deepcopy(step[key]) for key in plans.StepIn.model_fields},
             **({"origin": {key: step["origin"][key] for key in ("version", "lockVersion", "baseDigest") if key in step["origin"]}}
                if step.get("origin") else {})} for step in row.steps]


def author(user):
    check_func(user, "releases", "manage")
    if user.ontology_role not in ("owner", "editor"):
        raise Forbidden("当前本体成员身份不可维护定义")


async def active(session, plan_id):
    if not await ready(session):
        return None
    return await session.scalar(select(BuildJob).where(BuildJob.plan_id == plan_id, BuildJob.state.in_(ACTIVE)))


async def ensure_idle(session, plan):
    job = await active(session, plan.id)
    if job and session.info.get("build_job_id") != job.id:
        raise Conflict("本批构建正在后台保存。取消作业并等待当前步骤结束后，可继续修订未保存内容。", code="BUILD_JOB_ACTIVE",
                       details={"jobId": job.code})


async def cancelled(session, job):
    return bool(await session.scalar(select(exists().where(BuildJobEvent.job_id == job.id,
        BuildJobEvent.epoch == job.epoch, BuildJobEvent.kind == "cancel_requested"))))


async def public(session, job):
    state = job.state
    if state in ACTIVE:
        if await cancelled(session, job):
            state = "cancel_requested"
        elif state == "running" and job.lease_until and job.lease_until <= now():
            state = "recovering"
    return {"id": job.code, "state": state, "version": job.lock_version, "epoch": job.epoch,
        "submittedPlanVersion": job.submitted_version, "completedSteps": job.completed_steps,
        "totalSteps": len(job.snapshot), "currentStep": job.current_step, "error": job.error,
        "startedAt": job.started_at.isoformat() if job.started_at else None,
        "finishedAt": job.finished_at.isoformat() if job.finished_at else None}


async def latest(session, user, plan):
    if not await ready(session):
        return None
    job = await session.scalar(select(BuildJob).where(BuildJob.plan_id == plan.id,
        BuildJob.created_by == user.id, *context_scope(session, user)).order_by(BuildJob.id.desc()).limit(1))
    if job is None or not all(plans.can_author(user, step["target"]) for step in job.snapshot):
        return None
    return job


async def plan_out(session, user, plan, job=None):
    job = job or await latest(session, user, plan)
    if job is None:
        return {**plans.public(plan), "job": None}
    if job.tenant_id != user.tenant_id or job.data_purpose != session.info.get("data_purpose"):
        raise Conflict("本批作业正在原提交上下文中保存，请切回原数据用途后查看", code="BUILD_JOB_CONTEXT_CHANGED")
    if job.expected_plan_version > plan.lock_version:
        await session.refresh(plan)
    value = await public(session, job)
    value["matchesPlan"] = job.contract_digest == plans.digest(contract(plan))
    return {**plans.public(plan), "job": value}


async def owned(session, user, code, *, content=True):
    if not await ready(session):
        raise Conflict("后台构建需要完成平台数据库升级", code="BUILD_JOB_MIGRATION_REQUIRED")
    job = await session.scalar(select(BuildJob).join(BuildPlan, BuildPlan.id == BuildJob.plan_id).where(
        BuildJob.code == code, BuildJob.created_by == user.id, BuildPlan.created_by == user.id,
        BuildJob.ontology_id == user.ontology_id, BuildPlan.ontology_id == user.ontology_id,
        *context_scope(session, user)))
    if job is None:
        raise NotFound("后台构建作业不存在或不属于当前账号")
    if content:
        for step in job.snapshot:
            plans.check_target(user, step["target"])
    return job


def context_scope(session, user):
    return (BuildJob.tenant_id.is_not_distinct_from(user.tenant_id),
            BuildJob.data_purpose.is_not_distinct_from(session.info.get("data_purpose")))


def event(session, job, kind, message, *, step=None, error=None):
    session.add(BuildJobEvent(job_id=job.id, epoch=job.epoch, kind=kind, message=message[:512],
        step_key=step, error=error, created_by=job.created_by, created_at=now()))


def safe_error(error):
    value = deepcopy(error) if isinstance(error, dict) else {
        "code": error.code if isinstance(error, AppError) else "BUILD_JOB_INTERRUPTED",
        "message": error.message if isinstance(error, AppError) else "后台处理暂时中断，已保存的回执保留"}
    value = {"code": str(value.get("code", "BUILD_JOB_INTERRUPTED"))[:80],
        "message": str(value.get("message", "后台构建需要处理"))[:800],
        **({"issues": value["issues"]} if isinstance(value.get("issues"), list) else {})}
    try:
        plans.clean_json(value)
    except (ValueError, TypeError):
        value = {"code": "BUILD_JOB_INTERRUPTED", "message": "后台构建需要处理，请核对原步骤"}
    return value


def finish(session, job, state, message):
    job.state, job.current_step = state, None
    job.lease_token, job.lease_until = None, None
    job.finished_at = now()
    event(session, job, state, message, error=job.error)


def fail(session, job, error, *, retryable=False):
    job.error = safe_error(error)
    job.attempts += 1
    job.lease_token, job.lease_until = None, None
    if retryable and job.attempts <= 5:
        job.state, job.next_run_at = "queued", now() + timedelta(seconds=min(30, 2 ** job.attempts))
        event(session, job, "retry_scheduled", "暂时性故障，稍后继续原作业", step=job.current_step, error=job.error)
    else:
        state = "blocked" if job.error["code"] in {"NO_PERMISSION", "FORBIDDEN", "UNAUTHORIZED", "BUILD_PLAN_STALE", "BUILD_JOB_PLAN_CHANGED"} else "failed"
        finish(session, job, state, "作业已停止，原步骤及回执保留")


def leased(job, token):
    return job.state == "running" and job.lease_token == token and job.lease_until is not None and job.lease_until > now()


async def actor(session, job):
    user = await resolve_user(session, job.created_by, job.tenant_id)
    author(user)
    for step in job.snapshot:
        plans.check_target(user, step["target"])
    session.info["data_purpose"] = job.data_purpose
    session.info["governance_user"] = user
    session.info["build_job_id"] = job.id
    return user


async def locked(session, code, *, skip=False):
    # Plan first throughout the authoring API. Job row locks allow concurrent cancellation event inserts.
    reference = await session.scalar(select(BuildJob).where(BuildJob.code == code))
    if reference is None:
        return None, None
    plan = await session.scalar(select(BuildPlan).where(BuildPlan.id == reference.plan_id)
                                .with_for_update(skip_locked=skip).execution_options(populate_existing=True))
    if plan is None:
        return None, None
    job = await session.scalar(select(BuildJob).where(BuildJob.code == code)
                               .with_for_update(skip_locked=skip, key_share=True).execution_options(populate_existing=True))
    return plan, job


async def claim(session, code):
    plan, job = await locked(session, code, skip=True)
    if job is None or job.state not in ACTIVE or job.next_run_at > now():
        return None
    if job.state == "running" and job.lease_until and job.lease_until > now():
        return None
    if await cancelled(session, job):
        finish(session, job, "cancelled", "取消已确认，已保存定义保留")
        return None
    try:
        await actor(session, job)
        if job.expected_plan_version != plan.lock_version or plans.digest(contract(plan)) != job.contract_digest:
            raise Conflict("构建内容已变化，请核对原计划", code="BUILD_JOB_PLAN_CHANGED")
    except AppError as error:
        fail(session, job, error)
        return None
    step = next((step for step in plan.steps if step["state"] != "applied"), None)
    if step is None:
        job.completed_steps = len(plan.steps)
        finish(session, job, "completed", "本阶段构建已全部保存")
        return None
    job.state, job.current_step = "running", step["key"]
    job.lease_token, job.lease_until = uuid4().hex, now() + timedelta(seconds=LEASE_SECONDS)
    job.started_at = job.started_at or now()
    job.finished_at = None
    event(session, job, "step_started", "正在通过原定义服务保存", step=step["key"])
    await session.flush()
    return job.lease_token


async def advance(session, code, token):
    plan, job = await locked(session, code)
    if job is None or not leased(job, token):
        return
    if await cancelled(session, job):
        finish(session, job, "cancelled", "取消已确认，已保存定义保留")
        return
    user = await actor(session, job)
    if plan.lock_version != job.expected_plan_version or plans.digest(contract(plan)) != job.contract_digest:
        raise Conflict("构建记录已变化，未派发新的保存步骤", code="BUILD_JOB_PLAN_CHANGED")
    value = await plans.apply_plan(plan.code, plans.VersionIn(lockVersion=plan.lock_version), session, user)
    if not leased(job, token):
        raise Conflict("后台领取权已过期，本次定义和回执一起回滚", code="BUILD_JOB_LEASE_LOST")
    job.expected_plan_version = value["lockVersion"]
    job.completed_steps = sum(step["state"] == "applied" for step in value["steps"])
    if value["state"] == "failed":
        failed = next(step for step in value["steps"] if step["state"] == "failed")
        fail(session, job, failed["error"], retryable=bool(failed["error"].get("retryable")))
        return
    event(session, job, "step_applied", "定义及原回执已保存", step=job.current_step)
    job.attempts, job.error = 0, None
    if value["state"] == "completed":
        proof = value.get("specification", {}).get("verification")
        if proof and not proof["available"]:
            proof = await plans.verify_saved(session, user, plan)
            plan.specification = {**plan.specification, "verification": proof}
            await session.flush()
            job.expected_plan_version = plan.lock_version
            if not proof["available"]:
                fail(session, job, {"code": "BUILD_READBACK_REQUIRED", "message": "定义已保存，部分定义读回尚未核实，请核对原步骤"})
                return
        message = "本阶段定义已保存并读回"
        if any(item["state"] == "unresolved" for item in value.get("coverage", {}).get("questions", [])):
            message += "，仍有待补需求"
        finish(session, job, "completed", message)
    elif await cancelled(session, job):
        finish(session, job, "cancelled", "当前步骤已提交，后续步骤已停止")
    else:
        job.state, job.current_step = "queued", None
        job.lease_token, job.lease_until, job.next_run_at = None, None, now()
    await session.flush()


class ResumeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1, strict=True)


class CancelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    epoch: int = Field(ge=1, strict=True)


@router.post("/assistant/plans/{code}:submit", status_code=202)
async def submit(code: str, body: plans.VersionIn, session: SessionDep, user: CurrentUserDep,
    key: str = Header(..., alias="Idempotency-Key", min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")):
    author(user)
    if not await ready(session):
        raise Conflict("后台构建需要完成平台数据库升级", code="BUILD_JOB_MIGRATION_REQUIRED")
    plan = await plans.get_plan(session, user, code)
    request_key = plans.digest([user.ontology_id, user.id, user.tenant_id, session.info.get("data_purpose"), key])
    previous = await session.scalar(select(BuildJob).where(BuildJob.created_by == user.id, BuildJob.request_key == request_key))
    if previous:
        if previous.plan_id != plan.id or previous.submitted_version != body.lockVersion:
            raise Conflict("同一提交键已用于其他构建内容", code="IDEMPOTENCY_CONFLICT")
        return await plan_out(session, user, plan, previous)
    current = await active(session, plan.id)
    if current:
        return await plan_out(session, user, plan, current)
    plan = await plans.get_plan(session, user, code, lock=True)
    previous = await session.scalar(select(BuildJob).where(BuildJob.created_by == user.id, BuildJob.request_key == request_key))
    if previous:
        if previous.plan_id != plan.id or previous.submitted_version != body.lockVersion:
            raise Conflict("同一提交键已用于其他构建内容", code="IDEMPOTENCY_CONFLICT")
        return await plan_out(session, user, plan, previous)
    current = await active(session, plan.id)
    if current:
        return await plan_out(session, user, plan, current)
    if plan.state == "completed":
        return await plan_out(session, user, plan)
    plans.check_version(plan, body)
    snapshot = contract(plan)
    job = BuildJob(code="BUILDJOB-" + uuid4().hex, plan_id=plan.id, created_by=user.id, created_at=now(),
        tenant_id=user.tenant_id, data_purpose=session.info.get("data_purpose"), request_key=request_key,
        submitted_version=plan.lock_version, expected_plan_version=plan.lock_version,
        contract_digest=plans.digest(snapshot), snapshot=snapshot, next_run_at=now(),
        completed_steps=sum(step["state"] == "applied" for step in plan.steps))
    session.add(job)
    await session.flush()
    event(session, job, "submitted", "构建已提交后台，关闭页面后继续处理")
    from app.modules.qa.wakeup import notify_authoring
    notify_authoring(getattr(user, "ontology_id", getattr(job, "ontology_id", None)))
    return await plan_out(session, user, plan, job)


@router.get("/assistant/jobs/{code}")
async def read_job(code: str, session: SessionDep, user: CurrentUserDep):
    return await public(session, await owned(session, user, code))


@router.get("/assistant/jobs/{code}/events")
async def history(code: str, session: SessionDep, user: CurrentUserDep, after: int = Query(0, ge=0)):
    job = await owned(session, user, code)
    rows = list(await session.scalars(select(BuildJobEvent).where(BuildJobEvent.job_id == job.id, BuildJobEvent.id > after)
                                     .order_by(BuildJobEvent.id).limit(26)))
    return {"items": [{"id": e.id, "kind": e.kind, "stepKey": e.step_key, "message": e.message,
                       "error": e.error, "at": e.created_at.isoformat()} for e in rows[:25]],
            "nextAfter": rows[24].id if len(rows) > 25 else None}


@router.get("/assistant/plans/{code}/jobs")
async def job_history(code: str, session: SessionDep, user: CurrentUserDep, after: int = Query(0, ge=0)):
    plan = await plans.get_plan(session, user, code)
    rows = list(await session.scalars(select(BuildJob).where(BuildJob.plan_id == plan.id, BuildJob.created_by == user.id,
        *context_scope(session, user),
        BuildJob.id < after if after else True).order_by(BuildJob.id.desc()).limit(26))) if await ready(session) else []
    items = [await public(session, job) for job in rows[:25] if all(plans.can_author(user, s["target"]) for s in job.snapshot)]
    return {"items": items, "nextAfter": rows[24].id if len(rows) > 25 else None}


@router.post("/assistant/jobs/{code}:cancel")
async def cancel(code: str, body: CancelIn, session: SessionDep, user: CurrentUserDep):
    job = await owned(session, user, code, content=False)
    if body.epoch != job.epoch:
        raise Conflict("作业已进入新的恢复轮次，请刷新状态", code="BUILD_JOB_CHANGED")
    if job.state in ACTIVE:
        await session.execute(insert(BuildJobEvent).values(ontology_id=require_ontology_id(session), job_id=job.id,
            epoch=job.epoch, kind="cancel_requested", message="已请求取消，等待当前事务结束", created_by=user.id, created_at=now())
            .on_conflict_do_nothing(index_elements=["ontology_id", "job_id", "epoch"], index_where=text("kind = 'cancel_requested'")))
        from app.modules.qa.wakeup import notify_authoring
        notify_authoring(getattr(user, "ontology_id", getattr(job, "ontology_id", None)))
    value = await public(session, job)
    if not all(plans.can_author(user, step["target"]) for step in job.snapshot):
        value["error"], value["currentStep"] = None, None
    return value


@router.post("/assistant/jobs/{code}:resume")
async def resume(code: str, body: ResumeIn, session: SessionDep, user: CurrentUserDep):
    author(user)
    await owned(session, user, code)
    plan, job = await locked(session, code)
    if job.lock_version != body.version:
        raise VersionConflict()
    if job.state not in ("failed", "blocked", "cancelled"):
        raise Conflict("当前作业不需要恢复", code="BUILD_JOB_RESUME_BLOCKED")
    await plans.get_plan(session, user, plan.code)
    if await active(session, plan.id):
        raise Conflict("该构建已有活动作业，请查看其进展", code="BUILD_JOB_ACTIVE")
    if plans.digest(contract(plan)) != job.contract_digest:
        raise Conflict("构建内容已修订，请保存当前版本，原作业历史保留", code="BUILD_JOB_PLAN_CHANGED")
    job.state, job.epoch, job.attempts = "queued", job.epoch + 1, 0
    job.expected_plan_version = plan.lock_version
    job.lease_token, job.lease_until, job.finished_at, job.error = None, None, None, None
    job.next_run_at = now()
    event(session, job, "resumed", "继续原作业及原已保存回执")
    await session.flush()
    from app.modules.qa.wakeup import notify_authoring
    notify_authoring(getattr(user, "ontology_id", getattr(job, "ontology_id", None)))
    return await public(session, job)
