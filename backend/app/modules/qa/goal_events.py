"""Durable event-to-goal bindings; business outbox writes and goal receipts are never simulated."""

import json
import re
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import CroniterBadCronError, CroniterBadDateError, croniter
from sqlalchemy import and_, cast, exists, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB

from app.common.auth import check_func, resolve_user
from app.common.outbox import OutboxEvent, emit
from app.core.errors import AppError, Conflict, NotFound
from app.db.dialects import get_adapter
from app.modules.qa import goal_runtime, resource_catalog, task_service
from app.modules.qa.goal_acceptance import compare
from app.modules.qa.goal_contracts import GoalInput, TriggerInput
from app.modules.qa.goal_models import (
    GoalEventCursor,
    GoalEventSeen,
    GoalProfile,
    GoalTrigger,
    GoalTriggerReceipt,
)
from app.modules.qa.resource_catalog import digest
from app.modules.qa.task_models import QaTask

NATIVE = {
    "office.asset.changed": {
        "name": "办公资产发生变化",
        "object": "office.asset",
        "fields": {
            "name": "string",
            "kind": "string",
            "location": "string",
            "health": "string",
            "archived": "boolean",
            "version": "integer",
        },
    },
    "office.ticket.changed": {
        "name": "维修工单发生变化",
        "object": "office.ticket",
        "fields": {
            "assetId": "string",
            "status": "string",
            "assignee": "string",
            "priority": "string",
            "version": "integer",
        },
    },
}
PLACEHOLDER = re.compile(r"\$\{([A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*){0,5})\}")


async def initialize_cursors(session):
    from app.modules.event.models import Event

    for source, model in (("outbox", OutboxEvent), ("events", Event)):
        if await session.scalar(select(GoalEventCursor.id).where(GoalEventCursor.source == source)) is None:
            session.add(
                GoalEventCursor(source=source, last_id=await session.scalar(select(func.max(model.id))) or 0)
            )
    await session.flush()


async def emit_office(session, topic, object_id, payload, changed):
    if topic not in NATIVE:
        return
    from app.modules.semantics import service as conditions
    if await conditions.ready(session):
        settings = await session.scalar(select(GoalProfile))
        objects = (settings.definition if settings else {}).get("nativeObjects", {})
        code = objects.get("assets" if topic == "office.asset.changed" else "tickets")
        if code:
            await conditions.invalidate(session, code, object_id, list(changed) if changed else None, after=payload)
    if not changed:
        return
    origin = session.info.get("goal_event_origin") or {}
    body = {
        "objectType": NATIVE[topic]["object"],
        "objectId": object_id,
        "payload": payload,
        "changedFields": sorted(changed),
        "causeGoalId": origin.get("taskId"),
        "triggerChain": origin.get("triggerChain", []),
        "observedAt": task_service.now().isoformat(),
    }
    await emit(session, topic, body, event_id=f"{topic}:{object_id}:{payload['version']}")


async def event_schema(session, user, code, *, legacy_contract=None):
    check_func(user, "event-types", "view")
    from app.modules.event.models import EventType
    row = await session.scalar(select(EventType).where(EventType.code == code))
    if row is None and code in NATIVE:
        from app.modules.office import service as office

        if not await office.enabled(session):
            raise NotFound("当前空间没有此业务事件")
        value = {"id": code, "version": "native-v1", **NATIVE[code]}
        settings = await session.scalar(select(GoalProfile))
        if settings and settings.definition.get("nativeObjects"):
            key = "assets" if code == "office.asset.changed" else "tickets"
            mapped = settings.definition["nativeObjects"].get(key)
            if mapped and (legacy_contract is None or legacy_contract.get("object") == mapped):
                value["object"] = mapped
        return {**value, "fingerprint": digest(value), "native": True,
            "fieldLabels":{"name":"设备名称","kind":"设备类别","location":"办公位置","health":"设备状况",
                "archived":"是否归档","version":"记录版本","assetId":"设备编号","status":"工单状态",
                "assignee":"维修人","priority":"优先级"},
            "fieldOptions":{"health":[{"value":"unknown","label":"尚未确认"},{"value":"normal","label":"正常"},{"value":"fault","label":"故障"}],
                "priority":[{"value":"low","label":"低"},{"value":"normal","label":"普通"},{"value":"high","label":"高"}]}}
    from app.modules.versioning.repo import ReleaseRepo

    await resource_catalog.definition(session, user, "events", code)
    if row is None:
        raise NotFound("当前空间没有此业务事件")
    release = await ReleaseRepo(session).latest()
    raw = (release.snapshot or {}).get("eventTypes", {}).get(code) if release else None
    if not raw or raw.get("version") != row.version:
        raise Conflict("事件定义尚未进入当前正式发布", code="GOAL_EVENT_UNPUBLISHED")
    fields = {f["api"]: f["type"] for f in raw.get("payload", [])}
    return {
        "id": code,
        "version": row.version,
        "object": row.obj_kind,
        "fields": fields,
        "fingerprint": digest(raw),
        "native": False,
        "fieldLabels":{field["api"]:field.get("name") or field["api"] for field in raw.get("payload",[])},
    }


def path_value(value, path):
    for key in path.split("."):
        if not isinstance(value, dict) or key not in value:
            raise AppError("事件缺少模板引用字段", code="GOAL_EVENT_FIELD_MISSING", status_code=422)
        value = value[key]
    return value


def render(value, event, allowed):
    if isinstance(value, dict):
        return {k: render(v, event, allowed) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, event, allowed) for v in value]
    if not isinstance(value, str):
        return value
    refs = PLACEHOLDER.findall(value)
    if any(ref not in allowed for ref in refs):
        raise AppError("模板引用了未声明事件字段", code="GOAL_TEMPLATE_INVALID", status_code=422)
    match = PLACEHOLDER.fullmatch(value)
    if match:
        return deepcopy(path_value(event, match.group(1)))
    return PLACEHOLDER.sub(
        lambda m: (
            str(path_value(event, m.group(1))) if path_value(event, m.group(1)) is not None else "未提供"
        ),
        value,
    )


