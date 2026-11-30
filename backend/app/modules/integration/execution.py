"""Durable action dispatch. A committed claim precedes every external POST."""

import hashlib
import json
import logging
import time
import uuid

import httpx
from pydantic import ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select

from app.common.auth import check_func
from app.contracts.actions import ReconcileOutcome, ReconcileResult, SubmitResult, SubmitStatus
from app.core import clock
from app.core.errors import AppError, Conflict
from app.core.schema import ApiModel
from app.jobs.scope import scoped_sessions, workspace_dispatch, workspace_ids
from app.modules.action.checker import DatabaseSubmissionChecker, structured_params
from app.modules.biz import governance as _governance  # noqa: F401
from app.modules.dynamic.models import ActionRun, ActionStatus
from app.modules.integration.action_edits import business_edits, execution_definition, target_access
from app.modules.integration.adapters import get_adapter, tls_verify
from app.modules.integration.models import NO_AUTH, CallKind, CallResult, ExtSystem, WritebackCall
from app.modules.integration.reconcile import DatabaseReconcileScheduler, lock_run, resolved, to_manual
from app.modules.integration.signing import SigningSecretInvalid, encode_body, resolve_secret, signed_headers
from app.modules.machine.principal import actor_of, resolve_actor

QUEUED = "ACTION_DISPATCH_QUEUED"
CLAIMED = "ACTION_DISPATCH_CLAIMED"
UNKNOWN_TOPIC = "action.outcome_unknown"
logger = logging.getLogger(__name__)
EXPIRED_CODES = frozenset({"RULE_ACTION_EXPIRED", "AUTOMATION_EXPIRED"})


