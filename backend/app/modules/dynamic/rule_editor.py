"""Explicit structured conditions; display labels never determine execution semantics."""

import ast
import json
import math
import re
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import CroniterBadCronError, CroniterBadDateError, croniter
from sqlalchemy import select

from app.common.auth import check_func, resolve_user
from app.core.clock import now
from app.core.errors import AppError
from app.modules.dynamic.rule_runtime import parse_expression, threshold, unavailable
from app.modules.event.models import EventType
from app.modules.static.models import ObjectStatus, ObjectType


def interface_rule_origin(rule):
    trigger = rule.trigger or {}
    if not isinstance(trigger, dict):
        raise AppError("规则触发定义已损坏，请人工核对定义", code="INTERFACE_RULE_ORIGIN_INVALID", status_code=409)
    if "interfaceOrigin" not in trigger:
        return None
    origin = trigger["interfaceOrigin"]
    if not isinstance(origin, dict) or any(
        not isinstance(origin.get(key), str) or not origin[key] for key in ("interfaceId", "ruleId")
    ):
        raise AppError("规则共享接口来源已损坏，请人工核对定义", code="INTERFACE_RULE_ORIGIN_INVALID", status_code=409)
    return origin


def reject_interface_origin(trigger):
    if isinstance(trigger, dict) and "interfaceOrigin" in trigger:
        raise AppError("共享接口来源由系统维护，普通规则不能设置", code="INTERFACE_RULE_ORIGIN_RESERVED", status_code=409)


def assert_unmanaged_rule(rule):
    origin = interface_rule_origin(rule)
    if origin is not None:
        raise AppError(
            "该规则由共享接口统一维护，请到共享接口编辑或删除公共规则",
            code="INTERFACE_RULE_MANAGED", status_code=409,
            details={"interfaceId": origin.get("interfaceId"), "ruleId": origin.get("ruleId")},
        )


def condition_expression(condition):
    if not isinstance(condition, dict) or not isinstance(condition.get("op"), str):
        raise unavailable("条件必须包含明确比较方式")
    op = {
        "=": "==",
        "!=": "!=",
        "≠": "!=",
        "<": "<",
        ">": ">",
        "≤": "<=",
        "≥": ">=",
        "<=": "<=",
        ">=": ">=",
    }.get(condition.get("op"))
    if op is None:
        raise unavailable("条件比较方式不支持")
    if condition.get("metric"):
        if not isinstance(condition["metric"], str) or len(condition["metric"]) > 64:
            raise unavailable("指标编号不合法")
        version = condition.get("metricVer")
        period, transform = condition.get("period", "day"), condition.get("transform", "value")
        if (
            type(version) is not int
            or version < 1
            or period not in ("day", "week")
            or transform not in ("value", "prev", "wow")
        ):
            raise unavailable("指标条件必须选择明确版本、日/周时间桶和值/上期/周环比")
        left = (
            f"metric_value({json.dumps(condition['metric'])}, {version}, "
            f"{json.dumps(period)}, {json.dumps(transform)})"
        )
    else:
        left = condition.get("expression")
        if not isinstance(left, str) or not left.strip():
            raise unavailable("属性条件必须选择明确的对象属性表达式，不能从显示名推断")
        from app.modules.semantics.contracts import reference
        if reference(left):
            if op not in ("==", "!=") or condition.get("value") not in ("true", "false"):
                raise unavailable("业务条件只接受明确的真假比较")
            return f"({left} {op} {condition['value'] == 'true'!r})"
        tree = parse_expression(left)
        from app.modules.functions.output_paths import access
        if not isinstance(tree.body, (ast.Attribute, ast.Call)) and access(tree.body) is None:
            raise unavailable("条件左值必须是明确属性或受支持函数")
    raw = condition.get("value")
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 500:
        raise unavailable("条件值不能为空或超过500字")
    value, _ = threshold(raw)
    if not condition.get("metric") and access(tree.body) is not None:
        from app.modules.functions.output_paths import comparison_value
        value = comparison_value(raw, value)
    if isinstance(value, float) and not math.isfinite(value):
        raise unavailable("条件数值超过支持范围")
    if isinstance(value, str) and value in ("true", "false") and not raw.strip().startswith('"'):
        value = value == "true"
    return f"({left} {op} {value!r})"


def compile_conditions(conds, logic):
    if not conds:
        raise unavailable("请至少添加一个条件")
    return (" AND " if logic == "且" else " OR ").join(condition_expression(c) for c in conds)


