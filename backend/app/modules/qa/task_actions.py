"""Task proposals and effect checks over the original action engine, never a second executor."""

import hashlib
import json
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy import select

from app.common.auth import check_func, resolve_user
from app.common.ontology import require_ontology_id
from app.core.errors import AppError
from app.core.schema import _tz
from app.db.dialects import get_adapter
from app.modules.dynamic.models import ActionRun, ActionStatus, ReconcileResult
from app.modules.dynamic.schemas import StageIn
from app.modules.qa import task_tools
from app.modules.qa.explore_api import _out

MARKER = "goalTask"


def invalid(message, code="QA_TASK_ACTION_INVALID", status=409):
    return AppError(message, code=code, status_code=status)


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    ).hexdigest()


@contextmanager
def budgets(session, reserve_read=None, reserve_tool=None):
    previous = {key: session.info.get(key) for key in ("task_reserve_read", "task_reserve_tool")}
    for key, value in (("task_reserve_read", reserve_read), ("task_reserve_tool", reserve_tool)):
        if value is not None:
            session.info[key] = value
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                session.info.pop(key, None)
            else:
                session.info[key] = value


def _enabled(task, user, *, execution=False):
    from app.modules.qa.task_service import action_execution_allowed, action_suggestions_allowed, human

    human(user)
    if execution or (task.context or {}).get("actionSuggestions") != "confirm-required":
        check_func(user, "action-center", "manage")
    if (
        task.task_type != "goal-agent-v1"
        or not (action_execution_allowed(task) if execution else action_suggestions_allowed(task))
        or task.owner_code != user.id
        or task.ontology_id != user.ontology_id
    ):
        raise invalid("当前任务或只读约束不允许该操作建议或确认", "QA_TASK_ACTION_NOT_ALLOWED", 403)


async def _catalog_action(session, user, value, *, execution=True):
    from app.modules.action import policy
    from app.modules.action.checker import param_valid, structured_params
    from app.modules.action.condition_expr import Unavailable
    from app.modules.qa.task_agent import contract

    catalog = await contract(session, user)
    action = next((item for item in catalog["actions"] if item["id"] == value["actionType"]), None)
    if action is None or action.get("rowAccess") == "none" or action.get("object") != value["objKind"]:
        raise invalid("操作或目标不在当前授权目录内", "QA_TASK_ACTION_NOT_ALLOWED", 403)
    if action.get("version") != value["expectedTypeVersion"]:
        raise invalid("动作定义已变化，原确认不可使用", "ACTION_DEFINITION_VERSION_MISMATCH")
    if execution:
        policy.gate(policy.stored(action.get("policy")), "AI")
    params = structured_params(value["params"])
    declared = {field["api"]: field for field in action.get("params", [])}
    if set(params) - set(declared) or any(
        field.get("required") and name not in params for name, field in declared.items()
    ):
        raise invalid("操作参数含未声明字段或缺少必填项", status=422)
    # Only fixed business operations; raw SQL/script interpreters are outside this pilot.
    if set(declared) & {"sql", "script", "sourceCode", "pythonCode", "querySql", "javascript"}:
        raise invalid("任务不调用自由SQL或脚本执行器", "QA_TASK_ACTION_UNSUPPORTED", 422)
    try:
        for name, item in params.items():
            field = declared[name]
            if not param_valid(field["type"], item):
                raise invalid("操作参数类型与已发布定义不符", status=422)
            if field.get("enum"):
                values = item if field["type"] == "枚举列表" else [item]
                if any(choice not in field["enum"] for choice in values):
                    raise invalid("操作参数不在已发布取值中", status=422)
    except Unavailable:
        raise invalid("操作参数缺少可校验的受控类型", "QA_TASK_ACTION_UNSUPPORTED", 422) from None
    return action, catalog


def execution_blocked_reason(task, user, action):
    from app.modules.action import policy

    reasons = []
    if (task.context or {}).get("readOnlyConstraint"):
        reasons.append("当前只读，建议不会执行；须明确修订约束并重新核对后确认")
    try:
        check_func(user, "action-center", "manage")
    except AppError:
        reasons.append("当前没有动作执行管理权限")
    for caller in ("AI", policy.caller_of("手动", user)):
        try:
            policy.gate(policy.stored(action.get("policy")), caller)
        except AppError as error:
            if error.message not in reasons:
                reasons.append(error.message)
    return "；".join(reasons) or None


