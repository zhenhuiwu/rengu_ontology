"""Crash-safe bounded graph: commits precede writes; unknown actions are never replayed."""

import asyncio
import hashlib
import json
import logging
import re
import traceback
from datetime import timedelta

import httpx
from sqlalchemy import select

from app.core.errors import AppError, Conflict
from app.jobs.scope import scoped_sessions
from app.modules.automation.models import AutomationRun, AutomationStepRun
from app.modules.automation.plan import Plan, bounded_json, matches, next_step, resolve
from app.modules.automation.service import execution_actor, execution_now, invalid
from app.modules.dynamic.models import ActionRun, ActionStatus, ReconcileResult

logger = logging.getLogger(__name__)
ACTIVE = ("running", "compensating", "waiting_action", "waiting_confirmation", "waiting_approval",
          "waiting_function", "waiting_children", "cancel_requested")
SUCCESS = ("succeeded", "compensated")
FUNCTION_LEASE = timedelta(minutes=3)


def check_flow_deadline(deadline):
    if deadline is not None and execution_now() >= deadline:
        raise Conflict("流程已过有效期，未发送或执行后续步骤", code="AUTOMATION_EXPIRED")


def _expired_forward(run):
    expires_at = getattr(run, "expires_at", None)
    return run.phase == "forward" and expires_at is not None and execution_now() >= expires_at


def _is_dry_run(run, dry_run: bool = False) -> bool:
    if dry_run:
        return True
    origin = getattr(run, "origin", None)
    if not isinstance(origin, dict):
        return False
    return bool(
        origin.get("dryRun")
        or origin.get("preview")
        or origin.get("mode") in ("dry_run", "preview")
    )


_CONNECTOR_RESERVED_KEYS = frozenset({
    "ok",
    "degraded",
    "dryRun",
    "published",
    "skippedExternal",
    "idempotencyKey",
    "protocol",
    "fromCache",
    "latencyMs",
    "evidenceTier",
    "fetchedAt",
    "systemCode",
    "operationCode",
    "errorCode",
    "errorMessage",
    "payloadPreview",
    "audit",
    "data",
    "unknownOutcome",
})


def _is_ambiguous_emit_error(exc: Exception) -> bool:
    """True when an outbound `emit` failure leaves remote delivery outcome indeterminate (`结果未知`)."""
    if isinstance(
        exc,
        (
            httpx.TimeoutException,
            httpx.TransportError,
            asyncio.TimeoutError,
            TimeoutError,
            ConnectionError,
            OSError,
        ),
    ):
        return True
    if isinstance(exc, AppError):
        if exc.status_code in (502, 503, 504):
            msg = str(exc.message or "")
            m = re.search(r"HTTP\s+(\d{3})", msg)
            if m and 400 <= int(m.group(1)) < 500:
                return False
            return True
    return False


def _block_unknown_emit(
    run,
    step,
    sys_code: str,
    op_code: str,
    err_msg: str,
    err_code: str = "AUTOMATION_EMIT_UNKNOWN",
) -> None:
    target = f"{sys_code}.{op_code}" if op_code else sys_code
    run.state = step.state = "blocked_unknown"
    run.error_code = step.error_code = str(err_code or "AUTOMATION_EMIT_UNKNOWN")[:64]
    run.error_message = step.error_message = (
        f"外部投递（{target}）结果未知（{str(err_msg)[:160]}），需对账确认对方是否已收到；流程不会自动重发或补偿"
    )
    run.finished_at = None
    step.finished_at = None


def _fail_connector_step(run, step, plan, rows, spec, connector_result: dict) -> dict:
    step.result = bounded_json(connector_result)
    err_code = str(connector_result.get("errorCode") or "AUTOMATION_CONNECTOR_FAILED")[:64]
    err_msg = str(connector_result.get("errorMessage") or f"连接器步骤 {spec.target} 执行失败")[:240]
    return compensate_failure(run, step, plan, rows, AppError(err_msg, code=err_code, status_code=502))


async def _invoke_connector_isolated(session, fn, *args, **kwargs):
    """Run connector operation inside a savepoint when available so DB errors never poison outer transaction."""
    if hasattr(session, "begin_nested"):
        async with session.begin_nested():
            return await fn(session, *args, **kwargs)
    return await fn(session, *args, **kwargs)


def _format_emit_result(
    *,
    sys_code: str,
    op_code: str,
    idem_key: str,
    attempt: int,
    res: dict,
) -> tuple[dict, dict]:
    data = res.get("data")
    ok = bool(res.get("ok", True))
    audit_entry = {
        "kind": "connectorEmit",
        "systemCode": sys_code,
        "operationCode": op_code,
        "idempotencyKey": idem_key,
        "attempt": attempt,
        "status": "succeeded" if ok else "failed",
        "protocol": res.get("protocol"),
        "latencyMs": int(res.get("latencyMs") or 0),
        "dryRun": False,
        "at": execution_now().isoformat(),
    }
    if res.get("errorCode"):
        audit_entry["errorCode"] = res["errorCode"]
    if res.get("errorMessage"):
        audit_entry["errorMessage"] = str(res["errorMessage"])[:240]
    result_payload: dict = {
        "ok": ok,
        "published": ok,
        "dryRun": False,
        "idempotencyKey": idem_key,
        "systemCode": sys_code,
        "operationCode": op_code,
        "protocol": res.get("protocol"),
        "latencyMs": int(res.get("latencyMs") or 0),
        "evidenceTier": res.get("evidenceTier"),
        "fetchedAt": res.get("fetchedAt"),
        "audit": audit_entry,
        "data": data,
    }
    if res.get("errorCode"):
        result_payload["errorCode"] = res["errorCode"]
    if res.get("errorMessage"):
        result_payload["errorMessage"] = res["errorMessage"]
    if isinstance(data, dict):
        for dk, dv in data.items():
            if dk not in _CONNECTOR_RESERVED_KEYS:
                result_payload[dk] = dv
    return audit_entry, result_payload


def _format_fetch_result(
    *,
    sys_code: str,
    op_code: str,
    attempt: int,
    effective_dry_run: bool,
    res: dict,
) -> tuple[dict, dict]:
    data = res.get("data")
    ok = bool(res.get("ok", True))
    degraded = bool(res.get("degraded", False))
    fetch_audit = {
        "kind": "connectorFetch",
        "systemCode": sys_code,
        "operationCode": op_code,
        "attempt": attempt,
        "ok": ok,
        "degraded": degraded,
        "fromCache": bool(res.get("fromCache", False)),
        "protocol": res.get("protocol"),
        "latencyMs": int(res.get("latencyMs") or 0),
        "dryRun": effective_dry_run,
        "at": execution_now().isoformat(),
    }
    if res.get("errorCode"):
        fetch_audit["errorCode"] = res["errorCode"]
    result_payload: dict = {
        "ok": ok,
        "degraded": degraded,
        "dryRun": effective_dry_run,
        "fromCache": bool(res.get("fromCache", False)),
        "protocol": res.get("protocol"),
        "latencyMs": int(res.get("latencyMs") or 0),
        "evidenceTier": res.get("evidenceTier"),
        "fetchedAt": res.get("fetchedAt"),
        "systemCode": sys_code,
        "operationCode": op_code,
        "data": data,
    }
    if res.get("errorCode"):
        result_payload["errorCode"] = res["errorCode"]
    if res.get("errorMessage"):
        result_payload["errorMessage"] = res["errorMessage"]
    if isinstance(data, dict):
        for dk, dv in data.items():
            if dk not in _CONNECTOR_RESERVED_KEYS:
                result_payload[dk] = dv
    return fetch_audit, result_payload


