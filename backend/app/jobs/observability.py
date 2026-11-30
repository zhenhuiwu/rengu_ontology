"""Wall-clock process leases and bounded, payload-free operational sampling."""

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
import logging
from uuid import uuid4

from sqlalchemy import cast, delete, select, text
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.exc import SQLAlchemyError

from app.core.schema import display_time_fields
from app.modules.admin.operations_models import OpsProcess, OpsSample

HEARTBEAT_SECONDS = 20
LIVE_SECONDS = 65
RETENTION_DAYS = 7
CLEANUP_BATCH = 500
COUNT_WINDOW_HOURS = 24
log = logging.getLogger(__name__)
_status = {"processId": None, "lastPersistedAt": None, "error": None}


def now():
    return datetime.now(UTC)  # noqa: TID251 - infrastructure leases use the wall clock


def local_status():
    return display_time_fields(_status, ("lastPersistedAt",))


def is_live(row, observed_at):
    return row.stopped_at is None and timedelta(0) <= observed_at - row.heartbeat_at <= timedelta(seconds=LIVE_SECONDS)


def scheduler_observations(queues):
    observations = {}
    if "mirror" in queues:
        from app.modules.data import mirror_scheduler
        observations["mirror"] = (mirror_scheduler._last_tick, mirror_scheduler._last_error)
    if "cdc" in queues:
        from app.modules.data import external_cdc
        observations["cdc"] = (external_cdc._last_heartbeat, external_cdc._last_error)
    return {role: {"tick": tick.isoformat() if tick else None, "error": error}
            for role, (tick, error) in observations.items()}


async def scheduler_observation(session, role):
    stamp = now()
    # A stopped replica must not hide a still-serving worker.
    matching = select(OpsProcess).where(cast(OpsProcess.queues, JSONB).contains([role]))
    rows = list(await session.scalars(matching.where(
        OpsProcess.stopped_at.is_(None),
        OpsProcess.heartbeat_at.between(stamp - timedelta(seconds=LIVE_SECONDS), stamp),
    ).order_by(OpsProcess.heartbeat_at.desc())))
    if not rows:
        latest = await session.scalar(matching.order_by(OpsProcess.heartbeat_at.desc()).limit(1))
        return {"active": False, "lastHeartbeat": latest.heartbeat_at if latest else None, "error": None,
                "basis": "process_lease"}
    statuses = []
    for row in rows:
        observed = (row.metrics.get("schedulers") or {}).get(role)
        if observed is None:
            statuses.append({"active": True, "lastHeartbeat": row.heartbeat_at, "error": None, "basis": "process_lease"})
            continue
        tick = datetime.fromisoformat(observed["tick"]) if observed.get("tick") else None
        statuses.append({"active": bool(tick and stamp - timedelta(seconds=180) <= tick <= stamp and not observed.get("error")),
                         "lastHeartbeat": tick, "error": observed.get("error"), "basis": "scheduler_tick"})
    return max(statuses, key=lambda item: (item["active"], item["basis"] == "scheduler_tick",
                                            item["lastHeartbeat"] or datetime.min.replace(tzinfo=UTC)))


def display_metrics(metrics):
    result = dict(metrics)
    snapshot = result.get("queueSnapshot")
    if isinstance(snapshot, dict):
        snapshot = display_time_fields(snapshot, ("observedAt",))
        if isinstance(snapshot.get("queues"), list):
            snapshot["queues"] = [display_time_fields(row, ("oldestPendingAt", "lastCompletedAt")) for row in snapshot["queues"]]
        result["queueSnapshot"] = snapshot
    return result


@asynccontextmanager
async def observation_timeout(session):
    # Savepoint rollback restores SET LOCAL on failure; success restores the caller's exact values.
    async with session.begin_nested():
        previous = (await session.execute(text("""
            SELECT current_setting('statement_timeout') AS "statement",
                   current_setting('lock_timeout') AS "lock"
        """))).mappings().one()
        configure = text("SELECT set_config('statement_timeout', :statement, true), set_config('lock_timeout', :lock, true)")
        await session.execute(configure, {"statement": "2000ms", "lock": "500ms"})
        yield
        await session.execute(configure, dict(previous))


