"""Unexecuted regressions: durable workflow proof, source checks and retry isolation.

Fakes only; these definitions have not been run during the supervised UI acceptance.
"""

import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError
from app.modules.automation import rule_binding, runner
from app.modules.automation.models import Automation, AutomationRun
from app.modules.automation.plan import Plan
from app.modules.dynamic.models import ActionStatus, SourceType
from app.modules.dynamic.rules_models import HitResult, RuleStatus


def plan_definition():
    return {"validitySeconds": 60, "steps": [{
        "id": "write", "name": "跨对象动作", "kind": "action", "target": "change", "version": "v1",
        "objectId": {"value": "99"}, "params": {"score": {"value": 42}},
    }]}


def step_proof(monkeypatch, *, phase="forward"):
    from app.modules.integration import action_edits

    stamp = datetime(2030, 1, 1, tzinfo=UTC)
    body = plan_definition()
    run = NS(id=1, code="FLOW-real", version=3, automation_id=2, ontology_id=1,
             cursor="write", phase=phase, state="waiting_action", actor="owner", origin={}, inputs={},
             definition={**body, "code": "flow"}, started_at=stamp, expires_at=stamp + timedelta(seconds=60))
    step = NS(run_id=1, step_key="write", phase=phase, kind="action", ontology_id=1,
              inputs={"objectId": "99", "params": {"score": 42}})
    action = NS(id=7, ontology_id=1, action_type_code="change", type_version="v1", obj_kind="Other",
                obj_id="99", params={"score": 42}, created_by="owner", review_snapshot={"automation": {
                    "runId": run.code, "stepId": "write", "phase": phase, "version": 3,
                }})
    current = NS(enabled=True, version=3, definition=body)

    async def get(model, _key):
        return run if model is AutomationRun else current if model is Automation else None

    session = NS(scalars=AsyncMock(return_value=[step]), get=AsyncMock(side_effect=get))
    monkeypatch.setattr(runner, "step_rows", AsyncMock(return_value={("forward", "write"): step}))
    monkeypatch.setattr(runner, "execution_now", lambda: stamp)
    monkeypatch.setattr(runner, "execution_actor", AsyncMock(return_value=NS(id="owner")))
    monkeypatch.setattr(action_edits, "execution_definition", AsyncMock(return_value={"targetKind": "Other"}))
    return session, run, step, action


async def test_review_json_without_real_step_fk_is_never_authority():
    action = NS(id=7, review_snapshot={"automation": {"runId": "FLOW-forged"}})
    with pytest.raises(AppError) as exc:
        await runner.preflight_action(NS(scalars=AsyncMock(return_value=[])), action)
    assert exc.value.code == "AUTOMATION_STEP_CHANGED"


async def test_valid_step_attaches_actual_flow_proof(monkeypatch):
    session, flow, step, action = step_proof(monkeypatch)
    await runner.preflight_action(session, action)
    assert action._automation_context["run"] is flow
    assert action._automation_context["step"] is step
    assert action._automation_deadline == flow.expires_at


@pytest.mark.parametrize("change", ["target", "params", "actor", "deadline", "tag"])
async def test_frozen_step_cannot_change_target_params_actor_or_deadline(monkeypatch, change):
    session, flow, step, action = step_proof(monkeypatch)
    if change == "target":
        action.obj_id = "2"
    elif change == "params":
        step.inputs["params"]["score"] = 100
    elif change == "actor":
        action.created_by = "someone-else"
    elif change == "deadline":
        flow.expires_at += timedelta(seconds=1)
    else:
        action.review_snapshot["automation"]["stepId"] = "another"
    with pytest.raises(AppError):
        await runner.preflight_action(session, action)


