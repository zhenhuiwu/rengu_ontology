"""Durable subscriber execution. An HTTP acknowledgement or staged action is required for success."""

import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import httpx
from sqlalchemy import exists, func, or_, select, tuple_

from app.common.auth import check_func, resolve_user, row_filter
from app.common.ontology import require_ontology_id
from app.common.row_filter import is_deny_all, to_sql
from app.common.sql_guard import governed_tables
from app.core.config import get_settings
from app.core.errors import AppError
from app.db.dialects import get_adapter
from app.modules.action.condition_expr import Unavailable
from app.modules.event.delivery_history import failure_code, record, safe_error_details, safe_result
from app.modules.event.models import Event, EventDelivery, EventDeliveryRecord, EventOutcome
from app.modules.event.schemas import FieldOut
from app.modules.integration.adapters import forbidden_metadata_host, pin_http_target, tls_verify
from app.modules.integration.signing import (
    SigningSecretInvalid,
    backoff,
    encode_body,
    resolve_secret,
    retry_budget,
    retryable_status,
    signed_headers,
)

logger = logging.getLogger(__name__)

INTERVAL = timedelta(minutes=1)
PREFLIGHT_WAIT_LIMIT = timedelta(minutes=15)
# Automatic waiting is only for conditions expected to resolve without changing the definition.
PREFLIGHT_WAIT_ERRORS = frozenset({"EVENT_OBJECT_NOT_SYNCED", "ORDERING_PREDECESSOR_UNRESOLVED"})
PERMISSION_ERRORS = frozenset({"EVENT_OBJECT_FORBIDDEN", "EVENT_OBJECT_AMBIGUOUS", "NO_PERMISSION", "UNAUTHORIZED"})
RETRY_SCHEDULED = "HTTP_RETRY_SCHEDULED"
DEFAULT_HTTP_RETRIES = 3
SECRET_KEYS = ("token", "test_token", "signing_secret", "test_signing_secret")


def execution_now() -> datetime:
    """Operational deadlines advance even when the business/demo clock is frozen."""
    return datetime.now(UTC)  # noqa: TID251 - delivery deadlines require the wall clock


def signing_secret(route: dict, is_test: bool) -> bytes | None:
    try:
        return resolve_secret(route.get("test_signing_secret" if is_test else "signing_secret"))
    except SigningSecretInvalid as exc:
        raise Unavailable(str(exc)) from None


def http_retries(route: dict) -> int:
    return retry_budget(route.get("max_retries", DEFAULT_HTTP_RETRIES))


def routes() -> dict:
    value = get_settings().event_delivery_routes
    if value is None:
        return {}
    try:
        data = json.loads(value.get_secret_value())
        if not isinstance(data, dict) or any(not isinstance(v, dict) for v in data.values()):
            raise ValueError
        return data
    except (ValueError, TypeError):
        raise AppError("事件投递路由配置无效", code="EVENT_ROUTES_INVALID", status_code=503) from None


def delivery_key(event: Event, name: str) -> str:
    identity = f"{event.code}\0{name}"
    if event.ontology_id != 1:  # Existing retail delivery keys remain valid for reconciliation.
        identity = f"{event.ontology_id}\0{identity}"
    digest = hashlib.sha256(identity.encode()).hexdigest()
    return f"event-{digest}"


def http_target(route: dict, is_test: bool) -> str:
    settings = get_settings()
    if not settings.event_delivery_http_enabled:
        raise Unavailable("HTTP_DELIVERY_DISABLED")
    endpoint = route.get("test_url" if is_test else "url")
    if not isinstance(endpoint, str) or not endpoint:
        raise Unavailable("TEST_CHANNEL_NOT_CONFIGURED" if is_test else "HTTP_ROUTE_NOT_CONFIGURED")
    if is_test and endpoint == route.get("url"):
        raise Unavailable("TEST_CHANNEL_MUST_BE_SEPARATE")
    parts = urlsplit(endpoint)
    if (
        parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or not parts.hostname
        or forbidden_metadata_host(parts.hostname)
        or parts.scheme not in ("http", "https")
        or any(ord(char) < 32 or ord(char) == 127 for char in endpoint)
    ):
        raise Unavailable("HTTP_ROUTE_INVALID")
    if route.get("idempotent") is not True:
        raise Unavailable("HTTP_IDEMPOTENCY_NOT_CONFIRMED")
    signing_secret(route, is_test)  # A configured but unusable secret blocks the send.
    tls_verify()  # Validate the CA before an attempt is claimed.
    return endpoint