def allowed_fields(schema):
    return {"objectId", "objectType", *("payload." + name for name in schema["fields"])}


async def own(session, user, code, *, lock=False):
    check_func(user, "rules", "view")
    statement = select(GoalTrigger).where(GoalTrigger.code == code, GoalTrigger.owner_code == user.id)
    if lock:
        statement = statement.with_for_update()
    row = await session.scalar(statement.execution_options(populate_existing=True))
    if row is None:
        raise NotFound("触发绑定不存在或不属于当前账号")
    return row


SCHEDULE_EVENT_TYPE = "__schedule__"


def validate_schedule(cron: str | None, timezone: str) -> tuple[str, ZoneInfo]:
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise AppError("请选择有效时区", code="GOAL_SCHEDULE_INVALID", status_code=422) from None
    expr = (cron or "").strip()
    if len(expr.split()) != 5 or not croniter.is_valid(expr):
        raise AppError("定时表达式必须为有效的五段 cron（如 0 * * * *）", code="GOAL_SCHEDULE_INVALID", status_code=422)
    if re.search(r"(?<![A-Za-z])[rh](?=\W|$)", expr, re.IGNORECASE):
        raise AppError("定时表达式不能包含随机或散列占位符", code="GOAL_SCHEDULE_INVALID", status_code=422)
    try:
        croniter(expr, task_service.now().astimezone(zone)).get_next(datetime)
    except (CroniterBadDateError, CroniterBadCronError, ValueError, OverflowError):
        raise AppError("定时表达式没有可计算的后续执行时间", code="GOAL_SCHEDULE_INVALID", status_code=422) from None
    return expr, zone


def next_schedule_slot(cron: str, timezone: str, after: datetime) -> datetime:
    expr, zone = validate_schedule(cron, timezone)
    return croniter(expr, after.astimezone(zone)).get_next(datetime).astimezone(UTC)


def prev_schedule_slot(cron: str, timezone: str, at: datetime) -> datetime:
    expr, zone = validate_schedule(cron, timezone)
    return croniter(expr, (at + timedelta(microseconds=1)).astimezone(zone)).get_prev(datetime).astimezone(UTC)


def schedule_slot_expired(catchup_minutes: int, slot: datetime, at: datetime) -> bool:
    delay = at - slot
    return delay > timedelta(minutes=catchup_minutes) if catchup_minutes else delay >= timedelta(minutes=1)


def public(row):
    kind = (row.definition or {}).get("kind", "event")
    next_run_at = (
        (row.contract or {}).get("nextAt")
        if kind == "schedule" and row.enabled and row.retired_at is None
        else None
    )
    return {
        "id": row.code,
        "name": row.name,
        "kind": kind,
        "owner": row.owner_code,
        "eventType": row.event_type,
        "enabled": row.enabled,
        "version": row.lock_version,
        "nextRunAt": next_run_at,
        "definition": {**{k: v for k, v in row.definition.items() if k != "startIds"}, "enabled": row.enabled},
        "retired": row.retired_at is not None,
        "lastError": row.last_error,
    }


async def validate_event_trigger(session, user, body: TriggerInput, schema: dict) -> None:
    """Validate event-trigger businessKey, watchFields, filters (with payload./object. prefixes), and template placeholders."""
    template = body.template.model_dump(mode="json", by_alias=True)
    permitted = allowed_fields(schema)
    if body.business_key not in permitted:
        if body.business_key in schema["fields"]:
            raise AppError(
                f"业务标识 {body.business_key} 缺少前缀，请写为 payload.{body.business_key}",
                code="GOAL_TEMPLATE_INVALID",
                status_code=422,
            )
        raise AppError("业务标识须选择已声明事件字段（objectId 或 payload.<字段名>）", code="GOAL_TEMPLATE_INVALID", status_code=422)
    for field in body.watch_fields:
        if field not in schema["fields"]:
            raise AppError("监听字段不属于事件合同", code="GOAL_TEMPLATE_INVALID", status_code=422)
    if body.watch_fields and not schema["native"]:
        raise AppError(
            "此事件未声明逐字段变更证据，请用已声明的载荷字段筛选",
            code="GOAL_TEMPLATE_INVALID",
            status_code=422,
        )
    object_fields = schema["fields"]
    if any(field.startswith("object.") for field in body.filters) and not schema["native"]:
        obj_def = await resource_catalog.definition(session, user, "objects", schema["object"])
        object_fields = {p["api"]: p["type"] for p in obj_def["properties"]}
    for field, expected in body.filters.items():
        if not field.startswith("object.") and field not in permitted:
            if field in schema["fields"]:
                raise AppError(
                    f"事件载荷过滤字段 {field} 缺少前缀，请写为 payload.{field}",
                    code="GOAL_TEMPLATE_INVALID",
                    status_code=422,
                )
            raise AppError(
                f"触发条件引用了未声明字段 {field}（事件载荷字段须写为 payload.<字段名>，对象字段写为 object.<字段名>）",
                code="GOAL_TEMPLATE_INVALID",
                status_code=422,
            )
        if field.startswith("object.") and field[7:] not in object_fields:
            raise AppError("当前对象条件引用了不可读字段", code="GOAL_TEMPLATE_INVALID", status_code=422)
        condition = expected if isinstance(expected, dict) else {"op": "eq", "value": expected}
        if set(condition) != {"op", "value"} or condition["op"] not in (
            "eq",
            "ne",
            "gt",
            "gte",
            "lt",
            "lte",
            "isNull",
            "notNull",
            "between",
        ):
            raise AppError("触发比较条件无效", code="GOAL_TEMPLATE_INVALID", status_code=422)
        types = object_fields if field.startswith("object.") else schema["fields"]
        type_ = types.get(field.split(".", 1)[-1], "string")
        filter_val = condition["value"]
        values = filter_val if condition["op"] == "between" and isinstance(filter_val, list) else [filter_val]
        if filter_val is not None and (
            (
                type_ in ("integer", "int", "number", "decimal", "float", "整数", "数值", "小数")
                and any(type(v) not in (int, float) for v in values)
            )
            or (type_ in ("boolean", "bool", "布尔") and any(type(v) is not bool for v in values))
        ):
            raise AppError(
                "触发条件须保持声明的数值或布尔类型", code="GOAL_TEMPLATE_INVALID", status_code=422
            )
    for part in (
        template["mode"],
        template.get("deliverable"),
        *(s["objectType"] for s in template["scope"]),
        *(item[key] for item in template.get("requiredWork") or [] for key in ("kind", "resourceId", "version")),
    ):
        if isinstance(part, str) and PLACEHOLDER.search(part):
            raise AppError(
                "事件内容不能改变模式、目标类型或授权类别", code="GOAL_TEMPLATE_INVALID", status_code=422
            )
    # Validate all placeholder paths without inventing values for the future event.
    refs = PLACEHOLDER.findall(json.dumps(template, ensure_ascii=False))
    if set(refs) - permitted:
        raise AppError("目标模板引用了未声明事件字段", code="GOAL_TEMPLATE_INVALID", status_code=422)


