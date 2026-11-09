"""Dedicated subscriber queue: python -m app.modules.event.worker."""

# ruff: noqa: E402
# CLI environment bootstrap must precede imports that can initialize application settings.

import argparse
import asyncio
import logging
import re
import sys
from datetime import timedelta
from pathlib import Path

if __name__ == "__main__":
    from dotenv import load_dotenv

    # Load before app imports/build_app, regardless of the caller's working directory.
    load_dotenv(Path(__file__).resolve().parents[3] / ".env", override=False)

import procrastinate
from sqlalchemy import cast, exists, or_, select
from sqlalchemy.dialects.postgresql import JSONB

from app.core.config import get_settings
from app.db import models as _models  # noqa: F401
from app.db.session import dispose_engine
from app.jobs.scope import scoped_sessions, workspace_ids
from app.jobs.recovery import ReliableApp
from app.modules.biz import governance as _governance  # noqa: F401
from app.modules.event.delivery import discover, due, execute, execution_now, prepare, recover
from app.modules.event.models import Event, EventDelivery, EventOutcome, EventType

QUEUE = "event-delivery"
logger = logging.getLogger(__name__)


def log_delivery_failure(identity, exc):
    """Driver messages can contain SQL, payloads and credentials; log only structural diagnostics."""
    original = getattr(exc, "orig", None)
    sqlstate = getattr(original, "sqlstate", None) or getattr(exc, "sqlstate", None)
    if not isinstance(sqlstate, str) or not re.fullmatch(r"[A-Z0-9]{5}", sqlstate):
        sqlstate = "unknown"
    frames, trace = [], exc.__traceback__
    while trace:
        module = trace.tb_frame.f_globals.get("__name__", "")
        if module.startswith("app."):
            frames.append(f"{module}:{trace.tb_lineno}")
        trace = trace.tb_next
    logger.error("Event delivery transaction failed: identity=%s type=%s original=%s sqlstate=%s app=%s",
                 identity, type(exc).__name__, type(original).__name__ if original else "none",
                 sqlstate, " > ".join(frames))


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
        await recover(session)
        await discover(session)
        ids = await due(session)
    for delivery_id in ids:
        try:
            async with sessions() as session, session.begin():
                claimed = await prepare(session, delivery_id)
            if claimed:
                async with sessions() as session, session.begin():
                    await execute(session, delivery_id)
        except Exception as exc:
            log_delivery_failure(delivery_id, exc)
    return len(ids)


async def deliver_event(ontology_id: int, event_code: str, subscriber: str) -> int:
    """Process only one explicitly selected event/subscriber, without sweeping other work."""
    sessions = scoped_sessions(ontology_id)
    async with sessions() as session, session.begin():
        event = await session.scalar(select(Event).where(Event.ontology_id == ontology_id, Event.code == event_code))
        subscribers = (event.definition_snapshot or {}).get("subscribers") if event else None
        if (
            not isinstance(subscribers, list)
            or sum(isinstance(item, dict) and item.get("name") == subscriber for item in subscribers) != 1
        ):
            raise ValueError("Selected event must contain the named subscriber exactly once")
        await discover(session, event_code)
        delivery_id = await session.scalar(
            select(EventDelivery.id)
            .join(Event, Event.id == EventDelivery.event_id)
            .where(Event.code == event_code, EventDelivery.subscriber_name == subscriber)
        )
        if delivery_id is not None:
            await recover(session, delivery_id)
    if delivery_id is None:
        return 0
    async with sessions() as session, session.begin():
        claimed = await prepare(session, delivery_id)
    if claimed:
        async with sessions() as session, session.begin():
            await execute(session, delivery_id)
    return int(claimed)


async def run_selected(ontology_id: int, event_type: str, subscriber: str, after_id: int | None = None, *, after_event: str | None = None) -> None:
    from app.common.ontology import WorkspaceInactive
    try:
        if (after_id is None) == (after_event is None) or (after_id is not None and after_id < 0):
            raise ValueError("Select exactly one fixed event boundary")
        if after_event is not None:
            sessions = scoped_sessions(ontology_id)
            async with sessions() as session:
                after_id = await session.scalar(select(Event.id).where(Event.ontology_id == ontology_id, Event.code == after_event))
            if after_id is None:
                raise ValueError("Selected boundary event does not exist in this workspace")
        await _run_selected(ontology_id, event_type, subscriber, after_id)
    except WorkspaceInactive:
        return


