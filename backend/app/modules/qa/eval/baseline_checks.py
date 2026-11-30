"""Read-only observations. A missing receipt is distinct from a contradicted expectation."""
import json
from datetime import datetime
from decimal import Decimal, InvalidOperation
from time import perf_counter
from types import SimpleNamespace

from fastapi.encoders import jsonable_encoder
from sqlalchemy import DateTime, Numeric, case, cast, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import undefer

from app.common.auth import check_func
from app.common.ontology import require_ontology_id
from app.modules.qa.eval.contracts import digest
from app.modules.qa.eval.scoring import equal, score_result


def result(status, reason, actual=None, elapsed=None, basis=None):
    return {"status": status, "reason": reason, "actual": actual or {}, "elapsedMs": elapsed, "elapsedBasis": basis}


def rows_score(expected, rows):
    return score_result(SimpleNamespace(result=expected), {"table": {"items": rows}})


def timed(start):
    return round((perf_counter() - start) * 1000)


def preview(rows, limit=20):
    selected, chars = [], 0
    for row in rows[:limit]:
        rendered = json.dumps(row, ensure_ascii=False, default=str)
        if chars + len(rendered) > 16000:
            break
        chars += len(rendered)
        selected.append(row)
    return selected

def numeric_rows(rows, expected, aliases):
    """The metric API transports exact decimals as strings; entity IDs stay typed strings."""
    numeric = {k for row in expected.rows for k in aliases if type(row.get(k)) in (int, float)}
    values = [dict(row) for row in rows]
    for row in values:
        for k in numeric:
            if isinstance(row.get(k), str):
                try:
                    row[k] = Decimal(row[k])
                except InvalidOperation:
                    pass
    return values


async def distinct_sources(session, data):
    from app.modules.data.models import ExternalMirrorState, ExternalReadBinding
    source_ids, mirrors = set(), {}
    pending = list(data.get("sources") or [])
    while pending:
        src = pending.pop()
        pending.extend(src.get("dataSources") or [])
        if src.get("datasourceId"):
            source_ids.add(("connection", str(src["datasourceId"])))
        elif src.get("mirrorCompleteness") and src.get("bindingSignature"):
            mirrors[src.get("objectType")] = src["bindingSignature"]
        elif src.get("readMode") == "sql" and src.get("sourceType") == "PostgreSQL" and src.get("table"):
            source_ids.add(("workspace", str(require_ontology_id(session))))
    if mirrors:
        oid = require_ontology_id(session)
        joined = await session.execute(select(ExternalReadBinding.object_code, ExternalReadBinding.datasource_code,
            ExternalMirrorState.binding_signature).join(ExternalMirrorState,
            ExternalMirrorState.object_code == ExternalReadBinding.object_code).where(
            ExternalMirrorState.ontology_id == oid, ExternalReadBinding.ontology_id == oid,
            ExternalReadBinding.object_code.in_(mirrors)))
        source_ids.update(("connection", ds) for obj, ds, sig in joined if mirrors[obj] == sig)
    return source_ids


