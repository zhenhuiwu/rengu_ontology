"""Observe and control original resources only; no replacement requests during recovery."""

from fastapi import BackgroundTasks
from sqlalchemy import select

from app.common.auth import check_func
from app.core.errors import AppError, Conflict
from app.modules.qa import task_service
from app.modules.qa.task_models import QaTask


async def _context(session, user, task_code):
    row = await session.scalar(select(QaTask).where(QaTask.code == task_code, QaTask.owner_code == user.id))
    if row is None or not row.context.get("goalRuntime"):
        raise Conflict("原目标不存在或不可见", code="GOAL_ORIGIN_INVALID")
    if row.state not in ("queued", "running", "waiting_action", "waiting_input", "waiting_confirmation"):
        raise Conflict("目标已停止，未发起新的资源操作", code="GOAL_EXECUTION_STOPPED")
    session.info["data_purpose"] = row.data_purpose
    actor = await task_service.actor(session, row)
    session.info["governance_user"] = actor
    return row, actor


async def _function(user, task_code, ref, cancel, *, recover=False):
    from app.modules.functions import jobs

    async with task_service.sessions(user.ontology_id) as session:
        _, actor = await _context(session, user, task_code)
        job = await jobs.get(session, actor, ref["id"])
        if cancel and job.state not in jobs.TERMINAL:
            job = await jobs.request_cancel(session, actor, job)
        state = job.state
        if state == "unknown" and not recover and not cancel:
            return {
                "status": "unknown",
                "resource": ref,
                "receipt": jobs.public(job),
                "message": "异步计算结果未知，只能核对原任务",
            }
    if state in jobs.ACTIVE and not ref.get("observeOnly"):
        await jobs.dispatch(ref["id"], user.ontology_id, query_only=state != "queued" or cancel)
    async with task_service.sessions(user.ontology_id) as session:
        _, actor = await _context(session, user, task_code)
        job = await jobs.get(session, actor, ref["id"])
        receipt = jobs.public(job)
        state = receipt["status"]
        status = state if state in ("succeeded", "failed", "cancelled", "unknown") else "pending"
        if receipt.get("resultUnavailable"):
            status = "blocked"
        if state=="queued" and receipt.get("errorCode") in (
            "FUNCTION_JOB_ACCESS_CHANGED","FUNCTION_JOB_TARGET_CHANGED","FUNCTION_JOB_PAYLOAD_UNAVAILABLE"):
            status="blocked"
        return {
            "status": status,
            "resource": ref,
            "receipt": receipt,
            "phase": "waiting_function",
            "message": receipt.get("errorMessage") or receipt.get("resultUnavailable"),
        }


async def _cancel_unsent_action(session, actor, service, run, task_code):
    from app.modules.dynamic.models import ActionStatus
    from app.modules.integration.execution import QUEUED, reject_before_dispatch
    from app.modules.integration.models import CallKind, WritebackCall
    from app.modules.integration.reconcile import lock_run
    from app.modules.qa.task_actions import lock_task_origin

    marker = (run.review_snapshot or {}).get("goalTask") or {}
    if marker.get("runtimeVersion") != 2 or marker.get("taskId") != task_code:
        raise Conflict("原动作不属于此目标，未撤回", code="GOAL_ORIGIN_INVALID")
    check_func(actor, "action-center", "manage")
    await lock_task_origin(session, run)
    run = await lock_run(session, run.code)
    if run.status == ActionStatus.staged:
        return await service.withdraw(run.code, "原目标请求取消，撤回尚未提交的操作")
    call = await session.scalar(
        select(WritebackCall)
        .where(
            WritebackCall.action_run_id == run.id,
            WritebackCall.kind == CallKind.write,
            WritebackCall.msg == QUEUED,
        )
        .with_for_update()
    )
    if call is not None and run.status == ActionStatus.unknown:
        await reject_before_dispatch(
            session, run, call, Conflict("目标已取消，未发送排队动作", code="GOAL_CANCELLED_BEFORE_DISPATCH")
        )
    return run