async def authorize_object(session, user, event: Event, level: str = "manage") -> None:
    """A production payload leaves the process only for an explicitly granted real object row."""
    check_func(user, "event-types", level)
    ontology_id = require_ontology_id(session)
    if event.ontology_id != ontology_id or user.ontology_id != ontology_id:
        raise AppError("订阅身份无对象行权限", code="EVENT_OBJECT_FORBIDDEN", status_code=403)
    from app.common.sql_guard import ensure_governed_tables

    session.info["composition_viewer"] = user
    await ensure_governed_tables(session)
    from app.modules.data.object_composition import enforce_sources
    await enforce_sources(session, user, [event.obj_kind])
    mapping = next(
        (
            g
            for g in governed_tables(ontology_id, session).values()
            if g.object_type == event.obj_kind and not g.inherit
        ),
        None,
    )
    expr = await row_filter(user, event.obj_kind or "")
    if mapping is None or is_deny_all(expr):
        raise AppError("订阅身份无对象行权限", code="EVENT_OBJECT_FORBIDDEN", status_code=403)
    from app.common.object_identity import identity_rows, row_identity_column, row_source, source_columns

    source = row_source(mapping)
    row_id = row_identity_column(mapping, source)
    references = identity_rows(mapping, unique_only=False).subquery()
    query = select(row_id).where(row_id == references.c.row_id, references.c.identity == event.object_id)
    if mapping.scope_column in source.c:
        query = query.where(source.c[mapping.scope_column] == user.ontology_id)
    identities = list(await session.scalars(query.limit(2)))
    if not identities:
        # Only an unrestricted object grant may distinguish an empty external mirror from denial.
        # Partial RLS grants keep missing and non-visible identities indistinguishable.
        if expr is None and mapping.source_sql:
            raise AppError("对象数据尚未同步，请先检查外部数据同步", code="EVENT_OBJECT_NOT_SYNCED", status_code=409)
        raise AppError("对象不存在或不在订阅身份授权范围", code="EVENT_OBJECT_FORBIDDEN", status_code=403)
    if len(identities) != 1:
        if expr is not None:
            # A hidden collision must neither reveal another row nor authorize its visible twin.
            raise AppError("对象不存在或不在订阅身份授权范围", code="EVENT_OBJECT_FORBIDDEN", status_code=403)
        raise AppError("事件对象身份缺失或不唯一", code="EVENT_OBJECT_AMBIGUOUS", status_code=403)
    if expr is not None:
        authorized = query.where(to_sql(expr, source_columns(mapping, source), user.attrs, mapping.links))
        if await session.scalar(authorized.limit(1)) is None:
            raise AppError("对象不存在或不在订阅身份授权范围", code="EVENT_OBJECT_FORBIDDEN", status_code=403)


def route_for(event: Event, delivery: EventDelivery) -> dict:
    definition = event.definition_snapshot or {}
    key = f"{definition.get('id', '')}/{delivery.subscriber_name}"
    configured = routes()
    route = configured.get(f"{event.ontology_id}/{key}")
    if route is None and event.ontology_id == 1:
        route = configured.get(key)
    return route or {}


async def resolved_route(session, event: Event, delivery: EventDelivery) -> dict:
    configured = route_for(event, delivery)
    if configured:
        return configured
    sub = delivery.subscription
    definition = event.definition_snapshot
    if event.is_test or not isinstance(sub, dict) or not isinstance(definition, dict) or not isinstance(definition.get("subscribers"), list) or sub.get("kind") != "规则" or sub.get("status") != "启用" or not sub.get("ruleId") or sub not in definition["subscribers"]:
        return {}
    from app.modules.dynamic.rules_models import Rule, RuleStatus
    from app.modules.event.models import EventSubscription, SubscriberKind, SubscriberStatus
    from app.modules.versioning.repo import ReleaseRepo

    subscription = await session.scalar(select(EventSubscription).where(
        EventSubscription.event_type_id == event.event_type_id, EventSubscription.name == delivery.subscriber_name,
        EventSubscription.kind == SubscriberKind.rule, EventSubscription.status == SubscriberStatus.enabled,
        EventSubscription.rule_code == sub["ruleId"],
    ))
    release = await ReleaseRepo(session).latest()
    if release is None or release.id != event.release_id:
        raise Unavailable("EVENT_RELEASE_CHANGED_REQUIRES_REVIEW")
    rule = await session.scalar(select(Rule).where(Rule.code == sub["ruleId"]))
    snapshot = release.snapshot if release and release.id == event.release_id else None
    bound = (snapshot.get("rules") or {}).get(sub["ruleId"]) if isinstance(snapshot, dict) else None
    if not subscription or not rule or rule.status == RuleStatus.disabled or rule.version is None or not isinstance(bound, dict):
        return {}
    trigger = bound.get("trigger") or {}
    if ((snapshot.get("eventTypes") or {}).get(definition.get("id")) != definition
        or bound.get("version") != rule.version or trigger != rule.trigger
        or trigger.get("kind") != "事件" or trigger.get("enabled") is not True
        or trigger.get("eventId") != definition.get("id") or bound.get("objKind") != event.obj_kind
        or not isinstance(trigger.get("runAsUserId"), str) or not trigger["runAsUserId"]):
        return {}
    return {"rule_code": rule.code, "user": trigger["runAsUserId"], "rule_version": rule.version, "release_id": release.id}