def standard_event_contract(definition):
    """Canonical published event/subscription contract; unrelated workspace revisions are not inputs."""
    digest = hashlib.sha256(json.dumps(definition, sort_keys=True, ensure_ascii=False,
                                       separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return {"id": definition["id"], "api": definition["api"], "version": definition["version"], "digest": digest}


async def unknown_event_contract(session):
    from sqlalchemy import or_

    from app.contracts.actions import EVENT_ACTION_OUTCOME_UNKNOWN
    from app.modules.action.models import TypeStatus
    from app.modules.event.models import EventType
    from app.modules.event.sections import event_def

    rows = list(await session.scalars(select(EventType).where(or_(
        EventType.code == EVENT_ACTION_OUTCOME_UNKNOWN, EventType.api == EVENT_ACTION_OUTCOME_UNKNOWN
    )).with_for_update(read=True).execution_options(populate_existing=True)))
    if len(rows) != 1 or rows[0].status != TypeStatus.published or rows[0].retired_release_id is not None:
        raise AppError("原标准未知事件合同不可用，需人工核查", code="ACTION_UNKNOWN_EVENT_CONTRACT_UNAVAILABLE", status_code=409)
    definition = event_def(rows[0])
    if (definition.get("api") != EVENT_ACTION_OUTCOME_UNKNOWN or definition.get("source") != "动作"
            or definition.get("objectApi") != "ActionRun" or definition.get("objKind")):
        raise AppError("标准未知事件的平台上下文合同不可用", code="ACTION_UNKNOWN_EVENT_CONTRACT_UNAVAILABLE", status_code=409)
    return standard_event_contract(definition)


async def retain_unknown_notice(session, run, call):
    """Persist the actual attempted-write fact and its notice in the same receipt transaction."""
    from app.common.outbox import OutboxEvent, emit
    from app.contracts.actions import EVENT_ACTION_OUTCOME_UNKNOWN
    from app.modules.event.models import Event

    if (call.attempt < 1 or call.result != CallResult.unknown or call.msg in (QUEUED, CLAIMED)
            or call.idem_key != run.idem_key or call.action_run_id != run.id):
        raise Conflict("缺少真实已提交的未知结果证据", code="ACTION_UNKNOWN_EVIDENCE_REQUIRED")
    event_id = f"dynamic:action_run:{run.ontology_id}:{run.code}:outcome_unknown"
    old = (run.review_snapshot or {}).get("unknownEvent") or {}
    data = {"ontologyId": run.ontology_id, "runId": run.code, "callId": call.code,
            "eventId": event_id, "occurredAt": old.get("occurredAt") or clock.now().isoformat(),
            "elapsedMs": call.elapsed_ms,
            "typeVersion": run.type_version}
    run.review_snapshot = {**(run.review_snapshot or {}), "unknownEvent": {**data, "state": "pending"}}
    try:
        # Flush the external truth before this savepoint; even an outbox/event error cannot undo it.
        async with session.begin_nested():
            existing = await session.scalar(select(OutboxEvent).where(OutboxEvent.event_id == event_id))
            if existing is not None:
                run.review_snapshot = {**(run.review_snapshot or {}), "unknownEvent": {
                    **existing.payload,
                    "state": "applied" if existing.dispatched_at else "failed" if existing.last_error else "pending",
                    **({"errorCode": existing.last_error} if existing.last_error else {}),
                }}
                return existing
            # Legacy notices remain immutable; never replay their subscribers or occurrence time.
            previous = await session.scalar(select(Event.code).where(
                Event.source == "dynamic", Event.producer_object_type == "ActionRun", Event.object_id == run.code,
                Event.producer_type == EVENT_ACTION_OUTCOME_UNKNOWN, Event.is_seed.is_(False),
                Event.ingested_at.is_not(None)).limit(1))
            if not previous:
                if old.get("eventId"):
                    if not isinstance(old.get("eventContract"), dict):
                        raise Conflict("原未知事实没有保留标准事件合同，不能借当前定义补发",
                                       code="ACTION_UNKNOWN_EVENT_CONTRACT_UNAVAILABLE")
                    data["eventContract"] = old["eventContract"]
                else:
                    data["eventContract"] = await unknown_event_contract(session)
                run.review_snapshot = {**(run.review_snapshot or {}), "unknownEvent": {**data, "state": "pending"}}
            row = await emit(session, UNKNOWN_TOPIC, data, event_id=event_id)
            if previous:
                row.dispatched_at = clock.now()
                run.review_snapshot = {**(run.review_snapshot or {}), "unknownEvent": {
                    **data, "state": "applied", "retainedEventId": previous,
                }}
            return row
    except Exception as exc:
        await session.refresh(run)
        run.review_snapshot = {**(run.review_snapshot or {}), "unknownEvent": {
            **data, "state": "failed",
            "errorCode": exc.code if isinstance(exc, AppError) else "ACTION_UNKNOWN_OUTBOX_FAILED",
        }}
        return None


async def apply_unknown_notice(session, run, *, retry=False):
    """Only reconstruct the original standard event/effects; never call the business adapter."""
    from app.common.outbox import OutboxEvent
    from app.contracts.actions import EVENT_ACTION_OUTCOME_UNKNOWN
    from app.modules.dynamic.repo import ActionRunRepo
    from app.modules.integration.emitter import DatabaseEventEmitter

    marker = (run.review_snapshot or {}).get("unknownEvent") or {}
    if marker.get("state") == "failed" and not retry:
        return False
    row = await session.scalar(select(OutboxEvent).where(
        OutboxEvent.event_id == marker.get("eventId"), OutboxEvent.topic == UNKNOWN_TOPIC
    ).with_for_update())
    if row is None and retry:
        call = await session.scalar(select(WritebackCall).where(
            WritebackCall.action_run_id == run.id, WritebackCall.kind == CallKind.write,
            WritebackCall.code == marker.get("callId")))
        if call is not None:
            row = await retain_unknown_notice(session, run, call)
            marker = (run.review_snapshot or {}).get("unknownEvent") or {}
            if row is None:
                return False
    if row is None:
        raise Conflict("未保留原未知结果事件，不能补造", code="ACTION_UNKNOWN_EVIDENCE_REQUIRED")
    if row.dispatched_at is not None:
        run.review_snapshot = {**(run.review_snapshot or {}), "unknownEvent": {**marker, "state": "applied"}}
        return True
    if row.attempts and not retry:
        return False
    row.attempts += 1
    try:
        async with session.begin_nested():
            if (row.payload.get("runId") != run.code or row.payload.get("ontologyId") != run.ontology_id
                    or row.payload.get("typeVersion") != run.type_version
                    or any(marker.get(key) != row.payload.get(key)
                           for key in ("eventId", "callId", "occurredAt", "elapsedMs", "eventContract"))):
                raise Conflict("原未知结果事件合同不匹配", code="ACTION_UNKNOWN_EVIDENCE_REQUIRED")
            await DatabaseEventEmitter(session).emit(row.event_id, EVENT_ACTION_OUTCOME_UNKNOWN,
                                                    {"actionRunId": run.code})
    except Exception as exc:
        # Only an application code is retained; driver/connector exception text can contain secrets.
        error = exc.code if isinstance(exc, AppError) else "ACTION_UNKNOWN_EVENT_FAILED"
        await session.refresh(run)
        await session.refresh(row)
        row.last_error = error
        run.review_snapshot = {**(run.review_snapshot or {}), "unknownEvent": {
            **marker, "state": "failed", "errorCode": error,
        }}
        await ActionRunRepo(session).add_log(run, at=clock.now(), actor="系统",
            text=f"真实外部结果未知；标准事件待恢复（{error}），仅补发原事件，不重发业务请求")
        return False
    row.dispatched_at, row.last_error = clock.now(), None
    run.review_snapshot = {**(run.review_snapshot or {}), "unknownEvent": {**marker, "state": "applied"}}
    return True


async def dispatch_unknown_notices(ontology_id):
    from app.common.outbox import OutboxEvent

    sessions = scoped_sessions(ontology_id)
    async with sessions() as session:
        codes = list(await session.scalars(select(OutboxEvent.payload["runId"].as_string()).where(
            OutboxEvent.topic == UNKNOWN_TOPIC,
            OutboxEvent.payload["ontologyId"].as_string() == str(ontology_id),
            OutboxEvent.dispatched_at.is_(None), OutboxEvent.attempts == 0,
        ).order_by(OutboxEvent.id).limit(100)))
    for code in codes:
        try:
            await dispatch_unknown_notice(code, ontology_id)
        except Exception:
            logger.error("Unknown notice recovery interrupted for action %s", code)
    return len(codes)


@workspace_dispatch
async def dispatch_unknown_notice(code, ontology_id):
    async with scoped_sessions(ontology_id)() as session, session.begin():
        await apply_unknown_notice(session, await lock_run(session, code))


def check_dispatch_deadlines(rule_deadline=None, flow_deadline=None):
    if rule_deadline is not None and clock.now() >= rule_deadline:
        raise AppError("规则动作已超过配置有效期，未发送或执行外部请求", code="RULE_ACTION_EXPIRED", status_code=409)
    from app.modules.automation.runner import check_flow_deadline
    check_flow_deadline(flow_deadline)


async def reject_before_dispatch(session, run, call, error):
    call.msg, call.result = error.code, CallResult.failed
    run.status, run.fail_reason, run.finished_at = ActionStatus.failed, error.message, clock.now()
    run.unknown_reason = None
    task = await DatabaseReconcileScheduler(session).ensure(run)
    resolved(task, ReconcileOutcome.not_executed.value, "系统")
    from app.modules.dynamic.service import log_alert_action_result
    await log_alert_action_result(session, run, f"关联动作 {run.code} 执行前拒绝：{error.message}", failed=True)


class ExecutionResponse(ApiModel):
    model_config = ConfigDict(extra="forbid")
    status: SubmitStatus
    receipt_id: str | None = Field(default=None, max_length=128)
    reason: str | None = Field(default=None, max_length=512)
    code: str | None = Field(default=None, max_length=128)

    @field_validator("receipt_id", "reason", "code")
    @classmethod
    def safe_text(cls, value):
        if value is not None and any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError("Response text cannot contain control characters")
        return value


async def criteria_user(session, user, run):
    """提交条件属于提交人：已确认的记录由审批人/执行器推进时，按确认人身份复核条件。
    审批人自身的功能、对象与操作权限仍由 preflight 的其余步骤按当前身份校验；确认人失效时阻断。"""
    confirmer = getattr(run, "confirmer", None)
    if not getattr(run, "confirmed_at", None) or not isinstance(confirmer, str) or confirmer in ("", user.id):
        return user
    from app.common.auth import resolve_user

    return await resolve_user(session, confirmer)


async def http_object_values(session, user, run, definition):
    from datetime import date, datetime
    from decimal import Decimal
    from enum import Enum

    from app.common.object_identity import property_column
    from app.modules.functions.runtime import json_value
    from app.modules.integration.action_edits import existing_row, object_binding, object_operation
    from app.modules.qa.object_source import check_object_read

    mapping = definition.get("httpMapping") or {}
    fields = {row["source"][7:] for row in mapping.get("request", []) if isinstance(row.get("source"), str) and row["source"].startswith("object.")}
    if not fields:
        return {}
    if not run.obj_kind or not run.obj_id or run.obj_kind != definition.get("targetKind"):
        raise AppError("HTTP 对象字段需要已授权的动作目标", code="ACTION_HTTP_MAPPING_INVALID", status_code=422)
    check_object_read(user)
    obj, governed = await object_binding(session, run.obj_kind)
    await object_operation(session, user, obj, definition)
    row = await existing_row(session, user, obj, governed, run.obj_id)
    values = {}
    for field in fields:
        props = [p for p in obj.properties if p.api_name == field]
        column = property_column(props[0], governed) if len(props) == 1 else None
        if column is None or any(
            (p.source_column if governed.storage_kind == "mirror"
             else p.backing_column or p.source_column) == column.name
            and (p.is_sensitive or p.visibility == "hidden" or p.transform)
            for p in obj.properties
        ):
            raise AppError("HTTP 映射引用了不可读取的对象属性", code="ACTION_HTTP_MAPPING_INVALID", status_code=422)
        from app.modules.governance.policy import enforce
        from app.modules.static.lineage import identity
        await enforce(session, user, [identity("property", obj.code, field)], "external", unmasked=True)
        value = row[column.name]
        if isinstance(value, Enum):
            value = value.value
        if isinstance(value, (date, datetime)):
            value = value.isoformat()
        elif isinstance(value, Decimal):
            value = str(value)
        values[field] = value
    return json_value(values)


async def preflight(session, user, run, *, review: dict | None = None, pending_overlay=None):
    from app.common.source_read import capture, snapshot

    with capture(session):
        definition = await _preflight(session, user, run, review=review, pending_overlay=pending_overlay)
        source_read = snapshot(session)
    values = dict(getattr(run, "review_snapshot", None) or {})
    values.pop("sourceRead", None)
    if source_read:
        values["sourceRead"] = source_read
    run.review_snapshot = values
    return definition


async def _preflight(session, user, run, *, review: dict | None = None, pending_overlay=None):
    check_func(user, "action-center", "manage")
    from app.modules.qa import workbench_actions
    await workbench_actions.preflight(session, run)
    from app.modules.automation.runner import preflight_action
    await preflight_action(session, run)
    from app.modules.qa.task_actions import preflight_task_action
    await preflight_task_action(session, run)
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity
    session.info["data_purpose"] = getattr(run, "data_purpose", session.info.get("data_purpose"))
    await enforce(session, user, [identity("action", run.action_type_code)], "execute")
    definition = await execution_definition(session, run)
    from app.modules.governance.source_write import preflight as source_write_policy
    await source_write_policy(session, user, run, definition)
    if definition.get("sysId"):
        await enforce(session, user, [identity("action", run.action_type_code),
            identity("external", definition["sysId"])], "external", unmasked=True)
        if definition.get("httpEndpointId"):
            await enforce(session, user, [identity("endpoint", definition["sysId"], definition["httpEndpointId"])], "external", unmasked=True)
    from app.modules.functions.invocations import invocation_origin
    from app.modules.integration.action_edits import resolved_params

    with invocation_origin(session, {"kind": "action", "runId": run.code,
            "actionId": run.action_type_code, "phase": "execute"}):
        run.params = await resolved_params(
            session,
            user,
            definition,
            structured_params(run.params if run.params is not None else run.params_text),
        )
    from app.modules.integration.http_mapping import validate_mapping
    if definition.get("httpEndpointId"):
        from app.modules.integration.http_endpoints import validate_endpoint_params
        validate_endpoint_params(definition.get("httpMapping"), {p["api"] for p in definition["params"]})
    validate_mapping(definition.get("httpMapping"), {p["api"] for p in definition["params"]})
    if definition.get("httpMapping"):
        required_params = {p["api"] for p in definition.get("params", []) if p.get("required", True)}
        for row in definition["httpMapping"]["request"]:
            if (
                isinstance(row.get("source"), str)
                and row["source"].startswith("params.")
                and row["source"][7:] not in run.params
                and row["source"][7:] in required_params
            ):
                raise AppError("HTTP 请求映射缺少参数值", code="ACTION_HTTP_MAPPING_INVALID", status_code=422)
    target = await target_access(session, user, run, definition)
    if pending_overlay is not None:
        run._pending_target = target
    run._http_object_values = await http_object_values(session, user, run, definition)
    checker = DatabaseSubmissionChecker(session, await criteria_user(session, user, run))
    result = await checker.run(
        definition,
        {"objKind": run.obj_kind, "objId": run.obj_id, "params": run.params, "actionRunId": run.code},
    )
    failed = result["failed"]
    if failed:
        raise AppError(
            "动作参数或提交条件未通过",
            code="SUBMISSION_CRITERIA_FAILED",
            status_code=422,
            details={"failed": failed},
        )
    from app.modules.integration.http_lifecycle import prepare as prepare_http_lifecycle
    run._http_lifecycle = await prepare_http_lifecycle(session, user, run, definition, pending_overlay=pending_overlay)
    await business_edits(session, user, run, definition, pending_overlay=pending_overlay)
    from app.modules.integration.action_effects import preflight_effects

    await preflight_effects(session, user, run, definition)
    check_dispatch_deadlines(flow_deadline=getattr(run, "_automation_deadline", None))
    if review is not None:
        from app.modules.integration.action_edits import declared_writeback

        review.update(
            humanChecks=result.get("humanChecks", []),
            declaredEdits=await declared_writeback(session, definition),
        )
    return definition


def submit_adapter(system, definition):
    allowed = system.action_authorizations
    entry = allowed.get(definition["id"]) if isinstance(allowed, dict) else None
    if allowed is not None:
        details = {"systemId": system.code, "actionId": definition["id"], "field": "actionAuthorizations"}
        if not isinstance(entry, dict):
            raise AppError(
                "此外部系统未授权该动作，请在外部系统“动作授权”中选择已发布动作和允许路径后保存",
                code="ACTION_EXECUTOR_NOT_AUTHORIZED", status_code=403, details=details,
            )
        if entry.get("version") != definition.get("version"):
            raise AppError(
                f"动作执行授权版本已过期（已授权 {entry.get('version')}，当前动作 {definition.get('version')}），请在外部系统“动作授权”中重新勾选当前版本并保存",
                code="ACTION_EXECUTOR_AUTHORIZATION_VERSION_MISMATCH", status_code=409,
                details={**details, "expectedVersion": definition.get("version"), "authorizedVersion": entry.get("version"), "currentVersion": definition.get("version")},
            )
    try:
        adapter = get_adapter(system, "submit")
    except AppError as error:
        if error.code == "INTEGRATION_TLS_CONFIG_INVALID":
            raise
        raise AppError(
            error.message, code="ACTION_EXECUTOR_UNAVAILABLE", status_code=503
        ) from error
    paths = set(adapter.config.submit_paths) | ({adapter.config.submit_path} if adapter.config.submit_path else set())
    if allowed is None and definition["id"] not in adapter.config.actions:
        raise AppError(
            "动作不在部署执行授权白名单，请联系管理员配置该动作的执行授权", code="ACTION_EXECUTOR_NOT_AUTHORIZED", status_code=403,
            details={"systemId": system.code, "actionId": definition["id"], "field": "actions"},
        )
    if allowed is not None and entry.get("path") not in paths:
        raise AppError(
            "动作授权路径已不在部署白名单，请联系管理员核对路径，并在外部系统“动作授权”中重新选择允许路径",
            code="ACTION_EXECUTOR_AUTHORIZATION_PATH_MISMATCH", status_code=409,
            details={"systemId": system.code, "actionId": definition["id"], "field": "actionAuthorizations.path"},
        )
    if allowed is not None:
        adapter.config.submit_path = entry["path"]
        adapter.path("submit")
    if definition.get("httpEndpointId"):
        from app.modules.integration.http_endpoints import require_selected_endpoint
        endpoint = require_selected_endpoint(system, definition["httpEndpointId"], definition.get("endpoint"), definition.get("httpMapping"), {p["api"] for p in definition.get("params", [])})
        if endpoint.path != adapter.path("submit"):
            raise AppError("所选接口路径与动作授权路径不一致，请在外部系统“动作授权”中核对允许路径", code="ACTION_EXECUTOR_AUTHORIZATION_PATH_MISMATCH", status_code=409, details={"field": "actionAuthorizations.path"})
    # The external system must explicitly implement our stable header contract.
    if not system.idempotent or system.idem_header.lower() != "idempotency-key":
        raise AppError(
            "真实执行要求外部系统支持 Idempotency-Key 去重",
            code="ACTION_EXECUTOR_UNAVAILABLE",
            status_code=503,
        )
    return adapter


def submit_method(system, definition):
    if not definition.get("httpEndpointId"):
        return "POST"
    from app.modules.integration.http_endpoints import require_selected_endpoint
    endpoint = require_selected_endpoint(system, definition["httpEndpointId"], definition.get("endpoint"), definition.get("httpMapping"), {p["api"] for p in definition.get("params", [])})
    return endpoint.method


def _mcp_op_candidates(definition: dict) -> list[str]:
    candidates: list[str] = []
    for raw in (definition.get("httpEndpointId"), definition.get("endpoint"), definition.get("api"), definition.get("id")):
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip()
        if not cleaned or cleaned in ("—", "-"):
            continue
        candidates.append(cleaned)
        if cleaned.startswith("mcp://"):
            tail = cleaned[6:].strip("/")
            if "/" in tail:
                candidates.append(tail.rsplit("/", 1)[-1])
            else:
                candidates.append(tail)
        elif cleaned.startswith("mcp:"):
            candidates.append(cleaned[4:].strip())
        elif " " in cleaned:
            candidates.append(cleaned.split(" ", 1)[1].strip().lstrip("/"))
        elif cleaned.startswith("/"):
            candidates.append(cleaned.lstrip("/"))
    return list(dict.fromkeys(c for c in candidates if c))


async def resolve_mcp_action_operation(session, system, definition):
    """Resolve an active `ExtOperation(purpose='action')` on an `mcp_client` ExtSystem for an ActionType."""
    from app.modules.integration.models import ExtSystemStatus
    from app.modules.integration.protocol_transports import ExtOperation

    if getattr(system, "status", None) == ExtSystemStatus.disabled:
        raise AppError("外部 MCP 系统已停用", code="ACTION_EXECUTOR_UNAVAILABLE", status_code=503)
    ops = list(
        await session.scalars(
            select(ExtOperation).where(
                ExtOperation.ontology_id == system.ontology_id,
                ExtOperation.sys_id == system.id,
                ExtOperation.purpose == "action",
                ExtOperation.status == "active",
            ).order_by(ExtOperation.id.asc())
        )
    )
    if not ops:
        raise AppError(
            "外部 MCP 系统尚未导入可用的 action 工具，请先发现并导入目的为 action 的 MCP 工具",
            code="ACTION_EXECUTOR_UNAVAILABLE",
            status_code=503,
        )
    for cand in _mcp_op_candidates(definition):
        for op in ops:
            mcp_tool = str((op.protocol_op_json or {}).get("mcpTool") or "").strip()
            if cand == op.code or (mcp_tool and cand == mcp_tool):
                return op
    endpoint_val = str(definition.get("endpoint") or "").strip()
    if len(ops) == 1 and not definition.get("httpEndpointId") and endpoint_val in ("", "—", "-"):
        return ops[0]
    raise AppError(
        "未在外部 MCP 系统找到匹配的已导入 action 工具，请核对动作写回端点或工具编码",
        code="ACTION_EXECUTOR_UNAVAILABLE",
        status_code=503,
    )


class DatabaseActionSubmitter:
    def __init__(self, session, user):
        self.session, self.user = session, user

    async def submit(self, action_run_id, idempotency_key):
        # Do not refresh here: the caller has just changed the locked run to executing.
        run = await self.session.scalar(
            select(ActionRun).where(ActionRun.code == action_run_id).with_for_update()
        )
        if run is None or run.idem_key != idempotency_key or run.status != ActionStatus.executing:
            raise Conflict("执行记录或幂等状态不匹配", code="STATE_INVALID")
        definition = await preflight(self.session, self.user, run)
        if not run.sys_code:
            return SubmitResult(SubmitStatus.SUCCESS, code="INTERNAL", elapsed_ms=0)
        system = await self.session.scalar(select(ExtSystem).where(ExtSystem.code == run.sys_code))
        if system is None:
            raise AppError("外部系统不存在", code="ACTION_EXECUTOR_UNAVAILABLE", status_code=503)
        if system.endpoint.startswith('database://'):
            from app.modules.integration.source_database import prepare
            if definition.get('httpEndpointId') or definition.get('httpMapping'):
                raise AppError('数据库通道使用独立字段授权，不接受HTTP接口映射', code='SOURCE_WRITE_NOT_AUTHORIZED', status_code=422)
            database_plan = await prepare(self.session, system, run, user=self.user)
            method, target_url = 'SQL', database_plan.path
        elif getattr(system, "protocol", "http_rest") == "mcp_client":
            mcp_op = await resolve_mcp_action_operation(self.session, system, definition)
            method, target_url = "MCP", f"mcp://{system.code}/{mcp_op.code}"
        else:
            adapter = submit_adapter(system, definition)
            method = submit_method(system, definition)
            target_url = adapter.url(adapter.path('submit'))
        if len(target_url) > 255:
            raise AppError(
                "真实执行地址超过调用账本长度限制", code="ACTION_EXECUTOR_UNAVAILABLE", status_code=503
            )
        old = await self.session.scalar(
            select(WritebackCall).where(
                WritebackCall.action_run_id == run.id, WritebackCall.kind == CallKind.write
            )
        )
        if old is not None:
            raise Conflict("该执行记录已提交，不能再次排队", code="IDEMPOTENCY_CONFLICT")
        run.params = structured_params(run.params if run.params is not None else run.params_text)
        self.session.add(
            WritebackCall(
                code=f"EXEC-{uuid.uuid4().hex}",
                sys_id=system.id,
                action_run_id=run.id,
                kind=CallKind.write,
                at=clock.now(),
                op_name=run.action_name,
                target_label=run.obj_label or run.code,
                method=method,
                path=target_url,
                idem_key=run.idem_key,
                elapsed_ms=0,
                http_status=None,
                result=CallResult.unknown,
                attempt=0,
                actor=actor_of(self.user),
                msg=QUEUED,
            )
        )
        await self.session.flush()
        await DatabaseReconcileScheduler(self.session).ensure(run)
        return SubmitResult(
            SubmitStatus.UNKNOWN,
            reason="已持久排队，尚未调用外部系统；等待执行器处理",
            code="QUEUED",
            elapsed_ms=0,
        )


async def queued_call(session, run_id):
    return await session.scalar(
        select(WritebackCall).where(
            WritebackCall.action_run_id == run_id,
            WritebackCall.kind == CallKind.write,
            WritebackCall.msg == QUEUED,
        )
    )


async def dispatch_phase(session, run):
    """A committed queued/claimed attempt is distinct from an externally unknown result."""
    from sqlalchemy import or_

    from app.modules.integration.models import ReconcileTask
    if run.status != ActionStatus.unknown:
        return None
    msg = await session.scalar(select(WritebackCall.msg).outerjoin(
        ReconcileTask, ReconcileTask.action_run_id == WritebackCall.action_run_id,
    ).where(WritebackCall.action_run_id == run.id, WritebackCall.kind == CallKind.write,
        WritebackCall.msg.in_((QUEUED, CLAIMED)),
        or_(WritebackCall.msg == QUEUED, ReconcileTask.manual.is_not(True))).limit(1))
    return {QUEUED: "queued", CLAIMED: "claimed"}.get(msg)


@workspace_dispatch
async def dispatch_one(call_id, ontology_id: int):
    sessions = scoped_sessions(ontology_id)
    # Claim in its own committed transaction. A restart never repeats a claimed POST.
    async with sessions() as session, session.begin():
        code = await session.scalar(
            select(ActionRun.code)
            .join(WritebackCall, WritebackCall.action_run_id == ActionRun.id)
            .where(WritebackCall.id == call_id)
        )
        if not code:
            return
        from app.modules.qa.task_actions import lock_task_origin
        visible = await session.scalar(select(ActionRun).where(ActionRun.code == code))
        if visible is None:
            return
        from app.modules.qa import workbench_actions
        await workbench_actions.lock_origin(session, visible)
        await lock_task_origin(session, visible)
        run = await lock_run(session, code)
        call = await session.get(WritebackCall, call_id, with_for_update=True)
        if call.msg != QUEUED or run.status != ActionStatus.unknown:
            return
        database_plan = None
        mcp_plan = None
        pending_overlay = {}
        try:
            user = await resolve_actor(session, call.actor)
            from app.modules.dynamic.rule_dispatch_guard import validate_rule_dispatch
            deadline = await validate_rule_dispatch(session, user, run)
            definition = await preflight(session, user, run, pending_overlay=pending_overlay)
            flow_deadline = getattr(run, "_automation_deadline", None)
            system = await session.get(ExtSystem, call.sys_id)
            if system.endpoint.startswith('database://'):
                from app.modules.integration.source_database import prepare
                database_plan = await prepare(session, system, run, user=user)
                database_plan.rule_deadline, database_plan.flow_deadline = deadline, flow_deadline
                if call.path != database_plan.path or call.method != 'SQL' or call.idem_key != run.idem_key:
                    raise Conflict('排队后的数据库授权已变化', code='ACTION_DISPATCH_CONFIG_CHANGED')
                if run._pending_target is not None:
                    from app.modules.integration.action_edits import capture_pending_fields

                    obj, governed, row = run._pending_target
                    capture_pending_fields(pending_overlay, obj, governed, run.obj_id, row, database_plan.values)
            elif getattr(system, "protocol", "http_rest") == "mcp_client":
                from types import SimpleNamespace
                from app.modules.models.adapters import redact_sensitive_payload, render_template

                mcp_op = await resolve_mcp_action_operation(session, system, definition)
                expected_path = f"mcp://{system.code}/{mcp_op.code}"
                if call.path != expected_path or call.method != "MCP" or call.idem_key != run.idem_key:
                    raise Conflict("排队后的 MCP 执行配置已变更", code="ACTION_DISPATCH_CONFIG_CHANGED")
                base_inputs = dict(run.params or {})
                if mcp_op.request_mapping is not None:
                    rendered = render_template(
                        mcp_op.request_mapping,
                        {
                            "input": base_inputs,
                            "params": base_inputs,
                            "object": getattr(run, "_http_object_values", None) or {},
                            "objKind": run.obj_kind,
                            "objId": run.obj_id,
                            "idemKey": run.idem_key,
                            "actionRunId": run.code,
                        },
                    )
                    mcp_inputs = rendered if isinstance(rendered, dict) else {"input": rendered}
                else:
                    mcp_inputs = base_inputs
                if getattr(system, "data_boundary", "internal_only") == "external_cloud":
                    mcp_inputs, _ = redact_sensitive_payload(mcp_inputs)
                mcp_plan = {
                    "run_code": run.code,
                    "system": SimpleNamespace(
                        id=system.id,
                        code=system.code,
                        endpoint=system.endpoint,
                        auth_type=system.auth_type,
                        protocol="mcp_client",
                        protocol_config_json=dict(getattr(system, "protocol_config_json", None) or {}),
                        auth_cipher=getattr(system, "auth_cipher", None),
                        network_allowlist_json=list(getattr(system, "network_allowlist_json", None) or []),
                        data_boundary=getattr(system, "data_boundary", "internal_only"),
                        timeout_ms=system.timeout_ms,
                    ),
                    "op": SimpleNamespace(
                        id=mcp_op.id,
                        code=mcp_op.code,
                        purpose=mcp_op.purpose,
                        protocol_op_json=dict(mcp_op.protocol_op_json or {}),
                        timeout_ms=mcp_op.timeout_ms or system.timeout_ms or 8000,
                    ),
                    "inputs": mcp_inputs,
                }
            else:
                adapter = submit_adapter(system, definition)
                verify = adapter.verify
                if call.path != adapter.url(adapter.path('submit')) or call.method != submit_method(system, definition) or call.idem_key != run.idem_key:
                    raise Conflict("排队后的执行配置已变更", code="ACTION_DISPATCH_CONFIG_CHANGED")
                try:
                    secret = resolve_secret(adapter.config.signing_secret)
                except SigningSecretInvalid as exc:
                    raise AppError("外部执行签名密钥不可用", code=str(exc), status_code=503) from None
            check_dispatch_deadlines(deadline, flow_deadline)
        except AppError as exc:
            await reject_before_dispatch(session, run, call, exc)
            return
        payload = {
            "ontologyId": ontology_id,
            "actionRunId": run.code,
            "actionType": definition["api"],
            "typeVersion": run.type_version,
            "idemKey": run.idem_key,
            "objKind": run.obj_kind,
            "objId": run.obj_id,
            "params": run.params,
        }
        from app.modules.integration.action_edits import declared_writeback
        from app.modules.integration.http_mapping import request_body

        declared = await declared_writeback(session, definition)
        if declared:  # 自然语言编辑/副作用：声明由外部系统承担，本地不执行（status=external/declared）
            payload["declaredEdits"] = declared
        optional_params = {p["api"] for p in definition.get("params", []) if not p.get("required", True)}
        payload = request_body(
            definition.get("httpMapping"),
            payload,
            run._http_object_values,
            optional_params=optional_params,
        )
        http_lifecycle = run._http_lifecycle
        if http_lifecycle is not None:
            from app.modules.integration.http_lifecycle import REQUEST_FIELD
            payload[REQUEST_FIELD] = http_lifecycle
            run.review_snapshot = {**(run.review_snapshot or {}), "httpLifecycle": {
                **http_lifecycle, "requestHash": hashlib.sha256(encode_body(payload)).hexdigest(),
            }}
        mapping = definition.get("httpMapping")
        key = run.idem_key
        try:
            check_dispatch_deadlines(deadline, flow_deadline)
        except AppError as exc:
            await reject_before_dispatch(session, run, call, exc)
            return
        call.msg, call.attempt, call.at = CLAIMED, 1, clock.now()
        if pending_overlay:
            from app.modules.data.models import ExternalCdcSubscription
            object_types = {item["objectType"] for item in pending_overlay.values()}
            subscriptions = {s.object_code: s for s in await session.scalars(select(ExternalCdcSubscription).where(
                ExternalCdcSubscription.ontology_id == ontology_id, ExternalCdcSubscription.object_code.in_(object_types),
                ExternalCdcSubscription.installed.is_(True)))}
            for item in pending_overlay.values():
                sub = subscriptions.get(item["objectType"])
                if sub is not None:
                    cursor = sub.cursor_value or {}
                    item["cdcBefore"] = {"generation": sub.capture.get("generation"), "bindingSignature": sub.binding_signature,
                        "appliedCount": sub.applied_count, "sourceHead": cursor.get("observedSourcePosition") or cursor.get("binlogCursor")}
            call.pending_overlay = list(pending_overlay.values())
    started = time.perf_counter()
    status, response_code, result, lifecycle_receipt = None, None, None, None
    if database_plan is not None:
        from app.modules.integration.source_database import submit as submit_database
        submitted = await submit_database(database_plan)
        result = ExecutionResponse(status=submitted.status, receipt_id=submitted.receipt_id,
                                   reason=submitted.reason, code=submitted.code)
        response_code = submitted.code
    elif mcp_plan is not None:
        from app.modules.integration.protocol_transports import _exec_mcp_client

        try:
            check_dispatch_deadlines(deadline, flow_deadline)
            mcp_res = await _exec_mcp_client(mcp_plan["system"], mcp_plan["op"], mcp_plan["inputs"], delivery_key=key)
            status = 200
            receipt = None
            if isinstance(mcp_res, dict):
                for key_name in ("receiptId", "receipt_id", "id", "ticketId", "orderId", "jobId"):
                    val = mcp_res.get(key_name)
                    if isinstance(val, (str, int)) and str(val).strip():
                        receipt = str(val).strip()[:128]
                        break
            result = ExecutionResponse(
                status=SubmitStatus.SUCCESS,
                receipt_id=receipt or f"mcp:{mcp_plan['run_code']}:{mcp_plan['op'].code}"[:128],
                reason="MCP 外部动作工具执行成功",
                code="MCP_OK",
            )
            response_code = result.code
        except AppError as exc:
            if exc.code in EXPIRED_CODES or exc.code == "MCP_TOOL_ERROR":
                result = ExecutionResponse(status=SubmitStatus.FAILED, reason=exc.message, code=exc.code)
                response_code = exc.code
            else:
                result = ExecutionResponse(
                    status=SubmitStatus.UNKNOWN,
                    reason=f"{exc.message}；只对账，不重发业务写入",
                    code=exc.code,
                )
                response_code = exc.code
        except (httpx.TimeoutException, TimeoutError):
            response_code = "EXTERNAL_TIMEOUT"
            result = ExecutionResponse(status=SubmitStatus.UNKNOWN, reason="外部请求已超时；只对账，不重发业务写入", code=response_code)
        except (httpx.HTTPError, ValidationError, ValueError, TypeError, RecursionError):
            result = ExecutionResponse(
                status=SubmitStatus.UNKNOWN,
                reason="外部 MCP 调用超时、连接失败或响应无法确认；只对账，不重发业务写入",
            )
    else:
        headers = {"Accept": "application/json", "Idempotency-Key": key, "X-Ontology-Id": str(ontology_id)}
        if http_lifecycle is not None and "expectedETag" in http_lifecycle:
            headers["If-Match"] = http_lifecycle["expectedETag"]
        if system.auth_type != NO_AUTH and adapter.config.token:
            headers["Authorization"] = f"Bearer {adapter.config.token.get_secret_value()}"
        # Signed like Webhooks; deliberately no automatic resend here: unknown outcomes go to reconcile_task.
        body = encode_body(payload)
        headers = signed_headers(headers, body, secret)
        try:
            from app.modules.integration.adapters import pin_http_target
            pinned_url, host_header, extensions = await pin_http_target(call.path)
            headers.update(host_header)
            async with httpx.AsyncClient(
                timeout=max(0.1, min(system.timeout_ms / 1000, 60)),
                follow_redirects=False,
                trust_env=False,
                verify=verify,
            ) as client:
                check_dispatch_deadlines(deadline, flow_deadline)
                response = await client.request(call.method, pinned_url, content=body, headers=headers, extensions=extensions)
            status = response.status_code
            lifecycle_conflict = http_lifecycle is not None and status in (409, 412)
            if (not 200 <= status < 300 and not lifecycle_conflict) or len(response.content) > 65_536:
                raise ValueError
            from app.modules.integration.http_mapping import response_body
            response_data = response.json()
            result = ExecutionResponse.model_validate(response_body(mapping, response_data))
            if result.status == SubmitStatus.SUCCESS and not (result.receipt_id and result.receipt_id.strip()):
                raise ValueError
            if http_lifecycle is not None:
                from app.modules.integration.http_lifecycle import response_receipt
                lifecycle_receipt = response_receipt(http_lifecycle, response_data, status, result)
            response_code = result.code
        except AppError as exc:
            if exc.code not in EXPIRED_CODES:
                raise
            result = ExecutionResponse(status=SubmitStatus.FAILED, reason=exc.message, code=exc.code)
            response_code = exc.code
        except (httpx.TimeoutException, TimeoutError):
            response_code = "EXTERNAL_TIMEOUT"
            result = ExecutionResponse(status=SubmitStatus.UNKNOWN, reason="外部请求已超时；只对账，不重发业务写入", code=response_code)
        except (httpx.HTTPError, ValidationError, ValueError, TypeError, RecursionError):
            result = ExecutionResponse(
                status=SubmitStatus.UNKNOWN, reason="外部调用超时、连接失败或响应无法确认；只对账，不重发业务写入"
            )
    elapsed = round((time.perf_counter() - started) * 1000)
    if result.status == SubmitStatus.UNKNOWN:
        # Commit the uncertain external attempt before trying any event or local side effect.
        async with sessions() as session, session.begin():
            run = await lock_run(session, code)
            call = await session.get(WritebackCall, call_id, with_for_update=True)
            call.http_status, call.elapsed_ms = status, elapsed
            call.result, call.msg = CallResult.unknown, result.reason or SubmitStatus.UNKNOWN.value
            run.elapsed_ms, run.result_code, run.unknown_reason = elapsed, response_code, result.reason
            if result.receipt_id:
                run.ext_ref = result.receipt_id
            await DatabaseReconcileScheduler(session).ensure(run)
            await retain_unknown_notice(session, run, call)
        async with sessions() as session, session.begin():
            await apply_unknown_notice(session, await lock_run(session, code))
        return
    # Remote outcome is retained even when applying local edits/events fails.
    async with sessions() as session, session.begin():
        run = await lock_run(session, code)
        call = await session.get(WritebackCall, call_id, with_for_update=True)
        call.http_status, call.elapsed_ms = status, elapsed
        call.result = {
            SubmitStatus.SUCCESS: CallResult.succeeded,
            SubmitStatus.FAILED: CallResult.failed,
            SubmitStatus.UNKNOWN: CallResult.unknown,
        }[result.status]
        call.msg = result.reason or result.status.value
        run.elapsed_ms, run.result_code = elapsed, response_code
        if result.receipt_id:
            run.ext_ref = result.receipt_id
        if lifecycle_receipt is not None:
            from app.modules.integration.http_lifecycle import retain_receipt
            retain_receipt(run, lifecycle_receipt, result.receipt_id)
        if result.status == SubmitStatus.FAILED:
            run.fail_reason = result.reason or result.code or "外部明确返回失败"
        if database_plan is not None and result.status == SubmitStatus.SUCCESS and database_plan.lifecycle_observation:
            from app.modules.admin.repo import insert_audit

            observation = database_plan.lifecycle_observation
            field = database_plan.lifecycle["field"]
            review = dict(run.review_snapshot or {})
            review["sourceLifecycle"] = {"version": database_plan.lifecycle["version"], "field": field,
                "from": observation["before"][field], "to": observation["after"][field],
                "transition": observation["transition"]["id"], "historySource": "CDC"}
            run.review_snapshot = review
            try:
                async with session.begin_nested():
                    await insert_audit(session, actor=f"源数据库动作 {run.code}",
                        action=f"源事务已执行生命周期v{database_plan.lifecycle['version']}迁移 {observation['transition']['id']}",
                        target=f"{run.obj_kind}:{run.obj_id}", ip="")
            except Exception:
                review["sourceLifecycleAudit"] = {"state": "pending", "reason": "源写入已成功，审计须通过CDC或人工核验"}
                run.review_snapshot = review
        task = await DatabaseReconcileScheduler(session).ensure(run)
        outcome = (
            ReconcileOutcome.succeeded
            if result.status == SubmitStatus.SUCCESS
            else ReconcileOutcome.not_executed
        )
        try:
            async with session.begin_nested():
                from app.modules.dynamic.catalog import get_list_catalog
                from app.modules.dynamic.ports import Ports, UnconfiguredAdapters
                from app.modules.dynamic.service import DynamicReconciliationListener
                from app.modules.integration.emitter import DatabaseEventEmitter

                unavailable = UnconfiguredAdapters()
                ports = Ports(
                    unavailable,
                    DatabaseEventEmitter(session),
                    DatabaseReconcileScheduler(session),
                    unavailable,
                )
                listener = DynamicReconciliationListener(session, await get_list_catalog(session), ports)
                await listener.on_reconciled(code, ReconcileResult(outcome, result.receipt_id, {
                    "source": "submit", "reason": result.reason, "code": result.code,
                }))
        except Exception as exc:
            from app.modules.dynamic.service import retain_callback_failure
            try:
                await retain_callback_failure(
                    session, code, ReconcileResult(outcome, result.receipt_id, {
                        "source": "submit", "reason": result.reason, "code": result.code,
                    }), exc,
                )
            except AppError as rejected:
                to_manual(task, f"CALLBACK_{rejected.code}")
            else:
                resolved(task, outcome.value, "系统")
        else:
            resolved(task, outcome.value, "系统")


async def dispatch_run(code: str, ontology_id: int):
    """Immediate confirmation dispatch only; reuse the durable single-call claim/lease."""
    sessions = scoped_sessions(ontology_id)
    async with sessions() as session:
        ids = list(await session.scalars(select(WritebackCall.id).join(
            ActionRun, ActionRun.id == WritebackCall.action_run_id).where(
            ActionRun.code == code, WritebackCall.kind == CallKind.write,
            WritebackCall.msg == QUEUED).limit(2)))
    if len(ids) > 1:
        raise AppError('动作对应多条待执行记录，已阻止自动派发', code='ACTION_CALL_AMBIGUOUS', status_code=409)
    if ids:
        await dispatch_one(ids[0], ontology_id)


async def dispatch_queued(timestamp=0):
    total = 0
    for ontology_id in await workspace_ids():
        from app.common.ontology import WorkspaceInactive
        try:
            total += await _dispatch_workspace(ontology_id)
        except WorkspaceInactive:
            continue
    return total


async def _dispatch_workspace(ontology_id: int):
    sessions = scoped_sessions(ontology_id)
    async with sessions() as session:
        ids = list(
            await session.scalars(
                select(WritebackCall.id)
                .where(WritebackCall.kind == CallKind.write, WritebackCall.msg == QUEUED)
                .order_by(WritebackCall.id)
                .limit(100)
            )
        )
    for call_id in ids:
        try:
            await dispatch_one(call_id, ontology_id)
        except Exception:
            logger.exception("Action dispatch could not complete for call %s", call_id)
    from app.modules.integration.action_effects import dispatch_effects

    return len(ids) + await dispatch_unknown_notices(ontology_id) + await dispatch_effects(ontology_id)
