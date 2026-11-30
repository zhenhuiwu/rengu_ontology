"""问数 LLM 客户端：支持 OpenAI 兼容服务与 Ollama，测试用 FakeLLM。

- 复用 OpenAI 官方 Python SDK（openai，Apache-2.0，https://github.com/openai/openai-python）
  的 AsyncOpenAI 调 DashScope compatible-mode，不再手写 httpx 请求 / 重试 / 响应解析。

- 路由用 `Depends(get_llm)` 取客户端，测试 `app.dependency_overrides[get_llm] = lambda: FakeLLM(...)`。
- key 从环境变量或本地 .env 的 DASHSCOPE_API_KEY 读取，环境优先且空串可显式禁用。
  模型 QA_LLM_MODEL、QA_LLM_BASE_URL、QA_LLM_TIMEOUT_S 同样支持 .env，不打印密钥。
- 未配置或停用 → 503 QA_LLM_UNAVAILABLE；Ollama 无鉴权模式不要求 key。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial, wraps
import inspect
from typing import Annotated, Any, Literal, Protocol
from urllib.parse import urlsplit
from weakref import WeakKeyDictionary

import httpx
from fastapi import Depends
from openai import APIConnectionError, APIError, APIStatusError, AsyncOpenAI, omit
from pydantic import SecretStr

from app.modules.qa.model_wait import model_call
from app.modules.qa.thinking import current_thinking_preference

_REAL_ASYNC_OPENAI = AsyncOpenAI
_CLIENT_POOLS: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[Any, ...], AsyncOpenAI]] = WeakKeyDictionary()
_CAPABILITY_CACHE: dict[tuple[str, str, str], float] = {}
_CAPABILITY_TTL_S = 600.0
_MAX_CAPABILITY_CACHE = 256
_MAX_TOOL_CONTINUATION_CHARS = 512_000


def _is_capability_unsupported(base_url: str, model: str, capability: str) -> bool:
    if not base_url or not model:
        return False
    key = (base_url.rstrip("/"), model, capability)
    expires = _CAPABILITY_CACHE.get(key)
    if expires is None:
        return False
    if expires <= time.monotonic():
        _CAPABILITY_CACHE.pop(key, None)
        return False
    return True


def _mark_capability_unsupported(base_url: str, model: str, capability: str) -> None:
    if not base_url or not model:
        return
    if len(_CAPABILITY_CACHE) >= _MAX_CAPABILITY_CACHE:
        oldest = min(_CAPABILITY_CACHE, key=_CAPABILITY_CACHE.__getitem__)
        _CAPABILITY_CACHE.pop(oldest, None)
    _CAPABILITY_CACHE[(base_url.rstrip("/"), model, capability)] = time.monotonic() + _CAPABILITY_TTL_S


def clear_capability_cache(base_url: str | None = None) -> None:
    """Clear remembered model capability fallbacks (e.g. after admin updates model settings)."""
    if not base_url:
        _CAPABILITY_CACHE.clear()
        return
    norm = base_url.rstrip("/")
    for key in [k for k in _CAPABILITY_CACHE if k[0] == norm]:
        _CAPABILITY_CACHE.pop(key, None)


class _PooledOpenAIClient:
    """Forwards chat calls to a loop-scoped shared AsyncOpenAI client; close() is a no-op."""

    def __init__(self, inner: AsyncOpenAI) -> None:
        self._inner = inner

    @property
    def chat(self):
        return self._inner.chat

    async def close(self) -> None:
        return None


def _shared_openai_client(api_key: str, base_url: str, timeout_s: float, max_retries: int) -> Any:
    if AsyncOpenAI is not _REAL_ASYNC_OPENAI:
        return AsyncOpenAI(
            api_key=api_key or "unused", base_url=base_url, timeout=timeout_s, max_retries=max_retries
        )
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return AsyncOpenAI(
            api_key=api_key or "unused", base_url=base_url, timeout=timeout_s, max_retries=max_retries
        )
    pool = _CLIENT_POOLS.get(loop)
    if pool is None:
        pool = {}
        _CLIENT_POOLS[loop] = pool
    key_digest = hashlib.sha256((api_key or "").encode("utf-8")).hexdigest()
    pool_key = (base_url, key_digest, float(timeout_s), int(max_retries))
    client = pool.get(pool_key)
    if client is None or getattr(client, "is_closed", lambda: False)():
        client = AsyncOpenAI(
            api_key=api_key or "unused", base_url=base_url, timeout=timeout_s, max_retries=max_retries
        )
        pool[pool_key] = client
    return _PooledOpenAIClient(client)


async def dispose_llm_clients() -> None:
    """Close pooled AsyncOpenAI HTTP clients for the current event loop on shutdown."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    pool = _CLIENT_POOLS.pop(loop, None)
    if not pool:
        return
    for client in list(pool.values()):
        try:
            await client.close()
        except Exception:
            pass

from app.core.errors import AppError
from app.db.session import SessionDep
from app.modules.admin.model_settings import ModelRuntime, chat_provider_options, environment_model, load_model_runtime

_timing_log = logging.getLogger("app.qa.timing")
_THINKING_OFF_REJECTED = "当前模型服务不接受关闭深度思考，请切换支持此设置的模型或开启深度思考后重试"


@dataclass
class _QaTiming:
    ontology_id: int
    started: float
    stage_started: float
    stage: str = "starting"
    model_count: int = 0
    model_ms: float = 0
    prepare_ms: float | None = None


