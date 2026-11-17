"""Fence unsent QA-origin operations by their owned conversation's accepted constraint."""

from sqlalchemy import select

from app.common.ontology import require_ontology_id
from app.core.errors import AppError
from app.db.dialects import get_adapter
from app.modules.dynamic.models import ActionRun, ActionStatus, SourceType
from app.modules.qa.models import QaSession, QaTurn

MARKER = "qaWorkbench"
REASON = "当前会话仅允许只读查证和建议，不能发起新操作；原记录仍可查询和核对。"


def settled(run):
    status = getattr(run, "status", None)
    return status in (ActionStatus.succeeded, ActionStatus.reconciled) or (
        status == ActionStatus.unknown and getattr(run, "result_code", None) != "QUEUED"
    )


async def session_state(session, code, *, required=False, expected=None):
    await get_adapter(session).xact_lock(session, f"qa.session.ask.{code}")
    conversation = await session.scalar(
        select(QaSession)
        .where(QaSession.code == code, QaSession.ontology_id == require_ontology_id(session))
        .execution_options(populate_existing=True)
    )
    if conversation is None:
        if required:
            raise AppError(
                "原会话已不可核验，不能派发新操作；请保留原记录核对",
                code="QA_WORKBENCH_SOURCE_UNAVAILABLE",
                status_code=409,
            )
        return None, False
    if expected and (
        conversation.id != expected["sessionPk"] or conversation.owner_id != expected["ownerId"]
    ):
        raise AppError(
            "原会话来源已变化，不能派发新操作", code="QA_WORKBENCH_SOURCE_UNAVAILABLE", status_code=409
        )
    plans = await session.scalars(
        select(QaTurn.sem_plan["workbench"])
        .where(QaTurn.session_id == conversation.id)
        .order_by(QaTurn.seq.desc())
    )
    found, verified, read_only = False, False, False
    for value in plans:
        if not isinstance(value, dict) or value.get("schemaVersion") != 1:
            continue
        found = True
        if type(value.get("readOnlyConstraint")) is not bool:
            raise AppError(
                "原会话执行限制已不可核验，不能派发新操作",
                code="QA_WORKBENCH_SOURCE_UNAVAILABLE",
                status_code=409,
            )
        verified = True
        read_only = value["readOnlyConstraint"] if value.get("constraintScope") != "task" else False
        break
    if (required or found) and not verified:
        raise AppError(
            "原会话执行限制已不可核验，不能派发新操作",
            code="QA_WORKBENCH_SOURCE_UNAVAILABLE",
            status_code=409,
        )
    origin = (
        {
            "schemaVersion": 1,
            "sessionId": conversation.code,
            "sessionPk": conversation.id,
            "ownerId": conversation.owner_id,
        }
        if found
        else None
    )
    return origin, read_only


async def require_session_writable(session, code, *, required=False, expected=None):
    origin, read_only = await session_state(session, code, required=required, expected=expected)
    if read_only:
        raise AppError(REASON, code="QA_WORKBENCH_READ_ONLY", status_code=403)
    return origin


async def origin(session, run):
    candidate, seen = None, set()
    for _ in range(64):
        review = getattr(run, "review_snapshot", None)
        review = review if isinstance(review, dict) else {}
        if isinstance(review.get("goalTask"), dict):
            return None  # Task operations retain their existing task fence and lock order.
        value = review.get(MARKER)
        if isinstance(value, dict):
            if (
                value.get("schemaVersion") != 1
                or not isinstance(value.get("sessionId"), str)
                or type(value.get("sessionPk")) is not int
                or type(value.get("ownerId")) is not int
            ):
                raise AppError("原会话来源不可核验", code="QA_WORKBENCH_SOURCE_UNAVAILABLE", status_code=409)
            return value
        if getattr(run, "source_type", None) == SourceType.qa and getattr(run, "qa_session", None):
            candidate = {"sessionId": run.qa_session}
        parent = getattr(run, "retry_of_id", None)
        if parent is None:
            return candidate
        if parent in seen:
            break
        seen.add(parent)
        run = await session.get(ActionRun, parent)
        if run is None:
            break
    raise AppError(
        "原重试来源不可核验，不能派发新操作", code="QA_WORKBENCH_SOURCE_UNAVAILABLE", status_code=409
    )


async def lock_origin(session, run):
    if settled(run):
        return
    source = await origin(session, run)
    if source:
        await get_adapter(session).xact_lock(session, f"qa.session.ask.{source['sessionId']}")


async def preflight(session, run):
    if settled(run):
        return
    source = await origin(session, run)
    if source:
        pinned = source.get("schemaVersion") == 1
        await require_session_writable(
            session, source["sessionId"], required=pinned, expected=source if pinned else None
        )
