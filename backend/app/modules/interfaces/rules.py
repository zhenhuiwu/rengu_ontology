"""Compile shared rule contracts into existing concrete-object rule execution."""

import hashlib
import json
import keyword
import math
from copy import deepcopy
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, model_validator
from sqlalchemy import func, select

from app.common.auth import CurrentUserDep, check_func, require_func
from app.common.context import ViewContextDep
from app.common.ontology import require_ontology_id
from app.core.clock import now
from app.core.errors import AppError, NotFound
from app.core.schema import ApiModel
from app.db.session import SessionDep
from app.modules.dynamic.models import AlertLevel
from app.modules.dynamic.rule_editor import interface_rule_origin, validate_definition
from app.modules.dynamic.rule_runtime import parse_expression
from app.modules.dynamic.rules_models import Rule, RuleDraft, RuleOutput, RuleStatus, RuleVersion
from app.modules.dynamic.rules_schemas import AutoStageIn, RuleNotificationIn
from app.modules.dynamic.sections import rule_def
from app.modules.event.models import EventSubscription, EventType, EventTypeVersion, SubscriberKind, SubscriberStatus
from app.modules.interfaces.models import SharedProperty
from app.modules.static.models import ObjectStatus, ObjectType


router = APIRouter(tags=["interface-rules"])
OPS = {"=": "==", "!=": "!=", "≠": "!=", "<": "<", ">": ">", "≤": "<=", "≥": ">=", "<=": "<=", ">=": ">="}
EVENT_CHANGES = "interface_rule_event_changes"


def invalid(message, *, status=422):
    return AppError(message, code="INTERFACE_RULE_INVALID", status_code=status)


class ConditionIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    property_id: str = Field(min_length=1, max_length=64)
    op: Literal["=", "!=", "≠", "<", ">", "≤", "≥", "<=", ">="]
    value: StrictStr | StrictBool | StrictInt | StrictFloat | None


class TriggerIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["手动", "定时", "事件"] = "手动"
    cron: str | None = Field(None, max_length=128)
    timezone: str = Field("Asia/Shanghai", max_length=64)
    catchup_minutes: int = Field(0, ge=0, le=1440, strict=True)
    events: dict[str, str] = Field(default_factory=dict, max_length=100)
    notification: RuleNotificationIn | None = None


class BindingIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    action_type_id: str | None = Field(None, max_length=64)
    auto_stage: AutoStageIn | None = None


class TemplateIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    interface_lock_version: int = Field(ge=1, strict=True)
    id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")
    name: str = Field(min_length=1, max_length=120)
    description: str = Field("", max_length=4000)
    logic: Literal["且", "或"] = "且"
    conditions: list[ConditionIn] = Field(min_length=1, max_length=40)
    trigger: TriggerIn = Field(default_factory=TriggerIn)
    output: Literal["告警", "通知"] = "告警"
    level: Literal["高", "中", "低"] = "中"
    dedupe: str | None = Field(None, max_length=200)
    cooldown: str = Field("不重复", max_length=64)
    enabled: StrictBool = False
    bindings: dict[str, BindingIn] = Field(default_factory=dict, max_length=100)

    @model_validator(mode="after")
    def json_contract(self):
        from app.modules.static.schemas import ItemIn
        if not self.name.strip():
            raise ValueError("规则名称不能为空")
        json.dumps(self.model_dump(mode="json"), allow_nan=False)
        ItemIn.jsonb_text(self.model_dump(mode="json"))
        return self


def template_data(body):
    return body.model_dump(by_alias=True, exclude={"interface_lock_version"})


def parsed_template(value):
    data = {key: value[key] for key in value if key != "compiledRules"}
    data["interfaceLockVersion"] = 1
    return TemplateIn.model_validate(data)


def concrete_rule_id(interface_id, template_id, object_type):
    identity = json.dumps([interface_id, template_id, object_type], ensure_ascii=False)
    return "IR-" + hashlib.sha256(identity.encode()).hexdigest()[:29]


