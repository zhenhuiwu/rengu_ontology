"""Unrun regression for empty CDC discovery and successful change reporting."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.modules.data import external_cdc as cdc


@pytest.mark.parametrize("configured,changed,delay", [(False, 0, 2.0), (True, 0, .4), (True, 1, .1)])
async def test_cdc_discovery_backoff(monkeypatch, configured, changed, delay):
    @asynccontextmanager
    async def session():
        yield SimpleNamespace(info={}, scalars=AsyncMock(return_value=["Object"] if configured else []))

    async def stop(seconds):
        assert seconds == delay
        raise cdc.asyncio.CancelledError

    monkeypatch.setattr(cdc, "workspace_ids", AsyncMock(return_value=[1]))
    monkeypatch.setattr(cdc, "get_sessionmaker", lambda: session)
    monkeypatch.setattr(cdc, "set_ontology_scope", AsyncMock())
    monkeypatch.setattr(cdc, "schema_ready", AsyncMock(return_value=True))
    monkeypatch.setattr(cdc, "tick", AsyncMock(return_value=changed))
    monkeypatch.setattr(cdc.asyncio, "sleep", stop)
    with pytest.raises(cdc.asyncio.CancelledError):
        await cdc.loop()
