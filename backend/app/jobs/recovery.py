"""Retire only orphaned periodic queue shells; never retry a business operation."""

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import timedelta
import logging
import re
from types import SimpleNamespace
import zlib

import procrastinate

log = logging.getLogger(__name__)
STALE_SECONDS = 120
PERIODIC = frozenset({
    ("events", "event.redeliver_failed"), ("outbox", "outbox.dispatch"),
    ("maintenance", "admin.expire_api_keys"),
    ("event-delivery", "event.deliver"), ("event-delivery", "outbox.dispatch"),
    ("reconcile", "action.reconcile"), ("reconcile", "action.dispatch"),
    ("rules", "rule.sweep"), ("qa_pages", "qa.page.sweep"),
    ("quality", "quality.sweep"),
    ("qa-eval", "qa.eval.generate"), ("qa-eval", "qa.eval.daily"),
    ("functions", "function.jobs"), ("reconcile", "automation.resume"),
})


def ownership_key(job_id):
    return zlib.crc32(f"procrastinate.periodic.{job_id}".encode())


def recoverable(row):
    args = row["args"]
    if ((row["queue_name"], row["task_name"]) not in PERIODIC or row["status"] != "doing"
            or not isinstance(args, dict) or set(args) - {"timestamp"}
            or "timestamp" in args and type(args["timestamp"]) is not int):
        return False
    observed = row.get("last_heartbeat") or row.get("started_at")
    return observed is not None and row["checked_at"] - observed > timedelta(seconds=STALE_SECONDS)


async def periodic_ownership(call_next, context, worker):
    job = context.job
    if (job.queue, job.task_name) not in PERIODIC:
        return await call_next()
    connector = context.app.connector
    async with connector.pool.connection() as connection:
        key = ownership_key(job.id)
        try:
            await connection.execute("SELECT pg_advisory_lock(%s)", (key,))
            await connection.commit()
            rows = await connector.execute_query_all_async_with_connection(
                connection, query="""SELECT id FROM procrastinate_jobs
                WHERE id=%(id)s AND status='doing' AND worker_id IS NOT DISTINCT FROM %(owner)s""",
                id=job.id, owner=job.worker_id,
            )
            if not rows:
                raise RuntimeError("Periodic queue ownership changed before execution")
            await connection.commit()
            return await call_next()
        finally:
            try:
                await connection.rollback()
                await connection.execute("SELECT pg_advisory_unlock(%s)", (key,))
                await connection.commit()
            except BaseException:
                await connection.close()  # A connection with an uncertain session lock cannot reenter the pool.
                raise


async def recover_periodic(app, queues=None):
    active = {(entry.task.queue, entry.task.name) for entry in app.periodic_registry.periodic_tasks.values()}
    allowed = PERIODIC & active
    if queues is not None:
        allowed = {item for item in allowed if item[0] in queues}
    count = 0
    for queue, task in sorted(allowed):
        candidates = await app.job_manager.get_stalled_jobs(
            queue=queue, task_name=task, seconds_since_heartbeat=STALE_SECONDS,
        )
        for candidate in list(candidates)[:100]:
            connector = app.connector
            async with connector.pool.connection() as connection, connection.transaction():
                rows = await connector.execute_query_all_async_with_connection(
                    connection, query="""SELECT j.id, j.queue_name, j.task_name, j.args, j.status, j.worker_id,
                    clock_timestamp() AS checked_at,
                    (SELECT max(at) FROM procrastinate_events WHERE job_id=j.id AND type='started') AS started_at
                    FROM procrastinate_jobs j WHERE j.id=%(id)s FOR UPDATE OF j SKIP LOCKED""",
                    id=candidate.id,
                )
                if not rows:
                    continue
                row = rows[0]
                if (row["queue_name"], row["task_name"]) not in allowed:
                    continue
                owners = await connector.execute_query_all_async_with_connection(
                    connection, query="""SELECT last_heartbeat FROM procrastinate_workers
                    WHERE id=%(owner)s FOR UPDATE""", owner=row["worker_id"],
                )
                row["last_heartbeat"] = owners[0]["last_heartbeat"] if owners else None
                if not recoverable(row):
                    continue
                held = await connector.execute_query_one_async_with_connection(
                    connection, query="SELECT pg_try_advisory_xact_lock(%(key)s) AS acquired",
                    key=ownership_key(row["id"]),
                )
                if not held["acquired"]:
                    continue
                await connector.execute_query_one_async_with_connection(
                    connection, query="SELECT procrastinate_finish_job_v1(%(id)s, 'failed', false)", id=row["id"],
                )
            count += 1
            log.warning("Retired orphan periodic shell: queue=%s task=%s job=%s; business work was not replayed",
                        queue, task, candidate.id)
    return count


