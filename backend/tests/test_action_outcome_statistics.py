"""Pure aggregate/statements regression definitions; no business rows or database fixture."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.modules.action import service
from app.modules.dynamic.models import ActionStatus as Status, ReconcileResult as Result


def test_reconciled_classification_preserves_actual_outcome():
    assert service.execution_stat_status(Status.reconciled, Result.succeeded) == Status.succeeded
    assert service.execution_stat_status(Status.reconciled, Result.not_executed) == Status.failed
    assert service.execution_stat_status(Status.reconciled, None) == Status.unknown
    assert service.execution_stat_status(Status.unknown, Result.succeeded) == Status.unknown


@pytest.mark.asyncio
async def test_stats_and_daily_share_scoped_outcome_aggregation(monkeypatch):
    from app.modules.governance import dynamic_guard

    statements = []
    async def read_scope(session, user, statement, model):
        statements.append(statement)
        return statement
    monkeypatch.setattr(dynamic_guard, "read_scope", read_scope)
    day = date(2026, 11, 5)
    monkeypatch.setattr(service.clock, "last_days", lambda days: (day, day))
    aggregates = [
        (Status.reconciled, Result.succeeded, 2, 200),
        (Status.reconciled, Result.not_executed, 1, 100),
    ]
    session = SimpleNamespace(info={}, scalar=AsyncMock(return_value=1), execute=AsyncMock(side_effect=[
        SimpleNamespace(all=lambda: aggregates),
        SimpleNamespace(all=lambda: [(day, status, result, count) for status, result, count, _ in aggregates]),
    ]))
    monkeypatch.setattr(service, "ActionTypeRepo", lambda session: SimpleNamespace(get_by_code_or_404=AsyncMock(return_value=SimpleNamespace(code="fixture"))))
    stats = await service.ActionTypeService(session).stats("fixture")
    assert (stats["total"], stats["ok"], stats["failed"], stats["unknown"]) == (3, 2, 1, 0)
    assert stats["rate"] == 2 / 3 and stats["avgMs"] == 100
    assert await service.run_daily(session, "fixture", 1) == [{"date": "11-05", "ok": 2, "failed": 1, "unknown": 0}]
    assert len(statements) == 2
    for statement in statements:
        sql = str(statement)
        assert "deleted_at IS NULL" in sql
        assert "GROUP BY" in sql and "reconcile_result" in sql.split("GROUP BY", 1)[1]
        assert "count(" in sql and not any(column is service.ActionRun for column in statement.selected_columns)
