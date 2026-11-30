"""Impact and quality checks shared by the release dialog and the publishing transaction."""

from sqlalchemy import select

from app.core.errors import AppError
from app.db.dialects import get_adapter
from app.modules.qa.eval.quality import check_release_quality, definition_snapshot, pending_quality, start_gate_run
from app.modules.versioning.models import OntologyRelease
from app.modules.versioning.repo import ReleaseRepo
from app.modules.versioning.service import PUBLISH_LOCK


async def formal_head(session, lock_version):
    latest = await ReleaseRepo(session).latest()
    if (latest.id if latest else 0) != lock_version:
        raise AppError("本体已在别处变更，请刷新后重新确认", code="VERSION_CONFLICT", status_code=409)
    return latest


async def formal_impact(session, latest, snapshot):
    from app.modules.versioning.impact import scan_release_impact

    baseline = await session.scalar(select(OntologyRelease).where(
        OntologyRelease.scope == "formal", OntologyRelease.change_summary["snapshot"].as_string() == "complete",
    ).order_by(OntologyRelease.id.desc()).limit(1))
    if baseline is None and latest is not None and latest.scope == "formal":
        baseline = latest.parent or latest
    return await scan_release_impact(session, baseline.snapshot, snapshot) if baseline else []


async def formal_precheck(session, user, lock_version, *, start=False):
    if start:
        await get_adapter(session).xact_lock(session, PUBLISH_LOCK)
    latest = await formal_head(session, lock_version)
    impact = await formal_impact(session, latest, await definition_snapshot(session))
    quality = await check_release_quality(session, required=True)
    if start and not impact and quality["enabled"] and quality["code"] not in ("QA_EVAL_GATE_RUNNING", "QA_EVAL_GATE_SELECTED_ONLY"):
        quality = pending_quality(await start_gate_run(session, user))
    from app.modules.versioning.business_gate import status
    return precheck_out(impact, quality, await status(session, user, {"headId": lock_version}))


def precheck_out(impact, quality, business=None):
    return {"impact": impact, "quality": quality, "business": business,
            "blocked": bool(impact) or not quality["passed"] or bool(business and not business["passed"])}


def enforce_impact(impact):
    if impact:
        raise AppError("存在破坏性变更，请先修复受影响资源", code="RELEASE_IMPACT_BLOCKED", status_code=409,
                       details={"impact": impact})


def enforce_quality(quality):
    if not quality["passed"]:
        raise AppError("核心评测门槛未通过", code="FORMAL_RELEASE_QUALITY_BLOCKED", status_code=409, details=quality)