async def collect_queue_snapshot(session, observed_at):
    """Index-bounded active jobs and recent terminal events, without job arguments."""
    from app.jobs.recovery import STALE_SECONDS

    active = (await session.execute(text("""
        SELECT j.queue_name AS queue,
          count(*) FILTER (WHERE j.status='todo') AS pending,
          count(*) FILTER (WHERE j.status='doing') AS running,
          count(*) FILTER (WHERE j.status='doing' AND (w.id IS NULL OR w.last_heartbeat<:stale)) AS stalled,
          count(*) FILTER (WHERE j.status='todo' AND (j.scheduled_at IS NULL OR j.scheduled_at<=:now)) AS due,
          min(COALESCE(j.scheduled_at,d.at)) FILTER (WHERE j.status='todo') AS oldest
        FROM procrastinate_jobs j LEFT JOIN procrastinate_workers w ON w.id=j.worker_id
        LEFT JOIN LATERAL (
          SELECT min(at) AS at FROM procrastinate_events WHERE job_id=j.id AND type='deferred'
        ) d ON j.status='todo'
        WHERE j.status IN ('todo','doing') GROUP BY j.queue_name
    """), {"now": observed_at, "stale": observed_at - timedelta(seconds=STALE_SECONDS)})).mappings().all()
    recent = (await session.execute(text("""
        SELECT j.queue_name AS queue,
          count(DISTINCT e.job_id) FILTER (WHERE e.type='failed') AS failed,
          count(DISTINCT e.job_id) FILTER (WHERE e.type='succeeded') AS succeeded,
          max(e.at) AS completed
        FROM procrastinate_events e JOIN procrastinate_jobs j ON j.id=e.job_id
        WHERE e.at>=:cutoff AND e.type IN ('succeeded','failed','cancelled','aborted')
        GROUP BY j.queue_name
    """), {"cutoff": observed_at - timedelta(hours=COUNT_WINDOW_HOURS)})).mappings().all()
    queues = {row["queue"]: dict(row) for row in active}
    for row in recent:
        queues.setdefault(row["queue"], {}).update(dict(row))
    result = []
    for queue, row in sorted(queues.items()):
        oldest = row.get("oldest")
        result.append({"queue": queue, **{key: row.get(key, 0) for key in ("pending", "running", "due", "stalled", "failed", "succeeded")},
                       "oldestPendingAt": oldest.isoformat() if oldest else None,
                       "oldestPendingSeconds": max(0, int((observed_at - oldest).total_seconds())) if oldest else None,
                       "lastCompletedAt": row["completed"].isoformat() if row.get("completed") else None,
                       "countWindowHours": COUNT_WINDOW_HOURS})
    return {"observedAt": observed_at.isoformat(), "available": True, "countWindowHours": COUNT_WINDOW_HOURS, "queues": result}


async def minute_queue_snapshot(observed_at):
    from app.db.session import get_sessionmaker

    try:
        async with get_sessionmaker()() as session, session.begin():
            async with asyncio.timeout(2):
                async with observation_timeout(session):
                    return await collect_queue_snapshot(session, observed_at)
    except (SQLAlchemyError, TimeoutError):
        return {"observedAt": observed_at.isoformat(), "available": False,
                "countWindowHours": COUNT_WINDOW_HOURS, "queues": None, "code": "QUEUE_TELEMETRY_UNAVAILABLE"}


async def _persist(identity, kind, queues, concurrency, started_at, connector, *, stopped=False):
    from app.core.telemetry import snapshot
    from app.db.session import get_sessionmaker, pool_status

    observed_at = now()
    metrics, pools = snapshot(), pool_status()
    if observed := scheduler_observations(queues):
        metrics["schedulers"] = observed
    if connector is not None:
        pool = getattr(connector, "pool", None)
        pools = {**pools, "queue": {"maxSize": getattr(pool, "max_size", None)}}
    values = dict(id=identity, kind=kind, queues=queues, concurrency=concurrency,
                  started_at=started_at, heartbeat_at=observed_at,
                  stopped_at=observed_at if stopped else None, metrics=metrics, pools=pools)
    async with get_sessionmaker()() as session, session.begin():
        await session.execute(insert(OpsProcess).values(**values).on_conflict_do_update(
            index_elements=[OpsProcess.id], set_={key: value for key, value in values.items() if key not in {"id", "started_at"}}))
        bucket_at = observed_at.replace(second=0, microsecond=0)
        exists = await session.scalar(select(OpsSample.id).where(OpsSample.process_id == identity, OpsSample.bucket_at == bucket_at))
        if exists is None:
            sample_metrics = dict(metrics)
            if kind == "api":
                sample_metrics["queueSnapshot"] = await minute_queue_snapshot(observed_at)
            sample = dict(process_id=identity, kind=kind, bucket_at=bucket_at,
                          observed_at=observed_at, metrics=sample_metrics, pools=pools, queues=queues)
            await session.execute(insert(OpsSample).values(**sample).on_conflict_do_nothing(
                index_elements=[OpsSample.process_id, OpsSample.bucket_at]))
        cutoff = observed_at - timedelta(days=RETENTION_DAYS)
        old_samples = select(OpsSample.id).where(OpsSample.observed_at < cutoff).order_by(OpsSample.id).limit(CLEANUP_BATCH).with_for_update(skip_locked=True)
        await session.execute(delete(OpsSample).where(OpsSample.id.in_(old_samples)))
        old_processes = select(OpsProcess.id).where(
            OpsProcess.heartbeat_at < cutoff,
            ~select(OpsSample.id).where(OpsSample.process_id == OpsProcess.id).exists(),
        ).order_by(OpsProcess.heartbeat_at).limit(CLEANUP_BATCH).with_for_update(skip_locked=True)
        await session.execute(delete(OpsProcess).where(OpsProcess.id.in_(old_processes)))
    _status.update(lastPersistedAt=observed_at.isoformat(), error=None)


async def _safe_persist(*args, **kwargs):
    try:
        await asyncio.wait_for(_persist(*args, **kwargs), timeout=5)
    except Exception as error:
        _status["error"] = "PROCESS_HEARTBEAT_UNAVAILABLE"
        log.warning("Process telemetry unavailable (%s)", type(error).__name__)


@asynccontextmanager
async def process_lifespan(kind, *, queues, concurrency, connector=None):
    if kind not in {"api", "worker"} or type(concurrency) is not int or concurrency < 0:
        raise ValueError("Invalid process telemetry registration")
    identity, started_at = str(uuid4()), now()
    queues = sorted(set(queues))
    _status.update(processId=identity, lastPersistedAt=None, error=None)
    args = (identity, kind, queues, concurrency, started_at, connector)
    async def heartbeat():
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            await _safe_persist(*args)

    task = None
    try:
        await _safe_persist(*args)
        task = asyncio.create_task(heartbeat())
        yield identity
    finally:
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        await _safe_persist(*args, stopped=True)
