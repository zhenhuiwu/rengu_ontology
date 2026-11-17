"""Maintain caller-scoped published predicates using the existing readers and observation engine."""
import asyncio
from datetime import timedelta
from time import monotonic
from uuid import uuid4

from sqlalchemy import and_, cast, delete, func, literal, or_, select, text, update
from sqlalchemy.dialects.postgresql import JSONB, array, insert

from app.common.auth import check_func, resolve_user
from app.common.ontology import require_ontology_id
from app.core.clock import now
from app.core.errors import AppError, Conflict
from app.db.dialects import get_adapter
from app.modules.qa import goal_reads, resource_catalog, task_checks
from app.modules.semantics import service
from app.modules.semantics.fact_dependencies import dependencies, matches, scalar_token, selector_index
from app.modules.semantics.models import (
    BusinessCondition, ConditionObservation, FactDependency, FactMaintenance, MaintainedFact,
)


async def ready(session):
    if "condition_facts_ready" not in session.info:
        session.info["condition_facts_ready"] = bool(await session.scalar(
            text("SELECT to_regclass('public.condition_fact_maintenance') IS NOT NULL")))
    return session.info["condition_facts_ready"]


def signature(user, purpose):
    return resource_catalog.digest([user.id, user.func, user.row_filters, user.attrs,
                                    user.ontology_role, user.tenant_id, purpose, user.api_scopes,
                                    user.function_allowlist, user.action_allowlist, user.event_allowlist])


def editor(user):
    check_func(user, "rules", "manage")
    if user.ontology_role not in ("owner", "editor") or user.api_scopes is not None or user.is_service_account:
        raise AppError("请使用当前本体的建模账号配置持续维护", code="FORBIDDEN", status_code=403)


async def own(session, user, *, lock=False):
    statement = select(FactMaintenance).where(
        FactMaintenance.actor == user.id,
        FactMaintenance.purpose_key == resource_catalog.digest([session.info.get("data_purpose"), user.tenant_id]),
    )
    if lock:
        statement = statement.with_for_update()
    return await session.scalar(statement)


async def status(session, user):
    check_func(user, "rules", "view")
    if not await ready(session):
        return {"available": False, "enabled": False, "version": 0}
    policy = await own(session, user)
    if policy is None:
        return {"available": True, "enabled": False, "version": 0}
    return {"available": True, "enabled": policy.enabled, "version": policy.lock_version,
            "scanComplete": policy.scan_complete,
            "lastRunAt": policy.last_run_at.isoformat() if policy.last_run_at else None,
            "error": policy.last_error,
            "permissionChanged": policy.access_signature != signature(user, policy.purpose)}


async def configure(session, user, enabled, expected):
    editor(user)
    if not await ready(session):
        raise Conflict("请先完成持续事实维护的数据库升级", code="CONDITION_FACTS_MIGRATION_REQUIRED")
    await get_adapter(session).xact_lock(session, "condition.observation.dependencies")
    policy = await own(session, user, lock=True)
    if expected != (policy.lock_version if policy else 0):
        raise Conflict("持续维护配置已变化，请刷新后重试", code="VERSION_CONFLICT")
    purpose = session.info.get("data_purpose")
    if policy is None:
        policy = FactMaintenance(actor=user.id, tenant_id=user.tenant_id, purpose=purpose,
            purpose_key=resource_catalog.digest([purpose, user.tenant_id]), access_signature=signature(user, purpose),
            next_run_at=now(), next_scan_at=now(), created_by=user.id)
        session.add(policy)
        await session.flush()
    else:
        policy.lock_version += 1
    policy.enabled, policy.last_error = enabled, None
    policy.access_signature = signature(user, purpose)
    policy.condition_cursor, policy.object_cursor, policy.scan_complete = 0, None, False
    policy.next_run_at = now()
    await session.execute(update(MaintainedFact).where(MaintainedFact.maintenance_id == policy.id)
        .values(state="pending" if enabled else "paused", due_at=now()))
    await session.flush()
    await service.audit(session, user, "启用持续事实维护" if enabled else "暂停持续事实维护", str(policy.id))
    return await status(session, user)


