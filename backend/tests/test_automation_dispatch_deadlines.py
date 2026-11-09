"""Deadline fence regressions: fake clocks and source connections, no live database or network."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table

from app.core.errors import AppError
from app.modules.automation import runner
from app.modules.integration import execution, source_database


def clocks(monkeypatch):
    moment = {"flow": datetime(2030, 1, 1, tzinfo=UTC), "rule": datetime(2020, 1, 1, tzinfo=UTC)}
    monkeypatch.setattr(runner, "execution_now", lambda: moment["flow"])
    monkeypatch.setattr(execution.clock, "now", lambda: moment["rule"])
    return moment


def test_rule_and_flow_deadlines_use_their_own_clocks(monkeypatch):
    moment = clocks(monkeypatch)
    execution.check_dispatch_deadlines(
        moment["rule"] + timedelta(seconds=1), moment["flow"] + timedelta(seconds=1)
    )
    with pytest.raises(AppError) as expired:
        execution.check_dispatch_deadlines(flow_deadline=moment["flow"] - timedelta(seconds=1))
    assert expired.value.code == "AUTOMATION_EXPIRED"
    with pytest.raises(AppError) as expired:
        execution.check_dispatch_deadlines(rule_deadline=moment["rule"] - timedelta(seconds=1))
    assert expired.value.code == "RULE_ACTION_EXPIRED"


def source_fixture(monkeypatch, moment, *, existing=None, expire_at=None):
    receipt = Table(
        "receipt",
        MetaData(),
        *[
            Column(name, String, primary_key=name == "receipt_id")
            for name in ("receipt_id", "run_id", "request_hash", "outcome", "result_code", "reason")
        ],
    )
    target = Table("target", MetaData(), Column("id", Integer, primary_key=True), Column("score", Integer))
    monkeypatch.setattr(source_database, "Table", lambda *_args, **_kwargs: receipt)
    monkeypatch.setattr(source_database, "target_metadata", lambda *_args: target)
    plan = source_database.Plan(
        {},
        "达梦 DM8",
        "public",
        "target",
        "id",
        "receipt",
        "receipt-1",
        "hash-1",
        "ACT-1",
        "1",
        {"score": 10},
        "database://known",
        flow_deadline=moment["flow"] + timedelta(seconds=1),
    )
    statements = []

    def execute(statement):
        if getattr(statement, "is_insert", False):
            statements.append("receipt_insert")
            if expire_at == "receipt_insert":
                moment["flow"] += timedelta(seconds=2)
            return SimpleNamespace(rowcount=1)
        if getattr(statement, "is_update", False):
            statements.append("target_update")
            return SimpleNamespace(rowcount=1)
        if statement.get_final_froms()[0].name == "receipt":
            return SimpleNamespace(mappings=lambda: SimpleNamespace(one_or_none=lambda: existing))
        statements.append("target_lock")
        if expire_at == "target_lock":
            moment["flow"] += timedelta(seconds=2)
        return SimpleNamespace(mappings=lambda: [{"id": 1}])

    return plan, SimpleNamespace(dialect=SimpleNamespace(name="dm"), execute=execute), statements


@pytest.mark.parametrize("expire_at", ["target_lock", "receipt_insert"])
def test_source_never_updates_after_connection_or_lock_wait_crosses_expiry(monkeypatch, expire_at):
    moment = clocks(monkeypatch)
    plan, connection, statements = source_fixture(monkeypatch, moment, expire_at=expire_at)
    with pytest.raises(AppError) as expired:
        source_database.operation(connection, plan)
    assert expired.value.code == "AUTOMATION_EXPIRED"
    assert "target_update" not in statements
    if expire_at == "target_lock":
        assert "receipt_insert" not in statements


def test_existing_source_receipt_remains_queryable_after_expiry(monkeypatch):
    moment = clocks(monkeypatch)
    existing = {
        "receipt_id": "receipt-1",
        "run_id": "ACT-1",
        "request_hash": "hash-1",
        "outcome": "SUCCESS",
        "result_code": "SOURCE_UPDATED",
        "reason": "committed",
    }
    plan, connection, statements = source_fixture(monkeypatch, moment, existing=existing)
    moment["flow"] += timedelta(seconds=2)
    assert source_database.operation(connection, plan) == existing
    assert not statements


@pytest.mark.asyncio
async def test_source_expiry_is_definite_failure_instead_of_unknown(monkeypatch):
    moment = clocks(monkeypatch)
    plan, _, _ = source_fixture(monkeypatch, moment)
    monkeypatch.setattr(
        source_database,
        "perform",
        AsyncMock(side_effect=AppError("expired before write", code="AUTOMATION_EXPIRED", status_code=409)),
    )
    result = await source_database.submit(plan)
    assert result.status == execution.SubmitStatus.FAILED and result.code == "AUTOMATION_EXPIRED"


@pytest.mark.asyncio
async def test_function_rechecks_flow_expiry_after_claim_and_actor_preparation(monkeypatch):
    from app.contracts import functions

    moment = clocks(monkeypatch)
    run = SimpleNamespace(
        state="running", phase="forward", cursor="calculate", expires_at=moment["flow"] + timedelta(seconds=1)
    )
    step = SimpleNamespace(state="running", inputs={}, result=None)
    spec = SimpleNamespace(id="calculate", target="FN-known", version="v1.0.0")
    monkeypatch.setattr(runner, "locked_run", AsyncMock(return_value=run))
    monkeypatch.setattr(runner, "step_rows", AsyncMock(return_value={("forward", "calculate"): step}))
    monkeypatch.setattr(runner, "plan_of", lambda _run: SimpleNamespace(steps=[spec], failure="compensate"))

    async def actor(*_args):
        moment["flow"] += timedelta(seconds=2)
        return SimpleNamespace(id="U-known")

    monkeypatch.setattr(runner, "execution_actor", actor)
    invoke = AsyncMock()
    monkeypatch.setattr(functions, "invoke_version", invoke)
    await runner.execute_function(SimpleNamespace(info={}), "FLOW-known", "calculate")
    assert run.state == step.state == "expired"
    assert run.error_code == "AUTOMATION_EXPIRED"
    invoke.assert_not_awaited()
