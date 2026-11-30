"""Rules trigger bounded AI goals on hit; explicit authorization, scope, and idempotency."""

from datetime import timedelta
import re

from sqlalchemy import select

from app.common.auth import resolve_user
from app.core.errors import AppError
from app.db.dialects import get_adapter
from app.modules.qa import goal_runtime, task_service
from app.modules.qa.goal_contracts import GoalInput
from app.modules.qa.resource_catalog import digest
from app.modules.qa.task_models import QaTask

PLACEHOLDER = re.compile(r"\$\{([A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*){0,5})\}")
BASE_CONTEXT_PATHS = frozenset({"objectId", "objectKind", "objectLabel", "ruleId", "ruleVersion", "alertId", "value"})


def _invalid(message: str, code: str = "RULE_AI_GOAL_INVALID") -> AppError:
    return AppError(message, code=code, status_code=422)


def _lookup(context: dict, path: str):
    current = context
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _render_goal(template: str, context: dict, allowed: set[str]) -> str:
    refs = PLACEHOLDER.findall(template)
    if set(refs) - allowed:
        raise _invalid("AI 目标模板引用了未声明的规则上下文或事件字段")
    return PLACEHOLDER.sub(
        lambda m: str(_lookup(context, m.group(1))) if _lookup(context, m.group(1)) is not None else "未提供",
        template,
    )


async def _allowed_paths(session, trigger: dict) -> set[str]:
    allowed = set(BASE_CONTEXT_PATHS)
    if trigger.get("kind") == "事件" and trigger.get("eventId"):
        from app.modules.event.models import EventType
        from app.modules.event.payload_schema import field_paths

        event = await session.scalar(select(EventType).where(EventType.code == trigger.get("eventId")))
        if event:
            allowed.add("eventId")
            allowed.update(f"payload.{path}" for path in field_paths(event.payload or []))
    return allowed


async def validate_rule_goal_binding(session, user, rule: dict):
    if not isinstance(rule, dict):
        raise _invalid("规则定义必须是对象")
    trigger = rule.get("trigger") or {}
    if not isinstance(trigger, dict):
        raise _invalid("规则触发定义必须是对象")
    config = trigger.get("aiGoal")
    if config is None:
        return
    if not isinstance(config, dict) or type(config.get("enabled", False)) is not bool:
        raise _invalid("AI 目标触发配置必须包含明确的启用状态")
    if not config.get("enabled"):
        return
    if rule.get("output") not in (None, "告警"):
        raise _invalid("仅生成告警的规则支持命中后启动 AI 目标")
    auto_stage = rule.get("autoStage") or {}
    automation = trigger.get("automation") or {}
    if (isinstance(auto_stage, dict) and auto_stage.get("enabled")) or (
        isinstance(automation, dict) and automation.get("enabled")
    ):
        raise _invalid("同一规则不能同时启用单动作、多步流程与 AI 目标，以免重复执行")
    goal_text = config.get("goal")
    if not isinstance(goal_text, str) or not 1 <= len(goal_text.strip()) <= 4000 or "\x00" in goal_text:
        raise _invalid("请填写 1 至 4000 字的 AI 目标说明")
    if task_service.contains_credentials(goal_text):
        raise _invalid("AI 目标说明不能包含访问凭据")
    mode = config.get("mode", "plan")
    if mode not in ("plan", "auto"):
        raise _invalid("AI 目标执行方式必须为审批模式(plan)或自动模式(auto)")
    deliverable = config.get("deliverable", "business")
    if deliverable not in ("business", "report"):
        raise _invalid("AI 目标完成方式必须为业务核验(business)或分析报告(report)")
    bind_hit_object = config.get("bindHitObject", True)
    if type(bind_hit_object) is not bool:
        raise _invalid("是否锁定命中对象必须为布尔值")
    deadline_minutes = config.get("deadlineMinutes")
    if deadline_minutes is not None and (type(deadline_minutes) is not int or not 5 <= deadline_minutes <= 10080):
        raise _invalid("AI 目标单轮时限须为 5 至 10080 分钟")
    allowed = await _allowed_paths(session, trigger)
    refs = PLACEHOLDER.findall(goal_text)
    if set(refs) - allowed:
        raise _invalid("AI 目标模板引用了当前触发方式不可用的上下文字段")
    actor = await resolve_user(session, trigger.get("runAsUserId") or user.id)
    task_service.human(actor)
    await goal_runtime.profile(session, actor)


