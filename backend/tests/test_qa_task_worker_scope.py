"""Scoped read-only worker admission; PostgreSQL leases stay authoritative, no actions run."""

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from app.modules.qa import task_service as service
from app.modules.qa import task_worker as worker
from tests.test_qa_goal_agent import goals  # noqa: F401
from tests.test_qa_read_tasks import persisted  # noqa: F401


@asynccontextmanager
async def isolated_telemetry(*args, **kwargs):
    yield "test-worker"


async def test_pg_worker_persists_resource_search_and_definition_pages(goals, monkeypatch):  # noqa: F811
    from app.modules.qa import task_agent
    from tests.test_qa_resource_discovery import catalog

    code = await goals.create()
    definition = catalog(100)
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code)
        row.contract = definition
    monkeypatch.setattr(task_agent, "contract", AsyncMock(return_value=definition))
    decisions = [task_agent.parse('{"kind":"search_resources","query":"O00099"}'),
                 task_agent.parse('{"kind":"read_definition","section":"objects","resourceId":"O00099"}')]
    monkeypatch.setattr(task_agent, "plan", AsyncMock(side_effect=decisions))
    for _ in range(4):
        assert await worker.drive(code, 1, read_only=True)
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code)
        records = await service.steps(session, row.id)
        searched = next(step for step in records if step.operation == "search_resources")
        read = next(step for step in records if step.operation == "read_definition")
        assert searched.state == read.state == "completed"
        assert searched.result["items"][0]["id"] == read.result["id"] == "O00099"
        assert row.reads_used == 0 and row.tool_calls_used == 2 and row.state == "queued"


@pytest.mark.parametrize("args", [["--read-only"], ["--ontology", "0"], ["--ontology", "-6"]])
def test_cli_rejects_unscoped_read_only_or_invalid_ontology(args):
    with pytest.raises(SystemExit) as error:
        worker.options(args)
    assert error.value.code == 2


def test_cli_defaults_and_explicit_read_only_scope():
    default = worker.options([])
    assert not default.once and default.ontology is None and not default.read_only
    scoped = worker.options(["--ontology", "6", "--read-only", "--once"])
    assert scoped.once and scoped.ontology == 6 and scoped.read_only
    assert worker.options(["--queue", "quality"]).queue == "quality"


async def test_normal_worker_retries_scan_failure_without_changing_scope_or_task_identity(monkeypatch):
    from app.db import session

    sweep = AsyncMock(side_effect=[ConnectionError("temporary"), asyncio.CancelledError()])
    monkeypatch.setattr(worker, "sweep", sweep)
    monkeypatch.setattr(worker, "process_lifespan", isolated_telemetry)
    monkeypatch.setattr(worker.asyncio, "sleep", AsyncMock())
    dispose = AsyncMock()
    monkeypatch.setattr(session, "dispose_engine", dispose)
    with pytest.raises(asyncio.CancelledError):
        await worker.main()
    assert sweep.await_count == 2
    assert all(
        call.kwargs == {"ontology_id": None, "read_only": False, "queue": "all"}
        for call in sweep.await_args_list
    )
    dispose.assert_awaited_once()


async def test_once_worker_reports_failure_instead_of_claiming_success(monkeypatch):
    from app.db import session

    monkeypatch.setattr(worker, "sweep", AsyncMock(side_effect=ConnectionError("temporary")))
    monkeypatch.setattr(worker, "process_lifespan", isolated_telemetry)
    monkeypatch.setattr(session, "dispose_engine", AsyncMock())
    with pytest.raises(ConnectionError):
        await worker.main(once=True)


async def test_office_worker_registers_exact_scope_and_excludes_read_only_consumers(monkeypatch):
    from app.db import session
    from app.modules.qa.task_health import queue_tag

    registrations = []
    @asynccontextmanager
    async def telemetry(kind, **settings):
        registrations.append((kind, settings))
        yield "worker"
    monkeypatch.setattr(worker, "process_lifespan", telemetry)
    monkeypatch.setattr(worker, "sweep", AsyncMock(return_value=0))
    monkeypatch.setattr(session, "dispose_engine", AsyncMock())
    await worker.main(once=True, ontology_id=23, queue="office")
    assert registrations == [("worker", {"queues": ["qa-task/office/23"], "concurrency": 1})]
    assert queue_tag(23, "office", True) != queue_tag(23, "office")


async def test_scoped_sweep_does_not_enumerate_or_open_other_workspaces(monkeypatch):
    opened = []

    @asynccontextmanager
    async def session(ontology_id):
        opened.append(ontology_id)
        yield type("Session", (), {"execute": AsyncMock(return_value=[(1, "READ-TASK")])})()

    monkeypatch.setattr(worker, "scoped_sessions", lambda oid: lambda: session(oid))
    enumerate_workspaces = AsyncMock(side_effect=AssertionError("must not enumerate other scopes"))
    monkeypatch.setattr(worker, "workspace_ids", enumerate_workspaces)
    drive = AsyncMock(return_value=True)
    monkeypatch.setattr(worker, "drive", drive)
    assert await worker.sweep(ontology_id=6, read_only=True) == 1
    assert opened == [6]
    enumerate_workspaces.assert_not_awaited()
    drive.assert_awaited_once_with("READ-TASK", 6, read_only=True)


