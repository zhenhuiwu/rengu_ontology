"""Owned fixed checks and bounded goal checkpoints; effects stay in the existing services."""

import hashlib
import json
import re
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select, update

from app.common.auth import check_func, resolve_user
from app.common.ontology import require_ontology_id, require_workers_enabled, set_ontology_scope
from app.core.errors import AppError, Conflict, Forbidden, IdempotencyConflict, NotFound
from app.core.schema import _fmt_dt_seconds
from app.db.dialects import get_adapter
from app.db.session import get_sessionmaker
from app.modules.admin.api_keys import security_now as now
from app.modules.admin.models import SysUser
from app.modules.qa import goal_read_window as quota
from app.modules.qa.safe_values import safe_values
from app.modules.qa.task_models import QaTask, QaTaskStep

# 这些常量供旧任务判断使用。通用目标读取额度由运行配置决定。
READ_LIMIT = 10**9
GOAL_READ_LIMIT = 10**9
MODEL_LIMIT = 10**9
TOOL_LIMIT = 10**9
LEASE = timedelta(minutes=3)
DURATION = timedelta(minutes=15)
KINDS = ("source", "target", "relation")
NAMES = {"source": "源对象完整性", "target": "目标对象完整性", "relation": "关系一致性"}
CREDENTIAL = re.compile(
    r"rg_(?:live|test)_[A-Za-z0-9_-]{20,}|sk-(?:proj-)?[A-Za-z0-9_-]{20,}|Bearer\s+[A-Za-z0-9._-]{20,}", re.I
)


def contains_credentials(value):
    return bool(CREDENTIAL.search(json.dumps(value, ensure_ascii=False, default=str)))


def read_limit(row):
    if (getattr(row, "context", None) or {}).get("goalRuntime"):
        return quota.limit_for("read")
    return GOAL_READ_LIMIT if row.task_type == "goal-agent-v1" else READ_LIMIT


def operation_limit(row, kind):
    if (getattr(row, "context", None) or {}).get("goalRuntime"):
        return quota.limit_for(kind)
    return read_limit(row) if kind == "read" else {"model": MODEL_LIMIT, "tool": TOOL_LIMIT}[kind]


def duration_minutes(row):
    return 525600


def action_suggestions_allowed(row):
    context = row.context or {}
    if context.get("qualityGoal") or context.get("officeGoal") or context.get("goalRuntime"):
        return False
    return context.get("actionSuggestions") == "confirm-required" or bool(context.get("allowActions"))


def action_execution_allowed(row):
    return action_suggestions_allowed(row) and not (row.context or {}).get("readOnlyConstraint")


def explicit_read_only(row):
    context = row.context or {}
    if "readOnlyConstraint" in context:
        return context["readOnlyConstraint"] is True
    if context.get("goalRuntime"):
        for entry in reversed(context.get("workbenchConstraints", [])):
            if entry.get("goalRevision", 0) <= row.goal_revision:
                return entry.get("readOnly") is True
    return False


def human(user):
    check_func(user, "qa-workbench", "view")
    if (
        user.is_service_account
        or user.api_key_prefix
        or user.api_scopes is not None
        or user.ontology_role not in ("owner", "editor")
    ):
        raise Forbidden("目标任务需要真实登录和当前工作空间的任务办理权限")


def scoped_key(ontology_id, user_code, key):
    return hashlib.sha256(json.dumps([ontology_id, user_code, key]).encode()).hexdigest()


async def steps(session, task_id):
    rows = list(await session.scalars(select(QaTaskStep).where(QaTaskStep.task_id == task_id)))
    return sorted(rows, key=lambda row: (KINDS.index(row.kind) if row.kind in KINDS else 3, row.id))


async def own(session, user, code, *, lock=False):
    human(user)
    query = select(QaTask).where(QaTask.code == code, QaTask.owner_code == user.id)
    if lock:
        await get_adapter(session).xact_lock(session, f"qa.task.action.{code}")
        query = query.with_for_update().execution_options(populate_existing=True)
    row = await session.scalar(query)
    if row is None:
        raise NotFound("任务不存在或无权查看")
    return row


async def current_contract(session, user, row):
    from app.modules.qa.task_checks import inspection_contract

    session.info["governance_user"] = user
    if (row.context or {}).get("goalRuntime"):
        from app.modules.qa.goal_runtime import contract
        value = await contract(session, user, row)
    elif (row.context or {}).get("officeGoal"):
        from app.modules.office.service import contract

        value = await contract(session, user, row)
    elif row.task_type == "goal-agent-v1":
        from app.modules.qa.task_agent import contract

        value = await contract(session, user, schema_version=(row.contract or {}).get("schemaVersion", 3))
    else:
        value = await inspection_contract(session, user, row.relation_id)
    if row.contract and value["fingerprint"] != row.contract["fingerprint"]:
        raise Conflict(
            "本体发布、权限或来源合同已变化，请创建新任务重新核查", code="QA_TASK_CONTRACT_CHANGED"
        )
    return value