async def _unsettled(session, user, value, *, allowed_run=None):
    """A new task/key cannot bypass an unresolved operation on the same action target."""
    from app.modules.automation.runner import action_service

    scope = [user.ontology_id, value["actionType"], value["objKind"], value["objId"]]
    await get_adapter(session).xact_lock(session, "qa.task.target." + digest(scope))
    statement = select(ActionRun.code).where(
        ActionRun.ontology_id == user.ontology_id,
        ActionRun.action_type_code == value["actionType"],
        ActionRun.obj_kind == value["objKind"],
        ActionRun.obj_id == value["objId"],
        ActionRun.status.in_(
            [
                ActionStatus.staged,
                ActionStatus.approving,
                ActionStatus.executing,
                ActionStatus.unknown,
            ]
        ),
    )
    if allowed_run:
        statement = statement.where(ActionRun.code != allowed_run)
    from app.modules.dynamic.row_scope import scoped_instances

    statement = await scoped_instances(session, statement, user, ActionRun.obj_kind, ActionRun.obj_id)
    pending = await session.scalar(statement.order_by(ActionRun.id).limit(1))
    if pending is not None:
        details = None
        try:
            svc = await action_service(session, user)
            await svc.get(pending)
            details = {"runId": pending}
        except AppError:
            pass
        raise AppError(
            "同一操作目标存在未终结原运行，请先查询或对账，不能用新任务和新键重发",
            code="QA_TASK_ACTION_UNSETTLED",
            status_code=409,
            details=details,
        )


async def _verification(session, user, value):
    from app.modules.integration.action_edits import column_value
    from app.modules.qa.task_checks import _bound

    verification = value["verification"]
    if (verification["objectType"], verification["objectId"]) != (value["objKind"], value["objId"]):
        raise invalid("本批效果核验必须读取同一操作目标", "QA_TASK_VERIFICATION_INVALID", 422)
    fields = list(dict.fromkeys(item["field"] for item in verification["conditions"]))
    if len(fields) != len(verification["conditions"]):
        raise invalid("同一核验字段不能给出重复或冲突条件", "QA_TASK_VERIFICATION_INVALID", 422)
    bound = await _bound(session, user, {"objectType": value["objKind"], "fields": fields})
    conditions = []
    for condition in verification["conditions"]:
        field = condition["field"]
        normalized = column_value(bound.cols[field], condition["equals"])
        conditions.append({"field": field, "equals": _out(normalized, bound.props[field].data_type)})
    return {**verification, "conditions": conditions}


def _fingerprint(task, value):
    return digest(
        {
            "goal": task.goal,
            "goalRevision": task.goal_revision,
            "contract": (task.contract or {}).get("fingerprint"),
            "input": value,
        }
    )


async def prepare_action(session, user, task, step, args):
    from pydantic import ValidationError

    from app.modules.qa.task_agent import ProposeAction

    _enabled(task, user)
    try:
        body = ProposeAction.model_validate(args).model_dump(mode="json", by_alias=True)
        json.dumps(body, allow_nan=False)
    except (ValidationError, ValueError, TypeError):
        raise invalid("操作建议须包含受控目标、参数、版本和核验条件", status=422) from None
    action, _ = await _catalog_action(
        session, user, body, execution=(task.context or {}).get("actionSuggestions") != "confirm-required"
    )
    await _unsettled(session, user, body)
    verification = await _verification(session, user, body)
    value = {key: body[key] for key in ("actionType", "objKind", "objId", "params", "expectedTypeVersion")}
    value["verification"] = verification
    fingerprint = _fingerprint(task, value)
    key = "qta_" + digest([task.ontology_id, task.code, step.id, task.goal_revision])[:32]
    return {
        "proposalId": "PA-" + fingerprint[:24],
        "digest": fingerprint,
        "goalRevision": task.goal_revision,
        "proposalStepId": step.id,
        "operationKey": key,
        "input": value,
        "verification": verification,
        "reason": body["reason"],
        "evidenceStepIds": body["evidenceStepIds"],
        "action": {key: action.get(key) for key in ("id", "name", "version", "policy", "conds", "writeback")},
        "checksPending": True,
        "executionBlockedReason": execution_blocked_reason(task, user, action),
    }


