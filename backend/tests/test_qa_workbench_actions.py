"""Only synthetic QA source records; no submitter, worker or external action is called."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core import clock
from app.core.errors import AppError
from app.main import app
from app.modules.admin.models import SysUser
from app.modules.dynamic.models import ActionRun, ActionStatus, SourceType
from app.modules.qa import intent, retained, router
from app.modules.qa import workbench_actions as guard
from app.modules.qa.models import QaSession, QaTurn, TurnKind

pytest_plugins = ("tests.test_qa_workbench",)
AUTH = {"X-Demo-As": "U010001", "X-Ontology-Id": "1"}


async def source(store, readonly=False, *, pinned=True):
    session = store.session
    pk = await session.scalar(select(SysUser.id).where(SysUser.code == "U010001"))
    suffix = uuid4().hex
    conversation = QaSession(code="WBS-" + suffix, owner_id=pk, title="Synthetic", last_at=clock.now())
    session.add(conversation)
    await session.flush()
    turn = QaTurn(
        code=conversation.code + "-T1",
        session_id=conversation.id,
        seq=1,
        kind=TurnKind.system,
        snapshot={},
        sem_plan={
            "workbench": {"schemaVersion": 1, "clientMessageId": suffix, "readOnlyConstraint": readonly}
        },
    )
    origin = {"schemaVersion": 1, "sessionId": conversation.code, "sessionPk": conversation.id, "ownerId": pk}
    run = ActionRun(
        code="WBA-" + suffix,
        action_type_code="WB-ACTION",
        action_name="Synthetic",
        type_version="v1",
        source_type=SourceType.qa,
        source_label=SourceType.qa.value,
        qa_session=conversation.code,
        obj_kind="Device",
        obj_id="synthetic",
        params_text="{}",
        initiator="Synthetic",
        confirmer="U010001",
        idem_key="wb-" + suffix,
        status=ActionStatus.staged,
        submitted_at=clock.now(),
        review_snapshot={guard.MARKER: origin} if pinned else {},
    )
    session.add_all([turn, run])
    await session.flush()
    return conversation, turn, run


@pytest.mark.parametrize(
    "status",
    [
        ActionStatus.staged,
        ActionStatus.approving,
        ActionStatus.executing,
        ActionStatus.failed,
        ActionStatus.unknown,
    ],
)
async def test_read_only_qa_source_blocks_unsent_operations(workbench, status):
    _, _, run = await source(workbench, True)
    run.status, run.result_code = status, "QUEUED"
    await workbench.session.flush()
    with pytest.raises(AppError) as error:
        await guard.preflight(workbench.session, run)
    assert error.value.code == "QA_WORKBENCH_READ_ONLY" and error.value.status_code == 403


@pytest.mark.parametrize(
    "status,code",
    [(ActionStatus.succeeded, None), (ActionStatus.reconciled, None), (ActionStatus.unknown, "TIMEOUT")],
)
async def test_original_outcomes_and_recovery_never_require_live_conversation(status, code):
    session = SimpleNamespace(
        scalar=AsyncMock(side_effect=AssertionError("No source reread for known outcome"))
    )
    run = SimpleNamespace(status=status, result_code=code, qa_session="deleted", source_type=SourceType.qa)
    await guard.lock_origin(session, run)
    await guard.preflight(session, run)
    session.scalar.assert_not_awaited()


async def test_manual_task_and_launch_probes_do_not_gain_a_qa_session_lock():
    session = SimpleNamespace(get=AsyncMock(side_effect=AssertionError("No origin reads")))
    for probe in (
        SimpleNamespace(),
        SimpleNamespace(source_type=SourceType.manual, status=ActionStatus.staged),
        SimpleNamespace(review_snapshot={"goalTask": {"taskId": "original"}}, qa_session="unrelated"),
    ):
        await guard.lock_origin(session, probe)
        await guard.preflight(session, probe)
    session.get.assert_not_awaited()


@pytest.mark.parametrize("change", ["owner", "reused_code", "missing", "missing_marker", "latest_invalid"])
async def test_pinned_source_cannot_rebind_or_fall_back_to_old_permission(workbench, change):
    conversation, turn, run = await source(workbench)
    original = dict(run.review_snapshot[guard.MARKER])
    if change == "owner":
        conversation.owner_id = await workbench.session.scalar(
            select(SysUser.id).where(SysUser.code == "WB-OTHER")
        )
    elif change in ("reused_code", "missing"):
        code, owner = conversation.code, conversation.owner_id
        await workbench.session.delete(conversation)
        await workbench.session.flush()
        if change == "reused_code":
            workbench.session.add(
                QaSession(code=code, owner_id=owner, title="Different epoch", last_at=clock.now())
            )
    elif change == "missing_marker":
        turn.sem_plan = {}
    else:
        workbench.session.add(
            QaTurn(
                code=conversation.code + "-T2",
                session_id=conversation.id,
                seq=2,
                kind=TurnKind.system,
                snapshot={},
                sem_plan={"workbench": {"schemaVersion": 1, "readOnlyConstraint": None}},
            )
        )
    await workbench.session.flush()
    with pytest.raises(AppError) as error:
        await guard.preflight(workbench.session, run)
    assert error.value.code == "QA_WORKBENCH_SOURCE_UNAVAILABLE"
    assert run.review_snapshot[guard.MARKER] == original


async def test_failed_qa_retry_retains_source_even_when_new_record_is_manual(workbench):
    _, _, original = await source(workbench, True)
    original.status = ActionStatus.failed
    child = ActionRun(
        code="WBR-" + uuid4().hex,
        action_type_code="WB-ACTION",
        action_name="Retry",
        source_type=SourceType.manual,
        source_label=SourceType.manual.value,
        initiator="Synthetic",
        idem_key="wb-retry-" + uuid4().hex,
        status=ActionStatus.executing,
        submitted_at=clock.now(),
        retry_of_id=original.id,
    )
    workbench.session.add(child)
    await workbench.session.flush()
    with pytest.raises(AppError) as error:
        await guard.preflight(workbench.session, child)
    assert error.value.code == "QA_WORKBENCH_READ_ONLY"


async def test_legacy_qa_source_with_no_workbench_constraints_keeps_original_behavior(workbench):
    _, turn, run = await source(workbench, pinned=False)
    turn.sem_plan = {}
    await workbench.session.flush()
    await guard.preflight(workbench.session, run)
    assert run.review_snapshot == {}  # Never invent an original session PK for an unpinned legacy run.


async def test_task_scoped_instruction_does_not_lock_unrelated_qa_actions(workbench):
    _, turn, run = await source(workbench, True)
    turn.sem_plan = {"workbench": {**turn.sem_plan["workbench"], "constraintScope": "task"}}
    await workbench.session.flush()
    await guard.preflight(workbench.session, run)
    # Source identity verification remains independent of the retired conversation-wide switch.
    run.review_snapshot = {guard.MARKER: {**run.review_snapshot[guard.MARKER], "ownerId": -1}}
    with pytest.raises(AppError) as error:
        await guard.preflight(workbench.session, run)
    assert error.value.code == "QA_WORKBENCH_SOURCE_UNAVAILABLE"


async def test_read_only_qa_action_card_blocks_stage_but_preserves_original_run_lookup(
    workbench, monkeypatch
):
    _, turn, run = await source(workbench, True)
    turn.kind = TurnKind.answer
    action = {
        "stageVersion": 1,
        "type": "WB-ACTION",
        "params": {},
        "stage": {"typeId": "WB-ACTION", "objKind": "Device", "objId": "synthetic"},
    }
    turn.snapshot = {"answer": {"card": "action", "action": action}}
    await workbench.session.flush()
    fake = SimpleNamespace(
        stage=AsyncMock(side_effect=AssertionError("Readonly must not stage")),
        detail=AsyncMock(return_value={"id": run.code}),
    )
    app.dependency_overrides[router._action_svc] = lambda: fake
    monkeypatch.setattr(intent, "action_policy", AsyncMock(return_value={"mode": "confirm"}))
    monkeypatch.setattr(retained, "authorize_turn", AsyncMock())
    try:
        denied = await workbench.client.post(
            f"/api/qa/v1/turns/{turn.code}/action:stage", headers=AUTH, json={}
        )
        assert denied.status_code == 403 and denied.json()["code"] == "QA_WORKBENCH_READ_ONLY"
        action["runId"] = run.code
        turn.snapshot = {"answer": {"card": "action", "action": action}}
        await workbench.session.flush()
        recovered = await workbench.client.post(
            f"/api/qa/v1/turns/{turn.code}/action:stage", headers=AUTH, json={}
        )
        assert recovered.status_code == 200 and recovered.json()["id"] == run.code
        fake.stage.assert_not_awaited()
    finally:
        app.dependency_overrides.pop(router._action_svc, None)


async def test_read_only_qa_rule_card_never_dispatches_new_rule(workbench, monkeypatch):
    _, turn, _ = await source(workbench, True)
    card = {"id": "R-synthetic", "version": 1, "cardVersion": 1, "triggerKind": "定时"}
    answer = {"card": "rule", "rule": card}
    monkeypatch.setattr(router, "_rule_card", AsyncMock(return_value=(turn, answer, card)))
    from app.modules.dynamic import event_rule_runtime

    dispatch = AsyncMock(side_effect=AssertionError("Readonly must not trigger rule"))
    monkeypatch.setattr(event_rule_runtime, "dispatch", dispatch)
    result = await workbench.client.post(f"/api/qa/v1/turns/{turn.code}/rule:run", headers=AUTH, json={})
    assert result.status_code == 403 and result.json()["code"] == "QA_WORKBENCH_READ_ONLY"
    dispatch.assert_not_awaited()


async def test_new_writable_qa_stage_pins_real_conversation_epoch(workbench, monkeypatch):
    conversation, turn, old = await source(workbench, False, pinned=False)
    await workbench.session.delete(old)
    turn.kind = TurnKind.answer
    turn.snapshot = {
        "answer": {
            "card": "action",
            "action": {
                "stageVersion": 1,
                "type": "WB-ACTION",
                "params": {},
                "stage": {"typeId": "WB-ACTION", "objKind": "Device", "objId": "synthetic"},
            },
        }
    }
    await workbench.session.flush()
    created = []

    async def stage(body):
        run = ActionRun(
            code="WB-NEW-" + uuid4().hex,
            action_type_code=body.type_id,
            action_name="Synthetic",
            type_version="v1",
            source_type=SourceType.qa,
            source_label=SourceType.qa.value,
            qa_session=body.source.session,
            obj_kind=body.obj_kind,
            obj_id=body.obj_id,
            params_text=body.params,
            initiator="Synthetic",
            confirmer="U010001",
            idem_key="wb-new-" + uuid4().hex,
            status=ActionStatus.staged,
            submitted_at=clock.now(),
        )
        workbench.session.add(run)
        await workbench.session.flush()
        created.append(run)
        return run, True

    fake = SimpleNamespace(stage=stage, detail=AsyncMock(return_value={"status": "待确认"}))
    app.dependency_overrides[router._action_svc] = lambda: fake
    monkeypatch.setattr(intent, "action_policy", AsyncMock(return_value={"mode": "confirm"}))
    monkeypatch.setattr(retained, "authorize_turn", AsyncMock())
    try:
        response = await workbench.client.post(
            f"/api/qa/v1/turns/{turn.code}/action:stage", headers=AUTH, json={}
        )
        assert response.status_code == 201, response.text
        assert len(created) == 1
        assert created[0].review_snapshot[guard.MARKER] == {
            "schemaVersion": 1,
            "sessionId": conversation.code,
            "sessionPk": conversation.id,
            "ownerId": conversation.owner_id,
        }
    finally:
        app.dependency_overrides.pop(router._action_svc, None)


async def test_read_only_rule_keeps_previously_saved_result_replay(workbench, monkeypatch):
    from app.modules.dynamic.rules_models import Rule
    from app.modules.governance import dynamic_guard

    _, turn, _ = await source(workbench, True)
    prior = {"status": "done", "runId": 37, "matched": 2}
    card = {"id": "R-synthetic", "version": 1, "cardVersion": 1, "result": prior, "eventId": None}
    monkeypatch.setattr(router, "_rule_card", AsyncMock(return_value=(turn, {"card": "rule"}, card)))
    monkeypatch.setattr(dynamic_guard, "context", AsyncMock(return_value=None))
    original = workbench.session.scalar

    async def scalar(statement, *args, **kwargs):
        if any(item.get("entity") is Rule for item in getattr(statement, "column_descriptions", [])):
            return SimpleNamespace(version=1)
        return await original(statement, *args, **kwargs)

    monkeypatch.setattr(workbench.session, "scalar", scalar)
    response = await workbench.client.post(f"/api/qa/v1/turns/{turn.code}/rule:run", headers=AUTH, json={})
    assert response.status_code == 200 and response.json() == prior