def rule_proof(monkeypatch, *, phase="forward"):
    from app.common import auth
    from app.modules.dynamic import row_scope, rule_runtime, sections
    from app.modules.event import simulation
    from app.modules.governance import dynamic_guard, policy
    from app.modules.machine import principal

    config = {"enabled": True, "id": "flow", "version": 3, "inputs": {
        "device": {"source": "context", "path": "objectId"},
    }}
    trigger = {"kind": "事件", "enabled": True, "eventId": "changed", "runAsUserId": "owner",
               "automation": config}
    current = {"version": 1, "objKind": "OfficeDevice", "expr": "score >= 30", "conds": [],
               "logic": "all", "trigger": trigger, "autoStage": {}, "output": "alert", "level": "low"}
    rule = NS(id=4, code="R-real", version=1, status=RuleStatus.published, trigger=trigger,
              auto_stage={}, obj_kind="OfficeDevice")
    identity = "EV-real\0R-real"
    hit_code = "RH-" + hashlib.sha256(identity.encode()).hexdigest()[:60]
    alert = NS(id=8, code="AL-real", hit_code=hit_code, deleted_at=None, rule_code=rule.code,
               rule_version="v1", obj_kind="OfficeDevice", obj_id="2", created_by="owner", ontology_id=1)
    hit = NS(code=hit_code, is_seed=False, rule_id=4, rule_version=1, alert_id=8,
             result=HitResult.alert, obj_kind="OfficeDevice", obj_id="2", created_by="owner", ontology_id=1)
    event_def = {"id": "changed", "payload": []}
    event = NS(code="EV-real", ontology_id=1, is_seed=False, is_test=False, payload={},
               definition_snapshot=event_def, obj_kind="OfficeDevice", object_id="2", release_id=5)
    # Legacy real flow: no new hitCode/ruleSnapshot fields are manufactured.
    flow = NS(actor="owner", ontology_id=1, version=3, definition={"code": "flow"}, inputs={"device": "2"},
              origin={"kind": "event", "ruleId": rule.code, "ruleVersion": 1, "alertId": alert.code,
                      "eventId": event.code, "eventCode": event.code, "objectKind": "OfficeDevice",
                      "objectId": "2", "payload": {}})
    plan = Plan.model_validate({**plan_definition(), "inputs": [{"api": "device", "name": "设备"}]})
    proof = {"run": flow, "step": NS(phase=phase), "user": NS(id="owner"), "plan": plan}
    action = NS(source_type=SourceType.rule, rule_code=rule.code, rule_version="v1", obj_id="99", obj_kind="Other")
    session = NS(scalar=AsyncMock(side_effect=[rule, alert, hit, event]), get=AsyncMock(return_value=NS(
        snapshot={"eventTypes": {"changed": event_def}, "rules": {rule.code: current}})))
    monkeypatch.setattr(auth, "check_func", lambda *_: None)
    monkeypatch.setattr(principal, "actor_of", lambda owner: owner.id)
    monkeypatch.setattr(sections, "rule_def", lambda *_: current)
    monkeypatch.setattr(row_scope, "visible_references", AsyncMock(return_value={("OfficeDevice", "2")}))
    monkeypatch.setattr(dynamic_guard, "event_payload", AsyncMock())
    monkeypatch.setattr(policy, "enforce", AsyncMock())
    monkeypatch.setattr(simulation, "filter_matches", lambda *_: True)
    evaluate = AsyncMock(return_value=True)
    monkeypatch.setattr(rule_runtime, "evaluate_target", evaluate)
    return session, action, proof, evaluate


async def test_legacy_source_is_proven_from_event_release_and_real_hit(monkeypatch):
    session, action, proof, evaluate = rule_proof(monkeypatch)
    original_origin = dict(proof["run"].origin)
    await rule_binding.validate_rule_action(session, action, proof)
    assert evaluate.await_args.args[3] == "2"  # Original rule object, not cross-object action 99.
    assert proof["run"].origin == original_origin


@pytest.mark.parametrize("phase", ["forward", "compensation"])
async def test_compensation_keeps_proof_but_skips_forward_predicate(monkeypatch, phase):
    session, action, proof, evaluate = rule_proof(monkeypatch, phase=phase)
    evaluate.return_value = False
    if phase == "forward":
        with pytest.raises(AppError) as exc:
            await rule_binding.validate_rule_action(session, action, proof)
        assert exc.value.code == "RULE_ACTION_PREDICATE_CHANGED"
    else:
        await rule_binding.validate_rule_action(session, action, proof)
        evaluate.assert_not_awaited()


