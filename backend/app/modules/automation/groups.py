"""Durable fan-out through the existing workflow executor; never repeat a child write."""

from sqlalchemy import select

from app.core.errors import Conflict
from app.modules.automation.models import Automation, AutomationRun, AutomationStepRun
from app.modules.automation.plan import Plan, bounded_json, resolve
from app.modules.automation import service

KINDS = {"parallel", "foreach", "repeat"}
SETTLED = {"succeeded", "failed", "cancelled", "expired", "compensated", "compensation_incomplete"}
WAITING = {"waiting_confirmation", "waiting_approval", "waiting_action", "waiting_function", "waiting_children",
           "blocked_unknown", "blocked_effects", "blocked_access", "cancel_requested"}


def expand(spec, context, collection_items=None):
    if spec.kind == "parallel":
        items = list(range(len(spec.calls)))
    elif spec.kind == "repeat":
        items = list(range(spec.repeat_count))
    else:
        items = collection_items if spec.collection else resolve(spec.items, context)
        if not isinstance(items, list) or len(items) > 1000:
            raise service.invalid("逐项输入须为数组，单次最多1000项；超限时不会执行部分目标")
    resolved = []
    for index, item in enumerate(items):
        call = spec.calls[index] if spec.kind == "parallel" else spec.calls[0]
        scope = {**context, "context": {**context["context"], "item": item, "itemIndex": index}}
        resolved.append({"target": call.target, "version": call.version,
                         "inputs": {key: resolve(binding, scope) for key, binding in call.inputs.items()}})
    return bounded_json({"items": items, "resolved": resolved, "children": []})


async def children(session, step):
    codes = (step.inputs or {}).get("children", [])
    rows = list(await session.scalars(select(AutomationRun).where(AutomationRun.code.in_(codes)))) if codes else []
    by_code = {row.code: row for row in rows}
    if len(by_code) != len(codes):
        raise Conflict("子流程记录缺失，不能重建或重复发出", code="AUTOMATION_CHILD_MISSING")
    return [by_code[code] for code in codes]


async def authorize_parent(session, run, user):
    """Recheck the owning group and target immediately before each child operation."""
    parent = await session.scalar(select(AutomationRun).where(AutomationRun.code == run.origin["parentRunId"]))
    if parent is None or parent.actor != run.actor or parent.ontology_id != run.ontology_id:
        raise Conflict("子流程缺少原父流程", code="AUTOMATION_PARENT_MISSING")
    from app.modules.automation.runner import ACTIVE
    recovering = parent.state == "failed" and parent.error_code == "AUTOMATION_CHILD_FAILED"
    if (parent.state not in ACTIVE and not recovering) or parent.cursor != run.origin.get("parentStepId"):
        raise Conflict("父流程已停止或不在原汇合步骤", code="AUTOMATION_PARENT_STOPPED")
    if parent.phase == "compensation" and run.phase != "compensation":
        raise Conflict("父流程正在补偿，不能继续正向步骤", code="AUTOMATION_PARENT_STOPPED")
    current = await session.get(Automation, parent.automation_id)
    if current is None or not current.enabled or current.version != parent.version:
        raise Conflict("父流程定义已变化或停用", code="AUTOMATION_PARENT_CHANGED")
    step = await session.scalar(select(AutomationStepRun).where(AutomationStepRun.run_id == parent.id,
        AutomationStepRun.step_key == parent.cursor, AutomationStepRun.phase == "forward"))
    index = run.origin.get("itemIndex")
    if step is None or type(index) is not int or index < 0 or index >= len((step.inputs or {}).get("children", [])):
        raise Conflict("子流程关联无法核验", code="AUTOMATION_CHILD_CHANGED")
    saved = step.inputs["resolved"][index]
    if step.inputs["children"][index] != run.code or saved != {
        "target": run.definition.get("code"), "version": run.version, "inputs": run.inputs,
    }:
        raise Conflict("子流程输入与父流程冻结目标不一致", code="AUTOMATION_CHILD_CHANGED")
    spec = next(item for item in Plan.model_validate(current.definition).steps if item.id == parent.cursor)
    if spec.collection and run.phase == "forward":
        from app.modules.delivery.collections import contains, definition
        collection = await definition(session, user, spec.collection.id, version=spec.collection.version)
        if not await contains(session, user, spec.collection.model_dump(), collection.object_type, step.inputs["items"][index]):
            raise Conflict("目标已不在对象集合中，未执行后续步骤", code="COLLECTION_TARGET_LEFT")
    if parent.origin.get("parentRunId"):
        await authorize_parent(session, parent, user)


