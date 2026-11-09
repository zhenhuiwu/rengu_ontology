"""Rule inbox contracts with isolated sessions, no business actions."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select

from app.core.errors import AppError, Forbidden
from app.modules.dynamic import rule_notifications as notifications
from app.modules.dynamic.rules_models import HitResult, RuleHit, RuleOutput, RuleStatus


@pytest.mark.asyncio
@pytest.mark.parametrize("config", [{}, {"recipientUserId": ""}, {"recipientUserId": 4},
                                   {"recipientUserId": "U1", "channel": "email"}])
async def test_rule_notification_rejects_ambiguous_recipient_contract(config):
    session = SimpleNamespace(scalars=AsyncMock())
    with pytest.raises(AppError, match="收件人"):
        await notifications.notification_recipient(session, {"trigger": {"notification": config}})
    session.scalars.assert_not_awaited()


@pytest.mark.asyncio
async def test_rule_notification_rejects_duplicate_owner_names(monkeypatch):
    monkeypatch.setattr(notifications, "require_ontology_id", lambda session: 8)
    session = SimpleNamespace(scalars=AsyncMock(return_value=[SimpleNamespace(id=1), SimpleNamespace(id=2)]))
    with pytest.raises(AppError) as error:
        await notifications.notification_recipient(session, {"owner": "同名负责人", "trigger": {}})
    assert error.value.code == "RULE_NOTIFICATION_RECIPIENT_INVALID"


@pytest.mark.asyncio
@pytest.mark.parametrize("binding", [{"autoStage": {"enabled": True}},
                                    {"trigger": {"automation": {"enabled": True}}}])
async def test_notify_output_rejects_alert_effect_bindings(binding):
    with pytest.raises(AppError) as error:
        await notifications.validate_rule_notification(None, {"output": "通知", **binding})
    assert error.value.code == "RULE_NOTIFICATION_OUTPUT_CONFLICT"


@pytest.mark.asyncio
async def test_rule_delivery_is_idempotent_and_permission_failure_never_succeeds(monkeypatch):
    from app.modules.dynamic import sections

    at = datetime(2026, 11, 8, tzinfo=UTC)
    rule = SimpleNamespace(id=3, version=2, code="R-NOTIFY", name="真实通知", output=RuleOutput.notify)
    hit = SimpleNamespace(id=50, code="RH-NOTIFY", rule_id=3, rule_version=2,
                          ontology_id=8, is_seed=False, result=HitResult.notified, at=at)
    account, recipient = SimpleNamespace(id=5, code="U5"), SimpleNamespace(id="U5")
    event = SimpleNamespace(id=91, topic="rule.notification", dispatched_at=None, attempts=0,
                            payload={"ontologyId": 8, "ruleId": "R-NOTIFY", "ruleVersion": 2,
                                     "hitId": hit.code, "recipientUserId": "U5"})
    row = SimpleNamespace(id=101)
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[hit.code, event, row]),
                              add=Mock(), flush=AsyncMock())
    monkeypatch.setattr(notifications, "require_ontology_id", lambda session: 8)
    monkeypatch.setattr(sections, "rule_def", lambda rule, action: {"output": "通知"})
    monkeypatch.setattr(notifications, "validate_rule_notification", AsyncMock(return_value=(account, recipient)))
    monkeypatch.setattr(notifications, "visible_notification_hits", AsyncMock(return_value=select(RuleHit.code)))
    emit = AsyncMock()
    monkeypatch.setattr(notifications, "emit", emit)

    result = await notifications.deliver_rule_notification(session, SimpleNamespace(id="U1"), rule, hit)
    assert result == {"notificationId": "101", "recipientUserId": "U5", "notificationStatus": "delivered"}
    assert event.dispatched_at == at
    emit.assert_not_awaited()
    session.add.assert_not_called()

    session.scalar = AsyncMock(return_value=None)
    with pytest.raises(Forbidden) as error:
        await notifications.deliver_rule_notification(session, SimpleNamespace(id="U1"), rule, hit)
    assert error.value.code == "RULE_NOTIFICATION_RECIPIENT_FORBIDDEN"
    emit.assert_not_awaited()


@pytest.mark.asyncio
async def test_notification_storage_failure_cannot_return_success(monkeypatch):
    from app.modules.dynamic import sections

    rule = SimpleNamespace(id=3, version=2, code="R-NOTIFY", name="真实通知", output=RuleOutput.notify)
    hit = SimpleNamespace(id=50, code="RH-NOTIFY", rule_id=3, rule_version=2,
                          ontology_id=8, is_seed=False, result=HitResult.notified, at=datetime(2026, 11, 8, tzinfo=UTC))
    event = SimpleNamespace(id=91, dispatched_at=None)
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[hit.code, None, None]),
                              add=Mock(), flush=AsyncMock(side_effect=RuntimeError("storage unavailable")))
    monkeypatch.setattr(notifications, "require_ontology_id", lambda session: 8)
    monkeypatch.setattr(sections, "rule_def", lambda rule, action: {"output": "通知"})
    monkeypatch.setattr(notifications, "validate_rule_notification", AsyncMock(return_value=(SimpleNamespace(id=5, code="U5"), SimpleNamespace(id="U5"))))
    monkeypatch.setattr(notifications, "visible_notification_hits", AsyncMock(return_value=select(RuleHit.code)))
    monkeypatch.setattr(notifications, "emit", AsyncMock(return_value=event))
    with pytest.raises(RuntimeError, match="storage unavailable"):
        await notifications.deliver_rule_notification(session, SimpleNamespace(id="U1"), rule, hit)
    assert event.dispatched_at is None


@pytest.fixture
def event_notify_runtime(monkeypatch):
    from app.common import source_read, sql_guard
    from app.core import config
    from app.modules.dynamic import event_rule_runtime as runtime
    from app.modules.event import delivery
    from app.modules.governance import dynamic_guard, policy

    at = datetime(2026, 11, 8, tzinfo=UTC)
    rule = SimpleNamespace(id=3, code="R-NOTIFY", version=2, status=RuleStatus.published,
        expr="event.amount > 0", conds=[], logic="且", dedupe="规则+事件ID", cooldown="1小时",
        trigger={"kind": "事件", "eventId": "Changed", "enabled": True, "timezone": "UTC"},
        obj_kind="Order", output=RuleOutput.notify, level=SimpleNamespace(value="中"), auto_stage={"enabled": False})
    definition = {"id": "Changed", "version": "v1", "objKind": "Order", "payload": []}
    bound = {"version": 2, "expr": rule.expr, "conds": [], "logic": "且", "dedupe": rule.dedupe,
             "cooldown": rule.cooldown, "trigger": rule.trigger, "objKind": "Order",
             "output": "通知", "level": "中", "autoStage": rule.auto_stage}
    event = SimpleNamespace(code="EV-NOTIFY", is_seed=False, is_test=False, outcome=None,
        payload={"amount": 5}, definition_snapshot=definition, release_id=7, ingested_at=at,
        occurred_at=at, ontology_id=8, obj_kind="Order", object_id="ORDER-1", obj_label="订单1")
    release = SimpleNamespace(id=7, snapshot={"rules": {rule.code: bound}, "eventTypes": {"Changed": definition}})
    obj = SimpleNamespace(code="Order")
    user = SimpleNamespace(id="U1")
    session = SimpleNamespace(info={"ontology_id": 8}, scalar=AsyncMock(), add=Mock(), flush=AsyncMock())
    expression = SimpleNamespace(columns={}, bindings={}, relation_calls={}, run=AsyncMock(return_value=(True, "5")))
    receipt = {"notificationId": "101", "recipientUserId": "U5", "notificationStatus": "delivered"}
    monkeypatch.setattr(runtime, "resolve_user", AsyncMock(return_value=user))
    monkeypatch.setattr(runtime, "check_func", lambda *_: None)
    monkeypatch.setattr(runtime, "get_adapter", lambda _: SimpleNamespace(xact_lock=AsyncMock()))
    monkeypatch.setattr(runtime.ReleaseRepo, "latest", AsyncMock(return_value=release))
    monkeypatch.setattr(policy, "enforce", AsyncMock())
    monkeypatch.setattr(delivery, "authorize_object", AsyncMock())
    monkeypatch.setattr(dynamic_guard, "event_payload", AsyncMock())
    monkeypatch.setattr(runtime, "validate_fields", lambda *_: None)
    monkeypatch.setattr(runtime, "filter_matches", lambda *_: True)
    monkeypatch.setattr(sql_guard, "governed_tables", lambda *_: {"order": SimpleNamespace(object_type="Order", inherit=None)})
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(display_tz="UTC"))
    monkeypatch.setattr(runtime, "bind_event_expression", AsyncMock(return_value=expression))
    monkeypatch.setattr(runtime, "dedupe_spec", lambda *_: ("notify-key", None))
    monkeypatch.setattr(source_read, "record", lambda *_: None)
    monkeypatch.setattr(source_read, "snapshot", lambda *_: None)
    monkeypatch.setattr(runtime, "deliver_rule_notification", AsyncMock(return_value=receipt))
    monkeypatch.setattr(runtime, "rule_notification_receipt", AsyncMock(return_value=receipt))
    monkeypatch.setattr(runtime, "stage_action", AsyncMock(side_effect=AssertionError("notify must not create actions")))
    return SimpleNamespace(runtime=runtime, event=event, rule=rule, obj=obj, user=user,
                           session=session, at=at, receipt=receipt, expression=expression)


@pytest.mark.asyncio
@pytest.mark.parametrize("duplicate", [False, True])
async def test_event_notify_uses_notified_dedupe_and_never_creates_an_alert(event_notify_runtime, duplicate):
    env = event_notify_runtime
    original = SimpleNamespace(code="RH-ORIGINAL", result=HitResult.notified) if duplicate else None
    env.session.scalar.side_effect = [env.event, env.rule, None, env.obj, original, 0]
    result = await env.runtime._dispatch(env.session, env.user, rule_code=env.rule.code, event_id=env.event.code)
    assert result["status"] == ("deduped" if duplicate else "notified")
    assert result["notificationId"] == "101" and result["alertId"] is None
    assert len(env.session.add.call_args_list) == 1
    hit = env.session.add.call_args.args[0]
    assert isinstance(hit, RuleHit) and hit.result == (HitResult.deduped if duplicate else HitResult.notified)
    query = env.session.scalar.await_args_list[4].args[0]
    assert HitResult.notified in query.compile().params.values()
    env.expression.run.assert_awaited_once_with(env.event.payload, env.event.occurred_at)
    env.runtime.stage_action.assert_not_awaited()
    if duplicate:
        env.runtime.deliver_rule_notification.assert_not_awaited()
        env.runtime.rule_notification_receipt.assert_awaited_once_with(env.session, original, user=env.user, related_hit=hit)
    else:
        env.session.flush.assert_awaited()
        env.runtime.deliver_rule_notification.assert_awaited_once_with(env.session, env.user, env.rule, hit)


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_receipt", [False, True])
@pytest.mark.parametrize("deduped", [False, True])
async def test_event_notification_rerun_requires_original_receipt_without_redelivery(event_notify_runtime, missing_receipt, deduped):
    env = event_notify_runtime
    previous = SimpleNamespace(code="RH-PREVIOUS", result=HitResult.deduped if deduped else HitResult.notified,
                               at=env.at, dedupe_key="notify-key", seq=5)
    scalars = [env.event, env.rule, previous]
    if deduped:
        scalars.append(SimpleNamespace(code="RH-ORIGINAL", result=HitResult.notified))
    env.session.scalar.side_effect = scalars
    if missing_receipt:
        env.runtime.rule_notification_receipt.return_value = None
        with pytest.raises(AppError, match="缺少真实站内通知回执"):
            await env.runtime._dispatch(env.session, env.user, rule_code=env.rule.code, event_id=env.event.code)
    else:
        result = await env.runtime._dispatch(env.session, env.user, rule_code=env.rule.code, event_id=env.event.code)
        assert result["status"] == ("deduped" if deduped else "notified")
        assert result["evaluationMode"] == "prior_result"
        assert result["notificationId"] == "101" and result["hitId"] == previous.code
    env.runtime.deliver_rule_notification.assert_not_awaited()
    env.runtime.bind_event_expression.assert_not_awaited()
    env.session.add.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("read_succeeded", [False, True])
async def test_internal_rule_matches_carry_only_actually_captured_source_proof(monkeypatch, read_succeeded):
    from app.common.source_read import record
    from app.modules.dynamic import rule_runtime

    session = SimpleNamespace(info={"function_batch": object()})
    async def evaluate(session, *_args, **_kwargs):
        if read_succeeded:
            record(session, [{"objectType": "Device", "mode": "current-object",
                              "readAt": "2026-11-08T00:00:00Z"}])
        return {"_matches": [{"objId": "device-1", "objLabel": "设备1", "value": "1"}]}

    monkeypatch.setattr(rule_runtime, "_run_rule", evaluate)
    result = await rule_runtime.run_rule(session, SimpleNamespace(id="U1"), {}, {}, object(), internal=True)
    match = result["_matches"][0]
    if read_succeeded:
        assert match["sourceRead"] == result["sourceRead"]
        assert match["sourceRead"]["dataSources"][0]["objectType"] == "Device"
    else:
        assert "sourceRead" not in match and "sourceRead" not in result


@pytest.mark.asyncio
async def test_manual_scheduled_notification_retains_match_proof_without_worker_run_result(monkeypatch):
    from app.modules.dynamic import scheduler

    at = datetime(2026, 11, 8, tzinfo=UTC)
    source_read = {"schemaVersion": 1, "dataSources": [
        {"objectType": "Device", "mode": "current-object", "readAt": "2026-11-08T00:00:00Z"}]}
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[SimpleNamespace(display_name="设备"), 0, None, None]),
                              add=Mock(), flush=AsyncMock())
    rule = SimpleNamespace(id=3, code="R-NOTIFY", version=2, obj_kind="Device", output=RuleOutput.notify,
                           trigger={"timezone": "UTC"}, expr="Device.id >= 1", ontology_id=8,
                           dedupe="规则 + 设备 + 日期", cooldown="1 小时")
    run = SimpleNamespace(id=9, ontology_id=8, rule_version=2, scheduled_at=at, result=None)
    item = {"objId": "device-1", "objLabel": "设备1", "value": "1", "sourceRead": source_read}
    deliver = AsyncMock(return_value={"notificationId": "101"})
    monkeypatch.setattr(notifications, "deliver_rule_notification", deliver)
    counts = await scheduler.create_alerts(session, SimpleNamespace(id="U1"), rule, run, [item])
    hit = session.add.call_args.args[0]
    assert isinstance(hit, RuleHit) and hit.source_read == source_read
    assert counts["notifications"] == 1 and counts["alerts"] == 0
    assert deliver.await_args.args[-1] is hit


@pytest.mark.asyncio
@pytest.mark.parametrize("visible_codes", [[], ["RH-ORIGINAL"], ["RH-DEDUPED"]])
async def test_current_actor_must_see_original_and_deduped_sources_before_receipt(monkeypatch, visible_codes):
    session = SimpleNamespace(scalars=AsyncMock(return_value=visible_codes), execute=AsyncMock(), add=Mock(), flush=AsyncMock())
    user = SimpleNamespace(id="U1")
    original, deduped = SimpleNamespace(code="RH-ORIGINAL"), SimpleNamespace(code="RH-DEDUPED")
    monkeypatch.setattr(notifications, "visible_notification_hits", AsyncMock(return_value=select(RuleHit.code)))
    with pytest.raises(Forbidden) as error:
        await notifications.rule_notification_receipt(session, original, user=user, related_hit=deduped)
    assert error.value.code == "RULE_NOTIFICATION_CURRENT_ACCESS_DENIED"
    session.execute.assert_not_awaited()
    session.add.assert_not_called()
    session.flush.assert_not_awaited()


@pytest.mark.asyncio
async def test_current_actor_reads_existing_receipt_without_modifying_it(monkeypatch):
    at = datetime(2026, 11, 8, tzinfo=UTC)
    row = SimpleNamespace(id=101, read_at=at)
    event = SimpleNamespace(dispatched_at=at, payload={"recipientUserId": "U5"})
    session = SimpleNamespace(info={"ontology_id": 8}, scalars=AsyncMock(return_value=["RH-ORIGINAL", "RH-DEDUPED"]),
        execute=AsyncMock(return_value=SimpleNamespace(first=lambda: (row, event))), add=Mock(), flush=AsyncMock())
    monkeypatch.setattr(notifications, "visible_notification_hits", AsyncMock(return_value=select(RuleHit.code)))
    result = await notifications.rule_notification_receipt(session, SimpleNamespace(code="RH-ORIGINAL", rule_version=2),
        user=SimpleNamespace(id="U1"), related_hit=SimpleNamespace(code="RH-DEDUPED"))
    assert result["notificationId"] == "101" and result["notificationStatus"] == "delivered"
    assert row.read_at is at and event.dispatched_at is at
    session.add.assert_not_called()
    session.flush.assert_not_awaited()
