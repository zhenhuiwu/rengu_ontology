"""Definition and run control. Runtime actions keep their existing policies and receipts."""

import hashlib
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, exists, false, func, or_, select

from app.common.auth import check_func
from app.common.ontology import require_ontology_id
from app.core.errors import AppError, Conflict, NotFound
from app.core.schema import _fmt_dt_seconds
from app.modules.automation.models import Automation, AutomationRun, AutomationStepRun
from app.modules.automation.plan import Plan, validate_inputs
from app.modules.machine.principal import actor_of, resolve_actor
from app.modules.ontology.models import OntologyWorkspace
from app.modules.versioning.repo import ReleaseRepo


def execution_now():
    # Workflow leases and expiry must advance even when the business demonstration clock is frozen.
    return datetime.now(UTC)


def invalid(message, code="AUTOMATION_INVALID"):
    return AppError(message, code=code, status_code=422)


def human_control(user):
    check_func(user, "rules", "manage")
    require_workspace_writer(user)
    if user.api_key_prefix or user.is_service_account:
        raise AppError("流程配置与人工处置需使用登录会话；机器事件可按已配置规则触发流程",
                       code="AUTOMATION_HUMAN_CONTROL", status_code=403)


def author_control(user):
    from app.common.auth import can_author_ontology

    check_func(user, "rules", "manage")
    require_workspace_writer(user)
    if not can_author_ontology(user):
        raise AppError("流程配置需使用登录会话或具备 ontology:build 权限的用户密钥",
                       code="AUTOMATION_HUMAN_CONTROL", status_code=403)


async def execution_enabled(session):
    paused = await session.scalar(select(OntologyWorkspace.workers_paused).where(
        OntologyWorkspace.id == require_ontology_id(session)))
    return paused is False


async def require_execution_enabled(session):
    if not await execution_enabled(session):
        raise Conflict("当前本体自动化已暂停；启用后才能发起或继续流程", code="AUTOMATION_PAUSED")


def require_workspace_writer(user):
    if user.ontology_role not in ("owner", "editor"):
        raise AppError("当前本体工作空间为只读，不能发起或继续流程", code="READONLY", status_code=403)


async def definition(session, code):
    row = await session.scalar(select(Automation).where(Automation.code == code))
    if row is None:
        raise NotFound("流程不存在")
    return row