async def _verify_connector_step_target(session, step_kind: str, sys_code: str, op_code: str) -> None:
    """Enforce that the target `ExtOperation` exists, is active, and matches step purpose (`fetch`/`probe` vs `emit`)."""
    if not (hasattr(session, "scalar") and hasattr(session, "info") and session.info.get("ontology_id") is not None):
        return
    from app.modules.integration.models import ExtSystem, ExtSystemStatus
    from app.modules.integration.protocol_transports import ExtOperation

    oid = session.info["ontology_id"]
    sys_row = await session.scalar(
        select(ExtSystem).where(ExtSystem.ontology_id == oid, ExtSystem.code == sys_code)
    )
    if sys_row is None or sys_row.status == ExtSystemStatus.disabled:
        raise invalid(f"外部系统 {sys_code} 不存在或已停用", "AUTOMATION_CONNECTOR_NOT_FOUND")
    op = await session.scalar(
        select(ExtOperation).where(
            ExtOperation.ontology_id == oid,
            ExtOperation.sys_id == sys_row.id,
            ExtOperation.code == op_code,
            ExtOperation.status == "active",
        )
    )
    if op is None:
        raise invalid(f"连接器操作 {sys_code}.{op_code} 不存在或已停用", "AUTOMATION_CONNECTOR_OP_NOT_FOUND")
    if step_kind == "fetch" and op.purpose not in ("fetch", "probe"):
        raise invalid(
            f"fetch 步骤只能执行用途为 fetch 或 probe 的只读操作（当前 {sys_code}.{op_code} 为 {op.purpose}）",
            "AUTOMATION_CONNECTOR_PURPOSE_INVALID",
        )
    if step_kind == "emit" and op.purpose != "emit":
        raise invalid(
            f"emit 步骤只能执行用途为 emit 的投递操作（当前 {sys_code}.{op_code} 为 {op.purpose}）",
            "AUTOMATION_CONNECTOR_PURPOSE_INVALID",
        )


async def execute_connector_step(session, user, run, step, spec, context, *, dry_run: bool = False) -> dict:
    """Execute an automation `fetch` or `emit` step via 4-protocol connectors with dry-run & idempotency guards."""
    from app.modules.integration.protocol_transports import execute_connector_operation

    if not spec.target or "." not in spec.target:
        raise invalid("外部连接器步骤（fetch/emit）须指定「系统编码.操作编码」目标")
    sys_code, op_code = (part.strip() for part in spec.target.split(".", 1))
    if not sys_code or not op_code:
        raise invalid("外部连接器步骤目标编码无效")

    await _verify_connector_step_target(session, spec.kind, sys_code, op_code)

    resolved_inputs = {key: resolve(binding, context) for key, binding in spec.params.items()}
    bounded_json(resolved_inputs)
    step.inputs = resolved_inputs
    effective_dry_run = _is_dry_run(run, dry_run)
    existing_history = list(getattr(step, "history", None) or [])

    if spec.kind == "emit":
        idem_key = (
            str(resolved_inputs.get("idempotencyKey") or "").strip()
            or hashlib.sha256(f"automation:{run.code}:{step.phase}:{step.step_key}".encode()).hexdigest()
        )
        if effective_dry_run:
            audit_entry = {
                "kind": "connectorEmitPreview",
                "systemCode": sys_code,
                "operationCode": op_code,
                "idempotencyKey": idem_key,
                "attempt": step.attempts,
                "status": "preview",
                "dryRun": True,
                "published": False,
                "skippedExternal": True,
                "at": execution_now().isoformat(),
            }
            step.history = [*existing_history, audit_entry]
            return {
                "ok": True,
                "dryRun": True,
                "published": False,
                "skippedExternal": True,
                "idempotencyKey": idem_key,
                "systemCode": sys_code,
                "operationCode": op_code,
                "payloadPreview": resolved_inputs,
                "audit": audit_entry,
                "data": {
                    "dryRun": True,
                    "published": False,
                    "systemCode": sys_code,
                    "operationCode": op_code,
                },
            }

        prior_unknown = next(
            (
                item
                for item in reversed(existing_history)
                if isinstance(item, dict)
                and item.get("kind") == "connectorEmit"
                and not item.get("dryRun")
                and item.get("idempotencyKey") == idem_key
                and item.get("status") in ("unknown", "dispatching")
            ),
            None,
        )
        if prior_unknown is not None:
            return {
                "ok": False,
                "unknownOutcome": True,
                "published": None,
                "dryRun": False,
                "idempotencyKey": idem_key,
                "systemCode": sys_code,
                "operationCode": op_code,
                "errorCode": "AUTOMATION_EMIT_UNKNOWN",
                "errorMessage": str(prior_unknown.get("errorMessage") or "先前投递结果未知或中断，须先对账确认，禁止重复投递"),
                "audit": prior_unknown,
                "data": None,
            }

        prior_emit = next(
            (
                item
                for item in reversed(existing_history)
                if isinstance(item, dict)
                and item.get("kind") == "connectorEmit"
                and not item.get("dryRun")
                and item.get("idempotencyKey") == idem_key
                and item.get("status") == "succeeded"
            ),
            None,
        )
        if prior_emit is not None:
            prior_result = getattr(step, "result", None)
            if isinstance(prior_result, dict):
                return {**prior_result, "idempotentReplay": True}
            return {
                "ok": True,
                "published": True,
                "dryRun": False,
                "idempotentReplay": True,
                "idempotencyKey": idem_key,
                "systemCode": sys_code,
                "operationCode": op_code,
                "audit": prior_emit,
                "data": prior_emit.get("data"),
            }

        emit_inputs = {**resolved_inputs, "idempotencyKey": idem_key}
        try:
            res = await _invoke_connector_isolated(
                session,
                execute_connector_operation,
                user,
                sys_code,
                op_code,
                emit_inputs,
                caller_kind="automation_emit",
                delivery_key=idem_key,
                bypass_cache=True,
                allowed_purposes=("emit",),
            )
        except Exception as exc:
            if _is_ambiguous_emit_error(exc):
                err_code = exc.code if isinstance(exc, AppError) else type(exc).__name__
                err_msg = exc.message if isinstance(exc, AppError) else f"{type(exc).__name__}: {str(exc)[:180]}"
                unknown_audit = {
                    "kind": "connectorEmit",
                    "systemCode": sys_code,
                    "operationCode": op_code,
                    "idempotencyKey": idem_key,
                    "attempt": step.attempts,
                    "status": "unknown",
                    "errorCode": str(err_code)[:64],
                    "errorMessage": str(err_msg)[:240],
                    "dryRun": False,
                    "at": execution_now().isoformat(),
                }
                step.history = [*existing_history, unknown_audit]
                return {
                    "ok": False,
                    "unknownOutcome": True,
                    "published": None,
                    "dryRun": False,
                    "idempotencyKey": idem_key,
                    "systemCode": sys_code,
                    "operationCode": op_code,
                    "errorCode": "AUTOMATION_EMIT_UNKNOWN",
                    "errorMessage": str(err_msg)[:240],
                    "audit": unknown_audit,
                    "data": None,
                }
            raise

        audit_entry, result_payload = _format_emit_result(
            sys_code=sys_code,
            op_code=op_code,
            idem_key=idem_key,
            attempt=step.attempts,
            res=res,
        )
        step.history = [*existing_history, audit_entry]
        return result_payload

    # `fetch`: read-only enrichment; safe during dry-run preview too.
    try:
        res = await _invoke_connector_isolated(
            session,
            execute_connector_operation,
            user,
            sys_code,
            op_code,
            resolved_inputs,
            caller_kind="automation_fetch_dry_run" if effective_dry_run else "automation_fetch",
            allowed_purposes=("fetch", "probe"),
        )
    except AppError as err:
        if effective_dry_run and err.status_code not in (401, 403):
            preview_audit = {
                "kind": "connectorFetch",
                "systemCode": sys_code,
                "operationCode": op_code,
                "attempt": step.attempts,
                "ok": False,
                "degraded": True,
                "dryRun": True,
                "errorCode": err.code,
                "at": execution_now().isoformat(),
            }
            step.history = [*existing_history, preview_audit]
            return {
                "ok": False,
                "degraded": True,
                "dryRun": True,
                "systemCode": sys_code,
                "operationCode": op_code,
                "errorCode": err.code,
                "errorMessage": err.message,
                "data": None,
            }
        raise
    except (httpx.HTTPError, asyncio.TimeoutError, TimeoutError, ConnectionError, OSError) as exc:
        raise AppError(
            f"外部连接器取数失败（{type(exc).__name__}）",
            code="AUTOMATION_FETCH_ERROR",
            status_code=502,
        ) from None

    fetch_audit, result_payload = _format_fetch_result(
        sys_code=sys_code,
        op_code=op_code,
        attempt=step.attempts,
        effective_dry_run=effective_dry_run,
        res=res,
    )
    step.history = [*existing_history, fetch_audit]
    return result_payload


