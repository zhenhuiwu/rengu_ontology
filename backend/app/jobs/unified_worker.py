"""Unified background runtime worker: tasks, automations, actions, events, rules, and outbox.

Usage:
    python -m app.jobs.unified_worker
    python -m app.jobs.unified_worker --once
    python -m app.jobs.unified_worker --ontology 6
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from contextlib import suppress
from pathlib import Path

if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env", override=False)

from app.core.config import get_settings
from app.db import models as _models  # noqa: F401
from app.jobs.observability import process_lifespan
from app.modules.qa.task_health import queue_tag

log = logging.getLogger(__name__)


async def run_cycle(*, ontology_id: int | None = None, task_concurrency: int = 2, after_by_ontology: dict | None = None, run_periodic: bool = False) -> int:
    """Execute one bounded pass across all background runtime consumers."""
    handled = 0

    try:
        from app.modules.integration.execution import dispatch_queued

        handled += int(await dispatch_queued() or 0)
    except Exception as exc:
        log.warning("Action dispatch sweep interrupted (%s)", type(exc).__name__)

    try:
        from app.modules.automation.worker import resume_workspace, sweep as automation_sweep

        handled += int(await (resume_workspace(ontology_id) if ontology_id else automation_sweep()) or 0)
    except Exception as exc:
        log.warning("Automation sweep interrupted (%s)", type(exc).__name__)

    try:
        from app.modules.qa.task_worker import sweep as task_sweep

        handled += int(
            await task_sweep(
                ontology_id=ontology_id,
                read_only=False,
                queue="all",
                concurrency=task_concurrency,
                include_maintenance=True,
                after_by_ontology=after_by_ontology,
            )
            or 0
        )
    except Exception as exc:
        log.warning("QA task sweep interrupted (%s)", type(exc).__name__)

    try:
        from app.modules.event.worker import _sweep_workspace, sweep as event_sweep

        handled += int(await (_sweep_workspace(ontology_id) if ontology_id else event_sweep()) or 0)
    except Exception as exc:
        log.warning("Event delivery sweep interrupted (%s)", type(exc).__name__)

    try:
        from app.modules.notifications.service import dispatch_subscriptions

        handled += int(await dispatch_subscriptions() or 0)
    except Exception as exc:
        log.warning("Outbox subscription sweep interrupted (%s)", type(exc).__name__)

    if run_periodic:
        try:
            from app.modules.integration.worker import sweep as reconcile_sweep

            handled += int(await reconcile_sweep() or 0)
        except Exception as exc:
            log.warning("Reconcile sweep interrupted (%s)", type(exc).__name__)
        try:
            from app.modules.dynamic.scheduler import sweep as rule_sweep

            handled += int(await rule_sweep() or 0)
        except Exception as exc:
            log.warning("Rule scheduler sweep interrupted (%s)", type(exc).__name__)

    return handled


async def embedded_runtime_loop(*, interval_s: float = 2.0, periodic_s: float = 60.0) -> None:
    """Single-process embedded consumer loop for dev / lightweight deployments."""
    settings = get_settings()
    concurrency = min(settings.goal_worker_concurrency, max(1, (settings.db_pool_size - 2) // 2), 2)
    after_by_ontology: dict[int, int] = {}
    last_periodic = 0.0
    while True:
        now = time.monotonic()
        due_periodic = (now - last_periodic) >= periodic_s
        if due_periodic:
            last_periodic = now
        await run_cycle(
            task_concurrency=concurrency,
            after_by_ontology=after_by_ontology,
            run_periodic=due_periodic,
        )
        await asyncio.sleep(interval_s)


async def main(*, once: bool = False, ontology_id: int | None = None) -> None:
    from app.db.session import dispose_engine

    settings = get_settings()
    concurrency = min(settings.goal_worker_concurrency, max(1, (settings.db_pool_size - 2) // 2))
    queues = [
        queue_tag(ontology_id, "all", False),
        "automation",
        "reconcile",
        "rules",
        "event-delivery",
        "outbox",
    ]
    after_by_ontology: dict[int, int] = {}
    last_periodic = 0.0
    try:
        async with process_lifespan("worker", queues=queues, concurrency=concurrency):
            while True:
                now = time.monotonic()
                due_periodic = once or (now - last_periodic) >= 60.0
                if due_periodic:
                    last_periodic = now
                await run_cycle(
                    ontology_id=ontology_id,
                    task_concurrency=concurrency,
                    after_by_ontology=after_by_ontology,
                    run_periodic=due_periodic,
                )
                if once:
                    return
                await asyncio.sleep(2.0)
    finally:
        with suppress(Exception):
            await dispose_engine()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="统一后台运行队列消费者（目标/流程/动作/事件/规则/通知）")
    parser.add_argument("--once", action="store_true", help="仅执行一轮扫描后退出")
    parser.add_argument("--ontology", type=int, help="仅扫描指定本体工作空间")
    args = parser.parse_args(argv)
    if args.ontology is not None and args.ontology < 1:
        parser.error("--ontology 必须为正整数")
    return args


if __name__ == "__main__":
    from app.core.logging import setup_logging

    setup_logging(get_settings().log_level)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    parsed = parse_args()
    asyncio.run(main(once=parsed.once, ontology_id=parsed.ontology))