async def query_case(session, user, c):
    from app.modules.ontology_algebra.compiler import evaluate_object_set
    from app.modules.qa.metric_query import public_metric_rows
    from app.modules.static.metric_trial import evaluate_metric

    start = perf_counter()
    if c.kind == "metric":
        check_func(user, "metrics", "view")
        q = c.query
        if q.release_version and session.info.get("baseline_release_check"):
            return result("missing", "此指标固定了历史发布版本，请在发布基线中使用候选定义")
        if q.metric_version and session.info.get("baseline_release_check"):
            from app.modules.static.metric_trial import metric_definition
            current = await metric_definition(session, c.metric_id, user)
            if current.get("version") != q.metric_version:
                return result("missing", "固定的指标修订与当前发布候选不一致")
        previous = session.info.get("metric_read_as_of")
        session.info["metric_read_as_of"] = q.as_of
        try:
            response = await evaluate_metric(session, user, c.metric_id, ver=q.release_version, metric_version=q.metric_version,
                days=q.days, period=q.period, at=q.at, snapshot=q.snapshot, group_by=q.group_by, filters=q.filters)
        finally:
            session.info["metric_read_as_of"] = previous
        observed = public_metric_rows(response["rows"])
        offset = (q.page - 1) * q.size
        rows = observed[offset:offset + q.size]
        total = len(observed)
        proof = {"metricId": c.metric_id, "version": response.get("version"), "total": total}
        # A metric evaluator may add date/unit/group context. Compare exactly the columns declared by the fixture.
        if c.expected.rows:
            fields = c.expected.rows[0].keys()
            rows = [{k: row[k] for k in fields if k in row} for row in rows]
        score = rows_score(c.expected, numeric_rows(rows, c.expected, {"value"}))
    else:
        from app.modules.qa.object_source import check_object_read
        check_object_read(user)
        if c.kind == "crossSource":
            aggregate = await evaluate_object_set(session, user, c.aggregate_query)
            response = await evaluate_object_set(session, user, c.page_query)
            rows, total = response["rows"], response["total"]
            proof = {"page": response["page"], "size": response["size"], "offset": (response["page"]-1)*response["size"], "total": total,
                     "aggregateDigest": digest(jsonable_encoder(aggregate["rows"])),
                     "aggregateRowCount": len(aggregate["rows"]), "aggregateRows": preview(aggregate["rows"]),
                     "pageRows": preview(rows), "boundaryRows": preview(rows[:1] + (rows[-1:] if len(rows)>1 else [])),
                     "pageDigest": digest(jsonable_encoder(rows))}
            strategies, samples = [], []
            for data in (aggregate, response):
                plan = data.get("federatedPlan") or {}
                strategies.append(plan.get("strategy") or ("sourcePushdown" if data.get("sqlPushdown") else None))
                if not data.get("sourceComplete", data.get("complete", False)) or not data.get("totalExact", False):
                    return result("missing", "来源完整性或精确总数证据不足", proof, timed(start), "combinedQueries")
                sources = await distinct_sources(session, data)
                samples.append(sources)
                if len(sources) < 2 and not (plan.get("executionEngine") == "duckdb" and len(set(plan.get("engines") or [])) >= 2):
                    return result("missing", "本次查询未取得跨源执行证据", {**proof, "strategies": strategies}, timed(start), "combinedQueries")
            if samples[0] != samples[1]:
                return result("missing", "分页与聚合观察到的来源不同", proof, timed(start), "combinedQueries")
            proof["strategies"] = strategies
            proof["sources"] = sorted(ds for _, ds in samples[0])
            count_score = rows_score(c.aggregate_expected, numeric_rows(aggregate["rows"], c.aggregate_expected,
                                                                       {a.name for a in c.aggregate_query.aggregates}))
            if count_score.status != "pass":
                return result("failed", "跨源聚合与期望值不一致", proof, timed(start), "combinedQueries")
            score = rows_score(c.page_expected, jsonable_encoder(rows))
        else:
            response = await evaluate_object_set(session, user, c.query)
            rows, total = response["rows"], response["total"]
            proof = {"page": response["page"], "size": response["size"], "total": total, "rows": preview(rows)}
            if not response.get("totalExact", True) or response.get("sourceComplete", response.get("complete")) is False:
                return result("missing", "对象集未完成完整读取", proof, timed(start), "query")
            score = rows_score(c.expected, numeric_rows(jsonable_encoder(rows), c.expected, {a.name for a in c.query.aggregates}))
        if c.expected_total is not None and total != c.expected_total:
            return result("failed", "实际总数与期望不符", proof, timed(start), "query")
    proof.update(rowCount=len(rows), rows=preview(rows), rowDigest=digest(jsonable_encoder(rows)), scoreCode=score.code)
    if c.kind == "metric" and len(rows) == 1 and "value" in rows[0]:
        proof["value"] = rows[0]["value"]
    return result({"pass": "passed", "fail": "failed", "unknown": "missing"}[score.status], score.message,
                  proof, timed(start), "combinedQueries" if c.kind == "crossSource" else "query")


