"""Bounded selected-event worker contracts, using only mocked sessions and delivery functions."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql

from app.modules.event import worker


@asynccontextmanager
async def context(value=None):
    yield value


def sessions_for(session):
    session.begin = context
    return lambda: context(session)


@pytest.mark.asyncio
async def test_selected_delivery_executes_only_named_subscriber(monkeypatch):
    event = SimpleNamespace(definition_snapshot={"subscribers": [{"name": "other"}, {"name": "target"}]})
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[event, 42]))
    monkeypatch.setattr(worker, "scoped_sessions", lambda ontology: sessions_for(session))
    for name in ("discover", "recover", "execute"):
        monkeypatch.setattr(worker, name, AsyncMock())
    monkeypatch.setattr(worker, "prepare", AsyncMock(return_value=True))
    assert await worker.deliver_event(8, "EVENT-current", "target") == 1
    worker.recover.assert_awaited_once_with(session, 42)
    worker.prepare.assert_awaited_once_with(session, 42)
    worker.execute.assert_awaited_once_with(session, 42)


@pytest.mark.asyncio
@pytest.mark.parametrize("subscribers", [[{"name": "other"}], [{"name": "target"}, {"name": "target"}], None])
async def test_missing_or_duplicate_selected_subscriber_fails_closed(monkeypatch, subscribers):
    session = SimpleNamespace(scalar=AsyncMock(return_value=SimpleNamespace(definition_snapshot={"subscribers": subscribers})))
    monkeypatch.setattr(worker, "scoped_sessions", lambda ontology: sessions_for(session))
    monkeypatch.setattr(worker, "discover", AsyncMock())
    with pytest.raises(ValueError):
        await worker.deliver_event(8, "EVENT-current", "target")
    worker.discover.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("event_id", [123, None])
async def test_boundary_code_resolves_in_workspace_once(monkeypatch, event_id):
    session = SimpleNamespace(scalar=AsyncMock(return_value=event_id))
    monkeypatch.setattr(worker, "scoped_sessions", lambda ontology: sessions_for(session))
    monkeypatch.setattr(worker, "_run_selected", AsyncMock())
    if event_id is None:
        with pytest.raises(ValueError):
            await worker.run_selected(8, "Changed", "target", after_event="EVENT-boundary")
        worker._run_selected.assert_not_awaited()
    else:
        await worker.run_selected(8, "Changed", "target", after_event="EVENT-boundary")
        worker._run_selected.assert_awaited_once_with(8, "Changed", "target", 123)
    statement = session.scalar.await_args.args[0]
    assert "ontology_id" in str(statement) and "EVENT-boundary" in statement.compile().params.values()


@pytest.mark.asyncio
async def test_selected_poll_uses_json_contains_without_single_subscriber_limit(monkeypatch):
    session = SimpleNamespace(scalars=AsyncMock(return_value=[]))
    monkeypatch.setattr(worker, "scoped_sessions", lambda ontology: sessions_for(session))
    monkeypatch.setattr(worker.asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await worker._run_selected(8, "Changed", "target", 123)
    compiled = session.scalars.await_args.args[0].compile(dialect=postgresql.dialect())
    assert "@>" in str(compiled) and "jsonb_array_length" not in str(compiled)
    assert [{"name": "target"}] in compiled.params.values()


def test_delivery_failure_log_omits_exception_text(monkeypatch):
    calls = []
    monkeypatch.setattr(worker.logger, "error", lambda *args: calls.append(args))
    try:
        raise RuntimeError("secret=must-not-log SQL payload")
    except RuntimeError as error:
        error.orig = SimpleNamespace(sqlstate="57014")
        worker.log_delivery_failure("EVENT-fixture", error)
    assert "RuntimeError" in calls[0] and "57014" in calls[0]
    assert "must-not-log" not in repr(calls) and "SQL payload" not in repr(calls)
