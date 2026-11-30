"""External observations invalidate relevant goals without enlarging their write scope."""

from copy import deepcopy
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.modules.qa import goal_events


def event(**patch):
    return {
        "key": "event:E-42", "source": "events", "type": "ASSET_CHANGED",
        "objectType": "Asset", "objectId": "other-record", "at": "2026-11-15T00:00:00+00:00",
        "payload": {}, **patch,
    }


def goal(state="waiting_action"):
    return SimpleNamespace(code="QT-one", state=state, next_wake_at=None, context={"goalRuntime": {
        "scope": [{"objectType": "Asset", "objectIds": ["fixed-record"]}],
        "observationObjectTypes": ["Asset", "Ticket"],
        "acceptanceState": {"root": {"elapsedSeconds": 30}},
        "world": {"status": "satisfied", "observedAt": "before"},
        "events": [], "remainingSeconds": 100,
    }})


def blocked_goal(code="GOAL_UNVERIFIABLE"):
    task = goal("blocked")
    task.task_type = "goal-agent-v1"
    task.error_code, task.error_message = code, "原失败原因"
    task.reads_used, task.model_calls_used, task.tool_calls_used = 9, 17, 22
    task.expires_at, task.lease_token, task.lease_until = None, None, None
    config = task.context["goalRuntime"]
    config.update(
        phase="unverifiable" if code == "GOAL_UNVERIFIABLE" else "not_met",
        deadline="2026-11-15T01:00:00+00:00", mode="auto",
        acceptance={"kind": "object", "objectType": "Asset", "objectId": "fixed-record", "field": "status", "expected": "closed"},
        replans=4, corrections=3, done={"original_step": "r1s002"}, retryKeys={"original-key": 1},
    )
    return task


@pytest.mark.asyncio
async def test_change_outside_fixed_scope_invalidates_metric_goal_without_exposing_record_id():
    task = goal()
    captured = []
    async def rows(statement):
        captured.append(str(statement))
        return [task]
    session = SimpleNamespace(scalar=AsyncMock(return_value=None), scalars=rows)
    await goal_events.wake_existing(session, event())
    config = task.context["goalRuntime"]
    assert 'observationObjectTypes' in captured[0] or 'context' in captured[0]
    assert config["scope"] == [{"objectType": "Asset", "objectIds": ["fixed-record"]}]
    assert config["world"]["invalidated"] and config["acceptanceState"] == {}
    assert config["eventRevision"] == 1 and config["remainingSeconds"] == 100
    assert config["events"][0]["type"] == "dependency.changed"
    assert config["events"][0]["objectId"] is None
    assert task.state == "waiting_action" and task.next_wake_at is not None


@pytest.mark.asyncio
async def test_exact_read_subject_preserves_observed_identity_without_becoming_a_write_scope():
    task = goal()
    task.context["goalRuntime"]["observationSubjects"] = [{"objectType": "Asset", "objectIds": ["other-record"]}]
    session = SimpleNamespace(scalar=AsyncMock(return_value=None), scalars=AsyncMock(return_value=[task]))
    await goal_events.wake_existing(session, event())
    config = task.context["goalRuntime"]
    assert config["events"][0]["objectId"] == "other-record"
    assert config["scope"][0]["objectIds"] == ["fixed-record"]


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["outbox", "events"])
async def test_only_native_outbox_events_can_match_the_published_object_alias(source):
    task = goal()
    session = SimpleNamespace(
        scalar=AsyncMock(return_value=SimpleNamespace(definition={"nativeObjects": {"assets": "Asset", "tickets": "Ticket"}})),
        scalars=AsyncMock(return_value=[task] if source == "outbox" else []),
    )
    await goal_events.wake_existing(session, event(source=source, type="office.ticket.changed", objectType="office.ticket",
                                                 payload={"assetId": "fixed-record"}))
    filters = session.scalars.await_args.args[0].compile().params.values()
    mapped_asset = [{"objectType": "Asset", "objectIds": ["fixed-record"]}]
    if source == "outbox":
        assert mapped_asset in filters
        assert task.context["goalRuntime"]["world"]["invalidated"]
        assert task.context["goalRuntime"]["events"][0]["type"] == "office.ticket.changed"
    else:
        session.scalar.assert_not_awaited()
        assert mapped_asset not in filters
        assert task.context["goalRuntime"]["events"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["completed", "cancelled", "budget_exhausted"])