async def save(session, user, value, *, key=None, code=None):
    from app.modules.event.models import Event

    check_func(user, "rules", "manage")
    await goal_runtime.profile(session, user)
    body = TriggerInput.model_validate(value)
    previous = await own(session, user, code) if code else None
    template = body.template.model_dump(mode="json", by_alias=True)
    if body.kind == "schedule":
        if body.interval_seconds is not None:
            validate_schedule("* * * * *", body.timezone)
            expr = None
        else:
            expr, _ = validate_schedule(body.cron, body.timezone)
        if PLACEHOLDER.findall(json.dumps(template, ensure_ascii=False)):
            raise AppError(
                "定时目标模板不能包含事件字段占位符", code="GOAL_TEMPLATE_INVALID", status_code=422
            )
        for scope in body.template.scope:
            await resource_catalog.definition(session, user, "objects", scope.object_type)
            if scope.collection:
                from app.modules.delivery.collections import target as validate_collection

                await validate_collection(session, user, scope.collection.model_dump(), scope.object_type)
        if body.interval_seconds is not None:
            next_at = (
                (task_service.now() + timedelta(seconds=body.interval_seconds)).isoformat()
                if body.enabled
                else None
            )
            schema = {
                "kind": "schedule",
                "intervalSeconds": body.interval_seconds,
                "timezone": body.timezone,
                "nextAt": next_at,
            }
        else:
            next_at = next_schedule_slot(expr, body.timezone, task_service.now()).isoformat() if body.enabled else None
            schema = {
                "kind": "schedule",
                "cron": expr,
                "timezone": body.timezone,
                "nextAt": next_at,
            }
        event_type = SCHEDULE_EVENT_TYPE
        definition = body.model_dump(mode="json", by_alias=True, exclude={"expected_version"})
        if expr is not None:
            definition["cron"] = expr
        definition["eventType"] = event_type
    else:
        schema = await event_schema(
            session,
            user,
            body.event_type,
            legacy_contract=previous.contract if previous and previous.contract.get("native") else None,
        )
        await validate_event_trigger(session, user, body, schema)
        event_type = body.event_type
        definition = body.model_dump(mode="json", by_alias=True, exclude={"expected_version"})
    if code is None:
        code = "GT-" + task_service.scoped_key(user.ontology_id, user.id, key)[:24]
        await get_adapter(session).xact_lock(session, "goal.trigger." + code)
        old = await session.scalar(select(GoalTrigger).where(GoalTrigger.code == code))
        if old:
            if {k: v for k, v in old.definition.items() if k != "startIds"} != definition:
                raise Conflict("原触发绑定创建请求内容已变化", code="IDEMPOTENCY_CONFLICT")
            return public(old)
        row = GoalTrigger(
            code=code,
            owner_code=user.id,
            created_by=user.id,
            name=body.name,
            event_type=event_type,
            enabled=body.enabled,
            definition={},
            contract={},
            created_at=task_service.now(),
        )
        session.add(row)
    else:
        row = await own(session, user, code, lock=True)
        if row.retired_at or row.lock_version != body.expected_version:
            raise Conflict("绑定已删除或版本变化", code="VERSION_CONFLICT")
    if body.kind == "event":
        definition["startIds"] = {
            "outbox": await session.scalar(select(func.max(OutboxEvent.id))) or 0,
            "events": await session.scalar(select(func.max(Event.id))) or 0,
        }
    row.name, row.enabled, row.event_type = body.name, body.enabled, event_type
    row.definition, row.contract, row.data_purpose, row.last_error = (
        definition,
        schema,
        session.info.get("data_purpose"),
        None,
    )
    await initialize_cursors(session)
    await session.flush()
    from app.modules.admin.repo import insert_audit

    await insert_audit(session, actor=f"{user.name}（{user.id}）", action="保存目标触发绑定",
                       target=row.code, ip="", created_by=user.id)
    return public(row)


async def listing(session, user, page=1, *, retired=False):
    check_func(user, "rules", "view")
    rows = select(GoalTrigger).where(GoalTrigger.owner_code == user.id,
        GoalTrigger.retired_at.is_not(None) if retired else GoalTrigger.retired_at.is_(None))
    total = await session.scalar(select(func.count()).select_from(rows.subquery()))
    items = await session.scalars(rows.order_by(GoalTrigger.id.desc()).offset((page - 1) * 20).limit(20))
    return {"items": [public(row) for row in items], "total": total, "page": page, "size": 20}