_timing: ContextVar[_QaTiming | None] = ContextVar("qa_timing", default=None)


def timing_stage(name: str) -> None:
    """Only fixed stage names and durations; never log question/prompt/SQL content."""
    if (timing := _timing.get()) is not None:
        now = time.monotonic()
        _timing_log.info(
            "qa_stage ontologyId=%s stage=%s elapsedMs=%.1f",
            timing.ontology_id,
            timing.stage,
            (now - timing.stage_started) * 1000,
        )
        timing.stage, timing.stage_started = name, now


def observe_answer(func):
    """Request-local timing, including early returns, failures and cancellation."""

    @wraps(func)
    async def wrapped(session, *args, **kwargs):
        oid = session.info.get("ontology_id")
        started = time.monotonic()
        timing = _QaTiming(oid if type(oid) is int else 0, started, started)
        trace_builder = session.info.get("qa_turn_trace")
        routing_ms = sum(step.get("modelDurationMs", 0) for step in trace_builder.steps) if trace_builder else 0
        token = _timing.set(timing)
        outcome = "ok"
        try:
            result = await func(session, *args, **kwargs)
            # Include model calls inside query-planning tools as well as the outer answer loop.
            if timing.model_count and isinstance(result, tuple) and len(result) > 1 and isinstance(result[1], dict):
                answer = result[1].get("answer")
                trace = answer.get("agentTrace") if isinstance(answer, dict) else None
                if isinstance(trace, dict):
                    trace["modelDurationMs"] = routing_ms + round(timing.model_ms)
            return result
        except BaseException as error:
            outcome = type(error).__name__
            raise
        finally:
            try:
                timing_stage("finished")
                total_ms = (time.monotonic() - timing.started) * 1000
                _timing_log.info(
                    "qa_total ontologyId=%s outcome=%s totalMs=%.1f modelCount=%s "
                    "modelMs=%.1f prepareMs=%.1f",
                    timing.ontology_id,
                    outcome,
                    total_ms,
                    timing.model_count,
                    timing.model_ms,
                    timing.prepare_ms if timing.prepare_ms is not None else total_ms,
                )
            finally:
                _timing.reset(token)

    return wrapped


_THINK_BLOCK_RE = re.compile(r"<think\b[^>]*>.*?</think\s*>", re.I | re.S)
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.I | re.S)
_SECRET_STREAM_PREFIXES = ("rg_live_", "rg_test_", "sk-", "bearer")


def strip_thinking_tags(text: str) -> str:
    """Remove <think>...</think> reasoning blocks emitted by local/reasoning models."""
    if not isinstance(text, str) or "<think" not in text.lower():
        return text
    cleaned = _THINK_BLOCK_RE.sub("", text)
    # If an unclosed <think> tag remains at the very beginning before JSON/text, leave as-is unless empty.
    return cleaned.strip()


def extract_json_object_text(raw: str) -> str:
    """Extract the first complete top-level JSON object substring after stripping think tags and code fences."""
    if not isinstance(raw, str):
        return ""
    cleaned = strip_thinking_tags(raw).strip()
    fence = _FENCE_RE.match(cleaned)
    if fence:
        cleaned = fence.group(1).strip()
    if not cleaned:
        return cleaned
    decoder = json.JSONDecoder()
    pos = cleaned.find("{")
    while pos != -1:
        try:
            obj, end = decoder.raw_decode(cleaned, pos)
            if isinstance(obj, dict):
                return cleaned[pos:end]
        except json.JSONDecodeError:
            pass
        pos = cleaned.find("{", pos + 1)
    return cleaned


def _safe_stream_text(accumulated: str) -> str | None:
    """Return user-visible text from an in-progress stream, suppressing <think> blocks and partial secrets."""
    if not accumulated:
        return ""
    text = _THINK_BLOCK_RE.sub("", accumulated)
    lower = text.lower()
    open_idx = lower.find("<think")
    if open_idx != -1:
        text = text[:open_idx]
    text = text.lstrip()
    if not text:
        return ""
    lower = text.lower()
    for prefix in _SECRET_STREAM_PREFIXES:
        if prefix in lower:
            return ""
        for length in range(len(prefix) - 1, 0, -1):
            if lower.endswith(prefix[:length]):
                return text[:-length]
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return text


class ToolsUnsupported(Exception):
    """Raised when the active LLM endpoint explicitly rejects OpenAI-compatible tool calling."""


@dataclass(frozen=True)
class ToolCallItem:
    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class ToolTurnResult:
    tool_calls: tuple[ToolCallItem, ...] = ()
    content: str = ""
    finish_reason: str = "stop"
    reasoning: str = ""
    # Exact provider output for the next tool round, separate from redacted trace text.
    continuation_reasoning: SecretStr | None = field(default=None, repr=False, compare=False)


