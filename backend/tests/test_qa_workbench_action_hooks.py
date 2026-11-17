"""Original action paths keep QA conversation fences before run locks and dispatch."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError
from app.modules.dynamic.models import ActionStatus
from app.modules.dynamic.service import ActionService
from app.modules.integration import execution
from app.modules.qa import task_actions, workbench_actions


@pytest.mark.parametrize("operation", ["confirm", "approve", "resubmit"])
async def test_original_action_entry_takes_origin_fences_before_run_lock_and_blocks_new_write(
    monkeypatch, operation
):
    from app.modules.integration import reconcile

    order = []
    run = SimpleNamespace(
        status=ActionStatus.failed if operation == "resubmit" else ActionStatus.staged,
        retried_as_id=None,
        reconcile_result=None,
    )
    service = object.__new__(ActionService)
    service.session = object()
    service.get = AsyncMock(return_value=run)
    service._operation_access = AsyncMock()
    service._automation_retry_reason = AsyncMock(return_value=None)
    service.create_run, service._submit = AsyncMock(), AsyncMock()

    async def qa_lock(*args):
        order.append("qa_origin")

    async def task_lock(*args):
        order.append("task_origin")

    async def run_lock(*args):
        order.append("run_lock")
        return run

    async def deny(*args):
        order.append("qa_preflight")
        raise AppError("只读限制，未发新操作", code="QA_WORKBENCH_READ_ONLY", status_code=403)

    monkeypatch.setattr(workbench_actions, "lock_origin", qa_lock)
    monkeypatch.setattr(workbench_actions, "preflight", deny)
    monkeypatch.setattr(task_actions, "lock_task_origin", task_lock)
    monkeypatch.setattr(task_actions, "reject_task_resubmit", AsyncMock())
    monkeypatch.setattr(task_actions, "preflight_task_action", AsyncMock())
    monkeypatch.setattr(reconcile, "lock_run", run_lock)
    with pytest.raises(AppError) as error:
        await getattr(service, operation)("ACT-original")
    assert error.value.code == "QA_WORKBENCH_READ_ONLY"
    expected = (
        ["qa_origin", "run_lock", "qa_preflight"]
        if operation == "resubmit"
        else ["qa_origin", "task_origin", "run_lock", "qa_preflight"]
    )
    assert order == expected
    service.create_run.assert_not_awaited()
    service._submit.assert_not_awaited()


async def test_new_auto_policy_path_checks_conversation_before_auto_submission(monkeypatch):
    from app.modules.action import policy

    service = object.__new__(ActionService)
    service.session = object()
    service._submit = AsyncMock()
    run = SimpleNamespace(status=ActionStatus.staged, action_type_code="A1", type_version="v1")
    monkeypatch.setattr(policy, "load", AsyncMock(return_value=SimpleNamespace(mode="auto")))
    origin_lock = AsyncMock()
    gate = AsyncMock(side_effect=AppError("只读", code="QA_WORKBENCH_READ_ONLY", status_code=403))
    monkeypatch.setattr(workbench_actions, "lock_origin", origin_lock)
    monkeypatch.setattr(workbench_actions, "preflight", gate)
    with pytest.raises(AppError):
        await service.apply_policy(run)
    origin_lock.assert_awaited_once_with(service.session, run)
    service._submit.assert_not_awaited()


async def test_shared_preflight_applies_conversation_guard_before_governance_and_dispatch(monkeypatch):
    user = SimpleNamespace(func={"action-center": "manage"})
    gate = AsyncMock(side_effect=AppError("只读", code="QA_WORKBENCH_READ_ONLY", status_code=403))
    monkeypatch.setattr(workbench_actions, "preflight", gate)
    session, run = object(), object()
    with pytest.raises(AppError) as error:
        await execution._preflight(session, user, run)
    assert error.value.code == "QA_WORKBENCH_READ_ONLY"
    gate.assert_awaited_once_with(session, run)
