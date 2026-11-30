"""大模型润色：OpenAI 兼容服务或 Ollama，使用已安装的 OpenAI SDK。

- key 从环境变量或本地 .env 的 DASHSCOPE_API_KEY 读取（不打印、不入库），环境空串可显式禁用。
  AUTO_ONTOLOGY_LLM_MODEL、AUTO_ONTOLOGY_LLM_BASE_URL、AUTO_ONTOLOGY_LLM_TIMEOUT_S 同样支持 .env。
- 未配置或停用：get_llm() 返回 None；Ollama 无鉴权模式不要求 key。
- 大模型只能改「显示名 / 分组 / 说明 / 反向名」；返回里的未知 id、结构字段一律忽略
  （主键、类型、外键、基数以内省为准，同 NVIDIA auto-ontology 的「结构确定、描述交给模型」）。
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable
from typing import Any, Literal, Protocol

import httpx
from openai import APIConnectionError, APIError, APIStatusError, omit

from app.modules.admin.model_settings import ModelRuntime, environment_model, load_model_runtime
from app.modules.qa.llm import (
    ToolCallItem,
    ToolTurnResult,
    ToolsUnsupported,
    _is_capability_unsupported,
    _mark_capability_unsupported,
    _option_unsupported,
    _shared_openai_client,
    strip_thinking_tags,
)
from app.modules.qa.trace_formatter import StreamThoughtSplitter, redact_trace_text

DEFAULT_MODEL = "qwen-flash"
DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
_MAX_STREAM_CHARS = 131072


def _make_tool_turn_result(
    *,
    tool_calls: tuple[ToolCallItem, ...],
    content: str,
    finish_reason: str,
    reasoning: str = "",
) -> ToolTurnResult:
    """Build ToolTurnResult with `reasoning` populated whether or not the dataclass defines that field."""
    fields = getattr(ToolTurnResult, "__dataclass_fields__", {})
    if "reasoning" in fields:
        return ToolTurnResult(
            tool_calls=tool_calls,
            content=content,
            finish_reason=finish_reason,
            reasoning=reasoning,  # type: ignore[call-arg]
        )
    result = ToolTurnResult(
        tool_calls=tool_calls,
        content=content,
        finish_reason=finish_reason,
    )
    try:
        object.__setattr__(result, "reasoning", reasoning)
    except AttributeError:
        pass
    return result


async def _emit_chunk(callback: Callable[[str], Any] | None, chunk: str) -> None:
    if callback is None or not chunk:
        return
    res = callback(chunk)
    if inspect.isawaitable(res):
        await res


def _is_thinking_option_unsupported(error: APIStatusError) -> bool:
    if _option_unsupported(error, "enable_thinking", ("enable_thinking", "thinking", "extra_body")):
        return True
    if error.status_code not in (400, 422):
        return False
    body_text = str(getattr(error, "body", "") or getattr(error, "message", "") or "").lower()
    return "enable_thinking" in body_text or ("thinking" in body_text and ("unsupported" in body_text or "not support" in body_text or "unknown" in body_text or "extra" in body_text))


class LlmError(Exception):
    """调用失败 / 返回无法解析。服务层捕获后退回规则结果，并把 str(e) 记进 warnings（不含 key）。"""


class LLMClient(Protocol):
    model: str

    async def complete(self, messages: list[dict[str, str]]) -> str: ...


class DashScopeLLM:
    def __init__(
        self,
        api_key: str,
        model: str,
        base_url: str,
        timeout_s: float,
        *,
        fast_model: str | None = None,
    ) -> None:
        self._key = api_key
        self.model = model
        self.fast_model = fast_model.strip() if isinstance(fast_model, str) and fast_model.strip() else None
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self._json_supported = not _is_capability_unsupported(self.base_url, self.model, "json")
        self._tools_supported = not _is_capability_unsupported(self.base_url, self.model, "tools")
        self._stream_supported = not _is_capability_unsupported(self.base_url, self.model, "stream")
        self._thinking_supported = not _is_capability_unsupported(self.base_url, self.model, "enable_thinking")
        self._client = _shared_openai_client(self._key, self.base_url, self.timeout_s, 1)

    def fast_variant(self) -> DashScopeLLM:
        fast = getattr(self, "fast_model", None)
        if not fast or fast == self.model:
            return self
        clone = DashScopeLLM.__new__(DashScopeLLM)
        clone._key = self._key
        clone.model = fast
        clone.fast_model = fast
        clone.base_url = self.base_url
        clone.timeout_s = self.timeout_s
        clone._json_supported = not _is_capability_unsupported(clone.base_url, clone.model, "json")
        clone._tools_supported = not _is_capability_unsupported(clone.base_url, clone.model, "tools")
        clone._stream_supported = not _is_capability_unsupported(clone.base_url, clone.model, "stream")
        clone._thinking_supported = not _is_capability_unsupported(clone.base_url, clone.model, "enable_thinking")
        clone._client = self._client
        return clone

    def __repr__(self) -> str:  # 不把 key 带进日志 / traceback
        return f"DashScopeLLM(model={self.model!r})"

    async def complete_stream(
        self,
        messages: list[dict[str, str]],
        *,
        on_text: Callable[[str], Awaitable[None]] | None = None,
        on_reasoning: Callable[[str], Awaitable[None]] | None = None,
        thinking: Literal["auto", "off"] = "auto",
    ) -> str:
        """Stream JSON/text completion with dual-track reasoning and visible text callbacks."""
        return await self.complete(
            messages,
            on_text=on_text,
            on_reasoning=on_reasoning,
            thinking=thinking,
        )

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        on_text: Callable[[str], Awaitable[None]] | None = None,
        on_reasoning: Callable[[str], Awaitable[None]] | None = None,
        thinking: Literal["auto", "off"] = "auto",
    ) -> str:
        options: dict[str, Any] = {"response_format": {"type": "json_object"}} if getattr(self, "_json_supported", True) else {}
        want_stream = (on_text is not None or on_reasoning is not None) and getattr(self, "_stream_supported", True)
        if want_stream:
            options["stream"] = True
        base_url = getattr(self, "base_url", "")
        if (
            thinking == "off"
            and getattr(self, "_thinking_supported", True)
            and not _is_capability_unsupported(base_url, self.model, "enable_thinking")
        ):
            options["extra_body"] = {"enable_thinking": False}
        try:
            while True:
                try:
                    response = await self._client.chat.completions.create(
                        model=self.model,
                        messages=messages,
                        temperature=0,
                        **options,
                        **({"extra_headers": {"Authorization": omit}} if not getattr(self, "_key", "") else {}),
                    )
                    break
                except APIStatusError as error:
                    if "response_format" in options and _option_unsupported(
                        error, "response_format", ("response_format", "json_object", "json mode", "json_mode")
                    ):
                        self._json_supported = False
                        _mark_capability_unsupported(base_url, self.model, "json")
                        del options["response_format"]
                        continue
                    if "extra_body" in options and _is_thinking_option_unsupported(error):
                        self._thinking_supported = False
                        _mark_capability_unsupported(base_url, self.model, "enable_thinking")
                        del options["extra_body"]
                        continue
                    if "stream" in options and _option_unsupported(error, "stream", ("streaming", "stream")):
                        self._stream_supported = False
                        _mark_capability_unsupported(base_url, self.model, "stream")
                        del options["stream"]
                        continue
                    raise
            if options.get("stream") and not hasattr(response, "choices"):
                splitter = StreamThoughtSplitter()
                visible_parts: list[str] = []
                size = 0
                finished = False

                async def _consume(stream_obj) -> None:
                    nonlocal size, finished
                    async for chunk in stream_obj:
                        choices = getattr(chunk, "choices", None)
                        if not choices:
                            continue
                        choice = choices[0]
                        delta = choice.delta
                        raw_content = getattr(delta, "content", None) or ""
                        raw_reasoning = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None) or ""
                        if raw_content or raw_reasoning:
                            size += len(raw_content) + len(raw_reasoning)
                            if size > _MAX_STREAM_CHARS:
                                raise LlmError("大模型回复超出长度限制")
                            r_chunk, c_chunk = splitter.feed(raw_content, raw_reasoning)
                            if r_chunk:
                                await _emit_chunk(on_reasoning, r_chunk)
                            if c_chunk:
                                visible_parts.append(c_chunk)
                                await _emit_chunk(on_text, redact_trace_text(c_chunk, max_len=16000))
                        if getattr(choice, "finish_reason", None) is not None:
                            finished = True

                if hasattr(response, "__aenter__"):
                    async with response as stream_obj:
                        await _consume(stream_obj)
                else:
                    await _consume(response)
                r_tail, c_tail = splitter.flush()
                if r_tail:
                    await _emit_chunk(on_reasoning, r_tail)
                if c_tail:
                    visible_parts.append(c_tail)
                    await _emit_chunk(on_text, redact_trace_text(c_tail, max_len=16000))
                if not finished:
                    raise LlmError("大模型流式回复中断")
                return "".join(visible_parts)

            msg = response.choices[0].message
            content = msg.content
            if content is not None and not isinstance(content, str):
                raise LlmError("大模型返回格式无法解析")
            if on_text is not None or on_reasoning is not None:
                raw_reasoning = getattr(msg, "reasoning_content", None) or getattr(msg, "reasoning", None) or ""
                splitter = StreamThoughtSplitter()
                r1, c1 = splitter.feed(content or "", raw_reasoning if isinstance(raw_reasoning, str) else "")
                r2, c2 = splitter.flush()
                reasoning_text = (r1 + r2).strip()
                visible_text = c1 + c2
                if reasoning_text:
                    await _emit_chunk(on_reasoning, reasoning_text)
                if visible_text:
                    await _emit_chunk(on_text, redact_trace_text(visible_text, max_len=16000))
                return visible_text
            return content or ""
        except LlmError:
            raise
        except APIStatusError as error:
            raise LlmError(f"大模型返回 {error.status_code}") from None
        except APIConnectionError as error:
            raise LlmError(f"调用大模型失败：{type(error).__name__}") from None
        except httpx.TimeoutException:
            raise LlmError("调用大模型失败：APITimeoutError") from None
        except httpx.TransportError:
            raise LlmError("调用大模型失败：APIConnectionError") from None
        except APIError:
            raise LlmError("大模型返回格式无法解析") from None
        except (AttributeError, IndexError, TypeError):
            raise LlmError("大模型返回格式无法解析") from None

    async def generate_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        on_text: Callable[[str], Awaitable[None]] | None = None,
        on_reasoning: Callable[[str], Awaitable[None]] | None = None,
        thinking: Literal["auto", "off"] = "auto",
        on_tool_delta: Callable[[str, str], Any] | None = None,
    ) -> ToolTurnResult:
        """Invoke OpenAI-compatible native function calling with optional streaming & dual-track reasoning."""
        if not getattr(self, "_tools_supported", True):
            raise ToolsUnsupported()
        options: dict[str, Any] = {"tools": tools, "tool_choice": "auto"} if tools else {}
        want_stream = (
            on_text is not None or on_reasoning is not None or on_tool_delta is not None
        ) and getattr(self, "_stream_supported", True)
        if want_stream:
            options["stream"] = True
        base_url = getattr(self, "base_url", "")
        if (
            thinking == "off"
            and getattr(self, "_thinking_supported", True)
            and not _is_capability_unsupported(base_url, self.model, "enable_thinking")
        ):
            options["extra_body"] = {"enable_thinking": False}
        try:
            while True:
                try:
                    response = await self._client.chat.completions.create(
                        model=self.model,
                        messages=messages,
                        temperature=0,
                        **options,
                        **({"extra_headers": {"Authorization": omit}} if not getattr(self, "_key", "") else {}),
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
                        _mark_capability_unsupported(base_url, self.model, "tools")
                        raise ToolsUnsupported() from None
                    if "extra_body" in options and _is_thinking_option_unsupported(error):
                        self._thinking_supported = False
                        _mark_capability_unsupported(base_url, self.model, "enable_thinking")
                        del options["extra_body"]
                        continue
                    if "stream" in options and _option_unsupported(error, "stream", ("streaming", "stream")):
                        self._stream_supported = False
                        _mark_capability_unsupported(base_url, self.model, "stream")
                        del options["stream"]
                        continue
                    raise

            if options.get("stream") and not hasattr(response, "choices"):
                splitter = StreamThoughtSplitter()
                content_parts: list[str] = []
                reasoning_parts: list[str] = []
                tool_acc: dict[int, dict[str, str]] = {}
                size = 0
                finished = False
                finish_reason = "stop"

                async def _consume_tools(stream_obj) -> None:
                    nonlocal size, finished, finish_reason
                    async for chunk in stream_obj:
                        choices = getattr(chunk, "choices", None)
                        if not choices:
                            continue
                        choice = choices[0]
                        delta = choice.delta
                        raw_content = getattr(delta, "content", None) or ""
                        raw_reasoning = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None) or ""
                        if raw_content or raw_reasoning:
                            size += len(raw_content) + len(raw_reasoning)
                            if size > _MAX_STREAM_CHARS:
                                raise LlmError("大模型回复超出长度限制")
                            r_chunk, c_chunk = splitter.feed(raw_content, raw_reasoning)
                            if r_chunk:
                                reasoning_parts.append(r_chunk)
                                await _emit_chunk(on_reasoning, r_chunk)
                            if c_chunk:
                                content_parts.append(c_chunk)
                                if not tool_acc:
                                    await _emit_chunk(on_text, redact_trace_text(c_chunk, max_len=16000))
                        tc_deltas = getattr(delta, "tool_calls", None) or []
                        if tc_deltas and not tool_acc:
                            r_pre, c_pre = splitter.flush()
                            if r_pre:
                                reasoning_parts.append(r_pre)
                                await _emit_chunk(on_reasoning, r_pre)
                            if c_pre:
                                content_parts.append(c_pre)
                                await _emit_chunk(on_text, redact_trace_text(c_pre, max_len=16000))
                        for tc in tc_deltas:
                            idx = getattr(tc, "index", None)
                            if idx is None:
                                idx = len(tool_acc)
                            slot = tool_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                            if getattr(tc, "id", None):
                                slot["id"] = str(tc.id)
                            fn = getattr(tc, "function", None)
                            if fn is not None:
                                if getattr(fn, "name", None):
                                    slot["name"] += str(fn.name)
                                if getattr(fn, "arguments", None):
                                    arg_piece = str(fn.arguments)
                                    size += len(arg_piece)
                                    if size > _MAX_STREAM_CHARS:
                                        raise LlmError("大模型回复超出长度限制")
                                    slot["arguments"] += arg_piece
                                    if on_tool_delta is not None and slot["name"].strip():
                                        res = on_tool_delta(slot["name"].strip(), slot["arguments"])
                                        if inspect.isawaitable(res):
                                            await res
                        fr = getattr(choice, "finish_reason", None)
                        if fr is not None:
                            finished = True
                            finish_reason = str(fr)

                if hasattr(response, "__aenter__"):
                    async with response as stream_obj:
                        await _consume_tools(stream_obj)
                else:
                    await _consume_tools(response)
                r_tail, c_tail = splitter.flush()
                if r_tail:
                    reasoning_parts.append(r_tail)
                    await _emit_chunk(on_reasoning, r_tail)
                if c_tail:
                    content_parts.append(c_tail)
                    if not tool_acc:
                        await _emit_chunk(on_text, redact_trace_text(c_tail, max_len=16000))
                if not finished:
                    raise LlmError("大模型流式回复中断")
                calls = tuple(
                    ToolCallItem(
                        id=slot["id"] or f"call_{idx}",
                        name=slot["name"].strip(),
                        arguments=slot["arguments"] or "{}",
                    )
                    for idx, slot in sorted(tool_acc.items())
                    if slot["name"].strip()
                )
                return _make_tool_turn_result(
                    tool_calls=calls,
                    content="".join(content_parts).strip(),
                    finish_reason=finish_reason,
                    reasoning="".join(reasoning_parts).strip(),
                )

            msg = response.choices[0].message
            raw_calls = getattr(msg, "tool_calls", None) or []
            calls = tuple(
                ToolCallItem(
                    id=str(getattr(tc, "id", None) or f"call_{idx}"),
                    name=str(getattr(getattr(tc, "function", None), "name", "") or "").strip(),
                    arguments=str(getattr(getattr(tc, "function", None), "arguments", None) or "{}"),
                )
                for idx, tc in enumerate(raw_calls)
                if getattr(getattr(tc, "function", None), "name", None)
            )
            content = msg.content
            if content is not None and not isinstance(content, str):
                raise LlmError("大模型返回格式无法解析")
            raw_reasoning = getattr(msg, "reasoning_content", None) or getattr(msg, "reasoning", None) or ""
            splitter = StreamThoughtSplitter()
            r1, c1 = splitter.feed(content or "", raw_reasoning if isinstance(raw_reasoning, str) else "")
            r2, c2 = splitter.flush()
            reasoning_text = (r1 + r2).strip()
            visible_content = strip_thinking_tags(c1 + c2).strip()
            if reasoning_text and on_reasoning is not None:
                await _emit_chunk(on_reasoning, reasoning_text)
            if visible_content and not calls and on_text is not None:
                await _emit_chunk(on_text, redact_trace_text(visible_content, max_len=16000))
            finish_reason = str(getattr(response.choices[0], "finish_reason", None) or "stop")
            return _make_tool_turn_result(
                tool_calls=calls,
                content=visible_content,
                finish_reason=finish_reason,
                reasoning=reasoning_text,
            )
        except (ToolsUnsupported, LlmError):
            raise
        except APIStatusError as error:
            raise LlmError(f"大模型返回 {error.status_code}") from None
        except APIConnectionError as error:
            raise LlmError(f"调用大模型失败：{type(error).__name__}") from None
        except httpx.TimeoutException:
            raise LlmError("调用大模型失败：APITimeoutError") from None
        except httpx.TransportError:
            raise LlmError("调用大模型失败：APIConnectionError") from None
        except APIError:
            raise LlmError("大模型返回格式无法解析") from None
        except (AttributeError, IndexError, TypeError):
            raise LlmError("大模型返回格式无法解析") from None


class FakeLLM:
    """测试用：固定返回文本（或抛 LlmError），记下收到的 messages。"""

    def __init__(self, reply: str | Exception, model: str = "fake-llm") -> None:
        self.reply = reply
        self.model = model
        self.calls: list[list[dict[str, str]]] = []

    async def complete(self, messages: list[dict[str, str]]) -> str:
        self.calls.append(messages)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def get_llm(runtime: ModelRuntime | None = None) -> LLMClient | None:
    runtime = runtime or environment_model("ontology")
    if not runtime.value.enabled or (
        runtime.value.auth_mode == "key" and not runtime.api_key.get_secret_value()
    ):
        return None
    return DashScopeLLM(
        runtime.api_key.get_secret_value(),
        runtime.value.model,
        runtime.value.base_url,
        runtime.value.timeout_sec,
        fast_model=runtime.value.fast_model,
    )


async def get_configured_llm(session) -> LLMClient | None:
    return get_llm(await load_model_runtime(session, "ontology"))


SYSTEM_PROMPT = """\
你是企业本体建模助手。给你一个业务库的表结构和已经按规则生成的本体草稿（对象类型、属性、关系），
请只为它们起更好的中文业务名称和一句话说明，
并给对象类型归一个业务分组（如 交易 / 客户 / 组织 / 商品 / 供应链 / 系统）。

