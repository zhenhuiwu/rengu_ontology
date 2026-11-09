"""Dedicated durable reconciliation worker: python -m app.modules.integration.worker."""

# ruff: noqa: E402

import argparse
import asyncio
import logging
import sys
from pathlib import Path

if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[3] / ".env", override=False)

import procrastinate
from sqlalchemy import or_, select

from app.core import clock
from app.core.config import get_settings
from app.db import models as _models  # noqa: F401
from app.db.session import dispose_engine
from app.jobs.scope import scoped_sessions, workspace_ids
from app.jobs.recovery import ReliableApp
from app.modules.biz import governance as _governance  # noqa: F401
from app.modules.dynamic.catalog import get_list_catalog
from app.modules.dynamic.models import ActionRun, ActionStatus
from app.modules.dynamic.ports import Ports, UnconfiguredAdapters
from app.modules.dynamic.service import DynamicReconciliationListener
from app.modules.integration.emitter import DatabaseEventEmitter
from app.modules.integration.models import CallKind, ReconcileState, ReconcileTask, WritebackCall
from app.modules.integration.reconcile import DatabaseReconcileScheduler, discover, process

QUEUE = "reconcile"
logger = logging.getLogger(__name__)


async def run_selected(ontology_id: int, rule_code: str, system_code: str, after_run: str) -> None:
    """Consume only new queued writes for an explicitly selected rule and system."""
    from app.common.ontology import WorkspaceInactive
    from app.modules.integration.execution import QUEUED, dispatch_one

    sessions = scoped_sessions(ontology_id)
    try:
        async with sessions() as session:
            baseline = await session.scalar(select(ActionRun.id).where(ActionRun.code == after_run))
            if baseline is None:
                raise ValueError("指定工作空间内不存在起始动作，未消费任何记录")
        while True:
            async with sessions() as session:
                ids = list(await session.scalars(
                    select(WritebackCall.id)
                    .join(ActionRun, ActionRun.id == WritebackCall.action_run_id)
                    .where(
                        ActionRun.id > baseline,
                        ActionRun.deleted_at.is_(None),
                        ActionRun.is_seed.is_(False),
                        ActionRun.rule_code == rule_code,
                        ActionRun.sys_code == system_code,
                        ActionRun.status == ActionStatus.unknown,
                        WritebackCall.kind == CallKind.write,
                        WritebackCall.msg == QUEUED,
                    )
                    .order_by(WritebackCall.id)
                    .limit(100)
                ))
            for call_id in ids:
                try:
                    await dispatch_one(call_id, ontology_id)
                except WorkspaceInactive:
                    return
                except Exception:
                    logger.error("Selected action dispatch interrupted: call %s", call_id)
            await asyncio.sleep(2)
    except WorkspaceInactive:
        return
    finally:
        await dispose_engine()


async def sweep(timestamp: int = 0) -> int:
    total = 0
    for ontology_id in await workspace_ids():
        from app.common.ontology import WorkspaceInactive
        try:
            total += await _sweep_workspace(ontology_id)
        except WorkspaceInactive:
            continue
    return total


async def _sweep_workspace(ontology_id: int) -> int:
    sessions = scoped_sessions(ontology_id)
    async with sessions() as session, session.begin():
        await discover(session)
        codes = list(
            await session.scalars(
                select(ActionRun.code)
                .join(ReconcileTask, ReconcileTask.action_run_id == ActionRun.id)
                .where(
                    or_(
                        (ReconcileTask.state == ReconcileState.querying)
                        & (ReconcileTask.next_at <= clock.now()),
                        (ReconcileTask.state != ReconcileState.resolved)
                        & (ActionRun.status == ActionStatus.reconciled),
                    )
                )
                .order_by(ReconcileTask.id)
                .limit(200)
            )
        )
    for code in codes:
        try:
            async with sessions() as session, session.begin():
                scheduler = DatabaseReconcileScheduler(session)
                unavailable = UnconfiguredAdapters()
                ports = Ports(unavailable, DatabaseEventEmitter(session), scheduler, unavailable)
                listener = DynamicReconciliationListener(session, await get_list_catalog(session), ports)
                await process(session, code, listener)
        except Exception:
            logger.exception("Reconciliation transaction failed for %s", code)
    return len(codes)


def build_app() -> procrastinate.App:
    url = get_settings().database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    worker = ReliableApp(connector=procrastinate.PsycopgConnector(conninfo=url))
    task = worker.task(name="action.reconcile", queue=QUEUE, lock="action.reconcile")(sweep)
    worker.periodic(cron="*/15 * * * *", periodic_id="action.reconcile")(task)
    from app.modules.integration.execution import dispatch_queued

    dispatch = worker.task(name="action.dispatch", queue=QUEUE, lock="action.dispatch")(dispatch_queued)
    worker.periodic(cron="* * * * *", periodic_id="action.dispatch")(dispatch)
    from app.modules.automation.worker import sweep as resume_automations
    flows = worker.task(name="automation.resume", queue=QUEUE, lock="automation.resume")(resume_automations)
    worker.periodic(cron="* * * * *", periodic_id="automation.resume")(flows)
    return worker


app = build_app()


async def main(install_schema: bool = False) -> None:
    try:
        async with app.open_async():
            if install_schema:
                row = await app.connector.execute_query_one_async(
                    query="SELECT to_regclass('procrastinate_jobs') IS NOT NULL AS installed"
                )
                if not row["installed"]:
                    await app.schema_manager.apply_schema_async()
                from app.jobs.operations_setup import prepare_queue_operations
                await prepare_queue_operations(app.connector)
                return
            await app.run_worker_async(queues=[QUEUE], concurrency=1, shutdown_graceful_timeout=5)
    finally:
        await dispose_engine()


if __name__ == "__main__":
    from app.core.logging import setup_logging

    setup_logging(get_settings().log_level)
    parser = argparse.ArgumentParser(description="派发尚未发送的动作并处理只读对账；不重发结果未知的写入")
    parser.add_argument("--install-schema", action="store_true")
    parser.add_argument("--ontology", type=int)
    parser.add_argument("--rule")
    parser.add_argument("--system")
    parser.add_argument("--after-run")
    arguments = parser.parse_args()
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    selected = (arguments.ontology, arguments.rule, arguments.system, arguments.after_run)
    if any(value is not None for value in selected):
        if arguments.install_schema or not arguments.ontology or arguments.ontology < 1 or not all(selected):
            parser.error("限定派发需同时提供 --ontology、--rule、--system 和 --after-run")
        asyncio.run(run_selected(*selected))
    else:
        asyncio.run(main(arguments.install_schema))