async def _action(user, task_code, ref, cancel):
    from app.modules.automation.runner import action_service
    from app.modules.dynamic.models import ActionStatus
    from app.modules.dynamic.service import local_effects
    from app.modules.integration.execution import dispatch_run
    from app.modules.qa.task_actions import _receipt

    async with task_service.sessions(user.ontology_id) as session:
        _, actor = await _context(session, user, task_code)
        service = await action_service(session, actor)
        run = await service.get(ref["id"])
        receipt = await _receipt(service, run)
        queued = run.status == ActionStatus.unknown and run.result_code == "QUEUED"
        if cancel and (run.status == ActionStatus.staged or queued):
            run = await _cancel_unsent_action(session, actor, service, run, task_code)
            receipt = await _receipt(service, run)
            if run.status in (ActionStatus.withdrawn, ActionStatus.failed):
                return {"status": "cancelled", "resource": ref, "receipt": receipt}
        if cancel and receipt["outcome"] == "waiting_action":
            return {
                "status": "blocked",
                "resource": ref,
                "receipt": receipt,
                "message": "原动作仍待确认或在途，请在原动作记录中停止或对账；尚未确认取消",
            }
    if queued and not ref.get("observeOnly"):
        await dispatch_run(ref["id"], user.ontology_id)
    async with task_service.sessions(user.ontology_id) as session:
        _, actor = await _context(session, user, task_code)
        service = await action_service(session, actor)
        run = await service.get(ref["id"])
        receipt = await _receipt(service, run)
        status = receipt["outcome"]
        phase = "waiting_confirmation" if run.status == ActionStatus.staged else "waiting_action"
        effects_state = local_effects(run).get("state")
        if status == "succeeded" and effects_state == "pending":
            status = "waiting_action"
        if status == "succeeded" and effects_state == "failed":
            return {"status": "blocked", "resource": ref, "receipt": receipt,
                    "message": "原动作的本地写回仍需处理，请查看原回执"}
        return {
            "status": "pending"
            if status == "waiting_action"
            else "failed"
            if status == "not_executed"
            else status,
            "resource": ref,
            "receipt": receipt,
            "phase": phase,
            "message": "原动作结果未知，需人工对账" if status == "unknown" else receipt.get("failReason"),
        }


async def _unknown_functions(session, run, found=None):
    from app.modules.automation.groups import children
    from app.modules.automation.runner import step_rows
    from app.modules.functions.models import FnJob

    found = [] if found is None else found
    rows = await step_rows(session, run)
    step = rows.get((run.phase, run.cursor))
    if step is None or len(found) >= 20:
        return found
    if step.function_job_id:
        job = await session.get(FnJob, step.function_job_id)
        if job and job.state == "unknown":
            found.append({"kind": "function", "id": job.code})
    if step.kind in ("parallel", "foreach", "repeat"):
        for child in await children(session, step):
            await _unknown_functions(session, child, found)
            if len(found) >= 20:
                break
    return found


async def _automation(user, task_code, ref, cancel, *, recover=False):
    from app.modules.automation import service
    from app.modules.automation.runner import ACTIVE, drive

    async with task_service.sessions(user.ontology_id) as session:
        _, actor = await _context(session, user, task_code)
        run = await service.get_run(session, actor, ref["id"])
        state = run.state
        unknown_functions = await _unknown_functions(session, run)
        group_failure = state == "failed" and run.error_code == "AUTOMATION_CHILD_FAILED"
        child_refs = []
        if cancel:
            from app.modules.automation.groups import SETTLED, children
            from app.modules.automation.runner import step_rows

            steps = await step_rows(session, run)
            active = steps.get((run.phase, run.cursor))
            if active is not None and active.action_run_id:
                from app.modules.automation.runner import action_service
                from app.modules.dynamic.models import ActionRun

                service_actions = await action_service(session, actor)
                action = await session.get(ActionRun, active.action_run_id)
                if action is not None:
                    await service_actions.get(action.code)
                    await _cancel_unsent_action(session, actor, service_actions, action, task_code)
            if active is not None and active.kind in ("parallel", "foreach", "repeat"):
                child_refs = [
                    {"kind": "automation", "id": child.code}
                    for child in await children(session, active)
                    if child.state not in SETTLED
                ]
    if recover and not cancel:
        for job in unknown_functions:
            await _function(user, task_code, job, False, recover=True)
    if child_refs:
        children = [await _automation(user, task_code, child, True) for child in child_refs[:20]]
        unresolved = next(
            (child for child in children if child["status"] not in ("succeeded", "failed", "cancelled")), None
        )
        if unresolved or len(child_refs) > 20:
            return {
                "status": unresolved["status"] if unresolved else "pending",
                "resource": ref,
                "phase": "cancel_requested",
                "children": children,
                "message": unresolved.get("message") if unresolved else "正在取消原子流程",
            }
    if recover and not cancel and state in ("failed", "blocked_access", "blocked_effects"):
        from app.modules.automation.router import resume, retry_step

        callbacks = BackgroundTasks()
        async with task_service.sessions(user.ontology_id) as session:
            _, actor = await _context(session, user, task_code)
            operation = retry_step if state == "failed" and not group_failure else resume
            await operation(ref["id"], session, actor, callbacks)
        await callbacks()
    elif cancel and state in (*ACTIVE, "blocked_access", "blocked_unknown", "blocked_effects"):
        from app.modules.automation.router import cancel as cancel_flow

        callbacks = BackgroundTasks()
        try:
            async with task_service.sessions(user.ontology_id) as session:
                _, actor = await _context(session, user, task_code)
                await cancel_flow(ref["id"], session, actor, callbacks)
            await callbacks()
        except AppError as error:
            return {
                "status": "unknown" if error.code == "ACTION_RESULT_UNKNOWN" else "blocked",
                "resource": ref,
                "message": error.message,
            }
    elif state in ACTIVE and state not in ("waiting_confirmation", "waiting_approval") and not ref.get("observeOnly"):
        await drive(ref["id"], user.ontology_id)
    async with task_service.sessions(user.ontology_id) as session:
        _, actor = await _context(session, user, task_code)
        receipt = await service.detail(session, actor, ref["id"])
        current_run = await service.get_run(session, actor, ref["id"])
        unknown_functions = await _unknown_functions(session, current_run)
        state = receipt.get("state") or receipt.get("status")
        status = (
            "unknown"
            if state == "blocked_unknown" or unknown_functions
            else "blocked"
            if state in ("blocked_access", "blocked_effects")
            else (
                state
                if state in ("succeeded", "cancelled")
                else "failed"
                if state in ("failed", "expired", "compensated", "compensation_incomplete")
                else "pending"
            )
        )
        if receipt.get("valuesUnavailable"):
            status = "blocked"
        return {
            "status": status,
            "resource": ref,
            "receipt": receipt,
            "phase": "waiting_confirmation" if state == "waiting_confirmation" else "waiting_workflow",
            "message": "原流程包含结果未知的异步计算，请查询原任务回执"
            if unknown_functions
            else "原流程正在等待人工审批" if state == "waiting_approval"
            else receipt.get("errorMessage"),
            "unknownFunctions": unknown_functions,
        }


