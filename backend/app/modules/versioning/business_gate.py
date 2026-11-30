"""Bind acceptance receipts to a particular pre-publication candidate."""
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import APIRouter
from pydantic import Field
from sqlalchemy import select

from app.common.audit import audit
from app.common.auth import CurrentUserDep, check_func
from app.common.context import ViewContextDep, check_writable
from app.common.ontology import require_ontology_id
from app.core.errors import Conflict, Forbidden
from app.db.dialects import get_adapter
from app.db.session import SessionDep
from app.modules.qa.eval.baseline_contracts import Code, StrictModel
from app.modules.qa.eval.baseline_models import BaselineRun
from app.modules.qa.eval.contracts import digest
from app.modules.qa.eval.quality import ENVIRONMENT_KEYS, environment_snapshot, gate_row
from app.modules.qa.models import QaEvalGate
from app.modules.versioning.service import PUBLISH_LOCK

router = APIRouter(prefix="/business-release-gate")


class GateChoice(StrictModel):
    code: Code
    version: int = Field(ge=1)


class GateUpdate(StrictModel):
    previous: str | None = None
    baseline: GateChoice | None


async def settings(session):
    row = await gate_row(session)
    return (row.config or {}).get("businessBaseline") if row else None


@router.put("")
async def configure(body: GateUpdate, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    from app.modules.qa.eval.baselines import revision

    check_writable(ctx.ver, ctx.preview_as)
    check_func(user, "releases", "manage")
    check_func(user, "qa-tuning", "manage")
    if not user.is_ontology_admin:
        raise Forbidden("需要本体管理员配置发布门槛")
    await get_adapter(session).xact_lock(session, PUBLISH_LOCK)
    row = await gate_row(session, locked=True)
    current = (row.config or {}).get("businessBaseline") if row else None
    if (current or {}).get("token") != body.previous:
        raise Conflict("发布基线已由其他人修改，请刷新", code="BUSINESS_GATE_CHANGED")
    new = None
    if body.baseline:
        saved = await revision(session, body.baseline.code, body.baseline.version)
        new = {"code": saved.code, "version": saved.version, "name": saved.definition["name"],
               "definitionDigest": saved.digest, "purpose": session.info.get("data_purpose"), "token": uuid4().hex}
    if row is None:
        row = QaEvalGate(enabled=False, config={})
        session.add(row)
    row.config = {**(row.config or {}), "businessBaseline": new}
    await audit(session, user, action="release.business-gate.configure", target=str(require_ontology_id(session)),
                detail={"code": new["code"], "version": new["version"]} if new else {"enabled": False})
    return {"config": new}


async def checked_review(session, user, review):
    from app.modules.delivery.models import DefinitionBranch
    from app.modules.delivery.service import checked_branch, get_row, version
    from app.modules.versioning.precheck import formal_head

    check_func(user, "releases", "manage")
    if review.branch_id:
        row = await get_row(session, user, DefinitionBranch, review.branch_id, True)
        version(row, review.lock_version)
        preview, candidate = await checked_branch(session, user, row, review.choices, review.review_digest)
        return candidate, preview
    if not user.is_ontology_admin:
        raise Forbidden("需要本体管理员核对正式发布候选")
    await get_adapter(session).xact_lock(session, PUBLISH_LOCK)
    await formal_head(session, review.lock_version)
    return {"headId": review.lock_version}, None


async def environment(session, user):
    full = await environment_snapshot(session, user)
    return {k: full[k] for k in ENVIRONMENT_KEYS}


async def stamp(session, user, config, candidate):
    return {"candidate": candidate, "gateToken": config["token"], "environment": await environment(session, user)}


@asynccontextmanager
async def candidate_view(session, user, preview):
    from app.modules.delivery.service import staged_branch

    if preview is None:
        yield
        return
    # The compiler and its bound readers must share the staged definitions' transaction.
    # Drop derived caches on exit, as the savepoint's working release no longer exists.
    cache = dict(session.info)
    try:
        async with staged_branch(session, user, preview):
            session.info["qa_definition_trial"] = True
            yield
    finally:
        session.info.clear()
        session.info.update(cache)


async def status(session, user, candidate):
    config = await settings(session)
    if not config:
        return {"enabled": False, "passed": True, "config": None, "message": "未启用"}
    result = {"enabled": True, "passed": False, "config": config, "message": "此候选缺少业务验收回执"}
    if config["purpose"] != session.info.get("data_purpose"):
        return {**result, "message": "请使用配置门槛时的授权用途进行验收与发布"}
    context = await stamp(session, user, config, candidate)
    run = await session.scalar(select(BaselineRun).where(
        BaselineRun.ontology_id == require_ontology_id(session), BaselineRun.baseline_code == config["code"],
        BaselineRun.version == config["version"], BaselineRun.actor == user.id,
        BaselineRun.purpose.is_not_distinct_from(config["purpose"]),
        BaselineRun.receipt["releaseGateKey"].as_string() == digest([config["token"], candidate]),
    ).order_by(BaselineRun.id.desc()).limit(1))
    if not run:
        return result
    receipt = run.receipt
    result["runId"] = run.code
    if receipt.get("releaseGate") != context or receipt.get("definitionDigest") != config["definitionDigest"]:
        return {**result, "message": "候选环境或基线版本已变更，请重新验收"}
    passed = receipt.get("status") == "passed"
    return {**result, "passed": passed, "message": "业务验收通过" if passed else "业务验收失败或缺少证据",
            "issues": [{"id": c["id"], "name": c["name"], "reason": c["reason"]} for c in receipt["cases"] if c["status"] != "passed"]}


def enforce(gate):
    if not gate["passed"]:
        raise Conflict(gate["message"], code="RELEASE_BUSINESS_BASELINE_BLOCKED", details=gate)


async def recheck_applied_changes(session, user, approved, head, changes):
    """Legacy CR publishers apply approved definitions before creating their version."""
    from app.modules.qa.eval.baseline_contracts import BaselineRunIn
    from app.modules.qa.eval.baselines import evaluate_baseline, run_rows

    config = approved["config"]
    original = await session.scalar(run_rows(session, user, config["code"]).where(BaselineRun.code == approved["runId"]))
    evidence = {case["id"]: {"runId": case["actual"]["runId"]} for case in original.receipt["cases"]
                if (case.get("actual") or {}).get("runId")}
    candidate = {"headId": head, "changeRequests": sorted(changes)}
    info = dict(session.info)
    try:
        session.info["qa_definition_trial"] = True
        outcome = await evaluate_baseline(config["code"], BaselineRunIn(version=config["version"], evidence=evidence),
                                          session, user, uuid4(), applied_review=candidate)
    finally:
        session.info.clear()
        session.info.update(info)
    if outcome["status"] != "passed":
        raise Conflict("变更单候选未通过业务验收", code="RELEASE_BUSINESS_BASELINE_BLOCKED",
                       details={"issues": [{"id": case["id"], "reason": case["reason"]} for case in outcome["cases"]
                                           if case["status"] != "passed"]})
    return outcome["id"]