async def _run_selected(ontology_id: int, event_type: str, subscriber: str, after_id: int) -> None:
    """Poll only new events of one explicitly configured type after a fixed high-water mark."""
    sessions = scoped_sessions(ontology_id)
    while True:
        async with sessions() as session:
            subscribers = Event.definition_snapshot["subscribers"]
            target = select(EventDelivery.id).where(
                EventDelivery.event_id == Event.id, EventDelivery.subscriber_name == subscriber
            )
            due_target = target.where(
                or_(
                    (EventDelivery.state == "pending")
                    & or_(EventDelivery.next_at.is_(None), EventDelivery.next_at <= execution_now()),
                    (EventDelivery.state == "processing")
                    & (EventDelivery.started_at < execution_now() - timedelta(minutes=5)),
                ),
            )
            codes = list(
                await session.scalars(
                    select(Event.code)
                    .join(EventType, Event.event_type_id == EventType.id)
                    .where(
                        Event.id > after_id,
                        EventType.code == event_type,
                        Event.is_seed.is_(False),
                        Event.is_test.is_(False),
                        Event.outcome.in_((EventOutcome.pending, EventOutcome.partial)),
                        Event.definition_snapshot.is_not(None),
                        cast(subscribers, JSONB).contains([{"name": subscriber}]),
                        or_(~exists(target), exists(due_target)),
                    )
                    .order_by(Event.id)
                    .limit(200)
                )
            )
        for code in codes:
            try:
                await deliver_event(ontology_id, code, subscriber)
            except Exception as exc:
                log_delivery_failure(code, exc)
        await asyncio.sleep(10)


def build_app() -> procrastinate.App:
    url = get_settings().database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    worker = ReliableApp(connector=procrastinate.PsycopgConnector(conninfo=url))
    task = worker.task(name="event.deliver", queue=QUEUE, lock="event.deliver")(sweep)
    worker.periodic(cron="* * * * *", periodic_id="event.deliver")(task)
    from app.jobs import dispatch_outbox

    inbox = worker.task(name="outbox.dispatch", queue=QUEUE, lock="outbox.dispatch")(dispatch_outbox)
    worker.periodic(cron="* * * * *", periodic_id="outbox.dispatch")(inbox)
    return worker


app = build_app()


async def main(install_schema: bool = False) -> None:
    try:
        async with app.open_async():
            row = await app.connector.execute_query_one_async(
                query="SELECT to_regclass('procrastinate_jobs') IS NOT NULL AS installed"
            )
            if not row["installed"] and not install_schema:
                raise SystemExit(
                    "事件队列schema尚未安装；先在backend目录执行 "
                    "python -m app.modules.event.worker --install-schema"
                    "（仅安装队列schema，不运行worker或业务迁移）"
                )
            if install_schema:
                if not row["installed"]:
                    await app.schema_manager.apply_schema_async()
                from app.jobs.operations_setup import prepare_queue_operations
                await prepare_queue_operations(app.connector)
                return
            # Each task keeps its own global lock: event delivery cannot occupy the inbox slot.
            await app.run_worker_async(queues=[QUEUE], concurrency=2, shutdown_graceful_timeout=20)
    finally:
        await dispose_engine()


if __name__ == "__main__":
    from app.core.logging import setup_logging

    setup_logging(get_settings().log_level)
    parser = argparse.ArgumentParser(description="处理明确入站事件的订阅任务；默认不启用HTTP发送")
    parser.add_argument("--install-schema", action="store_true")
    parser.add_argument("--ontology", type=int)
    parser.add_argument("--event-type")
    parser.add_argument("--subscriber")
    boundary = parser.add_mutually_exclusive_group()
    boundary.add_argument("--after-id", type=int)
    boundary.add_argument("--after-event", help="Existing platform event code in the selected workspace; only later event IDs are processed")
    arguments = parser.parse_args()
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    selected = (arguments.ontology, arguments.event_type, arguments.subscriber, arguments.after_id)
    if any(value is not None for value in selected) or arguments.after_event is not None:
        if (
            arguments.install_schema
            or not arguments.ontology or arguments.ontology < 1
            or not arguments.event_type
            or not arguments.subscriber
            or (arguments.after_id is None and not arguments.after_event)
            or (arguments.after_id is not None and arguments.after_id < 0)
        ):
            parser.error("Selected mode requires --ontology, --event-type, --subscriber and exactly one of --after-id or --after-event")
        asyncio.run(run_selected(*selected, after_event=arguments.after_event))
    else:
        asyncio.run(main(arguments.install_schema))