async def retire(session, user, code, version):
    check_func(user, "rules", "manage")
    row = await own(session, user, code, lock=True)
    if row.lock_version != version:
        raise Conflict("绑定版本已变化", code="VERSION_CONFLICT")
    row.enabled, row.retired_at = False, task_service.now()
    from app.modules.admin.repo import insert_audit

    await insert_audit(session, actor=f"{user.name}（{user.id}）", action="停止并删除目标触发绑定",
                       target=row.code, ip="", created_by=user.id)
    return {"retired": True, "historyRetained": True}


async def receipts(session, user, code, page=1):
    row = await own(session, user, code)
    statement = (
        select(GoalTriggerReceipt, QaTask.code)
        .outerjoin(QaTask, QaTask.id == GoalTriggerReceipt.task_id)
        .where(GoalTriggerReceipt.trigger_id == row.id)
    )
    total = await session.scalar(select(func.count()).select_from(statement.subquery()))
    items = await session.execute(
        statement.order_by(GoalTriggerReceipt.id.desc()).offset((page - 1) * 20).limit(20)
    )
    return {
        "items": [
            {
                "id": r.id,
                "eventId": r.event_key,
                "businessKey": r.business_key,
                "taskId": task,
                "state": r.state,
                "error": r.error,
                "createdAt": r.created_at.isoformat(),
            }
            for r, task in items
        ],
        "total": total,
        "page": page,
        "size": 20,
    }


async def current_object(session, user, event, fields=None):
    if event.get("source") == "outbox" and event["type"] in NATIVE and event["objectType"] == "office.asset":
        from app.modules.office import service as office
        from app.modules.office.models import OfficeAsset

        await office.authorize(session, user)
        row = await session.scalar(select(OfficeAsset).where(OfficeAsset.code == event["objectId"]))
        return {**office.asset_out(row), "health": getattr(row, "health", "unknown")} if row else {}
    if event.get("source") == "outbox" and event["type"] in NATIVE and event["objectType"] == "office.ticket":
        from app.modules.office import service as office
        from app.modules.office.models import OfficeAsset, OfficeTicket

        await office.authorize(session, user)
        pair = (
            await session.execute(
                select(OfficeTicket, OfficeAsset.code)
                .join(OfficeAsset)
                .where(OfficeTicket.code == event["objectId"])
            )
        ).first()
        return office.ticket_out(*pair) if pair else {}
    from app.modules.qa.goal_reads import objects

    definition = await resource_catalog.definition(session, user, "objects", event["objectType"])
    fields = fields or [p["api"] for p in definition["properties"] if p.get("pk") or p.get("title")]
    result = await objects(
        session, user, {"objectType": event["objectType"], "objectIds": [event["objectId"]], "fields": fields}
    )
    return result["rows"][0] if len(result["rows"]) == 1 else {}


async def _process(session, binding, event, receipt=None):
    await get_adapter(session).xact_lock(
        session, f"goal.trigger.business.{binding.id}.{digest(event['objectId'])}"
    )
    await session.refresh(binding, with_for_update=True)
    if receipt is None:
        receipt = await session.scalar(
            select(GoalTriggerReceipt).where(
                GoalTriggerReceipt.trigger_id == binding.id, GoalTriggerReceipt.event_key == event["key"]
            )
        )
        if receipt is not None:
            return receipt
        receipt = GoalTriggerReceipt(
            trigger_id=binding.id,
            event_key=event["key"],
            business_key=event["objectId"],
            state="received",
            payload=event,
            created_by=binding.owner_code,
            created_at=task_service.now(),
        )
        session.add(receipt)
        await session.flush()
    try:
        async with session.begin_nested():
            if binding.retired_at or not binding.enabled:
                receipt.state = "ignored_disabled"
                return receipt
            actor = await resolve_user(session, binding.owner_code)
            session.info["data_purpose"] = binding.data_purpose
            await goal_runtime.profile(session, actor)
            if event["source"] == "events":
                from app.modules.event.exceptions import authorize
                from app.modules.event.models import Event

                original = await session.get(Event, event["sequence"])
                if original is None:
                    raise NotFound("原事件记录不可查询")
                await authorize(session, actor, original)
            current = await event_schema(session, actor, binding.event_type,
                                         legacy_contract=binding.contract if binding.contract.get("native") else None)
            if (
                current["fingerprint"] != binding.contract["fingerprint"]
                or event.get("version") != binding.contract["version"]
            ):
                raise Conflict(
                    "事件定义已变化，请重新核对绑定；旧事件未按新定义重放", code="GOAL_EVENT_CHANGED"
                )
            if binding.code in event.get("triggerChain", []):
                receipt.state = "ignored_loop"
                return receipt
            definition = binding.definition
            data = {**event}
            business = path_value(data, definition["businessKey"])
            if type(business) not in (str, int) or not 1 <= len(str(business)) <= 256:
                raise AppError(
                    "业务标识必须是明确的文本或整数", code="GOAL_EVENT_KEY_INVALID", status_code=422
                )
            receipt.business_key = str(business)
            await get_adapter(session).xact_lock(
                session, f"goal.trigger.key.{binding.id}.{digest(str(business))}"
            )
            existing = await session.scalar(
                select(QaTask)
                .where(
                    QaTask.owner_code == actor.id,
                    QaTask.context["origin"]["triggerId"].as_string() == binding.code,
                    QaTask.context["origin"]["businessKey"].as_string() == str(business),
                    QaTask.state.not_in(("completed", "cancelled", "budget_exhausted")),
                )
                .order_by(QaTask.id.desc())
                .with_for_update()
                .limit(1)
            )
            if existing:
                await observe(session, existing, event)
                receipt.task_id, receipt.state = existing.id, "merged"
                return receipt
            if definition.get("watchFields") and not set(definition["watchFields"]) & set(
                event.get("changedFields", [])
            ):
                receipt.state = "ignored_fields"
                return receipt
            if any(key.startswith("object.") for key in definition["filters"]):
                data["object"] = await current_object(
                    session,
                    actor,
                    event,
                    [key[7:] for key in definition["filters"] if key.startswith("object.")],
                )
            for field, expected in definition["filters"].items():
                actual = path_value(data, field)
                condition = (
                    expected
                    if isinstance(expected, dict) and set(expected) == {"op", "value"}
                    else {"op": "eq", "value": expected}
                )
                if not compare(actual, condition["op"], condition["value"]):
                    receipt.state = "ignored_condition"
                    return receipt
            count = await session.scalar(
                select(func.count())
                .select_from(GoalTriggerReceipt)
                .where(
                    GoalTriggerReceipt.trigger_id == binding.id,
                    GoalTriggerReceipt.business_key == str(business),
                    GoalTriggerReceipt.state == "created",
                    GoalTriggerReceipt.created_at
                    >= task_service.now() - timedelta(seconds=definition["windowSeconds"]),
                )
            )
            if count >= definition["maxStartsPerWindow"]:
                raise Conflict(
                    "同一对象短时间反复触发，已停止新建目标，请检查循环或触发条件", code="GOAL_EVENT_RATE"
                )
            template = render(definition["template"], data, allowed_fields(binding.contract))
            spec = GoalInput.model_validate(template)
            origin = {
                "kind": "event",
                "triggerId": binding.code,
                "eventId": event["key"],
                "businessKey": str(business),
                "triggerChain": [*event.get("triggerChain", []), binding.code],
                "triggerVersion": binding.lock_version,
            }
            task, _ = await task_service.create(
                session,
                actor,
                spec.goal,
                None,
                digest([binding.code, event["key"]]),
                task_type="goal-agent-v1",
                runtime_goal=spec.model_dump(mode="json", by_alias=True, exclude={"goal"}),
                origin=origin,
            )
            await observe(session, task, event)
            receipt.task_id, receipt.state = task.id, "created"
            receipt.error, binding.last_error = None, None
            from app.modules.notifications import service as notifications
            from app.modules.qa.wakeup import notify_task

            await notifications.goal_triggered(
                session,
                actor.id,
                task.code,
                binding.name,
                spec.goal,
                event_key=event["key"],
            )
            notify_task(actor.ontology_id)
    except (AppError, ValueError, KeyError, TypeError) as error:
        receipt.state = "blocked"
        receipt.error = error.message if isinstance(error, AppError) else "事件内容与固定目标模板不匹配"
        binding.last_error = receipt.error
    return receipt


