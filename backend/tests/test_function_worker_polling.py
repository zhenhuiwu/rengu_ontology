"""Offline polling regressions. Left unrun during this implementation session."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.modules.automation import worker as automation_worker
from app.modules.functions import worker


@pytest.mark.parametrize("ontology_id", [None, 7])
@pytest.mark.parametrize("concurrency", [2, 8])
@pytest.mark.parametrize("processed,error,delay", [
    (0, None, 5),
    (1, None, 2),
    (None, RuntimeError("control query failed"), 2),
])
async def test_polling_backs_off_only_when_idle(monkeypatch, ontology_id, concurrency, processed, error, delay):
    sweep = AsyncMock(return_value=processed, side_effect=error)
    resume = AsyncMock(return_value=processed, side_effect=error)
    sleep = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(worker, "sweep", sweep)
    monkeypatch.setattr(worker, "resume_workspace", resume)
    monkeypatch.setattr(worker.asyncio, "sleep", sleep)

    with pytest.raises(asyncio.CancelledError):
        await worker.loop(ontology_id, concurrency=concurrency)

    sleep.assert_awaited_once_with(delay)
    if ontology_id is None:
        sweep.assert_awaited_once_with(concurrency=concurrency)
        resume.assert_not_awaited()
    else:
        resume.assert_awaited_once_with(ontology_id, concurrency=concurrency)
        sweep.assert_not_awaited()


async def test_resumed_function_flows_count_as_activity(monkeypatch):
    session = SimpleNamespace(scalars=AsyncMock(return_value=[]))

    @asynccontextmanager
    async def sessions(ontology_id):
        assert ontology_id == 7
        yield session

    resume = AsyncMock(return_value=3)
    dispatch = AsyncMock()
    monkeypatch.setattr(worker.jobs, "sessions", sessions)
    monkeypatch.setattr(worker.jobs, "available", AsyncMock(return_value=True))
    monkeypatch.setattr(worker.jobs, "dispatch", dispatch)
    monkeypatch.setattr(automation_worker, "resume_function_workspace", resume)

    assert await worker.resume_workspace(7) == 3
    resume.assert_awaited_once_with(7)
    dispatch.assert_not_awaited()


@pytest.mark.parametrize("options,expected", [({"concurrency": 2}, 2), ({}, 8)])
async def test_dispatch_concurrency_reserves_api_pool_without_changing_dedicated_default(monkeypatch, options, expected):
    codes = [f"FJ-{index}" for index in range(12)]
    session = SimpleNamespace(scalars=AsyncMock(return_value=codes))

    @asynccontextmanager
    async def sessions(ontology_id):
        assert ontology_id == 7
        yield session

    active = peak = 0

    async def dispatch(code, ontology_id):
        nonlocal active, peak
        assert code in codes and ontology_id == 7
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1

    monkeypatch.setattr(worker.jobs, "sessions", sessions)
    monkeypatch.setattr(worker.jobs, "available", AsyncMock(return_value=True))
    monkeypatch.setattr(worker.jobs, "dispatch", dispatch)
    resume = AsyncMock(return_value=0)
    monkeypatch.setattr(automation_worker, "resume_function_workspace", resume)
    result = await worker.resume_workspace(7, **options)
    assert result == len(codes) and peak == expected and active == 0
    resume.assert_awaited_once_with(7)
