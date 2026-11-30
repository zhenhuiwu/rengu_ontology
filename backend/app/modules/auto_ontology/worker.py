"""Consume durable definition jobs in API lifespan or a separate authoring worker."""
import argparse
import asyncio
import logging
import sys
from pathlib import Path

if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[3] / ".env", override=False)

from sqlalchemy import and_, or_, select
from app.common.ontology import WorkspaceInactive
from app.db import models as _models  # noqa: F401
from app.db.session import get_sessionmaker
from app.jobs.scope import scoped_sessions, workspace_ids
from app.modules.auto_ontology import build_jobs as jobs
from app.modules.auto_ontology.models import BuildConversation, BuildJob, BuildPlan

log = logging.getLogger(__name__)


def pool_timeout(error):
    """A checkout wait is congestion, not a failed step. Do not match on the message text."""
    seen = 0
    current = error
    while current is not None and seen < 3:
        if type(current).__name__ == "TimeoutError" and type(current).__module__.startswith("sqlalchemy"):
            return True
        seen += 1
        current = current.__cause__ or current.__context__
    return False


def transient(error):
    if pool_timeout(error):
        return False
    if isinstance(error, (TimeoutError, ConnectionError)):
        return True
    state = getattr(getattr(error, "orig", None), "sqlstate", None)
    if state in ("40001", "40P01", "55P03", "57014") or state and state.startswith("08"):
        return True
    return getattr(error, "status_code", 0) in (429, 502, 503, 504)


async def process(code, ontology_id):
    import time
    from app.modules.qa.wakeup import emit_stream_event, notify_conversation

    sessions = scoped_sessions(ontology_id, worker=False)
    deadline = time.monotonic() + 15.0
    for _ in range(32):
        claim_cancelled_conv = None
        claim_cancelled_job_code = None
        async with sessions() as session:
            prev_state = await session.scalar(select(BuildJob.state).where(BuildJob.code == code))
            token = await jobs.claim(session, code)
            if token is None:
                await session.flush()
                job_row = await session.scalar(
                    select(BuildJob).where(BuildJob.code == code).execution_options(populate_existing=True)
                )
                if job_row is not None and job_row.state == "cancelled" and prev_state != "cancelled":
                    claim_cancelled_job_code = job_row.code
                    if job_row.plan_id is not None:
                        claim_cancelled_conv = await session.scalar(
                            select(BuildConversation.code)
                            .where(BuildConversation.plan_id == job_row.plan_id)
                            .order_by(BuildConversation.id.desc())
                            .limit(1)
                        )
            await session.commit()
        if token is None:
            if claim_cancelled_conv and claim_cancelled_job_code:
                emit_stream_event(
                    ontology_id,
                    claim_cancelled_conv,
                    "build_job_progress",
                    {"jobId": claim_cancelled_job_code, "state": "cancelled", "stage": "已取消"},
                )
                notify_conversation(ontology_id, claim_cancelled_conv)
            return
        try:
            async with asyncio.timeout(90):
                async with sessions() as session:
                    await jobs.advance(session, code, token)
                    _, job_after = await jobs.locked(session, code)
                    next_state = job_after.state if job_after else "completed"
                    completed_steps = job_after.completed_steps if job_after else 0
                    total_steps = len(job_after.snapshot or []) if job_after else 0
                    conv_code = None
                    if job_after is not None and job_after.plan_id is not None:
                        conv_code = await session.scalar(
                            select(BuildConversation.code)
                            .where(BuildConversation.plan_id == job_after.plan_id)
                            .order_by(BuildConversation.id.desc())
                            .limit(1)
                        )
                    await session.commit()
            if conv_code:
                payload = {
                    "jobId": code,
                    "state": next_state,
                    "completedSteps": completed_steps,
                    "totalSteps": total_steps,
                }
                if next_state == "cancelled":
                    payload["stage"] = "已取消"
                emit_stream_event(
                    ontology_id,
                    conv_code,
                    "build_job_progress",
                    payload,
                )
                if next_state == "cancelled":
                    notify_conversation(ontology_id, conv_code)
            if next_state != "queued" or time.monotonic() >= deadline:
                return
            # Yield cleanly to the event loop and immediately advance the next step without sleeping 1s.
            await asyncio.sleep(0)
        except asyncio.CancelledError:
            raise
        except WorkspaceInactive:
            return
        except Exception as error:
            if pool_timeout(error):
                # Leave the lease. The next sweep continues the same job without spending a retry.
                log.warning("Authoring job %s waited on the connection pool", code)
                return
            # Commit acknowledgements can be lost. Fence by the original token before recording any failure.
            err_cancelled_conv = None
            async with sessions() as session:
                _, job = await jobs.locked(session, code)
                if job and job.state == "running" and job.lease_token == token:
                    if await jobs.cancelled(session, job):
                        jobs.finish(session, job, "cancelled", "取消已确认，本次未提交步骤已回滚")
                        if job.plan_id is not None:
                            err_cancelled_conv = await session.scalar(
                                select(BuildConversation.code)
                                .where(BuildConversation.plan_id == job.plan_id)
                                .order_by(BuildConversation.id.desc())
                                .limit(1)
                            )
                    else:
                        jobs.fail(session, job, error, retryable=transient(error))
                await session.commit()
            if err_cancelled_conv:
                emit_stream_event(
                    ontology_id,
                    err_cancelled_conv,
                    "build_job_progress",
                    {"jobId": code, "state": "cancelled", "stage": "已取消"},
                )
                notify_conversation(ontology_id, err_cancelled_conv)
            log.warning("Authoring job %s interrupted (%s)", code, type(error).__name__)
            return