def _linked_action(run, step, record):
    review = record.review_snapshot if isinstance(record.review_snapshot, dict) else {}
    provenance = review.get("automation")
    expected = {"runId": run.code, "stepId": step.step_key, "phase": step.phase, "version": run.version}
    return isinstance(provenance, dict) and provenance == expected


async def _pending_action_trace(session, record):
    """Only a never-sent staged/approving action may expire; any dispatch/result trace is evidence."""
    from app.modules.integration.models import CallKind, ReconcileTask, WritebackCall

    if record.deleted_at is not None:
        return "动作记录已删除"
    if record.ext_ref or record.result_code or record.unknown_reason or record.fail_reason:
        return "结果回执、失败或未知原因"
    if record.elapsed_ms is not None or record.retry_count is not None:
        return "执行耗时或重试记录"
    if record.finished_at is not None or record.withdraw_reason or record.reconcile_result is not None:
        return "终结或对账状态"
    if record.reconcile_note or record.reconcile_by or record.retried_as_id or record.retry_of_id:
        return "对账或重提关联"
    review = record.review_snapshot if isinstance(record.review_snapshot, dict) else {}
    if "unknownEvent" in review or "localEffects" in review:
        return "未知结果或本体效果痕迹"
    call = await session.scalar(
        select(WritebackCall.id)
        .where(
            WritebackCall.action_run_id == record.id,
            WritebackCall.kind.in_((CallKind.write, CallKind.query)),
        )
        .limit(1)
    )
    if call is not None:
        return "外部写入或查询记录"
    task = await session.scalar(
        select(ReconcileTask.id).where(ReconcileTask.action_run_id == record.id).limit(1)
    )
    if task is not None:
        return "对账任务"
    return None


async def _withdraw_expired_pending(session, run, step, record):
    from app.core.schema import _fmt_dt_seconds
    from app.modules.dynamic.repo import ActionRunRepo

    finished = execution_now()
    expiry = _fmt_dt_seconds(run.expires_at) if run.expires_at else ""
    reason = f"流程已过有效期（{expiry}），系统撤回从未发出的待确认记录；未调用外部系统"
    record.status = ActionStatus.withdrawn
    record.withdraw_reason = reason
    record.finished_at = finished
    step.state = "expired"
    step.finished_at = finished
    step.error_code = "AUTOMATION_EXPIRED"
    step.error_message = f"流程已过有效期，待确认动作 {record.code} 已撤回；该动作未调用外部系统，之前完成的步骤保留原结果"
    step.history = [
        *(step.history or []),
        {
            "kind": "expiredWithdrawal",
            "actionRunId": record.code,
            "state": record.status.value,
            "at": _fmt_dt_seconds(finished),
            "expiresAt": expiry,
            "reason": "AUTOMATION_EXPIRED",
        },
    ]
    run.state = "expired"
    run.error_code = "AUTOMATION_EXPIRED"
    run.error_message = step.error_message
    run.finished_at = finished
    await ActionRunRepo(session).add_log(record, at=finished, actor="系统", text=reason)


def _block_expired_pending(run, step, record, trace):
    message = (
        f"流程已过有效期，但当前动作 {record.code} 仍保留{trace}；"
        "不能按期限自动撤回，请人工核查原动作；不会重发或自动补偿"
    )
    run.state = step.state = "blocked_access"
    run.error_code = step.error_code = "AUTOMATION_EXPIRY_EVIDENCE_CONFLICT"
    run.error_message = step.error_message = message
    run.finished_at = None


def plan_of(run):
    return Plan.model_validate({k: v for k, v in run.definition.items() if k != "code"})


