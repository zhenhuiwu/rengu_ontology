"""Durable sequential execution through the published action service."""
import json
import logging
from datetime import timedelta

from sqlalchemy import select, text
from sqlalchemy.exc import DataError, IntegrityError

from app.common.auth import check_func, resolve_user
from app.common.ontology import WorkspaceInactive, require_workers_enabled
from app.core import clock
from app.core.errors import AppError, Forbidden
from app.jobs.scope import scoped_sessions, workspace_ids
from app.modules.action.condition_expr import Unavailable
from app.modules.dynamic.catalog import get_meta_catalog
from app.modules.dynamic.models import ActionRun, ActionStatus, ReconcileResult
from app.modules.dynamic.row_scope import scoped_instances
from app.modules.dynamic.schemas import StageIn
from app.modules.dynamic.service import local_effects
from app.modules.ontology_algebra.scenario_models import VirtualScenario, VirtualScenarioBatch
from app.modules.qa.workshop_actions import fingerprint, rejection, service
from app.modules.versioning.repo import ReleaseRepo

log = logging.getLogger(__name__)
POLLABLE = ("queued", "running", "waiting_confirmation")


def authorize_execution(user):
    check_func(user, "qa-workbench", "view")
    check_func(user, "action-center", "manage")
    if user.ontology_role not in ("owner", "editor") or user.is_service_account or user.api_scopes is not None:
        raise Forbidden("沙盘执行需要当前工作空间的会话写入权限")


def dependencies(steps):
    """Resolve preceding steps and references to objects created in the same scenario."""
    previous = None
    output = {}
    producers = {}
    for step in steps:
        if not step.get("enabled", True):
            continue
        refs = step.get("dependsOn")
        required = list(refs) if refs is not None else ([previous] if previous else [])
        if producers:
            values = [step.get("objectId"), *step.get("params", {}).values()]
            for value in values:
                items = value if isinstance(value, list) else (value,)
                for item in items:
                    producer = producers.get(item) if isinstance(item, str) else None
                    if producer and producer not in required:
                        required.append(producer)
        previous = step["id"]
        output[previous] = required
        for identity in step.get("generatedIdentities", []):
            producers[identity["objectId"]] = previous
    return output


def next_step(steps, by_id):
    ready = None
    for step in steps:
        if step["state"] != "queued":
            continue
        parents = [by_id[key]["state"] for key in step["dependsOn"]]
        if any(status in ("failed", "blocked", "disabled") for status in parents):
            set_state(step, "blocked", "上游步骤未成功")
        elif ready is None and all(status == "succeeded" for status in parents):
            ready = step
    return ready


def batch_output(scenario, row):
    fields = ("id", "actionId", "actionVersion", "objectId", "resolvedObjectId", "state", "runId", "message", "code", "dependsOn")
    return {"id": row.code, "scenarioId": scenario.code, "scenarioVersion": row.scenario_version,
            "state": row.state, "createdAt": row.created_at.isoformat(),
            "steps": [{key: step[key] for key in fields if key in step} for step in row.steps]}


async def visible_batch_output(session, user, scenario, row):
    result = batch_output(scenario, row)
    run_ids = {step["runId"] for step in result["steps"] if step.get("runId")}
    if not run_ids:
        return result
    visible = set()
    if user.func.get("action-center") in ("view", "manage"):
        query = select(ActionRun.code).where(ActionRun.code.in_(run_ids))
        query = await scoped_instances(session, query, user, ActionRun.obj_kind, ActionRun.obj_id)
        visible = set(await session.scalars(query))
    for step in result["steps"]:
        if step.get("runId") and step["runId"] not in visible:
            for field in ("runId", "resolvedObjectId", "code"):
                step.pop(field, None)
            set_state(step, "receipt_unavailable", "当前无法查看原运行回执")
    return result


def outcome(run):
    status = run.status
    effects = local_effects(run)
    if status == ActionStatus.succeeded or (status == ActionStatus.reconciled
                                              and run.reconcile_result == ReconcileResult.succeeded):
        if effects.get("state") == "pending":
            return "running", "本地写回处理中"
        if effects.get("state") == "failed":
            return "unknown", "原动作已返回，仍需核对本地写回"
        return "succeeded", None
    if status in (ActionStatus.staged, ActionStatus.approving):
        return "waiting_confirmation", "等待确认" if status == ActionStatus.staged else "等待审批"
    if status == ActionStatus.executing or (status == ActionStatus.unknown and run.result_code == "QUEUED"):
        return "running", None
    if status == ActionStatus.unknown:
        return "unknown", run.unknown_reason or "请核对原运行"
    return "failed", run.fail_reason or run.withdraw_reason or "原运行未执行"


