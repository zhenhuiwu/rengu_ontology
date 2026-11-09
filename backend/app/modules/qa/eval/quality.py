"""Frozen evaluation inputs and fail-closed formal release quality checks."""

from datetime import datetime

from pydantic import Field
from sqlalchemy import select

from app.common.ontology import require_ontology_id
from app.core import clock
from app.core.errors import AppError
from app.modules.qa.eval.contracts import StrictModel, digest
from app.modules.qa.models import QaEvalGate, QaEvalQuestion, QaEvalRun, RunStatus


# Bump when execution or scoring semantics change so older passes cannot certify new code.
EVALUATION_ENGINE_VERSION = 3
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

    snapshot = {name: await builder.build_section(session, None, [])
                for name, builder in registered_sections().items()}
    functions = await session.execute(select(Function.code, FnVersion.ver, FnVersion.snapshot)
        .join(FnVersion, FnVersion.function_id == Function.id)
        .where(Function.status == "published").order_by(Function.code, FnVersion.id))
    snapshot["functions"] = {}
    for code, version, value in functions:
        entry = snapshot["functions"].setdefault(code, {"currentVersion": version, "versions": {}})
        entry["currentVersion"] = version
        entry["versions"][version] = value
    return snapshot


async def environment_snapshot(session, user):
    from app.common.auth import resolve_user
    from app.common.sql_guard import ensure_governed_tables
    from app.modules.admin.model_settings import load_model_runtime
    from app.modules.qa.query_context import runtime_fingerprint

    await ensure_governed_tables(session)
    current_user = await resolve_user(session, user.id, user.tenant_id)
    model = await load_model_runtime(session, "qa", decrypt_key=False)
    model_value = {"value": model.value.model_dump(mode="json", by_alias=True),
                   "source": model.source, "keySource": model.key_source, "version": model.lock_version}
    definitions = await definition_snapshot(session)
    permission = {"userId": current_user.id, "roles": list(current_user.roles), "functions": current_user.func,
                  "rowFilters": current_user.row_filters, "attributes": current_user.attrs,
                  "ontologyRole": current_user.ontology_role, "dataPurpose": session.info.get("data_purpose")}
    return {"evaluationEngineVersion": EVALUATION_ENGINE_VERSION,
            "definitionDigest": digest(definitions), "definitionSnapshot": definitions, "model": model_value,
            "modelDigest": digest(model_value), "permissionSnapshot": permission,
            "permissionDigest": await runtime_fingerprint(session, current_user)}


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


async def check_release_quality(session, *, snapshot=None):
    from app.common.auth import resolve_user

    gate = await gate_row(session)
    if gate is None or not gate.enabled:
        return {"enabled": False, "passed": True, "code": "QA_EVAL_GATE_DISABLED", "message": "未启用评测门槛"}
    config = gate.config
    output = {"enabled": True, "passed": False, "code": "QA_EVAL_GATE_MISSING", "message": "缺少固定题集的已完成评测"}
    ids = config.get("questionIds") or []
    if not ids:
        return {**output, "message": "门槛题集为空"}
    questions = list((await session.scalars(select(QaEvalQuestion).where(QaEvalQuestion.code.in_(ids)))).all())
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
    runs = (await session.scalars(select(QaEvalRun).where(QaEvalRun.status == RunStatus.done)
                                  .order_by(QaEvalRun.run_at.desc()).limit(100))).all()
    for run in runs:
        context = run.execution_context or {}
        if context.get("userId") != config["userId"] or context.get("questionSetDigest") != digest(current_questions):
            continue
        output["runId"] = run.code
        if any(context.get(key) != current[key] for key in ENVIRONMENT_KEYS):
            return {**output, "code": "QA_EVAL_GATE_STALE", "message": "定义、模型、权限或执行与评分引擎版本已变化，请重新评测"}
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