async def observe(session, task, event):
    if task.state in ("completed", "cancelled", "budget_exhausted") or event.get("causeGoalId") == task.code:
        return
    context = deepcopy(task.context)
    config = context["goalRuntime"]
    seen = {item["id"] for item in config.get("events", [])}
    if event["key"] in seen:
        return
    config["events"] = [
        *config.get("events", []),
        {
            "id": event["key"],
            "type": "dependency.changed" if event.get("dependencyOnly") else event["type"],
            "objectType": event["objectType"],
            "objectId": None if event.get("dependencyOnly") else event["objectId"],
            "at": event["at"],
        },
    ][-20:]
    config["eventCount"] = config.get("eventCount", 0) + 1
    config["eventRevision"] = config.get("eventRevision", 0) + 1
    config["acceptanceState"] = {}
    if config.get("world"):
        config["world"] = {**config["world"], "invalidated": True,
                           "invalidatedBy": event["key"]}
    if task.state == "waiting_action":
        if not config.get("rateWait"):
            task.next_wake_at = task_service.now()
    elif (
        task.state == "waiting_input"
        and config.get("phase") == "clarifying"
        and config.get("questionKind", "fact") == "fact"
    ):
        config["question"], config["phase"] = None, "planning"
        goal_runtime.restore_deadline(task, config)
        await task_service.add_agent_step(session, task, "goal_plan")
        task.state = "queued"
    elif (
        task.state == "blocked"
        and {"GOAL_UNVERIFIABLE": "unverifiable", "GOAL_NOT_MET": "not_met"}.get(task.error_code)
        == config.get("phase")
        and task.error_code in ("GOAL_UNVERIFIABLE", "GOAL_NOT_MET")
        and config.get("acceptance")
        and not config.get("cancelRequested")
        and not config.get("waiting")
        and not task_service.budget_error(task)
    ):
        try:
            await task_service.require_workers_enabled(session)
        except AppError as error:
            if error.code != "WORKSPACE_PAUSED":
                raise
        else:
            if config.get("authorization") == "approved_plan":
                config["mode"] = "plan"
            goal_runtime.restore_deadline(task, config)
            task.expires_at = min(task.expires_at, datetime.fromisoformat(config["deadline"]))
            await task_service.add_agent_step(session, task, "goal_verify", {
                "eventRecovery": True, "eventRevision": config["eventRevision"],
            })
            task_service.clear_lease(task)
            task.state, config["phase"] = "queued", "verifying"
            task.error_code, task.error_message = None, None
    task.context = {**context, "goalRuntime": config}


