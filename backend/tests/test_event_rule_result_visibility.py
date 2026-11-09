"""Unexecuted read projection regressions, preserving immutable delivery evidence."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select

from app.modules.dynamic import rule_notifications
from app.modules.dynamic.rules_models import RuleHit
from app.modules.event import exceptions


@pytest.mark.asyncio
@pytest.mark.parametrize("rows,allowed", [
    ([("RH-DEDUPED", None), ("RH-ORIGINAL", 101)], True),
    ([("RH-DEDUPED", None)], False),
    ([("RH-ORIGINAL", 101)], False),
    ([], False),
])
async def test_saved_rule_receipts_require_both_current_hit_and_original_notification_sources(monkeypatch, rows, allowed):
    receipt = {"ruleId": "R1", "hitId": "RH-DEDUPED", "status": "deduped",
               "notificationId": "101", "recipientUserId": "U5", "notificationStatus": "delivered"}
    source = [{"state": "delivered", "attempts": 1, "error": None, "result": deepcopy(receipt), "history": {
        "total": 1, "page": 1, "size": 10, "items": [{"result": deepcopy(receipt), "detail": {
            "previousResult": deepcopy(receipt), "before": {"result": deepcopy(receipt)}}}]}}]
    saved = deepcopy(source)
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(all=lambda: rows)), add=Mock(), flush=AsyncMock())
    scope = AsyncMock(return_value=select(RuleHit.code))
    monkeypatch.setattr(rule_notifications, "visible_notification_hits", scope)
    user = SimpleNamespace(func={"rules": "view"})
    projected = (await exceptions.project_outputs(session, user, source))[0]
    assert projected["state"] == "delivered" and projected["attempts"] == 1 and projected["error"] is None
    history = projected["history"]["items"][0]
    if allowed:
        assert projected["result"] == receipt and history["result"] == receipt
        assert history["detail"]["previousResult"] == receipt and history["detail"]["before"]["result"] == receipt
    else:
        assert projected["result"] is None and projected["resultHidden"] is True
        assert history["result"] is None and history["resultHidden"] is True
        assert history["detail"]["previousResult"] is None and history["detail"]["previousResultHidden"] is True
        assert history["detail"]["before"]["result"] is None
    assert source == saved
    assert session.execute.await_count == scope.await_count == 1
    session.add.assert_not_called()
    session.flush.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [
    {"ruleId": "R1", "status": "not_matched"},
    {"ruleId": "R1", "hitId": []},
    {"ruleId": "R1", "hitId": "RH1", "notificationId": []},
])
async def test_missing_or_corrupt_rule_origins_never_borrow_old_receipts(monkeypatch, result):
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(all=lambda: [])))
    monkeypatch.setattr(rule_notifications, "visible_notification_hits", AsyncMock(return_value=select(RuleHit.code)))
    item = (await exceptions.project_outputs(session, SimpleNamespace(func={"rules": "view"}), [{"result": result}]))[0]
    assert item["result"] is None and item["resultHidden"] is True


@pytest.mark.asyncio
async def test_non_rule_transport_receipts_do_not_require_rule_scope(monkeypatch):
    session = SimpleNamespace(execute=AsyncMock())
    scope = AsyncMock()
    monkeypatch.setattr(rule_notifications, "visible_notification_hits", scope)
    result = {"httpStatus": 200}
    projected = await exceptions.project_outputs(session, SimpleNamespace(func={}), [{"result": result}])
    assert projected == [{"result": result}]
    scope.assert_not_awaited()
    session.execute.assert_not_awaited()
