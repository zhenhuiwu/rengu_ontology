from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError
from app.modules.qa import goal_resources, goal_runtime


@pytest.fixture
def checkpoint(monkeypatch):
    add = AsyncMock()
    monkeypatch.setattr(goal_runtime.task_service, "actor", AsyncMock(return_value=None))
    monkeypatch.setattr(goal_runtime.task_service, "add_agent_step", add)
    operation = {"tool": "execute_action", "arguments": {"id": "a", "version": "v1", "objectType": "item", "objectId": "1"},
                 "planStepId": "step-a", "sourceStep": "r1s002"}
    config = {
        "mode": "auto", "eventRevision": 1,
        "acceptance": {"kind": "object", "objectType": "item", "objectId": "1", "field": "state", "expected": "closed"},
        "plan": {"steps": [{"id": "step-a"}]}, "done": {"read": "r1s001", "step-a": "r1s003"},
        "waiting": {**operation, "resources": [{"kind": "action", "id": "original"}]},
    }
    task = SimpleNamespace(id=1, code="goal", goal_revision=1, state="running", context={"goalRuntime": config},
                           expires_at=datetime(2026, 11, 21, tzinfo=UTC), next_wake_at=None)
    return task, operation, add


@pytest.mark.asyncio
async def test_known_failure_observes_before_replanning_and_keeps_approval(checkpoint):
    task, operation, add = checkpoint
    task.context["goalRuntime"]["authorization"] = "approved_plan"
    receipt = {"status": "failed", "message": "拒绝了原操作", "resources": [{"resource": {"id": "original"}, "status": "failed"}]}
    await goal_runtime.commit(None, task, SimpleNamespace(operation="goal_wait", kind="r1s003"), receipt)
    config = task.context["goalRuntime"]
    assert (task.state, config["phase"], config["mode"]) == ("queued", "observing", "plan")
    assert config["resourceStatus"] == receipt and "waiting" not in config
    assert config["previousPlans"][0]["done"] == {"read": "r1s001"}
    assert config["lastIssue"]["message"] == "拒绝了原操作"
    assert add.await_args.args[2] == "goal_observe"
    with pytest.raises(AppError) as error:
        goal_runtime.require_alternative(task, config, operation["tool"], {**operation["arguments"], "params": {}})
    assert error.value.code == "GOAL_ALTERNATIVE_REQUIRED"
    goal_runtime.require_alternative(task, config, operation["tool"], {**operation["arguments"], "id": "b"})


@pytest.mark.asyncio
async def test_unknown_keeps_original_wait_and_does_not_plan(checkpoint):
    task, _, add = checkpoint
    original = task.context["goalRuntime"]["waiting"]
    await goal_runtime.commit(None, task, SimpleNamespace(operation="goal_wait", kind="r1s003"),
                              {"status": "unknown", "message": "待对账"})
    assert task.state == "unknown" and task.context["goalRuntime"]["waiting"] == original
    add.assert_not_awaited()


@pytest.mark.asyncio
async def test_rejected_write_stops_after_consecutive_adaptation_limit(checkpoint):
    task, operation, add = checkpoint
    config = task.context["goalRuntime"]
    config.pop("waiting")
    config["adaptationAttempts"] = goal_runtime.MAX_CONSECUTIVE_ADAPTATIONS
    step = SimpleNamespace(operation="goal_tool", kind="r1s003", params=operation, result=None)
    error = AppError("提交未通过", code="GOAL_TRANSITION_REJECTED", status_code=409)
    assert not await goal_runtime.recover_error(None, task, step, error)
    add.assert_not_awaited()


def test_plan_replacement_keeps_only_fixed_criterion_sample_history():
    config = {"planVerification": [{"kind": "object"}],
              "acceptanceState": {"root.0.1": {"elapsed": 60}, "root.1": {"elapsed": 600}},
              "acceptanceLabels": {"root.0.1": "原目标条件", "root.1": "原方案条件"}}
    goal_runtime.retain_fixed_samples(config, [])
    assert config["acceptanceState"] == {"root.1": {"elapsed": 60}}
    assert config["acceptanceLabels"] == {"root.1": "原目标条件"}


@pytest.mark.parametrize("status, next_step", [("pending", "goal_plan"), ("unverifiable", None)])
@pytest.mark.asyncio
async def test_effect_observation_only_adapts_on_actual_mismatch(checkpoint, status, next_step):
    task, operation, add = checkpoint
    task.context["goalRuntime"].pop("waiting")
    source = SimpleNamespace(kind="r1s003", params=operation)
    session = SimpleNamespace(scalar=AsyncMock(return_value=source))
    step = SimpleNamespace(operation="goal_observe", kind="r1s004", goal_revision=1, params={"sourceStep": source.kind})
    effects = {"status": status, "actual": "open", "expected": "closed"}
    await goal_runtime.commit(session, task, step, {"eventRevision": 1, "goal": {"status": "pending"}, "effects": effects})
    assert task.context["goalRuntime"]["world"]["effectCheck"] == effects
    if next_step:
        assert task.state == "queued" and add.await_args.args[2] == next_step
    else:
        assert task.state == "blocked"
        add.assert_not_awaited()


@pytest.mark.asyncio
async def test_effect_observation_waits_for_new_mirror_without_repeating_action(checkpoint, monkeypatch):
    task, _, add = checkpoint
    stamp = datetime(2026, 11, 20, tzinfo=UTC)
    monkeypatch.setattr(goal_runtime.task_service, "now", lambda: stamp)
    task.context["goalRuntime"].pop("waiting")
    params = {"planStepId": "step-a", "sourceStep": "r1s003", "effects": {"kind": "object"}}
    step = SimpleNamespace(operation="goal_observe", kind="r1s004", goal_revision=1, params=params)
    result = {"eventRevision": 1, "goal": {"status": "pending"},
              "effects": {"status": "unverifiable", "receiptFreshnessPending": True}}

    await goal_runtime.commit(None, task, step, result)

    config = task.context["goalRuntime"]
    assert config["phase"] == "waiting_effect_observation" and task.state == "waiting_action"
    assert task.next_wake_at == stamp + timedelta(seconds=30)
    assert add.await_args.args[2] == "goal_observe"
    assert add.await_args.args[3]["sourceStep"] == "r1s003"
    assert "adaptations" not in config


@pytest.mark.asyncio
async def test_one_failed_resource_does_not_settle_another_still_pending(monkeypatch):
    monkeypatch.setattr(goal_resources, "_action", AsyncMock(side_effect=[{"status": "failed"}, {"status": "pending"}]))
    task = SimpleNamespace(code="goal", context={"goalRuntime": {}})
    result = await goal_resources.poll(None, task, {"resources": [{"kind": "action", "id": code} for code in ("a", "b")]})
    assert result["status"] == "pending"
    assert [item["status"] for item in result["resources"]] == ["failed", "pending"]