async def validate_targets(session, user, plan, *, ancestors=()):
    from app.modules.action.models import ActionType
    from app.modules.functions.models import FnVersion, Function
    from app.modules.functions.executor import authorize
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity

    actions, functions, reviewers, connectors = set(), set(), set(), set()
    for step in plan.steps:
        if step.approval:
            reviewers.add(step.approval.assignee_id)
            if step.approval.escalate_to:
                reviewers.add(step.approval.escalate_to)
        if step.collection is not None:
            from app.modules.delivery.collections import target
            await target(session, user, step.collection.model_dump(), None)
        for call in step.calls:
            if call.target in ancestors or len(ancestors) >= 8:
                raise invalid("子流程引用形成循环或超过8层，请改用有次数上限的循环步骤")
            child = await definition(session, call.target)
            if not child.enabled or child.version != call.version:
                raise invalid(f"子流程 {call.target} 已停用或定义已修改", "AUTOMATION_CHILD_CHANGED")
            child_plan = Plan.model_validate(child.definition)
            fields = {field.api: field for field in child_plan.inputs}
            if set(call.inputs) - fields.keys() or any(field.required and key not in call.inputs for key, field in fields.items()):
                raise invalid(f"子流程 {child.name} 的输入映射不完整或包含未定义参数")
            await validate_targets(session, user, child_plan, ancestors=(*ancestors, call.target))
        calls = ([step] if step.kind == "action" else []) + ([step.compensation] if step.compensation else [])
        for call in calls:
            actions.add((call.target, call.version))
        if step.kind == "function":
            functions.add((step.target, step.version))
        if step.kind in ("fetch", "emit"):
            if not step.target or "." not in step.target:
                raise invalid("外部连接器步骤（fetch/emit）须指定「系统编码.操作编码」目标", "AUTOMATION_CONNECTOR_TARGET")
            sys_code, op_code = (part.strip() for part in step.target.split(".", 1))
            if not sys_code or not op_code:
                raise invalid("外部连接器步骤目标编码无效", "AUTOMATION_CONNECTOR_TARGET")
            connectors.add((step.kind, sys_code, op_code))
    if reviewers:
        from app.modules.automation.approvals import approvers

        if {member["id"] for member in await approvers(session, reviewers)} != reviewers:
            raise invalid("审批人与超时接收人须为当前本体的有效成员", "AUTOMATION_APPROVER_UNAVAILABLE")
    for code, version in actions:
        check_func(user, "action-center", "manage")
        await enforce(session, user, [identity("action", code)], "execute", unmasked=True)
        row = await session.scalar(select(ActionType).where(ActionType.code == code))
        if row is None or row.version != version or getattr(row.status, "value", row.status) != "已发布":
            raise invalid(f"动作 {code} 的所选版本不可用，请重新选择", "AUTOMATION_ACTION_VERSION")
    for code, version in functions:
        check_func(user, "functions", "view")
        await authorize(session, user, code)
        row = await session.scalar(select(FnVersion.id).join(Function).where(
            Function.code == code, Function.status == "published", FnVersion.ver == version))
        if row is None:
            raise invalid(f"函数 {code} 的所选版本不可用", "AUTOMATION_FUNCTION_VERSION")
    if connectors:
        from app.modules.integration.models import ExtSystem, ExtSystemStatus
        from app.modules.integration.protocol_transports import ExtOperation

        oid = require_ontology_id(session)
        for kind, sys_code, op_code in sorted(connectors):
            check_func(user, "external-systems", "manage" if kind == "emit" else "view")
            sys_row = await session.scalar(
                select(ExtSystem).where(ExtSystem.ontology_id == oid, ExtSystem.code == sys_code)
            )
            if sys_row is None or sys_row.status == ExtSystemStatus.disabled:
                raise invalid(f"外部系统 {sys_code} 不存在或已停用", "AUTOMATION_CONNECTOR_NOT_FOUND")
            op = await session.scalar(
                select(ExtOperation).where(
                    ExtOperation.ontology_id == oid,
                    ExtOperation.sys_id == sys_row.id,
                    ExtOperation.code == op_code,
                    ExtOperation.status == "active",
                )
            )
            if op is None:
                raise invalid(f"连接器操作 {sys_code}.{op_code} 不存在或已停用", "AUTOMATION_CONNECTOR_OP_NOT_FOUND")
            if kind == "fetch" and op.purpose not in ("fetch", "probe"):
                raise invalid(
                    f"fetch 步骤只能绑定用途为 fetch 或 probe 的只读操作（当前 {sys_code}.{op_code} 为 {op.purpose}）",
                    "AUTOMATION_CONNECTOR_PURPOSE_INVALID",
                )
            if kind == "emit" and op.purpose != "emit":
                raise invalid(
                    f"emit 步骤只能绑定用途为 emit 的投递操作（当前 {sys_code}.{op_code} 为 {op.purpose}）",
                    "AUTOMATION_CONNECTOR_PURPOSE_INVALID",
                )


async def save(session, user, code, name, enabled, plan, lock_version=None):
    author_control(user)
    await validate_targets(session, user, plan, ancestors=(code,))
    from app.db.dialects import get_adapter
    await get_adapter(session).xact_lock(session, f"automation.definition.{code}")
    row = await session.scalar(select(Automation).where(Automation.code == code).with_for_update()
                               .execution_options(populate_existing=True))
    if row is None:
        if lock_version is not None:
            raise NotFound("流程已删除")
        row = Automation(code=code, name=name, enabled=enabled, version=1,
                         definition=plan.model_dump(mode="json", by_alias=True), created_by=actor_of(user))
        session.add(row)
    else:
        if lock_version is None or lock_version != row.lock_version:
            raise Conflict("流程已被修改，请重新读取后再保存", code="VERSION_CONFLICT")
        row.name, row.enabled, row.version = name, enabled, row.version + 1
        row.definition = plan.model_dump(mode="json", by_alias=True)
    await session.flush()
    return definition_out(row)