async def public(session, user, row):
    unavailable = None
    if row.contract:
        try:
            await current_contract(session, user, row)
        except AppError as error:
            unavailable = error.message
    is_runtime = bool(row.context.get("goalRuntime"))
    budget = task_budget(row, is_runtime)
    if is_runtime:
        rows = list(reversed(list(await session.scalars(select(QaTaskStep).where(QaTaskStep.task_id == row.id)
            .order_by(QaTaskStep.id.desc()).limit(31)))))
        older_cursor = rows[1].id if len(rows)>30 else None
        rows = rows[-30:]
    else:
        rows,older_cursor = await steps(session, row.id),None
    result = next(
        (step.result for step in rows if step.kind == "relation" and step.state == "completed"), None
    )
    context = row.context or {}
    conversation_id = context.get("conversationId")
    if conversation_id is not None:
        from app.modules.qa.models import QaSession
        from app.modules.qa.repo import task_conversation_link

        if (
            not isinstance(conversation_id, str)
            or len(conversation_id) > 64
            or not await session.scalar(
                select(QaSession.id)
                .join(SysUser, QaSession.owner_id == SysUser.id)
                .where(
                    QaSession.code == conversation_id,
                    SysUser.code == row.owner_code,
                    QaSession.ontology_id == row.ontology_id,
                    task_conversation_link(QaSession.id, row.code),
                )
            )
        ):
            conversation_id = None

    hidden = set()
    if is_runtime:
        from app.modules.qa.goal_runtime import revision_access
        for revision in {step.goal_revision for step in rows} | {m.get("goalRevision") for m in context.get("messages",[])}:
            try:
                await revision_access(session,user,row,revision)
            except AppError:
                hidden.add(revision)

    def hidden_revision(revision):
        if is_runtime:
            return unavailable or revision in hidden
        return unavailable or (
            row.task_type == "goal-agent-v1"
            and revision != row.goal_revision
            and context.get("revisionContracts", {}).get(str(revision))
            != (row.contract or {}).get("fingerprint")
        )

    if row.task_type == "goal-agent-v1":
        result = context.get("conclusion")
    if (is_runtime and not unavailable and isinstance(result, dict)
            and result.get("status") == "goal_verified"
            and result.get("aiExplanation") == "已重新读取实际业务状态，全部固定验收条件满足。"):
        from app.modules.qa.goal_acceptance import success_summary
        result = {**result, "aiExplanation": success_summary(result.get("acceptance") or {},
            context["goalRuntime"].get("acceptanceLabels"))}
    active = next((step for step in rows if step.kind == context.get("activeProposalStep")), None)
    suggested = next((step for step in rows if step.kind == context.get("suggestedActionStep")), None)
    action = next((step for step in rows if step.kind == context.get("activeActionStep")), None)
    action_record = action.result or {} if action else {}
    if action and action_record.get("runId") and unavailable:
        from app.modules.qa import task_actions

        try:
            action_record = await task_actions.query_action(
                session, user, row, action, action_record["proposal"]
            )
        except AppError:
            action_record = {}
    return safe_values(
        {
            "id": row.code,
            "version": row.lock_version,
            "goal": row.goal,
            "relationId": row.relation_id,
            "readMode": row.read_mode,
            "inspectionType": row.task_type,
            "taskType": row.task_type,
            "goalRevision": row.goal_revision,
            "qualityGoal": context.get("qualityGoal") if not unavailable else None,
            "officeGoal": context.get("officeGoal") if not unavailable else None,
            "goalRuntime": ({key: value for key, value in context["goalRuntime"].items()
                             if key != "approvedCollectionMembers"} if is_runtime and not unavailable else None),
            "olderStepsCursor": older_cursor,
            "nextWakeAt": row.next_wake_at.isoformat() if getattr(row,"next_wake_at",None) else None,
            "acceptance": context.get("acceptance") if not unavailable else None,
            "origin": context.get("origin"),
            "conversationId": conversation_id,
            "allowActions": bool(context.get("allowActions")),
            "actionSuggestions": action_suggestions_allowed(row),
            "readOnlyConstraint": explicit_read_only(row),
            "messages": [
                {**message, "text": "当前权限或合同不可核验，原回复已隐藏"}
                if hidden_revision(message.get("goalRevision")) and message.get("role") == "assistant"
                else message
                for message in context.get("messages", [])
            ],
            "revisions": context.get("revisions", []),
            "acceptedMessageIds": list(context.get("commands", {})),
            "pendingAction": (active.result or {}).get("proposal")
            if active and not unavailable and row.state == "waiting_confirmation"
            else None,
            "suggestedAction": (suggested.result or {}).get("proposal")
            if suggested and not hidden_revision(suggested.goal_revision)
            else None,
            "actionRun": (
                {
                    "runId": action_record.get("runId"),
                    "status": action_record.get("status"),
                    "receipt": action_record.get("receipt")
                    or {
                        key: action_record.get(key)
                        for key in (
                            "outcome",
                            "typeVersion",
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
                if action_record.get("runId")
                else None
            ),
            "verificationOutcome": context.get("verificationOutcome") if not unavailable else None,
            "state": row.state,
            "question": {
                "id": row.question_id,
                **(context.get("question") or {"field": "relationId", "text": "请选择要核查的已发布关系"}),
            }
            if row.question_id and not unavailable
            else None,
            "steps": [
                {
                    "id": step.kind,
                    "name": NAMES.get(step.kind, step.operation or step.kind),
                    "operation": step.operation or step.kind,
                    "params": None if hidden_revision(step.goal_revision) else step.params,
                    "goalRevision": step.goal_revision,
                    "state": step.state,
                    "attempts": step.attempts,
                    "result": None if hidden_revision(step.goal_revision) else step.result,
                    "errorCode": step.error_code,
                    "errorMessage": step.error_message,
                }
                for step in rows
            ],
            "conclusion": result
            if (row.state == "completed" or row.task_type == "goal-agent-v1") and not unavailable
            else None,
            "budget": budget,
            "error": {"code": row.error_code, "message": row.error_message} if row.error_code else None,
            "evidenceUnavailable": unavailable,
            "createdAt": _fmt_dt_seconds(row.created_at),
            "updatedAt": _fmt_dt_seconds(row.updated_at),
        }
    )


def task_budget(row, is_runtime):
    stamp = now()
    used = {"read": row.reads_used, "model": row.model_calls_used, "tool": row.tool_calls_used}
    limits = {kind: operation_limit(row, kind) for kind in used}
    window = {kind: quota.usage(row, stamp, kind=kind) for kind in used} if is_runtime else {}
    counts = {kind: window[kind].used if is_runtime else total for kind, total in used.items()}
    result = {"limit": limits["read"], "used": counts["read"], "remaining": max(0, limits["read"] - counts["read"]),
              "expiresAt": _fmt_dt_seconds(row.expires_at) if row.expires_at else None,
              "durationMinutes": duration_minutes(row)}
    for kind in ("model", "tool"):
        result.update({f"{kind}Limit": limits[kind], f"{kind}Used": counts[kind],
                       f"{kind}Remaining": max(0, limits[kind] - counts[kind])})
    if is_runtime:
        retry = row.context["goalRuntime"].get("rateWait") or {}
        result.update(windowSeconds=quota.WINDOW_SECONDS, totalReads=used["read"],
                      modelTotal=used["model"], toolTotal=used["tool"],
                      throttleKind=retry.get("kind"), nextAvailableAt=retry.get("retryAt") or
                      (window["read"].retry_at.isoformat() if window["read"].retry_at else None))
    return result


async def create(
    session,
    user,
    goal,
    relation_id,
    request_key,
    *,
    task_type="relationship-integrity-v1",
    allow_actions=False,
    suggestion_mode=None,
    read_only_constraint=False,
    quality_goal=None,
    origin=None,
    office_goal=None,
    runtime_goal=None,
):
    human(user)
    if suggestion_mode not in (None, "confirm-required"):
        raise AppError("动作建议策略不受支持", code="VALIDATION_FAILED", status_code=422)
    key = scoped_key(require_ontology_id(session), user.id, request_key)
    payload = {
        "goal": goal,
        "relationId": relation_id,
        "readMode": "current",
        "dataPurpose": session.info.get("data_purpose"),
    }
    if task_type == "goal-agent-v1":
        payload.update(taskType=task_type, allowActions=allow_actions)
        if suggestion_mode is not None:
            payload.update(actionSuggestions=suggestion_mode, readOnlyConstraint=read_only_constraint)
    if quality_goal is not None:
        from app.modules.qa import quality_goals

        if task_type != "goal-agent-v1" or allow_actions or suggestion_mode is not None:
            raise AppError("数据质量目标不接受业务动作授权", code="VALIDATION_FAILED", status_code=422)
        payload["qualityGoal"] = quality_goals.specification(quality_goal)
        if origin:
            payload["origin"] = origin
    if office_goal is not None:
        from app.modules.office import schemas as office_schemas
        from app.modules.office import service as office_service

        if quality_goal is not None or task_type != "goal-agent-v1" or allow_actions or suggestion_mode:
            raise Forbidden("办公任务不能启用通用动作执行")
        office_body = office_schemas.GoalIn.model_validate({**office_goal, "goal": goal})
        payload["officeGoal"] = office_body.model_dump(mode="json", by_alias=True, exclude={"goal"})
        await office_service.authorize(session, user, write=office_body.mode == "auto")
    if runtime_goal is not None:
        from app.modules.qa.goal_contracts import GoalInput
        if task_type != "goal-agent-v1" or office_goal is not None or quality_goal is not None or allow_actions or suggestion_mode:
            raise Forbidden("新版目标不能混用旧执行合同")
        runtime_value = {**runtime_goal, "goal": goal}
        if read_only_constraint:
            runtime_value["mode"] = "plan"
        payload["goalRuntime"] = GoalInput.model_validate(runtime_value).model_dump(mode="json",by_alias=True,exclude={"goal"})
        if read_only_constraint:
            payload["readOnlyConstraint"] = True
    await get_adapter(session).xact_lock(session, f"qa.task.create.{key}")
    old = await session.scalar(select(QaTask).where(QaTask.request_key == key, QaTask.owner_code == user.id))
    if old is not None:
        if old.request_payload != payload:
            raise IdempotencyConflict("原任务创建键对应的目标或关系不同")
        return old, False
    await require_workers_enabled(session)
    if quality_goal is not None:
        await quality_goals.validate_scope(session, user, payload["qualityGoal"])
    if office_goal is not None:
        office_observed = await office_service.scope(session, user, payload["officeGoal"])
    if runtime_goal is not None:
        from app.modules.qa import goal_runtime
        prepared_goal = await goal_runtime.prepare(session,user,{**payload["goalRuntime"],"goal":goal})
    owner_id = await session.scalar(select(SysUser.id).where(SysUser.code == user.id))
    row = QaTask(
        code=f"QT-{uuid4().hex}",
        owner_id=owner_id,
        owner_code=user.id,
        tenant_id=user.tenant_id,
        goal=goal,
        relation_id=relation_id,
        task_type=task_type,
        goal_revision=1,
        context={
            "allowActions": allow_actions,
            "messages": [],
            "noProgress": 0,
            "revisions": [{"revision": 1, "goal": goal, "at": _fmt_dt_seconds(now())}],
        }
        if task_type == "goal-agent-v1"
        else {},
        request_key=key,
        request_payload=payload,
        data_purpose=session.info.get("data_purpose"),
        state="queued" if relation_id or task_type == "goal-agent-v1" else "waiting_input",
        question_id=None if relation_id or task_type == "goal-agent-v1" else uuid4().hex,
        reads_used=0,
        created_by=user.id,
    )
    if relation_id or task_type == "goal-agent-v1":
        if runtime_goal is not None:
            row.context = {**row.context,"goalRuntime":prepared_goal,"origin":origin,
                           "readOnlyConstraint": bool(read_only_constraint)}
        if office_goal is not None:
            row.context = {**row.context, "officeGoal": {
                **payload["officeGoal"], "stage": "planning", "authorization": office_body.mode,
                "targets": {key: ticket["id"] if ticket else None for key, ticket in office_observed["tickets"].items()},
                "answers": [], "replans": 0,
            }}
        if quality_goal is not None:
            row.context = {**row.context, "qualityGoal": payload["qualityGoal"], "origin": origin}
        if task_type == "goal-agent-v1" and suggestion_mode is not None:
            row.context.update(actionSuggestions=suggestion_mode, readOnlyConstraint=read_only_constraint)
        row.contract = await current_contract(session, user, row)
        if task_type == "goal-agent-v1":
            row.context = {**row.context, "revisionContracts": {"1": row.contract["fingerprint"]}}
    session.add(row)
    await session.flush()
    if task_type == "goal-agent-v1":
        if runtime_goal is not None:
            if prepared_goal.get("worldVersion") and prepared_goal.get("acceptance"):
                await add_agent_step(session,row,"goal_observe",{"bootstrap":True})
            else:
                await add_agent_step(session,row,"goal_plan")
        elif quality_goal is not None:
            await quality_goals.enqueue_next(session, row, [])
        elif office_goal is not None:
            await add_agent_step(session, row, "office_plan")
        else:
            await add_agent_step(session, row, "plan")
    else:
        session.add_all(
            QaTaskStep(task_id=row.id, kind=kind, state="pending", attempts=0, created_by=user.id)
            for kind in KINDS
        )
    await session.flush()
    return row, True


def version(row, expected):
    if row.lock_version != expected:
        raise Conflict("任务已有更新，请读取最新状态后再操作", code="VERSION_CONFLICT")


def clear_lease(row):
    row.lease_token, row.lease_until = None, None


async def stop(session, row, state, code, message):
    if (row.context or {}).get("goalRuntime"):
        from app.modules.qa.goal_runtime import pause_deadline
        context=deepcopy(row.context)
        pause_deadline(row,context["goalRuntime"])
        row.context=context
    row.state, row.error_code, row.error_message = state, code, message
    clear_lease(row)
    running = await session.scalars(
        select(QaTaskStep).where(QaTaskStep.task_id == row.id, QaTaskStep.state == "running")
    )
    for step in running:
        step.state, step.error_code, step.error_message = state, code, message
        step.finished_at = now()


def budget_error(row):
    if runtime := (row.context or {}).get("goalRuntime"):
        from datetime import datetime
        if now() >= datetime.fromisoformat(runtime["deadline"]):
            return "目标截止时间已到，原步骤与回执保留，恢复不会延长期限"
    if row.task_type != "goal-agent-v1" and row.reads_used >= READ_LIMIT:
        return "已用完8次逻辑对象读取预算，原进度已保留，不能通过恢复重置预算"
    if row.expires_at and now() >= row.expires_at:
        return f"任务已超过首次领取起{duration_minutes(row)}分钟的期限，等待和重启不会延长期限"
    return None


async def input_relation(session, user, row, expected, question_id, relation_id):
    version(row, expected)
    await require_workers_enabled(session)
    if row.state != "waiting_input" or row.question_id != question_id:
        raise Conflict("待补充问题已变化，请同步原任务", code="QA_TASK_QUESTION_CHANGED")
    from app.modules.qa.task_checks import inspection_contract

    row.contract = await inspection_contract(session, user, relation_id)
    row.relation_id, row.question_id, row.state = relation_id, None, "queued"
    await session.flush()
    return row


async def resume(session, user, row, expected):
    version(row, expected)
    await require_workers_enabled(session)
    if (row.context or {}).get("goalRuntime"):
        from app.modules.qa.goal_runtime import resume
        return await resume(session,user,row)
    if row.state in ("queued", "running"):
        return row
    if row.state not in ("blocked", "failed", "paused") or budget_error(row):
        raise Conflict(budget_error(row) or "当前任务不能继续", code="QA_TASK_RESUME_BLOCKED")
    await current_contract(session, user, row)
    restored = (row.context or {}).get("pauseReturnState", "queued") if row.state == "paused" else "queued"
    row.state, row.error_code, row.error_message = restored, None, None
    office = (row.context or {}).get("officeGoal")
    if office and restored == "waiting_input" and office.get("stage") == "waiting_feedback":
        from app.modules.office.agent import advance

        config = deepcopy(office)
        row.expires_at = now() + timedelta(seconds=config.get("remainingSeconds", 1800))
        await advance(session, user, row, config)
        row.context = {**row.context, "officeGoal": config}
    clear_lease(row)
    await session.flush()
    return row


async def cancel(session, row, expected):
    if row.state == "cancelled":
        return row
    version(row, expected)
    if (row.context or {}).get("goalRuntime"):
        from app.modules.qa.goal_runtime import cancel
        return await cancel(session,await actor(session,row),row)
    if row.state == "completed":
        raise Conflict("已完成任务不能取消", code="QA_TASK_COMPLETED")
    await stop(
        session, row, "cancelled", "QA_TASK_CANCELLED", "已停止后续读取；已提交证据保留，迟到结果不会写入"
    )
    await session.flush()
    return row


@asynccontextmanager
async def sessions(ontology_id, *, worker=False):
    async with get_sessionmaker()() as session:
        if worker:
            session.info["workspace_worker"] = True
        await set_ontology_scope(session, ontology_id, load_data_bindings=False)
        yield session
        await session.commit()


async def actor(session, row):
    user = await resolve_user(session, row.owner_code, row.tenant_id)
    human(user)
    session.info["data_purpose"] = row.data_purpose
    session.info["governance_user"] = user
    return user


def read_only_claimable(row, step):
    context = row.context or {}
    new_suggestions = context.get("actionSuggestions") == "confirm-required"
    if (
        (context.get("allowActions") and not new_suggestions)
        or context.get("activeActionStep")
        or context.get("activeAction")
    ):
        return False
    allowed = {
        "relationship-integrity-v1": KINDS,
        "goal-agent-v1": ("plan", "read_objects", "inspect_relation", "search_resources", "read_definition", "quality_report"),
    }
    if new_suggestions and action_suggestions_allowed(row):
        allowed["goal-agent-v1"] += ("propose_action",)
    return step is not None and (step.operation or step.kind) in allowed.get(row.task_type, ())


async def claim(code, ontology_id, *, read_only=False):
    async with sessions(ontology_id, worker=True) as session:
        row = await session.scalar(
            select(QaTask)
            .where(QaTask.code == code)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        if row is not None and (row.context or {}).get("goalRuntime"):
            if read_only:
                return None
            config = row.context["goalRuntime"]
            if row.state == "waiting_action" and config.get("phase") == "waiting_time_window" and config.get("wakeNotBefore"):
                window_start = datetime.fromisoformat(config["wakeNotBefore"])
                deadline = datetime.fromisoformat(config["deadline"]) if config.get("deadline") else None
                if deadline and deadline <= now():
                    row.state, row.expires_at, row.next_wake_at = "queued", deadline, None
                elif window_start > now():
                    row.next_wake_at = min(window_start, deadline) if deadline else window_start
                    return None
            if row.state == "waiting_action" and row.next_wake_at and row.next_wake_at <= now():
                from app.modules.qa.goal_runtime import restore_deadline

                if config.get("rateWait"):
                    context = deepcopy(row.context)
                    config = context["goalRuntime"]
                    waiting = config["rateWait"]
                    stamp = now()
                    deadline = datetime.fromisoformat(config["deadline"])
                    if stamp < deadline:
                        try:
                            quota.check(row, stamp, kind=waiting["kind"], needed=waiting.get("needed", 1))
                        except quota.GoalWindowFull as error:
                            row.next_wake_at = min(error.retry_at, deadline)
                            waiting["retryAt"] = error.retry_at.isoformat()
                            row.context = context
                            return None
                        except AppError as error:
                            config["phase"] = waiting["phase"]
                            config.pop("rateWait")
                            row.context = context
                            await stop(session, row, "blocked", error.code, error.message)
                            return None
                    config["phase"] = waiting["phase"]
                    config.pop("rateWait")
                    row.context = context
                restore_deadline(row, config)
                row.state = "queued"
        if row is None or row.state not in ("queued", "running"):
            return None
        if row.state == "running" and row.lease_until and row.lease_until > now():
            return None
        records = await steps(session, row.id) if read_only else None
        if read_only and not read_only_claimable(
            row,
            next(
                (
                    step
                    for step in records
                    if step.goal_revision == row.goal_revision
                    and step.state not in ("completed", "cancelled")
                ),
                None,
            ),
        ):
            return None
        if message := budget_error(row):
            await stop(session, row, "budget_exhausted", "QA_TASK_BUDGET_EXHAUSTED", message)
            return None
        try:
            user = await actor(session, row)
            await current_contract(session, user, row)
        except AppError as error:
            await stop(session, row, "blocked", error.code, error.message)
            return None
        if records is None:
            if (row.context or {}).get("goalRuntime"):
                records = list(await session.scalars(select(QaTaskStep).where(QaTaskStep.task_id==row.id,
                    QaTaskStep.goal_revision==row.goal_revision,QaTaskStep.state.not_in(("completed","cancelled")))
                    .order_by(QaTaskStep.id).limit(1)))
            else:
                records = await steps(session, row.id)
        step = next(
            (
                step
                for step in records
                if step.goal_revision == row.goal_revision and step.state not in ("completed", "cancelled")
            ),
            None,
        )
        if step is None:
            needs_report = any((row.context or {}).get(key) for key in ("qualityGoal", "officeGoal", "goalRuntime"))
            if needs_report and not (row.context or {}).get("conclusion"):
                await stop(session, row, "blocked", "QA_TASK_GOAL_UNVERIFIED", "验收报告尚未形成，不能标记完成")
                return None
            row.state = "completed"
            clear_lease(row)
            return None
        if row.task_type == "goal-agent-v1" and not (row.context or {}).get("goalRuntime"):
            used, maximum = (
                (row.model_calls_used, operation_limit(row,"model"))
                if step.operation in ("plan", "quality_report", "office_plan", "goal_plan")
                else (row.tool_calls_used, operation_limit(row,"tool"))
            )
            if used >= maximum and step.operation not in ("goal_wait","goal_verify","goal_observe"):
                await stop(
                    session,
                    row,
                    "budget_exhausted",
                    "QA_TASK_BUDGET_EXHAUSTED",
                    "任务累计模型或工具预算已用尽",
                )
                return None
        stamp = now()
        if row.started_at is None:
            row.started_at, row.expires_at = stamp, stamp + timedelta(minutes=duration_minutes(row))
        if runtime := (row.context or {}).get("goalRuntime"):
            deadline = datetime.fromisoformat(runtime["deadline"])
            row.expires_at = min(row.expires_at, deadline) if row.expires_at else deadline
        row.state, row.lease_token, row.lease_until = "running", uuid4().hex, stamp + LEASE
        row.error_code, row.error_message = None, None
        step.state, step.attempts, step.started_at = "running", step.attempts + 1, stamp
        if row.task_type == "goal-agent-v1" and step.operation == "plan":
            pending = (row.context or {}).get("pendingFollowupId")
            step.params = {"mode": "followup" if pending else "goal", "messageId": pending}
        step.finished_at = None
        step.error_code, step.error_message = None, None
        await session.flush()
        return {
            "id": row.code,
            "token": row.lease_token,
            "step": step.kind,
            "contract": row.contract,
            "owner": row.owner_code,
            "tenant": row.tenant_id,
            "purpose": row.data_purpose,
            "expiresAt": row.expires_at,
            "taskType": row.task_type,
            "qualityGoal": bool((row.context or {}).get("qualityGoal")),
            "officeGoal": bool((row.context or {}).get("officeGoal")),
            "goalRuntime": bool((row.context or {}).get("goalRuntime")),
            "thinkingEnabled": (row.context or {}).get("thinkingEnabled"),
            "durationMinutes": duration_minutes(row),
            "operation": step.operation or step.kind,
            "params": step.params,
            "result": step.result,
            "goalRevision": row.goal_revision,
        }


def leased(row, token):
    return (
        row is not None
        and row.state == "running"
        and row.lease_token == token
        and row.lease_until is not None
        and row.lease_until > now()
    )


async def renew_quality_lease(code, ontology_id, token):
    """Renew the isolated quality/office executor lease, never its deadline or dispatch budgets."""
    async with sessions(ontology_id, worker=True) as session:
        row = await session.scalar(select(QaTask).where(QaTask.code == code))
        if row is None or not any((row.context or {}).get(key) for key in ("qualityGoal", "officeGoal", "goalRuntime")) or not leased(row, token):
            return False
        user = await actor(session, row)
        await current_contract(session, user, row)
        stamp = now()
        result = await session.execute(
            update(QaTask).where(
                QaTask.id == row.id, QaTask.lease_token == token, QaTask.state == "running",
                QaTask.lease_until > stamp, QaTask.expires_at > stamp,
            ).values(lease_until=func.least(QaTask.expires_at, stamp + LEASE), updated_at=QaTask.updated_at)
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1


async def reserve_read(code, ontology_id, token):
    return await reserve_operation(code, ontology_id, token, "read")


async def reserve_operation(code, ontology_id, token, kind):
    field = {
        "read": "reads_used",
        "model": "model_calls_used",
        "tool": "tool_calls_used",
    }[kind]
    async with sessions(ontology_id, worker=True) as session:
        row = await session.scalar(select(QaTask).where(QaTask.code == code).with_for_update())
        if not leased(row, token):
            raise Conflict("原任务领取已失效，停止读取", code="QA_TASK_LEASE_LOST")
        windowed = bool((row.context or {}).get("goalRuntime"))
        if row.task_type == "goal-agent-v1":
            try:
                user = await actor(session, row)
                await current_contract(session, user, row)
            except AppError as error:
                await stop(session, row, "blocked", error.code, error.message)
                await session.commit()
                raise
        message = budget_error(row)
        maximum = operation_limit(row, kind)
        if not windowed and getattr(row, field) >= maximum:
            message = (f"任务已用完 {maximum} 次读取额度，原进度和回执已保留" if kind == "read" else
                       f"任务累计{maximum}次{kind}派发预算已用尽；恢复不会重置预算")
        if message:
            await stop(session, row, "budget_exhausted", "QA_TASK_BUDGET_EXHAUSTED", message)
            await session.commit()
            raise Conflict(message, code="QA_TASK_BUDGET_EXHAUSTED")
        if windowed:
            quota.reserve(row, now(), kind=kind)
        else:
            setattr(row, field, getattr(row, field) + 1)


def defer_goal_operation(row, step, error):
    from app.modules.qa.goal_runtime import wait

    context = deepcopy(row.context)
    config = context["goalRuntime"]
    previous_phase = (config.get("rateWait") or {}).get("phase", config.get("phase", "planning"))
    config["rateWait"] = {"phase": previous_phase, "kind": error.kind, "needed": error.needed,
                          "retryAt": error.retry_at.isoformat()}
    wake = min(error.retry_at, datetime.fromisoformat(config["deadline"]))
    wait(row, config, "read_rate_limited", seconds=max(0, (wake - now()).total_seconds()))
    row.next_wake_at = wake
    row.context = context
    row.error_code, row.error_message = None, None
    step.state, step.error_code, step.error_message = "pending", None, None
    step.attempts = max(0, step.attempts - 1)
    step.finished_at = None
    clear_lease(row)


async def finish(code, ontology_id, work, result=None, error=None):
    async with sessions(ontology_id) as session:
        row = await session.scalar(select(QaTask).where(QaTask.code == code).with_for_update())
        if row is None or row.state != "running" or row.lease_token != work["token"]:
            return False
        if row.expires_at and now() >= row.expires_at:
            await stop(
                session,
                row,
                "budget_exhausted",
                "QA_TASK_BUDGET_EXHAUSTED",
                f"任务已超过{duration_minutes(row)}分钟期限，未发布迟到结果",
            )
            return False
        if not leased(row, work["token"]):
            return False
        step = await session.scalar(
            select(QaTaskStep).where(QaTaskStep.task_id == row.id, QaTaskStep.kind == work["step"])
        )
        if isinstance(error, quota.GoalWindowFull) and (row.context or {}).get("goalRuntime"):
            defer_goal_operation(row, step, error)
            await session.flush()
            return True
        if error is None:
            try:
                user = await actor(session, row)
                await current_contract(session, user, row)
                if contains_credentials(result):
                    raise AppError(
                        "工具结果包含凭据形态，未持久化或发送给模型",
                        code="QA_TASK_SENSITIVE_RESULT",
                        status_code=403,
                    )
                json.dumps(result, allow_nan=False)
            except AppError as problem:
                error = problem
            except (TypeError, ValueError):
                error = AppError(
                    "工具返回了不可保存的JSON结果，已停止并保留原预算与检查点",
                    code="QA_TASK_RESULT_INVALID",
                    status_code=500,
                )
        if error is not None:
            if (row.context or {}).get("goalRuntime"):
                from app.modules.qa.goal_runtime import recover_error
                if await recover_error(session,row,step,error):
                    await session.flush()
                    return True
            if (row.context or {}).get("officeGoal"):
                from app.modules.office.agent import replan_after_conflict

                if await replan_after_conflict(session, row, step, error):
                    await session.flush()
                    return True
            blocked = error.code not in ("QA_TASK_READ_FAILED", "QA_TASK_RESULT_INVALID") and (
                error.code.startswith("QA_TASK_") or error.status_code in (401, 403, 409)
            )
            state = (
                "budget_exhausted"
                if error.code == "QA_TASK_ROW_LIMIT"
                else "blocked"
                if blocked
                else "failed"
            )
            await stop(session, row, state, error.code, error.message)
        else:
            step.state, step.result, step.finished_at = "completed", result, now()
            if row.task_type == "goal-agent-v1":
                try:
                    await commit_agent_step(session, row, step, result)
                except AppError as problem:
                    if (row.context or {}).get("goalRuntime"):
                        from app.modules.qa.goal_runtime import recover_error
                        if await recover_error(session,row,step,problem):
                            await session.flush()
                            return True
                        step.state,step.error_code,step.error_message = "blocked",problem.code,problem.message
                    else:
                        step.state, step.result = "running", None
                    await stop(session, row, "budget_exhausted" if problem.code == "QA_TASK_BUDGET_EXHAUSTED" else "blocked", problem.code, problem.message)
            else:
                row.state = "completed" if work["step"] == "relation" else "queued"
            clear_lease(row)
        await session.flush()
        return True


async def add_agent_step(session, row, operation, params=None):
    count = await session.scalar(select(func.count()).select_from(QaTaskStep).where(QaTaskStep.task_id == row.id))
    step = QaTaskStep(
        task_id=row.id,
        kind=f"r{row.goal_revision}s{count + 1:03}",
        operation=operation,
        params=params or {},
        goal_revision=row.goal_revision,
        state="pending",
        attempts=0,
        created_by=row.owner_code,
    )
    session.add(step)
    await session.flush()
    return step


def assistant_message(context, text, revision, *, reply_to=None):
    messages = context.get("messages", [])
    context["messages"] = [
        *messages,
        {
            "id": "A-" + uuid4().hex,
            "role": "assistant",
            "mode": "reply",
            "text": text,
            "at": _fmt_dt_seconds(now()),
            "goalRevision": revision,
            "replyTo": reply_to,
        },
    ][-40:]


def complete_suggestion_report(row, context, records, step):
    from app.modules.qa import task_agent

    proposal = (step.result or {}).get("proposal") or {}
    decision = {
        "kind": "finish",
        "summary": "已形成建议，未执行：" + proposal["executionBlockedReason"],
        "outcome": "report_ready",
        "evidenceStepIds": list(dict.fromkeys([*proposal.get("evidenceStepIds", []), step.kind])),
    }
    context.pop("activeProposalStep", None)
    row.context = context
    read_refs = [
        item.kind
        for item in records
        if item.kind in proposal.get("evidenceStepIds", [])
        and item.operation in ("read_objects", "inspect_relation")
    ]
    task_agent.validate({**decision, "evidenceStepIds": read_refs}, row, records)
    context["suggestedActionStep"] = step.kind
    context["conclusion"] = evidence_report(row, records, decision)
    assistant_message(context, decision["summary"], row.goal_revision)
    row.state = "completed"


def evidence_report(row, records, decision):
    selected = [item for item in records if item.kind in decision["evidenceStepIds"]]
    return {
        "status": decision["outcome"],
        "goalRevision": row.goal_revision,
        "summary": {"evidenceCount": len(selected), "status": decision["outcome"]},
        "facts": [
            {
                "stepId": item.kind,
                "operation": item.operation,
                "summary": (item.result or {}).get("summary"),
                "result": item.result,
                "sourceRead": (item.result or {}).get("sourceRead"),
                "warnings": (item.result or {}).get("warnings", []),
            }
            for item in selected
        ],
        "aiExplanation": decision["summary"],
        "evidenceStepIds": decision["evidenceStepIds"],
    }


async def commit_agent_step(session, row, step, result):
    from app.modules.qa import task_agent

    if (row.context or {}).get("goalRuntime"):
        from app.modules.qa.goal_runtime import commit
        await commit(session,row,step,result)
        return
    if (row.context or {}).get("officeGoal"):
        from app.modules.office.agent import commit

        await commit(session, row, step, result)
        return

    records = await steps(session, row.id)
    if (row.context or {}).get("qualityGoal") and step.operation != "plan":
        from app.modules.qa import quality_goals

        await quality_goals.commit(session, row, step, records)
        return
    context = deepcopy(row.context or {})
    row.state = "queued"
    if step.operation == "plan":
        decision = result
        task_agent.validate(decision, row, records, followup=(step.params or {}).get("mode") == "followup")
        kind = decision["kind"]
        if kind == "clarify":
            row.question_id = uuid4().hex
            labels = {
                item["id"]: item.get("name") or item.get("displayName") or item["id"]
                for section in ("objects", "relations", "actions")
                for item in (row.contract or {}).get(section, [])
            }
            context["question"] = {
                "field": "text",
                "text": decision["question"],
                "options": [{"id": code, "label": labels.get(code, code)} for code in decision["options"]],
            }
            row.state = "waiting_input"
            assistant_message(context, decision["question"], row.goal_revision)
        elif kind == "respond":
            message_id = (step.params or {}).get("messageId")
            assistant_message(context, decision["text"], row.goal_revision, reply_to=message_id)
            if message_id and context.get("pendingFollowupId") == message_id:
                context.pop("pendingFollowupId", None)
                row.state = context.pop("replyReturnState", "queued")
            else:
                context["noProgress"] = context.get("noProgress", 0) + 1
        elif kind == "finish":
            context["conclusion"] = evidence_report(row, records, decision)
            assistant_message(context, decision["summary"], row.goal_revision)
            row.state = "completed"
        else:
            signature = task_agent.signature(decision)
            old = next(
                (
                    item
                    for item in records
                    if item.operation == kind
                    and item.state == "completed"
                    and item.goal_revision == row.goal_revision
                    and task_agent.signature(item.params or {}) == signature
                ),
                None,
            )
            if old is not None and kind not in ("verify_goal",):
                context["noProgress"] = context.get("noProgress", 0) + 1
                assistant_message(
                    context, "相同读取已完成，保留原证据；正在核对是否还缺信息", row.goal_revision
                )
            else:
                context["noProgress"] = 0
                await add_agent_step(session, row, kind, decision)
                assistant_message(
                    context,
                    decision.get("purpose") or decision.get("reason") or "正在核对下一步",
                    row.goal_revision,
                )
                row.context = context
                return
    elif step.operation == "propose_action":
        if (result.get("proposal") or {}).get("executionBlockedReason"):
            complete_suggestion_report(row, context, records, step)
        else:
            context["activeProposalStep"] = step.kind
            row.state = "waiting_confirmation"
            assistant_message(
                context, "已形成动作建议，尚未执行；请核对目标、参数、依据和效果条件后确认", row.goal_revision
            )
    elif step.operation in ("execute_action", "query_action"):
        context["activeActionStep"] = context.get("activeActionStep") or step.kind
        if step.operation == "query_action":
            original = next((item for item in records if item.kind == context["activeActionStep"]), None)
            if original:
                original.result = {**(original.result or {}), **result}
        status = result.get("status")
        if result.get("outcome") == "unknown":
            row.state = "unknown"
            row.error_code, row.error_message = (
                "QA_TASK_ACTION_UNKNOWN",
                "原动作结果未知，请查原回执并人工对账，不换键重发",
            )
        elif result.get("outcome") == "succeeded":
            row.state = "queued"
        elif status in ("失败", "已撤回") or result.get("outcome") in ("not_executed", "failed"):
            row.state = "blocked"
            row.error_code, row.error_message = (
                "QA_TASK_ACTION_FAILED",
                "原动作未成功，保留原回执；未核验目标达成",
            )
        else:
            row.state = "waiting_action"
        if context.pop("queryReturnState", None) == "paused":
            row.state = "paused"
    elif step.operation == "verify_goal":
        original = next((item for item in records if item.kind == context.get("activeActionStep")), None)
        context["verificationOutcome"] = {
            **result,
            "actionStepId": context.get("activeActionStep"),
            "goalRevision": row.goal_revision,
            "runId": (original.result or {}).get("runId") if original else None,
        }
    if context.get("noProgress", 0) >= 2:
        row.context = context
        await stop(session, row, "blocked", "QA_TASK_NO_PROGRESS", "连续两次没有新增证据，已停止；请补充条件")
        return
    if row.state == "queued":
        await add_agent_step(session, row, "plan")
    elif row.state == "completed" and context.get("pendingFollowupId"):
        context["replyReturnState"] = "completed"
        row.state = "queued"
        await add_agent_step(session, row, "plan")
    row.context = context


def command_replayed(row, command_id, payload):
    commands = (row.context or {}).get("commands", {})
    if command_id not in commands:
        return False
    if commands[command_id] != payload:
        raise IdempotencyConflict("相同消息编号的内容不同，不能替换已接受的信息")
    return True


async def tighten_read_only(session, row, context):
    """Withdraw unsent intent, retaining any original run and its recovery responsibility."""
    context["readOnlyConstraint"] = True
    if context.get("goalRuntime"):
        from app.modules.qa.goal_runtime import pause_deadline
        config = deepcopy(context["goalRuntime"])
        config["mode"] = "plan"
        pause_deadline(row,config)
        context["goalRuntime"] = config
        await stop(session,row,"paused","GOAL_PLAN_WRITE_BLOCKED","已暂停后续操作，原运行仍需核对；重新规划后审阅方案")
        return
    context.pop("activeProposalStep", None)
    records = await steps(session, row.id)
    active = next((step for step in records if step.kind == context.get("activeActionStep")), None)
    if active and (active.result or {}).get("runId"):
        if row.state in ("completed", "cancelled", "budget_exhausted"):
            return
        context.setdefault("pauseReturnState", row.state if row.state != "running" else "queued")
        await stop(session, row, "paused", "QA_TASK_READ_ONLY", "已停止新操作；原运行保留，请继续核对原回执")
        return
    context.pop("activeActionStep", None)
    for step in records:
        if step.goal_revision != row.goal_revision or step.state in ("completed", "cancelled"):
            continue
        if step.state == "running" or step.operation in (
            "propose_action",
            "execute_action",
            "query_action",
            "verify_goal",
        ):
            step.state, step.finished_at = "cancelled", now()
            step.error_code, step.error_message = "QA_TASK_READ_ONLY", "用户已要求只读，旧操作意图已停止"
    if row.state in ("running", "waiting_confirmation"):
        row.state = "queued"
        clear_lease(row)
    if row.state == "paused":
        context["pauseReturnState"] = "queued"
    if row.state == "queued" and not any(
        step.goal_revision == row.goal_revision and step.state not in ("completed", "cancelled")
        for step in records
    ):
        await add_agent_step(session, row, "plan")


async def message(
    session,
    user,
    row,
    expected,
    command_id,
    text,
    mode="followup",
    question_id=None,
    *,
    read_only_constraint=None,
):
    if (row.context or {}).get("officeGoal"):
        raise Conflict("请在办公维修页补充信息或调整方案", code="OFFICE_USE_APPLICATION")
    if row.task_type != "goal-agent-v1":
        raise Conflict("固定核查仅支持原关系补充；目标对话需使用AI目标任务", code="QA_TASK_TYPE")
    payload = {"kind": "message", "mode": mode, "text": text, "questionId": question_id}
    if read_only_constraint is not None:
        if read_only_constraint is not True:
            raise Conflict("普通补充不能解除只读约束，请明确修订目标", code="QA_TASK_READ_ONLY")
        payload["readOnlyConstraint"] = True
    if command_replayed(row, command_id, payload):
        return row
    version(row, expected)
    if row.context.get("goalRuntime"):
        from app.modules.qa import goal_runtime
        await current_contract(session,user,row)
        if read_only_constraint:
            context = deepcopy(row.context)
            await tighten_read_only(session,row,context)
            row.context = context
        config = deepcopy(row.context["goalRuntime"])
        if config.get("phase") == "clarifying" and row.state == "waiting_input":
            await goal_runtime.answer(session,user,row,text,expected)
        else:
            if len(config.get("answers",[]))>=20:
                raise Conflict("补充信息较多，请调整目标合并关键条件",code="GOAL_INPUT_LIMIT")
            config["answers"] = [*config.get("answers",[]),text]
            config["eventRevision"] = config.get("eventRevision",0)+1
            row.context = {**row.context,"goalRuntime":config}
        row.context = {**row.context,"commands":{**row.context.get("commands",{}),command_id:payload},
            "messages":[*row.context.get("messages",[]),{"id":command_id,"role":"user","mode":mode,"text":text,
                "at":_fmt_dt_seconds(now()),"goalRevision":row.goal_revision}]}
        await session.flush()
        return row
    context = deepcopy(row.context or {})
    if read_only_constraint:
        await tighten_read_only(session, row, context)
    if mode == "supplement":
        await require_workers_enabled(session)
        if row.state != "waiting_input" or question_id != row.question_id:
            raise Conflict("待补充问题已变化，请同步原任务", code="QA_TASK_QUESTION_CHANGED")
        await current_contract(session, user, row)
        row.question_id = None
        context.pop("question", None)
        row.state = "queued"
        await add_agent_step(session, row, "plan")
    else:
        if context.get("pendingFollowupId") and not read_only_constraint:
            raise Conflict("已有追问正在处理，请等待原回复", code="QA_TASK_MESSAGE_PENDING")
        context["pendingFollowupId"] = command_id
        context["replyReturnState"] = (
            context.get("pauseReturnState", "queued")
            if row.state == "paused"
            else row.state
            if row.state not in ("queued", "running")
            else "queued"
        )
        if row.state not in ("paused", "waiting_action", "unknown", "running", "queued"):
            await require_workers_enabled(session)
            if budget_error(row) or row.model_calls_used >= MODEL_LIMIT:
                raise Conflict("任务累计预算或期限已耗尽，不能派发追问", code="QA_TASK_RESUME_BLOCKED")
            row.state = "queued"
            await add_agent_step(session, row, "plan")
    context["messages"] = [
        *context.get("messages", []),
        {
            "id": command_id,
            "role": "user",
            "mode": mode,
            "text": text,
            "at": _fmt_dt_seconds(now()),
            "goalRevision": row.goal_revision,
        },
    ][-40:]
    context["commands"] = {**context.get("commands", {}), command_id: payload}
    row.context = context
    await session.flush()
    return row


async def revise(
    session,
    user,
    row,
    expected,
    command_id,
    goal,
    allow_actions=False,
    *,
    suggestion_mode=None,
    read_only_constraint=None,
    approval_required=False,
    goal_mode=None,
):
    if (row.context or {}).get("qualityGoal") or (row.context or {}).get("officeGoal"):
        raise Conflict("数据质量目标的验收范围已固定；调整范围请新建核查，原证据继续保留", code="QA_TASK_SCOPE_FIXED")
    payload = {"kind": "revise", "goal": goal, "allowActions": allow_actions}
    if suggestion_mode not in (None, "confirm-required"):
        raise AppError("动作建议策略不受支持", code="VALIDATION_FAILED", status_code=422)
    if goal_mode not in (None, "plan", "auto"):
        raise AppError("目标执行模式不受支持", code="VALIDATION_FAILED", status_code=422)
    if suggestion_mode is not None:
        payload.update(actionSuggestions=suggestion_mode, readOnlyConstraint=bool(read_only_constraint))
    if approval_required:
        payload["approvalRequired"] = True
    if goal_mode is not None:
        payload["goalMode"] = goal_mode
    if command_replayed(row, command_id, payload):
        return row
    version(row, expected)
    if row.context.get("goalRuntime"):
        from app.modules.qa import goal_runtime
        config = row.context["goalRuntime"]
        current_read_only = explicit_read_only(row) if read_only_constraint is None else bool(read_only_constraint)
        revision_mode = goal_mode
        if revision_mode is None:
            revision_mode = "plan" if config.get("authorization") == "approved_plan" else config["mode"]
        if current_read_only or approval_required:
            revision_mode = "plan"
        await goal_runtime.revise(session,user,row,{"goal":goal,"mode":revision_mode,
            "deliverable":config.get("deliverable","business"),"keepScope":True,"acceptance":None},expected)
        row.context={**row.context,"readOnlyConstraint":current_read_only,
                     "commands":{**row.context.get("commands",{}),command_id:payload}}
        await session.flush()
        return row
    if row.task_type != "goal-agent-v1" or row.state in ("waiting_action", "unknown"):
        raise Conflict("原任务类型或在途动作不允许替换目标，请先核对原回执", code="QA_TASK_ACTION_UNSETTLED")
    active = next(
        (
            step
            for step in await steps(session, row.id)
            if step.kind == (row.context or {}).get("activeActionStep")
        ),
        None,
    )
    if (
        active
        and (active.result or {}).get("runId")
        and (active.result or {}).get("outcome") not in ("succeeded", "failed")
    ):
        raise Conflict("原动作仍待核对，不能通过暂停后修订丢弃原回执", code="QA_TASK_ACTION_UNSETTLED")
    if budget_error(row) or row.model_calls_used >= MODEL_LIMIT:
        raise Conflict("任务累计预算或期限已耗尽，修订不会重置预算", code="QA_TASK_RESUME_BLOCKED")
    if row.state != "paused":
        await require_workers_enabled(session)
    context = deepcopy(row.context or {})
    paused = row.state == "paused"
    await stop(session, row, "paused", "QA_TASK_GOAL_REVISED", "已停止旧目标派发，保留原步骤和回执")
    row.goal, row.goal_revision = goal, row.goal_revision + 1
    from app.modules.qa.task_agent import contract

    old_fingerprint = (row.contract or {}).get("fingerprint")
    row.contract = await contract(session, user)
    revision_contracts = {**context.get("revisionContracts", {})}
    revision_contracts.setdefault(str(row.goal_revision - 1), old_fingerprint)
    revision_contracts[str(row.goal_revision)] = row.contract["fingerprint"]
    context["revisionContracts"] = revision_contracts
    for key in (
        "conclusion",
        "activeProposalStep",
        "suggestedActionStep",
        "activeActionStep",
        "verificationOutcome",
        "question",
        "pendingFollowupId",
        "replyReturnState",
    ):
        context.pop(key, None)
    context.update(allowActions=allow_actions, noProgress=0)
    if suggestion_mode is None:
        context.pop("actionSuggestions", None)
        context.pop("readOnlyConstraint", None)
    else:
        context.update(actionSuggestions=suggestion_mode, readOnlyConstraint=bool(read_only_constraint))
    stamp = _fmt_dt_seconds(now())
    context["revisions"] = [
        *context.get("revisions", []),
        {"revision": row.goal_revision, "goal": goal, "at": stamp, "id": command_id},
    ]
    context["messages"] = [
        *context.get("messages", []),
        {
            "id": command_id,
            "role": "user",
            "mode": "revise",
            "text": goal,
            "at": stamp,
            "goalRevision": row.goal_revision,
        },
    ][-40:]
    context["commands"] = {**context.get("commands", {}), command_id: payload}
    row.context, row.question_id = context, None
    row.state, row.error_code, row.error_message = "paused" if paused else "queued", None, None
    await add_agent_step(session, row, "plan")
    await session.flush()
    return row


async def pause(session, row, expected):
    version(row, expected)
    if row.state in ("completed", "cancelled", "budget_exhausted"):
        raise Conflict("终态任务不能暂停", code="QA_TASK_RESUME_BLOCKED")
    context = deepcopy(row.context or {})
    if context.get("goalRuntime"):
        from app.modules.qa.goal_runtime import pause_deadline
        pause_deadline(row,context["goalRuntime"])
        row.next_wake_at = None
    context["pauseReturnState"] = row.state if row.state not in ("queued", "running") else "queued"
    row.context = context
    await stop(session, row, "paused", "QA_TASK_PAUSED", "已暂停新派发；已发出的动作不会撤回，仍须查原回执")
    await session.flush()
    return row


async def reserve_action_operation(task_code, ontology_id, run_id, kind="read"):
    field, maximum = {"read": ("reads_used", READ_LIMIT), "tool": ("tool_calls_used", TOOL_LIMIT)}[kind]
    async with sessions(ontology_id, worker=True) as session:
        row = await session.scalar(select(QaTask).where(QaTask.code == task_code).with_for_update())
        if row is None or row.state not in ("queued", "running", "waiting_action") or budget_error(row):
            raise Conflict("原任务已停止新派发，保留原动作回执", code="QA_TASK_ACTION_BLOCKED")
        if kind == "read":
            maximum = read_limit(row)
        context = row.context or {}
        record = await session.scalar(
            select(QaTaskStep).where(
                QaTaskStep.task_id == row.id, QaTaskStep.kind == context.get("activeActionStep")
            )
        )
        authorization = ((record.params or {}).get("authorization") or {}) if record else {}
        proposal = ((record.result or {}).get("proposal") or {}) if record else {}
        if (
            not action_execution_allowed(row)
            or not record
            or record.goal_revision != row.goal_revision
            or (record.result or {}).get("runId") != run_id
            or authorization.get("digest") != proposal.get("digest")
            or authorization.get("goalRevision") != row.goal_revision
            or authorization.get("confirmedBy") != row.owner_code
        ):
            raise Conflict("原动作缺少当前目标的有效确认", code="QA_TASK_CONFIRMATION_CHANGED")
        if getattr(row, field) >= maximum:
            await stop(
                session,
                row,
                "budget_exhausted",
                "QA_TASK_BUDGET_EXHAUSTED",
                "任务累计预算已用尽，未发送新动作",
            )
            await session.commit()
            raise Conflict("任务累计预算已用尽", code="QA_TASK_BUDGET_EXHAUSTED")
        setattr(row, field, getattr(row, field) + 1)


async def confirm_action(session, user, row, expected, proposal_id, digest):
    context = deepcopy(row.context or {})
    records = await steps(session, row.id)
    active = next((step for step in records if step.kind == context.get("activeProposalStep")), None)
    proposal = (active.result or {}).get("proposal") if active else None
    if not proposal or proposal.get("proposalId") != proposal_id or proposal.get("digest") != digest:
        raise Conflict("原动作提案已变化，请重新核对", code="QA_TASK_CONFIRMATION_CHANGED")
    previous = next((step for step in records if step.kind == context.get("activeActionStep")), None)
    if previous and (previous.params or {}).get("authorization", {}).get("digest") == digest:
        return row
    version(row, expected)
    await require_workers_enabled(session)
    if (
        row.task_type != "goal-agent-v1"
        or row.state != "waiting_confirmation"
        or not action_execution_allowed(row)
        or proposal.get("goalRevision") != row.goal_revision
    ):
        raise Conflict("当前目标不允许使用旧确认派发动作", code="QA_TASK_CONFIRMATION_CHANGED")
    check_func(user, "action-center", "manage")
    await current_contract(session, user, row)
    from app.modules.action import policy

    value = proposal.get("input") or {}
    action = next(
        (item for item in (row.contract or {}).get("actions", []) if item["id"] == value.get("actionType")),
        None,
    )
    if action is None or action.get("version") != value.get("expectedTypeVersion"):
        raise Conflict("动作定义已变化，请重新核对建议", code="QA_TASK_CONFIRMATION_CHANGED")
    for caller in ("AI", policy.caller_of("手动", user)):
        policy.gate(policy.stored(action.get("policy")), caller)
    authorization = {
        "proposalId": proposal_id,
        "digest": digest,
        "goalRevision": row.goal_revision,
        "confirmedBy": row.owner_code,
    }
    step = await add_agent_step(session, row, "execute_action", {"authorization": authorization})
    step.result = {"proposal": proposal}
    context["activeActionStep"] = step.kind
    context.pop("verificationOutcome", None)
    context.pop("conclusion", None)
    row.context, row.state = context, "queued"
    await session.flush()
    return row


async def reserve_receipt_operation(task_code, ontology_id, owner_code, run_id, kind):
    field, maximum = {"read": ("reads_used", READ_LIMIT), "tool": ("tool_calls_used", TOOL_LIMIT)}[kind]
    async with sessions(ontology_id) as session:
        row = await session.scalar(
            select(QaTask).where(QaTask.code == task_code, QaTask.owner_code == owner_code).with_for_update()
        )
        records = await steps(session, row.id) if row else []
        if not row or not any((step.result or {}).get("runId") == run_id for step in records):
            raise NotFound("原动作运行不存在或无权查看")
        if kind == "read":
            maximum = read_limit(row)
        if budget_error(row) or getattr(row, field) >= maximum:
            raise Conflict(
                "任务累计预算或期限已耗尽，请从原动作中心查看回执", code="QA_TASK_BUDGET_EXHAUSTED"
            )
        setattr(row, field, getattr(row, field) + 1)


async def action_status(session, user, row, expected):
    from app.modules.qa import task_actions

    version(row, expected)
    records = await steps(session, row.id)
    step = next((item for item in records if item.kind == (row.context or {}).get("activeActionStep")), None)
    run_id = (step.result or {}).get("runId") if step else None
    if not run_id:
        raise Conflict("尚未绑定原动作运行，请先读取任务状态", code="QA_TASK_ACTION_MISSING")

    async def reserve_read():
        await reserve_receipt_operation(row.code, user.ontology_id, user.id, run_id, "read")

    async def reserve_tool():
        await reserve_receipt_operation(row.code, user.ontology_id, user.id, run_id, "tool")

    await reserve_tool()
    receipt = await task_actions.query_action(
        session,
        user,
        row,
        step,
        (step.result or {})["proposal"],
        reserve_read=reserve_read,
        reserve_tool=reserve_tool,
    )
    await get_adapter(session).xact_lock(session, f"qa.task.action.{row.code}")
    await session.refresh(row, with_for_update=True)
    await session.refresh(step, with_for_update=True)
    step.result = {**(step.result or {}), **receipt}
    if step.goal_revision == row.goal_revision and row.state in ("waiting_action", "unknown"):
        if receipt.get("outcome") == "succeeded":
            context = deepcopy(row.context or {})
            if context.get("pendingFollowupId"):
                context["replyReturnState"] = "queued"
            row.context = context
            row.state, row.error_code, row.error_message = "queued", None, None
            await add_agent_step(session, row, "plan")
        elif receipt.get("outcome") == "failed":
            row.state, row.error_code, row.error_message = (
                "blocked",
                "QA_TASK_ACTION_FAILED",
                "原动作未成功，目标未核验",
            )
        elif receipt.get("outcome") == "unknown" and not receipt.get("dispatchPhase"):
            row.state = "unknown"
    if row.state == "paused" and receipt.get("outcome") == "succeeded":
        context = deepcopy(row.context or {})
        context["pauseReturnState"] = "queued"
        row.context = context
        await add_agent_step(session, row, "plan")
    await session.flush()
    return row
