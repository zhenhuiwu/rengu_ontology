"""Atomic rule-hit delivery through the existing personal inbox."""

from sqlalchemy import or_, select

from app.common.auth import check_func, resolve_user
from app.common.ontology import require_ontology_id
from app.common.outbox import OutboxEvent, emit
from app.core.errors import AppError, Forbidden
from app.core.schema import _fmt_dt_seconds
from app.modules.admin.models import SysUser, UserStatus
from app.modules.dynamic.row_scope import scoped_instances
from app.modules.dynamic.rules_models import HitResult, RuleHit
from app.modules.notifications.models import Notification
from app.modules.ontology.models import OntologyMember


async def notification_recipient(session, definition):
    config = (definition.get("trigger") or {}).get("notification")
    if config is not None and (
        not isinstance(config, dict)
        or set(config) != {"recipientUserId"}
        or not isinstance(config.get("recipientUserId"), str)
        or not config["recipientUserId"].strip()
        or len(config["recipientUserId"]) > 64
    ):
        raise AppError("请选择明确的站内通知收件人", code="RULE_NOTIFICATION_RECIPIENT_INVALID", status_code=422)
    code = config["recipientUserId"] if config else None
    owner = definition.get("owner")
    candidates = list(await session.scalars(
        select(SysUser).join(OntologyMember, OntologyMember.user_id == SysUser.id).where(
            OntologyMember.ontology_id == require_ontology_id(session),
            OntologyMember.role.in_(("owner", "editor", "viewer")),
            SysUser.status == UserStatus.active,
            SysUser.code == code if code else or_(SysUser.code == owner, SysUser.name == owner),
        )
    ))
    if len(candidates) != 1:
        raise AppError("通知收件人不存在、已停用或负责人姓名不唯一，请重新指定", code="RULE_NOTIFICATION_RECIPIENT_INVALID", status_code=422)
    account = candidates[0]
    user = await resolve_user(session, account.code)
    check_func(user, "rules", "view")
    return account, user


async def validate_rule_notification(session, definition):
    if definition.get("output") != "通知":
        return
    if (definition.get("autoStage") or {}).get("enabled") or (
        ((definition.get("trigger") or {}).get("automation") or {}).get("enabled")
    ):
        raise AppError("通知规则须停用告警动作和流程绑定", code="RULE_NOTIFICATION_OUTPUT_CONFLICT", status_code=422)
    return await notification_recipient(session, definition)


async def visible_notification_hits(session, user):
    return await scoped_instances(session, select(RuleHit.code), user, RuleHit.obj_kind, RuleHit.obj_id)


async def deliver_rule_notification(session, actor, rule, hit):
    """Caller holds the publication/rule lock and commits hit and delivery together."""
    from app.modules.dynamic.sections import rule_def

    if (
        rule.output.value != "通知" or hit.rule_id != rule.id or hit.rule_version != rule.version
        or hit.is_seed or hit.result != HitResult.notified
        or hit.ontology_id != require_ontology_id(session)
    ):
        raise AppError("通知来源与真实规则命中不一致", code="NOTIFICATION_SOURCE_INVALID", status_code=409)
    definition = rule_def(rule, None)
    account, recipient = await validate_rule_notification(session, definition)
    if await session.scalar((await visible_notification_hits(session, recipient)).where(RuleHit.id == hit.id)) is None:
        raise Forbidden("收件人没有此命中对象、实际来源或规则结果的当前读取权限", code="RULE_NOTIFICATION_RECIPIENT_FORBIDDEN")
    identity = f"rule-notify:{require_ontology_id(session)}:{hit.code}"
    payload = {"ontologyId": require_ontology_id(session), "ruleId": rule.code,
               "ruleVersion": hit.rule_version, "hitId": hit.code, "recipientUserId": account.code}
    event = await session.scalar(select(OutboxEvent).where(OutboxEvent.event_id == identity))
    if event is None:
        event = await emit(session, "rule.notification", payload, event_id=identity)
    elif event.topic != "rule.notification" or event.payload != payload:
        raise AppError("通知幂等记录与本次命中不一致，请人工核对", code="NOTIFICATION_SOURCE_INVALID", status_code=409)
    row = await session.scalar(select(Notification).where(
        Notification.source_outbox_id == event.id, Notification.recipient_id == account.id,
        Notification.source_kind == "rule", Notification.target_code == hit.code,
    ))
    if row is None:
        row = Notification(
            source_kind="rule", source_outbox_id=event.id, target_code=hit.code,
            recipient_id=account.id, title=f"规则通知：{rule.name}"[:200],
            description="规则已命中，请打开命中记录查看当前权限下的结果。",
            created_at=hit.at, created_by=actor.id,
        )
        session.add(row)
        await session.flush()
    # Inbox persistence is the channel's delivery receipt, in the same transaction as the hit.
    event.dispatched_at, event.attempts, event.last_error = hit.at, 1, None
    await session.flush()
    return {"notificationId": str(row.id), "recipientUserId": account.code, "notificationStatus": "delivered"}


async def rule_notification_receipt(session, hit, *, user, related_hit=None):
    codes = {hit.code}
    if related_hit is not None:
        codes.add(related_hit.code)
    visible = set(await session.scalars((await visible_notification_hits(session, user)).where(RuleHit.code.in_(codes))))
    if visible != codes:
        raise Forbidden("当前身份没有历史命中及实际来源的读取权限，未返回通知回执",
                        code="RULE_NOTIFICATION_CURRENT_ACCESS_DENIED")
    receipt = (await session.execute(
        select(Notification, OutboxEvent).join(OutboxEvent, OutboxEvent.id == Notification.source_outbox_id)
        .where(Notification.source_kind == "rule", Notification.target_code == hit.code,
               OutboxEvent.event_id == f"rule-notify:{require_ontology_id(session)}:{hit.code}",
               OutboxEvent.payload["ontologyId"].as_string() == str(require_ontology_id(session)),
               OutboxEvent.payload["hitId"].as_string() == hit.code,
               OutboxEvent.payload["ruleVersion"].as_string() == str(hit.rule_version),
               OutboxEvent.topic == "rule.notification", OutboxEvent.dispatched_at.is_not(None))
    )).first()
    if receipt is None:
        return None
    row, event = receipt
    return {"notificationId": str(row.id), "recipientUserId": event.payload.get("recipientUserId"),
            "notificationStatus": "delivered", "deliveredAt": _fmt_dt_seconds(event.dispatched_at),
            "readAt": _fmt_dt_seconds(row.read_at) if row.read_at else None}
