"""Run only durable computation jobs: python -m app.modules.functions.worker --ontology 8."""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[3] / ".env", override=False)

from sqlalchemy import and_, or_, select  # noqa: E402

from app.common.ontology import WorkspaceInactive  # noqa: E402
from app.db import models as _models  # noqa: E402, F401
from app.db.session import get_sessionmaker  # noqa: E402
from app.modules.functions import jobs  # noqa: E402
from app.modules.functions.models import FnJob  # noqa: E402
from app.modules.ontology.models import OntologyWorkspace  # noqa: E402

logger = logging.getLogger(__name__)


async def resume_workspace(ontology_id, *, concurrency=8):
    async with jobs.sessions(ontology_id) as session:
        if not await jobs.available(session):
            return 0
        due = and_(FnJob.next_poll_at.is_not(None), FnJob.next_poll_at <= jobs.now())
        expired_lease = and_(FnJob.lease_until.is_not(None), FnJob.lease_until <= jobs.now())
        codes = list(await session.scalars(select(FnJob.code).where(FnJob.state.in_(jobs.ACTIVE),
                                            or_(due, expired_lease)).order_by(FnJob.id).limit(100)))
    slots = asyncio.Semaphore(concurrency)

    async def process(code):
        async with slots:
            try:
                await jobs.dispatch(code, ontology_id)
            except WorkspaceInactive:
                return
            except Exception as exc:
                logger.error("Function job control interrupted for %s (%s)", code, type(exc).__name__)

    await asyncio.gather(*(process(code) for code in codes))
    from app.modules.automation.worker import resume_function_workspace
    resumed = await resume_function_workspace(ontology_id)
    return len(codes) + resumed


async def sweep(timestamp=0, *, concurrency=8):
    async with get_sessionmaker()() as session:
        if not await jobs.available(session):
            return 0
        # Pausing stops new submissions, while existing task receipts can still be reconciled.
        ontology_ids = list(await session.scalars(select(OntologyWorkspace.id)
                                                  .where(OntologyWorkspace.deleted_at.is_(None))
                                                  .order_by(OntologyWorkspace.id)))
    total = 0
    for ontology_id in ontology_ids:
        try:
            total += await resume_workspace(ontology_id, concurrency=concurrency)
        except WorkspaceInactive:
            continue
        except Exception as exc:
            logger.error("Function job workspace sweep interrupted for %s (%s)", ontology_id, type(exc).__name__)
    return total


async def loop(ontology_id=None, *, concurrency=8):
    while True:
        delay = 2
        try:
            if ontology_id is None:
                processed = await sweep(concurrency=concurrency)
            else:
                processed = await resume_workspace(ontology_id, concurrency=concurrency)
            if processed == 0:
                delay = 5
        except Exception as exc:
            logger.error("Function job sweep interrupted (%s)", type(exc).__name__)
        await asyncio.sleep(delay)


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
    parser = argparse.ArgumentParser(description="派发和核对持久函数任务；未知提交仅查询原任务")
    parser.add_argument("--ontology", type=int)
    args = parser.parse_args()
    if args.ontology is not None and args.ontology < 1:
        parser.error("--ontology 必须是正整数")
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main(args.ontology))