async def test_finished_goal_is_never_revived_by_an_event(state):
    task = goal(state)
    before = deepcopy(task.context)
    await goal_events.observe(None, task, event())
    assert task.context == before and task.state == state and task.next_wake_at is None


@pytest.mark.asyncio
async def test_paused_goal_records_invalidation_without_dispatching_a_step(monkeypatch):
    add_step = AsyncMock(side_effect=AssertionError("paused goal must stay paused"))
    monkeypatch.setattr(goal_events.task_service, "add_agent_step", add_step)
    task = goal("paused")
    await goal_events.observe(None, task, event())
    assert task.state == "paused" and task.next_wake_at is None
    assert task.context["goalRuntime"]["acceptanceState"] == {}
    await goal_events.observe(None, task, event())
    assert task.context["goalRuntime"]["eventCount"] == 1
    add_step.assert_not_called()


def test_watched_types_include_fixed_read_subjects_and_global_sources():
    assert goal_events.watched_object_types([{"goalRuntime": {
        "scope": [{"objectType": "Asset", "objectIds": ["A"]}],
        "observationSubjects": [{"objectType": "Ticket", "objectIds": ["T"]}],
        "observationObjectTypes": ["Reading"],
    }}]) == {"Asset", "Ticket", "Reading"}


@pytest.mark.parametrize("read_only,phase,expected", [
    (True, "waiting_data", {"Reading"}), (False, "waiting_data", set()), (True, "planning", set()),
])
def test_passive_subjects_select_event_types_only_during_a_read_only_wait(read_only, phase, expected):
    context = {"readOnlyConstraint": read_only, "goalRuntime": {
        "phase": phase, "passiveWaitSubjects": [{"objectType": "Reading", "objectId": "R-1"}],
    }}
    assert goal_events.watched_object_types([context]) == expected


@pytest.mark.asyncio
async def test_passive_subject_wakes_verification_without_exposing_identity_or_payload():
    task = goal()
    subject = {"objectType": "Reading", "objectId": "R-1"}
    task.context["readOnlyConstraint"] = True
    task.context["goalRuntime"].update(phase="waiting_data", passiveWaitSubjects=[subject], scope=[],
                                       observationObjectTypes=[])
    session = SimpleNamespace(scalars=AsyncMock(return_value=[task]))
    await goal_events.wake_existing(session, event(**subject, payload={"value": 17}))

    filters = session.scalars.await_args.args[0].compile().params.values()
    assert [subject] in filters
    config = task.context["goalRuntime"]
    assert config["events"] == [{"id": "event:E-42", "type": "dependency.changed", "objectType": "Reading",
                                "objectId": None, "at": "2026-11-15T00:00:00+00:00"}]
    assert config["scope"] == [] and config["eventRevision"] == 1 and task.next_wake_at is not None


@pytest.mark.asyncio
async def test_older_wait_registers_and_wakes_the_pending_read_for_already_consumed_changes(monkeypatch):
    stamp = datetime(2026, 11, 15, tzinfo=UTC)
    monkeypatch.setattr(goal_events.task_service, "now", lambda: stamp)
    monkeypatch.setattr(goal_events.goal_runtime, "streaming_event_objects", AsyncMock(return_value=set()))
    task = goal()
    task.context["readOnlyConstraint"] = True
    task.context["goalRuntime"].update(phase="waiting_data", scope=[], deadline=(stamp + timedelta(hours=1)).isoformat(), acceptance={
        "kind": "object", "objectType": "Reading", "objectId": "R-1", "field": "ready", "expected": True,
    })
    task.next_wake_at = stamp + timedelta(hours=1)
    session = SimpleNamespace(scalars=AsyncMock(return_value=[task]), flush=AsyncMock())
    assert await goal_events.recover_passive_waits(session) == {"Reading"}
    config = task.context["goalRuntime"]
    assert config["passiveWaitSubjects"] == [{"objectType": "Reading", "objectId": "R-1"}]
    assert task.next_wake_at == stamp and task.state == "waiting_action"
    assert config["remainingSeconds"] == 100 and config["scope"] == []
    assert config["dataPollIntervalSeconds"] == 30


