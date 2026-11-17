"""Goal-action recovery and verification; real engine cases only use a loopback test DB."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select, text

from app.common.auth import resolve_user
from app.contracts.actions import SubmitResult, SubmitStatus
from app.core.errors import AppError
from app.modules.dynamic.models import ActionRun, ActionStatus, ReconcileResult
from app.modules.qa import task_actions as actions
from app.modules.qa import task_service as service
from app.modules.qa.task_models import QaTask, QaTaskStep
from tests.qa_task_action_support import ACTION, OBJECT, TABLE, bootstrap_task_actions


def fixture():
    user = SimpleNamespace(
        id="U1",
        ontology_id=1,
        func={"action-center": "manage", "qa-workbench": "manage"},
        ontology_role="owner",
        is_service_account=False,
        api_key_prefix=None,
        api_scopes=None,
    )
    task = SimpleNamespace(
        id=1,
        code="QT-offline",
        task_type="goal-agent-v1",
        owner_code="U1",
        ontology_id=1,
        goal="启用设备",
        goal_revision=1,
        contract={"fingerprint": "current"},
        context={"allowActions": True, "activeActionStep": "execute"},
        state="running",
    )
    step = SimpleNamespace(id=7, kind="execute", task_id=1, goal_revision=1, result={}, params={})
    value = {
        "actionType": "enable",
        "objKind": "Device",
        "objId": "d1",
        "params": {"enabled": True},
        "expectedTypeVersion": "v1",
        "verification": {
            "objectType": "Device",
            "objectId": "d1",
            "conditions": [{"field": "enabled", "equals": True}],
        },
    }
    proposal = {
        "proposalId": "PA-original",
        "goalRevision": 1,
        "operationKey": "stable-original-key",
        "proposalStepId": 4,
        "input": value,
        "verification": value["verification"],
    }
    proposal["digest"] = actions._fingerprint(task, value)
    step.params = {"authorization": {key: proposal[key] for key in ("proposalId", "digest", "goalRevision")}}
    step.params["authorization"]["confirmedBy"] = user.id
    return user, task, step, proposal


@pytest.mark.parametrize("change", ["goal", "params", "version", "authorization", "permission", "pause"])
async def test_changed_authority_invalidates_confirmation_before_execution(monkeypatch, change):
    user, task, step, proposal = fixture()
    monkeypatch.setattr(actions, "_lifecycle_lock", AsyncMock())
    monkeypatch.setattr(service, "current_contract", AsyncMock())
    monkeypatch.setattr("app.common.ontology.require_workers_enabled", AsyncMock())
    if change == "goal":
        task.goal_revision += 1
    elif change == "params":
        proposal["input"]["params"]["enabled"] = False
    elif change == "version":
        task.contract = {"fingerprint": "new-definition"}
    elif change == "authorization":
        step.params["authorization"]["digest"] = "superseded"
    elif change == "permission":
        user.func["action-center"] = "view"
    else:
        task.state = "paused"
    with pytest.raises(AppError):
        await actions._authorized(SimpleNamespace(refresh=AsyncMock()), user, task, step, proposal)


@pytest.mark.parametrize(
    "status,code,outcome",
    [
        (ActionStatus.unknown, "QUEUED", "waiting_action"),
        (ActionStatus.unknown, "TIMEOUT", "unknown"),
        (ActionStatus.succeeded, None, "succeeded"),
        (ActionStatus.failed, None, "failed"),
    ],
)
async def test_receipt_separates_queued_from_real_unknown(status, code, outcome):
    run = SimpleNamespace(
        code="ACT-original",
        status=status,
        result_code=code,
        type_version="v1",
        finished_at=None,
        reconcile_result=None,
    )
    svc = SimpleNamespace(detail=AsyncMock(return_value=SimpleNamespace(model_dump=lambda **_: {})))
    result = await actions._receipt(svc, run)
    assert result["outcome"] == outcome and result["runId"] == "ACT-original"


async def test_reconciled_not_executed_is_not_treated_as_success():
    run = SimpleNamespace(
        code="ACT-original",
        status=ActionStatus.reconciled,
        reconcile_result=ReconcileResult.not_executed,
        type_version="v1",
        finished_at=None,
    )
    svc = SimpleNamespace(detail=AsyncMock(return_value=SimpleNamespace(model_dump=lambda **_: {})))
    assert (await actions._receipt(svc, run))["outcome"] == "not_executed"


@pytest.mark.parametrize(
    "actual,expected,status", [(True, True, "verified"), (False, True, "not_met"), (1, True, "not_met")]
)
async def test_successful_receipt_requires_separate_typed_effect_observation(
    monkeypatch, actual, expected, status
):
    user, task, step, proposal = fixture()
    query = AsyncMock(return_value={"runId": "ACT-original", "outcome": "succeeded"})
    monkeypatch.setattr(actions, "query_action", query)
    observed = {
        "rows": [{"enabled": actual}],
        "warnings": [],
        "sources": [{"objectType": "Device", "table": "synthetic_device", "readAt": "2026-11-11 09:00:01"}],
        "sourceRead": {"dataSources": []},
    }
    read = AsyncMock(return_value=observed)
    monkeypatch.setattr(actions.task_tools, "read_objects", read)
    result = await actions.verify_goal(object(), user, task, step, proposal, AsyncMock())
    assert result["status"] == status and result["goalVerified"] is (status == "verified")
    assert result["actionSucceeded"] is True
    read.assert_awaited_once()


async def test_unknown_receipt_does_not_read_effects_or_resubmit(monkeypatch):
    user, task, step, proposal = fixture()
    monkeypatch.setattr(
        actions, "query_action", AsyncMock(return_value={"outcome": "unknown", "runId": "ACT-original"})
    )
    read = AsyncMock()
    monkeypatch.setattr(actions.task_tools, "read_objects", read)
    result = await actions.verify_goal(object(), user, task, step, proposal, AsyncMock())
    assert result["status"] == "unobservable" and not result["goalVerified"]
    read.assert_not_awaited()


@pytest.mark.parametrize("cause", ["missing", "cdc", "old_mirror"])
async def test_missing_or_stale_observation_never_proves_effect(monkeypatch, cause):
    user, task, step, proposal = fixture()
    monkeypatch.setattr(
        actions,
        "query_action",
        AsyncMock(return_value={"outcome": "succeeded", "finishedAt": "2026-11-11T01:00:00+00:00"}),
    )
    observed = {
        "rows": [{"enabled": True}],
        "warnings": [],
        "sources": [{"objectType": "Device", "table": "synthetic_device", "readAt": "2026-11-11 09:00:01"}],
        "sourceRead": {"dataSources": []},
    }
    if cause == "missing":
        observed["rows"] = []
    elif cause == "cdc":
        observed["warnings"] = [{"code": "REALTIME_FRESHNESS_UNKNOWN"}]
    else:
        observed["sources"] = [
            {
                "objectType": "Device",
                "readAt": "2026-11-11 09:00:01",
                "mirrorCompleteness": "full",
                "deletionsAligned": True,
                "baselinePending": False,
                "bindingSignature": "a" * 64,
                "dataVersion": 1,
                "dataPublishedAt": "2026-11-10T00:00:00Z",
            }
        ]
    monkeypatch.setattr(actions.task_tools, "read_objects", AsyncMock(return_value=observed))
    result = await actions.verify_goal(object(), user, task, step, proposal, AsyncMock())
    assert result["status"] == "unobservable" and result["actionSucceeded"] and not result["goalVerified"]


async def test_repeated_confirm_queries_original_run_instead_of_submitting_again(monkeypatch):
    user, task, step, proposal = fixture()
    run = SimpleNamespace(code="ACT-original", status=ActionStatus.staged)

    async def confirm(code):
        run.status = ActionStatus.succeeded
        return run

    svc = SimpleNamespace(confirm=AsyncMock(side_effect=confirm))
    monkeypatch.setattr(actions, "_authorized", AsyncMock())
    monkeypatch.setattr(actions, "_catalog_action", AsyncMock())
    monkeypatch.setattr(actions, "_unsettled", AsyncMock())
    monkeypatch.setattr(actions, "_original", AsyncMock(return_value=(svc, run)))
    monkeypatch.setattr(
        actions, "_receipt", AsyncMock(return_value={"runId": run.code, "outcome": "succeeded"})
    )
    for _ in range(2):
        assert (await actions.confirm_action(SimpleNamespace(info={}), user, task, step, proposal))[
            "runId"
        ] == run.code
    svc.confirm.assert_awaited_once_with("ACT-original")


async def test_independent_resubmit_keeps_task_fence_through_original_retry_link():
    original = SimpleNamespace(review_snapshot={actions.MARKER: {"taskId": "QT-original"}}, retry_of_id=None)
    retry = SimpleNamespace(review_snapshot={}, retry_of_id=17)
    session = SimpleNamespace(get=AsyncMock(return_value=original))
    with pytest.raises(AppError) as error:
        await actions.reject_task_resubmit(session, retry)
    assert error.value.code == "QA_TASK_ACTION_RETRY_REQUIRED"


async def test_legacy_probe_without_task_marker_is_unchanged():
    session = SimpleNamespace(scalar=AsyncMock())
    await actions.preflight_task_action(session, SimpleNamespace())
    session.scalar.assert_not_awaited()


async def test_object_budget_is_recorded_before_original_preflight_fact_query():
    from app.modules.integration.action_edits import existing_row

    exhausted = AppError("预算已耗尽", code="QA_TASK_BUDGET_EXHAUSTED", status_code=409)
    session = SimpleNamespace(
        info={"task_reserve_read": AsyncMock(side_effect=exhausted)}, scalars=AsyncMock()
    )
    with pytest.raises(AppError) as error:
        await existing_row(session, object(), SimpleNamespace(code="Device"), object(), "d1")
    assert error.value is exhausted
    session.scalars.assert_not_awaited()


async def test_nested_function_budget_precedes_invocation_and_execution(monkeypatch):
    from app.modules.functions import executor, invocations

    exhausted = AppError("工具预算已耗尽", code="QA_TASK_BUDGET_EXHAUSTED", status_code=409)
    session = SimpleNamespace(info={"task_reserve_tool": AsyncMock(side_effect=exhausted)})
    begin, execute = AsyncMock(), AsyncMock()
    monkeypatch.setattr(invocations, "begin", begin)
    monkeypatch.setattr(executor, "_invoke_snapshot", execute)
    with pytest.raises(AppError) as error:
        await executor.invoke_snapshot(
            {}, {}, ontology_id=1, code="FN-isolated", version="v1", session=session
        )
    assert error.value is exhausted
    begin.assert_not_awaited()
    execute.assert_not_awaited()


@pytest.mark.parametrize("result_code,guarded", [("QUEUED", True), ("TEST_TIMEOUT", False)])
async def test_unsent_queue_keeps_task_fence_but_true_unknown_uses_original_recovery(
    monkeypatch, result_code, guarded
):
    run = SimpleNamespace(
        status=ActionStatus.unknown,
        result_code=result_code,
        review_snapshot={actions.MARKER: {"taskId": "QT-original"}},
        retry_of_id=None,
    )
    lifecycle = AsyncMock(side_effect=AppError("已停止派发", code="QA_TASK_ACTION_STOPPED", status_code=409))
    monkeypatch.setattr(actions, "_lifecycle_lock", lifecycle)
    if guarded:
        with pytest.raises(AppError) as error:
            await actions.preflight_task_action(SimpleNamespace(), run)
        assert error.value.code == "QA_TASK_ACTION_STOPPED"
        lifecycle.assert_awaited_once()
    else:
        await actions.preflight_task_action(SimpleNamespace(), run)
        lifecycle.assert_not_awaited()


@pytest.fixture(scope="session")
async def committed_actions(engine):
    return await bootstrap_task_actions(engine)


async def new_device(engine):
    identity = "goal-" + uuid4().hex
    async with engine.begin() as setup:
        await setup.execute(text("SELECT set_config('rengu.ontology_id','1',true)"))
        await setup.execute(
            text(f"INSERT INTO public.{TABLE}(ontology_id,object_key,enabled) VALUES(1,:id,false)"),
            {"id": identity},
        )
    return identity


async def test_real_read_only_suggestion_finishes_report_without_staging(committed_actions, engine):
    from app.modules.qa import task_tools

    identity = await new_device(engine)
    async with service.sessions(1) as session:
        user = await resolve_user(session, "U010001")
        task, _ = await service.create(
            session,
            user,
            "建议如何启用合成设备，先别执行",
            None,
            uuid4().hex,
            task_type="goal-agent-v1",
            suggestion_mode="confirm-required",
            read_only_constraint=True,
        )
        (await service.steps(session, task.id))[0].state = "completed"
        read = await service.add_agent_step(session, task, "read_objects")
        code, read_kind = task.code, read.kind
    work = await service.claim(code, 1, read_only=True)

    async def reserve_read():
        await service.reserve_read(code, 1, work["token"])

    async with service.sessions(1) as session:
        result = await task_tools.read_objects(
            session,
            await resolve_user(session, "U010001"),
            {"objectType": OBJECT, "fields": ["enabled"], "objectIds": [identity], "purpose": "读取建议目标"},
            reserve_read,
        )
    assert result["rows"][0]["enabled"] is False and result["sourceRead"]
    await service.finish(code, 1, work, result=result)
    async with service.sessions(1) as session:
        task = await session.scalar(select(QaTask).where(QaTask.code == code))
        (await service.steps(session, task.id))[-1].state = "completed"
        step = await service.add_agent_step(session, task, "propose_action")
        args = {
            "kind": "propose_action",
            "actionType": ACTION,
            "objKind": OBJECT,
            "objId": identity,
            "params": {"enabled": True},
            "expectedTypeVersion": "v1",
            "reason": "依据实际false读取给建议",
            "evidenceStepIds": [read_kind],
            "verification": {**committed_actions["verification"], "objectId": identity},
        }
        step.params = args
    work = await service.claim(code, 1, read_only=True)
    assert work["operation"] == "propose_action"
    async with service.sessions(1) as session:
        task = await session.scalar(select(QaTask).where(QaTask.code == code))
        step = await session.scalar(
            select(QaTaskStep).where(QaTaskStep.task_id == task.id, QaTaskStep.kind == work["step"])
        )
        user = await resolve_user(session, task.owner_code)
        with actions.budgets(session, reserve_read):
            proposal = await actions.prepare_action(session, user, task, step, args)
        assert proposal["executionBlockedReason"] and "runId" not in proposal
    assert await service.finish(code, 1, work, result={"proposal": proposal})
    async with service.sessions(1) as session:
        task = await session.scalar(select(QaTask).where(QaTask.code == code))
        user = await service.actor(session, task)
        public = await service.public(session, user, task)
        assert public["conclusion"], public["evidenceUnavailable"]
        assert public["state"] == "completed" and public["conclusion"]["status"] == "report_ready"
        assert (
            public["suggestedAction"] == proposal and not public["pendingAction"] and not public["actionRun"]
        )
        assert any(fact["sourceRead"] for fact in public["conclusion"]["facts"])
        with pytest.raises(AppError):
            await service.confirm_action(
                session, user, task, task.lock_version, proposal["proposalId"], proposal["digest"]
            )
        assert not await session.scalar(
            select(ActionRun.id).where(ActionRun.obj_kind == OBJECT, ActionRun.obj_id == identity)
        )


@pytest.mark.parametrize("suggestion_mode", [None, "confirm-required"])
async def test_real_engine_stage_commit_confirm_and_read_effect_once(
    committed_actions, engine, monkeypatch, suggestion_mode
):
    measurements = []
    phases = {}
    identity = await new_device(engine)

    real_reserve = service.reserve_action_operation

    async def reserve_action(*args):
        measurements.append(args[-1])
        return await real_reserve(*args)

    monkeypatch.setattr(service, "reserve_action_operation", reserve_action)
    async with service.sessions(1) as session:
        user = await resolve_user(session, "U010001")
        task, _ = await service.create(
            session,
            user,
            "将合成设备启用并独立核验",
            None,
            uuid4().hex,
            task_type="goal-agent-v1",
            allow_actions=suggestion_mode is None,
            suggestion_mode=suggestion_mode,
        )
        task.state = "running"
        task.started_at = service.now()
        task.expires_at = task.started_at + service.DURATION
        task.lease_token = token = uuid4().hex
        task.lease_until = task.started_at + service.LEASE
        propose = QaTaskStep(
            task_id=task.id,
            kind="proposal",
            operation="propose_action",
            params={},
            goal_revision=1,
            state="completed",
            attempts=1,
        )
        session.add(propose)
        await session.flush()
        args = {
            "kind": "propose_action",
            "actionType": ACTION,
            "objKind": OBJECT,
            "objId": identity,
            "params": {"enabled": True},
            "expectedTypeVersion": "v1",
            "reason": "合成受控验证",
            "evidenceStepIds": ["fixture-observation"],
            "verification": {**committed_actions["verification"], "objectId": identity},
        }
        proposal = await actions.prepare_action(session, user, task, propose, args)
        propose.result = {"proposal": proposal}
        execute = QaTaskStep(
            task_id=task.id,
            kind="execute",
            operation="execute_action",
            goal_revision=1,
            state="running",
            attempts=1,
            result={"proposal": proposal},
            params={
                "authorization": {
                    **{key: proposal[key] for key in ("proposalId", "digest", "goalRevision")},
                    "confirmedBy": user.id,
                }
            },
        )
        session.add(execute)
        task.context = {**task.context, "activeProposalStep": "proposal", "activeActionStep": "execute"}
        await session.flush()
        code = task.code

    async def reserve_read():
        measurements.append("read")
        await service.reserve_operation(code, 1, token, "read")

    async with service.sessions(1) as session:
        task = await session.scalar(select(QaTask).where(QaTask.code == code))
        execute = await session.scalar(
            select(QaTaskStep).where(QaTaskStep.task_id == task.id, QaTaskStep.kind == "execute")
        )
        user = await resolve_user(session, task.owner_code)
        staged = await actions.stage_action(
            session,
            user,
            task,
            execute,
            proposal,
            reserve_read=reserve_read,
        )
        execute.result = {**execute.result, **staged}
        run_id = staged["runId"]
        phases["stage"] = measurements.count("read")
    async with service.sessions(1) as session:
        task = await session.scalar(select(QaTask).where(QaTask.code == code))
        execute = await session.scalar(
            select(QaTaskStep).where(QaTaskStep.task_id == task.id, QaTaskStep.kind == "execute")
        )
        user = await resolve_user(session, task.owner_code)
        receipt = await actions.confirm_action(session, user, task, execute, proposal)
        assert receipt["runId"] == run_id and receipt["outcome"] == "succeeded"
        phases["confirm"] = measurements.count("read") - sum(phases.values())
        assert (await actions.confirm_action(session, user, task, execute, proposal))["runId"] == run_id
        phases["confirm_replay"] = measurements.count("read") - sum(phases.values())
    async with service.sessions(1) as session:
        task = await session.scalar(select(QaTask).where(QaTask.code == code))
        execute = await session.scalar(
            select(QaTaskStep).where(QaTaskStep.task_id == task.id, QaTaskStep.kind == "execute")
        )
        user = await resolve_user(session, task.owner_code)
        result = await actions.verify_goal(session, user, task, execute, proposal, reserve_read)
        assert result["status"] == "verified" and result["sourceRead"]["dataSources"]
        assert len(list(await session.scalars(select(ActionRun).where(ActionRun.code == run_id)))) == 1
        phases["verify"] = measurements.count("read") - sum(phases.values())
        await session.refresh(task)
        assert task.reads_used == measurements.count("read") == 19
    print("M3 measured object reads by phase:", phases)


async def staged_for_receiver(committed_actions, identity, enabled=True):
    token = uuid4().hex
    async with service.sessions(1) as session:
        user = await resolve_user(session, "U010001")
        task, _ = await service.create(
            session,
            user,
            "合成回执与效果分别核对",
            None,
            uuid4().hex,
            task_type="goal-agent-v1",
            allow_actions=True,
        )
        task.state, task.lease_token = "running", token
        task.started_at = service.now()
        task.expires_at, task.lease_until = (
            task.started_at + service.DURATION,
            task.started_at + service.LEASE,
        )
        proposal_step = QaTaskStep(
            task_id=task.id,
            kind="proposal",
            operation="propose_action",
            params={},
            goal_revision=1,
            state="completed",
            attempts=1,
        )
        session.add(proposal_step)
        await session.flush()
        proposal = await actions.prepare_action(
            session,
            user,
            task,
            proposal_step,
            {
                "kind": "propose_action",
                "actionType": ACTION,
                "objKind": OBJECT,
                "objId": identity,
                "params": {"enabled": enabled},
                "expectedTypeVersion": "v1",
                "reason": "受控接收器验收",
                "evidenceStepIds": ["fixture-observation"],
                "verification": {**committed_actions["verification"], "objectId": identity},
            },
        )
        proposal_step.result = {"proposal": proposal}
        execution = QaTaskStep(
            task_id=task.id,
            kind="execute",
            operation="execute_action",
            goal_revision=1,
            state="running",
            attempts=1,
            result={"proposal": proposal},
            params={
                "authorization": {
                    **{key: proposal[key] for key in ("proposalId", "digest", "goalRevision")},
                    "confirmedBy": user.id,
                }
            },
        )
        session.add(execution)
        task.context = {**task.context, "activeProposalStep": "proposal", "activeActionStep": "execute"}
        await session.flush()
        code = task.code

    async def read_budget():
        await service.reserve_operation(code, 1, token, "read")

    async with service.sessions(1) as session:
        task = await session.scalar(select(QaTask).where(QaTask.code == code))
        execution = await session.scalar(
            select(QaTaskStep).where(QaTaskStep.task_id == task.id, QaTaskStep.kind == "execute")
        )
        user = await resolve_user(session, task.owner_code)
        staged = await actions.stage_action(
            session, user, task, execution, proposal, reserve_read=read_budget
        )
        execution.result = {**execution.result, **staged}
    return code, proposal, read_budget


@pytest.mark.parametrize("uncertain", [False, True])
async def test_original_engine_with_controlled_http_receiver_is_called_only_once(
    committed_actions, engine, monkeypatch, uncertain
):
    identity = await new_device(engine)
    requests = []

    async def receiver(request):
        requests.append(request)
        return httpx.Response(200, json={"receiptId": "HTTP-original", "accepted": True})

    class Submitter:
        async def submit(self, run_id, key):
            async with httpx.AsyncClient(transport=httpx.MockTransport(receiver)) as client:
                response = await client.post(
                    "http://isolated-receiver.invalid/execute",
                    json={"runId": run_id},
                    headers={"Idempotency-Key": key, "X-Ontology-Id": "1"},
                )
            assert response.json()["accepted"] is True
            return SubmitResult(
                SubmitStatus.UNKNOWN if uncertain else SubmitStatus.SUCCESS,
                receipt_id="HTTP-original",
                reason="合成已接受但响应不确定" if uncertain else None,
                code="TEST_UNKNOWN" if uncertain else "TEST_ACCEPTED",
            )

    monkeypatch.setattr("app.modules.dynamic.ports.get_submitter", lambda *_: Submitter())
    code, proposal, budget = await staged_for_receiver(committed_actions, identity, enabled=uncertain)
    for _ in range(2):
        async with service.sessions(1) as session:
            task = await session.scalar(select(QaTask).where(QaTask.code == code))
            execution = await session.scalar(
                select(QaTaskStep).where(QaTaskStep.task_id == task.id, QaTaskStep.kind == "execute")
            )
            user = await resolve_user(session, task.owner_code)
            receipt = await actions.confirm_action(session, user, task, execution, proposal)
            assert receipt["outcome"] == ("unknown" if uncertain else "succeeded")
    async with service.sessions(1) as session:
        task = await session.scalar(select(QaTask).where(QaTask.code == code))
        execution = await session.scalar(
            select(QaTaskStep).where(QaTaskStep.task_id == task.id, QaTaskStep.kind == "execute")
        )
        user = await resolve_user(session, task.owner_code)
        result = await actions.verify_goal(session, user, task, execution, proposal, budget)
        assert result["status"] == ("unobservable" if uncertain else "not_met")
        assert not result["goalVerified"]
    assert len(requests) == 1 and requests[0].headers["Idempotency-Key"]
    if uncertain:
        async with service.sessions(1) as session:
            user = await resolve_user(session, "U010001")
            with pytest.raises(AppError) as error:
                await actions._unsettled(
                    session, user, {"actionType": ACTION, "objKind": OBJECT, "objId": identity}
                )
            assert error.value.code == "QA_TASK_ACTION_UNSETTLED"


async def test_real_task_and_original_review_confirm_share_lock_order_without_deadlock(
    committed_actions, engine, monkeypatch
):
    from app.modules.automation.runner import action_service
    from app.modules.integration.execution import DatabaseActionSubmitter

    identity = await new_device(engine)
    code, proposal, _ = await staged_for_receiver(committed_actions, identity)
    task_fenced, review_attempted = asyncio.Event(), asyncio.Event()
    real_lock = actions._lifecycle_lock
    real_submit = DatabaseActionSubmitter.submit
    submissions = []

    async def ordered_lock(session, task_code):
        if asyncio.current_task().get_name() == "task-confirm":
            await real_lock(session, task_code)
            task_fenced.set()
            await review_attempted.wait()
        else:
            review_attempted.set()
            await real_lock(session, task_code)

    async def submit(self, run_id, key):
        submissions.append((run_id, key))
        return await real_submit(self, run_id, key)

    monkeypatch.setattr(actions, "_lifecycle_lock", ordered_lock)
    monkeypatch.setattr(DatabaseActionSubmitter, "submit", submit)

    async def task_confirm():
        async with service.sessions(1) as session:
            task = await session.scalar(select(QaTask).where(QaTask.code == code))
            step = await session.scalar(
                select(QaTaskStep).where(QaTaskStep.task_id == task.id, QaTaskStep.kind == "execute")
            )
            user = await resolve_user(session, task.owner_code)
            return await actions.confirm_action(session, user, task, step, proposal)

    async def original_review():
        await task_fenced.wait()
        async with service.sessions(1) as session:
            task = await session.scalar(select(QaTask).where(QaTask.code == code))
            step = await session.scalar(
                select(QaTaskStep).where(QaTaskStep.task_id == task.id, QaTaskStep.kind == "execute")
            )
            user = await resolve_user(session, task.owner_code)
            svc = await action_service(session, user)
            try:
                return await svc.confirm(step.result["runId"])
            except AppError as error:
                assert error.status_code == 409
                return "already-confirmed"

    async with asyncio.timeout(12):
        first, second = await asyncio.gather(
            asyncio.create_task(task_confirm(), name="task-confirm"),
            asyncio.create_task(original_review(), name="original-review"),
        )
    assert first["outcome"] == "succeeded" and second == "already-confirmed"
    assert len(submissions) == 1