def condition_value(condition, shared_type):
    from app.modules.interfaces.service import canonical_type

    value, kind = condition.value, canonical_type(shared_type)
    if value is None:
        if condition.op not in ("=", "!=", "≠"):
            raise invalid("空值只支持等于或不等于")
        return value
    if type(value) is float and not math.isfinite(value):
        raise invalid("规则阈值必须为有限数值")
    if kind in ("date", "datetime"):
        from app.modules.qa.explore_api import _bound
        if not isinstance(value, str):
            raise invalid("日期条件需要ISO日期或日期时间")
        _bound(value, "timestamp" if kind == "datetime" else "date", False, condition.property_id)
        return value
    if kind in ("integer", "int", "long"):
        valid = type(value) is int
    elif kind in ("number", "decimal", "float", "double"):
        valid = type(value) in (int, float)
    elif kind in ("boolean", "bool"):
        valid = type(value) is bool
    elif kind == "string":
        valid = type(value) is str
    else:
        valid = False
    if not valid:
        raise invalid("规则阈值必须是匹配共享属性类型的JSON标量")
    if condition.op not in ("=", "!=", "≠") and type(value) not in (int, float):
        raise invalid("顺序比较只支持数值共享属性")
    if isinstance(value, str) and len(value) > 500:
        raise invalid("规则阈值不能超过500字")
    return value


async def rule_contract(session, row):
    from app.modules.interfaces.inheritance import resolved_slots
    ids = [item["propertyId"] for item in await resolved_slots(session, row)]
    shared = {prop.code: prop for prop in await session.scalars(select(SharedProperty).where(
        SharedProperty.ontology_id == require_ontology_id(session), SharedProperty.code.in_(ids)))}
    return shared


async def validate_interface_rules(session, row):
    """Called after the interface service validates the explicit implementation mapping."""
    shared = await rule_contract(session, row)
    seen = set()
    from app.modules.interfaces.inheritance import resolved_members
    implementations = await resolved_members(session, row)
    objects = {item["objectType"] for item in implementations}
    for value in row.rules or []:
        template = parsed_template(value)
        if template.id in seen:
            raise invalid("公共规则编号不能重复")
        seen.add(template.id)
        if not set(template.bindings) <= objects:
            raise invalid("动作绑定只能选择接口已声明的对象实现")
        if template.trigger.kind == "事件" and set(template.trigger.events) != objects:
            raise invalid("事件规则必须为每种对象实现显式选择事件，移除实现前请同步更新事件映射")
        for condition in template.conditions:
            if condition.property_id not in shared:
                raise invalid("规则引用的共享属性不在当前接口合同中")
            condition_value(condition, shared[condition.property_id].type)
        for implementation in implementations:
            if any(not implementation["mapping"].get(condition.property_id) for condition in template.conditions):
                raise invalid("规则引用的共享属性必须在每种对象实现中有明确映射")


def compile_conditions(template, obj, implementation, shared):
    conditions, expressions = [], []
    for condition in template.conditions:
        api = implementation["mapping"][condition.property_id]
        props = [prop for prop in obj.properties if prop.api_name == api]
        if len(props) != 1 or not obj.api_name.isidentifier() or keyword.iskeyword(obj.api_name) or not api.isidentifier() or keyword.iskeyword(api):
            raise invalid("共享属性映射没有唯一、可执行的对象属性API名称")
        prop = props[0]
        if prop.is_sensitive or prop.visibility == "hidden" or prop.transform:
            raise invalid("公共规则不能读取敏感、隐藏或转换尚未绑定的属性")
        value = condition_value(condition, shared[condition.property_id].type)
        reference = f"{obj.api_name}.{api}"
        from app.modules.interfaces.service import canonical_type
        if canonical_type(shared[condition.property_id].type) in ("date", "datetime"):
            from app.modules.qa.explore_api import _bound
            from app.modules.dynamic.rule_runtime import date_number
            date_type = "timestamp" if canonical_type(shared[condition.property_id].type) == "datetime" else "date"
            numeric = date_number(_bound(value, date_type, False, condition.property_id)[0])
            reference = f"date_value({reference})"
            expressions.append(f"({reference} {OPS[condition.op]} {numeric!r})")
        else:
            expressions.append(f"({reference} {OPS[condition.op]} {value!r})")
        conditions.append({"field": prop.display_name, "expression": reference, "op": condition.op,
                           "value": json.dumps(value, ensure_ascii=False, allow_nan=False)})
    expression = (" AND " if template.logic == "且" else " OR ").join(expressions)
    parse_expression(expression)
    return conditions, expression