@pytest.mark.asyncio
async def test_unbound_external_event_can_wake_existing_goal_without_creating_one(monkeypatch):
    from app.modules.qa.goal_models import GoalEventSeen

    stamp = datetime(2026, 11, 15, tzinfo=UTC)
    row = SimpleNamespace(id=42, code="E-42", event_type_id=7, obj_kind="Asset", object_id="A",
                          definition_snapshot={"version": "v1"}, occurred_at=stamp, payload={"health": "normal"})
    statements = []
    batches = iter([[], [{"goalRuntime": {"observationObjectTypes": ["Asset"]}}], [], [row]])
    async def scalars(statement):
        statements.append(statement)
        return next(batches)
    session = SimpleNamespace(
        scalar=AsyncMock(side_effect=[SimpleNamespace(enabled=True), SimpleNamespace(last_id=10), SimpleNamespace(last_id=10)]),
        scalars=scalars, get=AsyncMock(return_value=SimpleNamespace(code="ASSET_CHANGED")), add=Mock(),
    )
    wake = AsyncMock()
    process = AsyncMock(side_effect=AssertionError("no binding may create a new goal"))
    monkeypatch.setattr(goal_events.goal_runtime, "schema_ready", AsyncMock(return_value=True))
    monkeypatch.setattr(goal_events, "initialize_cursors", AsyncMock())
    monkeypatch.setattr(goal_events, "wake_existing", wake)
    monkeypatch.setattr(goal_events, "_process", process)
    assert await goal_events.discover(session) == 1
    assert wake.await_args.args[1]["key"] == "event:E-42"
    assert isinstance(session.add.call_args.args[0], GoalEventSeen)
    assert "Asset" in str(statements[-1].compile().params)
    process.assert_not_called()