def route_fingerprint(route: dict) -> str:
    # Credentials may rotate; recipient, execution identity and mapping must stay bound to the attempt.
    binding = {key: value for key, value in route.items() if key not in SECRET_KEYS}
    return hashlib.sha256(json.dumps(binding, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def object_order_lock(event_type_id: int, obj_kind: str, object_id: str) -> str:
    # Shared with ingress: the claim sees every accepted predecessor before advancing the stream.
    return "event.order:" + json.dumps([event_type_id, obj_kind, object_id], ensure_ascii=False)


async def check_order(session, event: Event, delivery: EventDelivery, route: dict) -> bool:
    """Called under the object transaction lock; committed attempts are the durable watermark."""
    declared = (event.definition_snapshot or {}).get("ordering") if not route.get("ordering") else None
    if route.get("ordering") != "object" and not (
        not route.get("ordering") and declared in ("object", "同一目标对象有序")
    ):
        raise Unavailable("ORDERING_CHANNEL_NOT_CONFIGURED")
    if not event.obj_kind or not event.object_id or not event.occurred_at or not event.code:
        raise Unavailable("ORDERING_OBJECT_IDENTITY_REQUIRED")
    stream = (
        Event.event_type_id == event.event_type_id,
        Event.obj_kind == event.obj_kind,
        Event.object_id == event.object_id,
        Event.is_seed.is_(False),
        Event.is_test.is_(False),
        Event.definition_snapshot.is_not(None),
        Event.outcome != EventOutcome.deduped,
    )
    position = tuple_(Event.occurred_at, Event.code.collate("C"))
    current = tuple_(event.occurred_at, event.code)
    later = await session.scalar(
        select(Event.code)
        .join(EventDelivery, EventDelivery.event_id == Event.id)
        .where(
            *stream,
            EventDelivery.attempts > 0,
            position > current,
        )
        .limit(1)
    )
    if later is not None:
        # A send cannot be undone; late arrivals are retained but never inserted before a claimed send.
        delivery.state, delivery.error = "quarantined", "ORDERING_LATE_EVENT_QUARANTINED"
        delivery.finished_at, delivery.next_at = execution_now(), None
        delivery.result = None
        return False
    # shortcut: reuse the type/time index; add an object-domain index if retained streams outgrow it.
    predecessors = await session.execute(
        select(Event.code, Event.definition_snapshot, EventDelivery.id)
        .outerjoin(EventDelivery, EventDelivery.event_id == Event.id)
        .where(
            *stream,
            position < current,
            or_(
                EventDelivery.id.is_(None),
                EventDelivery.state.not_in(("delivered", "confirmed", "skipped", "quarantined")),
            ),
        )
        .order_by(Event.occurred_at, Event.code.collate("C"))
    )
    for code, snapshot, predecessor_id in predecessors:
        if predecessor_id is None and isinstance(snapshot, dict):
            subscribers = snapshot.get("subscribers")
            if isinstance(subscribers, list) and not any(
                isinstance(s, dict) and s.get("status") == "启用" for s in subscribers
            ):
                continue
        delivery.result = {"blockedByEventId": code}
        raise Unavailable("ORDERING_PREDECESSOR_UNRESOLVED")
    return True


async def discover(session, event_code: str | None = None) -> None:
    """Only accepted new events have trustworthy definition snapshots; invalid snapshots never execute."""
    events = await session.scalars(
        select(Event)
        .where(
            Event.outcome == EventOutcome.pending,
            Event.is_seed.is_(False),
            Event.definition_snapshot.is_not(None),
            *([Event.code == event_code] if event_code is not None else []),
            ~exists(select(EventDelivery.id).where(EventDelivery.event_id == Event.id)),
        )
        .order_by(Event.id)
        .with_for_update(of=Event, skip_locked=True)
        .limit(200)
    )
    for event in events:
        definition = event.definition_snapshot
        if not isinstance(definition, dict) or not isinstance(definition.get("subscribers"), list):
            event.outcome, event.summary = EventOutcome.failed, "未投递：入站定义快照不完整，须人工核查"
            continue
        subscribers = definition["subscribers"]
        names = [s.get("name") for s in subscribers if isinstance(s, dict)]
        if (
            len(names) != len(subscribers)
            or any(not isinstance(n, str) or not n.strip() for n in names)
            or len(set(names)) != len(names)
        ):
            event.outcome, event.summary = EventOutcome.failed, "未投递：订阅定义快照无效，须人工核查"
            continue
        for subscriber in subscribers:
            session.add(
                EventDelivery(
                    event_id=event.id,
                    created_at=execution_now(),
                    subscriber_name=subscriber["name"],
                    subscription=subscriber,
                    state="skipped" if subscriber.get("status") != "启用" else "pending",
                    next_at=execution_now(),
                    finished_at=execution_now() if subscriber.get("status") != "启用" else None,
                    created_by="internal:event",
                    error="SUBSCRIPTION_DISABLED" if subscriber.get("status") != "启用" else None,
                )
            )
        if not subscribers:
            # An event type without subscribers is inert, not a failed delivery.
            event.outcome, event.summary = EventOutcome.delivered, "无订阅方，无需投递"
        else:
            await session.flush()
            await aggregate(session, event)
    await session.flush()


async def locked_event(session, event_id: int) -> Event:
    # A worker may have read this identity before waiting for another subscriber.
    # Refresh only Event, never the pending delivery result in this transaction.
    with session.no_autoflush:
        return await session.scalar(
            select(Event)
            .where(Event.id == event_id)
            .with_for_update(of=Event)
            .execution_options(populate_existing=True)
        )


async def aggregate(session, event: Event) -> None:
    # Serialize the shared summary and replace any pre-lock optimistic version.
    event = await locked_event(session, event.id)
    deliveries = list(await session.scalars(select(EventDelivery).where(EventDelivery.event_id == event.id)))
    event.subscriber_count = sum(d.state == "delivered" for d in deliveries)
    states = {d.state for d in deliveries}
    if states & {"pending", "processing"}:
        event.outcome = EventOutcome.partial if event.subscriber_count else EventOutcome.pending
    elif states & {"failed", "unknown", "quarantined"}:
        event.outcome = EventOutcome.partial if event.subscriber_count else EventOutcome.failed
    elif event.subscriber_count:
        event.outcome = (
            EventOutcome.alert_created
            if any(
                d.state == "delivered"
                and (d.result or {}).get("status") == "alert_created"
                and (d.result or {}).get("alertId")
                for d in deliveries
            )
            else EventOutcome.delivered
        )
    elif states & {"confirmed", "skipped"}:
        event.outcome = EventOutcome.partial
    else:
        event.outcome = EventOutcome.pending
    pending = sum(d.state in ("pending", "processing") for d in deliveries)
    failed = sum(d.state in ("failed", "unknown", "quarantined") for d in deliveries)
    skipped = sum(d.state == "skipped" for d in deliveries)
    confirmed = sum(d.state == "confirmed" for d in deliveries)
    event.summary = (
        f"订阅投递：成功 {event.subscriber_count}，人工确认 {confirmed}，待处理 {pending}，"
        f"失败/未知 {failed}，跳过 {skipped}"
    )
    if deliveries and not states & {"pending", "processing"} and event.ingested_at:
        event.latency_ms = max(0, round((execution_now() - event.ingested_at).total_seconds() * 1000))


def preflight_failure(delivery: EventDelivery, error: str) -> None:
    """Preflight never increments external attempts; its separate wait has a fixed deadline."""
    now = execution_now()
    deadline = delivery.created_at + PREFLIGHT_WAIT_LIMIT if delivery.created_at else now
    delivery.error = error
    if error in PREFLIGHT_WAIT_ERRORS and now < deadline:
        delivery.state, delivery.finished_at = "pending", None
        delivery.next_at = min(now + INTERVAL, deadline)
    else:
        delivery.state, delivery.finished_at, delivery.next_at = "failed", now, None


async def prepare(session, delivery_id: int) -> bool:
    """Commit processing before any side effect; a crashed worker never blindly repeats a send."""
    from app.modules.event.simulation import filter_matches

    candidate = await session.get(EventDelivery, delivery_id)
    if candidate is None:
        return False
    event = await session.get(Event, candidate.event_id)
    if not event.is_test:
        await get_adapter(session).xact_lock(
            session, object_order_lock(event.event_type_id, event.obj_kind, event.object_id)
        )
    delivery = await session.scalar(
        select(EventDelivery)
        .where(EventDelivery.id == delivery_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        delivery is None
        or delivery.state != "pending"
        or (delivery.next_at is not None and delivery.next_at > execution_now())
    ):
        return False
    event = await locked_event(session, delivery.event_id)
    before = (delivery.state, delivery.error, delivery.result)
    previous = {"previousError": before[1], "previousResult": safe_result(before[2])}
    delivery.result = None
    wait_expired = (
        before[1] in PREFLIGHT_WAIT_ERRORS
        and (not delivery.created_at or execution_now() >= delivery.created_at + PREFLIGHT_WAIT_LIMIT)
    )
    prior_terminal_error = before[1] and before[1] not in PREFLIGHT_WAIT_ERRORS and before[1] != RETRY_SCHEDULED
    if prior_terminal_error or wait_expired:
        # Legacy preflight failures used to poll forever. A repaired config/grant must not replay them.
        # An explicit audited retry clears the error and revalidates the original snapshot.
        preflight_failure(delivery, before[1])
        record(session, delivery, "preflight", detail={**previous, "requiresManualRetry": True})
        await aggregate(session, event)
        return False
    try:
        definition = event.definition_snapshot
        if (
            not isinstance(definition, dict)
            or any(key not in definition for key in ("id", "version", "objKind", "payload", "subscribers"))
            or not isinstance(definition.get("payload"), list)
            or not isinstance(definition.get("subscribers"), list)
            or not isinstance(delivery.subscription, dict)
            or delivery.subscription not in definition["subscribers"]
            or not definition.get("id")
            or not definition.get("version")
            or (not event.is_test and (not event.ingested_at or not event.envelope_hash))
        ):
            raise Unavailable("DELIVERY_SNAPSHOT_INCOMPLETE")
        fields = [FieldOut.model_validate(f) for f in event.definition_snapshot["payload"]]
        from app.modules.governance.dynamic_guard import delivery_payload
        await delivery_payload(session, event, delivery)
        try:
            matched = filter_matches(delivery.subscription.get("filter", ""), fields, event.payload or {})
        except Unavailable:
            delivery.state, delivery.error = "failed", "FILTER_NOT_EXECUTABLE"
            delivery.finished_at, delivery.next_at = execution_now(), None
            record(session, delivery, "preflight", detail=previous)
            await aggregate(session, event)
            return False
        if not matched:
            delivery.state, delivery.error = "skipped", "FILTER_NOT_MATCHED"
            delivery.finished_at, delivery.next_at = execution_now(), None
            record(session, delivery, "preflight", detail=previous)
            await aggregate(session, event)
            return False
        route = await resolved_route(session, event, delivery)
        if not route:
            raise Unavailable("DELIVERY_ROUTE_NOT_CONFIGURED")
        if route.get("action_type") and route.get("rule_code"):
            raise Unavailable("DELIVERY_ROUTE_CONFLICT")
        if not event.is_test and (route.get("rule_code") or route.get("action_type")):
            from app.modules.versioning.repo import ReleaseRepo

            release = await ReleaseRepo(session).latest()
            if release is None or release.id != event.release_id:
                raise Unavailable("EVENT_RELEASE_CHANGED_REQUIRES_REVIEW")
        if event.is_test and (route.get("action_type") or route.get("rule_code")):
            raise Unavailable("BUSINESS_TEST_CHANNEL_NOT_CONFIGURED")
        if route.get("rule_code") and (
            delivery.subscription.get("kind") != "规则"
            or delivery.subscription.get("ruleId") not in (None, "", route["rule_code"])
        ):
            raise Unavailable("RULE_SUBSCRIPTION_MISMATCH")
        auto_attempt = 1
        if delivery.attempts or before[1] == RETRY_SCHEDULED:
            last = await session.scalar(
                select(EventDeliveryRecord)
                .where(
                    EventDeliveryRecord.delivery_id == delivery.id,
                    EventDeliveryRecord.kind.in_(("attempt_started", "disposition")),
                )
                .order_by(EventDeliveryRecord.id.desc())
                .limit(1)
            )
            auto_attempt = next_auto_attempt(
                last, delivery.attempts, http_retries(route), before[1], route_fingerprint(route),
            )
        if not event.is_test:
            if not route.get("user"):
                raise Unavailable("DELIVERY_IDENTITY_NOT_CONFIGURED")
            user = await resolve_user(session, route["user"])
            await authorize_object(session, user, event)
            ordered = route.get("ordering") == "object" or event.definition_snapshot.get("ordering") not in (
                None,
                "",
                "不保证",
            )
            if ordered and not await check_order(session, event, delivery, route):
                record(session, delivery, "preflight", detail=previous)
                await aggregate(session, event)
                return False
        if not (route.get("action_type") or route.get("rule_code")):
            http_target(route, event.is_test)
        delivery.state, delivery.started_at = "processing", execution_now()
        delivery.attempts += 1
        delivery.error, delivery.result = None, None
        record(
            session,
            delivery,
            "attempt_started",
            detail={
                "routeFingerprint": route_fingerprint(route),
                "autoAttempt": auto_attempt,
                **previous,
            },
        )
        return True
    except (Unavailable, AppError) as exc:
        preflight_failure(delivery, failure_code(exc))
        if before != (delivery.state, delivery.error, delivery.result):
            record(session, delivery, "preflight", detail={
                **previous, "errorDetails": safe_error_details(exc, "preflight"),
            })
        await aggregate(session, event)
        return False
    except (ValueError, TypeError, KeyError):
        delivery.state, delivery.error = "failed", "DELIVERY_DEFINITION_INVALID"
        delivery.finished_at, delivery.next_at = execution_now(), None
        record(session, delivery, "preflight", detail=previous)
        await aggregate(session, event)
        return False


async def execute(session, delivery_id: int) -> None:
    candidate = await session.get(EventDelivery, delivery_id)
    if candidate is None or candidate.state != "processing":
        return
    event = await session.get(Event, candidate.event_id)
    if candidate.subscription.get("kind") == "规则" or route_for(event, candidate).get("rule_code"):
        # Publication precedes object/event locks, matching the public rule entry point.
        await get_adapter(session).xact_lock(session, "ontology.publish")
    if not event.is_test:
        await get_adapter(session).xact_lock(
            session, object_order_lock(event.event_type_id, event.obj_kind, event.object_id)
        )
    delivery = await session.scalar(
        select(EventDelivery)
        .where(EventDelivery.id == delivery_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if delivery is None or delivery.state != "processing":
        return
    event = await locked_event(session, delivery.event_id)
    error_details = None
    try:
        route = await resolved_route(session, event, delivery)
        started = await session.scalar(
            select(EventDeliveryRecord)
            .where(
                EventDeliveryRecord.delivery_id == delivery.id,
                EventDeliveryRecord.kind == "attempt_started",
                EventDeliveryRecord.attempt == delivery.attempts,
            )
            .order_by(EventDeliveryRecord.id.desc())
            .limit(1)
        )
        if started is None or (started.detail or {}).get("routeFingerprint") != route_fingerprint(route):
            raise Unavailable("DELIVERY_ROUTE_BINDING_CHANGED")
        from app.modules.governance.dynamic_guard import delivery_payload
        await delivery_payload(session, event, delivery,
            "external" if not (route.get("rule_code") or route.get("action_type")) else "filter")
        if route.get("action_type") and route.get("rule_code"):
            raise Unavailable("DELIVERY_ROUTE_CONFLICT")
        if route.get("rule_code"):
            if event.is_test:
                raise Unavailable("BUSINESS_TEST_CHANNEL_NOT_CONFIGURED")
            if delivery.subscription.get("kind") != "规则" or delivery.subscription.get("ruleId") not in (
                None,
                "",
                route["rule_code"],
            ):
                raise Unavailable("RULE_SUBSCRIPTION_MISMATCH")
            from app.contracts.rules import dispatch_event_rule

            user = await resolve_user(session, route["user"])
            await authorize_object(session, user, event)
            async with session.begin_nested():
                result = await dispatch_event_rule(
                    session, user, rule_code=route["rule_code"], event_id=event.code
                )
            delivery.result = {
                key: result[key]
                for key in (
                    "ruleId",
                    "ruleVersion",
                    "hitId",
                    "alertId",
                    "status",
                    "evaluationMode", "evaluatedAt",
                    "metricAt", "metricDataMode",
                    "notificationId", "recipientUserId", "notificationStatus",
                    "actionStatus",
                    "actionReason",
                    "actionId",
                    "automationRunId", "automationStatus",
                )
                if key in result
            }
        elif route.get("action_type"):
            if event.is_test:
                raise Unavailable("ACTION_TEST_CHANNEL_NOT_CONFIGURED")
            from app.contracts.actions import stage_event_action
            from app.modules.versioning.repo import ReleaseRepo

            user = await resolve_user(session, route["user"])
            await authorize_object(session, user, event)
            release = await ReleaseRepo(session).latest()
            if release is None or release.id != event.release_id:
                raise Unavailable("ACTION_RELEASE_CHANGED_REQUIRES_REVIEW")
            mapping = route.get("params")
            from app.modules.event.payload_schema import field_paths, payload_value

            fields = [FieldOut.model_validate(f) for f in event.definition_snapshot["payload"]]
            declared = field_paths(fields)
            if not isinstance(mapping, dict) or any(
                not isinstance(v, str) or v not in declared for v in mapping.values()
            ):
                raise Unavailable("ACTION_PARAMETER_MAPPING_INVALID")
            try:
                params = {k: payload_value(event.payload or {}, v, fields) for k, v in mapping.items()}
            except KeyError:
                raise Unavailable("ACTION_PARAMETER_MAPPING_INVALID") from None
            async with session.begin_nested():
                result = await stage_event_action(
                    session,
                    user,
                    action_type_code=route["action_type"],
                    event_id=event.code,
                    params=params,
                    obj_kind=event.obj_kind,
                    obj_id=event.object_id,
                )
            delivery.result = {"actionId": result["id"], "status": result["status"]}
        else:
            # Configuration is rechecked after the claim transaction; it may have changed.
            endpoint = http_target(route, event.is_test)
            if not event.is_test:
                await authorize_object(session, await resolve_user(session, route["user"]), event)
            secret = signing_secret(route, event.is_test)
            headers = {
                "Idempotency-Key": delivery_key(event, delivery.subscriber_name),
                "X-Ontology-Id": str(event.ontology_id),
            }
            token = route.get("test_token" if event.is_test else "token")
            if token:
                headers["Authorization"] = f"Bearer {token}"
            auto_attempt = int((started.detail or {}).get("autoAttempt", 1))
            envelope = {
                "ontologyId": event.ontology_id,
                "eventId": event.code,
                "eventType": event.definition_snapshot["id"],
                "occurredAt": event.occurred_at.isoformat(),
                "objectType": event.producer_object_type,
                "objectId": event.object_id,
                "payload": event.payload,
                "isTest": event.is_test,
                "ontologyVersion": event.release.ver if event.release else None,
                "typeVersion": event.definition_snapshot.get("version"),
                "traceId": event.trace_id,
            }
            body = encode_body(envelope)
            headers = signed_headers(headers, body, secret)
            try:
                pinned_endpoint, host_header, extensions = await pin_http_target(endpoint)
                headers.update(host_header)
            except ValueError:
                raise Unavailable("HTTP_ROUTE_INVALID") from None
            try:
                async with (
                    httpx.AsyncClient(
                        timeout=15, follow_redirects=False, trust_env=False, verify=tls_verify()
                    ) as client,
                    client.stream("POST", pinned_endpoint, content=body, headers=headers, extensions=extensions) as response,
                ):
                    delivery.result = {"httpStatus": response.status_code}
                    retry_after = response.headers.get("Retry-After")
            except httpx.RequestError:
                if schedule_retry(delivery, auto_attempt, http_retries(route), None):
                    await finish_retry(session, delivery, event, secret is not None)
                    return
                raise
            status = delivery.result["httpStatus"]
            retries = http_retries(route)
            if retryable_status(status) and schedule_retry(delivery, auto_attempt, retries, retry_after):
                await finish_retry(session, delivery, event, secret is not None)
                return
            if not 200 <= status < 300:
                raise Unavailable("HTTP_SUBSCRIBER_REJECTED")
        delivery.state, delivery.error = "delivered", None
    except httpx.RequestError:
        delivery.state, delivery.error = "unknown", "HTTP_RESULT_UNKNOWN_REQUIRES_REVIEW"
    except (AppError, Unavailable) as exc:
        delivery.state = "failed"
        delivery.error = failure_code(exc)
        error_details = safe_error_details(exc, "execution")
    except Exception as exc:
        # Exception messages and local values can contain credentials or payloads.
        trace = exc.__traceback__
        frames = []
        while trace:
            module = trace.tb_frame.f_globals.get("__name__", "")
            if module.startswith("app."):
                frames.append(f"{module}:{trace.tb_lineno}")
            trace = trace.tb_next
        original = getattr(exc, "orig", None)
        logger.error("Event delivery interrupted: %s original=%s sqlstate=%s app=%s",
                     type(exc).__name__, type(original).__name__ if original else "none",
                     getattr(original, "sqlstate", None), " > ".join(frames))
        delivery.state, delivery.error = "unknown", "EXECUTION_INTERRUPTED_REQUIRES_REVIEW"
    delivery.finished_at, delivery.next_at = execution_now(), None
    record(session, delivery, "attempt_finished", detail=(
        {"errorDetails": error_details} if error_details else None
    ))
    await aggregate(session, event)
    await session.flush()


def next_auto_attempt(started, attempts: int, retries: int, error: str | None, fingerprint: str) -> int:
    """Only an audited manual retry resets the budget; intervening waits retain it and the recipient."""
    detail = started.detail if started is not None else None
    previous = detail.get("autoAttempt") if isinstance(detail, dict) else None
    if (
        started is not None and started.kind == "disposition" and started.attempt == attempts
        and isinstance(detail, dict) and detail.get("decision") in ("retry", "supplement")
        and error != RETRY_SCHEDULED
    ):
        return 1
    if (
        started is None or started.kind != "attempt_started" or started.attempt != attempts
        or type(previous) is not int or not 1 <= previous <= attempts or previous > retries
        or error not in PREFLIGHT_WAIT_ERRORS | {RETRY_SCHEDULED}
    ):
        raise Unavailable("HTTP_RETRY_HISTORY_INVALID_REQUIRES_REVIEW")
    if detail.get("routeFingerprint") != fingerprint:
        raise Unavailable("DELIVERY_ROUTE_BINDING_CHANGED")
    return previous + 1


def schedule_retry(delivery: EventDelivery, auto_attempt: int, retries: int, retry_after: str | None) -> bool:
    """Retry on the same row/Idempotency-Key; the worker picks it up again once next_at is due."""
    if type(auto_attempt) is not int or not 1 <= auto_attempt <= retries:
        return False
    delivery.state, delivery.error = "pending", RETRY_SCHEDULED
    delivery.finished_at, delivery.next_at = None, execution_now() + backoff(auto_attempt, retry_after)
    return True


async def finish_retry(session, delivery: EventDelivery, event: Event, signed: bool) -> None:
    record(
        session,
        delivery,
        "attempt_finished",
        detail={"retryable": True, "signed": signed, "nextAt": delivery.next_at.isoformat()},
    )
    await aggregate(session, event)
    await session.flush()


async def recover(session, delivery_id: int | None = None) -> None:
    rows = await session.scalars(
        select(EventDelivery)
        .where(
            EventDelivery.state == "processing",
            EventDelivery.started_at < execution_now() - timedelta(minutes=5),
            *([EventDelivery.id == delivery_id] if delivery_id is not None else []),
        )
        .with_for_update(skip_locked=True)
        .limit(200)
    )
    for delivery in rows:
        delivery.state, delivery.error = "unknown", "WORKER_INTERRUPTED_REQUIRES_REVIEW"
        delivery.finished_at = execution_now()
        record(session, delivery, "attempt_interrupted")
        await aggregate(session, await session.get(Event, delivery.event_id))


async def due(session) -> list[int]:
    # One round per subscription before its next item; recent service breaks ties across batches.
    # shortcut: aggregate retained history; add a subscription cursor if this scan becomes costly.
    served = (
        select(Event.event_type_id.label("type_id"), EventDelivery.subscriber_name.label("subscriber"),
               func.max(EventDelivery.started_at).label("last_served"))
        .join(Event, Event.id == EventDelivery.event_id)
        .group_by(Event.event_type_id, EventDelivery.subscriber_name)
        .subquery()
    )
    candidates = (
        select(EventDelivery.id, EventDelivery.next_at, served.c.last_served,
               func.row_number().over(
                   partition_by=(Event.event_type_id, EventDelivery.subscriber_name),
                   order_by=(EventDelivery.next_at.asc().nulls_first(), EventDelivery.id),
               ).label("round"))
        .join(Event, Event.id == EventDelivery.event_id)
        .join(served, (served.c.type_id == Event.event_type_id)
              & (served.c.subscriber == EventDelivery.subscriber_name))
        .where(EventDelivery.state == "pending",
               or_(EventDelivery.next_at.is_(None), EventDelivery.next_at <= execution_now()))
        .subquery()
    )
    return list(
        await session.scalars(
            select(candidates.c.id)
            .order_by(candidates.c.round, candidates.c.last_served.asc().nulls_first(),
                      candidates.c.next_at.asc().nulls_first(), candidates.c.id)
            .limit(200)
        )
    )
