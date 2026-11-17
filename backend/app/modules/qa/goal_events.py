"""Durable event-to-goal bindings; business outbox writes and goal receipts are never simulated."""

import json
import re
from copy import deepcopy
from datetime import datetime, timedelta

from sqlalchemy import cast, exists, func, or_, select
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
    release = await ReleaseRepo(session).current()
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


def public(row):
    return {
        "id": row.code,
        "name": row.name,
        "owner": row.owner_code,
        "eventType": row.event_type,
        "enabled": row.enabled,
        "version": row.lock_version,
        "definition": {**{k: v for k, v in row.definition.items() if k != "startIds"}, "enabled": row.enabled},
        "retired": row.retired_at is not None,
        "lastError": row.last_error,
    }


async def save(session, user, value, *, key=None, code=None):
    from app.modules.event.models import Event

    check_func(user, "rules", "manage")
    await goal_runtime.profile(session, user)
    body = TriggerInput.model_validate(value)
    previous = await own(session, user, code) if code else None
    schema = await event_schema(session, user, body.event_type,
                                legacy_contract=previous.contract if previous and previous.contract.get("native") else None)
    permitted = allowed_fields(schema)
    if body.business_key not in permitted:
        raise AppError("业务标识须选择已声明事件字段", code="GOAL_TEMPLATE_INVALID", status_code=422)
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
        definition = await resource_catalog.definition(session, user, "objects", schema["object"])
        object_fields = {p["api"]: p["type"] for p in definition["properties"]}
    for field, expected in body.filters.items():
        if not field.startswith("object.") and field not in permitted:
            raise AppError("触发条件引用了未声明字段", code="GOAL_TEMPLATE_INVALID", status_code=422)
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
        value = condition["value"]
        values = value if condition["op"] == "between" and isinstance(value, list) else [value]
        if value is not None and (
            (
                type_ in ("integer", "int", "number", "decimal", "float")
                and any(type(v) not in (int, float) for v in values)
            )
            or (type_ in ("boolean", "bool") and any(type(v) is not bool for v in values))
        ):
            raise AppError(
                "触发条件须保持声明的数值或布尔类型", code="GOAL_TEMPLATE_INVALID", status_code=422
            )
    template = body.template.model_dump(mode="json", by_alias=True)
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
            event_type=body.event_type,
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
    definition["startIds"] = {
        "outbox": await session.scalar(select(func.max(OutboxEvent.id))) or 0,
        "events": await session.scalar(select(func.max(Event.id))) or 0,
    }
    row.name, row.enabled, row.event_type = body.name, body.enabled, body.event_type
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
        and task.reads_used < task_service.operation_limit(task, "read")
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
    predicates = [
        or_(
            cast(QaTask.context["goalRuntime"]["scope"], JSONB).contains(
                [{"objectType": kind, "objectIds": [code]}]
            ),
            cast(QaTask.context["goalRuntime"]["observationSubjects"], JSONB).contains(
                [{"objectType": kind, "objectIds": [code]}]
            ),
            cast(QaTask.context["goalRuntime"]["observationObjectTypes"], JSONB).contains([kind]),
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
    return result


async def discover(session):
    from app.modules.event.models import Event, EventType

    if not await goal_runtime.schema_ready(session):
        return 0
    settings = await session.scalar(select(GoalProfile))
    if not settings or not settings.enabled:
        return 0
    await initialize_cursors(session)
    bindings = list(await session.scalars(select(GoalTrigger).where(GoalTrigger.retired_at.is_(None))))
    watched = watched_object_types(await session.scalars(select(QaTask.context).where(
        QaTask.context["goalRuntime"].as_string().is_not(None),
        QaTask.state.not_in(("completed", "cancelled", "budget_exhausted")),
    )))
    count = 0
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
            relevant = [b for b in bindings if not b.contract.get("native")]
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
            for binding in bindings:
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
    await _process(session, binding, receipt.payload, receipt)
    return {"id": receipt.id, "state": receipt.state, "error": receipt.error, "taskId": receipt.task_id}
