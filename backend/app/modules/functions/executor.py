"""One async execution kernel; legacy local call sites retain their annotation policy."""

import asyncio
import json
import re
import time
from copy import deepcopy
from typing import Any

from app.core.errors import AppError
from app.modules.functions import remote, runtime
from app.modules.functions.remote_schema import signature as remote_signature

SENSITIVE_KEY_RE = re.compile(
    r"(?:^|[_-])(?:pass(?:word|wd)?|pwd|secret|token|credential(?:s)?|authorization|cookie(?:s)?|ssn|cvv|pin)(?:$|[_-])"
    r"|(?:api|access|secret|private|signing|encrypt(?:ion)?)[_-]?key"
    r"|(?:session|auth)[_-]?(?:id|token|key|header)"
    r"|(?:id|bank|credit)[_-]?(?:card|account|no|number)"
    r"|(?:password|passwd|secret|token|apikey|accesskey|privatekey|credential|authorization)",
    re.I,
)
SECRET_VALUE_RE = re.compile(r"rg_(?:live|test)_[\w-]+|Bearer\s+\S+|sk-[\w-]{8,}", re.I)


def redact_sensitive_context(value: Any, *, depth: int = 0) -> Any:
    """Recursively redact sensitive/secret keys and token values before external LLM egress."""
    if depth > 16:
        return value
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for key, item in value.items():
            if isinstance(key, str) and SENSITIVE_KEY_RE.search(key):
                out[key] = "[REDACTED]"
            else:
                out[key] = redact_sensitive_context(item, depth=depth + 1)
        return out
    if isinstance(value, list):
        return [redact_sensitive_context(item, depth=depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_sensitive_context(item, depth=depth + 1) for item in value)
    if isinstance(value, str):
        return SECRET_VALUE_RE.sub("[REDACTED]", value)
    return value


def _sanitize_llm_context_bindings(llm_spec: dict[str, Any]) -> dict[str, Any]:
    """Strip sensitive/secret property bindings from llm contextBindings before external LLM calls."""
    if not isinstance(llm_spec, dict):
        return llm_spec
    bindings = llm_spec.get("contextBindings")
    if not isinstance(bindings, list) or not bindings:
        return llm_spec
    cleaned = deepcopy(llm_spec)
    for binding in cleaned["contextBindings"]:
        if not isinstance(binding, dict):
            continue
        props = binding.get("properties")
        if isinstance(props, list):
            safe_props = [p for p in props if not (isinstance(p, str) and SENSITIVE_KEY_RE.search(p))]
            if safe_props:
                binding["properties"] = safe_props
            else:
                binding.pop("properties", None)
    return cleaned


def _resolve_runtime_mode(snapshot: dict[str, Any]) -> str:
    mode = snapshot.get("runtimeMode")
    if not mode and isinstance(snapshot.get("config"), dict):
        mode = snapshot["config"].get("runtimeMode")
    return str(mode or "local")


def _extract_logic_flow_spec(snapshot: dict[str, Any]) -> dict[str, Any]:
    cfg = snapshot.get("config") if isinstance(snapshot.get("config"), dict) else {}
    flow = snapshot.get("logicFlow") or cfg.get("logicFlow")
    if isinstance(flow, dict) and isinstance(flow.get("steps"), list):
        return dict(flow)
    steps = snapshot.get("logicSteps") or cfg.get("logicSteps") or cfg.get("steps")
    if isinstance(steps, list):
        spec: dict[str, Any] = {"steps": steps}
        mk = snapshot.get("modelKey") or cfg.get("modelKey")
        if mk:
            spec["modelKey"] = mk
        return spec
    raw_code = snapshot.get("code")
    if isinstance(raw_code, str) and raw_code.strip():
        try:
            parsed = json.loads(raw_code)
            if isinstance(parsed, dict) and isinstance(parsed.get("steps"), list):
                return parsed
        except ValueError:
            pass
    return {"steps": []}


def _logic_flow_has_external(flow_spec: dict[str, Any]) -> bool:
    return any(
        isinstance(step, dict)
        and str(step.get("kind") or "").lower()
        in ("use_llm", "llm_call", "llm_extract", "llm_classify", "call_model", "fetch_connector", "semantic_search")
        for step in (flow_spec.get("steps") or [])
    )


def definition_signature(snapshot):
    mode = _resolve_runtime_mode(snapshot)
    if mode in ("remote_http", "remote_job"):
        return remote_signature(snapshot["remote"])
    if mode == "llm":
        from app.modules.functions import llm_runtime

        return llm_runtime.signature(snapshot["llm"])
    if mode == "logic_flow":
        flow_spec = _extract_logic_flow_spec(snapshot)
        if isinstance(flow_spec.get("inputSchema"), dict) and isinstance(flow_spec.get("outputSchema"), dict):
            return remote_signature(flow_spec)
        return [], {"name": "result", "type": "Any", "desc": ""}
    return runtime.signature(snapshot["code"], snapshot["name"])


async def authorize(session, user, code):
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity
    await enforce(session, user, [identity("function", code)], "invoke", unmasked=True)


class InvocationBudget:
    def __init__(self, *, remote_calls=False):
        settings = remote.RemoteSettings() if remote_calls else None
        self.limit = settings.function_rule_max_calls if settings else 40_004
        self.seconds = settings.function_rule_timeout_s if settings else 2
        self.used, self.deadline = 0, None

    def require_capacity(self, count):
        if count > self.limit:
            raise AppError("规则函数调用超过整轮预算，请缩小试跑范围",
                           code="FUNCTION_RULE_LIMIT", status_code=422)

    async def run(self, call):
        self.require_capacity(self.used + 1)
        if self.deadline is None:
            self.deadline = time.monotonic() + self.seconds
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise AppError("规则函数整轮时间预算已用尽", code="FUNCTION_RULE_LIMIT", status_code=422)
        self.used += 1
        try:
            async with asyncio.timeout(remaining):
                return await call()
        except TimeoutError:
            raise AppError("规则函数整轮时间预算已用尽",
                           code="FUNCTION_RULE_LIMIT", status_code=422) from None


async def invoke_snapshot(snapshot, inputs, *, ontology_id, code, version, strict_local=False,
                          session=None, user=None, origin=None, call_stack=(), query_budget=None,
                          model_key=None, dry_run_edits=False, proposed_edits_out=None):
    mode = _resolve_runtime_mode(snapshot)
    if mode == "remote_job":
        raise AppError("异步函数须提交持久任务并查询原任务结果", code="FUNCTION_ASYNC_REQUIRED", status_code=409)
    from app.modules.functions import invocations
    if session is None:
        from app.modules.governance.query_guard import request_session
        context = request_session.get()
        session = context["session"] if context and context["active"] else None
    user = user or (session.info.get("governance_user") if session is not None else None)
    if session is not None:
        session.info.pop("last_function_invocation", None)
        session.info.pop("last_function_proposed_edits", None)
        if reserve := session.info.get("task_reserve_tool"):
            await reserve()
    origin = origin or (session.info.get("function_origin") if session is not None else None)
    batch = session.info.get("function_batch") if session is not None else None
    if session is not None and user is not None:
        await authorize(session, user, code)
    if session is not None and session.info.get("scenario_capture") is not None:
        if mode != "local":
            raise AppError("此函数需要已取得的外部结果证据，沙盘不发起外部调用", code="SCENARIO_FUNCTION_EVIDENCE_REQUIRED", status_code=409)
        return await _invoke_snapshot(snapshot, inputs, ontology_id=ontology_id, code=code, version=version,
                                      strict_local=strict_local, session=session, user=user, call_stack=call_stack,
                                      query_budget=query_budget, model_key=model_key, dry_run_edits=dry_run_edits,
                                      proposed_edits_out=proposed_edits_out)
    if batch:
        receipt = await batch.begin(ontology_id=ontology_id, code=code, version=version,
                                    mode=mode, inputs=inputs, origin=origin)
        invocation_id = receipt["id"]
    else:
        invocation_id = await invocations.begin(session, user, ontology_id=ontology_id, code=code,
                                                version=version, mode=mode, inputs=inputs, origin=origin)
    started = time.perf_counter()
    from contextlib import nullcontext
    from app.common import source_read

    capture_ctx = source_read.capture(session) if session is not None else nullcontext()
    captured_sources = None
    try:
        with capture_ctx:
            if mode == "remote_http":
                from app.core.errors import Forbidden
                from app.modules.governance.policy import enforce
                from app.modules.static.lineage import identity

                if session is None or user is None:
                    raise Forbidden("远端函数外发缺少当前本体授权身份", code="GOVERNANCE_DENIED")
                await enforce(session, user, [identity("function", code)], "external", unmasked=True)
            elif mode == "llm":
                from app.core.config import get_settings
                from app.core.errors import Forbidden
                from app.modules.governance.policy import enforce, governance_enabled
                from app.modules.static.lineage import identity

                if governance_enabled(get_settings()):
                    if session is None or user is None:
                        raise Forbidden("AI 语义函数外发缺少当前本体授权身份", code="GOVERNANCE_DENIED")
                    await enforce(session, user, [identity("function", code)], "external", unmasked=True)
                elif session is not None and user is not None:
                    await enforce(session, user, [identity("function", code)], "external", unmasked=True)
            elif mode == "logic_flow" and _logic_flow_has_external(_extract_logic_flow_spec(snapshot)):
                from app.core.config import get_settings
                from app.core.errors import Forbidden
                from app.modules.governance.policy import enforce, governance_enabled
                from app.modules.static.lineage import identity

                if governance_enabled(get_settings()):
                    if session is None or user is None:
                        raise Forbidden("Logic Flow 外部调用缺少当前本体授权身份", code="GOVERNANCE_DENIED")
                    await enforce(session, user, [identity("function", code)], "external", unmasked=True)
                elif session is not None and user is not None:
                    await enforce(session, user, [identity("function", code)], "external", unmasked=True)
            result = await _invoke_snapshot(snapshot, inputs, ontology_id=ontology_id, code=code,
                                            version=version, strict_local=strict_local,
                                            session=session, user=user, call_stack=call_stack,
                                            query_budget=query_budget, model_key=model_key,
                                            dry_run_edits=dry_run_edits, proposed_edits_out=proposed_edits_out)
            if session is not None:
                captured_sources = source_read.snapshot(session)
    except BaseException as error:
        if session is not None and captured_sources is None:
            captured_sources = source_read.snapshot(session)
        elapsed = max(0, round((time.perf_counter() - started) * 1000))
        if batch:
            batch.complete(receipt, elapsed_ms=elapsed, error=error, source_read=captured_sources)
        else:
            status = "unknown" if isinstance(error, asyncio.CancelledError) or invocations.safe_error(error) in {
                "FUNCTION_REMOTE_TIMEOUT", "FUNCTION_REMOTE_UNAVAILABLE"} else "failed"
            await asyncio.shield(invocations.finish(ontology_id, invocation_id, status=status,
                                                    elapsed_ms=elapsed, error=error,
                                                    source_read=captured_sources))
        raise
    elapsed = max(0, round((time.perf_counter() - started) * 1000))
    if batch:
        batch.complete(receipt, elapsed_ms=elapsed, result=result, source_read=captured_sources)
    else:
        await invocations.finish(ontology_id, invocation_id, status="succeeded", elapsed_ms=elapsed,
                                 result=result, source_read=captured_sources)
    return result


async def _invoke_snapshot(snapshot, inputs, *, ontology_id, code, version, strict_local=False,
                           session=None, user=None, call_stack=(), query_budget=None,
                           model_key=None, dry_run_edits=False, proposed_edits_out=None):
    runtime.json_value(inputs)
    mode = _resolve_runtime_mode(snapshot)
    if mode == "remote_http":
        return await remote.invoke(
            ontology_id, code, version, snapshot["remote"], inputs, snapshot["timeoutS"]
        )
    if mode == "llm":
        from app.modules.functions import llm_runtime

        safe_llm_spec = _sanitize_llm_context_bindings(snapshot["llm"])
        cfg = snapshot.get("config") if isinstance(snapshot.get("config"), dict) else {}
        effective_mk = (
            model_key
            or (session.info.get("fn_eval_override_model_key") if session is not None else None)
            or snapshot.get("modelKey")
            or cfg.get("modelKey")
            or (safe_llm_spec.get("modelKey") if isinstance(safe_llm_spec, dict) else None)
        )
        return await llm_runtime.invoke(
            session=session,
            user=user,
            prompt_template=snapshot["code"],
            llm_spec=safe_llm_spec,
            inputs=inputs,
            timeout_s=snapshot["timeoutS"],
            query_budget=query_budget,
            context_redactor=redact_sensitive_context,
            model_key=effective_mk,
        )
    if mode == "logic_flow":
        from app.modules.functions.logic_flow import execute_logic_flow

        flow_spec = _extract_logic_flow_spec(snapshot)
        cfg = snapshot.get("config") if isinstance(snapshot.get("config"), dict) else {}
        explicit_override_mk = (
            model_key
            or (session.info.get("fn_eval_override_model_key") if session is not None else None)
        )
        default_mk = snapshot.get("modelKey") or cfg.get("modelKey") or flow_spec.get("modelKey")
        stack = tuple(call_stack) if call_stack else (code,)
        timeout_s = max(1, int(snapshot.get("timeoutS") or 30))
        try:
            async with asyncio.timeout(timeout_s):
                flow_res = await execute_logic_flow(
                    session,
                    user,
                    flow_spec,
                    inputs,
                    override_model_key=explicit_override_mk,
                    default_model_key=default_mk,
                    call_stack=stack,
                    query_budget=query_budget,
                )
        except TimeoutError:
            raise AppError(
                f"Logic Flow 执行超过时限（{timeout_s}s）",
                code="FUNCTION_TIMEOUT",
                status_code=504,
            ) from None
        step_results = flow_res.get("stepOutputs") or flow_res.get("stepResults") or {}
        flow_payload: dict[str, Any] = {
            "output": flow_res.get("output"),
            "agentTrace": flow_res.get("agentTrace"),
            "stepResults": step_results,
            "stepOutputs": step_results,
        }
        if isinstance(flow_res.get("usage"), dict) and flow_res["usage"]:
            flow_payload["usage"] = flow_res["usage"]
        return flow_payload
    if mode != "local":
        raise AppError("函数执行模式不可用", code="FUNCTION_VERSION_UNAVAILABLE", status_code=409)
    _, output = definition_signature(snapshot)
    if strict_local:
        from app.contracts.functions import annotation_schema, typed

        annotation_schema(output["type"])
    from app.modules.functions.ontology_sdk import OntologySdk

    stack = tuple(call_stack) if call_stack else (code,)
    ont = (
        OntologySdk(session, user, call_stack=stack, query_budget=query_budget, dry_run_edits=dry_run_edits)
        if session is not None and user is not None
        else OntologySdk(None, None, call_stack=stack, query_budget=query_budget, dry_run_edits=dry_run_edits)
    )
    result = await runtime.run_async(
        snapshot["code"],
        snapshot["name"],
        inputs,
        snapshot["timeoutS"],
        strict_types=strict_local,
        ont=ont,
    )
    if strict_local:
        typed(result, output["type"])
    if dry_run_edits:
        proposed = await ont.collect_proposed_edits(result)
        if isinstance(proposed_edits_out, list):
            proposed_edits_out.extend(proposed)
        if session is not None:
            session.info["last_function_proposed_edits"] = proposed
    return result


async def test_function(
    session,
    user,
    code: str,
    inputs: dict[str, Any],
    *,
    version: str | None = None,
    model_key: str | None = None,
    dry_run_edits: bool = False,
) -> dict[str, Any]:
    """Execute a function in bounded test or dry-run-edits mode (shared by `:test`, `:dry-run-edits`, and `evals.py`)."""
    from app.common.ontology import require_ontology_id
    from app.core import clock
    from app.core.schema import _fmt_dt_seconds
    from app.modules.functions import service as fn_service

    session.info["function_origin"] = {"kind": "test", "phase": "dry_run" if dry_run_edits else "test"}
    session.info.pop("last_llm_usage", None)
    fn = await fn_service.detail(session, code)
    mode = _resolve_runtime_mode(fn)
    start = time.perf_counter()

    prev_override = session.info.get("fn_eval_override_model_key")
    has_prev_override = "fn_eval_override_model_key" in session.info
    effective_mk = model_key or prev_override
    if effective_mk:
        session.info["fn_eval_override_model_key"] = effective_mk

    proposed_edits: list[dict[str, Any]] = []

    async def _execute() -> Any:
        if version:
            from app.contracts.functions import version_snapshot

            snap = await version_snapshot(session, user, code, version)
            return await invoke_snapshot(
                snap,
                inputs,
                ontology_id=require_ontology_id(session),
                code=code,
                version=version,
                strict_local=False,
                session=session,
                user=user,
                model_key=effective_mk,
                dry_run_edits=dry_run_edits,
                proposed_edits_out=proposed_edits,
            )
        await authorize(session, user, code)
        return await invoke_snapshot(
            fn,
            inputs,
            ontology_id=require_ontology_id(session),
            code=code,
            version=fn["version"],
            session=session,
            user=user,
            model_key=effective_mk,
            dry_run_edits=dry_run_edits,
            proposed_edits_out=proposed_edits,
        )

    try:
        if dry_run_edits and hasattr(session, "begin_nested"):
            async with session.begin_nested() as sp:
                raw_output = await _execute()
                if sp is not None and hasattr(sp, "rollback"):
                    await sp.rollback()
        else:
            raw_output = await _execute()
    finally:
        if has_prev_override:
            session.info["fn_eval_override_model_key"] = prev_override
        else:
            session.info.pop("fn_eval_override_model_key", None)

    agent_trace = None
    step_results = None
    output = raw_output
    if (
        (mode == "logic_flow" or (isinstance(raw_output, dict) and "agentTrace" in raw_output and "stepResults" in raw_output))
        and isinstance(raw_output, dict)
        and "output" in raw_output
    ):
        output = raw_output["output"]
        agent_trace = raw_output.get("agentTrace")
        step_results = raw_output.get("stepResults") or raw_output.get("stepOutputs")

    last_usage = session.info.get("last_llm_usage")
    if not last_usage and isinstance(raw_output, dict) and isinstance(raw_output.get("usage"), dict):
        last_usage = raw_output.get("usage")

    resp: dict[str, Any] = {
        "output": output,
        "invocationId": session.info.get("last_function_invocation"),
        "usage": dict(last_usage) if isinstance(last_usage, dict) else {},
        "ms": max(0, round((time.perf_counter() - start) * 1000)),
        "at": _fmt_dt_seconds(clock.now()),
    }
    if agent_trace is not None:
        resp["agentTrace"] = agent_trace
    if step_results is not None:
        resp["stepResults"] = step_results
    if dry_run_edits:
        resp["ok"] = True
        resp["proposedEdits"] = proposed_edits or list(session.info.get("last_function_proposed_edits") or [])
        resp.setdefault("agentTrace", agent_trace)
    return resp