def definition_out(row):
    return {"id": row.code, "name": row.name, "version": row.version, "enabled": row.enabled,
            "lockVersion": row.lock_version, "definition": row.definition,
            "stepCount": len((row.definition or {}).get("steps", [])), "updatedAt": _fmt_dt_seconds(row.updated_at)}


async def list_definitions(session, page, kw=""):
    query = select(Automation)
    if kw:
        query = query.where(Automation.name.contains(kw, autoescape=True) | Automation.code.contains(kw, autoescape=True))
    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    page = page.clamp(total)
    rows = await session.scalars(query.order_by(Automation.updated_at.desc(), Automation.id.desc()).offset(page.offset).limit(page.size))
    return {"items": [{k: v for k, v in definition_out(r).items() if k != "definition"} for r in rows],
            "total": total, "page": page.page, "size": page.size}


async def start(session, user, code, version, inputs, key, *, origin=None):
    check_func(user, "rules", "manage")
    require_workspace_writer(user)
    if not key or len(key) > 200:
        raise invalid("发起流程必须提供有效的 Idempotency-Key")
    oid = require_ontology_id(session)
    origin = origin or {"kind": "manual"}
    if origin.get("goalRuntime"):
        from app.modules.qa.goal_runtime import workflow_admission
        await workflow_admission(session,user,origin,code,version)
    owner = actor_of(user)
    request_key = hashlib.sha256(f"{oid}:{owner}:{key}".encode()).hexdigest()
    from app.db.dialects import get_adapter
    await get_adapter(session).xact_lock(session, f"automation.start.{request_key}")
    old = await session.scalar(select(AutomationRun).where(AutomationRun.request_key == request_key))
    if old is not None:
        original_code = (old.definition or {}).get("code")
        if original_code != code or old.version != version or old.inputs != inputs or old.origin != origin:
            raise Conflict("同一流程幂等键对应的请求内容不同", code="IDEMPOTENCY_CONFLICT")
        return old
    await require_execution_enabled(session)
    row = await definition(session, code)
    if not row.enabled or row.version != version:
        raise Conflict("流程已停用或版本已变化，请重新读取定义", code="AUTOMATION_VERSION_CHANGED")
    plan = Plan.model_validate(row.definition)
    try:
        validate_inputs(plan, inputs)
    except ValueError as exc:
        raise invalid(str(exc)) from None
    await validate_targets(session, user, plan, ancestors=(code,))
    release = await ReleaseRepo(session).latest()
    if release is None:
        raise Conflict("当前本体尚无可用定义版本", code="RELEASE_REQUIRED")
    stamp = execution_now()
    deadline = stamp + timedelta(seconds=plan.validity_seconds) if plan.validity_seconds else None
    if origin.get("parentRunId"):
        parent = await session.scalar(select(AutomationRun).where(AutomationRun.code == origin["parentRunId"]))
        if parent is None or parent.actor != owner:
            raise invalid("子流程缺少原父流程")
        if parent.expires_at is not None:
            deadline = min(deadline, parent.expires_at) if deadline else parent.expires_at
    run = AutomationRun(
        code=f"FLOW-{uuid.uuid4().hex[:20]}", automation_id=row.id, version=row.version, name=row.name,
        actor=owner, data_purpose=session.info.get("data_purpose"), request_key=request_key, state="running",
        definition={**row.definition, "code": row.code}, inputs=inputs, origin=origin, phase="forward",
        cursor=plan.steps[0].id, started_at=stamp,
        expires_at=deadline,
        release_id=release.id, created_by=owner,
    )
    session.add(run)
    await session.flush()
    for step in plan.steps:
        session.add(AutomationStepRun(run_id=run.id, step_key=step.id, phase="forward", kind=step.kind,
            name=step.name, state="pending", history=[], created_by=owner))
        if step.compensation or step.kind in ("parallel", "foreach", "repeat"):
            session.add(AutomationStepRun(run_id=run.id, step_key=step.id, phase="compensation", kind=step.kind if step.calls else "action",
                name=f"补偿：{step.name}", state="pending", history=[], created_by=owner))
    await session.flush()
    return run


