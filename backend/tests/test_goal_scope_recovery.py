"""Missing write scope waits for the user instead of spending models on replanning."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError
from app.modules.qa import goal_runtime


@pytest.fixture
def recovery(monkeypatch):
    stamp = datetime(2026, 11, 15, tzinfo=UTC)
    monkeypatch.setattr(goal_runtime.task_service, "now", lambda: stamp)
    add = AsyncMock()
    monkeypatch.setattr(goal_runtime.task_service, "add_agent_step", add)
    task = SimpleNamespace(
        id=1,
        state="running",
        goal_revision=2,
        question_id=None,
        context={
            "goalRuntime": {
                "mode": "auto",
                "scope": [],
                "phase": "planning",
                "corrections": 2,
                "replans": 1,
                "done": {"original-write": "r1s001"},
                "deadline": (stamp + timedelta(days=1)).isoformat(),
            }
        },
        expires_at=stamp + timedelta(seconds=123),
        next_wake_at=stamp,
        model_calls_used=21,
        reads_used=8,
        tool_calls_used=12,
        error_code=None,
        error_message=None,
        lease_token="original-lease",
        lease_until=stamp,
    )
    step = SimpleNamespace(
        operation="goal_tool",
        state="running",
        result=None,
        kind="r2s003",
        params={
            "tool": "inspect_operation",
            "operationKey": "original-key",
            "arguments": {
                "tool": "office_operation",
                "arguments": {"operation": "open_ticket", "assetId": "A1"},
            },
        },
    )
    return task, step, add


@pytest.mark.parametrize("scope", [[], [{"objectType": "office.asset", "objectIds": ["A2"]}]])
@pytest.mark.asyncio
async def test_missing_scope_asks_once_without_changing_budget_scope_or_receipts(recovery, scope):
    task, step, add = recovery
    task.context["goalRuntime"]["scope"] = scope
    original = deepcopy(task.context["goalRuntime"])
    error = AppError("设备不在原目标范围内", code="GOAL_WRITE_SCOPE", status_code=403)
    assert await goal_runtime.recover_error(None, task, step, error)
    config = task.context["goalRuntime"]
    assert task.state == "waiting_input" and config["phase"] == "clarifying"
    assert config["questionKind"] == "scope" and config["question"] == "请选择本次要处理的设备/对象"
    assert task.question_id and task.context["question"]["text"] == config["question"]
    assert step.state == "cancelled" and step.error_code == "GOAL_WRITE_SCOPE"
    assert task.lease_token is None and task.lease_until is None
    assert task.next_wake_at is None and task.expires_at is None and config["remainingSeconds"] == 123
    assert (task.model_calls_used, task.reads_used, task.tool_calls_used) == (21, 8, 12)
    for key in ("mode", "scope", "deadline", "done", "corrections", "replans"):
        assert config[key] == original[key]
    assert step.params["operationKey"] == "original-key"
    add.assert_not_awaited()


@pytest.mark.asyncio
async def test_successful_scope_read_cannot_reset_the_missing_scope_error_into_another_plan(
    recovery, monkeypatch
):
    task, step, add = recovery
    monkeypatch.setattr(goal_runtime.task_service, "actor", AsyncMock(return_value=None))
    monkeypatch.setattr(goal_runtime, "remember_tool", AsyncMock())
    read = SimpleNamespace(
        operation="goal_tool", kind="r2s002", params={"tool": "read_scope", "arguments": {}}
    )
    await goal_runtime.commit(None, task, read, {"items": [], "complete": True})
    assert task.context["goalRuntime"]["corrections"] == 0
    add.assert_awaited_once()
    add.reset_mock()
    task.state = "running"
    assert await goal_runtime.recover_error(None, task, step, AppError("范围缺失", code="GOAL_WRITE_SCOPE"))
    assert task.state == "waiting_input" and task.context["goalRuntime"]["questionKind"] == "scope"
    add.assert_not_awaited()


@pytest.mark.parametrize("in_flight", ["receipt", "waiting", "unknown"])
@pytest.mark.asyncio
async def test_unsettled_original_run_never_turns_into_scope_selection(recovery, in_flight):
    task, step, add = recovery
    if in_flight == "receipt":
        step.result = {"runId": "original-run"}
    elif in_flight == "waiting":
        task.context["goalRuntime"]["waiting"] = {"resources": [{"kind": "action", "id": "original-run"}]}
    else:
        task.state = "unknown"
    assert not await goal_runtime.recover_error(
        None, task, step, AppError("范围缺失", code="GOAL_WRITE_SCOPE")
    )
    assert not task.question_id and step.state == "running"
    assert task.context["goalRuntime"]["phase"] == "planning"
    add.assert_not_awaited()


@pytest.mark.parametrize("error_code", ["GOAL_TOOL_ARGUMENTS", "GOAL_WRITE_SCOPE"])
@pytest.mark.asyncio
async def test_other_correctable_errors_keep_existing_retry_behavior(recovery, error_code):
    task, step, add = recovery
    task.context["goalRuntime"]["scope"] = [{"objectType": "office.asset", "objectIds": ["A1"]}]
    assert await goal_runtime.recover_error(None, task, step, AppError("原合同错误", code=error_code))
    assert task.state == "queued" and task.context["goalRuntime"]["corrections"] == 3
    assert not task.question_id
    add.assert_awaited_once_with(None, task, "goal_plan")


@pytest.mark.parametrize("operation", ["goal_tool", "goal_plan"])
def test_generic_action_scope_is_checked_against_its_actual_object(operation):
    call = {"tool": "execute_action", "arguments": {"objectType": "Asset", "objectId": "A1"}}
    step = SimpleNamespace(operation=operation, params=call, result=None)
    if operation == "goal_plan":
        step.params = {}
        step.result = {"decision": {"plan": {"steps": [call]}}}
    assert goal_runtime.missing_operation_scope(
        {"scope": [{"objectType": "Asset", "objectIds": ["A2"]}]}, step
    )
    assert not goal_runtime.missing_operation_scope(
        {"scope": [{"objectType": "Asset", "objectIds": ["A1"]}]}, step
    )