async def action_binding(session, user, template, object_type, event):
    """Reuse the native parameter and mapping validators without creating a draft."""
    from app.modules.action.checker import param_valid
    from app.modules.action.models import ActionType, TypeStatus
    from app.modules.dynamic.catalog import get_catalog
    from app.modules.dynamic.rule_mapping import mapping_sources

    binding = template.bindings.get(object_type)
    stage = binding.auto_stage if binding and binding.auto_stage else AutoStageIn(enabled=False)
    action_code = (binding.action_type_id if binding else None) or stage.action_type_id
    if binding and binding.action_type_id and stage.action_type_id and binding.action_type_id != stage.action_type_id:
        raise invalid("动作绑定与自动暂存的动作类型不一致")
    action = await session.scalar(select(ActionType).where(ActionType.ontology_id == require_ontology_id(session), ActionType.code == action_code)) if action_code else None
    if action_code and (action is None or action.target_kind != object_type or action.status == TypeStatus.draft or action.retired_release_id is not None):
        raise invalid("动作类型必须已发布且绑定当前具体对象")
    if stage.enabled:
        check_func(user, "action-center", "manage")
        if action is None or not stage.confirmer:
            raise invalid("自动暂存需要明确动作类型、确认人和参数映射")
    if stage.confirmer and (await get_catalog(session, user)).person(stage.confirmer) is None:
        raise invalid("确认人不能定位唯一在用用户")
    params = {param.name: param for param in action.params} if action else {}
    sources = mapping_sources(event.payload if event else ())
    seen = set()
    for mapping in stage.mapping:
        if mapping.param not in params or mapping.param in seen:
            raise invalid("动作参数不存在或映射重复")
        seen.add(mapping.param)
        if mapping.from_ and mapping.from_ not in sources and not mapping.from_.startswith("固定值："):
            raise invalid("动作参数来源不在原生规则可选列表")
        if mapping.from_ == "固定值" and not param_valid(params[mapping.param].type, mapping.value):
            raise invalid("动作固定值类型不匹配")
    if stage.enabled and any(param.required and param.name not in {mapping.param for mapping in stage.mapping if mapping.from_} for param in params.values()):
        raise invalid("自动暂存动作缺少必填参数映射")
    auto = stage.model_dump(by_alias=True, exclude_none=True)
    auto["actionTypeId"] = action_code or ""
    auto["mapping"] = [item.model_dump(by_alias=True, exclude_unset=True) for item in stage.mapping]
    return action, auto


async def sync_event_subscription(session, rule, event, user):
    subscriptions = list(await session.scalars(select(EventSubscription).where(
        EventSubscription.ontology_id == require_ontology_id(session), EventSubscription.rule_code == rule.code)))
    enabled = event is not None and rule.status != RuleStatus.disabled and rule.trigger.get("enabled") is True
    then_text = "通知负责人" if rule.output == RuleOutput.notify else "生成告警"
    target = None
    for subscription in subscriptions:
        if subscription.name != rule.code:
            if enabled:
                raise invalid("生成规则已有其他事件订阅，不能自动覆盖，请先核对事件配置", status=409)
            continue
        status = SubscriberStatus.enabled if enabled and subscription.event_type_id == event.id else SubscriberStatus.disabled
        current_target = event is not None and subscription.event_type_id == event.id
        if subscription.status != status or (current_target and subscription.then_text != then_text):
            check_func(user, "event-types", "manage")
            subscription.status = status
            if current_target:
                subscription.then_text = then_text
            await session.flush()
            event_type = await session.get(EventType, subscription.event_type_id)
            await session.refresh(event_type, ["subscribers"])
            session.info.setdefault(EVENT_CHANGES, set()).add(event_type.id)
        if event and subscription.event_type_id == event.id:
            target = subscription
    if enabled and target is None:
        check_func(user, "event-types", "manage")
        if any(subscription.name == rule.code for subscription in event.subscribers):
            raise invalid("事件订阅名称已被其他配置使用", status=409)
        event.subscribers.append(EventSubscription(
            seq=max((item.seq for item in event.subscribers), default=0) + 1,
            kind=SubscriberKind.rule, name=rule.code, rule_code=rule.code,
            filter_text="全部", then_text=then_text, status=SubscriberStatus.enabled,
            weekly=0, is_seed=False, created_by=user.id,
        ))
        await session.flush()
        session.info.setdefault(EVENT_CHANGES, set()).add(event.id)


