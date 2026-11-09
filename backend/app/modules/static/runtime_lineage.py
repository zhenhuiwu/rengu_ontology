"""Runtime edges require persisted receipts; definitions never stand in for successful execution."""

import hashlib
import json
import re

from sqlalchemy import and_, case, or_, select

from app.common.auth import check_func, row_filter
from app.common.row_filter import is_deny_all
from app.common.source_read import persisted_sources, source_metadata
from app.core.errors import AppError, Forbidden, NotFound
from app.core.schema import _fmt_dt_seconds
from app.modules.governance.policy import enforce
from app.modules.static.lineage import identity


def label(value):
    return str(getattr(value, "value", value)) if value is not None else ""


def call_state(kind, result, phase, attempt):
    """A queued durable intent is not an attempted write; a query success is only a read."""
    if phase in {"queued", "claimed"}:
        return "queued" if phase == "queued" else "running"
    if attempt < 1:
        return "not_sent"
    state = {"成功": "succeeded", "失败": "failed", "结果未知": "unknown"}.get(label(result), "observed")
    return (
        {"succeeded": "query_completed", "failed": "query_failed", "unknown": "query_unknown"}.get(
            state, state
        )
        if label(kind) == "查询"
        else state
    )


def receipt_summary(value):
    # Remote free text must not smuggle a URL, query, token, or payload into the graph.
    if (
        isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value)
        and not value.lower().startswith(("rg_live_", "rg_test_", "bearer", "sk-"))
    ):
        return value
    return "已保留（内容不可安全展示）"


def retained_metrics(row):
    """Only retained stable codes and versions prove a metric execution."""
    if label(row.status) != "done" or label(row.kind) not in {"answer", "empty"}:
        return []
    snapshot = row.snapshot if isinstance(row.snapshot, dict) else {}
    answer = snapshot.get("answer") if isinstance(snapshot.get("answer"), dict) else snapshot
    basis = answer.get("basis") if isinstance(answer.get("basis"), dict) else {}
    versions = basis.get("definitionVersions")
    result = []
    if getattr(row, "metric_code", None) and getattr(row, "metric_version", None) is not None:
        result.append({"id": row.metric_code, "version": str(row.metric_version)})
    for item in versions if isinstance(versions, list) else []:
        if (isinstance(item, dict) and isinstance(item.get("id"), str)
                and re.fullmatch(r"[\w.:-]{1,128}", item["id"])
                and isinstance(item.get("version"), str) and re.fullmatch(r"v?[1-9][0-9]{0,14}", item["version"])):
            metric = {"id": item["id"], "version": item["version"]}
            if metric not in result:
                result.append(metric)
    return result


