"""Persistent compute flow boundaries, using mocks only and no real executors."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.core.errors import AppError
from app.modules.automation import router, runner
from app.modules.automation import service as flow_service
from app.modules.automation.plan import Plan, resolve
from app.modules.functions import jobs
from app.modules.machine.tools import function_tools


def waiting_flow(monkeypatch, state):
    plan = Plan.model_validate({"steps": [
        {"id": "calculate", "name": "计算", "kind": "function", "target": "FN-known", "version": "v1"},
        {"id": "write", "name": "动作", "kind": "action", "target": "known_action", "version": "v1",
         "objectId": {"value": "object-1"},
         "params": {"score": {"source": "step", "path": "calculate.output.score"}}},
    ]})
    run = SimpleNamespace(code="FLOW-known", state="waiting_function", cursor="calculate", phase="forward",
                          expires_at=None, error_code=None, error_message=None, inputs={}, origin={})
    step = SimpleNamespace(state="waiting_function", kind="function", function_job_id=7, action_run_id=None,
                           attempts=1, result=None, error_code=None, error_message=None, finished_at=None)
    rows = {("forward", "calculate"): step}
    job = SimpleNamespace(code="FJ-known", state=state)
    monkeypatch.setattr(runner, "locked_run", AsyncMock(return_value=run))
    monkeypatch.setattr(runner, "step_rows", AsyncMock(return_value=rows))
    monkeypatch.setattr(runner, "plan_of", lambda _run: plan)
    monkeypatch.setattr(runner, "linked_function_job", AsyncMock(return_value=job))
    monkeypatch.setattr(runner, "execution_actor", AsyncMock(return_value=SimpleNamespace(id="U-known")))
    monkeypatch.setattr(jobs, "public", lambda *_args, **_kwargs: {"invocationId": "FI-known"})
    monkeypatch.setattr(jobs, "original_actor", AsyncMock(return_value=SimpleNamespace(id="U-known")))
    return run, step, plan, rows, job


@pytest.mark.asyncio
async def test_successful_job_output_reaches_next_action_without_resubmitting(monkeypatch):
    run, step, plan, rows, _job = waiting_flow(monkeypatch, "succeeded")
    monkeypatch.setattr(jobs, "result", lambda _job: {"score": 10})
    create = AsyncMock()
    monkeypatch.setattr(jobs, "create", create)
    assert await runner.advance(SimpleNamespace(), run.code) == {"continue": True}
    assert run.cursor == "write" and step.attempts == 1
    assert step.result == {"output": {"score": 10}, "invocationId": "FI-known", "jobId": "FJ-known"}
    assert resolve(plan.steps[1].params["score"], runner.context_of(run, rows)) == 10
    create.assert_not_awaited()


@pytest.mark.asyncio
async def test_unknown_job_keeps_original_attempt_waiting(monkeypatch):
    run, step, _plan, _rows, _job = waiting_flow(monkeypatch, "unknown")
    create = AsyncMock()
    monkeypatch.setattr(jobs, "create", create)
    assert await runner.advance(SimpleNamespace(), run.code) is None
    assert run.state == step.state == "waiting_function"
    assert run.error_code == "AUTOMATION_FUNCTION_JOB_UNKNOWN" and step.attempts == 1
    create.assert_not_awaited()


@pytest.mark.asyncio
async def test_action_proof_rejects_boolean_substituted_for_number(monkeypatch):
    run, step, plan, _rows, _job = waiting_flow(monkeypatch, "succeeded")
    step.result = {"jobId": "FJ-known", "invocationId": "FI-known", "output": {"score": True}}
    monkeypatch.setattr(jobs, "result", lambda _job: {"score": 1})
    with pytest.raises(AppError) as error:
        await runner.verify_function_result(SimpleNamespace(), run, step, plan.steps[0])
    assert error.value.code == "AUTOMATION_FUNCTION_JOB_CHANGED"


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["consume", "action-proof"])
async def test_revoked_function_grant_blocks_successful_result_consumption(monkeypatch, boundary):
    run, step, plan, _rows, job = waiting_flow(monkeypatch, "succeeded")
    error = AppError("函数执行授权已撤销", code="FORBIDDEN", status_code=403)
    monkeypatch.setattr(jobs, "original_actor", AsyncMock(side_effect=error))
    consumed = []
    monkeypatch.setattr(jobs, "result", lambda _job: consumed.append(True))
    if boundary == "consume":
        assert await runner.advance(SimpleNamespace(), run.code) is None
        assert run.state == step.state == "blocked_access" and run.error_code == "FORBIDDEN"
        assert run.cursor == "calculate"
    else:
        with pytest.raises(AppError) as denied:
            await runner.verify_function_result(SimpleNamespace(), run, step, plan.steps[0])
        assert denied.value.status_code == 403
    assert job.state == "succeeded" and not consumed


@pytest.mark.asyncio
async def test_cancelling_flow_never_advances_after_racing_job_success(monkeypatch):
    run, step, _plan, _rows, _job = waiting_flow(monkeypatch, "succeeded")
    run.state = "cancel_requested"
    assert await runner.advance(SimpleNamespace(), run.code) is None
    assert run.state == step.state == "cancelled" and run.cursor == "calculate"


@pytest.mark.asyncio
async def test_retry_cannot_clear_unknown_job(monkeypatch):
    run = SimpleNamespace(code="FLOW-known", state="failed", phase="forward", cursor="calculate")
    step = SimpleNamespace(state="failed", kind="function", attempts=1, function_job_id=7, action_run_id=None)
    monkeypatch.setattr(router, "control", AsyncMock(return_value=run))
    monkeypatch.setattr(router, "step_rows", AsyncMock(return_value={("forward", "calculate"): step}))
    session = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(state="unknown")))
    with pytest.raises(AppError) as error:
        await router.retry_step(run.code, session, SimpleNamespace(), SimpleNamespace())
    assert error.value.code == "FUNCTION_JOB_UNRESOLVED" and step.function_job_id == 7


@pytest.mark.asyncio
async def test_resume_keeps_linked_job_discoverable_before_background_wakeup(monkeypatch):
    run = SimpleNamespace(code="FLOW-known", state="blocked_access", phase="forward", cursor="calculate")
    step = SimpleNamespace(function_job_id=7)
    monkeypatch.setattr(router, "control", AsyncMock(return_value=run))
    monkeypatch.setattr(router, "step_rows", AsyncMock(return_value={("forward", "calculate"): step}))
    monkeypatch.setattr(router.service, "detail", AsyncMock(return_value={}))
    monkeypatch.setattr(router, "require_ontology_id", lambda _session: 8)
    await router.resume(run.code, SimpleNamespace(), SimpleNamespace(), SimpleNamespace(add_task=lambda *_args: None))
    assert run.state == "waiting_function" and step.function_job_id == 7


@pytest.mark.asyncio
@pytest.mark.parametrize("readable_control", [False, True])
async def test_job_visibility_also_protects_retained_flow_output(monkeypatch, readable_control):
    from app.modules.governance import retained_functions

    stamp = datetime(2026, 11, 7, tzinfo=UTC)
    plan = Plan.model_validate({"steps": [
        {"id": "calculate", "name": "计算", "kind": "function", "target": "FN-known", "version": "v1"},
    ]})
    run = SimpleNamespace(id=5, code="FLOW-known", definition={"code": "known", **plan.model_dump()},
        name="流程", version=1, created_at=stamp,
        state="succeeded", phase="forward", cursor=None, actor="U-known", origin={"kind": "manual"},
        inputs={"private": "private-job-value"}, started_at=stamp, finished_at=stamp,
        expires_at=None, error_code=None, error_message=None)
    step = SimpleNamespace(step_key="calculate", phase="forward", name="计算", kind="function", state="succeeded",
        attempts=1, action_run_id=None, function_job_id=7, inputs=run.inputs, result=run.inputs,
        history=[run.inputs], error_code=None, error_message=None, started_at=stamp, finished_at=stamp)
    session = SimpleNamespace(scalars=AsyncMock(return_value=[step]),
                              get=AsyncMock(return_value=SimpleNamespace(code="FJ-known")))
    user = SimpleNamespace()
    monkeypatch.setattr(flow_service, "get_run", AsyncMock(return_value=run))
    monkeypatch.setattr(flow_service, "authorize_read", AsyncMock(return_value=plan))
    retained = AsyncMock()
    monkeypatch.setattr(retained_functions, "authorize_plan_record", retained)
    monkeypatch.setattr("app.modules.dynamic.catalog.get_list_catalog", AsyncMock(return_value=object()))
    monkeypatch.setattr("app.modules.dynamic.service.ActionService", Mock(return_value=object()))
    read_job = AsyncMock(return_value=SimpleNamespace(code="FJ-known", _result_unavailable="明文授权已撤销"))
    if not readable_control:
        read_job.side_effect = AppError("已撤权", code="FORBIDDEN", status_code=403)
    monkeypatch.setattr(jobs, "get", read_job)
    detail = await flow_service.detail(session, user, run.code)
    retained.assert_awaited_once_with(session, user, plan, stamp)
    read_job.assert_awaited_once_with(session, user, "FJ-known")
    assert "private-job-value" not in json.dumps(detail)
    assert detail["inputs"] is None and detail["steps"][0]["result"] is None
    assert detail["definition"] is None and detail["steps"][0]["history"] == []
    assert detail["valuesUnavailable"] and detail["state"] == "succeeded"
    assert detail["steps"][0]["jobId"] == ("FJ-known" if readable_control else None)


@pytest.mark.asyncio
async def test_fixed_synchronous_contract_rejects_async_snapshot(monkeypatch):
    from app.contracts import functions

    monkeypatch.setattr(functions, "version_snapshot", AsyncMock(return_value={"runtimeMode": "remote_job"}))
    invoke = AsyncMock()
    monkeypatch.setattr(functions, "invoke_snapshot", invoke)
    with pytest.raises(AppError) as error:
        await functions.invoke_version(SimpleNamespace(info={}), SimpleNamespace(), "FN-known", "v1", {})
    assert error.value.code == "FUNCTION_ASYNC_REQUIRED"
    invoke.assert_not_awaited()


def test_async_machine_tool_declares_stable_key_and_job_operations():
    from app.modules.static.capabilities import _function_machine

    function = {"id": "FN-known", "name": "known", "title": "计算", "description": "",
                "inputs": [], "version": "v1", "runtimeMode": "remote_job", "inputSchema": {"type": "object"},
                "machine": _function_machine("FN-known", "remote_job")}
    tools = function_tools([function], set())
    submit = tools[0]
    assert submit["binding"]["path"].endswith("/functions/FN-known/jobs")
    assert submit["binding"]["headers"] == ["Idempotency-Key"]
    assert "idempotencyKey" in submit["schema"]["required"]
    assert {tool["name"] for tool in tools} == {"fn_known", "fn_status_known", "fn_query_known", "fn_cancel_known"}