async def test_normal_worker_does_not_let_one_broken_workspace_starve_other_tasks(monkeypatch):
    opened = []

    @asynccontextmanager
    async def session(ontology_id):
        opened.append(ontology_id)
        if ontology_id == 1:
            raise ConnectionError("unavailable source binding")
        yield type("Session", (), {"execute": AsyncMock(return_value=[(1, "NEXT-TASK")]),
                                    "scalar": AsyncMock(return_value=None), "commit": AsyncMock()})()

    monkeypatch.setattr(worker, "workspace_ids", AsyncMock(return_value=[1, 2]))
    monkeypatch.setattr(worker, "scoped_sessions", lambda oid: lambda: session(oid))
    drive = AsyncMock(return_value=True)
    monkeypatch.setattr(worker, "drive", drive)
    assert await worker.sweep() == 1
    assert opened == [1, 1, 2, 2]  # Event discovery and task claiming own separate transactions.
    drive.assert_awaited_once_with("NEXT-TASK", 2, read_only=False)


async def test_read_only_sweep_pages_past_action_candidates_without_dispatching_them(monkeypatch):
    execute = AsyncMock(side_effect=[[(i, f"ACTION-{i}") for i in range(1, 21)], [(21, "READ-TASK")]])

    @asynccontextmanager
    async def session():
        yield type("Session", (), {"execute": execute})()

    monkeypatch.setattr(worker, "scoped_sessions", lambda _: session)
    drive = AsyncMock(side_effect=lambda code, *args, **kwargs: code == "READ-TASK")
    monkeypatch.setattr(worker, "drive", drive)
    assert await worker.sweep(ontology_id=6, read_only=True) == 1
    assert drive.await_count == 21 and execute.await_count == 2
    assert execute.await_args_list[1].args[0].compile().params["id_1"] == 20


async def test_programmatic_read_only_sweep_requires_explicit_scope():
    with pytest.raises(ValueError, match="本体"):
        await worker.sweep(read_only=True)


@pytest.mark.parametrize("operation", ["plan", "read_objects", "inspect_relation"])
async def test_pg_read_only_claim_allows_goal_read_steps_without_resetting_budget(goals, operation):  # noqa: F811
    code = await goals.create()
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code, lock=True)
        step = (await service.steps(session, row.id))[0]
        step.operation = operation
        row.reads_used = 2
    work = await service.claim(code, 1, read_only=True)
    assert work["operation"] == operation and work["token"]
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code)
        assert row.reads_used == 2 and row.model_calls_used == 0 and row.tool_calls_used == 0


@pytest.mark.parametrize(
    ("operation", "context"),
    [
        ("plan", {"allowActions": True}),
        ("read_objects", {"allowActions": "false"}),
        ("inspect_relation", {"allowActions": 1}),
        ("plan", {"activeActionStep": "old-execute"}),
        ("plan", {"activeAction": {"runId": "original"}}),
        ("propose_action", {}),
        ("execute_action", {}),
        ("query_action", {}),
        ("verify_goal", {}),
        ("source", {}),
        ("unknown_tool", {}),
    ],
)
async def test_pg_read_only_rejects_action_capability_or_step_without_mutating_task(
    goals,  # noqa: F811
    operation,
    context,
):
    code = await goals.create()
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code, lock=True)
        step = (await service.steps(session, row.id))[0]
        step.operation = operation
        row.context = {**row.context, **context}
        # Admission must reject even before the ordinary deadline path could change state.
        row.expires_at = service.now() - timedelta(seconds=1)
    assert await service.claim(code, 1, read_only=True) is None
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code)
        step = (await service.steps(session, row.id))[0]
        assert row.state == "queued" and row.lease_token is None and row.started_at is None
        assert row.reads_used == row.model_calls_used == row.tool_calls_used == 0
        assert step.state == "pending" and step.attempts == 0


async def test_pg_default_claim_still_admits_action_step(goals):  # noqa: F811
    code = await goals.create(allow=True)
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code, lock=True)
        (await service.steps(session, row.id))[0].operation = "execute_action"
    assert await service.claim(code, 1, read_only=True) is None
    assert (await service.claim(code, 1))["operation"] == "execute_action"


async def test_pg_fixed_relationship_read_only_claim_preserves_lease_and_checkpoint(persisted):  # noqa: F811
    code, _ = await persisted.create()
    claims = await asyncio.gather(
        service.claim(code, 1, read_only=True), service.claim(code, 1, read_only=True)
    )
    first = next(value for value in claims if value)
    assert sum(value is not None for value in claims) == 1 and first["operation"] == "source"
    await service.reserve_read(code, 1, first["token"])
    await service.finish(code, 1, first, result={"summary": {"rows": 3}})
    second = await service.claim(code, 1, read_only=True)
    assert second["operation"] == "target"
    async with service.sessions(1) as session:
        row = await service.own(session, persisted.user, code, lock=True)
        row.lease_until = service.now() - timedelta(seconds=1)
    recovered = await service.claim(code, 1, read_only=True)
    assert recovered["step"] == second["step"] and recovered["token"] != second["token"]
    assert not await service.finish(code, 1, second, result={"stale": True})
    await service.finish(code, 1, recovered, result={"summary": {"rows": 4}})
    assert (await service.claim(code, 1, read_only=True))["operation"] == "relation"
    async with service.sessions(1) as session:
        row = await service.own(session, persisted.user, code)
        records = await service.steps(session, row.id)
        assert row.reads_used == 1 and records[0].result == {"summary": {"rows": 3}}


async def test_pg_read_only_admission_uses_current_revision_and_rejects_unknown_task_type(goals):  # noqa: F811
    code = await goals.create()
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code, lock=True)
        old = (await service.steps(session, row.id))[0]
        old.operation = "execute_action"
        row.goal_revision = 2
        current = await service.add_agent_step(session, row, "read_objects")
    assert (await service.claim(code, 1, read_only=True))["operation"] == "read_objects"
    # Future task kinds must require explicit support even with a familiar step name.
    row.task_type = "future-agent"
    assert not service.read_only_claimable(row, current)