async def advance(session, user, run, step, spec, plan, rows, context):
    from app.modules.automation.runner import completed, fail, _expired_forward, compensation_next
    if run.phase == "compensation":
        return await compensate(session, run, step, spec, plan, rows)
    expired = _expired_forward(run)
    if expired and step.inputs is None:
        expire(run, step)
        return None
    if step.inputs is None:
        identities = None
        if spec.collection:
            from app.modules.delivery.collections import definition, identities as collection_identities
            collection = await definition(session, user, spec.collection.id, version=spec.collection.version)
            _, identities = await collection_identities(session, user, spec.collection.model_dump(), collection.object_type, limit=1000)
        prepared = expand(spec, context, identities)
        # Validate every input before the first child can be committed or dispatched.
        for entry in prepared["resolved"]:
            child = await service.definition(session, entry["target"])
            if child.version != entry["version"] or not child.enabled:
                raise Conflict("子流程已停用或定义已修改", code="AUTOMATION_CHILD_CHANGED")
            from app.modules.automation.plan import validate_inputs
            validate_inputs(Plan.model_validate(child.definition), entry["inputs"])
        step.inputs, step.started_at, step.attempts = prepared, service.execution_now(), step.attempts + 1
    existing = await children(session, step)
    unsuccessful = [child for child in existing if child.state in SETTLED - {"succeeded"}]
    unsettled = [child for child in existing if child.state not in SETTLED]
    if expired and not unsettled:
        expire(run, step)
        return None
    if unsuccessful and not unsettled:
        fail(run, step, service.invalid("子流程未成功，已停止创建后续项；请查看原子流程记录", "AUTOMATION_CHILD_FAILED"))
        if plan.failure == "compensate":
            compensation_next(run, plan, rows)
        return {"continue": True} if run.state == "compensating" else None
    capacity = spec.concurrency - len(unsettled)
    if not expired and not unsuccessful and capacity > 0:
        saved = step.inputs
        for index in range(len(existing), min(len(saved["resolved"]), len(existing) + capacity)):
            entry = saved["resolved"][index]
            origin = {**run.origin, "parentRunId": run.code, "parentStepId": step.step_key,
                      "itemIndex": index, "item": saved["items"][index]}
            child = await service.start(session, user, entry["target"], entry["version"], entry["inputs"],
                                        f"group:{run.code}:{step.step_key}:{index}", origin=origin)
            existing.append(child)
        step.inputs = {**saved, "children": [child.code for child in existing]}
    summary = [{"id": child.code, "name": child.name, "state": child.state} for child in existing]
    step.result = {"total": len(step.inputs["resolved"]), "completed": sum(child.state == "succeeded" for child in existing),
                   "children": summary}
    if len(existing) == len(step.inputs["resolved"]) and all(child.state == "succeeded" for child in existing):
        outputs = list(await session.scalars(select(AutomationStepRun).where(
            AutomationStepRun.run_id.in_([child.id for child in existing]),
            AutomationStepRun.phase == "forward", AutomationStepRun.state == "succeeded"))) if existing else []
        results = {child.id: {} for child in existing}
        for output in outputs:
            results[output.run_id][output.step_key] = output.result
        step.result = bounded_json({**step.result, "outputs": [results[child.id] for child in existing]})
        completed(run, step, spec, plan, rows, step.result)
        return {"continue": True}
    run.state = step.state = "waiting_children"
    from app.modules.automation.runner import ACTIVE
    ready = [child.code for child in existing if child.state in ACTIVE and child.state not in WAITING]
    return {"children": ready} if ready else None


def expire(run, step):
    run.state = step.state = "expired"
    run.error_code = step.error_code = "AUTOMATION_EXPIRED"
    run.error_message = step.error_message = "流程已过有效期；已创建子流程均已终结，未创建剩余目标"
    run.finished_at = step.finished_at = service.execution_now()


async def compensate(session, run, step, spec, plan, rows):
    from app.modules.automation.runner import compensation_next, locked_run, plan_of, step_rows, ACTIVE

    original = rows[("forward", step.step_key)]
    existing = await children(session, original)
    if any(child.state not in SETTLED and child.phase != "compensation" for child in existing):
        raise Conflict("子流程仍有未确认结果，不能开始整组补偿", code="AUTOMATION_CHILD_UNRESOLVED")
    # Reverse original item order; one child compensation at a time preserves its own recovery cursor.
    for child in reversed(existing):
        if child.state in ("compensated", "compensation_incomplete"):
            continue
        child = await locked_run(session, child.code)
        if child.phase != "compensation":
            compensation_next(child, plan_of(child), await step_rows(session, child))
        if child.state in ACTIVE:
            step.state, run.state = "waiting_children", "compensating"
            step.result = {"children": [{"id": item.code, "name": item.name, "state": item.state} for item in existing]}
            return {"children": [child.code]}
        if child.state not in ("compensated", "compensation_incomplete"):
            raise Conflict("原子流程补偿尚未完成，请在原记录处置", code="AUTOMATION_CHILD_UNRESOLVED")
    step.state = "compensation_incomplete" if any(child.state == "compensation_incomplete" for child in existing) else "succeeded"
    step.finished_at = service.execution_now()
    step.result = {"children": [{"id": child.code, "name": child.name, "state": child.state} for child in existing]}
    compensation_next(run, plan, rows)
    return {"continue": True} if run.state == "compensating" else None