async def question_case(session, user, c, run_id, question_pin, release):
    from app.modules.qa.eval.quality import ENVIRONMENT_KEYS, environment_snapshot
    from app.modules.qa.eval.router import owned_run
    from app.modules.qa.models import RunStatus
    row = await owned_run(session, user, run_id, locked=False)
    ctx = row.execution_context or {}
    scored = (ctx.get("evaluationResults") or {}).get(c.question_id)
    frozen = next((q for q in ctx.get("questions", []) if q["id"] == c.question_id), None)
    actual = {"runId": run_id, "questionId": c.question_id, "releaseVersion": row.version_label}
    trial = session.info.get("baseline_release_check") or {}
    branch = trial.get("candidate") if (trial.get("candidate") or {}).get("branchId") else None
    if (row.status != RunStatus.done or not frozen or not scored or not release or row.release_id != release.id
            or ctx.get("releaseCandidate") != branch or digest({"question": frozen["question"], "expect": frozen["expectedPlan"]}) != question_pin
            or scored["expectedDigest"] != digest(frozen["expectedPlan"])):
        return result("missing", "需要当前发布版本、相同题干及固定期望下已完成的真实评测回执", actual)
    env = trial.get("environment") or await environment_snapshot(session, user)
    if ctx.get("dataPurpose") != session.info.get("data_purpose") or any(env[k] != ctx.get(k) for k in ENVIRONMENT_KEYS):
        return result("missing", "评测的权限、模型或定义与当前基线运行不一致", actual)
    actual.update(score=scored.get("status"), reasons=[r.get("code") for r in scored.get("reasons", [])])
    elapsed = scored.get("elapsedMs")
    basis = "evaluatedQuestion"
    if elapsed is None:
        # Older scoring checkpoints retained the isolated conversation and real turn IDs.
        from app.modules.qa.models import QaSession, QaTurn
        progress = (ctx.get("scenarioProgress") or {}).get(c.question_id) or {}
        turns = [t.get("turnId") for t in progress.get("turns", [])]
        if turns and all(turns) and len(set(turns)) == len(turns) and progress.get("sessionId"):
            measured = list(await session.scalars(select(QaTurn.elapsed_ms).join(QaSession, QaTurn.session_id == QaSession.id)
                .where(QaSession.ontology_id == user.ontology_id, QaTurn.ontology_id == user.ontology_id,
                       QaSession.code == progress["sessionId"], QaSession.origin == "evaluation", QaTurn.code.in_(turns))))
            if len(measured) == len(turns) and all(type(ms) is int and ms >= 0 for ms in measured):
                elapsed, basis = sum(measured), "recordedAnswerTurns"
                actual["turnCount"] = len(measured)
    return result({"pass": "passed", "fail": "failed"}.get(scored.get("status"), "missing"),
                  "已核对固定题干、期望和原评测评分", actual, elapsed, basis)


async def saga_case(session, user, c, run_id):
    from app.modules.automation import service
    row = await service.get_run(session, user, run_id)
    if row.data_purpose != session.info.get("data_purpose"):
        return result("missing", "流程运行的原始数据用途与本次核对不同")
    if session.info.get("baseline_release_check"):
        from app.modules.automation.models import Automation
        ver = await session.scalar(select(Automation.version).where(Automation.id == row.automation_id))
        if ver != row.version:
            return result("missing", "该流程回执使用了不同的流程版本")
    data = await service.detail(session, user, run_id)
    actual = {"runId": run_id, "automationId": data["automationId"], "state": data["state"]}
    if data["automationId"] != c.automation_id or data.get("valuesUnavailable"):
        return result("missing", "需要对应流程及当前可核对的运行回执", actual)
    steps = [{"id": s["id"], "phase": s["phase"], "state": s["state"], "attempts": s["attempts"],
              "kind": s.get("kind"), "errorCode": s.get("errorCode"), "actionRunId": (s.get("action") or {}).get("id"),
              "children": [{"id": child.get("id"), "state": child.get("state")}
                           for child in (s.get("result") or {}).get("children", []) if isinstance(child, dict)]
                          if isinstance(s.get("result"), dict) else []} for s in data["steps"]]
    actual["steps"] = steps
    if not any(s["phase"] == "forward" and s["state"] == "failed" for s in steps):
        return result("missing", "未见真实失败的正向步骤", actual)
    expected = c.expected_outcome
    if data["state"] not in ("compensated", "compensation_incomplete"):
        return result("missing", "需要失败后的补偿终态及逐步回执", actual)
    if data["state"] != expected:
        return result("failed", "补偿终态与此版本用例的预期不同", actual)
    reverse_state = "succeeded" if expected == "compensated" else "compensation_incomplete"
    reverse = [s for s in steps if s["phase"] == "compensation" and s["state"] == reverse_state]
    if not reverse or expected == "compensation_incomplete" and not all(
        (s["errorCode"] and s["actionRunId"]) if s["kind"] == "action" else
        any(child["id"] and child["state"] == "compensation_incomplete" for child in s["children"]) for s in reverse):
        return result("missing", "逆向步骤缺少可核对的结果、错误或关联运行回执", actual)
    elapsed = round((row.finished_at - row.started_at).total_seconds() * 1000) if row.finished_at and row.started_at else None
    reason = "流程失败后已执行补偿并结清" if expected == "compensated" else "已核对逆向补偿确实失败以及关联运行回执"
    return result("passed", reason, actual, elapsed, "sagaRun")


