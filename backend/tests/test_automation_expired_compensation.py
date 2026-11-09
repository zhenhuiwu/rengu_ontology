"""Expired recovery boundaries; fakes only. Left unrun during the implementation session."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import BackgroundTasks

from app.core.errors import Conflict
from app.modules.automation import router
from app.modules.dynamic.models import ActionStatus
from app.modules.integration.execution import CLAIMED
from app.modules.integration.models import CallResult


def expired_run():
    run = SimpleNamespace(code="FLOW-expired", state="expired", phase="forward", origin={"kind": "manual"},
        expires_at=datetime(2030, 1, 1, tzinfo=UTC), definition={"steps": [
            {"id": "write", "name": "write", "kind": "action", "target": "A", "version": "v1",
             "objectId": {"value": "row"}, "compensation": {
                 "target": "undo", "version": "v1", "objectId": {"value": "row"}}},
            {"id": "calc", "name": "calc", "kind": "function", "target": "F", "version": "v1"}]})
    def row(state, action=None):
        return SimpleNamespace(state=state, action_run_id=action, history=[])
    rows = {("forward", "write"): row("succeeded", 1), ("forward", "calc"): row("expired"),
            ("compensation", "write"): row("pending")}
    return run, rows


@pytest.mark.parametrize("status,claimed,allowed", [
    (ActionStatus.succeeded, False, True), (ActionStatus.unknown, False, False),
    (ActionStatus.staged, False, False), (ActionStatus.succeeded, True, False),
])
def test_expired_compensation_requires_settled_original_actions(status, claimed, allowed):
    run, rows = expired_run()
    record = SimpleNamespace(id=1, code="ACT-1", status=status, review_snapshot={}, deleted_at=None,
                             retried_as_id=None)
    calls = [SimpleNamespace(action_run_id=1, msg=CLAIMED, result=CallResult.unknown)] if claimed else []
    session = SimpleNamespace(scalars=AsyncMock(side_effect=[[record], calls, []]))
    assert asyncio.run(router.expired_compensation(session, run, rows))["available"] is allowed


def test_expired_without_successful_compensation_is_not_available():
    run, rows = expired_run()
    rows[("forward", "write")].state = "pending"
    session = SimpleNamespace(scalars=AsyncMock())
    assert not asyncio.run(router.expired_compensation(session, run, rows))["available"]
    session.scalars.assert_not_called()


def test_expired_compensation_preserves_deadline_and_cannot_resume_forward(monkeypatch):
    run, rows = expired_run()
    deadline = run.expires_at
    monkeypatch.setattr(router, "control", AsyncMock(return_value=run))
    monkeypatch.setattr(router, "step_rows", AsyncMock(return_value=rows))
    gate = AsyncMock(return_value={"available": True})
    monkeypatch.setattr(router, "expired_compensation", gate)
    monkeypatch.setattr(router.service, "detail", AsyncMock(return_value={}))
    monkeypatch.setattr(router, "require_ontology_id", lambda _session: 1)
    with pytest.raises(Conflict):
        asyncio.run(router.resume("FLOW-expired", None, None, BackgroundTasks()))
    assert run.state == "expired" and run.phase == "forward"
    asyncio.run(router.compensate("FLOW-expired", None, None, BackgroundTasks()))
    assert run.state == "compensating" and run.phase == "compensation"
    assert run.expires_at == deadline and run.origin == {"kind": "manual"}
    assert rows[("compensation", "write")].history[-1]["state"] == "expired"
    assert gate.call_args.kwargs == {"lock": True}