async def wake_existing(session, event, *, owner=None):
    targets = [(event["objectType"], event["objectId"])]
    legacy = event.get("source") == "outbox" and event["type"] in NATIVE
    if legacy and event["type"] == "office.ticket.changed" and event["payload"].get("assetId"):
        targets.append(("office.asset", event["payload"]["assetId"]))
    settings = await session.scalar(select(GoalProfile)) if legacy else None
    mapping = settings.definition.get("nativeObjects", {}) if settings else {}
    targets.extend(
        (mapping["assets"], code)
        for kind, code in list(targets)
        if kind == "office.asset" and mapping.get("assets")
    )
    targets.extend(
        (mapping["tickets"], code)
        for kind, code in list(targets)
        if kind == "office.ticket" and mapping.get("tickets")
    )
    runtime = QaTask.context["goalRuntime"]
    passive_wait = and_(
        QaTask.state.in_(("waiting_action", "queued", "running")),
        QaTask.context["readOnlyConstraint"].as_boolean().is_(True),
        runtime["phase"].as_string().in_(("waiting_data", "verifying", "monitoring")),
    )
    predicates = [
        or_(
            cast(QaTask.context["goalRuntime"]["scope"], JSONB).contains(
                [{"objectType": kind, "objectIds": [code]}]
            ),
            cast(QaTask.context["goalRuntime"]["scope"], JSONB).contains(
                [{"objectType": kind, "dynamic": True}]
            ),
            cast(QaTask.context["goalRuntime"]["observationSubjects"], JSONB).contains(
                [{"objectType": kind, "objectIds": [code]}]
            ),
            cast(QaTask.context["goalRuntime"]["observationObjectTypes"], JSONB).contains([kind]),
            # A fixed read-only acceptance subject wakes a verification without disclosing the event payload.
            and_(passive_wait, cast(runtime["passiveWaitSubjects"], JSONB).contains(
                [{"objectType": kind, "objectId": code}]
            )),
        )
        for kind, code in targets
    ]
    rows = await session.scalars(
        select(QaTask)
        .where(
            QaTask.context["goalRuntime"].as_string().is_not(None),
            QaTask.owner_code == owner if owner is not None else True,
            QaTask.state.not_in(("completed", "cancelled", "budget_exhausted")),
            or_(*predicates),
        )
        .with_for_update()
    )
    for task in rows:
        config = task.context["goalRuntime"]
        fixed = [*config.get("scope", []), *config.get("observationSubjects", [])]
        direct = any(scope.get("objectType") == kind and str(code) in scope.get("objectIds", [])
                     for kind, code in targets for scope in fixed)
        await observe(session, task, {**event, "dependencyOnly": not direct})


def watched_object_types(configs):
    """Event selection uses published task dependencies, never the complete ontology catalog."""
    result = set()
    for context in configs:
        config = context.get("goalRuntime") or {}
        result.update(config.get("observationObjectTypes", []))
        result.update(scope["objectType"] for scope in
                      [*config.get("scope", []), *config.get("observationSubjects", [])])
        if context.get("readOnlyConstraint") is True and config.get("phase") in ("waiting_data", "verifying", "monitoring"):
            result.update(subject["objectType"] for subject in config.get("passiveWaitSubjects", []))
    return result


async def recover_passive_waits(session, *, event_only_types=()):
    """Rearm older waits or waits whose previously live event source has stopped."""
    runtime = QaTask.context["goalRuntime"]
    stamp = task_service.now()
    reasons = [~cast(runtime, JSONB).has_key("dataPollIntervalSeconds")]
    if event_only_types:
        offline = set(event_only_types) - await goal_runtime.streaming_event_objects(session, event_only_types, stamp)
        if offline:
            reasons.append(and_(
                runtime["dataPollIntervalSeconds"].as_integer().is_(None),
                QaTask.next_wake_at > stamp,
                or_(*(cast(runtime["passiveWaitSubjects"], JSONB).contains([{"objectType": code}])
                      for code in sorted(offline))),
            ))
    rows = await session.scalars(select(QaTask).where(
        QaTask.state == "waiting_action",
        QaTask.context["origin"]["triggerId"].as_string().is_(None),
        runtime["phase"].as_string() == "waiting_data",
        or_(
            runtime["acceptance"]["kind"].as_string().is_not(None),
            runtime["watchCriteria"]["kind"].as_string().is_not(None),
        ),
        runtime["waiting"].as_string().is_(None),
        or_(*reasons),
    ).order_by(QaTask.id).limit(100).with_for_update(skip_locked=True))
    added_types = set()
    for task in rows:
        config = dict(task.context["goalRuntime"])
        is_read_only = goal_runtime.monitor_read_only_data(task, config)
        if not goal_runtime.monitor_data_pollable(task, config):
            continue
        watched_by_goal = bool(
            config.get("scope") or config.get("observationSubjects") or config.get("observationObjectTypes")
        )
        task.next_wake_at = await goal_runtime.data_wait_due_at(
            session,
            config,
            first_check=True,
            stamp=stamp,
            event_listener=is_read_only or watched_by_goal,
            register_passive=is_read_only,
        )
        if is_read_only:
            added_types.update(subject["objectType"] for subject in config.get("passiveWaitSubjects", []))
        task.context = {**task.context, "goalRuntime": config}
    await session.flush()
    return added_types


