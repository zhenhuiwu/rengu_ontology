"""Read-task HTTP permissions and real PostgreSQL checkpoints/leases/budget; no actions or external IO."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.common.auth import CurrentUser, get_current_user
from app.common.ontology import set_ontology_scope
from app.core.errors import AppError, Conflict, Forbidden, IdempotencyConflict, NotFound
from app.db.session import get_session
from app.modules.admin.models import SysUser, UserStatus
from app.modules.ontology.models import OntologyWorkspace
from app.modules.qa import goal_read_window as quota, task_checks, task_router, task_worker
from app.modules.qa import task_service as service
from app.modules.qa.task_models import QaTask, QaTaskStep
from tests.function_access_support import grant_fixture_roles
from tests.helpers.workspace import TEST_DB

URL = "/api/qa/v1/tasks"
OWNER = {"X-Demo-As": "U010001", "X-Ontology-Id": "1"}


@pytest.mark.asyncio
async def test_goal_window_refills_without_resetting_cumulative_reads(monkeypatch):
    stamp = datetime(2026, 11, 23, tzinfo=UTC)
    expires = stamp + timedelta(minutes=5)
    row = SimpleNamespace(task_type="goal-agent-v1", state="running", lease_token="lease", lease_until=expires,
                          expires_at=expires, reads_used=512, operation_windows={},
                          context={"goalRuntime": {"deadline": expires.isoformat()}})
    session = SimpleNamespace(scalar=AsyncMock(return_value=row), commit=AsyncMock())

    @asynccontextmanager
    async def sessions(*args, **kwargs):
        yield session

    monkeypatch.setattr(service, "sessions", sessions)
    monkeypatch.setattr(service, "now", lambda: stamp)
    monkeypatch.setattr(quota, "get_settings", lambda: SimpleNamespace(goal_read_limit=1))
    monkeypatch.setattr(service, "actor", AsyncMock())
    monkeypatch.setattr(service, "current_contract", AsyncMock())
    stop = AsyncMock()
    monkeypatch.setattr(service, "stop", stop)

    await service.reserve_read("task", 1, "lease")
    assert row.reads_used == 513
    with pytest.raises(quota.GoalWindowFull) as error:
        await service.reserve_read("task", 1, "lease")
    assert error.value.retry_at == stamp + timedelta(seconds=61)
    stamp = error.value.retry_at
    await service.reserve_read("task", 1, "lease")
    assert row.reads_used == 514 and quota.usage(row, stamp).used == 1
    stop.assert_not_awaited()


def test_rate_deferral_preserves_the_original_checkpoint_and_deadline(monkeypatch):
    stamp = datetime(2026, 11, 23, tzinfo=UTC)
    deadline = stamp + timedelta(seconds=45)
    monkeypatch.setattr(service, "now", lambda: stamp)
    row = SimpleNamespace(state="running", lease_token="lease", lease_until=deadline, expires_at=deadline,
                          context={"goalRuntime": {"phase": "observing", "deadline": deadline.isoformat()}})
    step = SimpleNamespace(state="running", attempts=2, params={"sourceStep": "r1s001"}, result={"runId": "original"})

    service.defer_goal_operation(row, step, quota.GoalWindowFull("read", stamp + timedelta(seconds=61), 2))

    assert row.state == "waiting_action" and row.next_wake_at == deadline and row.lease_token is None
    assert row.context["goalRuntime"]["rateWait"]["phase"] == "observing"
    assert step.state == "pending" and step.attempts == 1
    assert step.params == {"sourceStep": "r1s001"} and step.result == {"runId": "original"}


def inspector(version):
    async def inspect(session, user, relation_id):
        if version.get("revoked"):
            raise Forbidden("测试读取权限已撤销", code="QA_TASK_ACCESS_REVOKED")
        return {
            "schemaVersion": 1,
            "fingerprint": version["value"],
            "relation": {"id": relation_id},
            "readMode": "current",
            "releaseVersion": version["value"],
        }

    return inspect


@pytest.fixture
async def persisted(engine, monkeypatch):
    assert engine.url.database == TEST_DB and TEST_DB.startswith("rengu_test_s6")
    assert engine.url.host in ("127.0.0.1", "localhost", "::1")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    token = uuid4().hex
    code = f"TASK-OWNER-{token[:16]}"
    async with factory() as session, session.begin():
        await set_ontology_scope(session, 1, load_data_bindings=False)
        owner = SysUser(code=code, name="Synthetic task owner", status=UserStatus.active)
        session.add(owner)
        await session.flush()
        owner_id = owner.id
    user = CurrentUser(
        id=code,
        name="Synthetic task owner",
        ontology_id=1,
        ontology_role="editor",
        func={"qa-workbench": "view"},
    )
    version = {"value": "formal-v1"}
    monkeypatch.setattr(service, "get_sessionmaker", lambda: factory)
    monkeypatch.setattr(task_checks, "inspection_contract", inspector(version))

    async def actor(session, row):
        if version.get("revoked"):
            raise Forbidden("测试读取权限已撤销", code="QA_TASK_ACCESS_REVOKED")
        return user

    monkeypatch.setattr(service, "actor", actor)
    monkeypatch.setattr(task_worker, "resolve_user", lambda *args: asyncio.sleep(0, result=user))
    monkeypatch.setattr(
        task_worker, "scoped_sessions", lambda oid: lambda: service.sessions(oid, worker=True)
    )

    async def create(relation="L-test", key=None):
        async with service.sessions(1) as session:
            row, created = await service.create(session, user, "核查关系完整性", relation, key or uuid4().hex)
            return row.code, created

    try:
        yield SimpleNamespace(factory=factory, user=user, version=version, create=create)
    finally:
        async with factory() as session, session.begin():
            await set_ontology_scope(session, 1, load_data_bindings=False)
            ids = select(QaTask.id).where(QaTask.owner_id == owner_id)
            await session.execute(delete(QaTaskStep).where(QaTaskStep.task_id.in_(ids)))
            await session.execute(delete(QaTask).where(QaTask.owner_id == owner_id))
            await session.execute(delete(SysUser).where(SysUser.id == owner_id))


async def snapshot(store, code):
    async with service.sessions(1) as session:
        return await service.public(session, store.user, await service.own(session, store.user, code))


async def test_task_waits_for_input_and_replays_original_create_after_input(persisted):
    code, created = await persisted.create(None, "create-1")
    assert created
    first = await snapshot(persisted, code)
    assert first["state"] == "waiting_input" and first["budget"]["used"] == 0
    async with service.sessions(1) as session:
        row = await service.own(session, persisted.user, code, lock=True)
        with pytest.raises(Conflict):
            await service.input_relation(session, persisted.user, row, row.lock_version, "stale", "L-test")
        await service.input_relation(
            session, persisted.user, row, row.lock_version, row.question_id, "L-test"
        )
    assert await persisted.create(None, "create-1") == (code, False)
    async with service.sessions(1) as session:
        with pytest.raises(IdempotencyConflict):
            await service.create(session, persisted.user, "different goal", None, "create-1")


async def test_two_pg_workers_claim_one_task_and_restart_preserves_checkpoint(persisted):
    code, _ = await persisted.create()
    claims = await asyncio.gather(service.claim(code, 1), service.claim(code, 1))
    work = next(item for item in claims if item)
    assert sum(item is not None for item in claims) == 1
    await service.reserve_read(code, 1, work["token"])
    assert await service.finish(code, 1, work, result={"summary": {"rows": 3}})
    interrupted = await service.claim(code, 1)
    assert interrupted["step"] == "target"
    await service.reserve_read(code, 1, interrupted["token"])
    async with service.sessions(1) as session:
        row = await service.own(session, persisted.user, code, lock=True)
        row.lease_until = service.now() - timedelta(seconds=1)
    resumed = await service.claim(code, 1)
    assert resumed["step"] == "target" and resumed["token"] != interrupted["token"]
    assert not await service.finish(code, 1, interrupted, result={"stale": True})
    state = await snapshot(persisted, code)
    assert state["budget"]["used"] == 2
    assert state["steps"][0]["result"] == {"summary": {"rows": 3}}
    assert state["steps"][1]["attempts"] == 2
    assert await service.finish(code, 1, resumed, result={"summary": {"rows": 4}})


async def test_durable_budget_is_atomic_and_cannot_be_reset_by_resume(persisted):
    code, _ = await persisted.create()
    work = await service.claim(code, 1)
    await asyncio.gather(*(service.reserve_read(code, 1, work["token"]) for _ in range(8)))
    with pytest.raises(Conflict, match="8次"):
        await service.reserve_read(code, 1, work["token"])
    state = await snapshot(persisted, code)
    assert state["state"] == "budget_exhausted" and state["budget"]["used"] == 8
    assert state["steps"][0]["state"] == "budget_exhausted"
    async with service.sessions(1) as session:
        row = await service.own(session, persisted.user, code, lock=True)
        with pytest.raises(Conflict):
            await service.resume(session, persisted.user, row, row.lock_version)
        assert row.reads_used == 8


async def test_cancel_fences_late_result_and_preserves_used_budget(persisted):
    code, _ = await persisted.create()
    work = await service.claim(code, 1)
    await service.reserve_read(code, 1, work["token"])
    async with service.sessions(1) as session:
        row = await service.own(session, persisted.user, code, lock=True)
        await service.cancel(session, row, row.lock_version)
    assert not await service.finish(code, 1, work, result={"mustNotPersist": True})
    assert await service.claim(code, 1) is None
    state = await snapshot(persisted, code)
    assert state["state"] == "cancelled" and state["budget"]["used"] == 1
    assert state["steps"][0]["state"] == "cancelled"
    assert all(step["result"] is None for step in state["steps"])


@pytest.mark.parametrize("reason", ["budget", "claim_deadline", "finish_deadline", "cancel"])
async def test_terminal_transition_stops_only_running_step_and_preserves_checkpoint(persisted, reason):
    code, _ = await persisted.create()
    source = await service.claim(code, 1)
    await service.reserve_read(code, 1, source["token"])
    await service.finish(code, 1, source, result={"committed": "source"})
    target = await service.claim(code, 1)
    if reason == "budget":
        for _ in range(7):
            await service.reserve_read(code, 1, target["token"])
        with pytest.raises(Conflict):
            await service.reserve_read(code, 1, target["token"])
    elif reason == "cancel":
        async with service.sessions(1) as session:
            row = await service.own(session, persisted.user, code, lock=True)
            await service.cancel(session, row, row.lock_version)
    else:
        async with service.sessions(1) as session:
            row = await service.own(session, persisted.user, code, lock=True)
            row.expires_at = service.now() - timedelta(seconds=1)
            if reason == "claim_deadline":
                row.lease_until = row.expires_at
        if reason == "claim_deadline":
            assert await service.claim(code, 1) is None
        else:
            assert not await service.finish(code, 1, target, result={"late": True})
    state = await snapshot(persisted, code)
    assert state["steps"][0]["state"] == "completed"
    assert state["steps"][0]["result"] == {"committed": "source"}
    assert state["steps"][1]["state"] == ("cancelled" if reason == "cancel" else "budget_exhausted")
    assert state["steps"][2]["state"] == "pending"
    async with service.sessions(1) as session:
        row = await service.own(session, persisted.user, code)
        step = await session.scalar(
            select(QaTaskStep).where(QaTaskStep.task_id == row.id, QaTaskStep.kind == "target")
        )
        assert step.finished_at is not None
    assert not await service.finish(code, 1, target, result={"late": True})


async def test_owned_task_is_hidden_from_other_owner_and_real_pg_scope(persisted):
    code, _ = await persisted.create()
    async with service.sessions(1) as session:
        with pytest.raises(NotFound):
            await service.own(session, replace(persisted.user, id="OTHER-OWNER"), code)
        workspace = OntologyWorkspace(code="task-other-" + uuid4().hex, name="Synthetic other scope")
        session.add(workspace)
        await session.flush()
        workspace_id = workspace.id
    try:
        async with service.sessions(workspace_id) as session:
            assert await session.scalar(select(QaTask).where(QaTask.code == code)) is None
            with pytest.raises(NotFound):
                await service.own(session, replace(persisted.user, ontology_id=workspace_id), code)
    finally:
        async with service.sessions(1) as session:
            await session.execute(delete(OntologyWorkspace).where(OntologyWorkspace.id == workspace_id))


@pytest.mark.parametrize("change", ["release", "permissions"])
async def test_publication_or_access_changes_block_resume_and_hide_evidence(persisted, change):
    code, _ = await persisted.create()
    work = await service.claim(code, 1)
    await service.finish(code, 1, work, result={"sensitiveEvidence": 1})
    persisted.version["value" if change == "release" else "revoked"] = (
        "formal-v2" if change == "release" else True
    )
    assert await service.claim(code, 1) is None
    state = await snapshot(persisted, code)
    assert state["state"] == "blocked" and state["evidenceUnavailable"]
    assert state["steps"][0]["result"] is None
    async with service.sessions(1) as session:
        row = await service.own(session, persisted.user, code, lock=True)
        with pytest.raises(AppError):
            await service.resume(session, persisted.user, row, row.lock_version)


async def test_changed_contract_during_read_does_not_publish_late_evidence(persisted):
    code, _ = await persisted.create()
    work = await service.claim(code, 1)
    await service.reserve_read(code, 1, work["token"])
    persisted.version["value"] = "formal-v2"
    assert await service.finish(code, 1, work, result={"mustNotPersist": True})
    state = await snapshot(persisted, code)
    assert state["state"] == "blocked" and state["steps"][0]["result"] is None


async def test_deadline_is_from_first_claim_and_waiting_or_restart_does_not_extend_it(persisted, monkeypatch):
    code, _ = await persisted.create()
    first = await service.claim(code, 1)
    stamp = service.now()
    monkeypatch.setattr(service, "now", lambda: stamp + timedelta(minutes=16))
    assert not await service.finish(code, 1, first, result={"late": True})
    assert await service.claim(code, 1) is None
    state = await snapshot(persisted, code)
    assert state["state"] == "budget_exhausted" and state["budget"]["used"] == 0


async def test_row_limit_is_terminal_budget_boundary(persisted):
    code, _ = await persisted.create()
    work = await service.claim(code, 1)
    await service.finish(
        code, 1, work, error=AppError("超过200行", code="QA_TASK_ROW_LIMIT", status_code=422)
    )
    assert (await snapshot(persisted, code))["state"] == "budget_exhausted"


async def test_explicit_worker_drive_finishes_three_checkpoints_with_reserved_reads(persisted, monkeypatch):
    async def inspect(session, user, contract, step, reserve_read, row_limit=200):
        assert row_limit == 200
        for _ in range(2 if step == "relation" else 1):
            await reserve_read()
        return {"summary": {"step": step}, "findings": [], "sources": [], "warnings": []}

    monkeypatch.setattr(task_checks, "inspect_relation", inspect)
    code, _ = await persisted.create()
    for _ in range(3):
        assert await task_worker.drive(code, 1)
    state = await snapshot(persisted, code)
    assert state["state"] == "completed" and state["budget"]["used"] == 4
    assert state["conclusion"]["summary"]["step"] == "relation"


async def test_http_task_permissions_pause_lookup_and_cancel(users, client, monkeypatch):
    await grant_fixture_roles(users, {"U010001": "R-01"})
    monkeypatch.setattr(task_checks, "inspection_contract", inspector({"value": "v1"}))
    payload = {"goal": "核查关系完整性", "readMode": "current"}
    auth = {**OWNER, "Idempotency-Key": "task-http-1"}
    response = await client.post(URL, headers=auth, json=payload)
    assert response.status_code == 201, response.text
    row = response.json()
    assert row["state"] == "waiting_input"
    lookup = await client.get(URL + "?requestKey=task-http-1", headers=OWNER)
    assert lookup.status_code == 200 and lookup.json()["items"][0]["id"] == row["id"]
    replay = await client.post(URL, headers=auth, json=payload)
    assert replay.status_code == 200 and replay.json()["id"] == row["id"]
    workspace = await users.get(OntologyWorkspace, 1)
    workspace.workers_paused = True
    await users.flush()
    assert (await client.get(URL + "/" + row["id"], headers=OWNER)).status_code == 200
    denied = await client.post(URL, headers={**OWNER, "Idempotency-Key": "task-http-2"}, json=payload)
    assert denied.status_code == 409 and denied.json()["code"] == "WORKSPACE_PAUSED"
    cancelled = await client.post(
        URL + "/" + row["id"] + ":cancel", headers=OWNER, json={"expectedVersion": row["version"]}
    )
    assert cancelled.status_code == 200 and cancelled.json()["state"] == "cancelled"
    invalid = await client.post(URL, headers=auth, json={**payload, "readMode": "historical"})
    assert invalid.status_code == 422


async def test_valid_bearer_cannot_read_or_create_tasks(users, client):
    await grant_fixture_roles(users, {"U010001": "R-01"})
    result = await client.post(
        "/api/admin/v1/api-keys",
        headers=OWNER,
        json={
            "name": "tasks-denied-" + uuid4().hex[:10],
            "env": "测试",
            "scopes": ["meta:read"],
            "binding": {"kind": "用户", "userId": "U010001"},
        },
    )
    assert result.status_code == 201, result.text
    auth = {"Authorization": f"Bearer {result.json()['secret']}", "X-Ontology-Id": "1"}
    assert (await client.get(URL, headers=auth)).status_code == 403
    assert (
        await client.post(
            URL,
            headers={**auth, "Idempotency-Key": "never-create"},
            json={"goal": "核查关系完整性", "readMode": "current"},
        )
    ).status_code == 403


def test_machine_or_viewer_principals_cannot_control_tasks():
    user = CurrentUser(
        id="U1", name="User", ontology_id=1, ontology_role="editor", func={"qa-workbench": "view"}
    )
    for other in (
        replace(user, ontology_role="viewer"),
        replace(user, api_scopes=("objects:read",)),
        replace(user, is_service_account=True),
    ):
        with pytest.raises(Forbidden):
            service.human(other)


@pytest.mark.parametrize("code", ["QT-%00", "x" * 65, "%E4%BB%BB%E5%8A%A1"])
async def test_unsafe_task_path_is_rejected_before_task_read(monkeypatch, code):
    app = FastAPI()
    app.include_router(task_router.router, prefix="/api/qa/v1")

    async def session():
        yield None

    app.dependency_overrides[get_session] = session
    app.dependency_overrides[task_router.task_schema_ready] = lambda: None
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        id="U1", name="User", ontology_id=1, ontology_role="editor", func={"qa-workbench": "view"}
    )
    own = AsyncMock(side_effect=AssertionError("Invalid task identifiers must not reach task storage"))
    monkeypatch.setattr(service, "own", own)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        result = await client.get(URL + "/" + code)
        assert result.status_code == 422
        for operation in ("input", "resume", "cancel"):
            body = {"expectedVersion": 1}
            if operation == "input":
                body.update(questionId="question", relationId="L-test")
            result = await client.post(URL + "/" + code + ":" + operation, json=body)
            assert result.status_code == 422
    own.assert_not_awaited()


@pytest.mark.parametrize(
    "model,field",
    [
        (task_router.CreateIn, "goal"),
        (task_router.CreateIn, "relationId"),
        (task_router.InputIn, "relationId"),
    ],
)
def test_task_text_surrogate_is_rejected_by_existing_dto(model, field):
    body = (
        {"goal": "核查关系", "relationId": "L-test"}
        if model is task_router.CreateIn
        else {"expectedVersion": 1, "questionId": "question", "relationId": "L-test"}
    )
    with pytest.raises(ValidationError):
        model.model_validate({**body, field: "\ud800"})