async def action_case(session, user, c, run_id):
    from app.modules.dynamic.catalog import get_list_catalog
    from app.modules.dynamic.models import ActionStatus, ReconcileResult
    from app.modules.dynamic.ports import Ports, UnconfiguredAdapters
    from app.modules.dynamic.service import ActionService
    from app.modules.integration.models import CallKind, CallResult, ExtSystem, ReconcileTask, WritebackCall

    check_func(user, "action-center", "view")
    svc = ActionService(session, user, await get_list_catalog(session), Ports(*([UnconfiguredAdapters()] * 4)))
    run = await svc.get(run_id)
    actual = {"runId": run.code, "actionId": run.action_type_code, "state": run.status.value}
    if run.action_type_code != c.action_id or run.is_seed or run.data_purpose != session.info.get("data_purpose"):
        return result("missing", "需要当前用途下指定动作的真实运行", actual)
    if session.info.get("baseline_release_check"):
        from app.modules.action.models import ActionType
        ver = await session.scalar(select(ActionType.version).where(ActionType.code == c.action_id))
        if not ver or ver != run.type_version:
            return result("missing", "该外部回执与候选动作的版本不一致", actual)
    calls = list(await session.scalars(select(WritebackCall).join(ExtSystem, ExtSystem.id == WritebackCall.sys_id)
        .options(undefer(WritebackCall.pending_overlay)).where(ExtSystem.code == run.sys_code, ExtSystem.ontology_id == user.ontology_id,
        WritebackCall.ontology_id == user.ontology_id, WritebackCall.action_run_id == run.id,
        WritebackCall.kind == CallKind.write, WritebackCall.attempt >= 1).order_by(WritebackCall.id)))
    if not calls:
        return result("missing", "尚无已派发的外部写回回执", actual)
    if c.kind == "timeout":
        timeout_call = next((w for w in calls if w.http_status in (408, 504) or
            (run.result_code == "EXTERNAL_TIMEOUT" and w == calls[-1]) or w.msg.startswith("外部请求已超时")), None)
        if timeout_call is None:
            return result("missing", "原记录未能区分超时、连接异常与响应解析错误", actual)
        task = await session.scalar(select(ReconcileTask).where(ReconcileTask.ontology_id == user.ontology_id,
                                                                ReconcileTask.action_run_id == run.id))
        actual.update(callId=timeout_call.code, reconciliationOwner=task.assignee_code if task else None, attempts=len(calls),
                      reconciliationState=task.state.value if task else None, reconciledBy=task.reconciler if task else None)
        later = [w for w in calls if w.id > timeout_call.id]
        if later:
            return result("failed", "超时之后又派发了同一运行的外部写入", actual, timeout_call.elapsed_ms, "externalCall")
        if task is None or not (task.resolved_at or task.manual or task.next_at):
            return result("missing", "缺少可追踪的对账任务或已结清的对账回执", actual, timeout_call.elapsed_ms, "externalCall")
        if not task.assignee_code or not task.assigned_at:
            return result("missing", "已识别超时与对账去向，缺少真实成员接手的记录", actual, timeout_call.elapsed_ms, "externalCall")
        actual["assignedAt"] = task.assigned_at.isoformat()
        if task.assignee_code != c.reconciliation_owner:
            # Older authored baselines accepted a display name. Resolve only an unambiguous member.
            from app.modules.admin.models import SysUser
            from app.modules.ontology.models import OntologyMember
            matches = set(await session.scalars(select(SysUser.code).join(
                OntologyMember, OntologyMember.user_id == SysUser.id).where(OntologyMember.ontology_id == user.ontology_id,
                    or_(SysUser.code == c.reconciliation_owner, SysUser.name == c.reconciliation_owner))))
            if matches != {task.assignee_code}:
                return result("failed", "实际接手成员与基线指定的对账负责人不同", actual, timeout_call.elapsed_ms, "externalCall")
        return result("passed", "已核对外部超时、实际接手成员及后续对账记录", actual, timeout_call.elapsed_ms, "externalCall")
    if not (run.status == ActionStatus.succeeded or run.status == ActionStatus.reconciled and run.reconcile_result == ReconcileResult.succeeded):
        return result("failed" if run.status == ActionStatus.failed else "missing", "动作尚无成功终态", actual)
    from app.modules.integration.reconcile import success_evidence
    if not await success_evidence(session, run):
        return result("missing", "原运行缺少同系统同幂等键的成功外部回执", actual)
    call = next((w for w in reversed(calls) if w.idem_key == run.idem_key
                 and (w.result == CallResult.succeeded or run.status == ActionStatus.reconciled)), None)
    if call is None:
        return result("missing", "缺少对应外部系统的成功写回回执", actual)
    return await cdc_case(session, user, c, run, call, actual)


