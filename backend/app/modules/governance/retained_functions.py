"""Retained function values need a matching immutable version and current source evidence."""

from sqlalchemy import select

from app.core.errors import Forbidden
from app.modules.governance.dynamic_guard import REASON, context
from app.modules.governance.policy import enforce
from app.modules.static.lineage import identity


def source_matches(created_at, watermark, version, current_version, *, snapshot=None, current_snapshot=None):
    return (
        created_at is not None
        and watermark is not None
        and created_at > watermark
        and isinstance(version, str)
        and version == current_version
        and (snapshot is None or snapshot == current_snapshot)
    )


async def authorize_function_record(session, user, code, version, created_at, *, snapshot=None):
    ctx = await context(session, user)
    if ctx is None:
        return
    if ctx["watermark"] is None:
        raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
    from app.modules.functions.models import FnVersion, Function
    from app.modules.functions.service import version_order

    record = (await session.execute(
        select(Function, FnVersion)
        .join(FnVersion, FnVersion.function_id == Function.id)
        .where(Function.ontology_id == user.ontology_id, FnVersion.ontology_id == user.ontology_id,
               Function.code == code, Function.status == "published", FnVersion.is_seed.is_(False))
        .order_by(*version_order()).limit(1).execution_options(populate_existing=True)
    )).one_or_none()
    if record is None:
        raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
    function, current = record
    watermark = max((stamp for stamp in (
        ctx["watermark"], function.updated_at, current.created_at, current.at
    ) if stamp is not None), default=None)
    # Older fixed versions have no retained per-version dependency graph to prove their labels.
    if not source_matches(created_at, watermark, version, current.ver,
                          snapshot=snapshot, current_snapshot=current.snapshot):
        raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
    await enforce(session, user, [identity("function", code)], "read", unmasked=True)


async def authorize_plan_record(session, user, plan, created_at):
    ctx = await context(session, user)
    if ctx is None:
        return
    if not source_matches(created_at, ctx["watermark"], "plan", "plan"):
        raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
    for step in plan.steps:
        if step.kind == "function":
            await authorize_function_record(session, user, step.target, step.version, created_at)
        calls = ([step] if step.kind == "action" else []) + ([step.compensation] if step.compensation else [])
        for call in calls:
            if str(call.version) != ctx["allowed"]["action"].get(call.target):
                raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
            await enforce(session, user, [identity("action", call.target)], "read", unmasked=True)