async def _recovery_loop(app, queues):
    while True:
        await asyncio.sleep(30)
        try:
            await recover_periodic(app, queues)
        except Exception as error:
            log.error("Periodic recovery unavailable: %s", type(error).__name__)


class _SessionConnector:
    """Use the same recovery guards inside the HTTP audit transaction."""

    def __init__(self, session):
        self.session = session
        self.pool = SimpleNamespace(connection=self.connection)

    @asynccontextmanager
    async def connection(self):
        yield self

    def transaction(self):
        return self.session.begin_nested()

    async def execute_query_all_async_with_connection(self, connection, *, query, **values):
        from sqlalchemy import text

        query = re.sub(r"%\((\w+)\)s", r":\1", query)
        return [dict(row) for row in (await self.session.execute(text(query), values)).mappings()]

    async def execute_query_one_async_with_connection(self, connection, *, query, **values):
        rows = await self.execute_query_all_async_with_connection(connection, query=query, **values)
        return rows[0]


async def recover_registered_periodic(session):
    """Retire fixed registered shells atomically with the caller's human audit."""
    from sqlalchemy import text

    # Daily model evaluation is opt-in and cannot be enabled by an operations request.
    allowed = PERIODIC - {("qa-eval", "qa.eval.daily")}

    async def candidates(*, queue, task_name, seconds_since_heartbeat):
        rows = await session.scalars(text("""
            SELECT j.id FROM procrastinate_jobs j
            LEFT JOIN procrastinate_workers w ON w.id=j.worker_id
            WHERE j.queue_name=:queue AND j.task_name=:task AND j.status='doing'
              AND (w.id IS NULL OR w.last_heartbeat < clock_timestamp() - make_interval(secs=>:seconds))
            ORDER BY j.id LIMIT 100
        """), {"queue": queue, "task": task_name, "seconds": seconds_since_heartbeat})
        return [SimpleNamespace(id=identity) for identity in rows]

    app = SimpleNamespace(
        connector=_SessionConnector(session), job_manager=SimpleNamespace(get_stalled_jobs=candidates),
        periodic_registry=SimpleNamespace(periodic_tasks={
            (queue, task): SimpleNamespace(task=SimpleNamespace(queue=queue, name=task))
            for queue, task in allowed
        }),
    )
    return await recover_periodic(app)


class ReliableApp(procrastinate.App):
    """Use the public worker lifecycle and middleware hooks for every existing CLI."""

    def __init__(self, **kwargs):
        defaults = dict(kwargs.pop("worker_defaults", None) or {})
        defaults["worker_middleware"] = [periodic_ownership, *defaults.get("worker_middleware", [])]
        super().__init__(worker_defaults=defaults, **kwargs)

    async def run_worker_async(self, **kwargs):
        from app.jobs.observability import process_lifespan

        queues = kwargs.get("queues", self.worker_defaults.get("queues"))
        concurrency = kwargs.get("concurrency", self.worker_defaults.get("concurrency", 1))
        async with process_lifespan("worker", queues=queues if queues is not None else ["*"],
                                    concurrency=concurrency, connector=self.connector):
            await recover_periodic(self, queues)
            recovery = asyncio.create_task(_recovery_loop(self, queues))
            try:
                await super().run_worker_async(**kwargs)
            finally:
                recovery.cancel()
                with suppress(asyncio.CancelledError):
                    await recovery