async def start_goal_from_rule(session, user, rule, event, alert, hit_value: str, *, origin: dict):
    config = ((rule.trigger or {}).get("aiGoal")) or {}
    if not isinstance(config, dict) or not config.get("enabled"):
        return {}
    if not isinstance(origin, dict) or not origin.get("kind"):
        raise _invalid("规则启动 AI 目标缺少明确来源类型")
    # Prevent AI -> run_rule -> AI recursive loops.
    if origin.get("goalRuntime"):
        return {"goalSkipped": "recursive_goal_origin"}
    await validate_rule_goal_binding(
        session,
        user,
        {
            "output": rule.output.value if hasattr(rule.output, "value") else rule.output,
            "trigger": rule.trigger,
            "autoStage": rule.auto_stage,
        },
    )
    object_id = str(event.object_id)
    business_key = f"{rule.code}:{object_id}"
    await get_adapter(session).xact_lock(session, f"rule.goal.{rule.id}.{digest(business_key)}")
    existing = await session.scalar(
        select(QaTask)
        .where(
            QaTask.owner_code == user.id,
            QaTask.context["origin"]["kind"].as_string() == "rule",
            QaTask.context["origin"]["ruleId"].as_string() == rule.code,
            QaTask.context["origin"]["businessKey"].as_string() == business_key,
            QaTask.state.not_in(("completed", "cancelled", "budget_exhausted")),
        )
        .order_by(QaTask.id.desc())
        .limit(1)
    )
    if existing is not None:
        return {"goalTaskId": existing.code, "goalStatus": existing.state, "goalMerged": True}

    context = {
        "objectId": object_id,
        "objectKind": event.obj_kind,
        "objectLabel": getattr(event, "obj_label", None) or object_id,
        "ruleId": rule.code,
        "ruleVersion": rule.version,
        "alertId": alert.code,
        "value": hit_value,
        "payload": getattr(event, "payload", None) or {},
    }
    if getattr(event, "code", None):
        context["eventId"] = event.code
    elif origin.get("eventCode"):
        context["eventId"] = origin["eventCode"]

    allowed = await _allowed_paths(session, rule.trigger or {})
    rendered_goal = _render_goal(config["goal"].strip(), context, allowed)
    mode = config.get("mode", "plan")
    deliverable = config.get("deliverable", "business")
    bind_hit_object = config.get("bindHitObject", True)
    scope = (
        [{"objectType": rule.obj_kind, "objectIds": [object_id]}]
        if bind_hit_object and deliverable == "business"
        else []
    )
    deadline_minutes = config.get("deadlineMinutes")
    deadline = (task_service.now() + timedelta(minutes=int(deadline_minutes))) if deadline_minutes is not None else None
    spec = GoalInput.model_validate(
        {
            "goal": rendered_goal,
            "mode": mode,
            "deliverable": deliverable,
            "scope": scope,
            "deadline": deadline,
        }
    )
    goal_origin = {
        "kind": "rule",
        "ruleId": rule.code,
        "ruleVersion": rule.version,
        "alertId": alert.code,
        "objectType": rule.obj_kind,
        "objectId": object_id,
        "businessKey": business_key,
        "sourceKind": origin["kind"],
        **({"scheduleRunId": origin["scheduleRunId"]} if origin.get("scheduleRunId") is not None else {}),
        **({"eventCode": origin["eventCode"]} if origin.get("eventCode") else {}),
    }
    idempotency_key = digest(["rule-goal", rule.code, rule.version, alert.code])
    task, _ = await task_service.create(
        session,
        user,
        spec.goal,
        None,
        idempotency_key,
        task_type="goal-agent-v1",
        runtime_goal=spec.model_dump(mode="json", by_alias=True, exclude={"goal"}),
        origin=goal_origin,
    )
    from app.modules.qa.wakeup import notify_queue

    notify_queue(user.ontology_id)
    return {"goalTaskId": task.code, "goalStatus": task.state}
