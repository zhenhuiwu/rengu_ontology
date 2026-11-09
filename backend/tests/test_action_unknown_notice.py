"""Unrun regressions: queue is not unknown, original uncertain facts recover without business sends."""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.common import outbox
from app.contracts.actions import SubmitResult, SubmitStatus
from app.core.errors import AppError
from app.modules.dynamic.models import ActionStatus
from app.modules.dynamic.service import ActionService
from app.modules.integration import execution
from app.modules.integration.emitter import DatabaseEventEmitter
from app.modules.integration.models import CallResult

CONTRACT = {"id": "unknown", "api": "ActionOutcomeUnknown", "version": "v1", "digest": "fixed"}


@asynccontextmanager
async def savepoint():
    yield


def facts():
    run = SimpleNamespace(id=1, code="ACT-1", ontology_id=8, type_version="v1", idem_key="stable",
        status=ActionStatus.unknown, review_snapshot={}, sys_code="EXT-1", elapsed_ms=120)
    call = SimpleNamespace(code="CALL-1", action_run_id=1, attempt=1, result=CallResult.unknown,
                           msg="HTTP_RESULT_UNKNOWN", idem_key="stable", elapsed_ms=120)
    return run, call


def test_queued_action_never_emits_unknown_event():
    run, _ = facts()
    run.status = ActionStatus.executing
    service = object.__new__(ActionService)
    service.catalog = SimpleNamespace(system_name=lambda _code: "ERP", timeout_sec=lambda _code: "5")
    service.ports = SimpleNamespace(submitter=SimpleNamespace(submit=AsyncMock(return_value=SubmitResult(
        SubmitStatus.UNKNOWN, code="QUEUED", elapsed_ms=0))), emitter=SimpleNamespace(emit=AsyncMock()))
    service.session, service._log = SimpleNamespace(flush=AsyncMock()), AsyncMock()
    asyncio.run(service._submit(run))
    assert run.status == ActionStatus.unknown and run.result_code == "QUEUED"
    service.ports.emitter.emit.assert_not_called()


def test_unknown_notice_outbox_failure_keeps_frozen_fact_and_safe_recovery_marker(monkeypatch):
    run, call = facts()
    frozen = "2030-01-01T00:00:00+00:00"
    run.review_snapshot = {"unknownEvent": {"occurredAt": frozen}}
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[None, None]),
                              begin_nested=savepoint, refresh=AsyncMock())
    monkeypatch.setattr(execution, "unknown_event_contract", AsyncMock(return_value=CONTRACT))
    monkeypatch.setattr(outbox, "emit", AsyncMock(side_effect=AppError(
        "private connector secret", code="EVENT_UNAVAILABLE")))
    assert asyncio.run(execution.retain_unknown_notice(session, run, call)) is None
    marker = run.review_snapshot["unknownEvent"]
    assert marker["state"] == "failed" and marker["errorCode"] == "EVENT_UNAVAILABLE"
    assert marker["occurredAt"] == frozen and "private" not in str(marker)
    assert marker["eventContract"] == CONTRACT
    assert call.result == CallResult.unknown and call.attempt == 1


def test_unknown_event_failure_then_manual_retry_reuses_identity_without_business_submit(monkeypatch):
    run, _ = facts()
    data = {"ontologyId": 8, "runId": run.code, "callId": "CALL-1", "typeVersion": "v1",
            "eventId": "original-unknown", "occurredAt": "2030-01-01T00:00:00+00:00", "elapsedMs": 120,
            "eventContract": CONTRACT}
    run.review_snapshot = {"unknownEvent": {**data, "state": "pending"}}
    row = SimpleNamespace(payload=data, event_id=data["eventId"], attempts=0,
                          dispatched_at=None, last_error=None)
    session = SimpleNamespace(scalar=AsyncMock(return_value=row), begin_nested=savepoint, refresh=AsyncMock())
    emit = AsyncMock(side_effect=AppError("private", code="EVENT_UNAVAILABLE"))
    monkeypatch.setattr(DatabaseEventEmitter, "emit", emit)
    monkeypatch.setattr("app.modules.dynamic.repo.ActionRunRepo.add_log", AsyncMock())
    submit = AsyncMock()
    monkeypatch.setattr(execution.DatabaseActionSubmitter, "submit", submit)
    assert not asyncio.run(execution.apply_unknown_notice(session, run))
    assert run.review_snapshot["unknownEvent"]["state"] == "failed"
    emit.side_effect = None
    assert asyncio.run(execution.apply_unknown_notice(session, run, retry=True))
    assert row.attempts == 2 and run.review_snapshot["unknownEvent"]["occurredAt"] == data["occurredAt"]
    assert emit.call_args_list[0].args[0] == emit.call_args_list[1].args[0] == data["eventId"]
    submit.assert_not_called()


def test_retained_legacy_unknown_is_referenced_without_replaying_subscribers(monkeypatch):
    run, call = facts()
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[None, "dynamic:legacy"]),
                              begin_nested=savepoint, refresh=AsyncMock())
    row = SimpleNamespace(dispatched_at=None)
    monkeypatch.setattr(outbox, "emit", AsyncMock(return_value=row))
    asyncio.run(execution.retain_unknown_notice(session, run, call))
    assert row.dispatched_at is not None
    assert run.review_snapshot["unknownEvent"]["retainedEventId"] == "dynamic:legacy"
    session.scalar = AsyncMock(return_value=row)
    emit = AsyncMock()
    monkeypatch.setattr(DatabaseEventEmitter, "emit", emit)
    assert asyncio.run(execution.apply_unknown_notice(session, run))
    emit.assert_not_called()