async def enqueue(session, policy_id, condition, object_ids):
    if not object_ids:
        return
    values = [{"ontology_id": require_ontology_id(session), "code": "CF-" + uuid4().hex,
               "maintenance_id": policy_id, "condition_code": condition.code,
               "object_code": condition.object_code, "object_id": str(object_id),
               "condition_version": condition.published_version, "state": "pending", "due_at": now()}
              for object_id in dict.fromkeys(object_ids)]
    await session.execute(insert(MaintainedFact).values(values).on_conflict_do_nothing(
        index_elements=["ontology_id", "maintenance_id", "condition_code", "object_id"]))


async def invalidate(session, object_type, object_id, *, fields=None, before=None, after=None):
    """The writer's transaction withdraws affected facts and durably makes them due."""
    if fields is not None and not fields:
        return
    if not await ready(session):
        return
    policies = select(FactMaintenance.id).where(FactMaintenance.enabled.is_(True))
    if object_id is None:
        await session.execute(update(FactMaintenance).where(FactMaintenance.enabled.is_(True))
            .values(condition_cursor=0, object_cursor=None, scan_complete=False, next_run_at=now()))
    else:
        # New subjects are enrolled even when they have never been queried by an AI.
        subjects = select(literal(require_ontology_id(session)),
            func.concat("CF-", func.md5(func.concat(FactMaintenance.id, ":", BusinessCondition.code, ":", str(object_id)))),
            FactMaintenance.id, BusinessCondition.code, BusinessCondition.published_version,
            BusinessCondition.object_code, literal(str(object_id)), literal("pending"), literal(now()),
        ).select_from(FactMaintenance).join(BusinessCondition, BusinessCondition.object_code == object_type).where(
            FactMaintenance.ontology_id == require_ontology_id(session),
            BusinessCondition.ontology_id == require_ontology_id(session),
            FactMaintenance.enabled.is_(True), BusinessCondition.enabled.is_(True),
            BusinessCondition.retired.is_(False), BusinessCondition.published_version > 0)
        await session.execute(insert(MaintainedFact).from_select(
            ["ontology_id", "code", "maintenance_id", "condition_code", "condition_version", "object_code", "object_id", "state", "due_at"],
            subjects).on_conflict_do_nothing(index_elements=["ontology_id", "maintenance_id", "condition_code", "object_id"]))
    candidates = select(FactDependency).join(MaintainedFact, MaintainedFact.id == FactDependency.fact_id).where(
        FactDependency.kind == "objects", FactDependency.resource_code == object_type,
        MaintainedFact.maintenance_id.in_(policies),
        FactDependency.object_id.in_(["*", str(object_id)]) if object_id is not None else True,
    ).correlate(None)
    if fields is not None:
        candidates = candidates.where(cast(FactDependency.fields, JSONB).has_any(array(["*", *fields])))
    if before is None or after is None:
        await withdraw(session, candidates.with_only_columns(FactDependency.fact_id, maintain_column_froms=True))
    else:
        simple = candidates.where(cast(FactDependency.selector, JSONB) == {})
        await withdraw(session, simple.with_only_columns(FactDependency.fact_id, maintain_column_froms=True))
        # Scalar equality is type-sensitive. Preserve the original matcher for image-dependent membership.
        selected = candidates.where(cast(FactDependency.selector, JSONB) != {})
        shared_fields = set(before) & set(after)
        exact = []
        for image in (before, after):
            for field in shared_fields:
                token = scalar_token(image[field])
                if token is not None:
                    exact.append(and_(FactDependency.selector_field == field, FactDependency.selector_token == token))
        selected = selected.where(or_(FactDependency.selector_field.is_(None),
            FactDependency.selector_field.not_in(sorted(shared_fields)), *exact))
        last = 0
        while True:
            batch = list(await session.scalars(selected.where(FactDependency.id > last)
                                               .order_by(FactDependency.id).limit(200)))
            if not batch:
                break
            last = batch[-1].id
            ids = {d.fact_id for d in batch if matches(d, object_id, fields, before, after)}
            if ids:
                await withdraw(session, ids)
    # Pending/failed rows may not have a dependency graph yet.
    await session.execute(update(MaintainedFact).where(
        MaintainedFact.maintenance_id.in_(policies), MaintainedFact.object_code == object_type,
        MaintainedFact.object_id == str(object_id) if object_id is not None else True,
        MaintainedFact.state != "current",
    ).values(due_at=now()))