async def _lifecycle_lock(session, task_code):
    await get_adapter(session).xact_lock(session, f"qa.task.action.{task_code}")


async def _authorized(session, user, task, step, proposal):
    from app.common.ontology import require_workers_enabled
    from app.modules.qa import task_service

    task_service.human(user)
    await _lifecycle_lock(session, task.code)
    await session.refresh(task)
    await session.refresh(step)
    _enabled(task, user, execution=True)
    await require_workers_enabled(session)
    await task_service.current_contract(session, user, task)
    authorization = (step.params or {}).get("authorization") or {}
    if (
        task.goal_revision != proposal.get("goalRevision")
        or step.goal_revision != task.goal_revision
        or proposal.get("digest") != _fingerprint(task, proposal["input"])
        or any(
            authorization.get(key) != proposal.get(key) for key in ("proposalId", "digest", "goalRevision")
        )
        or authorization.get("confirmedBy") != task.owner_code
        or (task.context or {}).get("activeActionStep") != step.kind
    ):
        raise invalid("目标、参数或定义已变化，原确认已失效", "QA_TASK_CONFIRMATION_STALE")
    if task.state in {"paused", "cancelled", "blocked", "budget_exhausted", "failed", "unknown", "completed"}:
        raise invalid("任务已停止或受阻，不能继续派发操作", "QA_TASK_ACTION_STOPPED")


async def stage_action(session, user, task, step, proposal, *, reserve_read=None, reserve_tool=None):
    from app.modules.automation.runner import action_service

    if (step.result or {}).get("runId"):
        return await query_action(
            session, user, task, step, proposal, reserve_read=reserve_read, reserve_tool=reserve_tool
        )
    await _authorized(session, user, task, step, proposal)
    await _catalog_action(session, user, proposal["input"])
    await _unsettled(session, user, proposal["input"])
    value = proposal["input"]
    svc = await action_service(session, user)
    with budgets(session, reserve_read, reserve_tool):
        run, created = await svc.stage(
            StageIn(
                type_id=value["actionType"],
                source={"type": "手动"},
                obj_kind=value["objKind"],
                obj_id=value["objId"],
                obj_label=value["objId"],
                params=json.dumps(value["params"], ensure_ascii=False),
                idempotency_key=proposal["operationKey"],
            ),
            expected_type_version=value["expectedTypeVersion"],
        )
    marker = {
        "taskId": task.code,
        "stepId": step.id,
        "proposalStepId": proposal["proposalStepId"],
        "goalRevision": task.goal_revision,
        "digest": proposal["digest"],
        "runId": run.code,
    }
    existing = (run.review_snapshot or {}).get(MARKER)
    if (not created and existing != marker) or (existing is not None and existing != marker):
        raise invalid("原业务键已绑定其他操作，不能替换原记录", "IDEMPOTENCY_CONFLICT")
    if not created:
        with budgets(session, reserve_read, reserve_tool):
            return {**(await _receipt(svc, run)), "created": False}
    run.review_snapshot = {**(run.review_snapshot or {}), MARKER: marker}
    await session.flush()
    return {
        "runId": run.code,
        "status": run.status.value,
        "outcome": "waiting_confirmation",
        "created": created,
    }


async def _original(session, user, task, step, proposal):
    from app.modules.automation.runner import action_service

    if task.owner_code != user.id or task.ontology_id != user.ontology_id or step.task_id != task.id:
        raise invalid("原操作不属于当前任务与身份", "QA_TASK_ACTION_NOT_ALLOWED", 403)
    run_id = (step.result or {}).get("runId")
    if not run_id:
        raise invalid("未持久绑定原动作运行，不能猜测或重新提交", "QA_TASK_ACTION_RUN_REQUIRED")
    svc = await action_service(session, user)
    run = await svc.get(run_id)
    origin = await action_origin(session, run)
    if (
        not origin
        or origin.get("taskId") != task.code
        or origin.get("stepId") != step.id
        or origin.get("digest") != proposal.get("digest")
    ):
        raise invalid("原动作关联与任务操作不一致", "QA_TASK_ACTION_BINDING_MISMATCH")
    return svc, run


