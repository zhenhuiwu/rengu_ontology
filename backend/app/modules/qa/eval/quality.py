"""Frozen evaluation inputs and fail-closed formal release quality checks."""

from datetime import datetime
from uuid import uuid4

from pydantic import Field
from sqlalchemy import select

from app.common.audit import audit
from app.common.auth import check_func
from app.common.ontology import require_ontology_id, require_workers_enabled
from app.core import clock
from app.core.errors import AppError
from app.modules.qa.eval.contracts import StrictModel, digest
from app.modules.qa.models import QaEvalGate, QaEvalQuestion, QaEvalRun, RunStatus


# Bump when execution or scoring semantics change so older passes cannot certify new code.
EVALUATION_ENGINE_VERSION = 4
ENVIRONMENT_KEYS = ("definitionDigest", "modelDigest", "permissionDigest", "evaluationEngineVersion")


class GateConfig(StrictModel):
    enabled: bool = False
    question_ids: list[str] = Field(default_factory=list, max_length=1000)
    min_pass_rate: float = Field(default=1, gt=0, le=1, allow_inf_nan=False)
    max_age_hours: int = Field(default=24, ge=1, le=720)
    base_digest: str | None = None


async def definition_snapshot(session):
    from app.modules.functions.models import FnVersion, Function
    from app.modules.versioning.sections import registered_sections

    from app.modules.qa.catalog_revision import snapshot_token

    # Bound the cache to the current evaluation session; retain the legacy digest including rule hit counts.
    cache_enabled = session.info.get("eval_reuse_definitions") is True
    token = await snapshot_token(session) if cache_enabled else None
    cached = session.info.get("eval_definition_sections")
    builders = registered_sections()
    if token is not None and cached and cached[0] == token:
        snapshot = dict(cached[1])
        if "rules" in builders:
            snapshot["rules"] = await builders["rules"].build_section(session, None, [])
        return snapshot
    snapshot = {name: await builder.build_section(session, None, [])
                for name, builder in builders.items()}
    functions = await session.execute(select(Function.code, FnVersion.ver, FnVersion.snapshot)
        .join(FnVersion, FnVersion.function_id == Function.id)
        .where(Function.status == "published").order_by(Function.code, FnVersion.id))
    snapshot["functions"] = {}
    for code, version, value in functions:
        entry = snapshot["functions"].setdefault(code, {"currentVersion": version, "versions": {}})
        entry["currentVersion"] = version
        entry["versions"][version] = value
    if token is not None and token == await snapshot_token(session):
        session.info["eval_definition_sections"] = (token, snapshot)
    return snapshot


async def environment_snapshot(session, user):
    from app.common.auth import resolve_user
    from app.common.sql_guard import ensure_governed_tables
    from app.modules.admin.model_settings import load_model_runtime
    from app.modules.qa.query_context import runtime_fingerprint

    current_user = await resolve_user(session, user.id, user.tenant_id)
    model = await load_model_runtime(session, "qa", decrypt_key=False)
    model_value = {"value": model.value.model_dump(mode="json", by_alias=True),
                   "source": model.source, "keySource": model.key_source, "version": model.lock_version}
    definitions = await definition_snapshot(session)
    permission = {"userId": current_user.id, "roles": list(current_user.roles), "functions": current_user.func,
                  "rowFilters": current_user.row_filters, "attributes": current_user.attrs,
                  "ontologyRole": current_user.ontology_role, "dataPurpose": session.info.get("data_purpose")}
    scope_keys = ("governance_user", "composition_viewer")
    previous = {key: session.info[key] for key in scope_keys if key in session.info}
    session.info.update(dict.fromkeys(scope_keys, current_user))
    try:
        await ensure_governed_tables(session)
        permission_digest = await runtime_fingerprint(session, current_user)
    finally:
        for key in scope_keys:
            session.info.pop(key, None)
        session.info.update(previous)
    return {"evaluationEngineVersion": EVALUATION_ENGINE_VERSION,
            "definitionDigest": digest(definitions), "definitionSnapshot": definitions, "model": model_value,
            "modelDigest": digest(model_value), "permissionSnapshot": permission,
            "permissionDigest": permission_digest}