def assigned_approval_predicate(user, *, active=False):
    from app.modules.automation.approvals import has_session

    if not has_session(user):
        return false()
    query = select(AutomationStepRun.id).where(
        AutomationStepRun.run_id == AutomationRun.id, AutomationStepRun.phase == "forward",
        AutomationStepRun.kind == "approval", AutomationStepRun.inputs["approval"]["assigneeId"].as_string() == user.id,
    )
    if active:
        query = query.where(AutomationStepRun.step_key == AutomationRun.cursor, AutomationStepRun.state == "waiting_approval")
        return and_(AutomationRun.state == "waiting_approval", exists(query))
    return exists(query)


def visible_run_predicate(user):
    if user.func.get("rules") not in ("view", "manage"):
        return false()
    if user.is_ontology_admin:
        return True
    return or_(AutomationRun.actor == actor_of(user), assigned_approval_predicate(user))


async def get_run(session, user, code, *, lock=False):
    check_func(user, "rules", "view")
    query = select(AutomationRun).where(AutomationRun.code == code, visible_run_predicate(user))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = await session.scalar(query)
    if row is None:
        raise NotFound("流程运行不存在或无权查看")
    return row


async def execution_actor(session, run):
    user = await resolve_actor(session, run.actor)
    check_func(user, "rules", "manage")
    require_workspace_writer(user)
    session.info["governance_user"] = user
    session.info["data_purpose"] = run.data_purpose
    if run.origin.get("goalRuntime"):
        from app.modules.qa.goal_runtime import workflow_admission
        await workflow_admission(session,user,run.origin,run.definition["code"],run.version)
    if run.origin.get("parentRunId"):
        from app.modules.automation.groups import authorize_parent
        await authorize_parent(session, run, user)
    if run.origin.get("ruleId"):
        from app.modules.dynamic.rules_models import Rule, RuleStatus
        rule = await session.scalar(select(Rule).where(Rule.code == run.origin["ruleId"]))
        if rule is None or rule.status != RuleStatus.published or rule.version != run.origin.get("ruleVersion"):
            raise Conflict("触发规则已变化或停用，需要人工核对流程", code="AUTOMATION_RULE_CHANGED")
    return user


def run_summary(run, *, values_available=False):
    return {
        "id": run.code,
        "automationId": run.definition["code"],
        "name": run.name,
        "version": run.version,
        "state": run.state,
        "phase": run.phase,
        "cursor": run.cursor,
        "actor": run.actor,
        "origin": {
            k: v
            for k, v in run.origin.items()
            if k in {"kind", "ruleId", "ruleVersion", "eventId", "alertId", "objectId", "objectKind", "parentRunId", "parentStepId", "itemIndex"}
        }
        if values_available
        else {},
        "startedAt": _fmt_dt_seconds(run.started_at),
        "finishedAt": _fmt_dt_seconds(run.finished_at) if run.finished_at else None,
        "expiresAt": _fmt_dt_seconds(run.expires_at) if run.expires_at else None,
        "errorCode": run.error_code,
        "errorMessage": run.error_message if values_available else None,
    }


