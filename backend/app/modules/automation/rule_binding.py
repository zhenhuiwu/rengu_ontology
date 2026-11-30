"""Rules trigger one immutable workflow run using explicit, typed event bindings."""

import hashlib
import json

from sqlalchemy import select

from app.common.ontology import uses_unscoped_identity
from app.modules.automation.plan import Binding, Plan, resolve
from app.modules.automation.service import definition, invalid, start, validate_targets


async def validate_binding(session, user, rule):
    if not isinstance(rule, dict):
        raise invalid("规则触发定义必须是对象")
    trigger = rule.get("trigger")
    if trigger is None:
        trigger = {}
    if not isinstance(trigger, dict):
        raise invalid("规则触发定义必须是对象")
    config = trigger.get("automation")
    if config is None:
        config = {}
    if not isinstance(config, dict) or type(config.get("enabled", False)) is not bool:
        raise invalid("流程触发配置必须包含明确的启用状态")
    if not config.get("enabled"):
        return
    auto_stage = rule.get("autoStage")
    if auto_stage is None:
        auto_stage = {}
    if not isinstance(auto_stage, dict):
        raise invalid("规则单动作配置必须是对象")
    if auto_stage.get("enabled"):
        raise invalid("同一规则不能同时启用单动作与多步流程，以免重复执行")
    ai_goal = trigger.get("aiGoal")
    if isinstance(ai_goal, dict) and ai_goal.get("enabled"):
        raise invalid("同一规则不能同时启用多步流程与 AI 目标，以免重复执行")
    if (
        not isinstance(config.get("id"), str)
        or not 0 < len(config["id"]) <= 64
        or type(config.get("version")) is not int
        or config["version"] < 1
    ):
        raise invalid("请选择流程及固定版本")
    flow = await definition(session, config["id"])
    if not flow.enabled or flow.version != config["version"]:
        raise invalid("所选流程已停用或版本变化，请重新选择", "AUTOMATION_VERSION_CHANGED")
    try:
        plan = Plan.model_validate(flow.definition)
    except ValueError:
        raise invalid("所选流程定义无法核验，请重新保存有效的固定版本流程") from None
    await validate_targets(session, user, plan)
    fields = {item.api: item for item in plan.inputs}
    inputs = config.get("inputs")
    if (
        not isinstance(inputs, dict)
        or set(inputs) - fields.keys()
        or any(f.required and f.api not in inputs for f in plan.inputs)
    ):
        raise invalid("流程输入映射缺少必填项或引用了未定义的输入")
    allowed = {"objectId", "objectKind", "ruleId", "ruleVersion", "alertId"}
    if trigger.get("kind") == "事件":
        from app.modules.event.models import EventType
        from app.modules.event.payload_schema import field_paths

        event = await session.scalar(select(EventType).where(EventType.code == trigger.get("eventId")))
        if event:
            allowed.add("eventId")
            allowed.update(f"payload.{path}" for path in field_paths(event.payload or []))
    types = {
        "string": (str,),
        "integer": (int,),
        "number": (int, float),
        "boolean": (bool,),
        "object": (dict,),
        "array": (list,),
    }
    for key, raw in inputs.items():
        try:
            binding = Binding.model_validate(raw)
        except ValueError:
            raise invalid("流程输入映射格式不正确，请选择有效的固定值或上下文路径") from None
        if binding.source not in ("context", "literal") or (
            binding.source == "context" and binding.path not in allowed
        ):
            raise invalid("规则流程输入只能来自固定值或当前对象、当前事件的已声明字段")
        if binding.source == "literal" and type(binding.value) not in types[fields[key].type]:
            raise invalid(f"流程输入「{fields[key].name}」固定值类型不正确")


async def start_from_rule(session, user, rule, event, alert, *, origin):
    await validate_binding(session, user, {"trigger": rule.trigger, "autoStage": rule.auto_stage})
    config = (rule.trigger or {}).get("automation") or {}
    if not config.get("enabled"):
        return {}
    if not isinstance(origin, dict) or not isinstance(origin.get("kind"), str) or not origin["kind"]:
        raise invalid("流程触发来源缺少明确的类型")
    context = {
        "kind": origin["kind"],
        "ruleId": rule.code,
        "ruleVersion": rule.version,
        "alertId": alert.code,
        "objectId": event.object_id,
        "objectKind": event.obj_kind,
        "payload": event.payload or {},
        **origin,
    }
    from app.modules.machine.principal import actor_of
    from app.modules.dynamic.sections import rule_def

    context["hitCode"] = alert.hit_code
    context["runAsActor"] = actor_of(user)
    if origin.get("goalRuntime"):
        context["goalRuntime"] = origin["goalRuntime"]
    context["ruleBinding"] = json.loads(json.dumps(config))
    current = rule_def(rule, None)
    context["ruleSnapshot"] = {
        key: current[key]
        for key in ("version", "objKind", "expr", "conds", "logic", "trigger", "autoStage", "output", "level")
    }
    if getattr(event, "code", None):
        context["eventId"] = event.code
    elif origin.get("eventCode"):
        context["eventId"] = origin["eventCode"]
    try:
        values = {
            key: resolve(Binding.model_validate(binding), {"context": context})
            for key, binding in config["inputs"].items()
        }
    except (ValueError, KeyError, TypeError, IndexError):
        raise invalid("流程输入来源尚无可用值或映射无效，请核对当前事件与输入定义") from None
    run = await start(
        session,
        user,
        config["id"],
        config["version"],
        values,
        f"rule:{rule.code}:{rule.version}:{alert.code}:{config['id']}",
        origin=context,
    )
    return {"automationRunId": run.code, "automationStatus": run.state}