async def prepare_run(session, user, run, group=None):
    from app.db.dialects import get_adapter
    from app.modules.qa.eval.job import own_question, questions_query

    await get_adapter(session).xact_lock(session, "ontology.publish")
    context = dict(run.execution_context or {})
    context["dataPurpose"] = session.info.get("data_purpose")
    ids = context.get("questionIds")
    questions = [q for q in (await session.scalars(questions_query(group))).all()
                 if own_question(q, require_ontology_id(session)) and (ids is None or q.code in ids)]
    frozen = [{"id": q.code, "question": q.question, "expectedPlan": q.expect,
               "expectedDigest": digest(q.expect)} for q in questions]
    context.update(await environment_snapshot(session, user))
    context.update(questions=frozen, questionSetDigest=digest(frozen), frozenAt=clock.now().isoformat())
    run.execution_context = context
    run.total = len(frozen)
    from app.modules.versioning.repo import ReleaseRepo
    release = await ReleaseRepo(session).latest()
    run.release_id = release.id if release else None
    run.version_label = release.ver if release else None


async def gate_row(session, *, locked=False):
    stmt = select(QaEvalGate).where(QaEvalGate.ontology_id == require_ontology_id(session))
    return await session.scalar(stmt.with_for_update() if locked else stmt)


async def start_gate_run(session, user, *, candidate=None, selected_only=False):
    from app.db.dialects import get_adapter
    from app.modules.qa.eval.queue import defer
    from app.modules.qa.eval.router import require_idle

    check_func(user, "qa-tuning", "manage")
    await get_adapter(session).xact_lock(session, "ontology.publish")
    gate = await gate_row(session)
    if (not gate or not gate.config.get("questionIds") or gate.config.get("userId") != user.id
            or user.is_service_account or user.ontology_ids is not None):
        raise AppError("请以门槛配置身份选择固定题集后启动", code="QA_EVAL_GATE_INVALID", status_code=422)
    if gate.config.get("dataPurpose") != session.info.get("data_purpose"):
        raise AppError("请使用门槛配置时的授权用途启动", code="QA_EVAL_GATE_INVALID", status_code=422)
    await require_workers_enabled(session)
    await require_idle(session)
    run = QaEvalRun(code="ER-" + uuid4().hex[:20], run_at=clock.now(),
                    trigger_label="分支合并前回放" if candidate else "发布前回放",
                    scope=f"固定题集 {len(gate.config['questionIds'])} 题", total=0, passed=0,
                    status=RunStatus.queued, operator=user.name,
                    execution_context={"ontologyId": require_ontology_id(session), "userId": user.id,
                                       "tenantId": user.tenant_id, "questionIds": gate.config["questionIds"],
                                       "releaseCandidate": candidate, "selectedOnly": selected_only})
    await prepare_run(session, user, run)
    if run.total != len(gate.config["questionIds"]):
        raise AppError("核心题集存在缺失或无法试跑的题目", code="QA_EVAL_GATE_INVALID", status_code=422)
    session.add(run)
    await session.flush()
    run.queue_job_id = await defer(session, run.code, selected_only=selected_only)
    await audit(session, user, action="qa.eval.gate.run", target=run.code)
    return run


def pending_quality(run):
    return {"enabled": True, "passed": False, "code": "QA_EVAL_GATE_RUNNING",
            "message": "核心评测等待执行" if run.status == RunStatus.queued else "正在试跑核心评测集",
            "runId": run.code, "status": run.status.name}


async def candidates(session, *, candidate=None, status=None, user_id=None, question_digest=None):
    q = select(QaEvalRun).where(QaEvalRun.ontology_id == require_ontology_id(session))
    ref = QaEvalRun.execution_context["releaseCandidate"]["reviewDigest"].as_string()
    if candidate:
        q = q.where(ref == candidate["reviewDigest"],
                    QaEvalRun.execution_context["releaseCandidate"]["branchId"].as_string() == candidate["branchId"])
    else:
        q = q.where(ref.is_(None))
    if status:
        q = q.where(QaEvalRun.status.in_(status))
    if user_id is not None:
        q = q.where(QaEvalRun.execution_context["userId"].as_string() == user_id)
    if question_digest is not None:
        q = q.where(QaEvalRun.execution_context["questionSetDigest"].as_string() == question_digest)
    return (await session.scalars(q.order_by(QaEvalRun.run_at.desc().nulls_last(), QaEvalRun.id.desc()).limit(100))).all()


