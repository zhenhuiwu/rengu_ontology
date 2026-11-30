"""Resume committed workflow cursors: python -m app.modules.automation.worker --ontology 8."""

import argparse
import asyncio
import sys
from pathlib import Path

if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[3] / ".env", override=False)

from sqlalchemy import and_, exists, or_, select  # noqa: E402

from app.jobs.scope import scoped_sessions, workspace_ids  # noqa: E402
from app.db import models as _models  # noqa: E402, F401
from app.modules.automation.approvals import stamp  # noqa: E402
from app.modules.automation.models import AutomationRun, AutomationStepRun  # noqa: E402
from app.modules.automation.runner import ACTIVE, FUNCTION_LEASE, drive  # noqa: E402
from app.modules.automation.service import execution_now  # noqa: E402
from app.modules.dynamic.models import ActionRun, ActionStatus  # noqa: E402
from app.modules.functions.models import FnJob  # noqa: E402
from app.modules.integration.execution import QUEUED  # noqa: E402
from app.modules.integration.models import CallKind, ReconcileTask, WritebackCall  # noqa: E402


async def resume_workspace(ontology_id):
    sessions = scoped_sessions(ontology_id)
    async with sessions() as session:
        now = execution_now()
        queued = exists(select(WritebackCall.id).where(WritebackCall.action_run_id == ActionRun.id,
            WritebackCall.kind == CallKind.write, WritebackCall.msg == QUEUED))
        manual = exists(select(ReconcileTask.id).where(ReconcileTask.action_run_id == ActionRun.id,
                                                       ReconcileTask.manual.is_(True)))
        # Active runs may still be running/waiting_action before advance classifies waiting_confirmation.
        expired_confirmation = and_(
            AutomationRun.phase == "forward",
            AutomationRun.expires_at.is_not(None),
            AutomationRun.expires_at <= now,
            ActionRun.status.in_((ActionStatus.staged, ActionStatus.approving)),
        )
        approval_due = and_(
            AutomationStepRun.state == "waiting_approval",
            or_(AutomationStepRun.inputs["approval"]["dueAt"].as_string() <= stamp(now),
                and_(AutomationRun.expires_at.is_not(None), AutomationRun.expires_at <= now)),
        )
        ready = exists(select(AutomationStepRun.id).outerjoin(ActionRun, ActionRun.id == AutomationStepRun.action_run_id)
            .outerjoin(FnJob, FnJob.id == AutomationStepRun.function_job_id).where(
            AutomationStepRun.run_id == AutomationRun.id, AutomationStepRun.step_key == AutomationRun.cursor,
            AutomationStepRun.phase == AutomationRun.phase,
            or_(and_(AutomationStepRun.function_job_id.is_not(None), or_(
                    FnJob.state.in_(("succeeded", "failed", "cancelled")),
                    and_(AutomationRun.expires_at.is_not(None), AutomationRun.expires_at <= execution_now(),
                         AutomationRun.state != "cancel_requested"))),
                and_(AutomationStepRun.function_job_id.is_(None), AutomationStepRun.action_run_id.is_(None), or_(AutomationStepRun.state.in_(("pending", "waiting_children")),
                    approval_due, and_(AutomationStepRun.state == "running", AutomationStepRun.started_at < now - FUNCTION_LEASE))),
                and_(AutomationStepRun.action_run_id.is_not(None), or_(
                    ActionRun.status.not_in((ActionStatus.staged, ActionStatus.approving, ActionStatus.unknown)),
                    queued, manual, expired_confirmation)))))
        codes = list(await session.scalars(select(AutomationRun.code).where(AutomationRun.state.in_(ACTIVE), ready)
                                           .order_by(AutomationRun.id).limit(100)))
    # Claims and cursor changes are serialized per run, so API wakeups and another worker may safely overlap.
    slots = asyncio.Semaphore(4)
    async def process(code):
        async with slots:
            await drive(code, ontology_id)
    await asyncio.gather(*(process(code) for code in codes))
    return len(codes)


async def resume_function_workspace(ontology_id):
    """The function worker may wake only flows already waiting for their linked compute job."""
    from app.modules.automation.runner import advance, locked_run
    from app.modules.automation.service import execution_enabled
    from app.modules.functions import jobs

    async with jobs.sessions(ontology_id) as session:
        enabled = await execution_enabled(session)
        ready = exists(select(AutomationStepRun.id).join(FnJob, FnJob.id == AutomationStepRun.function_job_id).where(
            AutomationStepRun.run_id == AutomationRun.id,
            AutomationStepRun.step_key == AutomationRun.cursor,
            AutomationStepRun.phase == AutomationRun.phase,
            or_(FnJob.state.in_(("succeeded", "failed", "cancelled")),
                and_(AutomationRun.expires_at.is_not(None), AutomationRun.expires_at <= execution_now(),
                     AutomationRun.state == "waiting_function"))))
        states = ("waiting_function", "cancel_requested") if enabled else ("cancel_requested",)
        codes = list(await session.scalars(select(AutomationRun.code).where(
            AutomationRun.state.in_(states), ready)
            .order_by(AutomationRun.id).limit(100)))
    for code in codes:
        if enabled:
            await drive(code, ontology_id)
        else:
            async with jobs.sessions(ontology_id) as session, session.begin():
                run = await locked_run(session, code)
                if run is not None and run.state == "cancel_requested":
                    await advance(session, code)
    return len(codes)


async def sweep(timestamp=0):
    from app.common.ontology import WorkspaceInactive
    total = 0
    for ontology_id in await workspace_ids():
        try:
            total += await resume_workspace(ontology_id)
        except WorkspaceInactive:
            continue
    return total


async def main(ontology_id=None):
    from app.db.session import dispose_engine
    try:
        while True:
            if ontology_id:
                await resume_workspace(ontology_id)
            else:
                await sweep()
            await asyncio.sleep(2)
    finally:
        await dispose_engine()


if __name__ == "__main__":
    from app.core.config import get_settings
    from app.core.logging import setup_logging
    setup_logging(get_settings().log_level)
    parser = argparse.ArgumentParser(description="继续持久化流程；未知动作只等待人工对账，不重发")
    parser.add_argument("--ontology", type=int)
    args = parser.parse_args()
    if args.ontology is not None and args.ontology < 1:
        parser.error("--ontology 必须是正整数")
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main(args.ontology))