def validate_trigger(trigger):
    if not isinstance(trigger, dict) or trigger.get("kind") not in ("定时", "事件"):
        raise unavailable("请选择定时或事件触发")
    if type(trigger.get("enabled", False)) is not bool:
        raise unavailable("启用配置必须是明确布尔值")
    try:
        zone = ZoneInfo(trigger.get("timezone", "Asia/Shanghai"))
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise unavailable("请选择有效时区") from None
    if trigger.get("kind") == "定时":
        cron = trigger.get("cron")
        if not isinstance(cron, str) or len(cron.split()) != 5 or not croniter.is_valid(cron):
            raise unavailable("定时表达式必须为有效的五段cron")
        if re.search(r"(?<![A-Za-z])[rh](?=\W|$)", cron, re.IGNORECASE):
            raise unavailable("定时表达式不能包含随机或散列占位符")
        try:
            croniter(cron, now().astimezone(zone)).get_next(datetime)
        except (CroniterBadDateError, CroniterBadCronError, ValueError, OverflowError):
            raise unavailable("定时表达式没有可计算的后续执行时间") from None
        catchup = trigger.get("catchupMinutes", 0)
        if type(catchup) is not int or not 0 <= catchup <= 1440:
            raise unavailable("重启补偿范围须为0至1440分钟")
    elif not isinstance(trigger.get("eventId"), str) or not trigger["eventId"]:
        raise unavailable("请选择订阅事件")


async def validate_definition(session, user, definition):
    from app.modules.automation.rule_binding import validate_binding
    from app.modules.qa.rule_goal_binding import validate_rule_goal_binding

    await validate_binding(session, user, definition)
    await validate_rule_goal_binding(session, user, definition)
    if definition.get("output") == "通知":
        from app.modules.dynamic.rule_notifications import validate_rule_notification
        await validate_rule_notification(session, definition)
    obj = await session.scalar(
        select(ObjectType).where(
            ObjectType.code == definition["objKind"], ObjectType.status == ObjectStatus.published
        )
    )
    if obj is None:
        raise unavailable("规则对象必须是已发布的真实对象")
    trigger = definition["trigger"]
    validate_trigger(trigger)
    if trigger.get("collection") is not None:
        from app.modules.delivery.collections import target
        await target(session, user, trigger["collection"], obj.code)
    if trigger["kind"] == "事件":
        event = await session.scalar(
            select(EventType).where(
                EventType.code == trigger["eventId"], EventType.retired_release_id.is_(None)
            )
        )
        if event is None or event.obj_kind != obj.code or event.status.value == "草稿":
            raise unavailable("事件必须已发布且绑定所选对象")
    if trigger.get("enabled"):
        actor = await resolve_user(session, trigger.get("runAsUserId") or user.id)
        for page in ("rules", "alerts"):
            check_func(actor, page, "manage")
        if trigger.get("collection") is not None:
            await target(session, actor, trigger["collection"], obj.code)
        if trigger["kind"] == "事件":
            check_func(actor, "event-types", "manage")
        missing = [name for name in ("conds", "expr") if not definition.get(name)]
        if missing:
            raise AppError(
                f"启用规则缺少 {', '.join(missing)}；请在规则草稿中补齐上述缺失项后重新提交",
                code="RULE_EVALUATION_UNAVAILABLE", status_code=422, details={"paths": missing},
            )
        if not definition.get("dedupe") or not re.fullmatch(
            r"不重复|[1-9]\d*\s*(秒|分钟|小时|天)", definition.get("cooldown", "")
        ):
            raise unavailable("启用规则需要明确去重字段和冷却时间")
        if trigger["kind"] == "事件":
            from app.modules.dynamic.event_rule_runtime import dedupe_source
            from app.modules.event.payload_schema import field_paths

            labels = field_paths(event.payload or [])
            for token in definition["dedupe"].split("+"):
                dedupe_source(token.strip(), obj.display_name, labels)
    tree = parse_expression(definition.get("expr", ""))
    from app.modules.semantics.contracts import expand_rule
    tree = await expand_rule(session, tree, obj, user)
    from app.modules.dynamic.metric_rules import validate_metric_calls
    tree = await validate_metric_calls(session, user, tree, obj)
    from app.modules.dynamic.rule_functions import bind_rule_functions
    await bind_rule_functions(session, user, tree)
    if any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "related" for n in ast.walk(tree)):
        from app.modules.integration.action_edits import object_binding
        from app.modules.dynamic.rule_relations import bind_rule_relations
        bound_obj, gov = await object_binding(session, obj.code)
        await bind_rule_relations(session, user, tree, bound_obj, gov)