async def _process_schedule(
    session,
    binding,
    slot: datetime,
    at: datetime,
    *,
    event_key: str | None = None,
    receipt=None,
    coalesced_from: str | None = None,
    ignore_expiry: bool = False,
):
    key = event_key or f"schedule:{slot.isoformat()}"
    await get_adapter(session).xact_lock(session, f"goal.trigger.schedule.{binding.id}.{digest(key)}")
    await session.refresh(binding, with_for_update=True)
    payload = {
        "kind": "schedule",
        "key": key,
        "scheduledAt": slot.isoformat(),
        "triggeredAt": at.isoformat(),
        "cron": (binding.definition or {}).get("cron"),
        "timezone": (binding.definition or {}).get("timezone", "Asia/Shanghai"),
        **({"coalescedFrom": coalesced_from} if coalesced_from else {}),
    }
    if receipt is None:
        receipt = await session.scalar(
            select(GoalTriggerReceipt).where(
                GoalTriggerReceipt.trigger_id == binding.id, GoalTriggerReceipt.event_key == key
            )
        )
        if receipt is not None:
            return receipt
        receipt = GoalTriggerReceipt(
            trigger_id=binding.id,
            event_key=key,
            business_key=binding.code,
            state="received",
            payload=payload,
            created_by=binding.owner_code,
            created_at=at,
        )
        session.add(receipt)
        await session.flush()
    try:
        async with session.begin_nested():
            if binding.retired_at or (not binding.enabled and not ignore_expiry):
                receipt.state = "ignored_disabled"
                return receipt
            definition = binding.definition or {}
            if not ignore_expiry and schedule_slot_expired(definition.get("catchupMinutes", 0), slot, at):
                receipt.state = "ignored_expired"
                receipt.error = "已超过重启补偿范围，已跳过本轮"
                return receipt
            actor = await resolve_user(session, binding.owner_code)
            session.info["data_purpose"] = binding.data_purpose
            await goal_runtime.profile(session, actor)
            check_func(actor, "rules", "view")
            await task_service.require_workers_enabled(session)
            await get_adapter(session).xact_lock(session, f"goal.trigger.key.{binding.id}.{digest(binding.code)}")
            if definition.get("overlap", "skip") == "skip":
                existing = await session.scalar(
                    select(QaTask)
                    .where(
                        QaTask.owner_code == actor.id,
                        QaTask.context["origin"]["triggerId"].as_string() == binding.code,
                        QaTask.state.not_in(("completed", "cancelled", "budget_exhausted")),
                    )
                    .order_by(QaTask.id.desc())
                    .limit(1)
                )
                if existing is not None:
                    receipt.task_id = existing.id
                    receipt.state = "ignored_overlap"
                    receipt.error = "上一轮定时目标仍在运行，已跳过本轮"
                    return receipt
            count = await session.scalar(
                select(func.count())
                .select_from(GoalTriggerReceipt)
                .where(
                    GoalTriggerReceipt.trigger_id == binding.id,
                    GoalTriggerReceipt.business_key == binding.code,
                    GoalTriggerReceipt.state == "created",
                    GoalTriggerReceipt.created_at >= at - timedelta(seconds=definition.get("windowSeconds", 600)),
                )
            )
            if count >= definition.get("maxStartsPerWindow", 100):
                raise Conflict("短时间触发过于频繁，已停止新建定时目标", code="GOAL_EVENT_RATE")
            template = deepcopy(definition["template"])
            deadline_minutes = definition.get("deadlineMinutes")
            if deadline_minutes is not None:
                template["deadline"] = (at + timedelta(minutes=int(deadline_minutes))).isoformat()
            spec = GoalInput.model_validate(template)
            origin = {
                "kind": "schedule",
                "triggerId": binding.code,
                "scheduledAt": slot.isoformat(),
                "eventId": key,
                "businessKey": binding.code,
                "triggerVersion": binding.lock_version,
            }
            task, _ = await task_service.create(
                session,
                actor,
                spec.goal,
                None,
                digest([binding.code, key]),
                task_type="goal-agent-v1",
                runtime_goal=spec.model_dump(mode="json", by_alias=True, exclude={"goal"}),
                origin=origin,
            )
            receipt.task_id, receipt.state = task.id, "created"
            receipt.error, binding.last_error = None, None
            from app.modules.notifications import service as notifications
            from app.modules.qa.wakeup import notify_queue, notify_task

            await notifications.goal_triggered(
                session,
                actor.id,
                task.code,
                binding.name,
                spec.goal,
                event_key=key,
            )
            notify_queue(actor.ontology_id)
            notify_task(actor.ontology_id)
    except (AppError, ValueError, KeyError, TypeError) as error:
        receipt.state = "blocked"
        receipt.error = error.message if isinstance(error, AppError) else "定时目标模板不可执行，请核对配置"
        binding.last_error = receipt.error
    return receipt


async def discover_schedules(session, bindings):
    at = task_service.now()
    count = 0
    for candidate in bindings:
        definition = candidate.definition or {}
        if definition.get("kind") != "schedule" or not candidate.enabled or candidate.retired_at is not None:
            continue
        next_raw = (candidate.contract or {}).get("nextAt")
        if not next_raw:
            continue
        try:
            planned = datetime.fromisoformat(next_raw)
        except ValueError:
            continue
        if planned > at:
            continue
        binding = await session.scalar(
            select(GoalTrigger).where(GoalTrigger.id == candidate.id).with_for_update(skip_locked=True)
        )
        if binding is None or not binding.enabled or binding.retired_at is not None:
            continue
        bdef = binding.definition or {}
        bcontract = binding.contract or {}
        if bdef.get("kind") != "schedule" or not bcontract.get("nextAt"):
            continue
        planned = datetime.fromisoformat(bcontract["nextAt"])
        if planned > at:
            continue
        interval_s = bdef.get("intervalSeconds")
        if interval_s is not None:
            step_seconds = max(15, min(3600, int(interval_s)))
            slot = at
            next_due = at + timedelta(seconds=step_seconds)
            binding.contract = {**bcontract, "nextAt": next_due.isoformat()}
            await _process_schedule(
                session,
                binding,
                slot,
                at,
                ignore_expiry=True,
            )
            count += 1
            continue
        cron = bdef.get("cron")
        tz = bdef.get("timezone", "Asia/Shanghai")
        try:
            latest = prev_schedule_slot(cron, tz, at)
            next_due = next_schedule_slot(cron, tz, at)
        except AppError as error:
            binding.last_error = error.message
            continue
        slot = latest if latest >= planned else planned
        binding.contract = {**bcontract, "nextAt": next_due.isoformat()}
        await _process_schedule(
            session,
            binding,
            slot,
            at,
            coalesced_from=planned.isoformat() if slot > planned else None,
        )
        count += 1
    return count


async def run_schedule_now(session, user, code, *, key):
    check_func(user, "rules", "manage")
    await goal_runtime.profile(session, user)
    binding = await own(session, user, code, lock=True)
    if binding.retired_at is not None:
        raise Conflict("已删除的绑定无法执行", code="GOAL_TRIGGER_RETIRED")
    if (binding.definition or {}).get("kind") != "schedule":
        raise AppError("仅定时触发支持手动立即执行", code="GOAL_TRIGGER_NOT_SCHEDULE", status_code=422)
    at = task_service.now()
    receipt = await _process_schedule(
        session,
        binding,
        at,
        at,
        event_key=f"manual:{key}",
        ignore_expiry=True,
    )
    task_code = None
    if receipt.task_id is not None:
        task_code = await session.scalar(select(QaTask.code).where(QaTask.id == receipt.task_id))
    return {
        "id": receipt.id,
        "state": receipt.state,
        "error": receipt.error,
        "taskId": task_code,
    }


