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


async def run_cycle(
    *,
    ontology_id: int | None = None,
    task_concurrency: int = 2,
    after_by_ontology: dict | None = None,
    run_periodic: bool = False,
    run_events: bool = False,
    include_tasks: bool = True,
) -> int:
    """Execute one bounded pass across all background runtime consumers."""
    handled = 0

    try:
        from app.modules.integration.execution import dispatch_queued

        handled += int(await dispatch_queued() or 0)
    except Exception as exc:
        log.warning("Action dispatch sweep interrupted (%s)", type(exc).__name__)

    try:
        from app.modules.ontology_algebra.scenario_runs import sweep as scenario_sweep

        handled += int(await scenario_sweep(ontology_id) or 0)
    except Exception as exc:
        log.warning("Scenario execution sweep interrupted (%s)", type(exc).__name__)

    try:
        from app.modules.automation.worker import resume_workspace, sweep as automation_sweep

        handled += int(await (resume_workspace(ontology_id) if ontology_id else automation_sweep()) or 0)
    except Exception as exc:
        log.warning("Automation sweep interrupted (%s)", type(exc).__name__)

    if include_tasks:
        try:
            from app.modules.qa.task_worker import sweep as task_sweep

            handled += int(
                await task_sweep(
                    ontology_id=ontology_id,
                    read_only=False,
                    queue="all",
                    concurrency=task_concurrency,
                    include_maintenance=run_periodic,
                    include_events=run_periodic or run_events,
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


async def embedded_runtime_loop(*, interval_s: float = 1.0, periodic_s: float = 60.0) -> None:
    """Single-process embedded consumer loop for dev / lightweight deployments."""
    settings = get_settings()
    concurrency = min(settings.goal_worker_concurrency, max(1, (settings.db_pool_size - 2) // 2), 2)
    after_by_ontology: dict[int, int] = {}

    async def _periodic_loop() -> None:
        await asyncio.sleep(periodic_s)
        while True:
            try:
                from app.modules.qa.task_worker import sweep as task_sweep
                await task_sweep(
                    ontology_id=None,
                    read_only=False,
                    queue="all",
                    concurrency=1,
                    include_maintenance=True,
                )
            except Exception as exc:
                log.warning("Periodic maintenance sweep interrupted (%s)", type(exc).__name__)
            try:
                from app.modules.integration.worker import sweep as reconcile_sweep
                await reconcile_sweep()
            except Exception as exc:
                log.warning("Reconcile sweep interrupted (%s)", type(exc).__name__)
            try:
                from app.modules.dynamic.scheduler import sweep as rule_sweep
                await rule_sweep()
            except Exception as exc:
                log.warning("Rule scheduler sweep interrupted (%s)", type(exc).__name__)
            await asyncio.sleep(periodic_s)

    async def _qa_task_loop() -> None:
        from app.modules.qa.task_worker import sweep as task_sweep
        from app.modules.qa.wakeup import pop_pending_task_ontologies, wait_task

        event_poll_s = 3.0
        last_event_scan = 0.0

        while True:
            handled = 0
            hot_oids = pop_pending_task_ontologies()
            for oid in hot_oids:
                try:
                    handled += int(
                        await task_sweep(
                            ontology_id=oid,
                            read_only=False,
                            queue="all",
                            concurrency=concurrency,
                            include_maintenance=False,
                            include_events=True,
                        )
                        or 0
                    )
                except Exception as exc:
                    log.warning("Targeted QA task sweep for ontology %s interrupted (%s)", oid, type(exc).__name__)
            if not hot_oids:
                now_mono = time.monotonic()
                due_events = (now_mono - last_event_scan) >= event_poll_s
                if due_events:
                    last_event_scan = now_mono
                try:
                    handled += int(
                        await task_sweep(
                            ontology_id=None,
                            read_only=False,
                            queue="all",
                            concurrency=concurrency,
                            include_maintenance=False,
                            include_events=due_events,
                            after_by_ontology=after_by_ontology,
                        )
                        or 0
                    )
                except Exception as exc:
                    log.warning("QA task sweep interrupted (%s)", type(exc).__name__)
            if handled > 0:
                await asyncio.sleep(0)
            else:
                await wait_task(interval_s)

    periodic_task = asyncio.create_task(_periodic_loop())
    qa_task = asyncio.create_task(_qa_task_loop())
    try:
        while True:
            handled = await run_cycle(
                task_concurrency=concurrency,
                after_by_ontology=after_by_ontology,
                run_periodic=False,
                include_tasks=False,
            )
            await asyncio.sleep(0.15 if handled > 0 else interval_s)
    finally:
        qa_task.cancel()
        periodic_task.cancel()
        with suppress(asyncio.CancelledError):
            await qa_task
        with suppress(asyncio.CancelledError):
            await periodic_task


ALL_ROLES = ("tasks", "assistant_queue", "authoring", "mirror", "cdc", "functions")


async def main(*, once: bool = False, ontology_id: int | None = None, roles: tuple[str, ...] = ALL_ROLES) -> None:
    from app.db.session import dispose_engine
    from app.modules.qa.wakeup import pg_listen_loop, wait_task

    settings = get_settings()
    active_roles = set(roles)
    concurrency = min(settings.goal_worker_concurrency, max(1, (settings.db_pool_size - 2) // 2))
    queues = [
        *([queue_tag(ontology_id, "all", False)] if "tasks" in active_roles else []),
        "automation",
        "reconcile",
        "rules",
        "event-delivery",
        "outbox",
        *(r for r in ("assistant_queue", "authoring", "mirror", "cdc", "functions") if r in active_roles and not once),
    ]
    after_by_ontology: dict[int, int] = {}
    last_periodic = 0.0
    side_tasks: list[asyncio.Task[object]] = []
    try:
        async with process_lifespan("worker", queues=queues, concurrency=concurrency):
            if not once:
                side_tasks.append(asyncio.create_task(pg_listen_loop()))
                if "mirror" in active_roles:
                    from app.modules.data.external_mirror import recover_interrupted_mirrors
                    from app.modules.data.mirror_scheduler import loop as mirror_loop

                    with suppress(Exception):
                        await recover_interrupted_mirrors()
                    side_tasks.append(asyncio.create_task(mirror_loop()))
                if "cdc" in active_roles:
                    from app.modules.data.external_cdc import loop as cdc_loop

                    side_tasks.append(asyncio.create_task(cdc_loop()))
                if "functions" in active_roles and settings.function_jobs_enabled:
                    from app.modules.functions.worker import loop as function_loop

                    side_tasks.append(asyncio.create_task(function_loop(concurrency=2)))
                if "authoring" in active_roles:
                    from app.modules.auto_ontology.worker import loop as authoring_loop

                    side_tasks.append(asyncio.create_task(authoring_loop(ontology_id=ontology_id)))
                if "assistant_queue" in active_roles:
                    from app.modules.qa.queue_worker import loop as assistant_queue_loop

                    side_tasks.append(asyncio.create_task(assistant_queue_loop()))

            last_event_scan = 0.0
            while True:
                now = time.monotonic()
                due_periodic = once or (now - last_periodic) >= 60.0
                if due_periodic:
                    last_periodic = now
                due_events = once or due_periodic or (now - last_event_scan) >= 3.0
                if due_events:
                    last_event_scan = now
                handled = await run_cycle(
                    ontology_id=ontology_id,
                    task_concurrency=concurrency,
                    after_by_ontology=after_by_ontology,
                    run_periodic=due_periodic,
                    run_events=due_events,
                    include_tasks="tasks" in active_roles,
                )
                if once:
                    return
                if handled > 0:
                    await asyncio.sleep(0.1)
                else:
                    await wait_task(2.0)
    finally:
        for t in side_tasks:
            t.cancel()
        for t in side_tasks:
            with suppress(asyncio.CancelledError, Exception):
                await t
        with suppress(Exception):
            await dispose_engine()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="统一后台运行队列消费者（目标/助手队列/构建作业/镜像/CDC/函数/流程/事件/规则）")
    parser.add_argument("--once", action="store_true", help="仅执行一轮扫描后退出")
    parser.add_argument("--ontology", type=int, help="仅扫描指定本体工作空间")
    parser.add_argument(
        "--roles",
        default="all",
        help="启用的消费角色，逗号分隔（all 或 tasks,assistant_queue,authoring,mirror,cdc,functions）",
    )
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
    selected = ALL_ROLES if parsed.roles.strip() == "all" else tuple(
        r.strip() for r in parsed.roles.split(",") if r.strip() in ALL_ROLES
    ) or ALL_ROLES
    asyncio.run(main(once=parsed.once, ontology_id=parsed.ontology, roles=selected))