async def locked_run(session, code, *, blocking=True):
    from app.db.dialects import get_adapter

    adapter = get_adapter(session)
    if blocking:
        await adapter.xact_lock(session, f"automation.run.{code}")
    elif not await adapter.try_xact_lock(session, f"automation.run.{code}"):
        return None
    return await session.scalar(
        select(AutomationRun)
        .where(AutomationRun.code == code)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def step_rows(session, run):
    rows = list(await session.scalars(select(AutomationStepRun).where(AutomationStepRun.run_id == run.id)))
    return {(row.phase, row.step_key): row for row in rows}


def context_of(run, rows):
    return {
        "input": run.inputs,
        "context": run.origin,
        "step": {
            key: row.result
            for (phase, key), row in rows.items()
            if phase == "forward" and row.state == "succeeded"
        },
    }


def fail(run, step, error):
    step.state, step.finished_at = "failed", execution_now()
    step.error_code = error.code if isinstance(error, AppError) else "AUTOMATION_BINDING_INVALID"
    step.error_message = error.message if isinstance(error, AppError) else str(error)[:240]
    run.error_code, run.error_message = step.error_code, step.error_message
    run.state, run.finished_at = "failed", execution_now()


def compensation_next(run, plan, rows):
    for step in reversed(plan.steps):
        original = rows[("forward", step.id)]
        repair = rows.get(("compensation", step.id))
        group_started = step.kind in ("parallel", "foreach", "repeat") and (original.inputs or {}).get("children")
        if (original.state == "succeeded" or group_started) and repair and repair.state not in ("succeeded", "compensation_incomplete"):
            run.phase, run.cursor, run.state = "compensation", step.id, "compensating"
            run.finished_at = None
            return
    missing = [
        step.id
        for step in plan.steps
        if (step.kind == "action" and rows[("forward", step.id)].state == "succeeded" and not step.compensation)
    ]
    failed = [row for (phase, _), row in rows.items()
              if phase == "compensation" and row.state == "compensation_incomplete"]
    run.cursor, run.finished_at = None, execution_now()
    run.state = "compensation_incomplete" if missing or failed else "compensated"
    reasons = []
    if missing:
        run.error_code = "AUTOMATION_COMPENSATION_NOT_CONFIGURED"
        reasons.append(f"成功动作未配置补偿：{'、'.join(missing)}")
    if failed:
        run.error_code = "AUTOMATION_COMPENSATION_INCOMPLETE"
        failed_names = [f"{row.step_key}（{row.error_message or '请查看子流程'}）" for row in failed]
        reasons.append(f"未完成的补偿：{'、'.join(failed_names)}")
    if reasons:
        run.error_message = "；".join(reasons)


def compensate_failure(run, step, plan, rows, error):
    fail(run, step, error)
    if run.phase == "compensation":
        step.state = "compensation_incomplete"
        compensation_next(run, plan, rows)
    elif plan.failure == "compensate":
        compensation_next(run, plan, rows)
    return {"continue": run.state == "compensating"}


def completed(run, step, spec, plan, rows, result):
    bounded_json(result)
    step.result, step.state, step.finished_at = result, "succeeded", execution_now()
    step.error_code, step.error_message = None, None
    if run.phase == "compensation":
        compensation_next(run, plan, rows)
    else:
        run.cursor = next_step(plan, spec, result.get("matched", True))
        run.state = "running" if run.cursor else "succeeded"
        run.error_code, run.error_message = None, None
        if not run.cursor:
            run.finished_at = execution_now()
            for (phase, key), pending in rows.items():
                if phase == "forward" and pending.state == "pending":
                    pending.state, pending.finished_at = "skipped", execution_now()


async def action_service(session, user):
    from app.modules.dynamic.catalog import get_catalog
    from app.modules.dynamic.ports import Ports, get_checker, get_emitter, get_scheduler, get_submitter
    from app.modules.dynamic.service import ActionService

    ports = Ports(
        get_submitter(session, user), get_emitter(session), get_scheduler(session), get_checker(session, user)
    )
    return ActionService(session, user, await get_catalog(session, user), ports)


async def create_action(session, user, run, step, call, context):
    from app.modules.action.models import ActionType
    from app.modules.dynamic.schemas import SourceIn, StageIn

    current = await session.scalar(select(ActionType).where(ActionType.code == call.target))
    if current is None or current.version != call.version:
        raise Conflict("步骤绑定的动作版本已变化，请核对流程后再发起", code="AUTOMATION_ACTION_VERSION")
    obj_id = resolve(call.object_id, context)
    if type(obj_id) not in (str, int) or not str(obj_id).strip():
        raise invalid("动作目标必须是明确的对象编号")
    params = {key: resolve(binding, context) for key, binding in call.params.items()}
    payload = json.dumps(bounded_json(params), ensure_ascii=False, allow_nan=False)
    svc = await action_service(session, user)
    meta = svc.catalog.action_meta(call.target) or {}
    await svc.validate_launch(call.target, meta.get("kind"), str(obj_id), payload)
    source = (
        SourceIn(
            type="规则",
            rule_id=run.origin["ruleId"],
            rule_version=str(run.origin["ruleVersion"]),
            confirmer=user.id,
        )
        if run.origin.get("ruleId")
        else SourceIn(type="手动")
    )
    try:
        async with session.begin_nested():
            record, created = await svc.stage(
                StageIn(
                    type_id=call.target,
                    obj_kind=meta.get("kind"),
                    obj_id=str(obj_id),
                    obj_label=str(obj_id),
                    params=payload,
                    source=source,
                    idempotency_key=hashlib.sha256(
                        f"{run.code}:{step.phase}:{step.step_key}:{step.attempts}".encode()
                    ).hexdigest(),
                ),
                expected_type_version=call.version,
                goal_origin=({**run.origin["goalRuntime"], "automationRunId":run.code}
                             if run.origin.get("goalRuntime") else None),
            )
            record.review_snapshot = {
                **(record.review_snapshot or {}),
                "automation": {
                    "runId": run.code,
                    "stepId": step.step_key,
                    "phase": step.phase,
                    "version": run.version,
                },
            }
            step.action_run_id, step.inputs = record.id, {"objectId": str(obj_id), "params": params}
            await session.flush()
            if created:
                record = await svc.apply_policy(record)
    except Exception:
        # Savepoint rollback expires the modified ORM row; refresh before advance reads its state.
        await session.refresh(step)
        raise
    step.action_run_id, step.inputs = record.id, {"objectId": str(obj_id), "params": params}
    return record


def action_result(record):
    if record.status == ActionStatus.succeeded or (
        record.status == ActionStatus.reconciled and record.reconcile_result == ReconcileResult.succeeded
    ):
        local = (record.review_snapshot or {}).get("localEffects") or {}
        return "effects" if local.get("state") in ("pending", "failed") else "succeeded"
    if record.status in (ActionStatus.failed, ActionStatus.withdrawn) or (
        record.status == ActionStatus.reconciled and record.reconcile_result == ReconcileResult.not_executed
    ):
        return "failed"
    if record.status in (ActionStatus.staged, ActionStatus.approving):
        return "confirmation"
    return "waiting"


async def dispatch_rejection(session, record):
    from app.modules.integration.models import CallKind, CallResult, WritebackCall

    call = await session.scalar(
        select(WritebackCall)
        .where(
            WritebackCall.action_run_id == record.id,
            WritebackCall.kind == CallKind.write,
            WritebackCall.result == CallResult.failed,
            WritebackCall.http_status.is_(None),
        )
        .order_by(WritebackCall.id.desc())
        .limit(1)
    )
    for code in (call.msg if call else None, getattr(record, "result_code", None)):
        if isinstance(code, str) and (
            code.startswith(
                (
                    "RULE_ACTION_",
                    "AUTOMATION_",
                    "GOVERNANCE_",
                    "ACTION_DEFINITION_",
                    "ACTION_EXECUTOR_",
                    "ACTION_REFERENCE_",
                    "ACTION_HTTP_",
                    "FUNCTION_",
                    "SOURCE_WRITE_",
                    "SUBMISSION_CRITERIA_",
                )
            )
            or code
            in {"FORBIDDEN", "NO_PERMISSION", "READONLY", "VERSION_CONFLICT", "ONTOLOGY_SCOPE_CONFLICT"}
        ):
            return code
    return None


async def advance(session, code, *, dry_run: bool = False):
    run = await locked_run(session, code, blocking=False)
    if run is None or run.state not in ACTIVE or not run.cursor:
        return None
    plan, rows = plan_of(run), await step_rows(session, run)
    step = rows[(run.phase, run.cursor)]
    spec = next(item for item in plan.steps if item.id == run.cursor)
    try:
        if getattr(step, "function_job_id", None):
            from app.modules.functions import jobs

            job = await linked_function_job(session, run, step, spec)
            if run.state == "cancel_requested":
                if job.state in ("succeeded", "failed", "cancelled"):
                    run.state = step.state = "cancelled"
                    run.finished_at = step.finished_at = execution_now()
                    return None
                return {"job": job.code, "queryOnly": True}
            user = await execution_actor(session, run)
            if _expired_forward(run):
                await jobs.request_cancel(session, user, job)
                run.state = step.state = "expired"
                run.error_code = step.error_code = "AUTOMATION_EXPIRED"
                run.error_message = step.error_message = "流程已过有效期，已请求取消原计算任务，未执行后续步骤"
                run.finished_at = step.finished_at = execution_now()
                return {"job": job.code, "queryOnly": True}
            if job.state == "succeeded":
                await jobs.original_actor(session, job)
                completed(run, step, spec, plan, rows, {
                    "output": jobs.result(job), "invocationId": jobs.public(job, include_result=False)["invocationId"], "jobId": job.code,
                })
                return {"continue": True}
            if job.state in ("failed", "cancelled"):
                step.result = {"jobId": job.code, "invocationId": jobs.public(job, include_result=False)["invocationId"]}
                fail(run, step, invalid("函数任务明确失败或已确认取消", "AUTOMATION_FUNCTION_JOB_FAILED"))
                if run.phase == "forward" and plan.failure == "compensate":
                    compensation_next(run, plan, rows)
                return {"continue": run.state == "compensating"}
            run.state = step.state = "waiting_function"
            if job.state == "unknown":
                run.error_code = step.error_code = "AUTOMATION_FUNCTION_JOB_UNKNOWN"
                run.error_message = step.error_message = "函数任务结果未知，请在原任务查询回执；不会重新提交"
                return None
            run.error_code = step.error_code = None
            run.error_message = step.error_message = None
            return {"job": job.code, "queryOnly": job.state != "queued"}
        if step.action_run_id:
            if hasattr(session, "scalar"):
                record = await session.scalar(
                    select(ActionRun)
                    .where(ActionRun.id == step.action_run_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            else:
                record = await session.get(ActionRun, step.action_run_id)
            if record is None:
                raise invalid("关联动作记录不存在，需人工核查")
            if _expired_forward(run) and record.status in (ActionStatus.staged, ActionStatus.approving):
                trace = None if _linked_action(run, step, record) else "动作关联与当前流程步骤不一致"
                if trace is None:
                    trace = await _pending_action_trace(session, record)
                if trace is None:
                    await _withdraw_expired_pending(session, run, step, record)
                else:
                    _block_expired_pending(run, step, record, trace)
                return None
            state = action_result(record)
            if state == "succeeded":
                from app.modules.action.checker import structured_params

                completed(
                    run,
                    step,
                    spec,
                    plan,
                    rows,
                    {
                        "status": "succeeded",
                        "runId": record.code,
                        "receiptId": record.ext_ref,
                        "params": structured_params(
                            record.params if record.params is not None else record.params_text
                        ),
                    },
                )
                return {"continue": True}
            if state == "failed":
                refusal = await dispatch_rejection(session, record)
                if refusal:
                    run.state = step.state = (
                        "expired" if refusal == "AUTOMATION_EXPIRED" else "blocked_access"
                    )
                    run.error_code = step.error_code = refusal
                    run.error_message = step.error_message = (
                        "派发前的来源、权限、版本或有效期校验未通过；未判定为业务失败或自动发起补偿"
                    )
                    run.finished_at = step.finished_at = execution_now() if run.state == "expired" else None
                    return None
                return compensate_failure(run, step, plan, rows,
                    invalid(record.fail_reason or "动作明确失败或已撤回", "AUTOMATION_ACTION_FAILED"))
            if state == "effects":
                run.state = step.state = "blocked_effects"
                run.error_code, run.error_message = (
                    "AUTOMATION_EFFECTS_PENDING",
                    "外部已成功，本体后续处理待恢复；不会重发外部动作",
                )
                return None
            if state == "confirmation":
                run.state = step.state = "waiting_confirmation"
                return None
            from app.modules.integration.execution import dispatch_phase

            phase = await dispatch_phase(session, record)
            if phase:
                run.state = step.state = "waiting_action"
                if phase == "queued":
                    await execution_actor(session, run)
                return {"dispatch": record.code} if phase == "queued" else None
            run.state = step.state = "blocked_unknown"
            run.error_code, run.error_message = (
                "AUTOMATION_ACTION_UNKNOWN",
                "动作结果未知，需查询原回执并对账；流程不会重发",
            )
            return None
        user = await execution_actor(session, run)
        if step.kind in ("parallel", "foreach", "repeat"):
            from app.modules.automation import groups
            return await groups.advance(session, user, run, step, spec, plan, rows, context_of(run, rows))
        if step.kind == "approval":
            from app.modules.automation import approvals

            return await approvals.advance(session, run, step, spec.approval, plan, rows)
        if _expired_forward(run):
            run.state, run.error_code, run.error_message = (
                "expired",
                "AUTOMATION_EXPIRED",
                "流程已过有效期，未发出后续动作",
            )
            return None
        context = context_of(run, rows)
        if step.kind == "function":
            if (
                step.state == "running"
                and step.started_at
                and execution_now() - step.started_at < FUNCTION_LEASE
            ):
                return None
            if step.attempts >= 3:
                raise invalid("纯计算步骤连续中断，已停止自动恢复", "AUTOMATION_FUNCTION_INTERRUPTED")
            step.attempts += 1
            step.inputs = {key: resolve(binding, context) for key, binding in spec.params.items()}
            bounded_json(step.inputs)
            step.started_at, step.state = execution_now(), "running"
            from app.contracts.functions import version_snapshot

            snapshot = await version_snapshot(session, user, spec.target, spec.version)
            if snapshot.get("runtimeMode") == "remote_job":
                from app.modules.functions import jobs

                job = await jobs.create(session, user, spec.target, spec.version, step.inputs,
                    f"automation:{run.code}:{step.phase}:{step.step_key}:{step.attempts}",
                    origin={"kind": "automation", "runId": run.code, "stepId": step.step_key,
                            "phase": step.phase}, kind="automation")
                step.function_job_id = job.id
                run.state = step.state = "waiting_function"
                return {"job": job.code}
            return {"function": step.step_key}
        if step.kind in ("fetch", "emit"):
            defer = bool(isinstance(getattr(session, "info", None), dict) and session.info.get("automation_defer_connector"))
            if defer:
                if step.state == "running":
                    if step.kind == "emit":
                        sys_c, op_c = (spec.target.split(".", 1) if "." in (spec.target or "") else (spec.target or "", ""))
                        _block_unknown_emit(run, step, sys_c.strip(), op_c.strip(), "外部投递执行中断，结果未知")
                        return None
                    if step.started_at and execution_now() - step.started_at < FUNCTION_LEASE:
                        return None
                    if step.attempts >= 3:
                        raise invalid("外部取数步骤连续中断，已停止自动恢复", "AUTOMATION_FETCH_INTERRUPTED")
                if not spec.target or "." not in spec.target:
                    raise invalid("外部连接器步骤（fetch/emit）须指定「系统编码.操作编码」目标")
                sys_code, op_code = (part.strip() for part in spec.target.split(".", 1))
                if not sys_code or not op_code:
                    raise invalid("外部连接器步骤目标编码无效")
                await _verify_connector_step_target(session, spec.kind, sys_code, op_code)
                resolved_inputs = {key: resolve(binding, context) for key, binding in spec.params.items()}
                bounded_json(resolved_inputs)
                step.inputs = resolved_inputs
                effective_dry_run = _is_dry_run(run, dry_run)
                existing_history = list(getattr(step, "history", None) or [])
                idem_key = None
                if spec.kind == "emit":
                    idem_key = (
                        str(resolved_inputs.get("idempotencyKey") or "").strip()
                        or hashlib.sha256(f"automation:{run.code}:{step.phase}:{step.step_key}".encode()).hexdigest()
                    )
                    has_prior = effective_dry_run or any(
                        isinstance(item, dict)
                        and item.get("kind") == "connectorEmit"
                        and not item.get("dryRun")
                        and item.get("idempotencyKey") == idem_key
                        and item.get("status") in ("succeeded", "unknown", "dispatching")
                        for item in existing_history
                    )
                    if has_prior:
                        step.attempts += 1
                        step.started_at = execution_now()
                        connector_result = await execute_connector_step(
                            session, user, run, step, spec, context, dry_run=dry_run
                        )
                        if connector_result.get("unknownOutcome"):
                            step.result = bounded_json(connector_result)
                            _block_unknown_emit(
                                run,
                                step,
                                sys_code,
                                op_code,
                                str(connector_result.get("errorMessage") or "外部投递结果未知"),
                                str(connector_result.get("errorCode") or "AUTOMATION_EMIT_UNKNOWN"),
                            )
                            return None
                        if not connector_result.get("ok", True):
                            return _fail_connector_step(run, step, plan, rows, spec, connector_result)
                        completed(run, step, spec, plan, rows, connector_result)
                        return {"continue": True}
                    step.attempts += 1
                    step.started_at, step.state = execution_now(), "running"
                    step.history = [
                        *existing_history,
                        {
                            "kind": "connectorEmit",
                            "systemCode": sys_code,
                            "operationCode": op_code,
                            "idempotencyKey": idem_key,
                            "attempt": step.attempts,
                            "status": "dispatching",
                            "dryRun": False,
                            "at": execution_now().isoformat(),
                        },
                    ]
                else:
                    step.attempts += 1
                    step.started_at, step.state = execution_now(), "running"
                return {
                    "connector": {
                        "stepId": step.step_key,
                        "sysCode": sys_code,
                        "opCode": op_code,
                        "kind": spec.kind,
                        "inputs": resolved_inputs,
                        "idemKey": idem_key,
                        "dryRun": effective_dry_run,
                        "attempt": step.attempts,
                    }
                }

            step.attempts += 1
            step.started_at = execution_now()
            connector_result = await execute_connector_step(
                session, user, run, step, spec, context, dry_run=dry_run
            )
            if connector_result.get("unknownOutcome"):
                step.result = bounded_json(connector_result)
                _block_unknown_emit(
                    run,
                    step,
                    str(connector_result.get("systemCode") or spec.target),
                    str(connector_result.get("operationCode") or ""),
                    str(connector_result.get("errorMessage") or "外部投递结果未知"),
                    str(connector_result.get("errorCode") or "AUTOMATION_EMIT_UNKNOWN"),
                )
                return None
            if not connector_result.get("ok", True):
                return _fail_connector_step(run, step, plan, rows, spec, connector_result)
            completed(run, step, spec, plan, rows, connector_result)
            return {"continue": True}
        step.attempts += 1
        step.started_at = execution_now()
        if step.kind == "branch":
            decision = matches(spec.condition, context)
            completed(run, step, spec, plan, rows, {"matched": decision})
            return {"continue": True}
        call = spec if run.phase == "forward" else spec.compensation
        if call is None:
            raise invalid("成功步骤没有配置补偿动作")
        record = await create_action(session, user, run, step, call, context)
        step.state, run.state = "waiting_action", "waiting_action"
        return {"dispatch": record.code}
    except (AppError, ValueError, TypeError, KeyError, httpx.HTTPError, asyncio.TimeoutError, TimeoutError, ConnectionError, OSError) as exc:
        if step.kind == "emit" and _is_ambiguous_emit_error(exc):
            sys_c, op_c = (spec.target.split(".", 1) if "." in (spec.target or "") else (spec.target or "", ""))
            err_msg = exc.message if isinstance(exc, AppError) else f"{type(exc).__name__}: {str(exc)[:180]}"
            _block_unknown_emit(run, step, sys_c.strip(), op_c.strip(), err_msg)
            return None
        if (step.action_run_id or getattr(step, "function_job_id", None)
                or isinstance(exc, AppError) and exc.status_code in (401, 403, 409)):
            # A permission/version failure is not evidence that an already staged external action failed.
            run.state = step.state = "blocked_access"
            run.error_code = step.error_code = exc.code if isinstance(exc, AppError) else "AUTOMATION_REVIEW_REQUIRED"
            run.error_message = step.error_message = (
                exc.message if isinstance(exc, AppError) else "步骤处置需核查，未推定外部失败或发起补偿"
            )
            return None
        return compensate_failure(run, step, plan, rows, exc)


async def linked_function_job(session, run, step, spec):
    from app.modules.functions.models import FnJob

    job = await session.get(FnJob, step.function_job_id)
    expected = {"kind": "automation", "runId": run.code, "stepId": step.step_key, "phase": step.phase}
    if (job is None or job.ontology_id != run.ontology_id or job.actor != run.actor
            or job.function_code != spec.target or job.version != spec.version
            or not isinstance(job.origin, dict)
            or any(job.origin.get(key) != value for key, value in expected.items())):
        raise Conflict("原函数任务与冻结步骤不一致，需核查原任务", code="AUTOMATION_FUNCTION_JOB_CHANGED")
    return job


async def verify_function_result(session, run, step, spec):
    if not getattr(step, "function_job_id", None):
        return
    from app.modules.functions import jobs

    job = await linked_function_job(session, run, step, spec)
    await jobs.original_actor(session, job)
    if (job.state != "succeeded" or not isinstance(step.result, dict)
            or step.result.get("jobId") != job.code
            or step.result.get("invocationId") != jobs.public(job, include_result=False)["invocationId"]
            or json.dumps(step.result.get("output"), sort_keys=True, allow_nan=False)
            != json.dumps(jobs.result(job), sort_keys=True, allow_nan=False)):
        raise Conflict("函数任务成功证据与步骤结果不一致，未发送动作", code="AUTOMATION_FUNCTION_JOB_CHANGED")


async def execute_function(session, code, step_id):
    run = await locked_run(session, code, blocking=False)
    if run is None or run.state not in ACTIVE or run.cursor != step_id or run.phase != "forward":
        return
    plan, rows = plan_of(run), await step_rows(session, run)
    step = rows[("forward", step_id)]
    if step.state != "running":
        return
    spec = next(item for item in plan.steps if item.id == step_id)
    session.info.pop("last_function_invocation", None)
    try:
        user = await execution_actor(session, run)
        check_flow_deadline(run.expires_at)
        session.info["function_origin"] = {
            "kind": "automation",
            "runId": run.code,
            "stepId": step_id,
            "phase": run.phase,
        }
        from app.contracts.functions import invoke_version

        result = await invoke_version(session, user, spec.target, spec.version, step.inputs)
        completed(
            run,
            step,
            spec,
            plan,
            rows,
            {
                "output": result,
                **(
                    {"invocationId": session.info["last_function_invocation"]}
                    if session.info.get("last_function_invocation")
                    else {}
                ),
            },
        )
    except Exception as exc:
        invocation_id = session.info.get("last_function_invocation")
        if invocation_id:
            step.result = {**(step.result or {}), "invocationId": invocation_id}
        if isinstance(exc, AppError) and exc.code == "AUTOMATION_EXPIRED":
            run.state = step.state = "expired"
            run.error_code = step.error_code = exc.code
            run.error_message = step.error_message = exc.message
            run.finished_at = step.finished_at = execution_now()
            return
        if isinstance(exc, AppError) and exc.status_code in (401, 403, 409):
            run.state = step.state = "blocked_access"
            run.error_code = step.error_code = exc.code
            run.error_message = step.error_message = exc.message
            run.finished_at = step.finished_at = None
            return
        if not isinstance(exc, AppError):
            exc = invalid("函数步骤执行异常，请核对调用回执后处置", "AUTOMATION_FUNCTION_ERROR")
        fail(run, step, exc)
        if plan.failure == "compensate":
            compensation_next(run, plan, rows)


async def execute_deferred_connector(code: str, payload: dict, ontology_id: int) -> None:
    """Execute external connector I/O WITHOUT holding `automation_run` FOR UPDATE / xact_lock, then commit outcome."""
    from app.modules.integration.protocol_transports import execute_connector_operation

    step_id = str(payload["stepId"])
    sys_code = str(payload["sysCode"])
    op_code = str(payload["opCode"])
    kind = str(payload["kind"])
    resolved_inputs = dict(payload.get("inputs") or {})
    idem_key = payload.get("idemKey")
    effective_dry_run = bool(payload.get("dryRun", False))
    attempt = int(payload.get("attempt") or 1)

    sessions = scoped_sessions(ontology_id)
    io_res: dict | None = None
    io_exc: Exception | None = None

    # Phase 2: External I/O outside any automation_run lock. Catch errors inside session so ExtFetchAudit still commits.
    async with sessions() as io_session, io_session.begin():
        run_ro = await io_session.scalar(select(AutomationRun).where(AutomationRun.code == code))
        if run_ro is None or run_ro.state not in ACTIVE or run_ro.cursor != step_id or run_ro.phase != "forward":
            return
        try:
            user = await execution_actor(io_session, run_ro)
            check_flow_deadline(run_ro.expires_at)
            if kind == "emit":
                emit_inputs = {**resolved_inputs, "idempotencyKey": idem_key}
                io_res = await execute_connector_operation(
                    io_session,
                    user,
                    sys_code,
                    op_code,
                    emit_inputs,
                    caller_kind="automation_emit",
                    delivery_key=idem_key,
                    bypass_cache=True,
                    allowed_purposes=("emit",),
                )
            else:
                io_res = await execute_connector_operation(
                    io_session,
                    user,
                    sys_code,
                    op_code,
                    resolved_inputs,
                    caller_kind="automation_fetch_dry_run" if effective_dry_run else "automation_fetch",
                    allowed_purposes=("fetch", "probe"),
                )
        except Exception as exc:
            io_exc = exc

    # Phase 3: Short locked transaction to persist outcome & advance durable cursor.
    async with sessions() as session, session.begin():
        run = await locked_run(session, code, blocking=True)
        if run is None or run.state not in ACTIVE or run.cursor != step_id or run.phase != "forward":
            return
        plan, rows = plan_of(run), await step_rows(session, run)
        step = rows[("forward", step_id)]
        if step.state != "running":
            return
        spec = next(item for item in plan.steps if item.id == step_id)
        existing_history = list(getattr(step, "history", None) or [])

        if io_exc is not None:
            if isinstance(io_exc, AppError) and io_exc.code == "AUTOMATION_EXPIRED":
                run.state = step.state = "expired"
                run.error_code = step.error_code = io_exc.code
                run.error_message = step.error_message = io_exc.message
                run.finished_at = step.finished_at = execution_now()
                return
            if kind == "emit" and _is_ambiguous_emit_error(io_exc):
                err_code = io_exc.code if isinstance(io_exc, AppError) else type(io_exc).__name__
                err_msg = io_exc.message if isinstance(io_exc, AppError) else f"{type(io_exc).__name__}: {str(io_exc)[:180]}"
                unknown_audit = {
                    "kind": "connectorEmit",
                    "systemCode": sys_code,
                    "operationCode": op_code,
                    "idempotencyKey": idem_key,
                    "attempt": attempt,
                    "status": "unknown",
                    "errorCode": str(err_code)[:64],
                    "errorMessage": str(err_msg)[:240],
                    "dryRun": False,
                    "at": execution_now().isoformat(),
                }
                step.history = [*existing_history, unknown_audit]
                step.result = bounded_json({
                    "ok": False,
                    "unknownOutcome": True,
                    "published": None,
                    "dryRun": False,
                    "idempotencyKey": idem_key,
                    "systemCode": sys_code,
                    "operationCode": op_code,
                    "errorCode": "AUTOMATION_EMIT_UNKNOWN",
                    "errorMessage": str(err_msg)[:240],
                    "audit": unknown_audit,
                    "data": None,
                })
                _block_unknown_emit(run, step, sys_code, op_code, str(err_msg))
                return
            if isinstance(io_exc, AppError) and io_exc.status_code in (401, 403, 409):
                run.state = step.state = "blocked_access"
                run.error_code = step.error_code = io_exc.code
                run.error_message = step.error_message = io_exc.message
                run.finished_at = step.finished_at = None
                return
            if kind == "fetch" and isinstance(io_exc, AppError) and effective_dry_run:
                preview_audit = {
                    "kind": "connectorFetch",
                    "systemCode": sys_code,
                    "operationCode": op_code,
                    "attempt": attempt,
                    "ok": False,
                    "degraded": True,
                    "dryRun": True,
                    "errorCode": io_exc.code,
                    "at": execution_now().isoformat(),
                }
                step.history = [*existing_history, preview_audit]
                _fail_connector_step(
                    run,
                    step,
                    plan,
                    rows,
                    spec,
                    {
                        "ok": False,
                        "degraded": True,
                        "dryRun": True,
                        "systemCode": sys_code,
                        "operationCode": op_code,
                        "errorCode": io_exc.code,
                        "errorMessage": io_exc.message,
                        "data": None,
                    },
                )
                return
            wrapped = (
                io_exc
                if isinstance(io_exc, AppError)
                else AppError(
                    f"外部连接器步骤执行失败（{type(io_exc).__name__}）",
                    code="AUTOMATION_CONNECTOR_ERROR",
                    status_code=502,
                )
            )
            compensate_failure(run, step, plan, rows, wrapped)
            return

        assert io_res is not None
        if kind == "emit":
            audit_entry, result_payload = _format_emit_result(
                sys_code=sys_code,
                op_code=op_code,
                idem_key=str(idem_key or ""),
                attempt=attempt,
                res=io_res,
            )
        else:
            audit_entry, result_payload = _format_fetch_result(
                sys_code=sys_code,
                op_code=op_code,
                attempt=attempt,
                effective_dry_run=effective_dry_run,
                res=io_res,
            )
        step.history = [*existing_history, audit_entry]
        if not result_payload.get("ok", True):
            _fail_connector_step(run, step, plan, rows, spec, result_payload)
            return
        completed(run, step, spec, plan, rows, result_payload)


async def drive(code, ontology_id, *, ancestors=()):
    """Only dispatch this flow's committed action; the worker resumes the durable cursor later."""
    from app.modules.integration.execution import dispatch_run

    sessions = scoped_sessions(ontology_id)
    for _ in range(70):
        try:
            async with sessions() as session, session.begin():
                if isinstance(getattr(session, "info", None), dict):
                    session.info["automation_defer_connector"] = True
                result = await advance(session, code)
                origin = await session.scalar(select(AutomationRun.origin).where(AutomationRun.code == code)) if not result else None
            if not result:
                parent = (origin or {}).get("parentRunId")
                # A separately confirmed child wakes its join after commit; nested driving already owns that join.
                if parent and parent not in (*ancestors, code):
                    await drive(parent, ontology_id, ancestors=(*ancestors, code))
                return
            if result.get("function"):
                async with sessions() as session, session.begin():
                    await execute_function(session, code, result["function"])
            if result.get("connector"):
                await execute_deferred_connector(code, result["connector"], ontology_id)
            if result.get("children"):
                await asyncio.gather(*(drive(child, ontology_id, ancestors=(*ancestors, code)) for child in result["children"]))
            if result.get("job"):
                from app.modules.functions import jobs

                await jobs.dispatch(result["job"], ontology_id, query_only=result.get("queryOnly", False))
                return
            if result.get("dispatch"):
                await dispatch_run(result["dispatch"], ontology_id)
            await asyncio.sleep(0)
        except Exception as exc:
            # Driver/network exception text can contain credentials; durable state is the recovery point.
            frames = " > ".join(f"{frame.name}:{frame.lineno}" for frame in traceback.extract_tb(exc.__traceback__))
            logger.error("Automation drive interrupted for %s (%s) at %s", code, type(exc).__name__, frames)
            return


async def _preflight_action(session, action):
    action._automation_deadline = None
    action._automation_context = None
    review = getattr(action, "review_snapshot", None)
    provenance = review.get("automation") if isinstance(review, dict) else None
    linked = (
        list(
            await session.scalars(
                select(AutomationStepRun).where(AutomationStepRun.action_run_id == action.id).limit(2)
            )
        )
        if getattr(action, "id", None)
        else []
    )
    if not linked and not provenance:
        return
    if len(linked) != 1 or not isinstance(provenance, dict):
        raise Conflict("流程动作缺少唯一的真实步骤关联，未发送动作", code="AUTOMATION_STEP_CHANGED")
    step = linked[0]
    run = await session.get(AutomationRun, step.run_id)
    expected = (
        {"runId": run.code, "stepId": step.step_key, "phase": step.phase, "version": run.version}
        if run
        else None
    )
    if (
        run is None
        or provenance != expected
        or run.cursor != step.step_key
        or run.phase != step.phase
        or step.kind != "action"
        or run.ontology_id != action.ontology_id
        or step.ontology_id != run.ontology_id
    ):
        raise Conflict("流程步骤或固定版本不匹配，未发送动作", code="AUTOMATION_STEP_CHANGED")
    if run.state not in ACTIVE or run.state == "cancel_requested":
        raise Conflict("流程已停止或等待人工处置，未发送动作", code="AUTOMATION_NOT_RUNNING")
    if not isinstance(run.definition, dict) or not isinstance(run.origin, dict):
        raise Conflict("冻结流程与来源无法核验", code="AUTOMATION_STEP_CHANGED")
    from app.modules.automation.models import Automation

    current = await session.get(Automation, run.automation_id)
    frozen = {key: value for key, value in run.definition.items() if key != "code"}
    if (
        current is None
        or not current.enabled
        or current.version != run.version
        or json.dumps(current.definition, sort_keys=True) != json.dumps(frozen, sort_keys=True)
    ):
        raise Conflict("流程固定定义已变化或停用，未发送动作", code="AUTOMATION_VERSION_CHANGED")
    plan, rows = plan_of(run), await step_rows(session, run)
    context = context_of(run, rows)
    spec = next((item for item in plan.steps if item.id == step.step_key), None)
    call = spec if spec and step.phase == "forward" else spec.compensation if spec else None
    if (
        call is None
        or step.phase == "forward"
        and spec.kind != "action"
        or call.target != action.action_type_code
        or call.version != action.type_version
    ):
        raise Conflict("动作与冻结步骤合同不一致", code="AUTOMATION_STEP_CHANGED")
    if step.phase == "forward":
        cursor = plan.steps[0].id
        while cursor and cursor != step.step_key:
            prior_spec = next(item for item in plan.steps if item.id == cursor)
            prior = rows.get(("forward", cursor))
            if prior is None or prior.state != "succeeded" or prior.kind != prior_spec.kind:
                raise Conflict("流程前置步骤尚未成功，未发送动作", code="AUTOMATION_STEP_CHANGED")
            await verify_function_result(session, run, prior, prior_spec)
            if prior_spec.kind == "approval":
                from app.modules.automation.approvals import state_of

                approval, result = state_of(prior) or {}, prior.result or {}
                if (result.get("decision") != "approve" or result.get("approved") is not True
                        or not approval.get("assigneeId") or result.get("decidedBy") != approval["assigneeId"]):
                    raise Conflict("原人工审批回执不可核验，未发送动作", code="AUTOMATION_APPROVAL_EVIDENCE")
            decision = True
            if prior_spec.kind == "branch":
                decision = matches(prior_spec.condition, context)
                if not isinstance(prior.result, dict) or prior.result.get("matched") is not decision:
                    raise Conflict("流程分支与冻结输入不一致", code="AUTOMATION_STEP_CHANGED")
            cursor = next_step(plan, prior_spec, decision)
        if cursor != step.step_key:
            raise Conflict("当前步骤不在冻结输入对应的执行路径上", code="AUTOMATION_STEP_CHANGED")
    elif step.phase != "compensation" or rows[("forward", step.step_key)].state != "succeeded":
        raise Conflict("补偿缺少已成功的原步骤与显式合同", code="AUTOMATION_STEP_CHANGED")
    else:
        for prior_spec in plan.steps:
            prior = rows[("forward", prior_spec.id)]
            if prior.state == "succeeded":
                await verify_function_result(session, run, prior, prior_spec)
            if prior_spec.id == step.step_key:
                break
    obj_id = resolve(call.object_id, context)
    params = {key: resolve(binding, context) for key, binding in call.params.items()}
    expected_inputs = {"objectId": str(obj_id), "params": params}
    if json.dumps(step.inputs, sort_keys=True) != json.dumps(expected_inputs, sort_keys=True):
        raise Conflict("步骤实际输入与冻结绑定不一致", code="AUTOMATION_STEP_CHANGED")
    from app.modules.action.checker import structured_params
    from app.modules.integration.action_edits import execution_definition, resolved_params

    definition = await execution_definition(session, action)
    if action.obj_kind != definition.get("targetKind") or action.obj_id != str(obj_id):
        raise Conflict("动作目标与冻结步骤绑定不一致", code="AUTOMATION_STEP_CHANGED")
    actual = structured_params(action.params if action.params is not None else action.params_text)
    user = await execution_actor(session, run)
    if json.dumps(actual, sort_keys=True) != json.dumps(params, sort_keys=True):
        calculated = await resolved_params(session, user, definition, params)
        if json.dumps(actual, sort_keys=True) != json.dumps(calculated, sort_keys=True):
            raise Conflict("动作参数与冻结步骤绑定不一致", code="AUTOMATION_STEP_CHANGED")
    if run.phase == "forward":
        expected_expiry = (
            run.started_at + timedelta(seconds=plan.validity_seconds) if plan.validity_seconds else None
        )
        if run.origin.get("parentRunId"):
            parent = await session.scalar(select(AutomationRun).where(AutomationRun.code == run.origin["parentRunId"]))
            if parent is None:
                raise Conflict("父流程不存在", code="AUTOMATION_PARENT_MISSING")
            if parent.expires_at is not None:
                expected_expiry = min(expected_expiry, parent.expires_at) if expected_expiry else parent.expires_at
        if run.expires_at != expected_expiry:
            raise Conflict("流程截止时间与冻结合同不一致", code="AUTOMATION_STEP_CHANGED")
        check_flow_deadline(run.expires_at)
        action._automation_deadline = run.expires_at
    if action.created_by != run.actor:
        raise Conflict("流程动作执行身份不一致", code="AUTOMATION_ACTOR_CHANGED")
    action._automation_context = {"run": run, "step": step, "plan": plan, "context": context, "user": user}
    return user


async def preflight_action(session, action):
    try:
        return await _preflight_action(session, action)
    except (ValueError, TypeError, KeyError) as exc:
        raise Conflict("冻结流程或步骤输入无法核验，未发送动作", code="AUTOMATION_STEP_CHANGED") from exc