async def validate_rule_action(session, action, proof):
    """A real flow step proves rule origin; review JSON alone never authorizes dispatch."""
    from app.common.auth import check_func
    from app.modules.dynamic.models import Alert, SourceType
    from app.modules.dynamic.rules_models import HitResult, Rule, RuleHit, RuleScheduleRun, RuleStatus
    from app.modules.dynamic.rule_dispatch_guard import rejected
    from app.modules.dynamic.sections import rule_def
    from app.modules.machine.principal import actor_of
    from app.modules.versioning.models import OntologyRelease

    flow, step, owner = proof["run"], proof["step"], proof["user"]
    origin = flow.origin
    if not origin.get("ruleId"):
        if action.source_type == SourceType.rule:
            raise rejected("RULE_ACTION_ORIGIN_INVALID", "手动流程不能借用规则动作来源")
        return None
    if (
        action.source_type != SourceType.rule
        or action.rule_code != origin.get("ruleId")
        or str(action.rule_version).removeprefix("v") != str(origin.get("ruleVersion"))
        or origin.get("runAsActor", flow.actor) != flow.actor
        or actor_of(owner) != flow.actor
    ):
        raise rejected("RULE_ACTION_ORIGIN_INVALID", "流程与动作的规则身份不一致")
    check_func(owner, "rules", "manage")
    rule = await session.scalar(select(Rule).where(Rule.code == origin["ruleId"]))
    if rule is None or rule.status != RuleStatus.published or rule.version != origin.get("ruleVersion"):
        raise rejected("RULE_ACTION_SOURCE_CHANGED", "流程来源规则已停用或版本变化")
    trigger = rule.trigger
    config = trigger.get("automation") if isinstance(trigger, dict) else None
    single = rule.auto_stage
    if (
        not isinstance(config, dict)
        or config.get("enabled") is not True
        or not trigger.get("enabled", trigger.get("kind") == "事件")
        or config.get("id") != flow.definition.get("code")
        or config.get("version") != flow.version
        or single is not None and not isinstance(single, dict)
        or isinstance(single, dict) and single.get("enabled")
        or trigger.get("runAsUserId") != owner.id
    ):
        raise rejected("RULE_ACTION_SOURCE_CHANGED", "当前规则不再授权此流程固定版本或执行身份")
    alert = await session.scalar(select(Alert).where(Alert.code == origin.get("alertId")))
    hit = await session.scalar(select(RuleHit).where(RuleHit.code == alert.hit_code)) if alert else None
    source_target = (origin.get("objectKind"), origin.get("objectId"))
    if (
        alert is None
        or hit is None
        or alert.deleted_at is not None
        or hit.is_seed
        or alert.rule_code != rule.code
        or str(alert.rule_version).removeprefix("v") != str(rule.version)
        or hit.rule_id != rule.id
        or hit.rule_version != rule.version
        or hit.alert_id != alert.id
        or hit.result != HitResult.alert
        or alert.ontology_id != flow.ontology_id
        or hit.ontology_id != flow.ontology_id
        or origin.get("hitCode", hit.code) != hit.code
        or (hit.obj_kind, hit.obj_id) != source_target
        or (alert.obj_kind, alert.obj_id) != source_target
        or rule.obj_kind != source_target[0]
        or flow.actor not in (alert.created_by, f"api:{alert.created_by}")
        or flow.actor not in (hit.created_by, f"api:{hit.created_by}")
    ):
        raise rejected("RULE_ACTION_ORIGIN_INVALID", "流程缺少匹配的真实原始命中与告警")
    from app.modules.dynamic.row_scope import visible_references

    if source_target not in await visible_references(session, owner, {source_target}):
        raise rejected("RULE_ACTION_SOURCE_FORBIDDEN", "原规则对象已不可见，未发送流程动作")
    event, snapshot = None, None
    context = {
        "kind": origin.get("kind"),
        "ruleId": rule.code,
        "ruleVersion": rule.version,
        "alertId": alert.code,
        "objectId": hit.obj_id,
        "objectKind": hit.obj_kind,
        "payload": {},
    }
    if origin.get("kind") == "event":
        from app.modules.event.models import Event
        from app.modules.event.schemas import FieldOut
        from app.modules.event.ingress import validate_fields
        from app.modules.event.simulation import filter_matches

        check_func(owner, "event-types", "manage")
        event = await session.scalar(select(Event).where(Event.code == origin.get("eventId")))
        if (
            event is None
            or event.ontology_id != flow.ontology_id
            or event.is_seed
            or event.is_test
            or not isinstance(event.payload, dict)
            or not isinstance(event.definition_snapshot, dict)
            or (event.obj_kind, event.object_id) != source_target
            or trigger.get("kind") != "事件"
            or trigger.get("eventId") != event.definition_snapshot.get("id")
            or origin.get("eventCode", event.code) != event.code
            or json.dumps(origin.get("payload"), sort_keys=True) != json.dumps(event.payload, sort_keys=True)
        ):
            raise rejected("RULE_ACTION_ORIGIN_INVALID", "流程与原始事件或载荷不一致")
        release = await session.get(OntologyRelease, event.release_id)
        snapshot = release.snapshot if release else None
        if (
            not isinstance(snapshot, dict)
            or not isinstance(snapshot.get("eventTypes"), dict)
            or not isinstance(snapshot.get("rules"), dict)
            or snapshot["eventTypes"].get(event.definition_snapshot.get("id"))
            != event.definition_snapshot
        ):
            raise rejected("RULE_ACTION_ORIGIN_INVALID", "原始事件固定发布定义不可用")
        bound = snapshot.get("rules", {}).get(rule.code)
        identity = f"{event.code}\0{rule.code}"
        if not uses_unscoped_identity(event.ontology_id):
            identity = f"{event.ontology_id}\0{identity}"
        expected_hit = "RH-" + hashlib.sha256(identity.encode()).hexdigest()[:60]
        fields = [FieldOut.model_validate(field) for field in event.definition_snapshot.get("payload", [])]
        validate_fields(fields, event.payload)
        from app.modules.governance.dynamic_guard import event_payload

        await event_payload(session, owner, event)
        if not filter_matches(trigger.get("filter") or "全部", fields, event.payload):
            raise rejected("RULE_ACTION_PREDICATE_CHANGED", "原事件不再匹配当前触发过滤条件")
        context.update(payload=event.payload, eventId=event.code, eventCode=event.code)
    elif origin.get("kind") == "schedule":
        source = await session.get(RuleScheduleRun, origin.get("scheduleRunId"))
        if (
            source is None
            or source.rule_id != rule.id
            or source.rule_version != rule.version
            or source.ontology_id != flow.ontology_id
            or trigger.get("kind") != "定时"
        ):
            raise rejected("RULE_ACTION_ORIGIN_INVALID", "流程与原始定时运行不一致")
        bound = source.definition
        identity = f"schedule\0{source.ontology_id}\0{rule.id}\0{source.rule_version}\0{source.scheduled_at.isoformat()}\0{hit.obj_id}"
        expected_hit = "RH-" + hashlib.sha256(identity.encode()).hexdigest()[:60]
        context["scheduleRunId"] = source.id
    else:
        raise rejected("RULE_ACTION_ORIGIN_MISSING", "流程缺少原始事件或定时运行")
    current = rule_def(rule, None)
    keys = ("version", "objKind", "expr", "conds", "logic", "trigger", "autoStage", "output", "level")
    frozen = {key: current[key] for key in keys}
    if (
        hit.code != expected_hit
        or not isinstance(bound, dict)
        or any(bound.get(key) != current[key] for key in keys)
        or origin.get("ruleBinding", config) != config
        or origin.get("ruleSnapshot", frozen) != frozen
    ):
        raise rejected("RULE_ACTION_SOURCE_CHANGED", "冻结来源与当前规则或流程绑定不一致，需重新发起新事件")
    from app.modules.automation.plan import validate_inputs

    try:
        values = {
            key: resolve(Binding.model_validate(value), {"context": context})
            for key, value in config["inputs"].items()
        }
        validate_inputs(proof["plan"], values)
        if json.dumps(values, sort_keys=True) != json.dumps(flow.inputs, sort_keys=True):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise rejected("RULE_ACTION_ORIGIN_INVALID", "流程冻结输入与原始触发绑定不一致") from None
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity as resource_identity

    await enforce(session, owner, [resource_identity("rule", rule.code)], "execute", unmasked=True)
    if step.phase == "forward":
        from app.modules.dynamic.rule_runtime import evaluate_target
        from app.modules.action.condition_expr import Unavailable

        try:
            matched = await evaluate_target(
                session, owner, current, hit.obj_id, event=event, snapshot=snapshot
            )
        except Unavailable:
            raise rejected("RULE_ACTION_RECHECK_UNAVAILABLE", "原规则对象条件当前无法核验") from None
        if not matched:
            raise rejected("RULE_ACTION_PREDICATE_CHANGED", "原规则对象条件当前已不满足")
    return None
