"""Definitions only: optional JSON mode through an in-memory SDK boundary; never HTTP."""

import time
from copy import deepcopy
from types import SimpleNamespace

import pytest
from openai import APIConnectionError, APIStatusError, omit

from app.modules.qa import llm

PROMPT = [{"role": "system", "content": "Return one JSON object."}]


def status_error(status, body):
    response = SimpleNamespace(status_code=status, headers={}, request=SimpleNamespace())
    return APIStatusError("provider rejected request", response=response, body=body)


def client(responses=()):
    calls, pending = [], iter(responses)

    async def create(**kwargs):
        calls.append(kwargs)
        reply = next(pending, '{"queryPlan":{}}')
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))])

    value = llm.DashScopeLLM.__new__(llm.DashScopeLLM)
    value.model, value._no_auth, value._json_supported = "fixture-model", True, True
    value._before_dispatch = None
    value._streaming = False
    value._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return value, calls


async def test_json_mode_is_optional_and_ollama_compatible_no_auth_is_preserved():
    value, calls = client()
    await value.generate_json(PROMPT)
    assert calls[0]["response_format"] == {"type": "json_object"}
    assert calls[0]["extra_headers"]["Authorization"] is omit
    await value.generate_sql(PROMPT)
    assert "response_format" not in calls[1]


@pytest.mark.parametrize("status,body", [
    (400, {"param": "response_format", "code": "unsupported_parameter", "message": "not supported"}),
    (400, {"error": {"message": "json_object is not supported by this model"}}),
    (400, {"error": "Unrecognized request argument supplied: response_format"}),
    (422, {"detail": [{"type": "extra_forbidden", "loc": ["body", "response_format"]}]}),
])
async def test_only_explicit_json_parameter_rejection_falls_back_once_and_is_remembered(status, body):
    value, calls = client([status_error(status, body)])
    assert await value.generate_json(PROMPT) == '{"queryPlan":{}}'
    assert len(calls) == 2 and "response_format" in calls[0] and "response_format" not in calls[1]
    await value.generate_json(PROMPT)
    assert "response_format" not in calls[2]


@pytest.mark.parametrize("status,body", [
    (400, {"param": "response_format", "message": "messages must contain the word json"}),
    (400, {"param": "model", "code": "unsupported_parameter", "message": "model not supported"}),
    (401, {"param": "response_format", "code": "unsupported_parameter"}),
    (429, {"param": "response_format", "code": "unsupported_parameter"}),
    (500, {"param": "response_format", "code": "unsupported_parameter"}),
])
async def test_other_provider_errors_never_fall_back_to_plain_generation(status, body):
    value, calls = client([status_error(status, body)])
    with pytest.raises(llm.QaLlmFailed):
        await value.generate_json(PROMPT)
    assert len(calls) == 1 and value._json_supported is True


async def test_network_error_is_not_a_json_capability_failure():
    value, calls = client([APIConnectionError(request=SimpleNamespace())])
    with pytest.raises(llm.QaLlmFailed):
        await value.generate_json(PROMPT)
    assert len(calls) == 1 and value._json_supported is True


async def test_billing_rejection_is_explicit_and_never_retried_or_downgraded():
    value, calls = client([status_error(402, {"message": "payment required"})])
    with pytest.raises(llm.QaLlmPaymentRequired):
        await value.generate_json(PROMPT)
    assert len(calls) == 1 and value._json_supported is True


async def test_optional_json_method_and_legacy_fake_share_existing_timing():
    fake = llm.FakeLLM('{"chat":{"text":"fixture"}}')
    timing = llm._QaTiming(1, time.monotonic(), time.monotonic())
    token = llm._timing.set(timing)
    try:
        assert await llm.timed_generate_json(fake, PROMPT) == fake.reply
        assert len(fake.prompts) == 1 and timing.model_count == 1
        value, calls = client()
        await llm.timed_generate_json(value, PROMPT)
        assert "response_format" in calls[0] and timing.model_count == 2
        await llm.timed_generate_sql(value, PROMPT)
        assert "response_format" not in calls[1] and timing.model_count == 3
    finally:
        llm._timing.reset(token)


