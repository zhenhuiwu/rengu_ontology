"""Queue regression sources. Run only after explicit user testing authorization."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError

from app.core.errors import Conflict
from app.modules.qa import message_queue as queue, queue_worker as worker, workbench_service


def message():
    return SimpleNamespace(code="MSG-" + "a" * 32, id=1, channel="qa", conversation_id="S1", mode="auto",
        message="完成原目标", execution={}, result={}, state="queued", lock_version=1, error=None)


def test_message_limits_and_credentials_are_checked_before_queueing():
    body = dict(channel="qa", message="查询当前对象", requestId="nonce", mode="auto")
    assert queue.Enqueue(**body).mode == "auto"
    for patch in ({"message": " "}, {"message": "x" * 501}, {"message": "Bearer private"}):
        with pytest.raises(ValidationError):
            queue.Enqueue(**{**body, **patch})


@pytest.mark.asyncio
async def test_execution_freezes_context_once_and_retains_original_nonce(monkeypatch):
    row = message()
    session = SimpleNamespace(commit=AsyncMock())
    detail = AsyncMock(return_value={"head": "T1", "activeTask": {"id": "G1", "version": 9}})
    monkeypatch.setattr(workbench_service, "detail", detail)
    first = await worker.prepare(session, object(), row)
    detail.return_value = {"head": "T2", "activeTask": None}
    resumed = await worker.prepare(session, object(), row)
    assert first == resumed
    assert first["clientMessageId"] == row.code and first["goalMode"] == "auto"
    assert first["expectedHead"] == "T1" and first["expectedTaskVersion"] == 9
    detail.assert_awaited_once()


@pytest.mark.asyncio
async def test_waiting_task_does_not_allow_the_next_message_to_run(monkeypatch):
    row = message()
    monkeypatch.setattr(workbench_service, "detail", AsyncMock(return_value={"activeTask": {"state": "waiting_confirmation"}}))
    assert await worker.wait_reason(None, object(), row) == "等待审批"
    monkeypatch.setattr(workbench_service, "detail", AsyncMock(return_value={"activeTask": {"state": "completed"}}))
    assert await worker.wait_reason(None, object(), row) is None


@pytest.mark.asyncio
async def test_pending_message_is_editable_until_execution_is_frozen(monkeypatch):
    row = message()
    session = SimpleNamespace(flush=AsyncMock())
    monkeypatch.setattr(queue, "own", AsyncMock(return_value=row))
    await queue.change(row.code, queue.Change(version=1, operation="edit", message="调整后续查询"), session, object())
    assert row.message == "调整后续查询"
    row.execution = {"clientMessageId": row.code}
    with pytest.raises(Conflict) as error:
        await queue.change(row.code, queue.Change(version=1, operation="edit", message="覆盖处理中内容"), session, object())
    assert error.value.code == "ASSISTANT_QUEUE_STARTED"


@pytest.mark.asyncio
async def test_delivery_uses_the_normal_workbench_entry(monkeypatch):
    row = message()
    row.execution = {"sessionId": "S1", "message": row.message, "clientMessageId": row.code, "goalMode": "auto"}
    dispatch = AsyncMock(return_value={"sessionId": "S1", "turn": {"id": "T1"}, "task": {"id": "G1"}})
    monkeypatch.setattr(workbench_service, "dispatch", dispatch)
    events = []
    result = await worker.deliver(SimpleNamespace(info={}), object(), row, lambda kind, label: events.append((kind, label)))
    assert result["taskId"] == "G1" and result["turnId"] == "T1"
    assert dispatch.await_args.args[3].client_message_id == row.code
    assert events[0][0] == "understanding"


@pytest.mark.asyncio
async def test_acknowledged_build_error_can_regenerate_without_losing_its_original_request(monkeypatch):
    from app.modules.auto_ontology import conversations
    row = message()
    row.channel, row.state = "build", "failed"
    row.execution = {"requestId": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb", "prompt": row.message, "version": 1}
    row.result = {"replyError": {"code": "LLM_UNAVAILABLE", "message": "模型暂时不可用"}}
    session = SimpleNamespace(add=Mock(), flush=AsyncMock(), commit=AsyncMock())
    monkeypatch.setattr(queue, "own", AsyncMock(return_value=row))
    await queue.change(row.code, queue.Change(version=1, operation="retry"), session, object())
    assert row.state == "queued" and row.result == {}
    monkeypatch.setattr(conversations, "owned", AsyncMock(return_value=object()))
    monkeypatch.setattr(conversations, "page", AsyncMock(return_value={"version": 3, "plan": None}))
    body = await worker.prepare(session, object(), row)
    assert body["version"] == 3
    assert row.execution["_priorRequests"] == ["bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"]
    assert "_priorRequests" not in body
    assert (await worker.prepare(session, object(), row)) == body


@pytest.mark.asyncio
async def test_waiting_unstarted_message_can_be_cancelled(monkeypatch):
    row = message()
    row.state = "waiting"
    monkeypatch.setattr(queue, "own", AsyncMock(return_value=row))
    session = SimpleNamespace(add=Mock(), flush=AsyncMock())
    await queue.change(row.code, queue.Change(version=1, operation="cancel"), session, object())
    assert row.state == "cancelled"


@pytest.mark.asyncio
async def test_restarted_dispatch_is_reconciled_before_waiting_on_its_own_goal(monkeypatch):
    row = message()
    row.execution = {"clientMessageId": row.code, "message": row.message, "sessionId": "S1"}
    detail = AsyncMock(side_effect=AssertionError("The original dispatch must be reconciled first"))
    monkeypatch.setattr(workbench_service, "detail", detail)
    assert await worker.wait_reason(None, object(), row) is None
    detail.assert_not_called()


@pytest.mark.asyncio
async def test_explicit_retry_refreshes_stale_context_only_after_nonacceptance_is_confirmed(monkeypatch):
    row = message()
    row.state = "failed"
    row.execution = {"clientMessageId": row.code, "expectedHead": "old-head"}
    session = SimpleNamespace(add=Mock(), flush=AsyncMock(), commit=AsyncMock())
    monkeypatch.setattr(queue, "own", AsyncMock(return_value=row))
    recover = AsyncMock(return_value={"accepted": False})
    monkeypatch.setattr(workbench_service, "recover", recover)
    await queue.change(row.code, queue.Change(version=1, operation="retry"), session, object())
    assert row.execution == {"_refreshContext": True}
    monkeypatch.setattr(workbench_service, "detail", AsyncMock(return_value={"head": "new-head", "activeTask": None}))
    payload = await worker.prepare(session, object(), row)
    assert payload["expectedHead"] == "new-head"
    assert payload["clientMessageId"] == row.code
    recover.assert_awaited_once()
