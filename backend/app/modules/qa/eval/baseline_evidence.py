"""Find authorized receipts and replay the exact question pinned to a baseline."""
from typing import Annotated
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import APIRouter, Header, Query
from sqlalchemy import cast, exists, func, select
from sqlalchemy.dialects.postgresql import JSONB

from app.common.audit import audit
from app.common.auth import CurrentUserDep, check_func
from app.common.context import ViewContextDep, check_writable
from app.common.ontology import require_ontology_id, require_workers_enabled
from app.common.pagination import PageParamsDep
from app.core import clock
from app.core.errors import AppError, NotFound
from app.db.dialects import get_adapter
from app.db.session import SessionDep
from app.modules.qa.eval.baselines import MANAGE, BaselineViewer, revision
from app.modules.qa.eval.baseline_contracts import ReleaseReview, StrictModel
from app.modules.qa.eval.contracts import digest
from app.modules.qa.eval.quality import prepare_run
from app.modules.qa.models import QaEvalQuestion, QaEvalRun, RunStatus
from app.modules.versioning.repo import ReleaseRepo

router = APIRouter(prefix="/baselines/{code}/cases/{case_id}", tags=["qa-acceptance"])
Version = Annotated[int, Query(ge=1)]


async def saved_case(session, code, version, case_id):
    row = await revision(session, code, version)
    for case in row.definition["cases"]:
        if case["id"] == case_id:
            return row, case
    raise NotFound("基线版本内没有该用例")


@router.get("/evidence")
async def evidence(code: str, case_id: str, version: Version, page: PageParamsDep, session: SessionDep, user: BaselineViewer,
                   branch: str | None = None, review_digest: str | None = Query(None, alias="reviewDigest")):
    from app.modules.automation.models import AutomationRun
    from app.modules.automation.service import visible_run_predicate
    from app.modules.dynamic.models import ActionRun
    from app.modules.dynamic.row_scope import scoped_instances

    baseline, case = await saved_case(session, code, version, case_id)
    purpose, oid = session.info.get("data_purpose"), require_ontology_id(session)
    if case["kind"] == "qaQuestion":
        context = QaEvalRun.execution_context
        release = await ReleaseRepo(session).latest()
        question_id = case["questionId"]
        question = await session.scalar(select(QaEvalQuestion).where(
            QaEvalQuestion.ontology_id == oid, QaEvalQuestion.code == question_id))
        frozen = {"id": question_id}
        if question and digest({"question": question.question, "expect": question.expect}) == baseline.definition["questionPins"][question_id]:
            frozen.update(question=question.question, expectedPlan=question.expect)
        query = select(QaEvalRun.code, QaEvalRun.status, QaEvalRun.run_at).where(
            QaEvalRun.ontology_id == oid, QaEvalRun.release_id == (release.id if release else None),
            context["userId"].as_string() == user.id,
            context["dataPurpose"].as_string().is_not_distinct_from(purpose),
            cast(context["questions"], JSONB).contains([frozen]))
        review = context["releaseCandidate"]
        query = query.where(review["branchId"].as_string().is_not_distinct_from(branch),
                            review["reviewDigest"].as_string().is_not_distinct_from(review_digest))
        order = QaEvalRun.id
    elif case["kind"] == "sagaCompensation":
        check_func(user, "rules", "view")
        query = select(AutomationRun.code, AutomationRun.state, AutomationRun.started_at).where(
            AutomationRun.ontology_id == oid, visible_run_predicate(user),
            AutomationRun.definition["code"].as_string() == case["automationId"],
            AutomationRun.data_purpose.is_not_distinct_from(purpose))
        order = AutomationRun.id
    elif case["kind"] in ("timeout", "writebackCdc"):
        from app.modules.integration.models import CallKind, WritebackCall

        check_func(user, "action-center", "view")
        query = select(ActionRun.code, ActionRun.status, ActionRun.submitted_at).where(
            ActionRun.ontology_id == oid, ActionRun.action_type_code == case["actionId"],
            ActionRun.is_seed.is_(False), ActionRun.sys_code.is_not(None),
            ActionRun.data_purpose.is_not_distinct_from(purpose),
            exists(select(WritebackCall.id).where(WritebackCall.ontology_id == oid,
                WritebackCall.action_run_id == ActionRun.id, WritebackCall.kind == CallKind.write,
                WritebackCall.attempt >= 1)))
        query = await scoped_instances(session, query, user, ActionRun.obj_kind, ActionRun.obj_id)
        order = ActionRun.id
    else:
        return {"items": [], "total": 0, "page": 1, "size": page.size}
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    page = page.clamp(total)
    rows = await session.execute(query.order_by(order.desc()).limit(page.size).offset(page.offset))
    return {"items": [{"id": rid, "status": getattr(status, "value", status), "at": time} for rid, status, time in rows],
            "total": total, "page": page.page, "size": page.size}


