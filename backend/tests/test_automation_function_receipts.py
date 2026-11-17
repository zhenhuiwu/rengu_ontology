"""Workflow receipt/error regressions with mocked dependencies; no real database or executor."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError
from app.modules.automation import router, runner
from app.modules.automation.plan import Plan, resolve
from app.modules.dynamic.models import ActionStatus


@pytest.mark.asyncio
async def test_launch_probe_can_capture_source_read_before_action_is_persisted(monkeypatch):
    from app.modules.integration import execution

    session = SimpleNamespace(info={})
    probe = SimpleNamespace(code="pending")
    definition = {"id": "known_action"}
    monkeypatch.setattr(execution, "_preflight", AsyncMock(return_value=definition))
    assert await execution.preflight(session, SimpleNamespace(), probe) == definition
    assert probe.review_snapshot == {}


def function_state():
    run = SimpleNamespace(
        code="FLOW-known",
        state="running",
        cursor="calculate",
        phase="forward",
        finished_at=None,
        error_code=None,
        error_message=None,
        expires_at=None,
    )
    step = SimpleNamespace(
        kind="function",
        state="running",
        inputs={},
        result=None,
        finished_at=None,
        error_code=None,
        error_message=None,
    )
    spec = SimpleNamespace(id="calculate", target="FN-known", version="v1.0.0")
    return run, step, SimpleNamespace(steps=[spec], failure="compensate")


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 409])
async def test_access_or_version_failure_blocks_without_compensating(monkeypatch, status):
    from app.contracts import functions

    run, step, plan = function_state()
    session = SimpleNamespace(info={"last_function_invocation": "FI-stale"})
    monkeypatch.setattr(runner, "locked_run", AsyncMock(return_value=run))
    monkeypatch.setattr(runner, "step_rows", AsyncMock(return_value={("forward", "calculate"): step}))
    monkeypatch.setattr(runner, "plan_of", lambda _run: plan)
    monkeypatch.setattr(runner, "execution_actor", AsyncMock(return_value=SimpleNamespace(id="U-known")))
    compensation = []
    monkeypatch.setattr(runner, "compensation_next", lambda *_args: compensation.append(True))

    async def denied(*_args, **_kwargs):
        session.info["last_function_invocation"] = "FI-actual"
        raise AppError("fixed access error", code="FUNCTION_VERSION_UNAVAILABLE", status_code=status)

    monkeypatch.setattr(functions, "invoke_version", denied)
    await runner.execute_function(session, run.code, "calculate")
    assert run.state == step.state == "blocked_access"
    assert step.result == {"invocationId": "FI-actual"}
    assert not compensation and run.finished_at is None


@pytest.mark.asyncio
async def test_unexpected_function_error_keeps_receipt_without_exception_text(monkeypatch):
    from app.contracts import functions

    run, step, plan = function_state()
    plan.failure = "stop"
    session = SimpleNamespace(info={})
    monkeypatch.setattr(runner, "locked_run", AsyncMock(return_value=run))
    monkeypatch.setattr(runner, "step_rows", AsyncMock(return_value={("forward", "calculate"): step}))
    monkeypatch.setattr(runner, "plan_of", lambda _run: plan)
    monkeypatch.setattr(runner, "execution_actor", AsyncMock(return_value=SimpleNamespace(id="U-known")))

    async def failed(*_args, **_kwargs):
        session.info["last_function_invocation"] = "FI-failed"
        raise TypeError("password must never be retained")

    monkeypatch.setattr(functions, "invoke_version", failed)
    await runner.execute_function(session, run.code, "calculate")
    assert run.state == step.state == "failed"
    assert step.result == {"invocationId": "FI-failed"}
    assert step.error_code == "AUTOMATION_FUNCTION_ERROR"
    assert "password" not in step.error_message


@pytest.mark.asyncio
async def test_retry_preserves_previous_function_attempt_result(monkeypatch):
    run = SimpleNamespace(code="FLOW-known", state="failed", phase="forward", cursor="calculate")
    old_result = {"invocationId": "FI-failed"}
    step = SimpleNamespace(
        kind="function",
        state="failed",
        attempts=1,
        action_run_id=None,
        result=old_result,
        error_code="FUNCTION_INPUT_INVALID",
        history=[],
        error_message="safe",
        started_at=None,
        finished_at=None,
    )
    monkeypatch.setattr(router, "control", AsyncMock(return_value=run))
    monkeypatch.setattr(router, "step_rows", AsyncMock(return_value={("forward", "calculate"): step}))
    monkeypatch.setattr(router.service, "detail", AsyncMock(return_value={}))
    monkeypatch.setattr(router, "require_ontology_id", lambda _session: 8)
    tasks = SimpleNamespace(add_task=lambda *_args: None)
    await router.retry_step(run.code, SimpleNamespace(), SimpleNamespace(), tasks)
    assert step.result is None and step.state == "pending"
    assert step.history[0]["result"] == old_result
    assert step.history[0]["attempt"] == 1 and step.history[0]["errorCode"] == "FUNCTION_INPUT_INVALID"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [ActionStatus.unknown, ActionStatus.succeeded])
async def test_retry_never_replaces_unknown_or_successful_external_action(monkeypatch, status):
    run = SimpleNamespace(code="FLOW-known", state="failed", phase="forward", cursor="write")
    step = SimpleNamespace(kind="action", state="failed", attempts=1, action_run_id=11, history=[])
    record = SimpleNamespace(status=status, review_snapshot={})
    monkeypatch.setattr(router, "control", AsyncMock(return_value=run))
    monkeypatch.setattr(router, "step_rows", AsyncMock(return_value={("forward", "write"): step}))
    session = SimpleNamespace(get=AsyncMock(return_value=record))
    with pytest.raises(AppError) as error:
        await router.retry_step(
            run.code, session, SimpleNamespace(), SimpleNamespace(add_task=lambda *_args: None)
        )
    assert error.value.code == "ACTION_RESULT_UNKNOWN"
    assert step.action_run_id == 11 and not step.history


@pytest.mark.asyncio
async def test_action_success_exposes_actual_parameters_to_forward_and_compensation(monkeypatch):
    plan = Plan.model_validate(
        {
            "steps": [
                {
                    "id": "write",
                    "name": "写入",
                    "kind": "action",
                    "target": "known_action",
                    "version": "v1",
                    "objectId": {"value": "object-1"},
                    "compensation": {
                        "target": "known_undo",
                        "version": "v1",
                        "objectId": {"value": "object-1"},
                        "params": {"score": {"source": "step", "path": "write.params.score"}},
                    },
                }
            ]
        }
    )
    original_inputs = {"objectId": "object-1", "params": {"base": 5}}
    step = SimpleNamespace(state="waiting_action", action_run_id=11, inputs=original_inputs, result=None)
    run = SimpleNamespace(state="waiting_action", phase="forward", cursor="write", inputs={}, origin={},
                          expires_at=None)
    record = SimpleNamespace(
        code="ACT-known",
        status=ActionStatus.succeeded,
        review_snapshot={},
        ext_ref="receipt-known",
        params={"base": 5, "score": 10},
        params_text='{"base":5}',
    )
    rows = {("forward", "write"): step}
    monkeypatch.setattr(runner, "locked_run", AsyncMock(return_value=run))
    monkeypatch.setattr(runner, "step_rows", AsyncMock(return_value=rows))
    monkeypatch.setattr(runner, "plan_of", lambda _run: plan)
    session = SimpleNamespace(scalar=AsyncMock(return_value=record))
    assert await runner.advance(session, "FLOW-known") == {"continue": True}
    session.scalar.assert_awaited_once()
    assert step.state == run.state == "succeeded" and run.cursor is None
    assert step.result == {"status": "succeeded", "runId": "ACT-known", "receiptId": "receipt-known",
                           "params": {"base": 5, "score": 10}}
    assert step.inputs == original_inputs
    context = runner.context_of(run, rows)
    assert resolve(plan.steps[0].compensation.params["score"], context) == 10