async def cdc_case(session, user, c, run, call, actual):
    from app.modules.data.models import ExternalCdcChange, ExternalCdcSubscription
    from app.modules.governance.policy import enforce
    from app.modules.interfaces.service import canonical_type
    from app.modules.ontology_algebra.bitemporal import json_scalar
    from app.modules.ontology_algebra.overlay_models import OntologyWritebackOverlay
    from app.modules.qa.explore_api import _bind, _governance_access, _read_source_metadata
    from app.modules.qa.task_checks import _complete
    from app.modules.static.lineage import identity

    expected = c.expected_fields
    actual.update(callId=call.code, externalReceipt=run.ext_ref, objectType=c.object_type, expectedFieldNames=sorted(expected))
    _, bound = await _bind(session, c.object_type, None)
    if not bound or set(expected) - set(bound.out):
        return result("missing", "受控镜像或待核对字段不可见", actual)
    await _governance_access(session, user, bound, property_keys=list(expected))
    await enforce(session, user, [identity("property", c.object_type, k) for k in expected], "read", unmasked=True)
    if set(expected) - set(bound.out):
        return result("missing", "字段未通过当前读取权限", actual)
    numeric = {k for k in expected if canonical_type(bound.props[k].data_type) == "number"}
    def agrees(key, left, right):
        if key in numeric and type(left) in (int, float, str, Decimal) and type(right) in (int, float, str, Decimal):
            try:
                return Decimal(str(left)) == Decimal(str(right))
            except InvalidOperation:
                return False
        return equal(left, right)
    proposals = [p for p in call.pending_overlay or [] if p.get("objectType") == c.object_type
                 and all(k in p.get("fields", {}) and agrees(k, p["fields"][k], v) for k, v in expected.items())
                 and all(k in p.get("baseFields", {}) for k in expected)]
    if len(proposals) != 1:
        return result("missing", "需要唯一匹配本次成功写回的字段、对象和原值快照", actual)
    proposal = proposals[0]
    object_id = str(proposal["objectId"])
    await bound.use_pending(session, user)
    stmt = (await bound.stmt(user)).where(bound.id_col == bound.id_value(object_id))
    async with bound.read(session) as reader:
        row = (await reader.execute(stmt.limit(2))).mappings().all()
    if len(row) != 1:
        return result("missing", "当前身份未读到唯一的目标行", actual)
    source = _read_source_metadata(bound) or {}
    if source.get("kind") != "external_mirror" and not source.get("bindingSignature"):
        return result("missing", "缺少受控镜像绑定和发布证明", actual)
    _complete([source])
    sub = await session.scalar(select(ExternalCdcSubscription).where(
        ExternalCdcSubscription.ontology_id == user.ontology_id, ExternalCdcSubscription.object_code == c.object_type))
    if not sub or not sub.installed or sub.binding_signature != source.get("bindingSignature"):
        return result("missing", "当前 CDC 与读取镜像的绑定不一致", actual)
    columns = {k: bound.props[k].source_column for k in expected}
    application = ExternalCdcChange.source_position["application"]
    before = proposal.get("cdcBefore") or {}
    qry = select(ExternalCdcChange).where(ExternalCdcChange.ontology_id == user.ontology_id,
        ExternalCdcChange.object_code == c.object_type,
        application["objectId"].as_string() == object_id, application["bindingSignature"].as_string() == sub.binding_signature,
        or_(application["visibleAtCheckpoint"].as_boolean().is_(True), application["singleChange"].as_boolean().is_(True)),
        cast(application["at"].as_string(), DateTime(timezone=True)) >= call.at)
    if before:
        if before.get("generation") != sub.capture.get("generation") or before.get("bindingSignature") != sub.binding_signature:
            return result("missing", "写入前后的 CDC 捕获代际或绑定已变化", actual)
        qry = qry.where(application["appliedCount"].as_integer() > before["appliedCount"])
    else:
        # Older dispatches have no checkpoint; MySQL stamps source commits with whole seconds.
        qry = qry.where(ExternalCdcChange.captured_at >= call.at.replace(microsecond=0))
    # Compare the exact committed row images; another update to this row cannot certify the write.
    for field, column in columns.items():
        if not column:
            return result("missing", "字段缺少已发布的物理列映射", actual)
        for image, value in ((ExternalCdcChange.after_image, proposal["fields"][field]),
                             (ExternalCdcChange.before_image, proposal["baseFields"][field])):
            if field in numeric and value is not None:
                cell = image[column].as_string()
                number = case((cell.op("~")(r"^[+-]?[0-9]+([.][0-9]*)?([eE][+-]?[0-9]+)?$"), cast(cell, Numeric)))
                try:
                    literal_value = Decimal(str(value))
                except InvalidOperation:
                    return result("missing", "写回捕获的数值字段与已发布类型不一致", actual)
                qry = qry.where(number == literal_value)
            else:
                qry = qry.where(cast(image, JSONB).contains({column: value}))
    # Repeated later writes may reach the same value. Retain the first matching
    # committed transition after this dispatch when measuring its convergence.
    event = await session.scalar(qry.order_by(ExternalCdcChange.id).limit(1))
    if not event or not any(not agrees(k, proposal["baseFields"][k], v) for k, v in expected.items()):
        return result("missing", "尚无与原值及写回值匹配的已提交 CDC 行变化", actual)
    stamp = event.source_position["application"]
    if (not stamp.get("cursor") or not stamp.get("visibleAtCheckpoint", stamp.get("singleChange"))
            or stamp.get("generation") != sub.capture.get("generation")):
        return result("missing", "CDC 批次缺少唯一行变化或有效代际检查点", actual)
    head = before.get("sourceHead")
    if head and "file" in head and "file" in event.source_position:
        from app.modules.data.mysql_cdc_source import position_reached
        if position_reached(head, event.source_position):
            return result("missing", "匹配变化未越过派发前已观察到的源日志位置", actual)
    pending = set(bound.pending_fields(row[0])).intersection(expected)
    overlay = await session.scalar(select(OntologyWritebackOverlay).where(
        OntologyWritebackOverlay.ontology_id == user.ontology_id, OntologyWritebackOverlay.object_code == c.object_type,
        OntologyWritebackOverlay.object_pk == object_id))
    active_overlay = bool(overlay and (overlay.op == "delete" or set(overlay.field_values or {}).intersection(expected)))
    values = {k: json_scalar(row[0][k]) for k in expected}
    actual.update(cdcEvent=event.event_key, appliedAt=stamp.get("at"), cursor=stamp["cursor"], observedFields=values,
                  bindingSignature=sub.binding_signature, rowDigest=digest(values), pendingFields=sorted(pending),
                  activeOverlay=active_overlay)
    if pending or active_overlay or not all(agrees(k, values[k], v) for k, v in expected.items()):
        return result("failed", "CDC 已提交，目标字段仍有覆盖层或当前值不符", actual)
    applied_at = datetime.fromisoformat(stamp["at"]) if stamp.get("at") else None
    elapsed = round((applied_at - call.at).total_seconds() * 1000) if applied_at else None
    return result("passed", "外部成功回执、CDC 行变化、现场字段及覆盖层撤回均已核对", actual, elapsed, "writeToCdcApplied")