async def withdraw(session, fact_ids):
    await session.execute(update(ConditionObservation).where(ConditionObservation.id.in_(
        select(MaintainedFact.observation_id).where(MaintainedFact.id.in_(fact_ids))),
        ConditionObservation.invalidated_at.is_(None))
        .values(invalidated_at=now(), invalidation_reason="依赖数据已变化，原推导已撤回"))
    await session.execute(update(MaintainedFact).where(MaintainedFact.id.in_(fact_ids))
        .values(state="pending", due_at=now(), error="依赖数据已变化，等待重新核验"))


async def discover_page(session, user, policy):
    if policy.scan_complete:
        if policy.next_scan_at > now():
            return
        policy.condition_cursor, policy.object_cursor, policy.scan_complete = 0, None, False
        policy.last_error = None
    condition = await session.scalar(select(BusinessCondition).where(
        BusinessCondition.id > policy.condition_cursor, BusinessCondition.enabled.is_(True),
        BusinessCondition.retired.is_(False), BusinessCondition.published_version > 0,
    ).order_by(BusinessCondition.id).limit(1))
    if condition is None:
        policy.scan_complete = True
        policy.next_scan_at = now() + timedelta(minutes=5)
        return
    try:
        definition = await service.snapshot(session, user, condition.code)
        await service.compile_definition(session, user, definition, root=condition.code)
        metadata = await resource_catalog.definition(session, user, "objects", condition.object_code)
        result = await goal_reads.objects(session, user, {"objectType": condition.object_code,
            "fields": [metadata["primaryKey"]], "sort": metadata["primaryKey"], "page": 1, "afterId": policy.object_cursor, "size": 50}, include_total=False)
        if result.get("sourceComplete", result.get("complete")) is False:
            raise ValueError("对象目录来源不完整，尚未完成对象覆盖")
        await enqueue(session, policy.id, condition, [r[result["primaryKey"]] for r in result["rows"]])
        if result.get("nextPage"):
            if not result["rows"]:
                raise ValueError("对象目录游标没有推进，覆盖尚未完成")
            policy.object_cursor = str(result["rows"][-1][result["primaryKey"]])
            return
    except AppError as error:
        if error.status_code not in (403, 404, 409, 422):
            raise
        if error.status_code not in (403, 404):
            policy.last_error = f"条件“{condition.name}”尚未完成覆盖：{error.message}"[:256]
        # Keep inaccessible or invalid conditions withdrawn; a later definition/permission change rescans them.
        await session.execute(update(MaintainedFact).where(MaintainedFact.maintenance_id == policy.id,
            MaintainedFact.condition_code == condition.code).values(state="blocked", error="条件或来源当前不可核验"))
    policy.condition_cursor, policy.object_cursor = condition.id, None


