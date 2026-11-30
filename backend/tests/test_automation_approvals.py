from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.common.auth import CurrentUser
from app.core.errors import Forbidden
from app.modules.automation import approvals, runner, service
from app.modules.automation.plan import Plan


def reversible(step_id):
    call = {"target": "action", "version": "v1", "objectId": {"value": "object-1"}}
    return {"id": step_id, "name": step_id, "kind": "action", **call, "compensation": call}


@pytest.mark.asyncio
async def test_approval_escalation_moves_gate_and_rejection_starts_compensation(monkeypatch):
    plan = Plan.model_validate({"failure": "compensate", "steps": [reversible("write"), {
        "id": "review", "name": "人工审批", "kind": "approval",
        "approval": {"assigneeId": "U-first", "timeoutSeconds": 20, "escalateTo": "U-backup"},
    }]})
    now = datetime(2026, 11, 21, tzinfo=UTC)
    run = SimpleNamespace(state="running", phase="forward", cursor="review", expires_at=None, data_purpose=None,
                          origin={"kind": "manual"})
    step = SimpleNamespace(kind="approval", state="pending", phase="forward", step_key="review",
                           inputs=None, attempts=0, history=[], result=None)
    rows = {("forward", "write"): SimpleNamespace(state="succeeded"), ("forward", "review"): step,
            ("compensation", "write"): SimpleNamespace(state="pending")}
    session = SimpleNamespace(info={})
    first = CurrentUser(id="U-first", name="首审", ontology_role="viewer", func={"rules": "view"})
    backup = CurrentUser(id="U-backup", name="接手", ontology_role="viewer", func={"rules": "view"})
    spec = plan.steps[-1].approval
    monkeypatch.setattr(service, "execution_now", lambda: now)
    monkeypatch.setattr(approvals, "approvers", AsyncMock(return_value=[{"id": backup.id}]))
    monkeypatch.setattr(service, "require_execution_enabled", AsyncMock())
    monkeypatch.setattr(service, "authorize_origin_read", AsyncMock())
    monkeypatch.setattr(runner, "step_rows", AsyncMock(return_value=rows))
    monkeypatch.setattr(runner, "plan_of", lambda _run: plan)
    await approvals.advance(session, run, step, spec, plan, rows)
    assert approvals.can_decide(session, first, run, step, now)
    now += timedelta(seconds=20)
    await approvals.advance(session, run, step, spec, plan, rows)
    assert step.attempts == 1 and step.history[-1]["kind"] == "approvalEscalated"
    with pytest.raises(Forbidden):
        await approvals.decide(session, first, run, "review", "approve", None)
    assert await approvals.decide(session, backup, run, "review", "reject", None)
    assert (run.state, run.phase, run.cursor) == ("compensating", "compensation", "write")
    assert step.result["approved"] is False and step.result["decidedBy"] == backup.id
    assert not await approvals.decide(session, backup, run, "review", "reject", None)


def test_rejected_reversal_does_not_skip_earlier_compensating_actions():
    plan = Plan.model_validate({"steps": [reversible("first"), reversible("last")]})
    run = SimpleNamespace(phase="compensation", cursor="last", state="compensating")
    rows = {("forward", spec.id): SimpleNamespace(state="succeeded") for spec in plan.steps}
    rows.update({("compensation", spec.id): SimpleNamespace(state="pending", step_key=spec.id) for spec in plan.steps})
    failed = rows[("compensation", "last")]
    assert runner.compensate_failure(run, failed, plan, rows, service.invalid("明确失败")) == {"continue": True}
    assert failed.state == "compensation_incomplete" and run.cursor == "first"
    rows[("compensation", "first")].state = "succeeded"
    runner.compensation_next(run, plan, rows)
    assert run.state == "compensation_incomplete" and run.error_code == "AUTOMATION_COMPENSATION_INCOMPLETE"
    assert "last" in run.error_message and "明确失败" in run.error_message