async def test_only_navigation_memory_generation_selects_json_mode():
    from app.modules.qa import chain
    from app.modules.qa.generation_budget import GenerationBudget
    value, calls = client()
    await chain._generate_memory_reply(value, PROMPT, None, SimpleNamespace(info={}), GenerationBudget(), False,
                                       prefer_json=True)
    assert "response_format" in calls[0]
    await chain._generate_memory_reply(value, PROMPT, None, SimpleNamespace(info={}), GenerationBudget(), False)
    assert "response_format" not in calls[1]


async def test_preview_stream_falls_back_only_when_parameter_is_rejected():
    value, calls = client([status_error(400, {"param": "stream", "code": "unsupported_parameter"})])

    async def unexpected(_):
        pytest.fail("a non-streaming response cannot produce a partial draft")

    assert await llm.timed_generate_json(value, PROMPT, on_content=unexpected) == '{"queryPlan":{}}'
    assert calls[0]["stream"] is True and "stream" not in calls[1]
    assert calls[1]["response_format"] == {"type": "json_object"}
    await llm.timed_generate_json(value, PROMPT, on_content=unexpected)
    assert "stream" not in calls[2]


@pytest.mark.parametrize("content", [
    "按照目录继续规划，不要猜测字段。",
    "Return one JSON object using only catalog fields.",
    "按照目录规划。只返回合法 JSON 对象。",
])
async def test_json_boundary_keeps_system_content_and_adds_explicit_constraint_without_mutating_prompt(content):
    value, calls = client()
    prompt = [{"role": "system", "content": content}, {"role": "user", "content": "请根据真实取值候选补查。"}]
    original = deepcopy(prompt)
    await value.generate_json(prompt)
    messages = calls[0]["messages"]
    assert prompt == original and messages is not prompt
    assert all(sent is not supplied for sent, supplied in zip(messages, prompt))
    assert messages[0]["content"].startswith(content)
    assert messages[0]["content"].count("只返回合法 JSON 对象。") == 1
    assert messages[1] == original[1]
    assert calls[0]["response_format"] == {"type": "json_object"}


async def test_json_boundary_adds_system_constraint_if_prompt_has_no_system():
    value, calls = client()
    prompt = [{"role": "user", "content": "继续核对候选。"}]
    original = deepcopy(prompt)
    await value.generate_json(prompt)
    assert prompt == original
    assert calls[0]["messages"][0] == {"role": "system", "content": "只返回合法 JSON 对象。"}
    assert calls[0]["messages"][1] == original[0] and calls[0]["messages"][1] is not prompt[0]


@pytest.mark.parametrize("ending,error", [("stop", None), (None, None), ("length", None),
                                        (None, "timeout")])
async def test_stream_requires_complete_bounded_reply_and_always_closes(ending, error):
    import httpx

    class Stream:
        closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            self.closed = True

        async def __aiter__(self):
            yield SimpleNamespace(choices=[SimpleNamespace(
                delta=SimpleNamespace(content='{"answer":'), finish_reason=None)])
            if error:
                raise httpx.ReadTimeout("fixture")
            yield SimpleNamespace(choices=[SimpleNamespace(
                delta=SimpleNamespace(content='1}'), finish_reason=ending)])

    value, _ = client()
    value._streaming = True
    stream = Stream()

    async def create(**kwargs):
        assert kwargs["stream"] is True
        return stream

    value._client.chat.completions.create = create
    if ending == "stop":
        assert await value.generate_json(PROMPT) == '{"answer":1}'
    else:
        with pytest.raises(llm.QaLlmFailed):
            await value.generate_json(PROMPT)
    assert stream.closed