规则：
- 只依据表名、列名、类型、注释和外键推断，不要编造不存在的业务含义；不确定就保留原名。
- 不得新增或删除对象、属性、关系；不得修改主键、类型、外键、基数。
- 名称不超过 12 个汉字；说明一句话。
- 只输出 JSON，格式：
{"objectTypes":[{"id":"<对象id>","name":"…","group":"…","desc":"…",
  "props":[{"api":"<属性api>","name":"…","group":"…","desc":"…"}]}],
 "linkTypes":[{"id":"<关系id>","name":"…","reverse":"…","desc":"…"}]}"""


def build_messages(proposal: dict[str, Any]) -> list[dict[str, str]]:
    compact = {
        "objectTypes": [
            {
                "id": o["id"],
                "table": o["table"],
                "name": o["name"],
                "comment": o["desc"],
                "props": [
                    {"api": p["api"], "type": p["type"], "pk": p.get("pk", False), "comment": p["desc"]}
                    for p in o["props"]
                ],
            }
            for o in proposal["objectTypes"]
        ],
        "linkTypes": [
            {"id": lk["id"], "from": lk["from"], "to": lk["to"], "card": lk["card"], "key": lk["key"]}
            for lk in proposal["linkTypes"]
        ],
    }
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(compact, ensure_ascii=False)},
    ]


def parse_reply(text: str) -> dict[str, Any]:
    if not isinstance(text, str):
        raise LlmError("大模型没有返回 JSON")
    cleaned = strip_thinking_tags(text).strip()
    if "{" not in cleaned or "}" not in cleaned:
        raise LlmError("大模型没有返回 JSON")
    decoder = json.JSONDecoder()
    pos = cleaned.find("{")
    saw_decode_error = False
    while pos != -1:
        try:
            data, _ = decoder.raw_decode(cleaned, pos)
            if isinstance(data, dict):
                return data
        except ValueError:
            saw_decode_error = True
        pos = cleaned.find("{", pos + 1)
    if saw_decode_error:
        raise LlmError("大模型返回的 JSON 无法解析")
    raise LlmError("大模型返回的 JSON 不是对象")


def _text(v: Any, limit: int) -> str | None:
    return v.strip()[:limit] if isinstance(v, str) and v.strip() else None


def merge(proposal: dict[str, Any], reply: dict[str, Any]) -> int:
    """把大模型给的名字 / 分组 / 说明合并进 proposal（就地修改），返回改动的字段数。只认已有 id。"""
    changed = 0
    objs = {o["id"]: o for o in proposal["objectTypes"]}
    for ro in reply.get("objectTypes") or []:
        if not isinstance(ro, dict) or ro.get("id") not in objs:
            continue
        o = objs[ro["id"]]
        for k, lim in (("name", 64), ("group", 32), ("desc", 500)):
            if (v := _text(ro.get(k), lim)) and v != o[k]:
                o[k], changed = v, changed + 1
        props = {p["api"]: p for p in o["props"]}
        for rp in ro.get("props") or []:
            if not isinstance(rp, dict) or rp.get("api") not in props:
                continue
            p = props[rp["api"]]
            for k, lim in (("name", 64), ("group", 32), ("desc", 500)):
                v = _text(rp.get(k), lim)
                if k == "desc" and v and p["desc"].startswith("外键 → ") and "外键" not in v:
                    v = f"{p['desc'].split('；')[0]}；{v}"  # 外键说明保留（前端按「外键 →」识别）
                if v and v != p[k]:
                    p[k], changed = v, changed + 1
    links = {lk["id"]: lk for lk in proposal["linkTypes"]}
    for rl in reply.get("linkTypes") or []:
        if not isinstance(rl, dict) or rl.get("id") not in links:
            continue
        lk = links[rl["id"]]
        for k, lim in (("name", 64), ("reverse", 64), ("desc", 500)):
            if (v := _text(rl.get(k), lim)) and v != lk[k]:
                lk[k], changed = v, changed + 1
    return changed