@pytest.mark.asyncio
async def test_proven_any_condition_remains_complete_when_an_unneeded_metric_is_unknown(monkeypatch):
    from app.db import dialects
    from app.modules.qa import readonly
    from app.modules.qa.goal_acceptance import evaluate as acceptance
    from app.modules.semantics import service

    at = datetime(2026, 11, 15, tzinfo=UTC)
    definition = {"name": "已就绪或指标达标", "objectType": "Asset", "freshnessSeconds": 300,
                  "expression": {"kind": "any", "children": [
                      {"kind": "field", "field": "ready", "value": True},
                      {"kind": "metric", "metric": "M-one", "metricVersion": "v1", "value": 0},
                  ]}}
    metadata = {"primaryKey": "code", "resourceVersion": "definition-v1",
                "properties": [{"api": "ready", "name": "就绪", "type": "boolean"}]}
    @asynccontextmanager
    async def shared(session):
        yield
    monkeypatch.setattr(readonly, "shared_local_reads", shared)
    monkeypatch.setattr(dialects, "get_adapter", lambda _: SimpleNamespace(xact_lock=AsyncMock()))
    monkeypatch.setattr(service, "snapshot", AsyncMock(return_value=definition))
    monkeypatch.setattr(service, "compile_definition", AsyncMock(return_value=({"ready"}, metadata)))
    monkeypatch.setattr(service.goal_reads, "objects", AsyncMock(return_value={
        "rows": [{"ready": True}], "fieldTypes": {"ready": "boolean"}, "complete": True,
        "sources": [], "observedAt": at.isoformat(),
    }))
    monkeypatch.setattr(service, "read_resource_fact", AsyncMock(side_effect=ValueError("基线缺失")))
    monkeypatch.setattr(service, "now", lambda: at)
    result = await service.evaluate(SimpleNamespace(info={}), SimpleNamespace(id="U-one"), "BC-one", 1, "A", retain=False)
    assert result["truth"] == "true" and result["complete"] is True and len(result["unresolvedFacts"]) == 1
    async def read(kind, arguments):
        return result
    verified = await acceptance({"kind": "condition", "conditionId": "BC-one", "conditionVersion": 1,
                                 "objectId": "A"}, {}, read, at)
    assert verified["status"] == "satisfied"


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["GOAL_UNVERIFIABLE", "GOAL_NOT_MET"])
async def test_relevant_change_reverifies_original_evidence_blocked_goal(monkeypatch, code):
    at = datetime(2026, 11, 15, tzinfo=UTC)
    monkeypatch.setattr(goal_events.task_service, "now", lambda: at)
    allowed = AsyncMock()
    add_step = AsyncMock()
    monkeypatch.setattr(goal_events.task_service, "require_workers_enabled", allowed)
    monkeypatch.setattr(goal_events.task_service, "add_agent_step", add_step)
    task = blocked_goal(code)
    total_reads = goal_events.task_service.operation_limit(task, "read") + 1
    task.reads_used = total_reads
    original = deepcopy(task.context["goalRuntime"])
    await goal_events.observe("session", task, event())
    config = task.context["goalRuntime"]
    assert task.state == "queued" and config["phase"] == "verifying"
    assert task.error_code is None and task.error_message is None
    assert task.expires_at == at + timedelta(seconds=100)
    assert (task.reads_used, task.model_calls_used, task.tool_calls_used) == (total_reads, 17, 22)
    for key in ("deadline", "remainingSeconds", "replans", "corrections", "done", "retryKeys", "scope"):
        assert config[key] == original[key]
    assert add_step.await_args.args == ("session", task, "goal_verify", {"eventRecovery": True, "eventRevision": 1})
    allowed.assert_awaited_once()
    await goal_events.observe("session", task, event())
    assert add_step.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,authorization,expected", [
    ("auto", "approved_plan", "plan"), ("auto", "user_auto", "auto"), ("plan", None, "plan"),
])
async def test_event_recovery_keeps_new_business_writes_under_the_original_authorization(monkeypatch, mode, authorization, expected):
    monkeypatch.setattr(goal_events.task_service, "now", lambda: datetime(2026, 11, 15, tzinfo=UTC))
    monkeypatch.setattr(goal_events.task_service, "require_workers_enabled", AsyncMock())
    monkeypatch.setattr(goal_events.task_service, "add_agent_step", AsyncMock())
    task = blocked_goal()
    task.context["goalRuntime"].update(mode=mode, authorization=authorization)
    await goal_events.observe(None, task, event())
    assert task.context["goalRuntime"]["mode"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["paused", "unknown", "failed", "permission", "effect_unknown", "deadline",
                                 "active_expiry", "pending_resource", "cancel_requested"])
async def test_event_cannot_bypass_non_evidence_blockers_or_original_budget(monkeypatch, case):
    at = datetime(2026, 11, 15, tzinfo=UTC)
    monkeypatch.setattr(goal_events.task_service, "now", lambda: at)
    add_step = AsyncMock()
    monkeypatch.setattr(goal_events.task_service, "add_agent_step", add_step)
    monkeypatch.setattr(goal_events.task_service, "require_workers_enabled", AsyncMock())
    task = blocked_goal()
    config = task.context["goalRuntime"]
    if case in ("paused", "unknown", "failed"):
        task.state = case
    elif case == "permission":
        task.error_code = "NO_PERMISSION"
    elif case == "effect_unknown":
        task.error_code, config["phase"] = "GOAL_EFFECT_UNVERIFIED", "effect_mismatch"
    elif case == "deadline":
        config["deadline"] = at.isoformat()
    elif case == "active_expiry":
        task.expires_at = at
    elif case == "pending_resource":
        config["waiting"] = {"resources": [{"kind": "action", "id": "original-action"}]}
    else:
        config["cancelRequested"] = True
    state, error = task.state, task.error_code
    await goal_events.observe(None, task, event())
    assert task.state == state and task.error_code == error
    add_step.assert_not_called()