async def detail(session, user, code):
    from app.modules.automation import approvals
    from app.modules.dynamic.catalog import get_list_catalog
    from app.modules.dynamic.ports import Ports, UnconfiguredAdapters
    from app.modules.dynamic.service import ActionService

    run = await get_run(session, user, code)
    if run.origin is None:
        raise AppError("流程来源上下文不可核验", code="ACTION_REFERENCE_UNAVAILABLE", status_code=403)
    steps = list(
        await session.scalars(
            select(AutomationStepRun).where(AutomationStepRun.run_id == run.id).order_by(AutomationStepRun.id)
        )
    )
    assigned_view = approvals.has_session(user) and any(
        step.kind == "approval" and (approvals.state_of(step) or {}).get("assigneeId") == user.id for step in steps
    )
    origin_readable = False
    values_unavailable = None
    try:
        plan = await authorize_read(session, user, run.definition, origin=run.origin)
        origin_readable = True
        from app.modules.governance.retained_functions import authorize_plan_record

        await authorize_plan_record(session, user, plan, run.created_at)
    except AppError as error:
        if not error.code.startswith("GOVERNANCE_") and not (assigned_view and error.status_code in (401, 403, 404)):
            raise
        plan = Plan.model_validate({key: value for key, value in run.definition.items() if key != "code"})
        values_unavailable = "流程输入与结果的原始版本、来源时间或当前明文权限无法核验"
    approval_open = assigned_view and run.state == "waiting_approval"
    if approval_open:
        if not origin_readable:
            try:
                await authorize_origin_read(session, user, run.origin)
                origin_readable = True
            except AppError as error:
                if error.status_code not in (401, 403, 404):
                    raise
        approval_open = origin_readable and await execution_enabled(session)
    actions = ActionService(
        session, user, await get_list_catalog(session), Ports(*([UnconfiguredAdapters()] * 4))
    )
    items = []
    for step in steps:
        action = None
        job_id = None
        if step.kind in ("parallel", "foreach", "repeat") and step.phase == "forward":
            for child_code in (step.inputs or {}).get("children", []):
                try:
                    child_detail = await detail(session, user, child_code)
                    values_unavailable = values_unavailable or child_detail.get("valuesUnavailable")
                except AppError as error:
                    if not assigned_view or error.status_code not in (401, 403, 404):
                        raise
                    values_unavailable = values_unavailable or "关联子流程当前不可读取"
        if getattr(step, "function_job_id", None):
            from app.modules.functions import jobs
            from app.modules.functions.models import FnJob

            job = await session.get(FnJob, step.function_job_id)
            if job:
                try:
                    job = await jobs.get(session, user, job.code)
                    job_id = job.code
                    values_unavailable = values_unavailable or getattr(job, "_result_unavailable", None)
                except AppError:
                    values_unavailable = "原函数任务当前不可见，流程输入与结果已隐藏"
            else:
                values_unavailable = "原函数任务不存在，流程输入与结果已隐藏"
        if step.action_run_id:
            from app.modules.dynamic.models import ActionRun

            record = await session.get(ActionRun, step.action_run_id)
            # Existing detail checks object visibility and masks review data for this viewer.
            try:
                if record is None:
                    raise NotFound("关联动作不存在或无权查看")
                loaded_action = await actions.get(record.code)
                action = (await actions.detail(loaded_action)).model_dump(
                    mode="json", by_alias=True
                )
                values_unavailable = values_unavailable or action.get("paramsUnavailable")
            except AppError as error:
                if not error.code.startswith("GOVERNANCE_") and not (assigned_view and error.status_code in (401, 403, 404)):
                    raise
                values_unavailable = values_unavailable or "关联动作历史值当前不可读取"
        items.append(
            {
                "id": step.step_key,
                "phase": step.phase,
                "name": step.name,
                "kind": step.kind,
                "state": step.state,
                "attempts": step.attempts,
                "inputs": step.inputs,
                "result": step.result,
                "history": step.history,
                "approval": approvals.output(session, user, run, step, approval_open) if step.kind == "approval" else None,
                "action": action,
                "jobId": job_id,
                "errorCode": step.error_code,
                "errorMessage": step.error_message,
                "startedAt": _fmt_dt_seconds(step.started_at) if step.started_at else None,
                "finishedAt": _fmt_dt_seconds(step.finished_at) if step.finished_at else None,
            }
        )
    if not values_unavailable:
        from types import SimpleNamespace

        from app.modules.action.models import ActionType
        from app.modules.automation.plan import resolve
        from app.modules.dynamic.row_scope import visible_references
        from app.modules.dynamic.run_visibility import HIDDEN, parameters_visibility

        rows = {(step.phase, step.step_key): step for step in steps}
        context = {
            "input": run.inputs,
            "context": run.origin,
            "step": {
                step.step_key: step.result
                for step in steps
                if step.phase == "forward" and step.state == "succeeded"
            },
        }
        pending = []
        for spec in plan.steps:
            calls = [("forward", spec)] if spec.kind == "action" else []
            if spec.compensation:
                calls.append(("compensation", spec.compensation))
            for phase, call in calls:
                step = rows.get((phase, spec.id))
                if step is not None and step.action_run_id:
                    continue
                params = {}
                for key, binding in call.params.items():
                    try:
                        params[key] = resolve(binding, context)
                    except (ValueError, KeyError, TypeError, IndexError):
                        continue  # Future results do not yet provide retained values to disclose.
                try:
                    object_id = resolve(call.object_id, context)
                except (ValueError, KeyError, TypeError, IndexError):
                    object_id = None
                pending.append(
                    SimpleNamespace(
                        id=-(len(pending) + 1),
                        action_type_code=call.target,
                        type_version=call.version,
                        params=params,
                        params_text=None,
                        object_id=object_id,
                    )
                )
        if pending:
            hidden = await parameters_visibility(session, user, pending)
            values_unavailable = next(iter(hidden.values()), None)
            definitions = {
                row.code: row
                for row in await session.scalars(
                    select(ActionType).where(ActionType.code.in_({call.action_type_code for call in pending}))
                )
            }
            references = set()
            for call in pending:
                target = definitions.get(call.action_type_code)
                if target is None or target.version != call.type_version:
                    values_unavailable = values_unavailable or HIDDEN
                elif target.target_kind and call.object_id is not None:
                    references.add((target.target_kind, str(call.object_id)))
            if references and references - await visible_references(session, user, references):
                values_unavailable = values_unavailable or HIDDEN
    if values_unavailable:
        for item in items:
            action = item["action"]
            safe_action = {
                key: action[key] for key in ("id", "status", "state", "paramsUnavailable") if key in action
            } if action is not None else None
            approval_history = [{key: value for key, value in event.items() if key != "comment"}
                                for event in item["history"] or [] if item["kind"] == "approval"]
            item.update(inputs=None, result=None, history=approval_history, action=safe_action, errorMessage=None)
    return {
        **run_summary(run, values_available=not values_unavailable),
        "inputs": None if values_unavailable else run.inputs,
        "definition": None if values_unavailable else run.definition,
        "valuesUnavailable": values_unavailable,
        "steps": items,
    }