async def finish_interface_rule_events(session, user, release_ver, at):
    """One event definition version for all subscription changes in this publication."""
    from app.modules.event.sections import event_def
    for event_id in sorted(session.info.pop(EVENT_CHANGES, set())):
        event = await session.get(EventType, event_id)
        history = list(await session.scalars(select(EventTypeVersion.ver).where(EventTypeVersion.event_type_id == event.id)))
        versions = [int(value[1:]) for value in [event.version, *history]
                    if value.startswith("v") and value[1:].isdigit()]
        event.version = f"v{max(versions, default=0) + 1}"
        await session.refresh(event, ["subscribers"])
        session.add(EventTypeVersion(event_type_id=event.id, ver=event.version, release_ver=release_ver,
                                    at=at, by_name=user.name, change_note="同步共享接口公共规则订阅",
                                    definition=event_def(event), is_seed=False, created_by=user.id))
    await session.flush()


async def retire_generated_rule(session, rule, user):
    from app.modules.dynamic.scheduler import reset_cursor
    historical = await session.scalar(select(func.max(RuleVersion.version)).where(RuleVersion.rule_id == rule.id))
    rule.version = max(historical or 0, rule.version or 0) + 1
    rule.status = RuleStatus.disabled
    rule.trigger = {**(rule.trigger or {}), "enabled": False}
    rule.auto_stage = {**(rule.auto_stage or {}), "enabled": False}
    rule.published_by, rule.published_at = user.name, now()
    rule.change_note = "共享接口公共规则已移除，停用生成规则并保留历史"
    session.add(RuleVersion(rule_id=rule.id, version=rule.version, by=user.name, at=now(), change=rule.change_note))
    await reset_cursor(session, rule, now())
    await sync_event_subscription(session, rule, None, user)