class ReplayIn(StrictModel):
    release_review: ReleaseReview | None = None


@router.post("/evaluate", dependencies=MANAGE, status_code=202)
async def replay(code: str, case_id: str, version: Version, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep,
                 key: Annotated[UUID, Header(alias="Idempotency-Key")], body: ReplayIn = ReplayIn()):
    from app.modules.qa.eval.queue import defer
    from app.modules.qa.eval.router import require_idle
    from app.modules.versioning.service import PUBLISH_LOCK

    check_writable(ctx.ver, ctx.preview_as)
    baseline, case = await saved_case(session, code, version, case_id)
    if case["kind"] != "qaQuestion":
        raise AppError("此用例通过原业务入口运行", code="BASELINE_QUESTION_REQUIRED", status_code=422)
    oid = require_ontology_id(session)
    question_id = case["questionId"]
    branch = None
    if body.release_review:
        from app.modules.versioning import business_gate
        review, _ = await business_gate.checked_review(session, user, body.release_review)
        branch = review if review.get("branchId") else None
    run_code = "ER-" + uuid5(NAMESPACE_URL, digest([oid, user.id, session.info.get("data_purpose"),
                                                     baseline.digest, version, case_id, str(key)] + ([review] if body.release_review else []))).hex
    await get_adapter(session).xact_lock(session, PUBLISH_LOCK)
    run = await session.scalar(select(QaEvalRun).where(QaEvalRun.ontology_id == oid, QaEvalRun.code == run_code))
    if run:
        return {"id": run.code, "status": run.status.value, "at": run.run_at}
    await require_workers_enabled(session)
    await require_idle(session)
    run = QaEvalRun(code=run_code, run_at=clock.now(), trigger_label="基线原题评测",
                    scope="固定原题 1 题", total=0, passed=0, status=RunStatus.queued, operator=user.name,
                    execution_context={"ontologyId": oid, "userId": user.id, "tenantId": user.tenant_id,
                                       "questionIds": [question_id], "releaseCandidate": branch})
    await prepare_run(session, user, run)
    frozen = run.execution_context["questions"]
    if not run.release_id:
        raise AppError("请先发布本体，再复跑本版基线原题", code="BASELINE_RELEASE_REQUIRED", status_code=409)
    if len(frozen) != 1 or digest({"question": frozen[0]["question"], "expect": frozen[0]["expectedPlan"]}) != baseline.definition["questionPins"][question_id]:
        raise AppError("题干或期望已修改，请先修订基线以采用当前题目", code="BASELINE_QUESTION_CHANGED", status_code=409)
    session.add(run)
    await session.flush()
    run.queue_job_id = await defer(session, run.code)
    await audit(session, user, action="qa.baseline.evaluate", target=run.code,
                detail={"baseline": code, "version": version, "case": case_id})
    return {"id": run.code, "status": run.status.value, "at": run.run_at}