async def _receipt(svc, run):
    detail = (await svc.detail(run)).model_dump(mode="json", by_alias=True)
    status = run.status.value
    succeeded = run.status == ActionStatus.succeeded or (
        run.status == ActionStatus.reconciled and run.reconcile_result == ReconcileResult.succeeded
    )
    outcome = (
        "succeeded"
        if succeeded
        else "unknown"
        if run.status == ActionStatus.unknown
        else "failed"
        if run.status in {ActionStatus.failed, ActionStatus.withdrawn, ActionStatus.reconciled}
        else "waiting_action"
    )
    if run.status == ActionStatus.reconciled and run.reconcile_result == ReconcileResult.not_executed:
        outcome = "not_executed"
    if run.status == ActionStatus.unknown and getattr(run, "result_code", None) == "QUEUED":
        outcome = "waiting_action"
    return {
        "runId": run.code,
        "status": status,
        "outcome": outcome,
        "typeVersion": run.type_version,
        "finishedAt": run.finished_at.isoformat() if getattr(run, "finished_at", None) else None,
        **{
            key: detail.get(key)
            for key in (
                "extRef",
                "reconcile",
                "failReason",
                "unknownReason",
                "dispatchPhase",
                "localEffectsState",
                "localEffectsError",
            )
        },
    }


async def confirm_action(session, user, task, step, proposal, *, reserve_read=None, reserve_tool=None):
    await _authorized(session, user, task, step, proposal)
    with budgets(session, reserve_read, reserve_tool):
        svc, run = await _original(session, user, task, step, proposal)
        if run.status == ActionStatus.staged:
            await _catalog_action(session, user, proposal["input"])
            await _unsettled(session, user, proposal["input"], allowed_run=run.code)
            run = await svc.confirm(run.code)
        return await _receipt(svc, run)


async def query_action(session, user, task, step, proposal, *, reserve_read=None, reserve_tool=None):
    check_func(user, "action-center", "view")
    with budgets(session, reserve_read, reserve_tool):
        svc, run = await _original(session, user, task, step, proposal)
        return await _receipt(svc, run)


async def action_origin(session, run):
    seen = set()
    # shortcut: stop after 64 ancestors; deeper retry chains need explicit source reconciliation.
    for _ in range(64):
        marker = (getattr(run, "review_snapshot", None) or {}).get(MARKER)
        if isinstance(marker, dict):
            return marker
        if getattr(run, "retry_of_id", None) is None:
            return None
        if run.retry_of_id in seen:
            break
        seen.add(run.retry_of_id)
        run = await session.get(ActionRun, run.retry_of_id)
        if run is None:
            break
    raise invalid("原重试链来源无法核验，不能派发", "QA_TASK_ACTION_ORIGIN_UNAVAILABLE")


async def lock_task_origin(session, run):
    """Take the task fence before the original run lock on every entry point."""
    marker = await action_origin(session, run)
    if marker is not None:
        await _lifecycle_lock(session, marker["taskId"])


async def preflight_task_action(session, run):
    """Fence only unsent task operations; the original engine owns known/unknown result recovery."""
    from app.modules.qa import task_service
    from app.modules.qa.task_models import QaTask, QaTaskStep

    marker = await action_origin(session, run)
    if marker is None:
        return
    if marker.get("runtimeVersion") == 2:
        from app.modules.qa.goal_runtime import preflight_action
        await preflight_action(session, run, marker)
        return
    if run.status in {ActionStatus.succeeded, ActionStatus.reconciled} or (
        run.status == ActionStatus.unknown and getattr(run, "result_code", None) != "QUEUED"
    ):
        return
    await _lifecycle_lock(session, marker["taskId"])
    task = await session.scalar(
        select(QaTask).where(QaTask.code == marker["taskId"]).execution_options(populate_existing=True)
    )
    step = await session.get(QaTaskStep, marker["stepId"], populate_existing=True)
    if (
        task is None
        or step is None
        or step.task_id != task.id
        or (step.result or {}).get("runId") != run.code
    ):
        raise invalid("任务原操作绑定不可核验，不能独立重提", "QA_TASK_ACTION_BINDING_MISMATCH")
    proposal = (step.result or {}).get("proposal") or {}
    user = await resolve_user(session, task.owner_code, task.tenant_id)
    await _authorized(session, user, task, step, proposal)
    await _unsettled(session, user, proposal["input"], allowed_run=run.code)
    if marker.get("digest") != proposal.get("digest") or run.code != marker.get("runId"):
        raise invalid("原任务操作已被修订，不能使用旧确认", "QA_TASK_CONFIRMATION_STALE")

    async def reserve_read():
        await task_service.reserve_action_operation(task.code, require_ontology_id(session), run.code, "read")

    async def reserve_tool():
        await task_service.reserve_action_operation(task.code, require_ontology_id(session), run.code, "tool")

    session.info["task_reserve_read"], session.info["task_reserve_tool"] = reserve_read, reserve_tool