async def sync_interface_rules(session, row, user):
    """Called inside the outer publication transaction; never appends its own release."""
    await validate_interface_rules(session, row)
    shared = await rule_contract(session, row)
    from app.modules.interfaces.inheritance import resolved_slots, resolved_members
    slots = await resolved_slots(session, row)
    implementations = await resolved_members(session, row)
    contract = {"properties": [{"id": key, "type": value.type, "unit": value.unit,
                                "required": next(item.get("required", False) for item in slots if item["propertyId"] == key)}
                                for key, value in sorted(shared.items())],
                "mapping": implementations}
    digest = hashlib.sha256(json.dumps(contract, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    existing = [rule for rule in await session.scalars(select(Rule).where(Rule.ontology_id == require_ontology_id(session)))
                if (interface_rule_origin(rule) or {}).get("interfaceId") == row.code]
    by_code, wanted, templates = {rule.code: rule for rule in existing}, set(), []
    for value in row.rules or []:
        template = parsed_template(value)
        compiled = []
        for implementation in implementations:
            object_type = implementation["objectType"]
            obj = await session.scalar(select(ObjectType).where(ObjectType.ontology_id == require_ontology_id(session), ObjectType.code == object_type, ObjectType.status == ObjectStatus.published))
            if obj is None or len(object_type) > 32:
                raise invalid("公共规则实现必须是已发布对象，且对象编号不超过32字")
            code = concrete_rule_id(row.code, template.id, object_type)
            rule = by_code.get(code)
            if rule is None:
                collision = await session.scalar(select(Rule).where(Rule.ontology_id == require_ontology_id(session), Rule.code == code))
                if collision is not None:
                    raise invalid("生成规则编号被其他定义占用", status=409)
            if rule and await session.scalar(select(RuleDraft.id).where(RuleDraft.rule_id == rule.id).limit(1)):
                raise invalid("生成规则存在旧草稿，请先处理后重试", status=409)
            conds, expression = compile_conditions(template, obj, implementation, shared)
            trigger = {**(rule.trigger or {})} if rule else {}
            trigger.pop("eventId", None)
            trigger.pop("cron", None)
            trigger.pop("notification", None)
            trigger.update(template.trigger.model_dump(by_alias=True, exclude_none=True, exclude={"events"}))
            trigger.update({"kind": "定时" if template.trigger.kind == "手动" else template.trigger.kind,
                            "enabled": template.enabled and template.trigger.kind != "手动",
                            "runAsUserId": (rule.trigger or {}).get("runAsUserId", user.id) if rule else user.id,
                            "interfaceOrigin": {"interfaceId": row.code, "ruleId": template.id,
                                                "contractVersion": digest, "mappingDigest": digest}})
            if template.trigger.kind == "手动":
                trigger["cron"] = "0 8 * * *"
            event = None
            if template.trigger.kind == "事件":
                event = await session.scalar(select(EventType).where(EventType.ontology_id == require_ontology_id(session), EventType.code == template.trigger.events[object_type]))
                trigger["eventId"] = template.trigger.events[object_type]
                trigger["filter"] = "全部"
            action, auto = await action_binding(session, user, template, object_type, event)
            definition = {"id": code, "name": f"{template.name} · {obj.display_name}"[:200],
                          "desc": template.description, "owner": rule.owner if rule else user.name,
                          "core": False, "objKind": object_type, "level": template.level, "output": template.output,
                          "status": RuleStatus.published.value if template.enabled else RuleStatus.disabled.value,
                          "conds": conds, "expr": expression, "logic": template.logic,
                          "trigger": trigger, "dedupe": template.dedupe or ("规则+事件ID" if event else f"规则+{obj.display_name}"),
                          "cooldown": template.cooldown, "autoStage": auto,
                          "actionTypeId": action.code if action else None}
            await validate_definition(session, user, definition)
            old = rule_def(rule, action.code if action else None) if rule else None
            changed = old is None or rule.version is None or any(old.get(key) != item for key, item in definition.items()) or rule.action_type_id != (action.id if action else None)
            if changed:
                check_func(user, "rules", "manage")
                if rule is None:
                    rule = Rule(code=code, is_seed=False, weekly=0, created_by=user.id)
                    session.add(rule)
                historical = await session.scalar(select(func.max(RuleVersion.version)).where(RuleVersion.rule_id == rule.id)) if rule.id else 0
                rule.version = max(historical or 0, rule.version or 0) + 1
                for key, attr in {"name": "name", "desc": "desc", "owner": "owner", "core": "core", "objKind": "obj_kind",
                                  "conds": "conds", "logic": "logic", "expr": "expr", "dedupe": "dedupe", "cooldown": "cooldown",
                                  "trigger": "trigger", "autoStage": "auto_stage"}.items():
                    setattr(rule, attr, definition[key])
                rule.status, rule.level, rule.output = RuleStatus(definition["status"]), AlertLevel(template.level), RuleOutput(template.output)
                rule.action_type_id = action.id if action else None
                rule.confirmer = auto.get("confirmer")
                rule.published_by, rule.published_at = user.name, now()
                rule.change_note = f"共享接口 {row.code} / 公共规则 {template.id} 同步"
                await session.flush()
                session.add(RuleVersion(rule_id=rule.id, version=rule.version, by=user.name, at=now(), change=rule.change_note))
                from app.modules.dynamic.scheduler import reset_cursor
                await reset_cursor(session, rule, now())
            await sync_event_subscription(session, rule, event, user)
            wanted.add(code)
            compiled.append({"objectType": object_type, "ruleId": code, "name": definition["name"]})
        templates.append({**template_data(template), "compiledRules": compiled})
    for rule in existing:
        if rule.code not in wanted and (rule.status != RuleStatus.disabled or rule.trigger.get("enabled") or (rule.auto_stage or {}).get("enabled")):
            check_func(user, "rules", "manage")
            await retire_generated_rule(session, rule, user)
    if row.rules != templates:
        row.rules = templates
    await session.flush()


async def locked_interface(session, user, interface_id, lock_version):
    from app.modules.interfaces.service import acquire_contract_lock, get_interface
    check_func(user, "rules", "manage")
    check_func(user, "object-types", "manage")
    check_func(user, "releases", "manage")
    await acquire_contract_lock(session, user)
    row = await get_interface(session, interface_id)
    if row.lock_version != lock_version:
        raise AppError("共享接口已发生变化，请刷新后重试", code="VERSION_CONFLICT", status_code=409)
    return row


@router.get("/object-interfaces/{interface_id}/rules", dependencies=[Depends(require_func("object-types", "view")), Depends(require_func("rules", "view"))])
async def list_interface_rules(interface_id: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    if ctx.ver:
        from app.modules.interfaces.history import interface_rules, load_snapshot
        return interface_rules(await load_snapshot(session, ctx.ver), interface_id)
    from app.modules.interfaces.service import get_interface
    row = await get_interface(session, interface_id)
    return {"items": row.rules or [], "interfaceLockVersion": row.lock_version}


async def save_template(session, user, interface_id, body, *, replace):
    from app.modules.interfaces.service import publish_contract_change
    row = await locked_interface(session, user, interface_id, body.interface_lock_version)
    values = deepcopy(row.rules or [])
    indices = [index for index, value in enumerate(values) if value["id"] == body.id]
    if replace and not indices:
        raise NotFound("公共规则不存在")
    if not replace and indices:
        raise invalid("公共规则编号已存在", status=409)
    if replace:
        values[indices[0]] = template_data(body)
    else:
        values.append(template_data(body))
    row.rules = values
    ver = await publish_contract_change(session, user, f"保存共享接口 {interface_id} 公共规则 {body.id}")
    return {"interfaceLockVersion": row.lock_version, "rule": next(value for value in row.rules if value["id"] == body.id), "ver": ver}


@router.post("/object-interfaces/{interface_id}/rules", status_code=201)
async def create_interface_rule(interface_id: str, body: TemplateIn, session: SessionDep, user: CurrentUserDep):
    return await save_template(session, user, interface_id, body, replace=False)


@router.put("/object-interfaces/{interface_id}/rules/{rule_id}")
async def update_interface_rule(interface_id: str, rule_id: str, body: TemplateIn, session: SessionDep, user: CurrentUserDep):
    if rule_id != body.id:
        raise invalid("路径与公共规则编号不一致")
    return await save_template(session, user, interface_id, body, replace=True)


@router.delete("/object-interfaces/{interface_id}/rules/{rule_id}")
async def delete_interface_rule(interface_id: str, rule_id: str, session: SessionDep, user: CurrentUserDep,
                                interface_lock_version: Annotated[int, Query(alias="interfaceLockVersion", ge=1)]):
    from app.modules.interfaces.service import publish_contract_change
    row = await locked_interface(session, user, interface_id, interface_lock_version)
    values = [value for value in row.rules or [] if value["id"] == rule_id]
    if not values:
        raise NotFound("公共规则不存在")
    row.rules = [value for value in row.rules if value["id"] != rule_id]
    ver = await publish_contract_change(session, user, f"删除共享接口 {interface_id} 公共规则 {rule_id}")
    return {"interfaceLockVersion": row.lock_version, "rule": values[0], "ver": ver}
