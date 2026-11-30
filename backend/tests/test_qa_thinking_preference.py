"""Per-turn thinking choices at the model transport and queue delivery boundaries."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from openai import AsyncOpenAI

from app.core.errors import Conflict
from app.modules.qa import llm, message_queue, queue_worker, task_service, wakeup, workbench_service
from app.modules.qa.thinking import current_thinking_preference, use_thinking_preference


@pytest.mark.parametrize(("provider", "model", "enabled", "expected"), [
    ("deepseek", "deepseek-v4-flash", True, {"thinking": {"type": "enabled"}}),
    ("deepseek", "deepseek-v4-flash", False, {"thinking": {"type": "disabled"}}),
    ("dashscope", "qwen3-32b", False, {"enable_thinking": False}),
])
async def test_preference_reaches_json_and_tool_requests(monkeypatch, provider, model, enabled, expected):
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={
            "id": "completion", "object": "chat.completion", "created": 0, "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "{}"}, "finish_reason": "stop"}],
        })

    endpoint = "https://model.invalid/v1"
    transport = httpx.MockTransport(respond)
    async with AsyncOpenAI(base_url=endpoint, api_key="test-only", http_client=httpx.AsyncClient(transport=transport)) as client:
        monkeypatch.setattr(llm, "_shared_openai_client", lambda *_: client)
        adapter = llm.DashScopeLLM("test-only", model, endpoint, 1, provider=provider)
        prompt = [{"role": "user", "content": "查询可用对象。"}]
        tools = [{"type": "function", "function": {"name": "catalog", "parameters": {"type": "object"}}}]
        with use_thinking_preference(enabled):
            assert await adapter.generate_json(prompt) == "{}"
            assert (await adapter.generate_with_tools(prompt, tools)).content == "{}"

    assert len(requests) == 2
    for body in requests:
        assert {key: body[key] for key in expected} == expected
    assert requests[0]["response_format"] == {"type": "json_object"}
    assert requests[1]["tools"] == tools


async def test_concurrent_turns_restore_their_own_preference_even_after_failure():
    rendezvous = asyncio.Barrier(2)

    async def turn(enabled):
        with use_thinking_preference(enabled):
            await rendezvous.wait()
            seen = current_thinking_preference()
            await rendezvous.wait()
            with pytest.raises(RuntimeError):
                with use_thinking_preference(not enabled):
                    raise RuntimeError("failed subcall")
            return seen, current_thinking_preference()

    assert current_thinking_preference() is None
    assert await asyncio.gather(turn(True), turn(False)) == [(True, True), (False, False)]
    assert current_thinking_preference() is None


async def test_queue_persists_disabled_preference_for_replay_and_delivery(monkeypatch):
    session = SimpleNamespace(info={}, scalar=AsyncMock(return_value=None), add=Mock(), flush=AsyncMock(), commit=AsyncMock())
    user = SimpleNamespace(id="U1", ontology_id=1, tenant_id=None)
    monkeypatch.setattr(task_service, "human", Mock())
    monkeypatch.setattr(message_queue, "ready", AsyncMock(return_value=True))
    monkeypatch.setattr(message_queue, "get_adapter", lambda _: SimpleNamespace(xact_lock=AsyncMock()))
    monkeypatch.setattr(message_queue, "conversation", AsyncMock())
    monkeypatch.setattr(wakeup, "notify_queue", Mock())

    body = message_queue.Enqueue(channel="qa", conversationId="S1", message="查询可用对象。",
                                 requestId="same-request", thinkingEnabled=False)
    first = await message_queue.enqueue(body, session, user)
    row = session.add.call_args_list[0].args[0]
    session.scalar.return_value = row
    assert first["thinkingEnabled"] is False
    assert await message_queue.enqueue(body, session, user) == first
    with pytest.raises(Conflict) as exc:
        await message_queue.enqueue(body.model_copy(update={"thinking_enabled": True}), session, user)
    assert exc.value.code == "IDEMPOTENCY_CONFLICT"

    monkeypatch.setattr(workbench_service, "queue_context", AsyncMock(return_value={"head": None}))
    dispatch = AsyncMock(return_value={"sessionId": "S1", "turn": {"id": "T1"}})
    monkeypatch.setattr(workbench_service, "dispatch", dispatch)
    await queue_worker.deliver(session, user, row, Mock())
    sent = dispatch.await_args.args[3]
    assert sent.client_message_id == first["id"]
    assert sent.thinking_enabled is False
