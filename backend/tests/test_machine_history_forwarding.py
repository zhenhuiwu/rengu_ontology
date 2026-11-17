"""Machine history forwarding without database or external requests."""

from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError
from sqlalchemy import column, select

from app.core.errors import AppError
from app.modules.machine import router as machine


@pytest.mark.parametrize("time_field", ["asOf", "as_of", None])
async def test_machine_query_reads_requested_snapshot(monkeypatch, time_field):
    instant = "2026-11-09T10:47:19.123456+00:00"
    payload = {"objectType": "Device", **({time_field: instant} if time_field else {})}
    body = machine.ObjectsQueryIn.model_validate(payload)
    prop = SimpleNamespace(api_name="id", is_title=True, data_type="string")
    definition = SimpleNamespace(properties=[prop], pk_property="id")
    reader = SimpleNamespace(execute=AsyncMock())

    @asynccontextmanager
    async def read(_):
        yield reader

    async def bind(session, code, ver, *, as_of=None):
        value = "historical-device" if as_of else "current-device"
        rows = SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: [{"__id": value, "id": value}]))
        reader.execute.side_effect = [SimpleNamespace(scalar_one=lambda: 1), rows]
        return definition, SimpleNamespace(
            check=Mock(),
            stmt=AsyncMock(return_value=select(column("id"))),
            where=lambda stmt, _: stmt,
            id_col=column("id"),
            read=read,
            out=["id"],
            title="id",
            props={"id": prop},
            source=None,
        )

    binding = AsyncMock(side_effect=bind)
    monkeypatch.setattr(machine, "_bind", binding)
    monkeypatch.setattr(machine, "check_object_read", lambda _: None)
    monkeypatch.setattr(machine, "check_func", lambda *args: None)
    session, user = object(), object()
    result = await machine.objects_query(body, session, user)
    expected_time = datetime.fromisoformat(instant) if time_field else None
    assert binding.await_count == 1
    assert binding.await_args.args == (session, "Device", None)
    assert binding.await_args.kwargs.get("as_of") == expected_time
    assert result["bound"] and result["total"] == 1
    assert result["items"][0]["id"] == ("historical-device" if time_field else "current-device")


@pytest.mark.parametrize("code", ["HISTORY_NOT_CAPTURED", "HISTORY_CONTRACT_CHANGED", "HISTORY_UNAVAILABLE"])
async def test_machine_query_preserves_history_rejection(monkeypatch, code):
    import app.common.sql_guard as guard
    import app.modules.data.mirror_history as history
    import app.modules.qa.explore_api as explore

    monkeypatch.setattr(machine, "check_object_read", lambda _: None)
    monkeypatch.setattr(machine, "check_func", lambda *args: None)
    definition = SimpleNamespace(code="Device")
    monkeypatch.setattr(explore, "object_definition", AsyncMock(return_value=definition))
    rejection = AppError("历史不可用", code=code, status_code=409)
    historical = AsyncMock(side_effect=rejection)
    current = AsyncMock(side_effect=AssertionError("History must not fall back to current data"))
    monkeypatch.setattr(history, "historical_source", historical)
    monkeypatch.setattr(guard, "ensure_governed_tables", current)
    body = machine.ObjectsQueryIn.model_validate({"objectType": "Device", "asOf": "2026-11-09T10:47:19Z"})
    session = object()
    with pytest.raises(AppError) as error:
        await machine.objects_query(body, session, object())
    assert error.value is rejection
    historical.assert_awaited_once_with(session, definition, body.as_of)
    current.assert_not_awaited()


def test_machine_history_time_requires_timezone():
    with pytest.raises(ValidationError):
        machine.ObjectsQueryIn.model_validate({"objectType": "Device", "asOf": "2026-11-09T10:47:19"})