async def check_release_quality(session, *, candidate=None, required=False):
    from app.common.auth import resolve_user

    gate = await gate_row(session)
    if gate is None or not gate.enabled:
        return {"enabled": False, "passed": not required, "code": "QA_EVAL_GATE_DISABLED",
                "message": "请先在问答调优中启用核心评测门槛" if required else "未启用评测门槛"}
    config = gate.config
    output = {"enabled": True, "passed": False, "code": "QA_EVAL_GATE_MISSING", "message": "缺少固定题集的已完成评测"}
    ids = config.get("questionIds") or []
    if not ids:
        return {**output, "message": "门槛题集为空"}
    questions = list((await session.scalars(select(QaEvalQuestion).where(
        QaEvalQuestion.ontology_id == require_ontology_id(session), QaEvalQuestion.code.in_(ids),
    ))).all())
    if len(questions) != len(ids):
        return {**output, "message": "固定题集存在缺失题目"}
    current_questions = [{"id": q.code, "question": q.question, "expectedPlan": q.expect,
                          "expectedDigest": digest(q.expect)} for q in sorted(questions, key=lambda q: q.code)]
    previous_purpose = session.info.get("data_purpose")
    try:
        session.info["data_purpose"] = config.get("dataPurpose")
        user = await resolve_user(session, config["userId"], config.get("tenantId"))
        current = await environment_snapshot(session, user)
    except AppError:
        return {**output, "code": "QA_EVAL_GATE_BASELINE_UNAVAILABLE", "message": "固定身份、权限或当前定义不可用"}
    finally:
        session.info["data_purpose"] = previous_purpose
    question_digest = digest(current_questions)
    runs = await candidates(session, candidate=candidate, status=None if required else (RunStatus.done,),
                            user_id=config["userId"], question_digest=question_digest)
    for run in runs:
        context = run.execution_context or {}
        if (context.get("userId") != config["userId"] or context.get("questionSetDigest") != question_digest
                or context.get("releaseCandidate") != candidate
                or (required and sorted(context.get("questionIds") or []) != sorted(ids))):
            continue
        if not required and run.status != RunStatus.done:
            continue
        output["runId"] = run.code
        if any(context.get(key) != current[key] for key in ENVIRONMENT_KEYS):
            return {**output, "code": "QA_EVAL_GATE_STALE", "message": "定义、模型、权限或执行与评分引擎版本已变化，请重新评测"}
        if run.status in (RunStatus.queued, RunStatus.running):
            if not context.get("selectedOnly"):
                return pending_quality(run)
            return {**output, "code": "QA_EVAL_GATE_SELECTED_ONLY", "message": "此评测已指定执行器，请在运行记录完成或取消后重试"}
        output["status"] = run.status.name
        if run.status != RunStatus.done:
            return {**output, "code": "QA_EVAL_GATE_FAILED", "message": run.note or "核心评测未完成，请重新试跑"}
        if candidate and not context.get("candidateDefinitionDigest"):
            return {**output, "code": "QA_EVAL_GATE_STALE", "message": "评测回执缺少分支推演证据，请重新试跑"}
        finished = context.get("finishedAt")
        if not finished or (clock.now() - datetime.fromisoformat(finished)).total_seconds() > config.get("maxAgeHours", 24) * 3600:
            return {**output, "code": "QA_EVAL_GATE_EXPIRED", "message": "评测已过期"}
        summary = context.get("evaluationSummary") or {}
        results = context.get("evaluationResults") or {}
        if (not run.total or run.total != len(ids) or set(results) != set(ids)
                or any(result.get("status") not in ("pass", "fail") for result in results.values())
                or run.passed != sum(result.get("status") == "pass" for result in results.values())
                or summary.get("unknown", 0) or summary.get("unrun", 0)
                or run.passed / run.total < config.get("minPassRate", 1)):
            return {**output, "code": "QA_EVAL_GATE_FAILED", "message": "评测未达到通过率或存在不可判定/未运行"}
        return {**output, "passed": True, "code": "QA_EVAL_GATE_PASSED", "message": "固定题集评测门槛通过"}
    return output
