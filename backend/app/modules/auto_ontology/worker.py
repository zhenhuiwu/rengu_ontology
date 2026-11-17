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
from app.modules.auto_ontology.models import BuildJob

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
    sessions = scoped_sessions(ontology_id, worker=False)
    async with sessions() as session:
        token = await jobs.claim(session, code)
        await session.commit()
    if token is None:
        return
    try:
        async with asyncio.timeout(90):
            async with sessions() as session:
                await jobs.advance(session, code, token)
                await session.commit()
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
        async with sessions() as session:
            _, job = await jobs.locked(session, code)
            if job and job.state == "running" and job.lease_token == token:
                if await jobs.cancelled(session, job):
                    jobs.finish(session, job, "cancelled", "取消已确认，本次未提交步骤已回滚")
                else:
                    jobs.fail(session, job, error, retryable=transient(error))
            await session.commit()
        log.warning("Authoring job %s interrupted (%s)", code, type(error).__name__)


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
    while True:
        try:
            processed = await sweep(ontology_id)
        except Exception as error:
            log.error("Authoring sweep interrupted (%s)", type(error).__name__)
            processed = 0
        await asyncio.sleep(1 if processed else 3)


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
