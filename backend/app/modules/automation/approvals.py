"""A human decision and its SLA share the workflow cursor's transaction lock."""

from datetime import datetime, timedelta

from app.common.auth import check_func
from app.core.errors import Conflict, Forbidden
from app.modules.admin.models import SysUser
from app.modules.admin.permissions import function_access_predicate, workspace_member_query
from app.modules.automation import service
from app.modules.ontology.models import OntologyMember


async def approvers(session, codes=None):
    query = workspace_member_query(session).where(
        (OntologyMember.role == "owner") | function_access_predicate(SysUser.id, "rules", "view"),
    )
    if codes is not None:
        query = query.where(SysUser.code.in_(codes))
    return [{"id": code, "name": name} for code, name in await session.execute(query)]


def stamp(now):
    return now.isoformat(timespec="microseconds")


def deadline(approval):
    return datetime.fromisoformat(approval["dueAt"])


def state_of(step):
    return (step.inputs or {}).get("approval")


def has_session(user):
    return user.ontology_role in ("owner", "editor", "viewer") and not (
        user.is_service_account or user.api_key_prefix or user.api_scopes is not None
    )


def can_decide(session, user, run, step, now):
    approval = state_of(step)
    return bool(approval and has_session(user) and approval["assigneeId"] == user.id
                and session.info.get("data_purpose") == run.data_purpose
                and run.state == step.state == "waiting_approval"
                and run.phase == step.phase == "forward" and run.cursor == step.step_key
                and now < deadline(approval) and (run.expires_at is None or now < run.expires_at))


def output(session, user, run, step, source_readable):
    approval = state_of(step)
    if not approval:
        return None
    return {**approval, "canDecide": source_readable and can_decide(session, user, run, step, service.execution_now())}


def log(step, entry):
    step.history = [*(step.history or []), entry]


async def assign(session, run, step, spec, assignee, now, *, previous=None):
    if not await approvers(session, {assignee}):
        raise service.invalid("当前审批接收人已停用或不再属于本体", "AUTOMATION_APPROVER_UNAVAILABLE")
    value = {"assigneeId": assignee, "dueAt": stamp(now + timedelta(seconds=spec.timeout_seconds))}
    if previous:
        value["escalatedAt"] = stamp(now)
    else:
        step.started_at = now
        step.attempts += 1
    step.inputs = {"approval": value}
    run.state = step.state = "waiting_approval"
    run.error_code = run.error_message = step.error_code = step.error_message = None
    log(step, {"kind": "approvalEscalated" if previous else "approvalAssigned",
               "assigneeId": assignee, "fromAssigneeId": previous, "at": stamp(now), "dueAt": value["dueAt"]})


async def advance(session, run, step, spec, plan, rows):
    from app.modules.automation.runner import compensate_failure

    now = service.execution_now()
    if run.expires_at is not None and now >= run.expires_at:
        run.state = step.state = "expired"
        run.error_code = step.error_code = "AUTOMATION_EXPIRED"
        run.error_message = step.error_message = "流程已过有效期，未执行人工审批后的步骤"
        run.finished_at = step.finished_at = now
        return None
    value = state_of(step)
    if not value:
        await assign(session, run, step, spec, spec.assignee_id, now)
    elif now >= deadline(value):
        if spec.escalate_to and not value.get("escalatedAt"):
            await assign(session, run, step, spec, spec.escalate_to, now, previous=value["assigneeId"])
        else:
            log(step, {"kind": "approvalTimedOut", "assigneeId": value["assigneeId"], "at": stamp(now)})
            return compensate_failure(run, step, plan, rows, service.invalid("人工审批已超时", "AUTOMATION_APPROVAL_TIMEOUT"))
    else:
        run.state = step.state = "waiting_approval"
        run.error_code = run.error_message = step.error_code = step.error_message = None
    return None


async def decide(session, user, run, step_id, decision, comment):
    from app.modules.automation.runner import completed, compensate_failure, plan_of, step_rows

    check_func(user, "rules", "view")
    if not has_session(user):
        raise Forbidden("流程审批需使用已分派成员的登录会话", code="AUTOMATION_APPROVAL_DENIED")
    rows = await step_rows(session, run)
    step = rows.get(("forward", step_id))
    if step is None or step.kind != "approval":
        raise Conflict("该步骤没有人工审批", code="STATE_INVALID")
    saved = step.result or {}
    if saved.get("decision") == decision and saved.get("decidedBy") == user.id and saved.get("comment") == comment:
        return False
    await service.require_execution_enabled(session)
    now = service.execution_now()
    value = state_of(step)
    if value and value["assigneeId"] != user.id:
        raise Forbidden("该审批已分派给其他成员，请刷新", code="AUTOMATION_APPROVAL_DENIED")
    if not can_decide(session, user, run, step, now):
        raise Conflict("审批已处理、超过时限或当前数据用途已变化，请刷新", code="AUTOMATION_APPROVAL_STATE")
    await service.authorize_origin_read(session, user, run.origin)
    plan = plan_of(run)
    spec = next(item for item in plan.steps if item.id == step_id)
    result = {"decision": decision, "approved": decision == "approve", "decidedBy": user.id,
              "decidedAt": stamp(now), "comment": comment}
    log(step, {"kind": "approvalDecided", **result})
    if decision == "approve":
        completed(run, step, spec, plan, rows, result)
    else:
        step.result = result
        compensate_failure(run, step, plan, rows, service.invalid("人工审批未通过", "AUTOMATION_APPROVAL_REJECTED"))
    return True