async def recompute(session, user, fact):
    previous_state = fact.state
    previous = await session.get(ConditionObservation, fact.observation_id) if fact.observation_id else None
    condition = await session.scalar(select(BusinessCondition).where(BusinessCondition.code == fact.condition_code))
    if condition is None or not condition.enabled or condition.retired:
        fact.state, fact.error, fact.due_at = "withdrawn", "条件已停用或删除", now() + timedelta(minutes=5)
        return
    result = await service.evaluate(session, user, condition.code, condition.published_version, fact.object_id, shared_dependencies=True)
    observation = await session.scalar(select(ConditionObservation).where(ConditionObservation.code == result["observationId"]))
    definition = await service.snapshot(session, user, condition.code, condition.published_version)
    definitions = {}
    await service.compile_definition(session, user, definition, root=condition.code, snapshots=definitions)
    await session.execute(delete(FactDependency).where(FactDependency.fact_id == fact.id))
    for dependency in dependencies(result, definition, definitions):
        field, token = selector_index(dependency["selector"])
        session.add(FactDependency(fact_id=fact.id, kind=dependency["kind"], resource_code=dependency["code"],
            object_id=dependency["objectId"], fields=dependency["fields"], selector=dependency["selector"],
            selector_field=field, selector_token=token))
    fact.observation_id, fact.condition_version = observation.id, condition.published_version
    fact.state = "current" if result["complete"] else "unknown"
    fact.checked_at, fact.error = now(), None
    fact.due_at = observation.expires_at if result["complete"] else min(observation.expires_at, now() + timedelta(seconds=60))
    if previous_state != fact.state or previous is None or previous.result.get("truth") != result["truth"]:
        from app.common.outbox import emit
        await emit(session, "semantics.fact.changed", {
            "objectType": fact.object_code, "objectId": fact.object_id, "owner": user.id,
            "payload": {"condition": condition.code, "observationId": observation.code},
            "observedAt": now().isoformat(),
        }, event_id="semantics.fact:" + observation.code)


async def sweep(session):
    if not await ready(session):
        return 0
    await get_adapter(session).shared_xact_lock(session, "condition.observation.dependencies")
    policy = await session.scalar(select(FactMaintenance).where(FactMaintenance.enabled.is_(True),
        FactMaintenance.next_run_at <= now()).order_by(FactMaintenance.next_run_at, FactMaintenance.id)
        .with_for_update(skip_locked=True).limit(1))
    if policy is None:
        return 0
    deadline = monotonic() + 30
    try:
        user = await resolve_user(session, policy.actor, policy.tenant_id)
        editor(user)
        session.info["data_purpose"] = policy.purpose
        session.info["governance_user"] = user
        task_checks.clear_read_context(session)
        current = signature(user, policy.purpose)
        if current != policy.access_signature:
            policy.access_signature = current
            policy.last_error = None
            policy.condition_cursor, policy.object_cursor, policy.scan_complete = 0, None, False
            await session.execute(update(MaintainedFact).where(MaintainedFact.maintenance_id == policy.id)
                .values(state="pending", due_at=now(), error="执行身份的权限已变化，重新核验"))
        async with session.begin_nested(), asyncio.timeout(18):
            await discover_page(session, user, policy)
        candidates = list(await session.scalars(select(MaintainedFact).where(
            MaintainedFact.maintenance_id == policy.id, MaintainedFact.due_at <= now(),
        ).order_by(MaintainedFact.due_at, MaintainedFact.id).limit(5)))
        for fact in candidates:
            remaining = deadline - monotonic()
            if remaining < 1:
                break
            try:
                async with session.begin_nested(), asyncio.timeout(min(20, remaining)):
                    await recompute(session, user, fact)
                    await session.flush()
            except (AppError, ValueError, TimeoutError):
                # A failed nested transaction may expire ORM attributes; refresh before updating status.
                await session.refresh(fact)
                fact.state, fact.error = "blocked", "当前证据、定义或权限不足，等待重新核验"
                fact.due_at = now() + timedelta(seconds=60)
        policy.last_run_at = now()
        policy.next_run_at = now() + timedelta(seconds=1 if candidates or not policy.scan_complete else 10)
    except (AppError, ValueError, TimeoutError):
        await session.refresh(policy)
        policy.last_error, policy.next_run_at = "当前权限或来源不可用，持续维护等待恢复", now() + timedelta(seconds=60)
        await session.execute(update(MaintainedFact).where(MaintainedFact.maintenance_id == policy.id)
            .values(state="blocked", error="持续维护身份或来源需要处理"))
    return 1


