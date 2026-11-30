"""Append immutable, version-pinned acceptance results without dispatching business operations."""
from copy import deepcopy
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Query, Request
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError

from app.common.auth import CurrentUser, CurrentUserDep, check_func, require_func
from app.common.context import ViewContextDep, check_writable
from app.common.ontology import require_ontology_id
from app.core import clock
from app.core.errors import AppError, Conflict, NotFound, VersionConflict
from app.db.dialects import get_adapter
from app.db.session import SessionDep
from app.modules.qa.eval import baseline_checks as checks
from app.modules.qa.eval.baseline_contracts import BaselineIn, BaselineRunIn
from app.modules.qa.eval.baseline_models import BaselineRevision, BaselineRun
from app.modules.qa.eval.contracts import digest
from app.modules.qa.models import QaEvalQuestion
from app.modules.versioning.repo import ReleaseRepo

router = APIRouter(prefix="/baselines", tags=["qa-acceptance"])
MANAGE = [Depends(require_func("qa-tuning", "manage"))]
OPERATIONAL = {"qaQuestion", "timeout", "writebackCdc", "sagaCompensation"}


async def read_identity(session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    if ctx.preview_as:
        from app.modules.qa.service import effective_viewer
        _, _, user = await effective_viewer(session, user, ctx)
        check_func(user, "qa-tuning", "view")
        session.info["governance_user"] = user
        session.info["composition_viewer"] = user
    return user


BaselineViewer = Annotated[CurrentUser, Depends(read_identity)]


def public(row):
    definition = row.definition
    return {"code": row.code, "name": definition["name"], "version": row.version, "definitionDigest": row.digest,
            "createdAt": row.created_at.isoformat(), "cases": definition["cases"]}


async def revision(session, code, version=None):
    stmt = select(BaselineRevision).where(BaselineRevision.ontology_id == require_ontology_id(session),
                                          BaselineRevision.code == code)
    if version is not None:
        stmt = stmt.where(BaselineRevision.version == version)
    row = await session.scalar(stmt.order_by(BaselineRevision.version.desc()).limit(1))
    if row is None:
        raise NotFound("验收基线版本不存在")
    return row


@router.get("")
async def list_baselines(session: SessionDep, user: BaselineViewer):
    oid = require_ontology_id(session)
    latest = select(BaselineRevision.code, func.max(BaselineRevision.version).label("version")).where(
        BaselineRevision.ontology_id == oid).group_by(BaselineRevision.code).subquery()
    rows = await session.scalars(select(BaselineRevision).join(latest,
        (BaselineRevision.code == latest.c.code) & (BaselineRevision.version == latest.c.version))
        .where(BaselineRevision.ontology_id == oid).order_by(BaselineRevision.code))
    return {"items": [public(row) for row in rows]}


@router.get("/authoring/catalog")
async def authoring_catalog(session: SessionDep, user: BaselineViewer, request: Request):
    from app.modules.qa.workshop_config import load_catalog

    return await load_catalog(session, user, request, launch=False)


@router.get("/{code}")
async def get_baseline(code: str, session: SessionDep, user: BaselineViewer, version: int | None = Query(None, ge=1)):
    return public(await revision(session, code, version))


@router.post("", dependencies=MANAGE, status_code=201)
async def save_baseline(body: BaselineIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    check_writable(ctx.ver, ctx.preview_as)
    return await persist_baseline(session, user, body)


async def persist_baseline(session, user, body: BaselineIn):
    from app.modules.auto_ontology.assistant_contracts import clean_json
    from app.modules.qa.eval.job import own_question
    oid = require_ontology_id(session)
    await get_adapter(session).xact_lock(session, f"qa.business-baseline.{oid}.{body.code}")
    current = (await session.scalar(select(func.max(BaselineRevision.version)).where(
        BaselineRevision.ontology_id == oid, BaselineRevision.code == body.code))) or 0
    if body.expected_version != current:
        raise VersionConflict(details={"version": current})
    definition = body.model_dump(mode="json", by_alias=True, exclude_unset=True, exclude={"expected_version", "code"})
    try:
        clean_json(definition, max_chars=512*1024, max_depth=30)
    except (ValueError, TypeError) as exc:
        raise AppError("验收基线过大、结构无效或包含凭据", code="BASELINE_INVALID", status_code=422) from exc
    pins = {}
    questions = {c.question_id for c in body.cases if c.kind == "qaQuestion"}
    if questions:
        for q in await session.scalars(select(QaEvalQuestion).where(
                QaEvalQuestion.ontology_id == oid, QaEvalQuestion.code.in_(questions))):
            if q.expect and own_question(q, oid):
                pins[q.code] = digest({"question": q.question, "expect": q.expect})
        if pins.keys() != questions:
            raise AppError("请选用当前本体内已配置评分期望的评测题", code="BASELINE_QUESTION_MISSING", status_code=422)
    definition["questionPins"] = pins
    row = BaselineRevision(ontology_id=oid, code=body.code, version=current+1, definition=definition,
                           digest=digest(definition), actor=user.id, created_at=clock.now())
    session.add(row)
    await session.flush()
    return public(row)


async def current_scope(session, user):
    from app.common.sql_guard import ensure_governed_tables
    from app.modules.qa.query_context import runtime_fingerprint
    session.info["governance_user"] = user
    await ensure_governed_tables(session)
    return await runtime_fingerprint(session, user)


def show_run(row, scope):
    snapshot = deepcopy(row.receipt)
    if snapshot.pop("scopeDigest") != scope:
        for case in snapshot["cases"]:
            case["actual"] = {}
        snapshot["evidenceRestricted"] = True
    return snapshot


def run_rows(session, user, code):
    # Personal receipts can include operational references. Baseline revisions belong to the workspace.
    return select(BaselineRun).where(BaselineRun.ontology_id == require_ontology_id(session),
        BaselineRun.baseline_code == code, BaselineRun.actor == user.id,
        BaselineRun.purpose.is_not_distinct_from(session.info.get("data_purpose")))


@router.get("/{code}/runs")
async def list_runs(code: str, session: SessionDep, user: BaselineViewer,
                    page: int = Query(1, ge=1), size: int = Query(30, ge=1, le=100),
                    version: int | None = Query(None, ge=1)):
    query = run_rows(session, user, code)
    if version is not None:
        query = query.where(BaselineRun.version == version)
    rows = list(await session.scalars(query.order_by(BaselineRun.id.desc()).offset((page-1)*size).limit(size + 1)))
    scope = await current_scope(session, user) if rows else None
    return {"items": [show_run(r, scope) for r in rows[:size]], "page": page, "size": size, "hasMore": len(rows) > size}


@router.get("/{code}/runs/{run_id}")
async def get_run(code: str, run_id: str, session: SessionDep, user: BaselineViewer):
    row = await session.scalar(run_rows(session, user, code).where(BaselineRun.code == run_id))
    if row is None:
        raise NotFound("验收回执不存在或当前用途不可读取")
    return show_run(row, await current_scope(session, user))


async def observe(session, user, case, ref, saved, release):
    if case.kind in OPERATIONAL and ref is None:
        return checks.result("missing", "尚未选择对应的真实运行回执")
    if case.kind == "qaQuestion":
        return await checks.question_case(session, user, case, ref.run_id,
                                          saved.definition["questionPins"][case.question_id], release)
    if case.kind == "sagaCompensation":
        return await checks.saga_case(session, user, case, ref.run_id)
    if case.kind in {"writebackCdc", "timeout"}:
        return await checks.action_case(session, user, case, ref.run_id)
    return await checks.query_case(session, user, case)


def check_budget(case, observation):
    budget = case.max_latency_ms
    if budget is None:
        return observation
    ms = observation["elapsedMs"]
    state = "missing" if ms is None or ms < 0 else "failed" if ms > budget else "passed"
    observation["latency"] = {"budgetMs": budget, "observedMs": ms, "basis": observation["elapsedBasis"], "status": state}
    if observation["status"] == "passed" and state != "passed":
        reason = "原执行回执缺少可核对的耗时" if state == "missing" else f"实际耗时 {ms} ms 超过预算 {budget} ms"
        observation.update(status=state, reason=reason)
    return observation


@router.post("/{code}/runs", dependencies=MANAGE, status_code=201)
async def run_baseline(code: str, body: BaselineRunIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep,
                       key: Annotated[UUID, Header(alias="Idempotency-Key")]):
    check_writable(ctx.ver, ctx.preview_as)
    return await evaluate_baseline(code, body, session, user, key)


async def evaluate_baseline(code, body, session, user, key, *, applied_review=None):
    oid = require_ontology_id(session)
    purpose = session.info.get("data_purpose")
    payload = body.model_dump(by_alias=True, mode="json")
    if not body.release_review:
        payload.pop("releaseReview", None)  # preserve keys generated by older clients
    if applied_review:
        payload["appliedChangeRequests"] = applied_review
    request_hash = digest([code, payload, purpose])
    await get_adapter(session).xact_lock(session, f"qa.business-baseline-run.{oid}.{user.id}.{key}")
    prior = await session.scalar(select(BaselineRun).where(BaselineRun.ontology_id == oid,
        BaselineRun.actor == user.id, BaselineRun.request_key == str(key)))
    scope = await current_scope(session, user)
    if prior:
        if prior.request_digest != request_hash:
            raise Conflict("同一幂等键已用于其他基线运行", code="IDEMPOTENCY_CONFLICT")
        return show_run(prior, scope)
    from app.modules.versioning import business_gate
    gate_stamp = preview = None
    if body.release_review or applied_review:
        if applied_review:
            candidate = applied_review
        else:
            candidate, preview = await business_gate.checked_review(session, user, body.release_review)
        config = await business_gate.settings(session)
        if not config or (config["code"], config["version"], config["purpose"]) != (code, body.version, purpose):
            raise Conflict("候选要求的基线版本或数据用途已改变", code="BUSINESS_GATE_CHANGED")
        gate_stamp = await business_gate.stamp(session, user, config, candidate)
    saved = await revision(session, code, body.version)
    cases = BaselineIn(code=code, expected_version=body.version, name=saved.definition["name"], cases=saved.definition["cases"]).cases
    if body.evidence.keys() - {c.id for c in cases if c.kind in OPERATIONAL}:
        raise AppError("证据映射包含不属于此版本的运行用例", code="BASELINE_INVALID", status_code=422)
    release = await ReleaseRepo(session).latest()
    observations = []
    async with business_gate.candidate_view(session, user, preview):
        if gate_stamp:
            session.info["baseline_release_check"] = gate_stamp
        try:
            for c, declared in zip(cases, saved.definition["cases"], strict=True):
                try:
                    async with session.begin_nested():
                        value = await observe(session, user, c, body.evidence.get(c.id), saved, release)
                except AppError as exc:
                    value = checks.result("missing", exc.message, {"code": exc.code})
                except (DBAPIError, TimeoutError) as exc:
                    value = checks.result("missing", "读取来源未完成，未取得验收证据", {"code": type(exc).__name__})
                value = check_budget(c, value)
                observations.append({"id": c.id, "name": c.name, "kind": c.kind, "expected": declared, **value})
        finally:
            session.info.pop("baseline_release_check", None)
    head = await ReleaseRepo(session).latest()
    if (head.id if head else None) != (release.id if release else None) or scope != await current_scope(session, user):
        raise Conflict("核对期间权限、数据绑定或发布版本发生变化，请重跑", code="BASELINE_CONTEXT_CHANGED")
    states = {entry["status"] for entry in observations}
    status = "failed" if "failed" in states else "missing" if "missing" in states else "passed"
    now, run_code = clock.now(), "BR-" + uuid4().hex
    receipt = {"id": run_code, "name": saved.definition["name"], "code": code, "version": saved.version,
        "definitionDigest": saved.digest, "releaseVersion": release.ver if release else None,
        "createdAt": now.isoformat(), "status": status, "cases": observations, "scopeDigest": scope}
    if gate_stamp:
        if gate_stamp["environment"] != await business_gate.environment(session, user):
            raise Conflict("业务验收期间候选环境发生变化，请重新运行", code="BASELINE_CONTEXT_CHANGED")
        receipt.update(releaseGate=gate_stamp, releaseGateKey=digest([gate_stamp["gateToken"], gate_stamp["candidate"]]))
    row = BaselineRun(ontology_id=oid, code=run_code, baseline_code=code, version=saved.version, actor=user.id,
        purpose=purpose, request_key=str(key), request_digest=request_hash, receipt=receipt, created_at=now)
    session.add(row)
    await session.flush()
    return show_run(row, scope)