async def _office(user, task_code, ref, cancel):
    from app.modules.office.models import OfficeTicket

    if cancel:
        return {"status": "cancelled", "resource": ref, "message": "已停止目标等待，原工单保留"}
    async with task_service.sessions(user.ontology_id) as session:
        await _context(session, user, task_code)
        ticket = await session.scalar(select(OfficeTicket).where(OfficeTicket.code == ref["id"]))
        if ticket is None:
            return {"status": "blocked", "resource": ref, "message": "原维修工单不存在，不能凭空等待验收"}
        if ticket.status == "cancelled":
            return {"status": "cancelled", "resource": ref, "message": "原维修工单已取消"}
        return {
            "status": "succeeded" if ticket.status in ("verified", "closed") else "pending",
            "resource": ref,
            "phase": "waiting_feedback",
            "ticketStatus": ticket.status,
        }


async def poll(user, task, parameters):
    cancel = bool(task.context["goalRuntime"].get("cancelRequested"))
    results = []
    if not parameters.get("resources"):
        raise AppError("原目标缺少等待资源，不能当作成功", code="GOAL_RESOURCE_INVALID", status_code=409)
    for ref in parameters["resources"]:
        function = {
            "function": _function,
            "automation": _automation,
            "action": _action,
            "office_feedback": _office,
        }.get(ref.get("kind"))
        if function is None:
            raise AppError("原等待资源类型不可核验", code="GOAL_RESOURCE_INVALID", status_code=409)
        try:
            if function in (_automation, _function):
                results.append(
                    await function(user, task.code, ref, cancel, recover=bool(parameters.get("recover")))
                )
            else:
                results.append(await function(user, task.code, ref, cancel))
        except AppError as error:
            results.append(
                {"status": "blocked", "resource": ref, "message": error.message, "code": error.code}
            )
    statuses = {r["status"] for r in results}
    for status in ("unknown", "blocked"):
        if status in statuses:
            bad = next(r for r in results if r["status"] == status)
            return {"status": status, "resources": results, "message": bad.get("message")}
    if cancel:
        return {
            "status": "cancelled" if statuses <= {"succeeded", "failed", "cancelled"} else "pending",
            "phase": "cancel_requested",
            "resources": results,
        }
    if "failed" in statuses and "pending" not in statuses:
        bad = next(r for r in results if r["status"] == "failed")
        return {"status": "failed", "resources": results, "message": bad.get("message")}
    if statuses <= {"succeeded", "cancelled"}:
        return {"status": "cancelled" if "cancelled" in statuses else "succeeded", "resources": results}
    waiting = next((r for r in results if r["status"] == "pending"), {})
    return {"status": "pending", "resources": results, "phase": waiting.get("phase", "waiting_resource")}
