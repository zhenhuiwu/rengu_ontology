"""Shared-event refresh contracts; no external calls or database fixtures."""

import ast
import inspect
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql

from app.modules.event import delivery


@pytest.mark.asyncio
async def test_aggregate_locks_and_refreshes_event_without_refreshing_delivery_result():
    stale = SimpleNamespace(id=12, lock_version=1)
    current = SimpleNamespace(id=12, lock_version=2, ingested_at=None)
    receipt = {"status": "alert_created", "alertId": "AL-synthetic"}
    own = SimpleNamespace(state="delivered", result=receipt)
    other = SimpleNamespace(state="processing", result=None)
    session = SimpleNamespace(
        no_autoflush=nullcontext(),
        scalar=AsyncMock(return_value=current),
        scalars=AsyncMock(return_value=[own, other]),
    )

    await delivery.aggregate(session, stale)

    statement = session.scalar.await_args.args[0]
    assert statement.get_execution_options()["populate_existing"] is True
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE OF event" in sql
    assert "event_delivery" not in sql
    assert current.lock_version == 2 and stale.lock_version == 1
    assert current.subscriber_count == 1
    assert current.outcome == delivery.EventOutcome.partial
    assert own.result is receipt and other.state == "processing"


def test_preflight_and_execution_refresh_after_claim_lock_before_mutating_delivery():
    for name in ("prepare", "execute"):
        tree = ast.parse(inspect.getsource(getattr(delivery, name)))
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
        refresh = next(node for node in calls if isinstance(node.func, ast.Name) and node.func.id == "locked_event")
        delivery_lock = next(node for node in calls if isinstance(node.func, ast.Attribute) and node.func.attr == "with_for_update")
        assert delivery_lock.lineno < refresh.lineno
        changes = [node for node in ast.walk(tree) if isinstance(node, ast.Assign)
                   and any(isinstance(child, ast.Attribute) and isinstance(child.value, ast.Name)
                           and child.value.id == "delivery" for target in node.targets for child in ast.walk(target))]
        assert all(refresh.lineno < node.lineno for node in changes)