def set_state(step, state, message=None, *, code=None):
    from app.modules.qa.task_service import contains_credentials

    reason = "请查看原运行回执" if message and contains_credentials(message) else (message or "")[:500]
    step.update(state=state, message=reason or None)
    if code:
        step["code"] = code
    else:
        step.pop("code", None)


async def update_receipt(svc, step):
    try:
        run = await svc.get(step["runId"])
    except AppError as error:
        if error.status_code in (401, 403, 404):
            set_state(step, "unknown", "原运行当前不可读取，请在动作中心对账")
        else:
            set_state(step, step["state"], "原运行回执暂时无法读取", code="SCENARIO_RECEIPT_RETRY")
        return
    if run.type_version != step["actionVersion"]:
        set_state(step, "failed", "原待对账运行绑定的动作版本与本步骤不同")
        return
    state, message = outcome(run)
    set_state(step, state, message)


async def resolve_targets(session, scenario, steps, step, action, params):
    from app.modules.integration.action_edits import generated_object_identity, object_binding

    aliases = {}
    for prior in steps:
        if prior["id"] == step["id"]:
            break
        if prior["state"] != "succeeded" or not prior.get("runId"):
            continue
        for item in prior.get("generatedIdentities", []):
            key = (item["objectType"], item["objectId"])
            aliases[key] = generated_object_identity(scenario.ontology_id, prior["runId"], key[0], item["sequence"])
    target = step.get("objectId") or "__new__"
    if not aliases:
        return target, params
    target = aliases.get((step.get("objectType"), target), target)
    values = dict(params)
    for param in action["params"]:
        param_type = param["type"]
        if not param_type.startswith(("对象引用 · ", "对象引用列表 · ")) or param["api"] not in values:
            continue
        val = values[param["api"]]
        obj, _ = await object_binding(session, param_type.split(" · ", 1)[1])
        if isinstance(val, str):
            values[param["api"]] = aliases.get((obj.code, val), val)
        elif isinstance(val, list):
            values[param["api"]] = [aliases.get((obj.code, item), item) if isinstance(item, str) else item for item in val]
    return target, values


