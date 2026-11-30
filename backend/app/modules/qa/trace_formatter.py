"""Unified AgentTrace v1 builder, dual-track StreamThoughtSplitter, Chinese parameter translator, and secret redactor.

Shared by Smart Assistant (Discovery QA & Goal Agent) and Build Assistant so every reasoning turn
produces structured, human-readable, RLS/redaction-safe trace steps without ever losing real model thoughts.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

# Redact bearer tokens, API keys, passwords, and encrypted blobs before persisting or streaming any trace text.
_SECRET_RE = re.compile(
    r"(?i)(?:rg_(?:live|test)_[A-Za-z0-9_-]{8,}|sk-[A-Za-z0-9_-]{12,}|fernet\$[A-Za-z0-9_=-]{16,}"
    r"|bearer\s+[A-Za-z0-9._-]{12,}|(?:password|api[_-]?key|secret|token)\s*[:=]\s*['\"]?[^\s,'\"}{]{6,})"
)

_TOOL_LABELS: dict[str, str] = {
    "query_objects": "查询对象记录",
    "aggregate_objects": "分组统计聚合",
    "query_object_set": "对象集跨关系查询",
    "query_object_timeline": "查询双时态账本",
    "query_relation": "沿关系导航关联对象",
    "query_metric": "计算业务指标",
    "invoke_function": "调用本体计算函数",
    "submit_function": "提交异步计算任务",
    "query_interface": "跨对象接口检索",
    "evaluate_condition": "核验业务条件",
    "read_condition_facts": "读取持续业务事实",
    "inspect_readiness": "诊断工程就绪状态",
    "inspect_action": "检查动作可行性与预计效果",
    "execute_action": "执行业务动作",
    "start_automation": "启动自动化流程",
    "query_timeseries": "查询时序监测数据",
    "fetch_connector": "获取外部实时信息",
    "list_goal_triggers": "查看持续监测触发器",
    "list_trigger_receipts": "查看触发器执行回执",
    "save_goal_trigger": "配置持续监测触发器",
    "retire_goal_trigger": "停用并归档持续触发器",
    "query_knowledge_graph": "检索外部知识图谱",
    # Build assistant tools
    "search": "检索已有本体定义",
    "read": "读取定义详情",
    "inspect": "诊断对象工程绑定",
    "source_search": "检索外部数据源表",
    "source_read": "读取来源表结构",
    "history_search": "检索历史构建对话",
    "history_read": "读取历史对话消息",
    "history_plan": "读取历史构建计划",
    "propose_plan": "起草构建方案",
}

_PARAM_LABELS: dict[str, str] = {
    "objectType": "对象类型",
    "objectId": "对象编号",
    "objectIds": "对象编号列表",
    "filters": "筛选条件",
    "sourceFilters": "起点筛选",
    "groupBy": "分组维度",
    "aggregates": "聚合度量",
    "fields": "读取字段",
    "sort": "排序",
    "kw": "关键词",
    "q": "搜索词",
    "page": "页码",
    "size": "条数",
    "limit": "上限",
    "id": "目标编号",
    "version": "版本",
    "direction": "方向",
    "asOf": "历史时点",
    "input": "输入参数",
    "datasourceId": "数据源",
    "table": "来源表",
    "schema": "Schema",
    "kind": "资源类别",
}


def redact_trace_text(text: str | None, *, max_len: int = 4000) -> str:
    if not text:
        return ""
    cleaned = _SECRET_RE.sub("[已脱敏凭据]", str(text))
    if len(cleaned) > max_len:
        return cleaned[: max_len - 1] + "…"
    return cleaned


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class StreamThoughtSplitter:
    """Streaming state machine that splits inline `<think>...</think>` blocks from regular content across arbitrary chunk boundaries, with rolling secret holdback."""

    _OPEN = "<think>"
    _CLOSE = "</think>"
    _SECRET_HOLDBACK = 36

    def __init__(self) -> None:
        self._in_think = False
        self._buf = ""
        self._r_tail = ""
        self._c_tail = ""

    def _emit_safe(self, buf_attr: str, text: str, *, flush: bool = False) -> str:
        combined = getattr(self, buf_attr) + text
        if not combined:
            setattr(self, buf_attr, "")
            return ""
        redacted = redact_trace_text(combined, max_len=32000)
        if flush:
            setattr(self, buf_attr, "")
            return redacted
        if len(redacted) <= self._SECRET_HOLDBACK:
            setattr(self, buf_attr, redacted)
            return ""
        cut = len(redacted) - self._SECRET_HOLDBACK
        # Never slice in the middle of a potential token/secret word
        while cut > 0 and (redacted[cut - 1].isalnum() or redacted[cut - 1] in "_-:=.$"):
            cut -= 1
        if cut <= 0:
            # Cap holdback so huge unbroken strings still stream incrementally
            if len(redacted) > 256:
                cut = len(redacted) - self._SECRET_HOLDBACK
            else:
                setattr(self, buf_attr, redacted)
                return ""
        setattr(self, buf_attr, redacted[cut:])
        return redacted[:cut]

    def feed(self, content_delta: str | None = None, reasoning_delta: str | None = None) -> tuple[str, str]:
        """Return `(reasoning_chunk, visible_content_chunk)` with cross-chunk secrets redacted."""
        r_out: list[str] = []
        c_out: list[str] = []
        if reasoning_delta:
            r_out.append(reasoning_delta)
        if content_delta:
            self._buf += content_delta
            while self._buf:
                if self._in_think:
                    idx = self._buf.find(self._CLOSE)
                    if idx != -1:
                        if idx > 0:
                            r_out.append(self._buf[:idx])
                        self._buf = self._buf[idx + len(self._CLOSE) :]
                        self._in_think = False
                        continue
                    # Hold back potential partial `</think>` suffix
                    safe = len(self._buf) - (len(self._CLOSE) - 1)
                    if safe > 0:
                        r_out.append(self._buf[:safe])
                        self._buf = self._buf[safe:]
                    break
                else:
                    idx = self._buf.find(self._OPEN)
                    if idx != -1:
                        if idx > 0:
                            c_out.append(self._buf[:idx])
                        self._buf = self._buf[idx + len(self._OPEN) :]
                        self._in_think = True
                        continue
                    safe = len(self._buf) - (len(self._OPEN) - 1)
                    if safe > 0:
                        c_out.append(self._buf[:safe])
                        self._buf = self._buf[safe:]
                    break
        r_chunk = self._emit_safe("_r_tail", "".join(r_out), flush=False)
        c_chunk = self._emit_safe("_c_tail", "".join(c_out), flush=False)
        return r_chunk, c_chunk

    def flush(self) -> tuple[str, str]:
        """Flush remaining buffered tail at end of stream."""
        tail = self._buf
        self._buf = ""
        r_extra = tail if self._in_think else ""
        c_extra = "" if self._in_think else tail
        return (
            self._emit_safe("_r_tail", r_extra, flush=True),
            self._emit_safe("_c_tail", c_extra, flush=True),
        )


def translate_tool_inputs(
    tool_name: str,
    arguments: dict[str, Any] | None,
    *,
    object_names: dict[str, str] | None = None,
    prop_names: dict[str, dict[str, str]] | None = None,
    metric_names: dict[str, str] | None = None,
    relation_names: dict[str, str] | None = None,
    function_names: dict[str, str] | None = None,
) -> list[dict[str, str]]:
    """Translate raw tool arguments into human-readable Chinese label/value pairs."""
    if not isinstance(arguments, dict) or not arguments:
        return []
    obj_map = object_names or {}
    prop_map = prop_names or {}
    obj_type = str(arguments.get("objectType") or "")
    current_props = prop_map.get(obj_type, {})
    pairs: list[dict[str, str]] = []

    for key, val in arguments.items():
        if val is None or val == "" or val == [] or val == {}:
            continue
        label = _PARAM_LABELS.get(key, key)
        if key == "objectType":
            shown = obj_map.get(str(val), str(val))
        elif key == "id":
            if tool_name == "query_metric" and metric_names:
                shown = metric_names.get(str(val), str(val))
            elif tool_name == "query_relation" and relation_names:
                shown = relation_names.get(str(val), str(val))
            elif tool_name in ("invoke_function", "submit_function") and function_names:
                shown = function_names.get(str(val), str(val))
            else:
                shown = str(val)
        elif key in ("filters", "sourceFilters") and isinstance(val, dict):
            parts = []
            for fk, fv in list(val.items())[:8]:
                flabel = current_props.get(str(fk), str(fk))
                parts.append(f"{flabel}={fv}")
            shown = "，".join(parts)
        elif key in ("groupBy", "fields") and isinstance(val, list):
            shown = "、".join(current_props.get(str(x), str(x)) for x in val[:8])
        elif key == "direction":
            shown = {"forward": "正向", "reverse": "反向", "both": "双向"}.get(str(val), str(val))
        elif isinstance(val, (dict, list)):
            shown = redact_trace_text(str(val), max_len=160)
        else:
            shown = redact_trace_text(str(val), max_len=160)
        pairs.append({"label": label, "value": shown})
    return pairs[:12]


@dataclass
class AgentTraceBuilder:
    """Mutable builder accumulating structured AgentTrace v1 steps during a single assistant turn."""

    displayed_step_limit = 24
    channel: str  # "qa" | "goal" | "build"
    started_mono: float = field(default_factory=time.monotonic)
    steps: list[dict[str, Any]] = field(default_factory=list)
    _step_starts: dict[str, float] = field(default_factory=dict)
    started_at: str = field(default_factory=_iso_now)

    def start_step(
        self,
        *,
        kind: str,
        title: str,
        reasoning: str = "",
        tool: dict[str, Any] | None = None,
        steerable: dict[str, Any] | None = None,
        model_call: bool = False,
    ) -> dict[str, Any]:
        idx = len(self.steps) + 1
        step_id = f"step-{idx}"
        step: dict[str, Any] = {
            "id": step_id,
            "index": idx,
            "kind": kind,
            "title": redact_trace_text(title, max_len=160),
            "status": "running",
            "startedAt": _iso_now(),
            "traceStartedAt": self.started_at,
        }
        if model_call:
            step["modelCall"] = True
        if reasoning:
            step["reasoning"] = redact_trace_text(reasoning, max_len=2400)
        if tool:
            step["tool"] = tool
        if steerable:
            step["steerable"] = steerable
        self.steps.append(step)
        self._step_starts[step_id] = time.monotonic()
        return step

    async def measure_model(self, step, request):
        started = time.monotonic()
        try:
            return await request
        finally:
            step["modelDurationMs"] = round((time.monotonic() - started) * 1000)

    def finish_step(
        self,
        step_id: str,
        *,
        status: str = "ok",
        summary: str = "",
        reasoning: str | None = None,
        observation: dict[str, Any] | None = None,
        steerable: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        step = next((s for s in self.steps if s["id"] == step_id), None)
        if step is None:
            return None
        started = self._step_starts.get(step_id, self.started_mono)
        step["status"] = status
        step["durationMs"] = max(0, int((time.monotonic() - started) * 1000))
        if summary:
            step["summary"] = redact_trace_text(summary, max_len=400)
        if reasoning is not None and reasoning.strip():
            step["reasoning"] = redact_trace_text(reasoning, max_len=2400)
        if observation:
            clean_obs: dict[str, Any] = {}
            if "rowCount" in observation and observation["rowCount"] is not None:
                clean_obs["rowCount"] = int(observation["rowCount"])
            if observation.get("matchedItems"):
                clean_obs["matchedItems"] = [redact_trace_text(str(x), max_len=120) for x in observation["matchedItems"][:12]]
            if observation.get("warnings"):
                clean_obs["warnings"] = [redact_trace_text(str(x), max_len=240) for x in observation["warnings"][:6]]
            if observation.get("error"):
                clean_obs["error"] = redact_trace_text(str(observation["error"]), max_len=300)
            if observation.get("samplePreview"):
                clean_obs["samplePreview"] = observation["samplePreview"][:3]
            if clean_obs:
                step["observation"] = clean_obs
        if steerable:
            step["steerable"] = steerable
        return step

    def add_completed_step(
        self,
        *,
        kind: str,
        title: str,
        status: str = "ok",
        summary: str = "",
        reasoning: str = "",
        duration_ms: int = 0,
        tool: dict[str, Any] | None = None,
        observation: dict[str, Any] | None = None,
        steerable: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        step = self.start_step(kind=kind, title=title, reasoning=reasoning, tool=tool, steerable=steerable)
        self.finish_step(step["id"], status=status, summary=summary, observation=observation)
        step["durationMs"] = max(0, int(duration_ms))
        return step

    def tool_display_name(self, tool_name: str) -> str:
        return _TOOL_LABELS.get(tool_name, tool_name)

    def build(self, *, status: str = "completed") -> dict[str, Any]:
        total_ms = max(0, int((time.monotonic() - self.started_mono) * 1000))
        tool_count = sum(1 for s in self.steps if s["kind"] == "tool_call")
        repaired_count = sum(1 for s in self.steps if s["kind"] == "reflection" or s["status"] == "repaired")
        secs = f"{total_ms / 1000:.1f}s" if total_ms >= 100 else f"{total_ms}ms"
        parts = [f"处理用时 {secs}", f"{len(self.steps)} 步"]
        model_times = [s["modelDurationMs"] for s in self.steps if "modelDurationMs" in s]
        if tool_count:
            parts.append(f"查证 {tool_count} 项")
        if repaired_count:
            parts.append(f"自动修正 {repaired_count} 次")
        return {
            "schemaVersion": 1,
            "channel": self.channel,
            "status": status,
            "totalDurationMs": total_ms,
            **({"modelDurationMs": sum(model_times)} if model_times else {}),
            "summary": " · ".join(parts),
            "stepCount": len(self.steps),
            "steps": self.steps[-self.displayed_step_limit:],
        }


def build_correction_prompt_block(correction: dict[str, Any] | None) -> str:
    """Build a crisp, bounded prompt directive when a user clicks 'Steer This Step' (纠正这一步)."""
    if not isinstance(correction, dict) or not correction:
        return ""
    step_id = redact_trace_text(str(correction.get("stepId") or ""), max_len=40)
    step_title = redact_trace_text(str(correction.get("stepTitle") or ""), max_len=120)
    step_summary = redact_trace_text(str(correction.get("stepSummary") or ""), max_len=300)
    orig_inputs = redact_trace_text(str(correction.get("originalInputs") or ""), max_len=600)
    parts = ["[用户针对上轮具体步骤的精准纠偏指令]"]
    if step_id or step_title:
        parts.append(f"- 锚定步骤：{step_id} {step_title}".strip())
    if step_summary:
        parts.append(f"- 原步骤执行摘要：{step_summary}")
    if orig_inputs:
        parts.append(f"- 原步骤输入参数：{orig_inputs}")
    parts.append("- 要求：优先按用户最新指示修正该锚定步骤的筛选口径/目标对象/来源表/规则，保留其余正确部分并重新验证。")
    return "\n".join(parts)
