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


def test_business_decision_can_wait_without_asking_for_human_input():
    value = DECISION.validate_python({"kind": "wait", "reason": "等待台账位置更新"})
    assert value.kind == "wait" and value.criteria is None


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
