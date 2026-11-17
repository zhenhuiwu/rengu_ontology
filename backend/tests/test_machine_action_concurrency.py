"""Real PostgreSQL transaction/receipt race; run without tests.use_ops_support.

Only synthetic definitions/runs in the asserted test database are committed, then precisely removed.
Execution checks and permissions are covered by the HTTP suite; this test never executes an action.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.ontology import set_ontology_scope
from app.core.errors import IdempotencyConflict
from app.db.dialects import get_adapter
from app.modules.action import policy
from app.modules.action.models import ActionType, TypeStatus
from app.modules.dynamic.catalog import DatabaseRefCatalog
from app.modules.dynamic.models import ActionRun
from app.modules.dynamic.schemas import StageIn
from app.modules.dynamic.service import ActionService
from tests.helpers.workspace import TEST_DB


@pytest.mark.parametrize("changed_payload", [False, True])
async def test_committed_action_recovery_serializes_same_key(engine, monkeypatch, changed_payload):
    assert engine.url.database == TEST_DB and TEST_DB.startswith("rengu_test")
    assert engine.url.host in ("127.0.0.1", "localhost", "::1")
    token = uuid4().hex
    code = f"concurrency_{token}"
    user = SimpleNamespace(
        id=f"SA-{token[:16]}", name="Synthetic concurrency caller", ontology_id=1, is_service_account=True
    )
    catalog = DatabaseRefCatalog(
        {
            "action/ACTION_TYPES.json": [
                {"id": code, "name": "Synthetic concurrency action", "version": "v1"}
            ],
            "actionMetaById": {
                code: {
                    "version": "v1",
                    "kind": "ConcurrencyObject",
                    "approvalRequired": False,
                    "approvalConfigured": True,
                }
            },
        }
    )
    async with AsyncSession(engine) as setup, setup.begin():
        await set_ontology_scope(setup, 1, load_data_bindings=False)
        setup.add(
            ActionType(
                code=code,
                api=code,
                name="Synthetic concurrency action",
                grp="test",
                status=TypeStatus.published,
                version="v1",
                target="Synthetic object",
                target_api="ConcurrencyObject",
                target_kind="ConcurrencyObject",
                approval="免审",
            )
        )

    first_written, second_lock_attempted, release_first = asyncio.Event(), asyncio.Event(), asyncio.Event()
    lock_names = []
    adapter = None
    tasks = []
    monkeypatch.setattr(policy, "load", AsyncMock(return_value=policy.DEFAULT))

    async def transact(side):
        nonlocal adapter
        async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
            await set_ontology_scope(session, 1, load_data_bindings=False)
            session.info["concurrency_side"] = side
            if adapter is None:
                adapter = get_adapter(session)
                real_lock = adapter.xact_lock

                async def observed_lock(current, name):
                    lock_names.append(name)
                    if current.info.get("concurrency_side") == "second":
                        second_lock_attempted.set()
                    await real_lock(current, name)

                monkeypatch.setattr(adapter, "xact_lock", observed_lock)
            service = ActionService(session, user, catalog, None)
            service.validate_launch = AsyncMock()
            service._check_criteria = AsyncMock()
            service._log = AsyncMock()
            service.get = service.repo.get_by_code_or_404
            # Keep the real create_run/repository/flush; avoid a shared daily code-allocation side effect.
            service.repo.next_code = AsyncMock(return_value=f"ACT-CC-{uuid4().hex}")
            body = StageIn.model_validate(
                {
                    "typeId": code,
                    "source": {"type": "手动"},
                    "objKind": "ConcurrencyObject",
                    "objId": "synthetic-target",
                    "objLabel": "synthetic-target",
                    "idempotencyKey": token,
                    "params": '{"enabled":false}'
                    if side == "second" and changed_payload
                    else '{"enabled":true}',
                }
            )
            run, created = await service.stage(body, expected_type_version="v1")
            if side == "first":
                first_written.set()
                await release_first.wait()
            return run.code, created

    try:
        tasks.append(asyncio.create_task(transact("first")))
        await asyncio.wait_for(first_written.wait(), 10)
        tasks.append(asyncio.create_task(transact("second")))
        await asyncio.wait_for(second_lock_attempted.wait(), 10)
        assert not tasks[1].done(), "the second transaction cannot return before the first commits"
        release_first.set()
        first, second = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 10)
        assert first[1] is True
        if changed_payload:
            assert isinstance(second, IdempotencyConflict)
        else:
            assert second == (first[0], False)
        assert len(lock_names) == 2 and lock_names[0] == lock_names[1]
        async with AsyncSession(engine) as verify, verify.begin():
            await set_ontology_scope(verify, 1, load_data_bindings=False)
            rows = list(await verify.scalars(select(ActionRun).where(ActionRun.action_type_code == code)))
            assert len(rows) == 1 and rows[0].code == first[0]
            assert rows[0].params_text == '{"enabled":true}'
    finally:
        release_first.set()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        async with AsyncSession(engine) as cleanup, cleanup.begin():
            await set_ontology_scope(cleanup, 1, load_data_bindings=False)
            await cleanup.execute(delete(ActionRun).where(ActionRun.action_type_code == code))
            await cleanup.execute(delete(ActionType).where(ActionType.code == code))