class RuntimeGraph:
    def __init__(self, session, user):
        self.session, self.user = session, user
        self.nodes, self.edges, self.seen, self.issues = {}, {}, set(), []

    def machine_scope(self, scope, code=None, allowlist=None):
        if self.user.api_scopes is not None and (
            scope not in self.user.api_scopes or (allowlist is not None and code not in allowlist)
        ):
            raise Forbidden("API密钥未授权读取此运行记录")

    def node(self, kind, code, name, *, status="observed", version=None, at=None, detail=None):
        key = identity("runtime", kind, str(code))
        if key not in self.nodes and len(self.nodes) >= 100:
            return None
        self.nodes[key] = {
            "id": key,
            "kind": kind,
            "code": str(code),
            "name": name,
            "status": label(status),
            "version": str(version) if version is not None else None,
            "at": _fmt_dt_seconds(at) if at else None,
            "detail": detail or {},
        }
        return key

    def edge(self, source, target, evidence, kind="observed"):
        if source and target and source != target:
            key = identity("runtime-edge", source, target, evidence)
            self.edges[key] = {
                "id": key,
                "source": source,
                "target": target,
                "kind": kind,
                "evidence": evidence,
            }

    async def related(self, parent, kind, code, evidence, depth, *, upstream=False):
        if not code or depth <= 0 or len(self.nodes) >= 100:
            return
        try:
            child = await self.visit(kind, str(code), depth - 1)
            self.edge(child if upstream else parent, parent if upstream else child, evidence)
        except AppError as exc:
            code = (
                exc.code
                if re.fullmatch(r"[A-Z][A-Z0-9_]{0,79}", exc.code or "")
                else "RELATED_RECORD_UNAVAILABLE"
            )
            self.issues.append(
                {
                    "node": parent,
                    "location": evidence,
                    "reason": f"部分关联运行记录当前不可见、未保留或已清理（{code}）",
                }
            )

    async def source_nodes(self, parent, sources, level=0):
        from app.modules.data.models import ExternalMirrorRun
        from app.modules.qa.object_source import check_object_read

        if not isinstance(sources, list) or level > 5 or len(self.nodes) >= 100:
            return
        for pos, source in enumerate(sources[:16]):
            if not isinstance(source, dict):
                continue
            try:
                self.machine_scope("objects:read")
                check_object_read(self.user)
                check_func(self.user, "connections", "view")
                object_code = source.get("objectType")
                if not isinstance(object_code, str) or is_deny_all(await row_filter(self.user, object_code)):
                    raise Forbidden("来源对象当前不可见")
                await enforce(self.session, self.user, [identity("object", object_code)], "read", unmasked=True)
            except AppError:
                self.issues.append({"node": parent, "location": "dataSources", "reason": "部分来源当前不可见或未保留对象身份"})
                continue
            allowed = source_metadata(source)
            allowed.pop("dataSources", None)
            if "lastObservedEventId" in allowed.get("cdc", {}):
                allowed["cdc"]["eventIdentityEvidence"] = "事件编号仅标识已观察事件，不表示提交顺序水位"
            if not any(key in allowed for key in ("dataVersion", "scanId", "readAt", "queriedAt", "dataCheckedAt")):
                allowed["watermarkEvidence"] = "历史来源未记录可确认的数据版本或读取时间"
            token = hashlib.sha256(json.dumps(allowed, sort_keys=True, default=str).encode()).hexdigest()[:16]
            node = self.node(
                "source_observation",
                f"{parent}:{pos}:{token}",
                f"{source.get('objectType', '来源')} · 读取水位",
                status=source.get("mirrorCompleteness", "observed"),
                detail=allowed,
            )
            self.edge(node, parent, "persisted dataSources watermark", "reads")
            if type(source.get("mirrorRunId")) is int:
                run = await self.session.scalar(
                    select(ExternalMirrorRun).where(
                        ExternalMirrorRun.id == source["mirrorRunId"],
                        ExternalMirrorRun.object_code == source.get("objectType"),
                    )
                )
                if run:
                    sync = self.node(
                        "source_run",
                        f"mirror:{run.id}",
                        f"同步运行 #{run.id}",
                        status=run.status,
                        at=run.started_at,
                        detail={"complete": run.complete},
                    )
                    self.edge(sync, node, "external_mirror_run.id = observed mirrorRunId")
            if node:
                await self.source_nodes(node, source.get("dataSources") or [], level + 1)

    async def functions(self, parent, origin, depth):
        from app.modules.functions.invocations import available
        from app.modules.functions.models import FnInvocation

        if not await available(self.session):
            return
        rows = await self.session.scalars(
            select(FnInvocation.code)
            .where(FnInvocation.origin["runId"].as_string() == origin)
            .order_by(FnInvocation.id)
            .limit(30)
        )
        for code in rows:
            await self.related(parent, "function", code, "fn_invocation.origin.runId", depth)

    def local_sources(self, parent, row):
        """A retained successful SQL execution is evidence of its real referenced local relations."""
        from app.common.sql_guard import _real_tables, assert_single_select
        from app.modules.qa.object_source import check_object_read

        if not row.sql_text or label(row.status) != "done" or label(row.kind) not in {"answer", "empty"}:
            return
        try:
            self.machine_scope("objects:read")
            check_object_read(self.user)
            check_func(self.user, "connections", "view")
            tables = _real_tables(assert_single_select(row.sql_text))
        except AppError:
            return
        for table in tables[:16]:
            node = self.node(
                "source_observation",
                f"{row.code}:table:{table.name}",
                f"{table.name} · 查询来源",
                status="read",
                detail={"executionId": row.code, "evidence": "retained successful SQL source",
                        "watermarkEvidence": "历史查询仅保留实际引用关系，未记录来源数据版本或读取时间"},
            )
            self.edge(node, parent, "qa_turn.sql_text real relation after completed query", "reads")

    async def visit(self, kind, code, depth=4):
        key = identity("runtime", kind, code)
        if key in self.seen:
            return key if key in self.nodes else None
        self.seen.add(key)
        if kind == "function":
            return await self.function(code, depth)
        if kind == "function_job":
            return await self.function_job(code, depth)
        if kind == "automation":
            return await self.automation(code, depth)
        if kind == "query":
            return await self.query(code, depth)
        if kind == "action":
            return await self.action(code, depth)
        if kind == "event":
            return await self.event(code, depth)
        if kind == "rule":
            return await self.rule(code, depth)
        raise NotFound("运行类型不可用")

    async def function(self, code, depth):
        from app.modules.functions.invocations import available
        from app.modules.functions.models import FnInvocation

        check_func(self.user, "functions", "view")
        if not await available(self.session):
            raise NotFound("函数运行记录尚不可用")
        row = await self.session.scalar(select(FnInvocation).where(FnInvocation.code == code))
        if row is None or row.is_seed:
            raise NotFound("函数运行不存在")
        self.machine_scope("functions:invoke", row.function_code, self.user.function_allowlist)
        await enforce(self.session, self.user, [identity("function", row.function_code)], "read")
        from app.modules.governance.retained_functions import authorize_function_record

        await authorize_function_record(self.session, self.user, row.function_code, row.version, row.created_at)
        parent = self.node(
            "function",
            code,
            f"{row.function_code} · 调用",
            status=row.status,
            version=row.version,
            at=row.started_at,
            detail={
                "runtimeMode": row.runtime_mode,
                "kind": row.kind,
                "callCount": row.call_count,
                "successCount": row.success_count,
                "failureCount": row.failure_count,
                "errorCode": row.error_code,
                "sourceEvidence": "已保存实际来源观察" if persisted_sources(row.origin) else "未记录实际输入来源观察",
            },
        )
        origin = row.origin or {}
        await self.source_nodes(parent, persisted_sources(origin))
        origin_kind = origin.get("kind")
        if origin_kind in {"automation", "action"}:
            await self.related(
                parent, origin_kind, origin.get("runId"), "fn_invocation.origin.runId", depth, upstream=True
            )
        if origin.get("eventId"):
            await self.related(
                parent, "event", origin["eventId"], "fn_invocation.origin.eventId", depth, upstream=True
            )
        if str(origin.get("runId", "")).startswith("schedule:"):
            await self.related(
                parent, "rule", origin["runId"], "fn_invocation.origin.runId", depth, upstream=True
            )
        if origin.get("queryId"):
            await self.related(
                parent, "query", origin["queryId"], "fn_invocation.origin.queryId", depth, upstream=True
            )
        if row.runtime_mode == "remote_job":
            from app.modules.functions.models import FnJob

            job = await self.session.scalar(select(FnJob.code).where(FnJob.invocation_id == row.id))
            if job:
                await self.related(parent, "function_job", job, "fn_job.invocation_id", depth)
        return parent

    async def function_job(self, code, depth):
        from app.modules.functions import jobs

        row = await jobs.get(self.session, self.user, code)
        detail = jobs.public(row, include_result=False)
        parent = self.node("function_job", row.code, f"{row.function_code} · 持久任务",
            status=row.state, version=row.version, at=row.started_at,
            detail={key: detail.get(key) for key in (
                "runtimeMode", "targetKey", "revision", "resourceLabels", "progress", "errorCode", "deadlineAt")})
        if detail.get("invocationId"):
            await self.related(parent, "function", detail["invocationId"], "fn_job.invocation_id", depth)
        origin = row.origin or {}
        await self.source_nodes(parent, persisted_sources(origin))
        if origin.get("kind") == "automation":
            await self.related(parent, "automation", origin.get("runId"), "fn_job.origin.runId", depth, upstream=True)
        return parent

    async def automation(self, code, depth):
        from app.modules.automation.models import AutomationStepRun
        from app.modules.automation.service import get_run
        from app.modules.dynamic.models import ActionRun

        self.machine_scope("dynamic:read")
        run = await get_run(self.session, self.user, code)
        if run.is_seed:
            raise NotFound("模拟流程不构成真实运行证据")
        parent = self.node(
            "automation",
            code,
            f"流程运行 {code}",
            status=run.state,
            version=run.version,
            at=run.started_at,
            detail={"phase": run.phase, "errorCode": run.error_code},
        )
        steps = await self.session.scalars(
            select(AutomationStepRun)
            .where(AutomationStepRun.run_id == run.id)
            .order_by(AutomationStepRun.id)
            .limit(40)
        )
        for step in steps:
            node = self.node(
                "step",
                f"{code}:{step.phase}:{step.step_key}",
                step.name,
                status=step.state,
                at=step.started_at,
                detail={
                    "kind": step.kind,
                    "attempts": step.attempts,
                    "phase": step.phase,
                    "errorCode": step.error_code,
                },
            )
            self.edge(parent, node, "automation_step_run.run_id", "steps")
            await self.source_nodes(node, persisted_sources(step.result))
            if step.action_run_id:
                action = await self.session.get(ActionRun, step.action_run_id)
                if action:
                    await self.related(
                        node, "action", action.code, "automation_step_run.action_run_id", depth
                    )
            if getattr(step, "function_job_id", None):
                from app.modules.functions.models import FnJob

                job = await self.session.get(FnJob, step.function_job_id)
                if job:
                    await self.related(node, "function_job", job.code, "automation_step_run.function_job_id", depth)
            if isinstance(step.result, dict) and step.result.get("invocationId"):
                await self.related(
                    node,
                    "function",
                    step.result["invocationId"],
                    "automation_step_run.result.invocationId",
                    depth,
                )
        origin = run.origin or {}
        if origin.get("eventId"):
            await self.related(
                parent, "event", origin["eventId"], "automation_run.origin.eventId", depth, upstream=True
            )
        await self.functions(parent, code, depth)
        return parent

    async def query(self, code, depth):
        from app.modules.qa.models import QaSession, QaTurn
        from app.modules.qa.repo import user_pk

        check_func(self.user, "qa-workbench", "view")
        self.machine_scope("qa:ask")
        row = await self.session.scalar(
            select(QaTurn)
            .join(QaSession)
            .where(QaTurn.code == code, QaSession.owner_id == await user_pk(self.session, self.user.id))
        )
        if row is None or row.is_seed:
            raise NotFound("问数运行不存在或无权查看")
        from app.modules.qa.retained import authorize_turn

        await authorize_turn(self.session, self.user, row, operation="lineage")
        parent = self.node(
            "query",
            code,
            f"问数运行 {code}",
            status=row.status,
            version=row.answered_ver,
            at=row.asked_at,
            detail={"kind": label(row.kind), "elapsedMs": row.elapsed_ms,
                    "sourceEvidence": "已保存实际来源观察" if persisted_sources(row.snapshot) else "未记录来源水位"},
        )
        sources = persisted_sources(row.snapshot)
        await self.source_nodes(parent, sources)
        if not sources:
            self.local_sources(parent, row)
        executions = retained_metrics(row)
        for execution in executions:
            await enforce(self.session, self.user, [identity("metric", execution["id"])], "read", unmasked=True)
            metric = self.node(
                "metric",
                f"{code}:{execution['id']}:{execution['version']}",
                execution["id"],
                status=row.status,
                version=execution["version"],
                at=row.asked_at,
                detail={"executionId": code, "evidence": "retained metric code/version or basis.definitionVersions"},
            )
            self.edge(metric, parent, "retained fixed metric execution", "calculates")
        answer = (row.snapshot or {}).get("answer") or {}
        if isinstance(answer, dict) and answer.get("metricQuery") and not executions:
            self.issues.append({"node": parent, "location": "metricQuery",
                                "reason": "历史指标查询未记录稳定指标编码与固定版本，未用当前定义补齐"})
        await self.functions(parent, code, depth)
        return parent

    async def external_calls(self, parent, run):
        """Only called after the ACT's row, purpose, machine and value visibility checks."""
        from app.contracts.actions import ExtStatus
        from app.modules.integration.execution import CLAIMED, QUEUED
        from app.modules.integration.models import CallKind, ExtSystem, WritebackCall

        try:
            check_func(self.user, "external-systems", "view")
        except AppError:
            self.issues.append(
                {
                    "node": parent,
                    "location": "writeback_call.action_run_id",
                    "reason": "外部调用记录当前不可见",
                }
            )
            return
        phase = case(
            (and_(WritebackCall.kind == CallKind.write, WritebackCall.msg == QUEUED), "queued"),
            (and_(WritebackCall.kind == CallKind.write, WritebackCall.msg == CLAIMED), "claimed"),
            else_=None,
        ).label("dispatch_phase")
        query_outcome = case(
            *[
                (and_(WritebackCall.kind == CallKind.query, WritebackCall.msg == status.value), status.value)
                for status in ExtStatus
            ],
            else_=None,
        ).label("query_outcome")
        # Do not load free-text requests/responses, endpoints, keys or credentials.
        records = (
            await self.session.execute(
                select(
                    WritebackCall.code,
                    WritebackCall.kind,
                    WritebackCall.at,
                    WritebackCall.method,
                    WritebackCall.elapsed_ms,
                    WritebackCall.http_status,
                    WritebackCall.result,
                    WritebackCall.attempt,
                    phase,
                    query_outcome,
                    ExtSystem.code.label("system_code"),
                    ExtSystem.name.label("system_name"),
                )
                .join(ExtSystem, ExtSystem.id == WritebackCall.sys_id)
                .where(
                    WritebackCall.ontology_id == self.user.ontology_id,
                    ExtSystem.ontology_id == self.user.ontology_id,
                    WritebackCall.action_run_id == run.id,
                    WritebackCall.is_seed.is_(False),
                    WritebackCall.kind.in_((CallKind.write, CallKind.query)),
                )
                .order_by(WritebackCall.id)
                .limit(31)
            )
        ).all()
        if len(records) > 30:
            self.issues.append(
                {
                    "node": parent,
                    "location": "writeback_call.action_run_id",
                    "reason": "本图最多显示前30条外部写入/查询记录，其余记录仍保留",
                }
            )
        allowed = {}
        for call in records[:30]:
            if call.system_code not in allowed:
                try:
                    await enforce(
                        self.session,
                        self.user,
                        [identity("external", call.system_code)],
                        "read",
                        unmasked=True,
                    )
                    allowed[call.system_code] = True
                except AppError:
                    allowed[call.system_code] = False
                    self.issues.append(
                        {
                            "node": parent,
                            "location": "writeback_call.sys_id",
                            "reason": "部分外部系统及调用记录当前不可见",
                        }
                    )
            if not allowed[call.system_code]:
                continue
            write = call.kind == CallKind.write
            system = self.node("external", call.system_code, call.system_name, status="observed")
            detail = {
                "kind": label(call.kind),
                "method": call.method,
                "httpStatus": call.http_status,
                "elapsedMs": call.elapsed_ms,
                "attempt": call.attempt,
                "dispatchPhase": call.dispatch_phase,
            }
            if call.query_outcome is not None:
                detail["queryOutcome"] = call.query_outcome
            node = self.node(
                "external_write_call" if write else "external_query_call",
                call.code,
                f"{'外部写入' if write else '状态查询'} · {call.code}",
                status=call_state(call.kind, call.result, call.dispatch_phase, call.attempt),
                at=call.at,
                detail=detail,
            )
            self.edge(parent, node, "writeback_call.action_run_id", "write_call" if write else "query_call")
            self.edge(node, system, "writeback_call.sys_id = ext_system.id", "calls_system")
        # The ACT owns this receipt fact; no call-to-receipt edge is invented.
        if run.ext_ref and run.sys_code:
            try:
                await enforce(
                    self.session, self.user, [identity("external", run.sys_code)], "read", unmasked=True
                )
            except AppError:
                return
            receipt = self.node(
                "receipt",
                f"{run.code}:receipt",
                "外部回执",
                status="observed",
                detail={"reference": receipt_summary(run.ext_ref)},
            )
            self.edge(parent, receipt, "action_run.ext_ref", "records_receipt")

    async def action(self, code, depth):
        from app.modules.dynamic.models import ActionRun
        from app.modules.dynamic.row_scope import scoped_instances
        from app.modules.event.models import Event

        check_func(self.user, "action-center", "view")
        self.machine_scope("dynamic:read")
        query = await scoped_instances(
            self.session,
            select(ActionRun).where(ActionRun.code == code),
            self.user,
            ActionRun.obj_kind,
            ActionRun.obj_id,
        )
        row = await self.session.scalar(query)
        if row is None or row.is_seed:
            raise NotFound("动作运行不存在或无权查看")
        if (
            self.user.api_scopes is not None
            and self.user.action_allowlist is not None
            and row.action_type_code not in self.user.action_allowlist
        ):
            raise Forbidden("API密钥未授权读取此动作运行")
        from app.modules.dynamic.run_visibility import parameters_visibility
        from app.modules.governance.dynamic_guard import authorize_record

        await authorize_record(self.session, self.user, ActionRun, row)
        hidden = (await parameters_visibility(self.session, self.user, [row])).get(row.id)
        parent = self.node(
            "action",
            code,
            f"{row.action_type_code} · {code}",
            status=row.status,
            version=row.type_version,
            at=row.submitted_at,
            detail={}
            if hidden
            else {"reconcileResult": label(row.reconcile_result), "elapsedMs": row.elapsed_ms},
        )
        if not hidden:
            await self.source_nodes(parent, persisted_sources(row.review_snapshot))
            await self.external_calls(parent, row)
        else:
            self.issues.append(
                {
                    "node": parent,
                    "location": "action_run retained output",
                    "reason": "关联调用与回执受原动作输出可见性限制",
                }
            )
        automation = (row.review_snapshot or {}).get("automation") or {}
        if automation.get("runId"):
            await self.related(
                parent,
                "automation",
                automation["runId"],
                "action_run.review_snapshot.automation.runId",
                depth,
                upstream=True,
            )
        effects = (row.review_snapshot or {}).get("localEffects") or {}
        for effect in effects.get("items", []):
            if isinstance(effect, dict) and effect.get("eventId"):
                await self.related(
                    parent,
                    "event",
                    effect["eventId"],
                    "action_run.review_snapshot.localEffects.eventId",
                    depth,
                )
        # Platform completion events identify their actual producer action run explicitly.
        events = await self.session.scalars(
            select(Event.code)
            .where(
                or_(
                    and_(
                        Event.producer_object_type == "ActionRun",
                        Event.object_id == code,
                        Event.source == "dynamic",
                    ),
                    and_(Event.trace_id == code, Event.source == "action.effect"),
                )
            )
            .limit(20)
        )
        for event in events:
            await self.related(
                parent, "event", event, "event.producer_object_type=ActionRun and object_id", depth
            )
        await self.functions(parent, code, depth)
        return parent

    async def event(self, code, depth):
        from app.modules.event.exceptions import authorize
        from app.modules.event.models import Event, EventDelivery

        self.machine_scope("dynamic:read")
        row = await self.session.scalar(select(Event).where(Event.code == code))
        if row is None or row.is_seed or row.ingested_at is None:
            raise NotFound("事件运行不存在")
        await authorize(self.session, self.user, row)
        parent = self.node(
            "event",
            code,
            f"事件 {code}",
            status=row.outcome,
            at=row.occurred_at,
            version=(row.definition_snapshot or {}).get("version"),
            detail={"isTest": row.is_test},
        )
        if row.producer_object_type == "ActionRun" and row.source == "dynamic":
            await self.related(
                parent,
                "action",
                row.object_id,
                "event.producer_object_type=ActionRun and object_id",
                depth,
                upstream=True,
            )
        elif row.source == "action.effect" and row.trace_id:
            await self.related(
                parent, "action", row.trace_id, "event.trace_id for action.effect", depth, upstream=True
            )
        deliveries = await self.session.scalars(
            select(EventDelivery).where(EventDelivery.event_id == row.id).order_by(EventDelivery.id).limit(20)
        )
        for delivery in deliveries:
            node = self.node(
                "delivery",
                f"delivery:{delivery.id}",
                delivery.subscriber_name,
                status=delivery.state,
                at=delivery.started_at,
                detail={"attempts": delivery.attempts},
            )
            self.edge(parent, node, "event_delivery.event_id", "delivers")
            result = delivery.result or {}
            await self.source_nodes(node, persisted_sources(result))
            if result.get("hitId"):
                await self.related(node, "rule", result["hitId"], "event_delivery.result.hitId", depth)
            if result.get("actionId"):
                await self.related(
                    node, "action", result["actionId"], "event_delivery.result.actionId", depth
                )
            if result.get("automationRunId"):
                await self.related(
                    node,
                    "automation",
                    result["automationRunId"],
                    "event_delivery.result.automationRunId",
                    depth,
                )
        await self.functions(parent, code, depth)
        return parent

    async def rule(self, code, depth):
        from app.modules.dynamic.row_scope import scoped_instances
        from app.modules.dynamic.rules_models import Rule, RuleHit, RuleScheduleRun

        check_func(self.user, "rules", "view")
        self.machine_scope("dynamic:read")
        if code.startswith("schedule:") and code[9:].isdigit():
            row = await self.session.get(RuleScheduleRun, int(code[9:]))
            if (
                row is None
                or row.is_seed
                or (row.created_by != self.user.id and not self.user.is_ontology_admin)
            ):
                raise NotFound("规则调度运行不存在或无权查看")
            rule = await self.session.get(Rule, row.rule_id)
            await enforce(self.session, self.user, [identity("rule", rule.code)], "read")
            parent = self.node(
                "rule",
                code,
                f"{rule.code} · 调度运行",
                status=row.state,
                version=row.rule_version,
                at=row.started_at,
            )
            await self.source_nodes(parent, persisted_sources(row.result))
        else:
            query = await scoped_instances(
                self.session,
                select(RuleHit).where(RuleHit.code == code),
                self.user,
                RuleHit.obj_kind,
                RuleHit.obj_id,
            )
            row = await self.session.scalar(query)
            if row is None or row.is_seed:
                raise NotFound("规则命中运行不存在或无权查看")
            rule = await self.session.get(Rule, row.rule_id)
            parent = self.node(
                "rule", code, f"{rule.code} · 命中", status=row.result, version=row.rule_version, at=row.at
            )
            await self.source_nodes(parent, persisted_sources(getattr(row, "source_read", None)))
            if row.alert_id:
                from app.modules.dynamic.models import ActionRun

                actions = await self.session.scalars(
                    select(ActionRun.code).where(ActionRun.alert_id == row.alert_id).limit(20)
                )
                for action in actions:
                    await self.related(
                        parent, "action", action, "rule_hit.alert_id = action_run.alert_id", depth
                    )
        await self.functions(parent, code, depth)
        return parent


async def runtime_lineage(session, user, kind, code):
    graph = RuntimeGraph(session, user)
    root = await graph.visit(kind, code)
    return {
        "root": root,
        "nodes": list(graph.nodes.values()),
        "edges": list(graph.edges.values()),
        "unresolved": graph.issues,
        "scope": "runtime",
        "notes": [
            "状态来自真实运行记录，关联只说明已记录的发生关系。执行中、失败、结果未知均不代表业务成功。",
            "来源水位取运行保存的快照；未保存的历史运行或指标试算不会推测补齐。最多显示100个节点。",
        ],
    }
