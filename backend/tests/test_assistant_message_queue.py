"""Queue regression sources. Run only after explicit user testing authorization."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError

from app.core.errors import Conflict
from app.modules.qa import message_queue as queue, queue_worker as worker, workbench_service


def message():
    return SimpleNamespace(code="MSG-" + "a" * 32, id=1, channel="qa", conversation_id="S1", mode="auto",
        message="完成原目标", execution={}, result={}, state="queued", started_at=None, lock_version=1, error=None)


@pytest.mark.parametrize("overrides", [{"channel": "build", "conversationId": "C1"}, {"channel": "qa"}])
def test_task_selection_requires_a_qa_conversation(overrides):
    with pytest.raises(ValidationError):
        queue.Enqueue(**overrides, taskId="T1", message="查询任务编号", requestId="request1")


@pytest.mark.asyncio
async def test_text_preview_coalesces_tokens_and_clears_sensitive_and_retried_drafts(monkeypatch):
    ticks = iter([10.0, 10.1, 10.5, 10.6, 10.7, 10.8])
    monkeypatch.setattr(worker, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    events = asyncio.Queue()
    publish = worker.text_preview_callback("same-scope", events)
    await publish("答")
    assert events.get_nowait()[1]()["scope"] == "same-scope"
    await publish("答案")
    assert events.empty()
    await publish("答案是三")
    await publish("答案是三 Bearer x")
    assert events.qsize() == 1 and events.get_nowait()[1]() is None
    await publish("新答复")
    assert events.get_nowait()[1]()["text"] == "新答复"
    await publish("")
    assert events.get_nowait()[1]() is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("scope", "state", "visible"), [
    ("original", "running", True), ("revoked", "running", False),
    ("original", "failed", False), ("original", "completed", False),
])
async def test_preview_requires_current_scope_and_running_message(monkeypatch, scope, state, visible):
    row = message()
    row.state = state
    row.execution = {"_answerPreview": {"scope": "original", "text": "当前答案", "expiresAt": queue.now().timestamp() + 60}}
    monkeypatch.setattr(queue, "conversation", AsyncMock())
    monkeypatch.setattr(queue, "preview_scope", AsyncMock(return_value=scope))
    session = SimpleNamespace(info={}, scalars=AsyncMock(side_effect=[[row], []]), execute=AsyncMock(return_value=[]))
    user = SimpleNamespace(ontology_id=1, id="U1", tenant_id=None)
    snapshot = await queue.listing(session, user, "qa", "S1", before=0)
    assert snapshot["items"][0].get("previewText") == ("当前答案" if visible else None)
    assert "_answerPreview" not in str(snapshot)


def test_message_limits_and_credentials_are_checked_before_queueing():
    body = dict(channel="qa", message="查询当前对象", requestId="nonce", mode="auto")
    assert queue.Enqueue(**body).mode == "auto"
    for patch in ({"message": " "}, {"message": "x" * 501}, {"message": "Bearer private"}):
        with pytest.raises(ValidationError):
            queue.Enqueue(**{**body, **patch})


@pytest.mark.asyncio
async def test_queue_context_reads_only_head_and_latest_linked_task(monkeypatch):
    user = SimpleNamespace(ontology_id=2, id="U1")
    current = {"id": "G2", "state": "queued", "version": 4}
    head_result = Mock()
    head_result.one_or_none.return_value = (None,)
    task_result = Mock()
    task_result.mappings.return_value.one_or_none.return_value = current
    session = SimpleNamespace(info={"ontology_id": 2}, execute=AsyncMock(side_effect=[head_result, task_result]))
    monkeypatch.setattr(workbench_service, "human", Mock())
    monkeypatch.setattr(workbench_service.qa, "effective_user", AsyncMock(return_value=(1, None)))
    lock = AsyncMock()
    monkeypatch.setattr(workbench_service, "get_adapter", lambda _: SimpleNamespace(xact_lock=lock))
    monkeypatch.setattr(workbench_service, "task_availability", AsyncMock(return_value={"ready": True}))

    assert await workbench_service.queue_context(session, user, "S1") == {"head": None, "activeTask": current}
    lock.assert_awaited_once_with(session, "qa.session.ask.S1")
    head_query, task_query = [str(call.args[0]) for call in session.execute.await_args_list]
    assert "qa_session.owner_id =" in head_query and "ORDER BY qa_turn.seq DESC" in head_query
    assert "qa_turn.snapshot" not in head_query and "qa_turn.question" not in head_query
    assert "EXISTS" in task_query and "ORDER BY qa_task.id DESC" in task_query and "LIMIT" in task_query


@pytest.mark.asyncio
async def test_execution_freezes_context_once_and_retains_original_nonce(monkeypatch):
    row = message()
    session = SimpleNamespace(commit=AsyncMock())
    detail = AsyncMock(return_value={"head": "T1", "activeTask": {"id": "G1", "version": 9}})
    monkeypatch.setattr(workbench_service, "queue_context", detail)
    first = await worker.prepare(session, object(), row)
    detail.return_value = {"head": "T2", "activeTask": None}
    resumed = await worker.prepare(session, object(), row)
    assert first == resumed
    assert first["clientMessageId"] == row.code and first["goalMode"] == "auto"
    assert first["expectedHead"] == "T1" and first["expectedTaskVersion"] == 9
    detail.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "phase"),
    [
        ("paused", "paused"),
        ("waiting_action", "waiting_data"),
        ("waiting_action", "monitoring"),
        ("waiting_action", "waiting_time_window"),
        ("waiting_action", "waiting_workflow"),
    ],
)
async def test_followup_can_dispatch_while_goal_is_parked(monkeypatch, state, phase):
    row = message()
    current = {"activeTask": {"id": "G1", "version": 7, "state": state, "phase": phase}, "head": "T1"}
    monkeypatch.setattr(workbench_service, "queue_context", AsyncMock(return_value=current))
    assert await worker.wait_reason(None, object(), row) is None
    request = await worker.prepare(SimpleNamespace(commit=AsyncMock()), object(), row)
    assert (request["taskId"], request["expectedTaskVersion"], request["expectedHead"]) == ("G1", 7, "T1")


@pytest.mark.asyncio
async def test_selected_task_is_bound_before_delivery_and_survives_retry(monkeypatch):
    row = message()
    row.execution = {"_selectedTaskId": "G1"}
    session, user = SimpleNamespace(commit=AsyncMock()), object()
    context = AsyncMock(return_value={"activeTask": {"id":"G1", "state":"paused", "version":9}, "head":"T2"})
    monkeypatch.setattr(workbench_service, "queue_context", context)
    assert await worker.wait_reason(session, user, row) is None
    frozen = await worker.prepare(session, user, row)
    assert frozen["taskId"] == "G1" and frozen["expectedHead"] == "T2"
    assert row.execution["_selectedTaskId"] == "G1"
    context.return_value["activeTask"]["version"] = 10
    assert await worker.prepare(session, user, row) == frozen
    assert all(call.kwargs.get("task_id") == "G1" for call in context.await_args_list)


@pytest.mark.asyncio
async def test_background_waiting_task_does_not_block_new_messages_while_running_own_task_waits(monkeypatch):
    # A new chat message is not blocked by an unrelated waiting background task (Codex-style non-blocking queue).
    row = message()
    monkeypatch.setattr(workbench_service, "queue_context", AsyncMock(return_value={"activeTask": {"state": "waiting_confirmation"}}))
    assert await worker.wait_reason(None, object(), row) is None

    # A message already bound to its own running task waits until it reaches a background-wait or terminal state.
    bound = message()
    bound.result = {"taskId": "QT-1"}
    running_task = SimpleNamespace(id=1, code="QT-1", goal_revision=1, state="running", context={"goalRuntime": {"phase": "planning"}})
    waiting_monitor = SimpleNamespace(id=1, code="QT-1", goal_revision=1, state="waiting_action", context={"goalRuntime": {"phase": "waiting_data"}})
    session_running = SimpleNamespace(scalar=AsyncMock(side_effect=[running_task, None]))
    assert await worker.wait_reason(session_running, SimpleNamespace(id="U1"), bound) == "当前目标正在处理"
    session_bg = SimpleNamespace(scalar=AsyncMock(side_effect=[waiting_monitor, None]))
    assert await worker.wait_reason(session_bg, SimpleNamespace(id="U1"), bound) is None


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
    monkeypatch.setattr(workbench_service, "queue_context", detail)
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
    monkeypatch.setattr(workbench_service, "queue_context", AsyncMock(return_value={"head": "new-head", "activeTask": None}))
    payload = await worker.prepare(session, object(), row)
    assert payload["expectedHead"] == "new-head"
    assert payload["clientMessageId"] == row.code
    recover.assert_awaited_once()
