"""Published duration contracts for a workflow. Missing contracts stay unverifiable."""
from app.modules.automation.plan import next_step


def repeated(child, count):
    if count > 32:
        return {"reason": "循环次数超过32，流程耗时无法确定"}
    if not child.get("bounded"):
        return {"reason": child.get("reason") or "流程耗时无法确定"}
    return {"min": child["minDurationSeconds"] * count, "max": child["maxDurationSeconds"] * count}


def parallel_of(children):
    missing = next((child for child in children if not child.get("bounded")), None)
    if missing is not None:
        return {"reason": missing.get("reason") or "流程耗时无法确定"}
    if not children:
        return {"reason": "并行步骤没有子流程"}
    return {
        "min": max(child["minDurationSeconds"] for child in children),
        "max": max(child["maxDurationSeconds"] for child in children),
    }


def _from(plan, step_id, spans, stack):
    if step_id is None:
        return {"bounded": True, "min": 0, "max": 0, "risks": []}
    if step_id in stack:
        return {"bounded": False, "reason": "流程出现循环，耗时无法确定", "risks": []}
    step = next(item for item in plan.steps if item.id == step_id)
    stack.append(step_id)
    try:
        if step.kind == "branch":
            left = _from(plan, next_step(plan, step, True), spans, stack)
            right = _from(plan, next_step(plan, step, False), spans, stack)
            if not left["bounded"]:
                return left
            if not right["bounded"]:
                return right
            return {
                "bounded": True,
                "min": max(left["min"], right["min"]),
                "max": max(left["max"], right["max"]),
                "risks": [*left["risks"], *right["risks"], "分支耗时取较长一侧"],
            }
        local = spans.get(step_id) or {"reason": "该步骤没有声明最长耗时"}
        if "reason" in local:
            return {"bounded": False, "reason": local["reason"], "risks": []}
        rest = _from(plan, next_step(plan, step, True), spans, stack)
        if not rest["bounded"]:
            return rest
        return {
            "bounded": True,
            "min": local["min"] + rest["min"],
            "max": local["max"] + rest["max"],
            "risks": rest["risks"],
        }
    finally:
        stack.pop()


def walk(plan, spans):
    if not getattr(plan, "steps", None):
        return {"bounded": False, "reason": "流程没有步骤", "risks": []}
    result = _from(plan, plan.steps[0].id, spans, [])
    if not result["bounded"]:
        return {"bounded": False, "reason": result["reason"], "risks": result.get("risks", [])}
    return {
        "bounded": True,
        "minDurationSeconds": result["min"],
        "maxDurationSeconds": result["max"],
        "risks": result["risks"],
        "reason": "流程内部写入未逐项展开为字段效果，完成时间来自已发布耗时合同",
    }


def _stopped(error):
    from app.core.errors import AppError

    if isinstance(error, AppError) and error.status_code in (401, 403):
        raise error
    message = getattr(error, "message", None) or str(error) or "流程耗时无法确定"
    return {"bounded": False, "reason": message, "risks": []}


async def load_envelope(session, user, arguments, *, seen=None, depth=0):
    from app.modules.automation import service
    from app.modules.automation.plan import Plan
    from app.modules.qa.goal_tools import ResourceCall

    try:
        call = ResourceCall.model_validate(arguments)
        if type(call.version) is not int:
            return {"bounded": False, "reason": "流程版本不是已发布的整数版本", "risks": []}
        if depth > 4:
            return {"bounded": False, "reason": "流程嵌套超过4层，耗时无法确定", "risks": []}
        key = (str(call.id), call.version)
        seen = set() if seen is None else set(seen)
        if key in seen:
            return {"bounded": False, "reason": "流程嵌套出现重复引用，耗时无法确定", "risks": []}
        row = await service.definition(session, call.id)
        if not row.enabled or int(row.version) != call.version:
            return {"bounded": False, "reason": "流程版本已变化或已停用，耗时无法确定", "risks": []}
        plan = Plan.model_validate(row.definition)
        spans = {}
        child_seen = {*seen, key}
        for step in plan.steps:
            spans[step.id] = await _span(session, user, step, child_seen, depth)
        return walk(plan, spans)
    except Exception as error:
        return _stopped(error)


async def _span(session, user, step, seen, depth):
    if step.kind == "branch":
        return {"min": 0, "max": 0}
    if step.kind == "foreach":
        return {"reason": "逐项步骤的数量在发布合同时无法确定"}
    if step.kind in ("parallel", "repeat"):
        children = []
        for call in step.calls:
            children.append(await load_envelope(
                session, user, {"id": call.target, "version": call.version, "input": {}},
                seen=seen, depth=depth + 1,
            ))
        if step.kind == "repeat":
            child = children[0] if children else {"bounded": False, "reason": "循环步骤没有子流程"}
            return repeated(child, step.repeat_count)
        return parallel_of(children)
    if step.kind == "function":
        return await _function_span(session, user, step)
    if step.kind == "action":
        return await _action_span(session, step)
    return {"reason": "该步骤没有声明最长耗时"}


async def _function_span(session, user, step):
    from app.contracts.functions import version_snapshot

    snapshot = await version_snapshot(session, user, step.target, step.version)
    if snapshot.get("runtimeMode", "local") != "local":
        return {"reason": "远程或异步函数的等待不在已发布耗时合同内"}
    return {"reason": "函数步骤没有已发布耗时合同"}


async def _action_span(session, step):
    from app.common.context import ViewContext
    from app.modules.action.checker import definition

    action = await definition(session, step.target, ViewContext(), "published", None)
    if str(action.get("version")) != str(step.version):
        return {"reason": "动作版本已变化，耗时无法确定"}
    simulation = action.get("simulation") or {}
    high = simulation.get("maxDurationSeconds")
    low = simulation.get("minDurationSeconds") or 0
    if not high or low > high:
        return {"reason": "动作没有声明最长耗时"}
    return {"min": int(low), "max": int(high)}