@pytest.mark.parametrize("change", ["inputs", "binding", "hit"])
async def test_real_source_still_rejects_frozen_input_or_source_tampering(monkeypatch, change):
    session, action, proof, evaluate = rule_proof(monkeypatch)
    if change == "inputs":
        proof["run"].inputs["device"] = "99"
    elif change == "binding":
        proof["run"].origin["ruleBinding"] = {"enabled": False}
    else:
        proof["run"].origin["hitCode"] = "RH-forged"
    with pytest.raises(AppError):
        await rule_binding.validate_rule_action(session, action, proof)
    evaluate.assert_not_awaited()


async def test_dispatch_guard_failure_never_triggers_business_compensation(monkeypatch):
    plan = Plan.model_validate({**plan_definition(), "failure": "compensate"})
    run = NS(state="waiting_action", cursor="write", phase="forward")
    step = NS(action_run_id=7)
    record = NS(id=7, status=ActionStatus.failed, result_code=None)
    session = NS(get=AsyncMock(return_value=record), scalar=AsyncMock(return_value=NS(msg="RULE_ACTION_SOURCE_CHANGED")))
    monkeypatch.setattr(runner, "locked_run", AsyncMock(return_value=run))
    monkeypatch.setattr(runner, "plan_of", lambda _: plan)
    monkeypatch.setattr(runner, "step_rows", AsyncMock(return_value={("forward", "write"): step}))
    compensate = AsyncMock()
    monkeypatch.setattr(runner, "compensation_next", compensate)
    assert await runner.advance(session, "FLOW-real") is None
    assert run.state == step.state == "blocked_access"
    assert run.error_code == "RULE_ACTION_SOURCE_CHANGED"
    compensate.assert_not_called()


async def test_generic_action_resubmit_refuses_real_flow_link(monkeypatch):
    from app.modules.dynamic.service import ActionService
    from app.modules.integration import reconcile

    record = NS(id=7, code="ACT-old")
    session = NS(scalar=AsyncMock(return_value=1))
    service = NS(session=session, get=AsyncMock(return_value=record), _operation_access=AsyncMock())
    service._automation_retry_reason = lambda run: ActionService._automation_retry_reason(service, run)
    monkeypatch.setattr(reconcile, "lock_run", AsyncMock(return_value=record))
    with pytest.raises(AppError) as exc:
        await ActionService.resubmit(service, record.code)
    assert exc.value.code == "AUTOMATION_RETRY_REQUIRED"
    service._operation_access.assert_not_awaited()
    # The single query includes both current FK and retry history; stale ACTs cannot shed flow proof.
    sql = str(session.scalar.await_args.args[0])
    assert "action_run_id" in sql and "history" in sql


async def test_savepoint_policy_rejection_refreshes_modified_step_before_propagation(monkeypatch):
    class Savepoint:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            # SQLAlchemy expires attributes changed inside a rolled-back savepoint.
            step.expired = True

    step = NS(phase="forward", step_key="write", attempts=1, expired=False)
    run = NS(code="FLOW-real", version=3, origin={})
    record = NS(id=7, review_snapshot={})
    svc = NS(catalog=NS(action_meta=lambda _: {"kind": "Other"}), validate_launch=AsyncMock(),
             stage=AsyncMock(return_value=(record, True)), apply_policy=AsyncMock(side_effect=AppError(
                 "denied", code="FORBIDDEN", status_code=403)))

    async def refresh(row):
        assert row.expired
        row.expired = False
        row.action_run_id = None

    session = NS(scalar=AsyncMock(return_value=NS(version="v1")), begin_nested=Savepoint,
                 flush=AsyncMock(), refresh=AsyncMock(side_effect=refresh))
    monkeypatch.setattr(runner, "action_service", AsyncMock(return_value=svc))
    call = Plan.model_validate(plan_definition()).steps[0]
    with pytest.raises(AppError) as exc:
        await runner.create_action(session, NS(id="owner"), run, step, call, {})
    assert exc.value.code == "FORBIDDEN" and not step.expired and step.action_run_id is None
    session.refresh.assert_awaited_once_with(step)