async def submit_step(svc, scenario, batch, steps, step):
    from app.common.context import ViewContext
    from app.modules.action.checker import definition
    from app.modules.ontology_algebra.what_if import _normalize_params

    target = None
    try:
        async with svc.session.begin_nested():
            action = await definition(svc.session, step["actionId"], ViewContext(), "published", None)
            target, params = await resolve_targets(svc.session, scenario, steps, step, action,
                                                   _normalize_params(action, step["params"]))
            if len(target) > 64:
                raise AppError("目标主键超过当前动作执行长度上限", code="SCENARIO_TARGET_INVALID", status_code=422)
            args = json.dumps(params, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
            key = fingerprint([scenario.ontology_id, scenario.code, batch.request_key, step["id"]])
            body = StageIn(typeId=step["actionId"], objKind=step.get("objectType"), objId=target, objLabel=target,
                           source={"type": "推演", "scenarioId": scenario.code, "scenarioName": scenario.name},
                           params=args, idempotencyKey=key)
            run, created = await svc.stage(body, expected_type_version=step["actionVersion"], scenario_batch=True,
                                           guard_unresolved=True)
            if created:
                run = await svc.apply_policy(run)
            state, message = outcome(run)
        step["runId"] = run.code
        if step.get("objectId") and target != step["objectId"]:
            step["resolvedObjectId"] = target
        set_state(step, state, message or (svc.policy_overflow if created else None))
    except AppError as error:
        report = rejection(error)
        if error.code == "ACTION_RECONCILE_REQUIRED":
            if report_id := (error.details or {}).get("runId"):
                step["runId"] = report_id
            if target and step.get("objectId") and target != step["objectId"]:
                step["resolvedObjectId"] = target
            set_state(step, "unknown", report["reason"], code=report["code"])
        else:
            set_state(step, "failed", report["reason"], code=report["code"])
    except (Unavailable, ValueError, DataError, IntegrityError):
        set_state(step, "failed", "动作参数、提交条件或写回约束校验失败", code="SCENARIO_STEP_REJECTED")


async def advance(session, scenario, batch, user, *, reconcile=False):
    """Refresh existing checkpoints and stage at most one newly ready step per transaction."""
    authorize_execution(user)
    await require_workers_enabled(session)
    steps = [dict(step) for step in batch.steps]
    refs = dependencies(steps)
    for step in steps:
        step["dependsOn"] = refs.get(step["id"], [])
    states = {step["id"]: step for step in steps}
    svc = service(session, user, await get_meta_catalog(session))
    for step in steps:
        if step.get("runId") and (step["state"] in ("running", "waiting_confirmation")
                                  or reconcile and step["state"] == "unknown"):
            await update_receipt(svc, step)

    ready = next_step(steps, states)
    if ready:
        latest = await ReleaseRepo(session).latest_metadata()
        if latest is None or latest.ver != batch.release_version:
            for step in steps:
                if step["state"] == "queued":
                    set_state(step, "failed", "本体发布版本已变化，请基于当前版本重新推演", code="SCENARIO_RELEASE_CHANGED")
        else:
            await submit_step(svc, scenario, batch, steps, ready)
        ready = next_step(steps, states)

    save_progress(batch, steps, ready)
    await session.flush()


def save_progress(batch, steps, ready=None):
    current = {step["state"] for step in steps}
    batch.state = next((state for state in ("waiting_confirmation", "running") if state in current),
                       "queued" if ready
                       else "unknown" if "unknown" in current else "failed" if "failed" in current
                       else "blocked" if "blocked" in current else "completed")
    batch.next_poll_at = (clock.now() + timedelta(seconds=0 if ready else 3)
                          if batch.state in POLLABLE else None)
    batch.steps = steps


def suspend_unavailable_actor(batch):
    steps = [dict(step) for step in batch.steps]
    for step in steps:
        if step["state"] == "queued":
            set_state(step, "blocked", "原发起人当前无权派发此步骤", code="SCENARIO_ACTOR_UNAVAILABLE")
        elif step["state"] in ("running", "waiting_confirmation"):
            set_state(step, "unknown", "原发起人当前无权核对，请查看原运行", code="SCENARIO_ACTOR_UNAVAILABLE")
    save_progress(batch, steps)


async def drive(ontology_id, batch_id):
    async with scoped_sessions(ontology_id)() as session:
        row = (await session.execute(select(VirtualScenario, VirtualScenarioBatch)
               .join(VirtualScenarioBatch, VirtualScenarioBatch.scenario_id == VirtualScenario.id)
               .where(VirtualScenarioBatch.id == batch_id, VirtualScenarioBatch.state.in_(POLLABLE),
                      VirtualScenarioBatch.next_poll_at <= clock.now())
               .with_for_update(of=VirtualScenarioBatch, skip_locked=True))).one_or_none()
        if row is None:
            return False
        scenario, batch = row
        try:
            user = await resolve_user(session, scenario.owner_code, scenario.tenant_id or None)
            session.info.update(governance_user=user, data_purpose=scenario.data_purpose or None)
            await advance(session, scenario, batch, user)
        except AppError as error:
            if error.status_code not in (401, 403, 404):
                raise
            suspend_unavailable_actor(batch)
        await session.commit()
        return batch.next_poll_at is None or batch.next_poll_at <= clock.now()


async def sweep(ontology_id=None):
    handled = 0
    for oid in [ontology_id] if ontology_id else await workspace_ids():
        try:
            async with scoped_sessions(oid)() as session:
                if not await session.scalar(text("SELECT to_regclass('public.qa_virtual_scenario_batch') IS NOT NULL")):
                    return handled
                ids = list(await session.scalars(select(VirtualScenarioBatch.id)
                           .where(VirtualScenarioBatch.state.in_(POLLABLE), VirtualScenarioBatch.next_poll_at <= clock.now())
                           .order_by(VirtualScenarioBatch.next_poll_at, VirtualScenarioBatch.id).limit(8)))
            for batch_id in ids:
                try:
                    handled += int(await drive(oid, batch_id))
                except WorkspaceInactive:
                    break
                except Exception as error:
                    log.warning("Scenario batch checkpoint will retry (%s)", type(error).__name__)
        except WorkspaceInactive:
            continue
    return handled