@pytest.mark.asyncio
async def test_event_recovery_with_no_saved_active_time_never_dispatches_work(monkeypatch):
    service = goal_events.task_service
    at = datetime(2026, 11, 15, tzinfo=UTC)
    monkeypatch.setattr(service, "now", lambda: at)
    monkeypatch.setattr(service, "require_workers_enabled", AsyncMock())
    monkeypatch.setattr(service, "add_agent_step", AsyncMock())
    actor = AsyncMock()
    monkeypatch.setattr(service, "actor", actor)
    task = blocked_goal()
    task.id = 1
    task.context["goalRuntime"]["remainingSeconds"] = 0
    session = SimpleNamespace(scalar=AsyncMock(return_value=task), scalars=AsyncMock(return_value=[]))

    @asynccontextmanager
    async def sessions(*args, **kwargs):
        yield session

    monkeypatch.setattr(service, "sessions", sessions)
    await goal_events.observe(session, task, event())
    assert task.expires_at == at
    assert await service.claim(task.code, 1) is None
    assert task.state == "budget_exhausted" and task.error_code == "QA_TASK_BUDGET_EXHAUSTED"
    actor.assert_not_awaited()


@pytest.mark.asyncio
async def test_event_keeps_the_retry_time_and_charges_for_a_full_read_window(monkeypatch):
    service = goal_events.task_service
    at = datetime(2026, 11, 15, tzinfo=UTC)
    monkeypatch.setattr(service, "now", lambda: at)
    task = blocked_goal()
    task.state = "waiting_action"
    limit = service.operation_limit(task, "read")
    service.quota.reserve(task, at, count=limit)
    retry_at = service.quota.usage(task, at).retry_at
    task.next_wake_at = retry_at
    task.context["goalRuntime"].update(phase="read_rate_limited", rateWait={"kind": "read", "retryAt": retry_at.isoformat()})
    total_reads = task.reads_used

    await goal_events.observe(None, task, event())
    assert task.context["goalRuntime"]["eventRevision"] == 1
    assert task.state == "waiting_action" and task.next_wake_at == retry_at
    assert task.reads_used == total_reads and service.quota.usage(task, at).remaining == 0


@pytest.mark.asyncio
async def test_administrator_pause_keeps_new_evidence_without_requeuing(monkeypatch):
    from app.core.errors import AppError

    monkeypatch.setattr(goal_events.task_service, "now", lambda: datetime(2026, 11, 15, tzinfo=UTC))
    monkeypatch.setattr(goal_events.task_service, "require_workers_enabled", AsyncMock(side_effect=AppError(
        "当前本体已暂停", code="WORKSPACE_PAUSED", status_code=409)))
    add_step = AsyncMock()
    monkeypatch.setattr(goal_events.task_service, "add_agent_step", add_step)
    task = blocked_goal()
    await goal_events.observe(None, task, event())
    assert task.state == "blocked" and task.context["goalRuntime"]["world"]["invalidated"]
    assert task.context["goalRuntime"]["remainingSeconds"] == 100
    add_step.assert_not_called()


@pytest.mark.asyncio
async def test_recovery_never_extends_the_absolute_deadline(monkeypatch):
    at = datetime(2026, 11, 15, tzinfo=UTC)
    monkeypatch.setattr(goal_events.task_service, "now", lambda: at)
    monkeypatch.setattr(goal_events.task_service, "require_workers_enabled", AsyncMock())
    monkeypatch.setattr(goal_events.task_service, "add_agent_step", AsyncMock())
    task = blocked_goal()
    task.context["goalRuntime"]["deadline"] = (at + timedelta(seconds=30)).isoformat()
    await goal_events.observe(None, task, event())
    assert task.expires_at == at + timedelta(seconds=30)
    assert task.context["goalRuntime"]["remainingSeconds"] == 100