async def facts(session, user, code, *, after=0, size=20, reserve_read=None):
    """Reauthorize stored evidence with the same checks used by observation history."""
    check_func(user, "rules", "view")
    if not await ready(session):
        return {"items": [], "nextAfter": None, "available": False}
    policy = await own(session, user)
    if policy is None:
        return {"items": [], "nextAfter": None, "available": True}
    await service.snapshot(session, user, code, inactive=True)
    rows = list(await session.scalars(select(MaintainedFact).where(
        MaintainedFact.maintenance_id == policy.id, MaintainedFact.condition_code == code, MaintainedFact.id > after,
    ).order_by(MaintainedFact.id).limit(size + 1)))
    output = []
    for index, fact in enumerate(rows[:size]):
        if reserve_read and index:
            await reserve_read()
        validation_issue = None
        try:
            definition = await service.snapshot(session, user, code, fact.condition_version, inactive=True)
            try:
                names, metadata = await service.compile_definition(session, user, definition, root=code, inactive_refs=True)
            except AppError as error:
                if error.status_code in (401, 403, 404) or error.status_code >= 500:
                    raise
                validation_issue, names = error.message, set()
                metadata = await resource_catalog.definition(session, user, "objects", fact.object_code)
            if not metadata.get("primaryKey"):
                raise Conflict("对象缺少可核验主键", code="OBJECT_PRIMARY_KEY_REQUIRED")
            title = next((p["api"] for p in metadata["properties"] if p.get("title") and p.get("governanceMask", "none") == "none"), metadata["primaryKey"])
            visible = await goal_reads.objects(session, user, {"objectType": fact.object_code,
                "objectIds": [fact.object_id], "fields": sorted(names | {title}), "size": 1})
            if not visible.get("rows"):
                continue
        except AppError as error:
            if error.status_code in (401, 403, 404):
                continue
            raise
        observation = await session.get(ConditionObservation, fact.observation_id) if fact.observation_id else None
        usable = bool(not validation_issue and policy.enabled and policy.access_signature == signature(user, policy.purpose)
            and fact.state == "current" and observation
            and service.observation_validity(observation, metadata)[0] == "observed")
        condition = await service.row_for(session, code)
        usable = usable and condition.enabled and not condition.retired and condition.published_version == fact.condition_version
        if observation:
            codes = observation.result.get("conditionCodes", [code])
            active = set(await session.scalars(select(BusinessCondition.code).where(BusinessCondition.code.in_(codes),
                BusinessCondition.enabled.is_(True), BusinessCondition.retired.is_(False))))
            usable = usable and not set(codes) - active
        output.append({"id": fact.code, "objectId": fact.object_id,
            "objectName": str(visible["rows"][0].get(title) or fact.object_id), "version": fact.condition_version,
            "truth": observation.result["truth"] if usable else "unknown",
            "state": "current" if usable else fact.state if fact.state != "current" else "stale",
            "observedAt": observation.observed_at.isoformat() if observation else None,
            "observationId": observation.code if observation else None,
            "reason": validation_issue or fact.error,
            "result": {**observation.result, "observationId": observation.code} if usable else None})
    return {"items": output, "nextAfter": rows[size-1].id if len(rows) > size else None, "available": True,
        "complete": bool(policy.enabled and policy.scan_complete and after == 0 and len(rows) <= size
                         and output and all(item["state"] == "current" for item in output)),
        "coverage": {"initialScanComplete": policy.scan_complete, "scope": "current_actor_and_purpose"}}
