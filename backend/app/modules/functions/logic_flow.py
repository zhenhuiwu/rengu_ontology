"""WP-FM3: Multi-Step AIP Logic Flow Runtime (Query -> Fetch External/KG -> Call Model/Function -> Use LLM -> Branch -> Output).

Executes bounded declarative multi-step flows (up to 16 steps) with full `AgentTrace v1` step tracking,
evidence tier tagging, and seamless `{{steps.<id>.data.*}}` context chaining across steps.
"""

from __future__ import annotations

import json
import time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.auth import CurrentUser
from app.common.ontology import require_ontology_id
from app.core.errors import AppError
from app.modules.models.adapters import extract_json_path, render_template
from app.modules.qa.trace_formatter import AgentTraceBuilder

MAX_LOGIC_FLOW_STEPS = 16


_OP_ALIASES = {
    "==": "eq",
    "=": "eq",
    "!=": "ne",
    "<>": "ne",
    ">": "gt",
    ">=": "gte",
    "<": "lt",
    "<=": "lte",
}


def _resolve_expr_or_template(raw: Any, ctx: dict[str, Any]) -> Any:
    if isinstance(raw, str):
        stripped = raw.strip()
        if "{{" in stripped:
            return render_template(raw, ctx)
        if stripped.startswith("$.") or stripped.startswith("steps.") or stripped.startswith("input."):
            return extract_json_path(ctx, stripped)
        return raw
    return render_template(raw, ctx)


def _eval_condition(cond: dict[str, Any], ctx: dict[str, Any]) -> bool:
    if not isinstance(cond, dict):
        return bool(cond)
    left = _resolve_expr_or_template(cond.get("left"), ctx)
    raw_op = str(cond.get("op") or "eq").strip().lower()
    op = _OP_ALIASES.get(raw_op, raw_op)
    right = _resolve_expr_or_template(cond.get("right"), ctx)
    if op == "is_null":
        return left is None
    if op == "not_null":
        return left is not None
    if op == "truthy":
        return bool(left)
    if op == "falsy":
        return not bool(left)
    if op == "eq":
        if left == right:
            return True
        if not isinstance(left, bool) and not isinstance(right, bool):
            try:
                return float(left) == float(right)
            except (TypeError, ValueError):
                pass
        return False
    if op == "ne":
        if left == right:
            return False
        if not isinstance(left, bool) and not isinstance(right, bool):
            try:
                return float(left) != float(right)
            except (TypeError, ValueError):
                pass
        return True
    if op == "in":
        return isinstance(right, (list, tuple, set, str)) and left in right
    if op == "not_in":
        return isinstance(right, (list, tuple, set, str)) and left not in right
    if op == "contains":
        return isinstance(left, (list, tuple, set, str)) and right in left
    try:
        lf, rf = float(left), float(right)
        if op == "gt":
            return lf > rf
        if op == "gte":
            return lf >= rf
        if op == "lt":
            return lf < rf
        if op == "lte":
            return lf <= rf
    except (TypeError, ValueError):
        return False
    return False


def _add_usage(acc: dict[str, int], usage: Any) -> None:
    if not isinstance(usage, dict) or not usage:
        return
    pt = int(usage.get("prompt_tokens") or usage.get("promptTokens") or usage.get("input_tokens") or 0)
    ct = int(usage.get("completion_tokens") or usage.get("completionTokens") or usage.get("output_tokens") or 0)
    tt = int(usage.get("total_tokens") or usage.get("totalTokens") or 0)
    if tt <= 0:
        tt = pt + ct
    acc["prompt_tokens"] += max(0, pt)
    acc["completion_tokens"] += max(0, ct)
    acc["total_tokens"] += max(0, tt)


_LLM_STEP_KINDS = frozenset({"use_llm", "llm_call", "llm_extract", "llm_classify"})


