"""Normal UI endpoints for ontology-defined goals and their original execution records."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import Field
from sqlalchemy import func, select

from app.common.auth import CurrentUserDep
from app.core.errors import NotFound
from app.db.session import SessionDep
from app.modules.qa import goal_runtime, task_service
from app.modules.qa.goal_contracts import Acceptance, GoalInput, Input, ProfileInput, TriggerInput, discovery_schema
from app.modules.qa.goal_models import GoalProfile
from app.modules.qa.task_models import QaTask, QaTaskStep
from app.modules.qa.task_router import task_schema_ready

router = APIRouter(prefix="/goals", dependencies=[Depends(task_schema_ready)])
Nonce = Annotated[
    str, Header(alias="Idempotency-Key", min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
]


class Control(Input):
    expected_version: int = Field(ge=1, strict=True)


class Approval(Control):
    plan_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class Answer(Control):
    text: str = Field(min_length=1, max_length=4000, pattern=r"^[^\x00]+$")


class Revision(GoalInput):
    expected_version: int = Field(ge=1, strict=True)
    keep_scope: bool = False


async def own(session, user, code, *, lock=False):
    task = await task_service.own(session, user, code, lock=lock)
    if not task.context.get("goalRuntime"):
        raise NotFound("不是新版目标任务")
    return task


@router.get("/status")
async def status(session: SessionDep, user: CurrentUserDep):
    from app.modules.qa.task_health import runtime_status

    ready = await goal_runtime.schema_ready(session)
    current = await goal_runtime.effective_profile(session, user) if ready else None
    can_configure = user.ontology_role in ("owner", "editor") and user.func.get("releases") == "manage"
    return {
        "ready": ready,
        "enabled": bool(current and current.enabled),
        "canConfigure": can_configure,
        "profile": (
            {
                "domain": current.domain,
                "enabled": current.enabled,
                "definition": current.definition if can_configure else {},
                "version": current.lock_version,
            }
            if current
            else None
        ),
        "runtime": await runtime_status(
            session, user, context_key="goalRuntime", queue="business"
        )
        if current
        else None,
        "acceptanceSchema": discovery_schema(Acceptance.model_json_schema(by_alias=True)),
    }


@router.put("/profile")
async def configure(body: ProfileInput, session: SessionDep, user: CurrentUserDep):
    return await goal_runtime.save_profile(session, user, body)


@router.post("/civilian-capabilities:install", deprecated=True, include_in_schema=False)
async def install_capabilities(session: SessionDep, user: CurrentUserDep):
    from app.modules.office.capability_package import install

    return await install(session, user)


@router.get("/scope-options")
async def scope_options(
    session: SessionDep,
    user: CurrentUserDep,
    object_type: str = Query(alias="objectType"),
    q: str = Query("", max_length=100),
    page: int = Query(1, ge=1),
):
    from app.modules.qa import goal_reads, resource_catalog

    await goal_runtime.profile(session, user)
    definition = await resource_catalog.definition(session, user, "objects", object_type)
    title = next((p["api"] for p in definition["properties"] if p.get("title")), definition["primaryKey"])
    result = await goal_reads.objects(
        session, user, {"objectType": object_type, "fields": [title], "kw": q, "page": page, "size": 20}
    )
    return {
        "items": [
            {"id": str(r[result["primaryKey"]]), "name": str(r.get(title) or r[result["primaryKey"]])}
            for r in result["rows"]
        ],
        "nextPage": result["nextPage"],
    }


@router.get("/event-schema/{code}")
async def event_schema(code: str, session: SessionDep, user: CurrentUserDep):
    from app.modules.qa.goal_events import event_schema

    await goal_runtime.profile(session, user)
    return await event_schema(session, user, code)


@router.post("", status_code=201)
async def create(
    body: GoalInput, session: SessionDep, user: CurrentUserDep, response: Response, idempotency_key: Nonce
):
    task, created = await task_service.create(
        session,
        user,
        body.goal.strip(),
        None,
        idempotency_key,
        task_type="goal-agent-v1",
        runtime_goal=body.model_dump(mode="json", by_alias=True, exclude={"goal"}),
    )
    if not created:
        response.status_code = 200
    return await task_service.public(session, user, task)


@router.get("")
async def listing(session: SessionDep, user: CurrentUserDep, page: int = Query(1, ge=1),
                  request_key:str|None=Query(None,alias="requestKey",min_length=1,max_length=80)):
    statement = select(QaTask).where(
        QaTask.owner_code == user.id, QaTask.context["goalRuntime"].as_string().is_not(None)
    )
    if request_key:
        statement=statement.where(QaTask.request_key==task_service.scoped_key(user.ontology_id,user.id,request_key))
    total = await session.scalar(select(func.count()).select_from(statement.subquery()))
    rows = await session.scalars(statement.order_by(QaTask.id.desc()).offset((page - 1) * 10).limit(10))
    return {
        "items": [await task_service.public(session, user, row) for row in rows],
        "total": total,
        "page": page,
        "size": 10,
    }


@router.get("/triggers")
async def triggers(session: SessionDep, user: CurrentUserDep, page: int = Query(1, ge=1), retired: bool = False):
    from app.modules.qa import goal_events

    return await goal_events.listing(session, user, page, retired=retired)


@router.get("/requests/{nonce}")
async def submitted(nonce:str,session:SessionDep,user:CurrentUserDep):
    if not 1<=len(nonce)<=80:
        raise NotFound("原提交标识无效")
    task=await session.scalar(select(QaTask).where(QaTask.owner_code==user.id,
        QaTask.request_key==task_service.scoped_key(user.ontology_id,user.id,nonce),
        QaTask.context["goalRuntime"].as_string().is_not(None)))
    return {"found":task is not None,"task":await task_service.public(session,user,task) if task else None}


@router.post("/triggers", status_code=201)
async def add_trigger(body: TriggerInput, session: SessionDep, user: CurrentUserDep, idempotency_key: Nonce):
    from app.modules.qa import goal_events

    return await goal_events.save(session, user, body, key=idempotency_key)


@router.put("/triggers/{code}")
async def edit_trigger(code: str, body: TriggerInput, session: SessionDep, user: CurrentUserDep):
    from app.modules.qa import goal_events

    return await goal_events.save(session, user, body, code=code)


@router.delete("/triggers/{code}")
async def delete_trigger(
    code: str,
    session: SessionDep,
    user: CurrentUserDep,
    expected_version: int = Query(ge=1, alias="expectedVersion"),
):
    from app.modules.qa import goal_events

    return await goal_events.retire(session, user, code, expected_version)


@router.get("/triggers/{code}/receipts")
async def trigger_receipts(code: str, session: SessionDep, user: CurrentUserDep, page: int = Query(1, ge=1)):
    from app.modules.qa import goal_events

    return await goal_events.receipts(session, user, code, page)


@router.post("/triggers/{code}/receipts/{receipt_id}:retry")
async def retry_receipt(code: str, receipt_id: int, session: SessionDep, user: CurrentUserDep):
    from app.modules.qa import goal_events

    return await goal_events.retry(session, user, code, receipt_id)


@router.post("/triggers/{code}:run-now")
async def run_trigger_now(code: str, session: SessionDep, user: CurrentUserDep, idempotency_key: Nonce):
    from app.modules.qa import goal_events

    return await goal_events.run_schedule_now(session, user, code, key=idempotency_key)


@router.get("/{code}")
async def detail(code: str, session: SessionDep, user: CurrentUserDep):
    return await task_service.public(session, user, await own(session, user, code))


@router.get("/{code}/world")
async def world(code: str, session: SessionDep, user: CurrentUserDep):
    from app.modules.qa import goal_world
    task = await own(session, user, code)
    await task_service.current_contract(session, user, task)
    value = await goal_world.observe(session, user, task, {})
    return {**goal_world.summarize(value["goal"], task.context["goalRuntime"].get("world"),
                                  criteria=goal_world.specification(task.context["goalRuntime"])),
            "goalRevision": task.goal_revision, "eventRevision": value["eventRevision"],
            "observedAt": task_service.now().isoformat(), "verification": value["goal"],
            "historicalConclusionUnchanged": True}


@router.get("/{code}/plan-steps/{step_id}/inspection")
async def inspect_step(code: str, step_id: str, session: SessionDep, user: CurrentUserDep):
    from app.modules.qa import goal_world
    task = await own(session, user, code)
    await task_service.current_contract(session, user, task)
    item = next((s for s in (task.context["goalRuntime"].get("plan") or {}).get("steps", [])
                 if s["id"] == step_id), None)
    if item is None:
        raise NotFound("原方案步骤不存在")
    return await goal_world.inspect(session, user, task, item["tool"], item["arguments"])


@router.get("/{code}/plan-validation")
async def validate_plan(code: str, session: SessionDep, user: CurrentUserDep):
    from app.modules.semantics.plan_validation import validate
    task = await own(session, user, code)
    await task_service.current_contract(session, user, task)
    proposal = task.context["goalRuntime"].get("plan")
    if proposal is None:
        raise NotFound("目标尚无可验证的方案")
    result = await validate(session, user, task, proposal)
    return {**result, "planHash": task.context["goalRuntime"].get("planHash")}


@router.get("/{code}/steps")
async def evidence(
    code: str, session: SessionDep, user: CurrentUserDep, before: int | None = Query(None, ge=1)
):
    task = await own(session, user, code)
    await task_service.current_contract(session, user, task)
    statement = select(QaTaskStep).where(QaTaskStep.task_id == task.id)
    if before:
        statement = statement.where(QaTaskStep.id < before)
    rows = list(await session.scalars(statement.order_by(QaTaskStep.id.desc()).limit(31)))
    for revision in {row.goal_revision for row in rows}:
        await goal_runtime.revision_access(session, user, task, revision)
    return {
        "items": [
            {
                "cursor": r.id,
                "id": r.kind,
                "operation": r.operation,
                "params": r.params,
                "result": r.result,
                "state": r.state,
                "errorMessage": r.error_message,
            }
            for r in reversed(rows[:30])
        ],
        "nextCursor": rows[29].id if len(rows) > 30 else None,
    }


@router.post("/{code}:approve")
async def approve(code: str, body: Approval, session: SessionDep, user: CurrentUserDep):
    task = await own(session, user, code, lock=True)
    await goal_runtime.approve(session, user, task, body.expected_version, body.plan_hash)
    return await task_service.public(session, user, task)


@router.post("/{code}:answer")
async def answer(code: str, body: Answer, session: SessionDep, user: CurrentUserDep):
    task = await own(session, user, code, lock=True)
    await goal_runtime.answer(session, user, task, body.text, body.expected_version)
    return await task_service.public(session, user, task)


@router.post("/{code}:replan")
async def replan(code: str, body: Control, session: SessionDep, user: CurrentUserDep):
    task = await own(session, user, code, lock=True)
    await goal_runtime.replan(session, user, task, body.expected_version)
    return await task_service.public(session, user, task)


@router.post("/{code}:revise")
async def revise(code: str, body: Revision, session: SessionDep, user: CurrentUserDep):
    task = await own(session, user, code, lock=True)
    await goal_runtime.revise(
        session,
        user,
        task,
        body.model_dump(mode="json", by_alias=True, exclude={"expected_version"}),
        body.expected_version,
    )
    return await task_service.public(session, user, task)
