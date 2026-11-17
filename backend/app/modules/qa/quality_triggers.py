"""Data-change events start the same verified quality workflow as a manual request."""

import hashlib
from datetime import timedelta

from sqlalchemy import exists, select, text, update

from app.common.auth import check_func, resolve_user
from app.core.errors import AppError
from app.modules.event.models import Event, EventSource, EventType
from app.modules.qa import quality_goals, task_agent, task_checks, task_service
from app.modules.qa.quality_trigger_models import QualityGoalEvent, QualityGoalTrigger
from app.modules.qa.task_models import QaTask


async def ready(session):
    return bool(await session.scalar(text("SELECT to_regclass('public.qa_quality_trigger')")))


async def close_waiting(session, trigger_id):
    if trigger_id is not None:
        await session.execute(
            update(QualityGoalEvent)
            .where(
                QualityGoalEvent.trigger_id == trigger_id,
                QualityGoalEvent.state == "waiting",
            )
            .values(state="skipped", error="触发配置已调整，原等待事件不再重放")
        )


async def binding(session, user, event_code, config):
    check_func(user, "event-types", "view")
    config = await quality_goals.validate_scope(session, user, config)
    contract = await task_agent.contract(session, user)
    event = await session.scalar(select(EventType).where(EventType.code == event_code))
    from app.modules.event.sections import event_def
    from app.modules.versioning.models import OntologyRelease

    release = await session.get(OntologyRelease, contract["releaseId"]) if contract.get("releaseId") else None
    endpoints = {
        relation[side]
        for relation in contract["relations"]
        if relation["id"] in config["relationIds"]
        for side in ("from", "to")
    }
    if (
        event is None
        or event.code not in {item["id"] for item in contract.get("events", [])}
        or event.source not in (EventSource.sync, EventSource.external)
        or event.obj_kind not in endpoints
        or contract.get("releaseId") is None
    ):
        raise AppError(
            "请选择检查关系两端对象的已发布数据同步或外部事件",
            code="QUALITY_TRIGGER_INVALID",
            status_code=422,
        )
    if release is None or (release.snapshot or {}).get("eventTypes", {}).get(event.code) != event_def(event):
        raise AppError("事件定义尚未进入当前正式发布", code="QUALITY_TRIGGER_UNPUBLISHED", status_code=409)
    return event, config, contract


async def discover(session):
    if not await ready(session):
        return 0
    count = 0
    triggers = list(
        await session.scalars(
            select(QualityGoalTrigger)
            .where(
                QualityGoalTrigger.enabled.is_(True),
                QualityGoalTrigger.retired_at.is_(None),
                QualityGoalTrigger.last_error.is_(None),
            )
            .order_by(QualityGoalTrigger.id)
            .with_for_update(skip_locked=True)
        )
    )
    for trigger in triggers:
        events = list(
            await session.scalars(
                select(Event)
                .where(
                    Event.event_type_id == trigger.event_type_id,
                    Event.is_test.is_(False),
                    Event.is_seed.is_(False),
                    Event.ingested_at >= trigger.enabled_at,
                    Event.definition_snapshot.is_not(None),
                    ~exists(
                        select(QualityGoalEvent.id).where(
                            QualityGoalEvent.trigger_id == trigger.id,
                            QualityGoalEvent.event_id == Event.id,
                            QualityGoalEvent.state != "waiting",
                        )
                    ),
                )
                .order_by(Event.id)
                .limit(100)
            )
        )
        if not events:
            continue
        try:
            user = await resolve_user(session, trigger.owner_code, trigger.tenant_id)
            task_service.human(user)
            check_func(user, "event-types", "view")
            session.info["data_purpose"] = trigger.data_purpose
            session.info["governance_user"] = user
            task_checks.clear_read_context(session)
            contract = await task_agent.contract(session, user)
            if contract["fingerprint"] != trigger.contract_fingerprint:
                raise AppError(
                    "发布、权限或来源已变化，请重新保存触发配置",
                    code="QUALITY_TRIGGER_CHANGED",
                    status_code=409,
                )
        except AppError as error:
            trigger.last_error = error.message
            continue
        for event in events:
            receipt = await session.scalar(
                select(QualityGoalEvent).where(
                    QualityGoalEvent.trigger_id == trigger.id,
                    QualityGoalEvent.event_id == event.id,
                )
            )
            if receipt is None:
                receipt = QualityGoalEvent(
                    trigger_id=trigger.id, event_id=event.id, state="skipped", created_by=trigger.owner_code
                )
            if event.release_id != trigger.release_id:
                receipt.state = "skipped"
                receipt.error = "事件发布版本与触发配置不一致，未重放"
            else:
                try:
                    async with session.begin_nested():
                        await quality_goals.validate_scope(session, user, trigger.config)
                        endpoints = {
                            r[side]
                            for r in contract["relations"]
                            if r["id"] in trigger.config["relationIds"]
                            for side in ("from", "to")
                        }
                        if event.obj_kind not in endpoints or event.obj_kind != event.definition_snapshot.get(
                            "objKind"
                        ):
                            raise AppError(
                                "事件对象不属于核查范围", code="QUALITY_EVENT_SCOPE", status_code=403
                            )
                        # Full scopes were authorized above; deleted event rows need not still exist.
                        key = hashlib.sha256(f"{trigger.code}:{event.code}".encode()).hexdigest()
                        row = await session.scalar(
                            select(QaTask)
                            .where(
                                QaTask.owner_code == user.id,
                                QaTask.state == "queued",
                                QaTask.started_at.is_(None),
                                QaTask.context["origin"]["triggerId"].as_string() == trigger.code,
                                QaTask.context["qualityGoal"] == trigger.config,
                                QaTask.contract["fingerprint"].as_string() == trigger.contract_fingerprint,
                            )
                            .order_by(QaTask.id)
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                        if row is None:
                            row, _ = await task_service.create(
                                session,
                                user,
                                quality_goals.description(trigger.config),
                                None,
                                key,
                                task_type="goal-agent-v1",
                                quality_goal=trigger.config,
                                origin={"kind": "event", "triggerId": trigger.code, "eventId": event.code},
                            )
                        receipt.task_id, receipt.state = row.id, "accepted"
                        receipt.error = None
                    count += 1
                except AppError as error:
                    if error.code in (
                        "QA_TASK_BINDING_UNAVAILABLE",
                        "QA_TASK_SOURCE_INCOMPLETE",
                    ) and task_service.now() - event.ingested_at < timedelta(minutes=15):
                        receipt.state, receipt.error = "waiting", "等待检查来源就绪后自动继续"
                    else:
                        receipt.state, receipt.error = "blocked", error.message
                        trigger.last_error = error.message
            session.add(receipt)
            await session.flush()
            if trigger.last_error:
                break
    return count