def _accepts_kwarg(fn: Any, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == name:
            return True
    return False


def _supported_kwargs(fn: Any, candidate_kwargs: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in candidate_kwargs.items() if v is not None and _accepts_kwarg(fn, k)}


async def _emit_cb(cb: Any, value: str) -> None:
    if cb is None:
        return
    res = cb(value)
    if inspect.isawaitable(res):
        await res


async def timed_generate_sql(llm, messages: list[dict[str, str]]) -> str:
    if llm is None:
        raise AppError("尚未配置智能问答模型，请在系统设置中配置模型后重试", code="QA_LLM_UNAVAILABLE", status_code=503)
    return await _timed_generate(llm.generate_sql, messages, tier=getattr(llm, "_model_tier", "primary"))


async def timed_generate_json(
    llm,
    messages: list[dict[str, str]],
    *,
    on_content=None,
    on_reasoning: Callable[[str], Awaitable[None]] | None = None,
    thinking: Literal["auto", "off"] = "auto",
    max_tokens: int | None = None,
) -> str:
    if llm is None:
        raise AppError("尚未配置智能问答模型，请在系统设置中配置模型后重试", code="QA_LLM_UNAVAILABLE", status_code=503)
    tier = getattr(llm, "_model_tier", "primary")
    extras = {
        "on_reasoning": on_reasoning,
        "thinking": thinking if thinking != "auto" else None,
        "max_tokens": max_tokens,
    }
    streaming = getattr(llm, "generate_json_stream", None)
    if (on_content is not None or on_reasoning is not None) and callable(streaming):
        kw = {"on_content": on_content, **_supported_kwargs(streaming, extras)}
        return await _timed_generate(partial(streaming, **kw), messages, tier=tier)
    generate = getattr(llm, "generate_json", None)
    target = generate if callable(generate) else llm.generate_sql
    kw = _supported_kwargs(target, extras)
    return await _timed_generate(partial(target, **kw) if kw else target, messages, tier=tier)


async def timed_generate_with_tools(
    llm,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    on_content=None,
    on_reasoning: Callable[[str], Awaitable[None]] | None = None,
    thinking: Literal["auto", "off"] = "auto",
    max_tokens: int | None = None,
) -> ToolTurnResult:
    if llm is None:
        raise AppError("尚未配置智能问答模型，请在系统设置中配置模型后重试", code="QA_LLM_UNAVAILABLE", status_code=503)
    fn = getattr(llm, "generate_with_tools", None)
    if not callable(fn):
        raise ToolsUnsupported()
    call_kwargs: dict[str, Any] = {"on_content": on_content}
    call_kwargs.update(
        _supported_kwargs(
            fn,
            {
                "on_reasoning": on_reasoning,
                "thinking": thinking if thinking != "auto" else None,
                "max_tokens": max_tokens,
            },
        )
    )
    timing = _timing.get()
    if timing is None:
        return await fn(messages, tools, **call_kwargs)
    started = time.monotonic()
    if timing.prepare_ms is None:
        timing.prepare_ms = (started - timing.started) * 1000
    timing.model_count += 1
    response_chars, outcome = 0, "ok"
    tier = getattr(llm, "_model_tier", "primary")
    try:
        result = await fn(messages, tools, **call_kwargs)
        response_chars = (
            len(result.content)
            + len(getattr(result, "reasoning", "") or "")
            + sum(len(tc.arguments) + len(tc.name) for tc in result.tool_calls)
        )
        return result
    except BaseException as error:
        outcome = type(error).__name__
        raise
    finally:
        duration_ms = (time.monotonic() - started) * 1000
        timing.model_ms += duration_ms
        _timing_log.info(
            "qa_model ontologyId=%s attempt=%s durationMs=%.1f promptChars=%s responseChars=%s outcome=%s modelTier=%s",
            timing.ontology_id,
            timing.model_count,
            duration_ms,
            sum(len(str(message.get("content") or "")) for message in messages),
            response_chars,
            outcome,
            tier,
        )


async def _timed_generate(generate, messages: list[dict[str, str]], *, tier: str = "primary") -> str:
    """One logical model call; duration includes the client's existing transport retries."""
    timing = _timing.get()
    if timing is None:
        return await generate(messages)
    started = time.monotonic()
    if timing.prepare_ms is None:
        timing.prepare_ms = (started - timing.started) * 1000
    timing.model_count += 1
    response_chars, outcome = 0, "ok"
    try:
        reply = await generate(messages)
        response_chars = len(reply)
        return reply
    except BaseException as error:
        outcome = type(error).__name__
        raise
    finally:
        duration_ms = (time.monotonic() - started) * 1000
        timing.model_ms += duration_ms
        _timing_log.info(
            "qa_model ontologyId=%s attempt=%s durationMs=%.1f promptChars=%s responseChars=%s outcome=%s modelTier=%s",
            timing.ontology_id,
            timing.model_count,
            duration_ms,
            sum(len(message.get("content", "")) for message in messages),
            response_chars,
            outcome,
            tier,
        )


class QaLlmUnavailable(AppError):
    status_code = 503
    code = "QA_LLM_UNAVAILABLE"
    message = "问数大模型未配置（缺少 DASHSCOPE_API_KEY）"


class QaLlmFailed(AppError):
    status_code = 502
    code = "QA_LLM_FAILED"
    message = "调用大模型失败"


class QaLlmPaymentRequired(QaLlmFailed):
    code = "QA_LLM_PAYMENT_REQUIRED"
    message = "模型服务拒绝计费请求，请管理员核对服务额度后继续原目标（HTTP 402）"


class LLMClient(Protocol):
    async def generate_sql(self, prompt: list[dict[str, str]]) -> str: ...


def _model_http_error(status: int) -> QaLlmFailed:
    if status in (401, 403):
        return QaLlmFailed(f"模型服务拒绝了此连接（HTTP {status}），请在模型设置中核对凭据和模型访问权限")
    return QaLlmFailed(f"大模型返回 {status}")


def _option_unsupported(error: APIStatusError, param_name: str, aliases: tuple[str, ...]) -> bool:
    """Only fall back when the provider explicitly rejects the optional parameter."""
    if error.status_code not in (400, 422):
        return False
    body = error.body
    if isinstance(body, dict):
        for detail in body.get("detail", []) if isinstance(body.get("detail"), list) else []:
            if (isinstance(detail, dict) and detail.get("type") == "extra_forbidden"
                    and isinstance(detail.get("loc"), (list, tuple)) and param_name in detail["loc"]):
                return True
        payload = body.get("error", body)
    else:
        payload = {}
    error_text = payload if isinstance(payload, str) else None
    payload = payload if isinstance(payload, dict) else {}
    param = str(payload.get("param") or error.param or "").lower()
    code = str(payload.get("code") or error.code or "").lower()
    message = payload.get("message") or error_text or (body if isinstance(body, str) else error.message)
    message = message.lower() if isinstance(message, str) else ""
    named = (param == param_name or param.startswith(param_name + ".")) if param else any(
        name in message for name in aliases)
    rejected = code in ("unsupported_parameter", "unknown_parameter", "unsupported_value", "unknown_field") or bool(re.search(
        r"not supported|does not support|doesn't support|unsupported|"
        r"(?:unknown|unrecognized|unexpected) (?:request |keyword )?(?:parameter|field|argument)|extra inputs are not permitted", message))
    return named and rejected


def _thinking_dialect(base_url: str, provider: str, model: str) -> str:
    host = urlsplit(base_url).hostname or ""
    model = model.lower().rsplit("/", 1)[-1]
    if provider == "ollama" or host == "ollama.com":
        return "ollama"
    if provider == "deepseek" or host == "api.deepseek.com":
        return "deepseek"
    if (provider == "dashscope" or host.endswith(".maas.aliyuncs.com")
            or re.fullmatch(r"dashscope(?:-[a-z0-9-]+)?\.aliyuncs\.com", host)):
        return "dashscope"
    if provider == "vllm" and model.startswith("qwen3"):
        return "vllm_qwen"
    if host == "api.openai.com" and re.match(r"(?:gpt-[5-9]|o[1-9])", model):
        return "openai"
    return "default"


class DashScopeLLM:
    """AsyncOpenAI(base_url=DashScope).chat.completions.create，返回首条回复原文（SQL 由调用方抽取）。"""

    def __init__(
        self, api_key: str, model: str, base_url: str, timeout_s: float, *, before_dispatch=None,
        streaming: bool = False, temperature: float = 0, fast_model: str | None = None, provider: str = "openai",
    ) -> None:
        self.model = model
        self.fast_model = fast_model.strip() if isinstance(fast_model, str) and fast_model.strip() else None
        self._model_tier = "primary"
        self._no_auth = not api_key
        self.base_url = base_url.rstrip("/")
        self._provider = provider
        self._thinking_dialect = _thinking_dialect(self.base_url, provider, model)
        self.timeout_s = timeout_s
        self.temperature = temperature
        self._json_supported = not _is_capability_unsupported(self.base_url, self.model, "json")
        self._tools_supported = not _is_capability_unsupported(self.base_url, self.model, "tools")
        self._before_dispatch = before_dispatch
        self._streaming = streaming
        self._client = _shared_openai_client(
            api_key, self.base_url, timeout_s, 0 if before_dispatch is not None else 1
        )

    def fast_variant(self) -> DashScopeLLM:
        """Return a sibling client targeting fast_model when configured, sharing the HTTP connection pool."""
        fast = getattr(self, "fast_model", None)
        if not fast or fast == self.model:
            return self
        clone = DashScopeLLM.__new__(DashScopeLLM)
        clone.model = fast
        clone.fast_model = fast
        clone._model_tier = "fast"
        clone._no_auth = self._no_auth
        clone.base_url = getattr(self, "base_url", "")
        clone._provider = getattr(self, "_provider", "openai")
        clone._thinking_dialect = _thinking_dialect(clone.base_url, clone._provider, fast)
        clone.timeout_s = getattr(self, "timeout_s", 30.0)
        clone.temperature = getattr(self, "temperature", 0)
        clone._json_supported = not _is_capability_unsupported(clone.base_url, clone.model, "json")
        clone._tools_supported = not _is_capability_unsupported(clone.base_url, clone.model, "tools")
        clone._before_dispatch = getattr(self, "_before_dispatch", None)
        clone._streaming = getattr(self, "_streaming", False)
        clone._client = self._client
        return clone

    def __repr__(self) -> str:  # 不把 key 带进日志 / traceback
        return f"DashScopeLLM(model={self.model!r})"

    async def generate_sql(self, prompt: list[dict[str, str]]) -> str:
        return await self._generate(prompt)

    async def generate_text(
        self,
        prompt: list[dict[str, Any]],
        *,
        on_content=None,
        on_reasoning: Callable[[str], Awaitable[None]] | None = None,
        thinking: Literal["auto", "off"] = "auto",
        max_tokens: int | None = None,
    ) -> str:
        return await self._generate(
            prompt,
            json_mode=False,
            on_content=on_content,
            on_reasoning=on_reasoning,
            thinking=thinking,
            max_tokens=max_tokens,
            safe_text_stream=True,
        )

    async def complete(
        self,
        prompt: list[dict[str, Any]],
        *,
        json_mode: bool = False,
        on_content=None,
        on_reasoning: Callable[[str], Awaitable[None]] | None = None,
        thinking: Literal["auto", "off"] = "auto",
        max_tokens: int | None = None,
    ) -> str:
        return await self._generate(
            prompt,
            json_mode=json_mode,
            on_content=on_content,
            on_reasoning=on_reasoning,
            thinking=thinking,
            max_tokens=max_tokens,
            safe_text_stream=not json_mode,
        )

    async def generate_json(
        self,
        prompt: list[dict[str, str]],
        *,
        on_reasoning: Callable[[str], Awaitable[None]] | None = None,
        thinking: Literal["auto", "off"] = "auto",
        max_tokens: int | None = None,
    ) -> str:
        return await self.generate_json_stream(
            prompt,
            on_content=None,
            on_reasoning=on_reasoning,
            thinking=thinking,
            max_tokens=max_tokens,
        )

    async def generate_json_stream(
        self,
        prompt: list[dict[str, str]],
        *,
        on_content,
        on_reasoning: Callable[[str], Awaitable[None]] | None = None,
        thinking: Literal["auto", "off"] = "auto",
        max_tokens: int | None = None,
    ) -> str:
        messages = [dict(message) for message in prompt]
        constraint = "只返回合法 JSON 对象。"
        system = next((message for message in messages if message.get("role") == "system"), None)
        if system is None:
            messages.insert(0, {"role": "system", "content": constraint})
        elif constraint not in system.get("content", ""):
            system["content"] = system.get("content", "") + "\n" + constraint
        return await self._generate(
            messages,
            json_mode=self._json_supported,
            on_content=on_content,
            on_reasoning=on_reasoning,
            thinking=thinking,
            max_tokens=max_tokens,
        )

    def _apply_thinking_and_tokens(
        self,
        options: dict[str, Any],
        *,
        thinking: Literal["auto", "off"],
        max_tokens: int | None,
    ) -> None:
        preference = current_thinking_preference()
        enabled = False if thinking == "off" else preference
        dialect = getattr(self, "_thinking_dialect", "default")
        # The official OpenAI reasoning models use max_completion_tokens and can reject temperature.
        official_reasoning = dialect == "openai" and enabled is not None
        if not official_reasoning:
            options["temperature"] = getattr(self, "temperature", 0)
        if max_tokens is not None and max_tokens > 0:
            options["max_completion_tokens" if official_reasoning else "max_tokens"] = int(max_tokens)
        if enabled is None:
            return
        if dialect == "deepseek":
            extra = {"thinking": {"type": "enabled" if enabled else "disabled"}}
        elif dialect == "dashscope":
            extra = {"enable_thinking": enabled}
        elif dialect in ("ollama", "openai"):
            extra = {"reasoning_effort": "high" if enabled else "none"}
            if dialect == "ollama" and not enabled and "gpt-oss" in self.model.lower():
                # Ollama documents that this model maps "none" to its lowest supported effort.
                self._log_thinking_default("ollama_gpt_oss_minimum")
        elif dialect == "vllm_qwen":
            extra = {"chat_template_kwargs": {"enable_thinking": enabled}}
        elif preference is None:
            # Retain the older best-effort bounded-call optimization on compatible gateways.
            extra = {"enable_thinking": False}
        else:
            self._log_thinking_default(dialect)
            return
        capability = self._thinking_capability(extra)
        if _is_capability_unsupported(getattr(self, "base_url", ""), self.model, capability):
            if preference is False:
                raise QaLlmFailed(_THINKING_OFF_REJECTED)
            return
        options["extra_body"] = extra
        if dialect == "dashscope" and enabled and getattr(self, "_preview_supported", True):
            # Open-source DashScope deployments can require streaming with thinking enabled.
            options["stream"] = True

    def _log_thinking_default(self, dialect: str) -> None:
        base_url = getattr(self, "base_url", "")
        capability = f"thinking_default:{dialect}"
        if not _is_capability_unsupported(base_url, self.model, capability):
            _timing_log.info("qa_thinking_switch fallback=model_default dialect=%s", dialect)
            _mark_capability_unsupported(base_url, self.model, capability)

    @staticmethod
    def _thinking_capability(extra: dict[str, Any]) -> str:
        # Rejection of a single value (e.g. "none") must not disable the other mode.
        return "thinking_switch:" + json.dumps(extra, sort_keys=True)

    def _handle_thinking_rejection(self, options: dict[str, Any], error: APIStatusError) -> bool:
        extra = options.get("extra_body")
        if not extra:
            return False
        param = next(iter(extra))
        if not _option_unsupported(error, param, (param,)):
            return False
        _mark_capability_unsupported(getattr(self, "base_url", ""), self.model, self._thinking_capability(extra))
        _timing_log.info("qa_thinking_switch unsupported dialect=%s status=%s",
                         getattr(self, "_thinking_dialect", "default"), error.status_code)
        if current_thinking_preference() is False:
            raise QaLlmFailed(_THINKING_OFF_REJECTED) from None
        del options["extra_body"]
        return True

    @model_call
    async def generate_with_tools(
        self,
        prompt: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        on_content=None,
        on_reasoning: Callable[[str], Awaitable[None]] | None = None,
        thinking: Literal["auto", "off"] = "auto",
        max_tokens: int | None = None,
    ) -> ToolTurnResult:
        """Invoke OpenAI-compatible native function calling with dual-track reasoning/content streaming and safe fallback."""
        from app.modules.qa.trace_formatter import StreamThoughtSplitter, redact_trace_text

        if not getattr(self, "_tools_supported", True):
            raise ToolsUnsupported()
        include_reasoning = current_thinking_preference() is not False
        if not include_reasoning:
            on_reasoning = None
        replay_reasoning = bool(tools and include_reasoning and getattr(self, "_thinking_dialect", "") == "deepseek")
        options: dict[str, Any] = {}
        if tools:
            options["tools"] = tools
            options["tool_choice"] = "auto"
        self._apply_thinking_and_tokens(options, thinking=thinking, max_tokens=max_tokens)
        want_stream = self._streaming or (
            (on_content is not None or on_reasoning is not None)
            and getattr(self, "_preview_supported", True)
        )
        if want_stream:
            options["stream"] = True
        try:
            while True:
                if self._before_dispatch is not None:
                    await self._before_dispatch()
                try:
                    response = await self._client.chat.completions.create(
                        model=self.model,
                        messages=prompt,
                        **options,
                        **({"extra_headers": {"Authorization": omit}} if self._no_auth else {}),
                    )
                    break
                except APIStatusError as error:
                    if "tools" in options and (
                        _option_unsupported(
                            error,
                            "tools",
                            ("tools", "tool_choice", "tool calling", "function calling", "does not support tools"),
                        )
                        or _option_unsupported(error, "tool_choice", ("tool_choice", "tools"))
                    ):
                        self._tools_supported = False
                        _mark_capability_unsupported(getattr(self, "base_url", ""), self.model, "tools")
                        _timing_log.info("qa_tools_mode fallback=unsupported_parameter status=%s", error.status_code)
                        raise ToolsUnsupported() from None
                    if "stream" in options and _option_unsupported(
                        error, "stream", ("streaming", "stream")
                    ):
                        self._preview_supported = False
                        del options["stream"]
                        continue
                    if self._handle_thinking_rejection(options, error):
                        continue
                    raise
            if options.get("stream") and not hasattr(response, "choices"):
                visible_parts: list[str] = []
                reasoning_parts: list[str] = []
                continuation_parts: list[str] = []
                continuation_size = 0
                splitter = StreamThoughtSplitter()
                tool_acc: dict[int, dict[str, str]] = {}
                size, reasoning_size, finished, finish_reason = 0, 0, False, "stop"
                next_update = 0.0
                last_sent = ""
                async with response:
                    async for chunk in response:
                        if not chunk.choices:
                            continue
                        choice = chunk.choices[0]
                        delta = choice.delta
                        text_piece = getattr(delta, "content", None) or ""
                        reasoning_piece = (
                            getattr(delta, "reasoning_content", None)
                            or getattr(delta, "reasoning", None)
                            or ""
                        )
                        if replay_reasoning and reasoning_piece:
                            continuation_size += len(reasoning_piece)
                            if continuation_size > _MAX_TOOL_CONTINUATION_CHARS:
                                raise QaLlmFailed("模型工具续接上下文超出长度限制")
                            continuation_parts.append(reasoning_piece)
                        if text_piece or reasoning_piece:
                            r_chunk, c_chunk = splitter.feed(text_piece, reasoning_piece)
                            if r_chunk and include_reasoning:
                                reasoning_size += len(r_chunk)
                                if reasoning_size <= 100000:
                                    reasoning_parts.append(r_chunk)
                                if on_reasoning is not None:
                                    await _emit_cb(on_reasoning, r_chunk)
                            if c_chunk:
                                size += len(c_chunk)
                                if size > 100000:
                                    raise QaLlmFailed("大模型回复超出决策长度限制")
                                visible_parts.append(c_chunk)
                        else:
                            c_chunk = ""
                        tc_deltas = getattr(delta, "tool_calls", None) or []
                        for tc in tc_deltas:
                            idx = getattr(tc, "index", None)
                            if idx is None:
                                idx = len(tool_acc)
                            slot = tool_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                            if getattr(tc, "id", None):
                                slot["id"] = tc.id
                            fn = getattr(tc, "function", None)
                            if fn is not None:
                                if getattr(fn, "name", None):
                                    slot["name"] += fn.name
                                if getattr(fn, "arguments", None):
                                    size += len(fn.arguments)
                                    if size > 100000:
                                        raise QaLlmFailed("大模型回复超出决策长度限制")
                                    slot["arguments"] += fn.arguments
                        if choice.finish_reason is not None:
                            if choice.finish_reason not in ("stop", "tool_calls", "function_call"):
                                raise QaLlmFailed("大模型回复未完整结束")
                            finished = True
                            finish_reason = choice.finish_reason
                            tail_r, tail_c = splitter.flush()
                            if tail_r and include_reasoning:
                                reasoning_size += len(tail_r)
                                if reasoning_size <= 100000:
                                    reasoning_parts.append(tail_r)
                                if on_reasoning is not None:
                                    await _emit_cb(on_reasoning, tail_r)
                            if tail_c:
                                size += len(tail_c)
                                if size > 100000:
                                    raise QaLlmFailed("大模型回复超出决策长度限制")
                                visible_parts.append(tail_c)
                        now = time.monotonic()
                        if on_content is not None and not tool_acc and ((c_chunk and now >= next_update) or finished):
                            visible = _safe_stream_text("".join(visible_parts))
                            if visible is not None and visible != last_sent:
                                await _emit_cb(on_content, visible)
                                last_sent = visible
                            next_update = now + 0.08
                if not finished:
                    raise QaLlmFailed("大模型流式回复中断，未执行不完整决策")
                tail_r, tail_c = splitter.flush()
                if tail_r and include_reasoning:
                    reasoning_parts.append(tail_r)
                    if on_reasoning is not None:
                        await _emit_cb(on_reasoning, tail_r)
                if tail_c:
                    visible_parts.append(tail_c)
                    if on_content is not None and not tool_acc:
                        visible = _safe_stream_text("".join(visible_parts))
                        if visible is not None and visible != last_sent:
                            await _emit_cb(on_content, visible)
                calls = tuple(
                    ToolCallItem(
                        id=slot["id"] or f"call_{idx}",
                        name=slot["name"].strip(),
                        arguments=slot["arguments"] or "{}",
                    )
                    for idx, slot in sorted(tool_acc.items())
                    if slot["name"].strip()
                )
                return ToolTurnResult(
                    tool_calls=calls,
                    content=strip_thinking_tags("".join(visible_parts)),
                    finish_reason=finish_reason,
                    reasoning=redact_trace_text("".join(reasoning_parts).strip(), max_len=16000),
                    continuation_reasoning=SecretStr("".join(continuation_parts)) if replay_reasoning and calls else None,
                )
        except ToolsUnsupported:
            raise
        except APIStatusError as error:
            if error.status_code == 402:
                raise QaLlmPaymentRequired() from None
            raise _model_http_error(error.status_code) from None
        except APIConnectionError as error:
            raise QaLlmFailed(f"调用大模型失败：{type(error).__name__}") from None
        except httpx.TimeoutException:
            raise QaLlmFailed("调用大模型失败：APITimeoutError") from None
        except httpx.TransportError:
            raise QaLlmFailed("调用大模型失败：APIConnectionError") from None
        except APIError:
            raise QaLlmFailed("大模型返回格式无法解析") from None
        if not response.choices:
            raise QaLlmFailed("大模型返回格式无法解析")
        choice0 = response.choices[0]
        msg = choice0.message
        raw_tcs = getattr(msg, "tool_calls", None) or []
        calls = tuple(
            ToolCallItem(
                id=getattr(tc, "id", None) or f"call_{idx}",
                name=(getattr(getattr(tc, "function", None), "name", None) or "").strip(),
                arguments=getattr(getattr(tc, "function", None), "arguments", None) or "{}",
            )
            for idx, tc in enumerate(raw_tcs)
            if (getattr(getattr(tc, "function", None), "name", None) or "").strip()
        )
        raw_content = getattr(msg, "content", None) or ""
        raw_reasoning = getattr(msg, "reasoning_content", None) or getattr(msg, "reasoning", None) or ""
        splitter = StreamThoughtSplitter()
        r1, c1 = splitter.feed(raw_content, raw_reasoning)
        r2, c2 = splitter.flush()
        if replay_reasoning and calls and len(raw_reasoning) > _MAX_TOOL_CONTINUATION_CHARS:
            raise QaLlmFailed("模型工具续接上下文超出长度限制")
        clean_reasoning = redact_trace_text((r1 + r2).strip(), max_len=16000) if include_reasoning else ""
        if clean_reasoning and on_reasoning is not None:
            await _emit_cb(on_reasoning, clean_reasoning)
        return ToolTurnResult(
            tool_calls=calls,
            content=strip_thinking_tags(c1 + c2),
            finish_reason=getattr(choice0, "finish_reason", None) or "stop",
            reasoning=clean_reasoning,
            continuation_reasoning=SecretStr(raw_reasoning) if replay_reasoning and calls else None,
        )

    @model_call
    async def _generate(
        self,
        prompt: list[dict[str, Any]],
        *,
        json_mode: bool = False,
        on_content=None,
        on_reasoning: Callable[[str], Awaitable[None]] | None = None,
        thinking: Literal["auto", "off"] = "auto",
        max_tokens: int | None = None,
        safe_text_stream: bool = False,
    ) -> str:
        from app.modules.qa.trace_formatter import StreamThoughtSplitter, redact_trace_text

        options: dict[str, Any] = {"response_format": {"type": "json_object"}} if json_mode else {}
        if current_thinking_preference() is False:
            on_reasoning = None
        self._apply_thinking_and_tokens(options, thinking=thinking, max_tokens=max_tokens)
        if self._streaming or (
            (on_content is not None or on_reasoning is not None)
            and getattr(self, "_preview_supported", True)
        ):
            options["stream"] = True
        try:
            while True:
                if self._before_dispatch is not None:
                    await self._before_dispatch()
                try:
                    response = await self._client.chat.completions.create(
                        model=self.model, messages=prompt, **options,
                        **({"extra_headers": {"Authorization": omit}} if self._no_auth else {}))
                    break
                except APIStatusError as error:
                    if "response_format" in options and _option_unsupported(
                        error, "response_format", ("response_format", "json_object", "json mode", "json_mode")
                    ):
                        self._json_supported = False
                        _mark_capability_unsupported(getattr(self, "base_url", ""), self.model, "json")
                        del options["response_format"]
                        _timing_log.info("qa_json_mode fallback=unsupported_parameter status=%s", error.status_code)
                        continue
                    if "stream" in options and _option_unsupported(
                        error, "stream", ("streaming", "stream")
                    ):
                        self._preview_supported = False
                        del options["stream"]
                        continue
                    if self._handle_thinking_rejection(options, error):
                        continue
                    raise
            if options.get("stream") and not hasattr(response, "choices"):
                visible_parts: list[str] = []
                splitter = StreamThoughtSplitter()
                size, finished = 0, False
                next_update = 0.0
                last_sent = ""
                async with response:
                    async for chunk in response:
                        if not chunk.choices:
                            continue
                        choice = chunk.choices[0]
                        delta = choice.delta
                        content = getattr(delta, "content", None) or ""
                        reasoning_piece = (
                            getattr(delta, "reasoning_content", None)
                            or getattr(delta, "reasoning", None)
                            or ""
                        )
                        r_chunk, c_chunk = splitter.feed(content, reasoning_piece)
                        if r_chunk and on_reasoning is not None:
                            await _emit_cb(on_reasoning, r_chunk)
                        if c_chunk:
                            size += len(c_chunk)
                            if size > 100000:
                                raise QaLlmFailed("大模型回复超出决策长度限制")
                            visible_parts.append(c_chunk)
                        if choice.finish_reason is not None:
                            if choice.finish_reason != "stop":
                                raise QaLlmFailed("大模型回复未完整结束")
                            finished = True
                            tail_r, tail_c = splitter.flush()
                            if tail_r and on_reasoning is not None:
                                await _emit_cb(on_reasoning, tail_r)
                            if tail_c:
                                size += len(tail_c)
                                if size > 100000:
                                    raise QaLlmFailed("大模型回复超出决策长度限制")
                                visible_parts.append(tail_c)
                        now = time.monotonic()
                        if on_content is not None and ((c_chunk and now >= next_update) or finished):
                            joined = "".join(visible_parts)
                            emitted = _safe_stream_text(joined) if safe_text_stream else joined
                            if emitted is not None and emitted != last_sent:
                                await _emit_cb(on_content, emitted)
                                last_sent = emitted
                            next_update = now + 0.08
                if not finished:
                    raise QaLlmFailed("大模型流式回复中断，未执行不完整决策")
                tail_r, tail_c = splitter.flush()
                if tail_r and on_reasoning is not None:
                    await _emit_cb(on_reasoning, tail_r)
                if tail_c:
                    visible_parts.append(tail_c)
                return "".join(visible_parts)
        except APIStatusError as error:
            if error.status_code == 402:
                raise QaLlmPaymentRequired() from None
            raise _model_http_error(error.status_code) from None
        except APIConnectionError as error:
            raise QaLlmFailed(f"调用大模型失败：{type(error).__name__}") from None
        except httpx.TimeoutException:
            raise QaLlmFailed("调用大模型失败：APITimeoutError") from None
        except httpx.TransportError:
            raise QaLlmFailed("调用大模型失败：APIConnectionError") from None
        except APIError:
            raise QaLlmFailed("大模型返回格式无法解析") from None
        if not response.choices:
            raise QaLlmFailed("大模型返回格式无法解析")
        msg0 = response.choices[0].message
        raw_content = getattr(msg0, "content", None) or ""
        raw_reasoning = getattr(msg0, "reasoning_content", None) or getattr(msg0, "reasoning", None) or ""
        if raw_reasoning or "<think" in raw_content.lower():
            splitter = StreamThoughtSplitter()
            r1, c1 = splitter.feed(raw_content, raw_reasoning)
            r2, c2 = splitter.flush()
            clean_r = redact_trace_text((r1 + r2).strip(), max_len=16000)
            if clean_r and on_reasoning is not None:
                await _emit_cb(on_reasoning, clean_r)
            return (c1 + c2) if not json_mode else (c1 + c2).strip()
        return raw_content


class FakeLLM:
    """测试用：固定返回给定文本，记下收到的 prompt。"""

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.prompts: list[list[dict[str, str]]] = []

    async def generate_sql(self, prompt: list[dict[str, str]]) -> str:
        self.prompts.append(prompt)
        return self.reply

    async def generate_text(
        self,
        prompt: list[dict[str, Any]],
        *,
        on_content=None,
        on_reasoning: Callable[[str], Awaitable[None]] | None = None,
        thinking: Literal["auto", "off"] = "auto",
        max_tokens: int | None = None,
    ) -> str:
        self.prompts.append(prompt)
        if on_content is not None:
            await _emit_cb(on_content, self.reply)
        return self.reply

    async def complete(
        self,
        prompt: list[dict[str, Any]],
        *,
        json_mode: bool = False,
        on_content=None,
        on_reasoning: Callable[[str], Awaitable[None]] | None = None,
        thinking: Literal["auto", "off"] = "auto",
        max_tokens: int | None = None,
    ) -> str:
        return await self.generate_text(
            prompt,
            on_content=on_content,
            on_reasoning=on_reasoning,
            thinking=thinking,
            max_tokens=max_tokens,
        )


DEFAULT_MODEL = "qwen-flash"
DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"


async def configured_runtime(session: SessionDep) -> ModelRuntime:
    return await load_model_runtime(session, "qa")


def get_llm(runtime: Annotated[ModelRuntime | None, Depends(configured_runtime)] = None) -> LLMClient:
    runtime = runtime or environment_model("qa")
    if not runtime.value.enabled or (
        runtime.value.auth_mode == "key" and not runtime.api_key.get_secret_value()
    ):
        raise QaLlmUnavailable("问数大模型已停用或未配置密钥")
    return DashScopeLLM(
        runtime.api_key.get_secret_value(),
        runtime.value.model,
        runtime.value.base_url,
        runtime.value.timeout_sec,
        fast_model=runtime.value.fast_model,
        **chat_provider_options(runtime),
    )
