"""Data waits persist one original verification checkpoint without periodic model calls."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.modules.qa import goal_runtime
from app.modules.qa.goal_contracts import DECISION


@pytest.mark.asyncio
async def test_wait_keeps_original_budget_and_wakes_at_absolute_deadline(monkeypatch):
    stamp = datetime(2026, 11, 15, tzinfo=UTC)
    monkeypatch.setattr(goal_runtime.task_service, "now", lambda: stamp)
    add = AsyncMock()
    monkeypatch.setattr(goal_runtime.task_service, "add_agent_step", add)
    task = SimpleNamespace(
        expires_at=stamp + timedelta(seconds=123),
        state="running",
        next_wake_at=None,
        reads_used=10,
        model_calls_used=4,
    )
    config = {"deadline": (stamp + timedelta(days=1)).isoformat(), "eventRevision": 3}
    await goal_runtime.wait_for_data(None, task, config, "等待位置补齐")
    assert task.state == "waiting_action" and task.next_wake_at == stamp + timedelta(days=1)
    assert task.expires_at is None and config["remainingSeconds"] == 123
    assert task.reads_used == 10 and task.model_calls_used == 4
    assert add.await_args.args[2:] == ("goal_verify", {"monitoringData": True, "waitAtEventRevision": 3})


@pytest.mark.asyncio
async def test_read_only_wait_checks_once_after_subscribing_then_waits_for_an_event(monkeypatch):
    stamp = datetime(2026, 11, 15, tzinfo=UTC)
    deadline = stamp + timedelta(hours=1)
    monkeypatch.setattr(goal_runtime.task_service, "now", lambda: stamp)
    monkeypatch.setattr(goal_runtime.task_service, "actor", AsyncMock(return_value=None))
    monkeypatch.setattr(goal_runtime, "_refresh_goal_trace", AsyncMock())
    monkeypatch.setattr(goal_runtime, "streaming_event_objects", AsyncMock(return_value={"Asset", "Reading"}))
    add = AsyncMock()
    monkeypatch.setattr(goal_runtime.task_service, "add_agent_step", add)
    reading = {"kind": "object", "objectType": "Reading", "objectId": "R-1", "field": "ready", "expected": True}
    asset = {**reading, "objectType": "Asset", "objectId": "A-1"}
    config = {"acceptance": {"kind": "all", "children": [reading, {"kind": "any", "children": [
        asset, {"kind": "sustained", "children": [reading]},
    ]}]}, "scope": [], "deadline": deadline.isoformat(), "eventRevision": 3}
    task = SimpleNamespace(context={"readOnlyConstraint": True, "goalRuntime": config},
                           expires_at=stamp + timedelta(seconds=123))

    await goal_runtime.wait_for_data(None, task, config, "等待就绪")
    assert task.next_wake_at == stamp and config["phase"] == "waiting_data"
    assert config["passiveWaitSubjects"] == [
        {"objectType": "Asset", "objectId": "A-1"}, {"objectType": "Reading", "objectId": "R-1"},
    ]
    config["eventRevision"] = 4
    step = SimpleNamespace(operation="goal_verify", params=add.await_args.args[3])
    await goal_runtime.commit(None, task, step, {"status": "pending", "eventRevision": 4})
    config = task.context["goalRuntime"]
    assert task.state == "waiting_action" and task.next_wake_at == deadline
    assert config["dataPollIntervalSeconds"] is None
    assert config["scope"] == [] and config["remainingSeconds"] == 123
    assert [call.args[2:] for call in add.await_args_list] == [
        ("goal_verify", {"monitoringData": True, "waitAtEventRevision": 3}),
        ("goal_verify", {"monitoringData": True, "waitAtEventRevision": 4}),
    ]


@pytest.mark.asyncio
async def test_mixed_criteria_keep_the_object_listener_and_schedule_periodic_read(monkeypatch):
    stamp = datetime(2026, 11, 15, tzinfo=UTC)
    monkeypatch.setattr(goal_runtime.task_service, "now", lambda: stamp)
    monkeypatch.setattr(goal_runtime.task_service, "actor", AsyncMock(return_value=None))
    monkeypatch.setattr(goal_runtime, "_refresh_goal_trace", AsyncMock())
    add = AsyncMock()
    monkeypatch.setattr(goal_runtime.task_service, "add_agent_step", add)
    reading = {"kind": "object", "objectType": "Reading", "objectId": "R-1", "field": "ready", "expected": True}
    connector = {"kind": "connector", "sysCode": "REMOTE", "opCode": "read", "extractPath": ["ready"],
                 "op": "eq", "expected": True}
    config = {"acceptance": {"kind": "all", "children": [reading, connector]},
              "deadline": (stamp + timedelta(hours=1)).isoformat(), "eventRevision": 3,
              "requestedDataPollIntervalSeconds": 20}
    task = SimpleNamespace(context={"readOnlyConstraint": True, "goalRuntime": config},
                           expires_at=stamp + timedelta(seconds=123))

    await goal_runtime.wait_for_data(None, task, config, "等待就绪")
    assert task.next_wake_at == stamp
    assert config["passiveWaitSubjects"] == [{"objectType": "Reading", "objectId": "R-1"}]
    config["eventRevision"] = 4
    step = SimpleNamespace(operation="goal_verify", params=add.await_args.args[3])
    await goal_runtime.commit(None, task, step, {"status": "unverifiable", "eventRevision": 4})
    assert task.state == "waiting_action" and task.next_wake_at == stamp + timedelta(seconds=20)
    assert task.context["goalRuntime"]["dataPollIntervalSeconds"] == 20
    assert add.await_args.args[2:] == ("goal_verify", {"monitoringData": True, "waitAtEventRevision": 4})


def test_business_decision_can_wait_without_asking_for_human_input():
    value = DECISION.validate_python({"kind": "wait", "reason": "等待台账更新", "pollIntervalSeconds": 25})
    assert value.kind == "wait" and value.criteria is None and value.poll_interval_seconds == 25


@pytest.mark.asyncio
async def test_new_event_cannot_commit_an_old_successful_observation(monkeypatch):
    monkeypatch.setattr(goal_runtime.task_service, "actor", AsyncMock(return_value=None))
    add = AsyncMock()
    monkeypatch.setattr(goal_runtime.task_service, "add_agent_step", add)
    task = SimpleNamespace(context={"goalRuntime": {"eventRevision": 2}}, state="running")
    step = SimpleNamespace(operation="goal_verify", params={"monitoringData": True})
    await goal_runtime.commit(None, task, step, {"status": "satisfied", "eventRevision": 1})
    assert task.state == "queued" and task.context["goalRuntime"]["phase"] == "verifying"
    assert "lastAcceptance" not in task.context["goalRuntime"]
    assert add.await_args.args[2:] == ("goal_verify", {"monitoringData": True, "eventRevision": 2})


@pytest.mark.asyncio
async def test_non_read_only_connector_wait_polls_periodically_and_wakes_plan_on_truth_flip(monkeypatch):
    stamp = datetime(2026, 11, 15, tzinfo=UTC)
    monkeypatch.setattr(goal_runtime.task_service, "now", lambda: stamp)
    monkeypatch.setattr(goal_runtime.task_service, "actor", AsyncMock(return_value=None))
    monkeypatch.setattr(goal_runtime, "_refresh_goal_trace", AsyncMock())
    add = AsyncMock()
    monkeypatch.setattr(goal_runtime.task_service, "add_agent_step", add)
    connector = {
        "kind": "connector",
        "sysCode": "REMOTE",
        "opCode": "live_state",
        "extractPath": ["arrived"],
        "op": "eq",
        "expected": True,
    }
    config = {
        "acceptance": connector,
        "deadline": (stamp + timedelta(hours=1)).isoformat(),
        "eventRevision": 1,
        "requestedDataPollIntervalSeconds": 20,
        "worldVersion": 2,
    }
    task = SimpleNamespace(
        context={"readOnlyConstraint": False, "goalRuntime": config},
        expires_at=stamp + timedelta(seconds=123),
        state="running",
        next_wake_at=None,
    )

    await goal_runtime.wait_for_data(None, task, config, "等待实时外部状态到达目标条件")
    assert task.state == "waiting_action"
    assert task.next_wake_at == stamp + timedelta(seconds=20)
    assert config["dataPollIntervalSeconds"] == 20
    assert "passiveWaitSubjects" not in config

    # When a sub-predicate flips truth during periodic verification, non-read-only goal wakes goal_plan.
    task.context["goalRuntime"]["world"] = {
        "status": "pending",
        "facts": [{"path": "root.0", "predicateId": "p0", "kind": "connector", "truth": "false", "actual": False}],
        "changes": [],
        "gaps": [],
        "goalRevision": 1,
    }
    step = SimpleNamespace(
        kind="s2",
        goal_revision=1,
        operation="goal_verify",
        params={"monitoringData": True, "waitAtEventRevision": 1},
    )
    criteria = {
        "kind": "all",
        "children": [
            connector,
            {"kind": "connector", "sysCode": "REMOTE", "opCode": "live_state", "extractPath": ["speed"], "op": "eq", "expected": 25},
        ],
    }
    task.context["goalRuntime"]["acceptance"] = criteria
    from app.modules.qa.goal_contracts import Acceptance
    from app.modules.qa.resource_catalog import digest

    p0_id = digest(Acceptance.model_validate(criteria["children"][0]).model_dump(mode="json", by_alias=True))
    task.context["goalRuntime"]["world"]["facts"][0]["predicateId"] = p0_id
    await goal_runtime.commit(
        None,
        task,
        step,
        {
            "kind": "all",
            "status": "pending",
            "eventRevision": 1,
            "children": [
                {"kind": "connector", "status": "satisfied", "actual": True, "expected": True},
                {"kind": "connector", "status": "pending", "actual": 15, "expected": 25},
            ],
        },
    )
    assert task.state == "queued"
    assert task.context["goalRuntime"]["phase"] == "planning"
    assert add.await_args.args[2] == "goal_plan"
