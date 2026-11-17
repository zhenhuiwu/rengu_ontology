"""One async execution kernel; legacy local call sites retain their annotation policy."""

import asyncio
import time

from app.core.errors import AppError
from app.modules.functions import remote, runtime
from app.modules.functions.remote_schema import signature as remote_signature


def definition_signature(snapshot):
    mode = snapshot.get("runtimeMode", "local")
    if mode in ("remote_http", "remote_job"):
        return remote_signature(snapshot["remote"])
    if mode == "llm":
        from app.modules.functions import llm_runtime

        return llm_runtime.signature(snapshot["llm"])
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
                          session=None, user=None, origin=None):
    if snapshot.get("runtimeMode") == "remote_job":
        raise AppError("异步函数须提交持久任务并查询原任务结果", code="FUNCTION_ASYNC_REQUIRED", status_code=409)
    from app.modules.functions import invocations
    if session is None:
        from app.modules.governance.query_guard import request_session
        context = request_session.get()
        session = context["session"] if context and context["active"] else None
    user = user or (session.info.get("governance_user") if session is not None else None)
    if session is not None:
        session.info.pop("last_function_invocation", None)
        if reserve := session.info.get("task_reserve_tool"):
            await reserve()
    origin = origin or (session.info.get("function_origin") if session is not None else None)
    batch = session.info.get("function_batch") if session is not None else None
    mode = snapshot.get("runtimeMode", "local")
    if session is not None and user is not None:
        await authorize(session, user, code)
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
            elif mode == "llm" and session is not None and user is not None:
                from app.modules.governance.policy import enforce
                from app.modules.static.lineage import identity

                await enforce(session, user, [identity("function", code)], "invoke", unmasked=True)
            result = await _invoke_snapshot(snapshot, inputs, ontology_id=ontology_id, code=code,
                                            version=version, strict_local=strict_local,
                                            session=session, user=user)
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
                           session=None, user=None):
    runtime.json_value(inputs)
    mode = snapshot.get("runtimeMode", "local")
    if mode == "remote_http":
        return await remote.invoke(
            ontology_id, code, version, snapshot["remote"], inputs, snapshot["timeoutS"]
        )
    if mode == "llm":
        from app.modules.functions import llm_runtime

        return await llm_runtime.invoke(
            session=session,
            user=user,
            prompt_template=snapshot["code"],
            llm_spec=snapshot["llm"],
            inputs=inputs,
            timeout_s=snapshot["timeoutS"],
        )
    if mode != "local":
        raise AppError("函数执行模式不可用", code="FUNCTION_VERSION_UNAVAILABLE", status_code=409)
    _, output = definition_signature(snapshot)
    if strict_local:
        from app.contracts.functions import annotation_schema, typed

        annotation_schema(output["type"])
    from app.modules.functions.ontology_sdk import OntologySdk

    ont = OntologySdk(session, user) if session is not None and user is not None else OntologySdk(None, None)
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
    return result