async def execute_logic_flow(
    session: AsyncSession,
    user: CurrentUser,
    flow_spec: dict[str, Any],
    inputs: dict[str, Any],
    *,
    override_model_key: str | None = None,
    default_model_key: str | None = None,
    call_stack: tuple[str, ...] = (),
    query_budget: list[int] | None = None,
) -> dict[str, Any]:
    """Run a multi-step AIP Logic Flow and return `{output, agentTrace, stepOutputs}`."""
    from app.modules.functions.ontology_sdk import OntologySdk
    from app.modules.models.router import invoke_registered_model

    steps = list(flow_spec.get("steps") or [])
    if not steps or len(steps) > MAX_LOGIC_FLOW_STEPS:
        raise AppError(f"Logic Flow 步骤数须在 1~{MAX_LOGIC_FLOW_STEPS} 之间", code="LOGIC_FLOW_INVALID", status_code=422)

    oid = require_ontology_id(session)
    sdk = OntologySdk(session, user, call_stack=call_stack, query_budget=query_budget)
    trace = AgentTraceBuilder(channel="qa")
    step_results: dict[str, Any] = {}
    ctx: dict[str, Any] = {"input": inputs, "steps": step_results}
    step_map = {str(s["id"]): idx for idx, s in enumerate(steps) if isinstance(s, dict) and s.get("id")}
    flow_default_mk = str(default_model_key or flow_spec.get("modelKey") or "").strip() or None
    explicit_llm_override = str(override_model_key).strip() if isinstance(override_model_key, str) and override_model_key.strip() else None

    pos = 0
    executed = 0
    final_output: Any = None
    has_explicit_return = False
    last_data_sid: str | None = None
    last_executed_sid: str | None = None
    total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    while 0 <= pos < len(steps) and executed < MAX_LOGIC_FLOW_STEPS:
        step = steps[pos]
        executed += 1
        sid = str(step.get("id") or f"step_{pos + 1}")
        last_executed_sid = sid
        kind = str(step.get("kind") or "").lower()
        title = str(step.get("name") or sid)
        started = time.monotonic()

        trace_step = trace.start_step(
            kind="thinking" if kind in _LLM_STEP_KINDS else "tool_call",
            title=title,
        )
        old_trace_id = trace_step["id"]
        trace_step_id = sid if not any(s.get("id") == sid for s in trace.steps[:-1]) else f"{sid}_{executed}"
        trace_step["id"] = trace_step_id
        trace._step_starts[trace_step_id] = trace._step_starts.pop(old_trace_id, started)
        try:
            if kind == "query_object":
                obj_type = str(render_template(step.get("objectType"), ctx) or "")
                obj_id = str(render_template(step.get("objectId"), ctx) or "")
                data = await sdk.get_object(obj_type, obj_id)
                step_results[sid] = {"data": data, "evidenceTier": "ontology_verified"}
                last_data_sid = sid
                trace.finish_step(trace_step["id"], status="ok", summary=f"读取对象 {obj_type}({obj_id})")

            elif kind == "query_objects":
                obj_type = str(render_template(step.get("objectType"), ctx) or "")
                filters = render_template(step.get("filters") or {}, ctx)
                limit = int(step.get("limit") or 20)
                rows = await sdk.query_objects(obj_type, filters=filters, limit=limit)
                step_results[sid] = {"data": rows, "count": len(rows), "evidenceTier": "ontology_verified"}
                last_data_sid = sid
                trace.finish_step(trace_step["id"], status="ok", summary=f"查询 {obj_type} 命中 {len(rows)} 条", observation={"rowCount": len(rows)})

            elif kind == "query_metric":
                from app.modules.static.metric_trial import evaluate_metric

                metric_code = str(
                    render_template(
                        step.get("metricCode") or step.get("metricId") or step.get("metric") or "",
                        ctx,
                    )
                    or ""
                ).strip()
                if not metric_code:
                    raise AppError("query_metric 步骤缺少指标编码 metricCode", code="LOGIC_FLOW_STEP_INVALID", status_code=422)
                raw_days = render_template(step.get("days"), ctx) if step.get("days") is not None else None
                days_val = int(raw_days) if raw_days is not None and str(raw_days).strip() != "" else 30
                if "snapshot" in step:
                    snapshot_flag = bool(render_template(step.get("snapshot"), ctx))
                else:
                    snapshot_flag = raw_days is None and not step.get("period")
                period_val = str(render_template(step.get("period") or "day", ctx) or "day")
                raw_group_by = render_template(step.get("groupBy") or step.get("group_by") or [], ctx)
                group_by = [str(g) for g in raw_group_by] if isinstance(raw_group_by, list) else []
                raw_filters = render_template(step.get("filters") or {}, ctx)
                filters = raw_filters if isinstance(raw_filters, dict) else {}
                metric_version = render_template(step.get("metricVersion") or step.get("version"), ctx)
                metric_res = await evaluate_metric(
                    session,
                    user,
                    metric_code,
                    days=days_val,
                    period=period_val,
                    snapshot=snapshot_flag,
                    metric_version=str(metric_version) if metric_version else None,
                    group_by=group_by or None,
                    filters=filters or None,
                )
                rows = metric_res.get("rows") or []
                step_results[sid] = {
                    "data": metric_res,
                    "rows": rows,
                    "count": len(rows),
                    "evidenceTier": "ontology_verified",
                }
                last_data_sid = sid
                trace.finish_step(
                    trace_step["id"],
                    status="ok",
                    summary=f"指标计算 {metric_code} 返回 {len(rows)} 行",
                    observation={"rowCount": len(rows), "metricCode": metric_code},
                )

            elif kind == "semantic_search":
                from app.modules.qa.embedding_store import search_namespace_vectors

                ns = str(render_template(step.get("namespace") or step.get("objectType") or "objects", ctx))
                query_text = str(render_template(step.get("query") or "", ctx))
                embed_key = str(step.get("embeddingModelKey") or "slot:embedding")
                emb_res = await invoke_registered_model(session, oid, embed_key, {"texts": [query_text]})
                vecs = (emb_res.get("output") or {}).get("embeddings") or []
                resolved_embed_key = str(emb_res.get("modelKey") or embed_key)
                hits = await search_namespace_vectors(
                    session, oid, ns, resolved_embed_key, vecs[0] if vecs else [], top_k=int(step.get("topK") or 5)
                )
                step_results[sid] = {"data": hits, "count": len(hits), "modelKey": resolved_embed_key, "evidenceTier": "ontology_semantic"}
                last_data_sid = sid
                trace.finish_step(trace_step["id"], status="ok", summary=f"语义检索命中 {len(hits)} 条")

            elif kind == "fetch_connector":
                from app.modules.integration.protocol_transports import execute_connector_operation

                sys_code = str(render_template(step.get("systemCode") or "", ctx))
                op_code = str(render_template(step.get("operationCode") or "", ctx))
                op_inputs = render_template(step.get("inputs") or {}, ctx)
                res = await execute_connector_operation(
                    session,
                    user,
                    sys_code,
                    op_code,
                    op_inputs if isinstance(op_inputs, dict) else {},
                    caller_kind="logic_flow",
                    allowed_purposes=("fetch", "probe"),
                )
                step_results[sid] = {
                    "data": res.get("data"),
                    "ok": res.get("ok", True),
                    "degraded": res.get("degraded", False),
                    "evidenceTier": res.get("evidenceTier", "external_live"),
                }
                last_data_sid = sid
                trace.finish_step(
                    trace_step["id"],
                    status="warning" if res.get("degraded") else "ok",
                    summary=f"外部取数 {sys_code}.{op_code}" + ("（已降级）" if res.get("degraded") else ""),
                )

            elif kind == "call_model":
                # Specialized ML model step: per-step modelKey wins over flow default; NEVER hijacked by LLM override_model_key.
                step_mk = str(render_template(step.get("modelKey") or "", ctx) or "").strip()
                mk = step_mk or flow_default_mk or ""
                payload = render_template(step.get("payload") or {}, ctx)
                res = await invoke_registered_model(session, oid, mk, payload if isinstance(payload, dict) else {"input": payload})
                _add_usage(total_usage, res.get("usage"))
                step_results[sid] = {"data": res.get("output"), "latencyMs": res.get("latencyMs"), "evidenceTier": "model_inference"}
                last_data_sid = sid
                trace.finish_step(trace_step["id"], status="ok", summary=f"模型 {mk} 推理完成（{res.get('latencyMs', 0)}ms）")

            elif kind == "call_function":
                fn_code = str(render_template(step.get("functionCode") or "", ctx))
                fn_inputs = render_template(step.get("inputs") or {}, ctx)
                out = await sdk.call_function(fn_code, fn_inputs if isinstance(fn_inputs, dict) else {})
                step_results[sid] = {"data": out, "evidenceTier": "function_computed"}
                last_data_sid = sid
                trace.finish_step(trace_step["id"], status="ok", summary=f"调用函数 {fn_code} 完成")

            elif kind in _LLM_STEP_KINDS:
                # Precedence: explicit runtime/eval override -> per-step modelKey -> flow default -> slot:qa
                step_mk = str(render_template(step.get("modelKey") or "", ctx) or "").strip()
                mk = explicit_llm_override or step_mk or flow_default_mk or "slot:qa"
                prompt_text = str(render_template(step.get("prompt") or "", ctx))
                sys_prompt = str(render_template(step.get("systemPrompt") or "你是企业本体逻辑编排助手，请严格依据给定事实输出清晰、准确的结论。", ctx))
                json_mode = bool(step.get("jsonMode")) or kind in ("llm_extract", "llm_classify")
                res = await invoke_registered_model(
                    session,
                    oid,
                    mk,
                    {"systemPrompt": sys_prompt, "prompt": prompt_text, "jsonMode": json_mode, "temperature": float(step.get("temperature", 0.1))},
                )
                _add_usage(total_usage, res.get("usage"))
                raw_out = res.get("output")
                parsed_out = raw_out
                if json_mode and isinstance(raw_out, str):
                    try:
                        parsed_out = json.loads(raw_out)
                    except ValueError:
                        pass
                step_results[sid] = {"data": parsed_out, "reasoning": res.get("reasoning", ""), "evidenceTier": "llm_synthesized"}
                last_data_sid = sid
                trace.finish_step(trace_step["id"], status="ok", reasoning=res.get("reasoning", ""), summary=f"LLM ({mk}) 推理完成")

            elif kind == "branch":
                cond = step.get("condition")
                if not isinstance(cond, dict):
                    cond = {"left": step.get("left"), "op": step.get("op", "eq"), "right": step.get("right")}
                matched = _eval_condition(cond, ctx)
                step_results[sid] = {"data": matched}
                target_id = step.get("thenStep") if matched else step.get("elseStep")
                trace.finish_step(trace_step["id"], status="ok", summary=f"条件判断为 {'真' if matched else '假'}")
                if target_id == "__end__":
                    break
                if target_id and str(target_id) in step_map:
                    pos = step_map[str(target_id)]
                    continue

            elif kind == "return":
                raw_out_spec = step.get("output")
                if raw_out_spec is None and "expression" in step:
                    raw_out_spec = step.get("expression")
                if raw_out_spec is None and "value" in step:
                    raw_out_spec = step.get("value")
                if isinstance(raw_out_spec, str):
                    trimmed = raw_out_spec.strip()
                    if "{{" in trimmed:
                        final_output = render_template(raw_out_spec, ctx)
                    elif trimmed.startswith("$.") or trimmed.startswith(("steps.", "input.")):
                        final_output = extract_json_path(ctx, trimmed)
                    else:
                        try:
                            parsed_tpl = json.loads(trimmed)
                            final_output = render_template(parsed_tpl, ctx)
                        except ValueError:
                            final_output = render_template(raw_out_spec, ctx)
                else:
                    final_output = render_template(raw_out_spec, ctx)
                has_explicit_return = True
                last_data_sid = sid
                step_results[sid] = {"data": final_output}
                trace.finish_step(trace_step["id"], status="ok", summary="组装最终结构化输出")
                break

            else:
                raise AppError(f"不支持的 Logic Flow 步骤类型：{kind}", code="LOGIC_FLOW_STEP_INVALID", status_code=422)

        except Exception as err:
            trace.finish_step(trace_step["id"], status="error", summary=str(err)[:240], observation={"error": str(err)[:240]})
            if step.get("onFailure") == "continue":
                step_results[sid] = {"data": None, "ok": False, "degraded": True, "error": str(err)[:240]}
                if kind != "branch":
                    last_data_sid = sid
            else:
                raise

        next_id = step.get("nextStep")
        if next_id == "__end__":
            break
        if next_id and str(next_id) in step_map:
            pos = step_map[str(next_id)]
        else:
            pos += 1

    if not has_explicit_return:
        chosen_sid = last_data_sid or last_executed_sid
        if chosen_sid is not None:
            final_output = (step_results.get(chosen_sid) or {}).get("data")

    if total_usage["total_tokens"] > 0 and session is not None and isinstance(getattr(session, "info", None), dict):
        session.info["last_llm_usage"] = dict(total_usage)

    return {
        "output": final_output,
        "stepOutputs": step_results,
        "agentTrace": trace.build(status="completed"),
        "usage": total_usage,
    }
