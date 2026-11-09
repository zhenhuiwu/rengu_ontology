"""A selected dispatcher never consumes other rules, old runs or unknown POSTs."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql

from app.modules.integration import execution, worker


@pytest.mark.asyncio
async def test_selected_dispatch_is_bounded_and_uses_durable_claim(monkeypatch):
    queries = []

    class Session:
        async def scalar(self, query):
            return 17

        async def scalars(self, query):
            queries.append(query)
            return [23]

    @asynccontextmanager
    async def session():
        yield Session()

    selected_scope = []

    def sessions(ontology_id):
        selected_scope.append(ontology_id)
        return session

    async def stop_after_first_batch(_):
        raise asyncio.CancelledError

    dispatch = AsyncMock()
    dispose = AsyncMock()
    monkeypatch.setattr(worker, "scoped_sessions", sessions)
    monkeypatch.setattr(worker, "dispose_engine", dispose)
    monkeypatch.setattr(execution, "dispatch_one", dispatch)
    monkeypatch.setattr(worker.asyncio, "sleep", stop_after_first_batch)
    with pytest.raises(asyncio.CancelledError):
        await worker.run_selected(8, "R-002", "EXT-N02", "ACT-20261105-0007")
    assert selected_scope == [8]
    dispatch.assert_awaited_once_with(23, 8)
    dispose.assert_awaited_once()
    compiled = queries[0].compile(dialect=postgresql.dialect())
    assert {17, "R-002", "EXT-N02", execution.QUEUED} <= set(compiled.params.values())
    sql = str(compiled)
    assert "action_run.deleted_at IS NULL" in sql
    assert "action_run.is_seed IS false" in sql
    assert "action_run.rule_code =" in sql and "action_run.sys_code =" in sql
    assert "writeback_call.msg =" in sql and "action_run.id >" in sql


@pytest.mark.asyncio
async def test_selected_dispatch_rejects_unknown_baseline(monkeypatch):
    class Session:
        async def scalar(self, query):
            return None

    @asynccontextmanager
    async def session():
        yield Session()

    dispatch = AsyncMock()
    monkeypatch.setattr(worker, "scoped_sessions", lambda _: session)
    monkeypatch.setattr(worker, "dispose_engine", AsyncMock())
    monkeypatch.setattr(execution, "dispatch_one", dispatch)
    with pytest.raises(ValueError, match="起始动作"):
        await worker.run_selected(8, "R-002", "EXT-N02", "ACT-20261105-9999")
    dispatch.assert_not_awaited()