def test_pending_unknown_fact_blocks_deletion_even_when_outbox_creation_failed():
    from app.modules.dynamic.record_delete import action_reason

    run, _ = facts()
    run.status, run.deleted_at = ActionStatus.reconciled, None
    run.review_snapshot = {"unknownEvent": {"state": "failed"}}
    assert asyncio.run(action_reason(None, run)) is not None


@pytest.mark.parametrize("result,attempt,msg", [
    (CallResult.succeeded, 1, "SUCCESS"), (CallResult.failed, 1, "FAILED"),
    (CallResult.unknown, 0, execution.QUEUED), (CallResult.unknown, 1, execution.CLAIMED),
])
def test_only_real_uncertain_attempt_can_create_unknown_fact(result, attempt, msg):
    run, call = facts()
    call.result, call.attempt, call.msg = result, attempt, msg
    with pytest.raises(AppError):
        asyncio.run(execution.retain_unknown_notice(None, run, call))


def test_historical_unknown_keeps_original_time_and_wait_after_later_success(monkeypatch):
    from app.modules.integration import action_edits, action_effects, emitter, reconcile
    from app.modules.machine import principal

    run, call = facts()
    run.status, run.elapsed_ms = ActionStatus.reconciled, 999
    run.review_snapshot = {"unknownEvent": {"eventId": "original-unknown", "callId": call.code,
        "typeVersion": "v1", "elapsedMs": 120, "occurredAt": "2030-01-01T00:00:00+00:00",
        "eventContract": CONTRACT}}
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[run, call, SimpleNamespace(code="EXT-1"), None, run]))
    monkeypatch.setattr(action_edits, "execution_definition", AsyncMock(return_value={"api": "operate"}))
    monkeypatch.setattr(execution, "unknown_event_contract", AsyncMock(return_value=CONTRACT))
    monkeypatch.setattr(principal, "resolve_actor", AsyncMock(return_value=SimpleNamespace()))
    monkeypatch.setattr(action_effects, "retain_effects", AsyncMock())
    monkeypatch.setattr(reconcile.DatabaseReconcileScheduler, "ensure", AsyncMock())
    receive = AsyncMock()
    monkeypatch.setattr(emitter, "receive", receive)
    call.actor = "U-1"
    asyncio.run(DatabaseEventEmitter(session).emit("original-unknown", "ActionOutcomeUnknown", {"actionRunId": run.code}))
    envelope = receive.call_args.args[1]
    assert envelope.occurred_at == datetime(2030, 1, 1, tzinfo=UTC)
    assert envelope.payload["waitedMs"] == 120 and run.status == ActionStatus.reconciled


def test_standard_event_digest_covers_schema_and_subscriptions_without_workspace_revision():
    definition = {"id": "unknown", "api": "ActionOutcomeUnknown", "version": "v1",
                  "payload": [{"api": "runId", "type": "字符串"}], "subscribers": [{"ruleId": "R-1"}]}
    expected = execution.standard_event_contract(definition)
    assert execution.standard_event_contract(dict(reversed(list(definition.items())))) == expected
    for change in ({"subscribers": [{"ruleId": "R-2"}]}, {"payload": [{"api": "runId", "type": "整数"}]}):
        assert execution.standard_event_contract({**definition, **change})["digest"] != expected["digest"]


def test_contract_lookup_does_not_depend_on_unrelated_release_revisions(monkeypatch):
    from app.modules.action.models import TypeStatus
    from app.modules.event import sections
    from app.modules.versioning.repo import ReleaseRepo

    row = SimpleNamespace(status=TypeStatus.published, retired_release_id=None)
    session = SimpleNamespace(scalars=AsyncMock(return_value=[row]))
    monkeypatch.setattr(sections, "event_def", lambda _row: {"id": "unknown", "api": "ActionOutcomeUnknown",
        "version": "v1", "source": "动作", "objectApi": "ActionRun", "objKind": None, "subscribers": []})
    latest = AsyncMock(side_effect=AssertionError("Unrelated release must not gate this contract"))
    monkeypatch.setattr(ReleaseRepo, "latest", latest)
    assert asyncio.run(execution.unknown_event_contract(session))["version"] == "v1"
    latest.assert_not_called()


def test_changed_standard_event_contract_never_borrows_new_subscribers(monkeypatch):
    from app.modules.integration import emitter

    run, call = facts()
    run.review_snapshot = {"unknownEvent": {"eventId": "original-unknown", "callId": call.code,
        "typeVersion": "v1", "elapsedMs": 120, "occurredAt": "2030-01-01T00:00:00+00:00",
        "eventContract": CONTRACT}}
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[run, call]))
    monkeypatch.setattr(execution, "unknown_event_contract", AsyncMock(return_value={**CONTRACT, "digest": "new"}))
    receive = AsyncMock()
    monkeypatch.setattr(emitter, "receive", receive)
    with pytest.raises(AppError) as changed:
        asyncio.run(DatabaseEventEmitter(session).emit("original-unknown", "ActionOutcomeUnknown", {"actionRunId": run.code}))
    assert changed.value.code == "ACTION_UNKNOWN_EVENT_CONTRACT_CHANGED"
    receive.assert_not_called()