async def sweep(ontology_id=None):
    async with get_sessionmaker()() as session:
        if not await jobs.ready(session):
            return 0
    ids = [ontology_id] if ontology_id is not None else await workspace_ids(include_paused=True)
    count = 0
    for oid in ids:
        try:
            async with scoped_sessions(oid, worker=False)() as session:
                codes = list(await session.scalars(select(BuildJob.code).where(
                    BuildJob.next_run_at <= jobs.now(),
                    or_(BuildJob.state == "queued", BuildJob.state == "cancel_requested",
                        and_(BuildJob.state == "running", BuildJob.lease_until <= jobs.now())),
                ).order_by(BuildJob.next_run_at, BuildJob.id).limit(2)))
            results = await asyncio.gather(*(process(code, oid) for code in codes), return_exceptions=True)
            for code, result in zip(codes, results):
                if isinstance(result, BaseException):
                    log.warning("Authoring job %s interrupted (%s)", code, type(result).__name__)
            count += len(codes)
        except WorkspaceInactive:
            continue
        except Exception as error:
            log.error("Authoring workspace %s interrupted (%s)", oid, type(error).__name__)
    return count


async def loop(ontology_id=None):
    from app.modules.qa.wakeup import pop_pending_authoring_ontologies, wait_authoring

    while True:
        try:
            targeted = pop_pending_authoring_ontologies()
            if ontology_id is not None:
                processed = await sweep(ontology_id)
            elif targeted:
                processed = 0
                for oid in targeted:
                    processed += await sweep(oid)
            else:
                processed = await sweep(None)
        except Exception as error:
            log.error("Authoring sweep interrupted (%s)", type(error).__name__)
            processed = 0
        if processed:
            await asyncio.sleep(0.05)
        else:
            await wait_authoring(3.0)


async def main(ontology_id=None):
    from app.db.session import dispose_engine
    try:
        await loop(ontology_id)
    finally:
        await dispose_engine()


if __name__ == "__main__":
    from app.core.config import get_settings
    from app.core.logging import setup_logging
    setup_logging(get_settings().log_level)
    parser = argparse.ArgumentParser(description="持续保存已提交的本体构建作业")
    parser.add_argument("--ontology", type=int)
    args = parser.parse_args()
    if args.ontology is not None and args.ontology < 1:
        parser.error("--ontology 必须是正整数")
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main(args.ontology))
