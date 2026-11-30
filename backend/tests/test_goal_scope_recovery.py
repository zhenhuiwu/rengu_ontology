"""Missing write scope waits for the user instead of spending models on replanning."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError

from app.core.errors import AppError
from app.modules.qa import goal_runtime
from app.modules.qa.goal_contracts import ObjectScope


def test_new_planning_epoch_separates_dynamic_scope_reads_from_receipts():
    old = SimpleNamespace(operation="goal_tool", params={"tool": "read_scope", "planningEpoch": 1,
                          "arguments": {"objectType": "item"}})
    assert not goal_runtime.current_scope_evidence(old, {"item"}, 2)
    assert goal_runtime.current_scope_evidence(old, {"item"}, 1)
    assert goal_runtime.current_scope_evidence(old, {"detail"}, 2)
    old.params["tool"] = "execute_action"
    assert goal_runtime.current_scope_evidence(old, {"item"}, 2)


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
    assert config["questionKind"] == "scope" and config["question"] == "请选择本次要处理的对象"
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


def test_dynamic_scope_is_opt_in_without_changing_legacy_request_shape():
    original = {"objectType": "Asset", "objectIds": ["A1"], "collection": None}
    assert ObjectScope.model_validate(original).model_dump(by_alias=True) == original
    with pytest.raises(ValidationError):
        ObjectScope.model_validate({**original, "dynamic": True})


@pytest.mark.asyncio
async def test_dynamic_scope_rechecks_new_members_but_keeps_approval_boundary(monkeypatch):
    from app.modules.delivery import collections

    scope = ObjectScope(objectType="Asset", collection={"id": "queue", "version": 3}, dynamic=True)
    config = {"scope": [scope.model_dump(by_alias=True)]}
    current = {"early"}

    async def contains(session, user, ref, object_type, object_id):
        assert ref == {"id": "queue", "version": 3} and object_type == "Asset"
        return object_id in current

    monkeypatch.setattr(collections, "contains", contains)
    monkeypatch.setattr(goal_runtime, "_is_create_only_action", AsyncMock(return_value=False))
    session = SimpleNamespace(info={})
    await goal_runtime.authorize_object_scope(session, None, config, "action", "Asset", "early", preview=True)
    current.clear()
    current.add("new")
    await goal_runtime.authorize_object_scope(session, None, config, "action", "Asset", "new")
    for object_id in ("early", "new"):
        with pytest.raises(AppError, match="当前授权范围"):
            await goal_runtime.authorize_object_scope(
                session, None, {**config, "authorization": "approved_plan", "approvedCollectionMembers": {"queue": ["early"]}},
                "action", "Asset", object_id,
            )
    await goal_runtime.authorize_object_scope(
        session, None, {**config, "authorization": "approved_plan", "approvedCollectionMembers": {"queue": ["early"]}},
        "action", "Asset", "new", preview=True,
    )


@pytest.mark.asyncio
async def test_dynamic_scope_does_not_authorize_creation_or_request_new_manual_scope(monkeypatch):
    scope = {"objectType": "Asset", "objectIds": [], "collection": {"id": "queue", "version": 1}, "dynamic": True}
    config = {"scope": [scope]}
    step = SimpleNamespace(operation="goal_tool", params={"tool": "execute_action", "arguments": {
        "objectType": "Asset", "objectId": "new",
    }})
    assert not goal_runtime.missing_operation_scope(config, step)
    monkeypatch.setattr(goal_runtime, "_is_create_only_action", AsyncMock(return_value=True))
    with pytest.raises(AppError, match="不能用它授权新建对象"):
        await goal_runtime.authorize_object_scope(None, None, config, "create", "Asset", "__new__")


@pytest.mark.asyncio
async def test_collection_membership_never_ignores_a_restricted_keyword(monkeypatch):
    from app.modules.delivery import collections
    from app.modules.governance import catalog

    row = SimpleNamespace(object_type="Asset", definition={"query": {"kw": "open"}})
    binding = SimpleNamespace(out=["key", "hidden"], props={"key": False, "hidden": True})
    statement = SimpleNamespace(where=Mock(return_value="empty_scope"))
    query = AsyncMock(return_value=(binding, statement))
    monkeypatch.setattr(collections, "definition", AsyncMock(return_value=row))
    monkeypatch.setattr(collections, "_bind", AsyncMock(return_value=(object(), binding)))
    monkeypatch.setattr(collections, "query", query)
    monkeypatch.setattr(collections, "flags", lambda prop: {"searchable": prop})
    monkeypatch.setattr(collections, "primary_property", lambda _: SimpleNamespace(api_name="key"))
    monkeypatch.setattr(catalog, "filter_catalog", AsyncMock(return_value={"objects": [{"properties": [{"api": "key"}]}]}))

    assert await collections.target(None, None, {"id": "queue", "version": 1}, "Asset") == (row, binding, "empty_scope")
    query.assert_awaited_once_with(None, None, row, fields=["key"], binding=binding, keyword_fields=[])
    statement.where.assert_called_once()


@pytest.mark.asyncio
async def test_auto_mode_empty_scope_allows_only_auto_policy_action_and_keeps_explicit_scope_strict(monkeypatch):
    from app.modules.qa import goal_reads

    monkeypatch.setattr(goal_runtime, "_is_create_only_action", AsyncMock(return_value=False))
    monkeypatch.setattr(
        goal_reads,
        "objects",
        AsyncMock(return_value={"rows": [{"id": "R1"}], "primaryKey": "id"}),
    )

    # 1. Auto-policy + approval-free action with empty scope + auto_write_ok=True passes preview after RLS check.
    monkeypatch.setattr(goal_runtime, "_is_auto_policy_action", AsyncMock(return_value=True))
    await goal_runtime.authorize_object_scope(
        None, None, {"mode": "auto", "scope": []}, "act_auto", "Room", "R1", preview=True, auto_write_ok=True
    )

    # 2. Confirm-only action still raises GOAL_WRITE_SCOPE when scope is empty.
    monkeypatch.setattr(goal_runtime, "_is_auto_policy_action", AsyncMock(return_value=False))
    with pytest.raises(AppError) as exc_confirm:
        await goal_runtime.authorize_object_scope(
            None, None, {"mode": "auto", "scope": []}, "act_confirm", "Room", "R1", preview=True, auto_write_ok=True
        )
    assert exc_confirm.value.code == "GOAL_WRITE_SCOPE"

    # 3. Explicit non-empty scope is NEVER bypassed even for auto-policy actions.
    monkeypatch.setattr(goal_runtime, "_is_auto_policy_action", AsyncMock(return_value=True))
    with pytest.raises(AppError) as exc_other:
        await goal_runtime.authorize_object_scope(
            None,
            None,
            {"mode": "auto", "scope": [{"objectType": "Room", "objectIds": ["R2"]}]},
            "act_auto",
            "Room",
            "R1",
            preview=True,
            auto_write_ok=True,
        )
    assert exc_other.value.code == "GOAL_WRITE_SCOPE"

    # 4. auto_write_ok=False (unconfigured GoalProfile) still blocks empty-scope auto preview.
    with pytest.raises(AppError) as exc_unconf:
        await goal_runtime.authorize_object_scope(
            None, None, {"mode": "auto", "scope": []}, "act_auto", "Room", "R1", preview=True, auto_write_ok=False
        )
    assert exc_unconf.value.code == "GOAL_WRITE_SCOPE"