async def reject_task_resubmit(session, run):
    if await action_origin(session, run) is not None:
        raise invalid(
            "该动作属于目标任务，请保留原运行并在原任务重新核对；不能独立换键重提",
            "QA_TASK_ACTION_RETRY_REQUIRED",
        )


async def verify_goal(session, user, task, step, proposal, reserve_read, *, reserve_tool=None):
    if task.goal_revision != proposal.get("goalRevision") or proposal.get("digest") != _fingerprint(
        task, proposal["input"]
    ):
        raise invalid("当前目标已修订，旧操作核验不能证明新目标", "QA_TASK_CONFIRMATION_STALE")
    receipt = await query_action(
        session, user, task, step, proposal, reserve_read=reserve_read, reserve_tool=reserve_tool
    )
    if receipt["outcome"] != "succeeded":
        return {
            "status": "unobservable",
            "actionSucceeded": False,
            "goalVerified": False,
            "receipt": receipt,
            "message": "原动作尚无成功回执；结果未知只查原运行，停止依赖操作",
        }
    verification = proposal["verification"]
    result = await task_tools.read_objects(
        session,
        user,
        {
            "objectType": verification["objectType"],
            "objectIds": [verification["objectId"]],
            "fields": [item["field"] for item in verification["conditions"]],
        },
        reserve_read,
    )
    from app.modules.qa.task_checks import _complete, _read_evidence

    _complete(result["sources"])
    _read_evidence(result["sources"], {verification["objectType"]})
    if len(result["rows"]) != 1 or any(
        warning["code"] == "REALTIME_FRESHNESS_UNKNOWN" for warning in result["warnings"]
    ):
        return {
            "status": "unobservable",
            "actionSucceeded": True,
            "goalVerified": False,
            "receipt": receipt,
            "sourceRead": result["sourceRead"],
            "message": "目标不可完整观察或来源实时新鲜度未知",
        }
    from app.modules.data.external_mirror import mirror_sources

    mirrors = list(mirror_sources(result["sources"]))
    if mirrors:

        def moment(value):
            if not isinstance(value, str):
                return None
            try:
                parsed = datetime.fromisoformat(value)
                return parsed.replace(tzinfo=_tz()) if parsed.tzinfo is None else parsed
            except ValueError:
                return None

        finished = moment(receipt.get("finishedAt"))
        if finished is None or any(
            (published := moment(source.get("dataPublishedAt"))) is None or published < finished
            for source in mirrors
        ):
            return {
                "status": "unobservable",
                "actionSucceeded": True,
                "goalVerified": False,
                "receipt": receipt,
                "sourceRead": result["sourceRead"],
                "message": "镜像尚无动作成功之后的发布观测，不能用旧捕获值证明效果",
            }
    row = result["rows"][0]
    matched = all(
        type(row[item["field"]]) is type(item["equals"]) and row[item["field"]] == item["equals"]
        for item in verification["conditions"]
    )
    return {
        "status": "verified" if matched else "not_met",
        "actionSucceeded": True,
        "goalVerified": matched,
        "receipt": receipt,
        "sourceRead": result["sourceRead"],
        "sources": result["sources"],
        "conditions": verification["conditions"],
        "message": "受控读取满足目标条件" if matched else "动作成功，但受控读取尚未满足目标条件",
    }
