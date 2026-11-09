"""Offline regression definitions. No application startup or database is required."""

import asyncio
from datetime import UTC, datetime, timedelta
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.core.errors import AppError, Forbidden
from app.jobs import observability, recovery
from app.modules.admin import operations


def test_process_liveness_rejects_stale_stopped_and_future_heartbeats():
    observed = datetime(2026, 11, 7, tzinfo=UTC)
    process = SimpleNamespace(heartbeat_at=observed, stopped_at=None)
    assert observability.is_live(process, observed)
    process.heartbeat_at = observed - timedelta(seconds=66)
    assert not observability.is_live(process, observed)
    process.heartbeat_at = observed + timedelta(seconds=1)
    assert not observability.is_live(process, observed)
    process.heartbeat_at, process.stopped_at = observed, observed
    assert not observability.is_live(process, observed)


@pytest.mark.asyncio
async def test_process_lifecycle_records_stop_after_startup_failure(monkeypatch):
    calls = []

    async def record(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(observability, "_safe_persist", record)
    with pytest.raises(RuntimeError):
        async with observability.process_lifespan("worker", queues=["rules"], concurrency=1):
            raise RuntimeError("startup failed")
    assert len(calls) == 2
    assert calls[0][0][0] == calls[1][0][0]
    assert calls[0][0][2] == ["rules"]
    assert calls[1][1] == {"stopped": True}


@pytest.mark.asyncio
async def test_failed_heartbeat_is_degraded_without_breaking_business(monkeypatch):
    async def unavailable(*args, **kwargs):
        raise RuntimeError("private driver detail must never be logged")

    monkeypatch.setattr(observability, "_persist", unavailable)
    await observability._safe_persist()
    assert observability.local_status()["error"] == "PROCESS_HEARTBEAT_UNAVAILABLE"


@pytest.mark.asyncio
async def test_operational_reads_require_explicit_workspace_and_human(monkeypatch):
    user = SimpleNamespace(api_scopes=None, is_service_account=False, ontology_ids=None)
    request = SimpleNamespace(headers={})
    with pytest.raises(AppError) as missing:
        await operations.authorize(None, user, request)
    assert missing.value.code == "ONTOLOGY_CONTEXT_REQUIRED"
    user.api_scopes = ("meta:read",)
    request.headers = {"X-Ontology-Id": "2"}
    with pytest.raises(Forbidden):
        await operations.authorize(None, user, request)

    async def forbidden_workspace(*args):
        raise Forbidden("not a member")

    user.api_scopes = None
    monkeypatch.setattr(operations, "bind_workspace", forbidden_workspace)
    with pytest.raises(Forbidden):
        await operations.authorize(None, user, request)


@pytest.mark.asyncio
async def test_manual_recovery_shares_audit_transaction_and_excludes_daily(monkeypatch):
    session = object()

    async def recover(app):
        assert app.connector.session is session
        active = set(app.periodic_registry.periodic_tasks)
        assert active <= recovery.PERIODIC
        assert ("qa-eval", "qa.eval.daily") not in active
        return 2

    monkeypatch.setattr(recovery, "recover_periodic", recover)
    assert await recovery.recover_registered_periodic(session) == 2


@pytest.mark.parametrize("queue,task", [("functions", "function.jobs"), ("reconcile", "automation.resume")])
def test_added_periodic_shells_still_reject_business_arguments(queue, task):
    observed = datetime(2026, 11, 7, tzinfo=UTC)
    row = dict(queue_name=queue, task_name=task, args={"timestamp": 1}, status="doing",
               checked_at=observed, last_heartbeat=observed - timedelta(seconds=121))
    assert recovery.recoverable(row)
    row["args"] = {"run_code": "do-not-replay"}
    assert not recovery.recoverable(row)


@pytest.mark.asyncio
async def test_queue_sample_failure_remains_unknown(monkeypatch):
    from app.db import session as sessions

    @asynccontextmanager
    async def transaction():
        yield

    async def execute(*args):
        return None

    async def unavailable(*args):
        raise SQLAlchemyError("unavailable")

    session = SimpleNamespace(begin=transaction, execute=execute)

    @asynccontextmanager
    async def open_session():
        yield session

    monkeypatch.setattr(sessions, "get_sessionmaker", lambda: open_session)
    monkeypatch.setattr(observability, "observation_timeout", lambda session: transaction())
    monkeypatch.setattr(observability, "collect_queue_snapshot", unavailable)
    result = await observability.minute_queue_snapshot(datetime(2026, 11, 7, tzinfo=UTC))
    assert result["available"] is False
    assert result["queues"] is None
    assert result["countWindowHours"] == 24


@pytest.mark.asyncio
async def test_queue_history_scans_once_per_api_minute(monkeypatch):
    from app.core import telemetry
    from app.db import session as sessions

    observed = datetime(2026, 11, 7, tzinfo=UTC)
    stored, scans = [], []

    @asynccontextmanager
    async def transaction():
        yield

    async def execute(statement):
        if statement.is_insert and statement.table.name == "ops_sample":
            stored.append(statement)

    async def scalar(statement):
        return 1 if stored else None

    session = SimpleNamespace(begin=transaction, execute=execute, scalar=scalar)

    @asynccontextmanager
    async def open_session():
        yield session

    async def queue_sample(*args):
        scans.append(True)
        return {"available": True, "observedAt": observed.isoformat(), "queues": [], "countWindowHours": 24}

    monkeypatch.setattr(observability, "now", lambda: observed)
    monkeypatch.setattr(observability, "minute_queue_snapshot", queue_sample)
    monkeypatch.setattr(telemetry, "snapshot", lambda: {"http": [], "db": []})
    monkeypatch.setattr(sessions, "get_sessionmaker", lambda: open_session)
    monkeypatch.setattr(sessions, "pool_status", lambda: {})
    args = ("same-process", "api", [], 0, observed, None)
    await observability._persist(*args)
    await observability._persist(*args)
    assert len(scans) == len(stored) == 1


@pytest.mark.asyncio
async def test_empty_dedicated_queues_require_observed_workers(monkeypatch):
    async def empty(*args):
        return {"queues": []}

    monkeypatch.setattr(operations, "collect_queue_snapshot", empty)
    observed = datetime(2026, 11, 7, tzinfo=UTC)
    missing = await operations.queue_rows(None, observed, [])
    assert {row["queue"] for row in missing} == {"rules", "qa_pages"}
    assert all(row["health"] == "no_worker" and row["liveWorkers"] == 0 for row in missing)
    unavailable = await operations.queue_rows(None, observed, None)
    assert all(row["health"] == "unobserved" and row["liveWorkers"] is None for row in unavailable)


@pytest.mark.asyncio
async def test_observation_timeout_restores_existing_transaction_settings():
    calls = []

    @asynccontextmanager
    async def transaction():
        yield

    async def execute(statement, parameters=None):
        if parameters is None:
            return SimpleNamespace(mappings=lambda: SimpleNamespace(one=lambda: {"statement": "37s", "lock": "1s"}))
        calls.append(parameters)

    session = SimpleNamespace(begin_nested=transaction, execute=execute)
    async with observability.observation_timeout(session):
        assert calls == [{"statement": "2000ms", "lock": "500ms"}]
    assert calls[-1] == {"statement": "37s", "lock": "1s"}


def test_operational_display_formats_copies_without_mutating_samples(monkeypatch):
    from zoneinfo import ZoneInfo
    from app.core import schema

    monkeypatch.setattr(schema, "_tz", lambda: ZoneInfo("Asia/Shanghai"))
    timestamp = "2026-11-07T01:02:03+00:00"
    original = {"queueSnapshot": {"observedAt": timestamp, "available": True,
                                  "queues": [{"oldestPendingAt": timestamp, "lastCompletedAt": None}]}}
    displayed = observability.display_metrics(original)
    assert displayed["queueSnapshot"]["observedAt"] == "2026-11-07 09:02:03"
    assert displayed["queueSnapshot"]["queues"][0]["oldestPendingAt"] == "2026-11-07 09:02:03"
    assert original["queueSnapshot"]["observedAt"] == timestamp
    assert original["queueSnapshot"]["queues"][0]["oldestPendingAt"] == timestamp


@pytest.mark.asyncio
async def test_recovery_connector_keeps_values_and_uses_request_savepoints():
    calls, marker = [], object()

    async def execute(statement, values):
        calls.append((str(statement), values))
        return SimpleNamespace(mappings=lambda: [{"acquired": True}])

    session = SimpleNamespace(execute=execute, begin_nested=lambda: marker)
    connector = recovery._SessionConnector(session)
    assert connector.transaction() is marker
    assert await connector.execute_query_one_async_with_connection(
        connector, query="SELECT pg_try_advisory_xact_lock(%(key)s) AS acquired", key=17,
    ) == {"acquired": True}
    assert calls == [("SELECT pg_try_advisory_xact_lock(:key) AS acquired", {"key": 17})]


@pytest.mark.asyncio
async def test_component_deadline_aborts_request_transaction(monkeypatch):
    @asynccontextmanager
    async def transaction(session):
        yield

    async def expired():
        raise TimeoutError

    monkeypatch.setattr(operations, "observation_timeout", transaction)
    degraded = []
    with pytest.raises(AppError) as failure:
        await operations.read_component(None, degraded, "WORKSPACE_TELEMETRY_UNAVAILABLE", expired)
    assert failure.value.code == "OPERATIONS_OBSERVATION_TIMEOUT"
    assert failure.value.status_code == 503
    assert degraded == []


@pytest.mark.asyncio
async def test_cancelled_queue_observer_is_closed_before_heartbeat_continues(monkeypatch):
    from app.core import telemetry
    from app.db import session as sessions

    observed = datetime(2026, 11, 7, tzinfo=UTC)
    parent = SimpleNamespace(poisoned=False)
    observer = SimpleNamespace(poisoned=False, closed=False)
    samples, opened = [], []

    @asynccontextmanager
    async def transaction():
        yield

    async def parent_execute(statement):
        assert parent.poisoned is False
        if statement.is_insert and statement.table.name == "ops_sample":
            assert observer.poisoned and observer.closed
            samples.append(statement)

    async def scalar(statement):
        return None

    parent.begin, parent.execute, parent.scalar = transaction, parent_execute, scalar
    observer.begin = transaction

    @asynccontextmanager
    async def open_session():
        chosen = parent if not opened else observer
        opened.append(chosen)
        try:
            yield chosen
        finally:
            if chosen is observer:
                observer.closed = True

    @asynccontextmanager
    async def query_deadline(seconds):
        try:
            yield
        except asyncio.CancelledError:
            raise TimeoutError from None

    @asynccontextmanager
    async def query_transaction(session):
        assert session is observer
        yield

    async def cancelled_query(session, timestamp):
        assert session is observer
        session.poisoned = True
        raise asyncio.CancelledError

    monkeypatch.setattr(observability.asyncio, "timeout", query_deadline)
    monkeypatch.setattr(observability, "observation_timeout", query_transaction)
    monkeypatch.setattr(observability, "collect_queue_snapshot", cancelled_query)
    monkeypatch.setattr(observability, "now", lambda: observed)
    monkeypatch.setattr(telemetry, "snapshot", lambda: {"http": [], "db": []})
    monkeypatch.setattr(sessions, "get_sessionmaker", lambda: open_session)
    monkeypatch.setattr(sessions, "pool_status", lambda: {})
    await observability._persist("same-process", "api", [], 0, observed, None)
    assert opened == [parent, observer]
    assert len(samples) == 1
    assert observer.closed and parent.poisoned is False
