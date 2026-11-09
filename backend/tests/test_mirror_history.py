"""History boundary regressions; not run during frontend-only acceptance."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.core.errors import AppError
from app.modules.data.mirror_history import capture, historical_source
from app.modules.qa.metric_query import MetricQueryIn


def test_history_time_is_separate_from_business_date_window():
    value = MetricQueryIn.model_validate({"snapshot": True, "asOf": "2026-11-09T10:47:19.123456+00:00"})
    assert value.as_of.microsecond == 123456
    assert value.at is None
    with pytest.raises(ValidationError):
        MetricQueryIn.model_validate({"asOf": "2026-11-09T10:47:19"})


@pytest.mark.asyncio
@pytest.mark.parametrize("cursor", [{}, {"deletionsAligned": True, "restartRequired": True},
                                    {"deletionsAligned": True, "binlogCatchupPending": True}])
async def test_partial_or_unpublished_state_does_not_create_history(cursor):
    session = SimpleNamespace(execute=AsyncMock(), scalar=AsyncMock())
    assert await capture(session, SimpleNamespace(complete=True, cursor_value=cursor)) is None
    session.execute.assert_not_awaited()
    session.scalar.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_history_does_not_fall_back_to_live_data(monkeypatch):
    import app.modules.data.mirror_history as module
    monkeypatch.setattr(module, "require_ontology_id", lambda _: 21)
    result = SimpleNamespace(mappings=lambda: SimpleNamespace(first=lambda: None))
    session = SimpleNamespace(execute=AsyncMock(return_value=result), scalar=AsyncMock())
    with pytest.raises(AppError) as error:
        await historical_source(session, SimpleNamespace(code="Device"), datetime.now(UTC)-timedelta(days=1))
    assert error.value.code == "HISTORY_NOT_CAPTURED"
    session.scalar.assert_not_awaited()


@pytest.mark.asyncio
async def test_saved_source_contract_stays_current_while_rows_use_history(monkeypatch):
    import app.modules.static.metric_trial as trial
    import app.modules.qa.explore_api as explore
    import app.modules.qa.object_source as sources
    monkeypatch.setattr(trial, "require_ontology_id", lambda _: 21)
    monkeypatch.setattr(sources, "configured_bindings", lambda _: [{"objectType": "Device"}])
    bind = AsyncMock(return_value=(None, object()))
    monkeypatch.setattr(explore, "_bind", bind)
    instant = datetime.now(UTC)-timedelta(minutes=1)
    session = SimpleNamespace(info={"metric_read_as_of": instant})
    obj = SimpleNamespace(code="Device", api_name="Device", display_name="设备", status=SimpleNamespace(value="已发布"))
    metric = {"formula": "COUNT(Device.id)", "def": []}
    await trial.execution_bindings(session, [obj], metric, historical=False)
    bind.assert_awaited_once_with(session, "Device", as_of=None)
    bind.reset_mock()
    await trial.execution_bindings(session, [obj], metric)
    bind.assert_awaited_once_with(session, "Device", as_of=instant)
    assert session.info["metric_read_as_of"] == instant