async def authorize_read(session, user, raw, *, origin=None, ancestors=()):
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity

    try:
        if not isinstance(raw, dict):
            raise ValueError
        plan = Plan.model_validate({k: v for k, v in raw.items() if k != "code"})
    except ValueError:
        raise invalid("保存的流程定义无法核验，请检查固定版本和取值映射") from None
    resources = set()
    has_connector_step = False
    for step in plan.steps:
        if step.collection:
            from app.modules.delivery.collections import definition as collection_definition
            await collection_definition(session, user, step.collection.id)
        for call in step.calls:
            if call.target in ancestors or len(ancestors) >= 8:
                raise invalid("子流程引用无法核验")
            child = await definition(session, call.target)
            await authorize_read(session, user, child.definition, ancestors=(*ancestors, call.target))
        if step.kind in ("action", "function"):
            resources.add(identity(step.kind, step.target))
        if step.kind in ("fetch", "emit"):
            has_connector_step = True
        if step.compensation:
            resources.add(identity("action", step.compensation.target))
    if has_connector_step:
        check_func(user, "external-systems", "view")
    if resources:
        await enforce(session, user, list(resources), "read", unmasked=True)
    if origin is None:
        return plan
    await authorize_origin_read(session, user, origin)
    return plan


async def authorize_origin_read(session, user, origin):
    from app.core.errors import Forbidden
    from app.modules.dynamic.row_scope import visible_references
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity

    if not isinstance(origin, dict):
        raise Forbidden("流程来源上下文不可核验", code="ACTION_REFERENCE_UNAVAILABLE")
    if origin.get("kind") not in {"manual", "event", "schedule", "goal"}:
        raise Forbidden("流程来源类型不可核验", code="ACTION_REFERENCE_UNAVAILABLE")
    if origin.get("kind") == "goal":
        from app.modules.qa.goal_runtime import authorize_origin_read
        await authorize_origin_read(session, user, origin.get("goalRuntime"))
    for key in ("ruleId", "eventId", "alertId"):
        if key in origin and (not isinstance(origin[key], str) or not origin[key] or len(origin[key]) > 64):
            raise Forbidden("流程来源标识不可核验", code="ACTION_REFERENCE_UNAVAILABLE")
    if (
        origin["kind"] == "event"
        and not origin.get("eventId")
        or origin["kind"] == "schedule"
        and not (origin.get("ruleId") and origin.get("alertId"))
    ):
        raise Forbidden("流程缺少原始来源记录", code="ACTION_REFERENCE_UNAVAILABLE")
    kind, code = origin.get("objectKind"), origin.get("objectId")
    if kind is not None or code is not None:
        if not isinstance(kind, str) or not isinstance(code, str) or not kind or not code:
            raise Forbidden("流程来源对象不可核验", code="ACTION_REFERENCE_UNAVAILABLE")
        if (kind, code) not in await visible_references(session, user, {(kind, code)}):
            raise Forbidden("流程来源对象不存在或无权查看", code="ACTION_REFERENCE_UNAVAILABLE")
    if origin.get("ruleId"):
        await enforce(session, user, [identity("rule", origin["ruleId"])], "read", unmasked=True)
    from app.modules.dynamic.models import Alert
    from app.modules.dynamic.row_scope import scoped_instances
    from app.modules.event.exceptions import visible_events
    from app.modules.event.models import Event
    from app.modules.governance.dynamic_guard import authorize_record, event_payload

    for key, model in (("eventId", Event), ("alertId", Alert)):
        source_code = origin.get(key)
        if not source_code:
            continue
        query = select(model).where(model.code == source_code)
        if key == "eventId":
            query = query.where(await visible_events(session, user))
        else:
            query = await scoped_instances(session, query, user, Alert.obj_kind, Alert.obj_id)
        source = await session.scalar(query)
        if source is None:
            raise NotFound("流程来源记录不存在或无权查看")
        await authorize_record(session, user, model, source)
        source_object = source.object_id if key == "eventId" else source.obj_id
        if (kind, code) != (source.obj_kind, source_object):
            raise Forbidden("流程上下文与原始来源对象不一致", code="ACTION_REFERENCE_UNAVAILABLE")
        if key == "eventId":
            await event_payload(session, user, source, "read")
            import json

            try:
                same_payload = json.dumps(
                    origin.get("payload"), sort_keys=True, allow_nan=False
                ) == json.dumps(source.payload or {}, sort_keys=True, allow_nan=False)
            except (TypeError, ValueError):
                same_payload = False
            if not same_payload:
                raise Forbidden("流程上下文与原始事件载荷不一致", code="ACTION_REFERENCE_UNAVAILABLE")
