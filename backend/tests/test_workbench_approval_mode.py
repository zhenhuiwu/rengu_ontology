"""Explicit approval narrows the current goal and keeps command replay consistent."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from copy import deepcopy

import pytest

from app.core.errors import AppError
from app.modules.qa import goal_runtime, task_service, workbench_service


@pytest.mark.parametrize("kind", ["start_task", "revise"])
def test_explicit_approval_requires_original_message_evidence(kind):
    active = SimpleNamespace(task_type="goal-agent-v1", state="completed") if kind == "revise" else None
    value = {"kind": kind, "approvalRequired": True, "evidenceQuote": "等我审批后再执行"}
    if kind == "revise":
        value["revisionKind"] = "refine"
    decision = workbench_service.parse(json.dumps(value), "请先检查，等我审批后再执行", None, active)
    assert decision.approval_required is True
    for bad_quote in (None, "我已经批准"):
        with pytest.raises(AppError):
            workbench_service.parse(
                json.dumps({**value, "evidenceQuote": bad_quote}), "请先检查，等我审批后再执行", None, active
            )


@pytest.mark.parametrize("approval", [None, False])
def test_ordinary_answer_does_not_inherit_approval_from_unused_model_fields(approval):
    decision = workbench_service.parse(
        json.dumps({"kind": "answer", "approvalRequired": approval}), "请简单解释一下资产盘点", None, None
    )
    assert decision.kind == "answer" and not decision.approval_required


@pytest.mark.parametrize("require_approval,expected_mode", [(False, "auto"), (True, "plan")])
@pytest.mark.asyncio
async def test_existing_runtime_revision_obeys_current_explicit_approval_and_reuses_command(
    monkeypatch,
    require_approval,
    expected_mode,
):
    revise = AsyncMock()
    monkeypatch.setattr(goal_runtime, "revise", revise)
    row = SimpleNamespace(
        lock_version=4, context={"goalRuntime": {"mode": "auto", "deliverable": "business"}}
    )
    session = SimpleNamespace(flush=AsyncMock())
    await task_service.revise(
        session, None, row, 4, "current-command", "检查后处理", approval_required=require_approval
    )
    assert revise.await_args.args[3]["mode"] == expected_mode
    await task_service.revise(
        session, None, row, 4, "current-command", "检查后处理", approval_required=require_approval
    )
    revise.assert_awaited_once()
    with pytest.raises(AppError):
        await task_service.revise(
            session, None, row, 4, "current-command", "检查后处理", approval_required=not require_approval
        )


@pytest.mark.asyncio
async def test_approved_plan_cannot_authorize_writes_in_a_natural_language_revision(monkeypatch):
    revise = AsyncMock()
    monkeypatch.setattr(goal_runtime, "revise", revise)
    original = {
        "mode": "auto",
        "authorization": "approved_plan",
        "deliverable": "business",
        "scope": [{"objectType": "office.asset", "objectIds": ["A1"]}],
    }
    row = SimpleNamespace(lock_version=4, context={"goalRuntime": deepcopy(original)})
    session = SimpleNamespace(flush=AsyncMock())
    await task_service.revise(session, None, row, 4, "revised-priority", "把原维修工单调整为高优先级")
    call = revise.await_args.args[3]
    assert call["mode"] == "plan" and call["keepScope"] is True
    assert row.context["goalRuntime"] == original
    assert row.context["commands"]["revised-priority"]["goal"] == "把原维修工单调整为高优先级"
    assert "goalMode" not in row.context["commands"]["revised-priority"]


@pytest.mark.parametrize("unsettled", ["resource", "unknown"])
@pytest.mark.parametrize("selected_mode", ["plan", "auto"])
@pytest.mark.asyncio
async def test_approval_revision_cannot_replace_an_unsettled_original_run(
    monkeypatch, unsettled, selected_mode
):
    monkeypatch.setattr(goal_runtime, "profile", AsyncMock())
    monkeypatch.setattr(goal_runtime, "require_workers_enabled", AsyncMock())
    original = {"mode": "auto", "authorization": "approved_plan", "deliverable": "business"}
    if unsettled == "resource":
        original["waiting"] = {"resources": [{"kind": "action", "id": "original-run"}]}
    row = SimpleNamespace(
        lock_version=4,
        context={"goalRuntime": deepcopy(original)},
        state="unknown" if unsettled == "unknown" else "waiting_action",
        model_calls_used=21,
    )
    session = SimpleNamespace(flush=AsyncMock(), scalar=AsyncMock())
    with pytest.raises(AppError) as error:
        await task_service.revise(
            session, None, row, 4, "revised-priority", "把原维修工单调整为高优先级", goal_mode=selected_mode
        )
    assert error.value.code == "GOAL_RESOURCE_UNRESOLVED"
    assert row.context == {"goalRuntime": original} and row.model_calls_used == 21
    session.flush.assert_not_awaited()
    session.scalar.assert_not_awaited()


@pytest.mark.parametrize("original_mode", ["plan", "auto"])
@pytest.mark.parametrize("selected_mode", ["plan", "auto"])
@pytest.mark.asyncio
async def test_explicit_revision_mode_overrides_the_previous_mode_and_binds_replay(
    monkeypatch, original_mode, selected_mode
):
    revise = AsyncMock()
    monkeypatch.setattr(goal_runtime, "revise", revise)
    row = SimpleNamespace(
        lock_version=4,
        context={
            "goalRuntime": {
                "mode": original_mode,
                "authorization": "approved_plan",
                "deliverable": "business",
            }
        },
    )
    session = SimpleNamespace(flush=AsyncMock())
    await task_service.revise(
        session, None, row, 4, "current-selection", "调整当前事项", goal_mode=selected_mode
    )
    assert revise.await_args.args[3]["mode"] == selected_mode
    assert revise.await_args.args[3]["keepScope"] is True
    assert row.context["commands"]["current-selection"]["goalMode"] == selected_mode
    await task_service.revise(
        session, None, row, 4, "current-selection", "调整当前事项", goal_mode=selected_mode
    )
    revise.assert_awaited_once()
    for conflicting_mode in (None, "auto" if selected_mode == "plan" else "plan"):
        with pytest.raises(AppError) as error:
            await task_service.revise(
                session, None, row, 4, "current-selection", "调整当前事项", goal_mode=conflicting_mode
            )
        assert error.value.code == "IDEMPOTENCY_CONFLICT"


@pytest.mark.parametrize("constraint", ["read_only_constraint", "approval_required"])
@pytest.mark.asyncio
async def test_explicit_auto_cannot_lift_current_readonly_or_approval_instruction(monkeypatch, constraint):
    revise = AsyncMock()
    monkeypatch.setattr(goal_runtime, "revise", revise)
    row = SimpleNamespace(
        lock_version=4, context={"goalRuntime": {"mode": "auto", "deliverable": "business"}}
    )
    await task_service.revise(
        SimpleNamespace(flush=AsyncMock()),
        None,
        row,
        4,
        "current-selection",
        "先核查后处理",
        goal_mode="auto",
        **{constraint: True},
    )
    assert revise.await_args.args[3]["mode"] == "plan"


@pytest.mark.asyncio
async def test_unrecognised_revision_mode_is_rejected_before_any_effect(monkeypatch):
    revise = AsyncMock()
    monkeypatch.setattr(goal_runtime, "revise", revise)
    row = SimpleNamespace(lock_version=4, context={"goalRuntime": {"mode": "auto"}})
    with pytest.raises(AppError) as error:
        await task_service.revise(
            SimpleNamespace(flush=AsyncMock()), None, row, 4, "bad-mode", "调整", goal_mode="unsafe"
        )
    assert error.value.code == "VALIDATION_FAILED"
    revise.assert_not_awaited()