async def discover(session):
    from app.modules.event.models import Event, EventType

    if not await goal_runtime.schema_ready(session):
        return 0
    settings = await session.scalar(select(GoalProfile))
    if settings is not None and not settings.enabled:
        return 0
    bindings = list(await session.scalars(select(GoalTrigger).where(GoalTrigger.retired_at.is_(None))))
    contexts = list(await session.scalars(select(QaTask.context).where(
        QaTask.context["goalRuntime"].as_string().is_not(None),
        QaTask.state.not_in(("completed", "cancelled", "budget_exhausted")),
    )))
    watched = watched_object_types(contexts)
    data_waits = [
        context["goalRuntime"] for context in contexts
        if not (context.get("origin") or {}).get("triggerId")
        and context["goalRuntime"].get("phase") == "waiting_data"
        and (context["goalRuntime"].get("acceptance") or context["goalRuntime"].get("watchCriteria"))
    ]
    event_only_types = {
        subject["objectType"] for config in data_waits
        if "dataPollIntervalSeconds" in config and config["dataPollIntervalSeconds"] is None
        for subject in config.get("passiveWaitSubjects", [])
    }
    if event_only_types or any("dataPollIntervalSeconds" not in config for config in data_waits):
        watched.update(await recover_passive_waits(session, event_only_types=event_only_types))
    if settings is None and not bindings and not watched:
        return 0
    await initialize_cursors(session)
    count = await discover_schedules(session, bindings)
    event_bindings = [b for b in bindings if (b.definition or {}).get("kind", "event") == "event"]
    for source, model in (("outbox", OutboxEvent), ("events", Event)):
        cursor = await session.scalar(
            select(GoalEventCursor).where(GoalEventCursor.source == source).with_for_update(skip_locked=True)
        )
        if cursor is None:
            continue
        # Keep the activation watermark fixed so late commits below a newer seen ID are not lost.
        seen = exists(
            select(GoalEventSeen.id).where(
                GoalEventSeen.source == source, GoalEventSeen.source_id == model.id
            )
        )
        statement = select(model).where(model.id > cursor.last_id, ~seen).order_by(model.id).limit(100)
        if source == "outbox":
            statement = statement.where(OutboxEvent.topic.in_([*NATIVE, "semantics.fact.changed"]))
        else:
            relevant = [b for b in event_bindings if not b.contract.get("native")]
            if not relevant and not watched:
                continue
            types = select(EventType.id).where(or_(
                EventType.code.in_([b.event_type for b in relevant]), EventType.obj_kind.in_(watched)
            ))
            statement = statement.where(
                Event.is_test.is_(False),
                Event.payload.is_not(None),
                Event.definition_snapshot.is_not(None),
                Event.event_type_id.in_(types),
            )
            if not watched:
                statement = statement.where(
                    Event.id > min(b.definition.get("startIds", {}).get(source, 0) for b in relevant)
                )
        for row in await session.scalars(statement):
            if source == "outbox":
                event = {
                    "key": "outbox:" + str(row.id),
                    "sequence": row.id,
                    "source": source,
                    "type": row.topic,
                    "version": "native-v1",
                    "at": row.payload.get("observedAt") or row.created_at.isoformat(),
                    **row.payload,
                }
                await wake_existing(session, event, owner=row.payload.get("owner") if row.topic == "semantics.fact.changed" else None)
            else:
                event_type = await session.get(EventType, row.event_type_id)
                event = {
                    "key": "event:" + row.code,
                    "sequence": row.id,
                    "source": source,
                    "type": event_type.code,
                    "version": (row.definition_snapshot or {}).get("version"),
                    "at": row.occurred_at.isoformat(),
                    "objectType": row.obj_kind,
                    "objectId": row.object_id,
                    "payload": row.payload,
                    "changedFields": [],
                    "triggerChain": [],
                }
                await wake_existing(session, event)
            for binding in event_bindings:
                if event["type"] != "semantics.fact.changed" and binding.event_type == event["type"] and row.id > binding.definition.get(
                    "startIds", {}
                ).get(source, 0):
                    await _process(session, binding, event)
            session.add(GoalEventSeen(source=source, source_id=row.id, observed_at=task_service.now()))
            count += 1
    return count


async def retry(session, user, code, receipt_id):
    check_func(user, "rules", "manage")
    binding = await own(session, user, code, lock=True)
    receipt = await session.scalar(
        select(GoalTriggerReceipt)
        .where(GoalTriggerReceipt.id == receipt_id, GoalTriggerReceipt.trigger_id == binding.id)
        .with_for_update()
    )
    if receipt is None or receipt.state not in ("blocked", "received"):
        raise Conflict("此触发记录无需重试或已处理", code="GOAL_EVENT_RETRY_BLOCKED")
    if (binding.definition or {}).get("kind") == "schedule":
        at = task_service.now()
        scheduled_raw = (receipt.payload or {}).get("scheduledAt")
        slot = datetime.fromisoformat(scheduled_raw) if scheduled_raw else at
        await _process_schedule(
            session, binding, slot, at, event_key=receipt.event_key, receipt=receipt, ignore_expiry=True
        )
    else:
        await _process(session, binding, receipt.payload, receipt)
    task_code = (
        await session.scalar(select(QaTask.code).where(QaTask.id == receipt.task_id))
        if receipt.task_id is not None
        else None
    )
    return {"id": receipt.id, "state": receipt.state, "error": receipt.error, "taskId": task_code}
