"""Suggestions need evidence, while concrete human consent alone authorizes execution."""

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.core.errors import AppError, Forbidden, IdempotencyConflict
from app.modules.qa import task_actions as actions
from app.modules.qa import task_agent as agent
from app.modules.qa import task_service as service
from tests.test_qa_goal_agent import catalog, evidence, goals, task  # noqa: F401
from tests.test_qa_read_tasks import persisted  # noqa: F401
from tests.test_qa_task_actions import fixture as action_fixture


def suggestion_task(*, read_only=False):
    return task(context={"actionSuggestions": "confirm-required", "readOnlyConstraint": read_only})


@pytest.mark.parametrize("read_only", [False, True])
def test_suggestion_prompt_obeys_explicit_read_only_without_global_execution_permission(read_only):
    messages = agent.prompt(suggestion_task(read_only=read_only), [])
    payload = json.loads(messages[1]["content"])
    assert payload["actionSuggestions"]
    assert "propose_action" in payload["availableDecisions"]
    assert payload["catalog"]["actions"] and payload["readOnlyConstraint"] is read_only
    assert "allowActions" not in payload and "执行授权" in messages[0]["content"]


def test_legacy_default_remains_read_only_but_new_marker_allows_grounded_suggestion():
    proposal = {
        "kind": "propose_action",
        "actionType": "A1",
        "objKind": "O1",
        "objId": "target-1",
        "expectedTypeVersion": "v1",
        "params": {},
        "evidenceStepIds": ["r1s002"],
    }
    observed = evidence(objectType="O1", primaryKey="id", rows=[{"id": "target-1"}])
    with pytest.raises(AppError):
        agent.validate(proposal, task(), [observed])
    assert agent.validate(proposal, suggestion_task(), [observed]) == proposal
    assert agent.validate(proposal, suggestion_task(read_only=True), [observed]) == proposal
    with pytest.raises(AppError, match="真实主键"):
        agent.validate(proposal, suggestion_task(), [evidence(objectType="O1", rows=[])])


async def test_prepare_suggestion_needs_no_execute_rbac_and_never_stages(monkeypatch):
    user, row, step, original = action_fixture()
    user.func["action-center"] = "view"
    row.context = {"actionSuggestions": "confirm-required", "allowActions": False}
    args = {
        "kind": "propose_action",
        **original["input"],
        "reason": "真实读取依据",
        "evidenceStepIds": ["observed"],
    }
    monkeypatch.setattr(actions, "_catalog_action", AsyncMock(return_value=({"id": "enable"}, {})))
    monkeypatch.setattr(actions, "_unsettled", AsyncMock())
    monkeypatch.setattr(actions, "_verification", AsyncMock(return_value=original["verification"]))
    stage = AsyncMock(side_effect=AssertionError("a suggestion must never stage"))
    monkeypatch.setattr("app.modules.automation.runner.action_service", stage)
    proposal = await actions.prepare_action(SimpleNamespace(), user, row, step, args)
    assert proposal["operationKey"] and "runId" not in proposal
    stage.assert_not_awaited()
    with pytest.raises(Forbidden):
        actions._enabled(row, user, execution=True)
    row.context["readOnlyConstraint"] = True
    assert (await actions.prepare_action(SimpleNamespace(), user, row, step, args))["executionBlockedReason"]
    user.func["action-center"] = "manage"
    with pytest.raises(AppError):
        actions._enabled(row, user, execution=True)


@pytest.mark.parametrize(
    "policy,reason",
    [
        ({"mode": "suggest", "callers": ["AI", "人"]}, "只给建议"),
        ({"mode": "confirm", "callers": ["人"]}, "AI"),
        ({"mode": "confirm", "callers": ["AI"]}, "人"),
    ],
)
async def test_visible_suggestions_explain_execution_policy_block_without_staging(
    monkeypatch, policy, reason
):
    user, row, _, proposal = action_fixture()
    row.context = {"actionSuggestions": "confirm-required"}
    action = {
        "id": "enable",
        "object": "Device",
        "version": "v1",
        "policy": policy,
        "params": [{"api": "enabled", "type": "布尔", "required": True}],
    }
    monkeypatch.setattr(agent, "contract", AsyncMock(return_value={"actions": [action]}))
    visible, _ = await actions._catalog_action(None, user, proposal["input"], execution=False)
    assert reason in actions.execution_blocked_reason(row, user, visible)


@pytest.mark.parametrize("read_only", [False, True])
def test_only_new_suggestion_mode_is_admitted_by_read_only_worker(read_only):
    row = suggestion_task(read_only=read_only)
    row.task_type = "goal-agent-v1"
    for operation in ("plan", "read_objects", "inspect_relation", "propose_action"):
        assert service.read_only_claimable(row, SimpleNamespace(kind="step", operation=operation))
    for operation in ("execute_action", "query_action", "verify_goal"):
        assert not service.read_only_claimable(row, SimpleNamespace(kind="step", operation=operation))
    row.context["activeActionStep"] = "original-execute"
    assert not service.read_only_claimable(row, SimpleNamespace(kind="step", operation="plan"))
    row.context = {"allowActions": True}
    assert not service.read_only_claimable(row, SimpleNamespace(kind="step", operation="plan"))


@pytest.mark.parametrize("with_evidence", [False, True])
def test_suggestion_only_report_requires_read_proof_and_preserves_suggestion_fact(with_evidence):
    row = suggestion_task(read_only=True)
    row.state = "running"
    source = evidence(objectType="O1", primaryKey="id", rows=[{"id": "target-1"}])
    if not with_evidence:
        source.result.pop("sourceRead")
    proposal = evidence(
        "proposal",
        "propose_action",
        proposal={
            "executionBlockedReason": "当前只读",
            "evidenceStepIds": [source.kind],
            "input": {"actionType": "A1"},
        },
    )
    context = dict(row.context)
    if not with_evidence:
        with pytest.raises(AppError, match="来源读取证明"):
            service.complete_suggestion_report(row, context, [source, proposal], proposal)
        assert row.state != "completed"
    else:
        service.complete_suggestion_report(row, context, [source, proposal], proposal)
        assert row.state == "completed" and context["conclusion"]["status"] == "report_ready"
        assert context["suggestedActionStep"] == proposal.kind and not context.get("activeProposalStep")
        assert context["conclusion"]["facts"][-1]["result"] == proposal.result


async def test_new_suggestion_mode_cannot_execute_without_current_exact_authorization(monkeypatch):
    user, row, step, proposal = action_fixture()
    row.context = {
        "actionSuggestions": "confirm-required",
        "allowActions": False,
        "activeActionStep": step.kind,
    }
    monkeypatch.setattr(actions, "_lifecycle_lock", AsyncMock())
    monkeypatch.setattr(service, "current_contract", AsyncMock())
    monkeypatch.setattr("app.common.ontology.require_workers_enabled", AsyncMock())
    session = SimpleNamespace(refresh=AsyncMock())
    await actions._authorized(session, user, row, step, proposal)
    step.params = {}
    with pytest.raises(AppError, match="确认已失效"):
        await actions._authorized(session, user, row, step, proposal)


async def create_suggestion(goals, *, read_only=False, key=None):  # noqa: F811
    async with service.sessions(1) as session:
        row, _ = await service.create(
            session,
            goals.store.user,
            "核查并提出合适建议",
            None,
            key or uuid4().hex,
            task_type="goal-agent-v1",
            suggestion_mode="confirm-required",
            read_only_constraint=read_only,
        )
        return row.code


async def pending_proposal(goals):  # noqa: F811
    code = await create_suggestion(goals)
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code, lock=True)
        (await service.steps(session, row.id))[0].state = "completed"
        step = await service.add_agent_step(session, row, "propose_action")
        step.state = "completed"
        proposal = {
            "proposalId": "PA-test",
            "digest": "digest-original",
            "goalRevision": 1,
            "input": {"actionType": "A1", "expectedTypeVersion": "v1"},
        }
        step.result = {"proposal": proposal}
        row.context = {**row.context, "activeProposalStep": step.kind}
        row.state = "waiting_confirmation"
    return code, proposal


async def test_pg_new_suggestion_context_and_old_creation_idempotency_are_independent(goals):  # noqa: F811
    key = uuid4().hex
    code = await create_suggestion(goals, key=key)
    assert await create_suggestion(goals, key=key) == code
    with pytest.raises(IdempotencyConflict):
        await create_suggestion(goals, key=key, read_only=True)
    legacy = await goals.create()
    async with service.sessions(1) as session:
        new = await service.own(session, goals.store.user, code)
        old = await service.own(session, goals.store.user, legacy)
        assert not new.context["allowActions"] and service.action_suggestions_allowed(new)
        assert not service.action_suggestions_allowed(old)
        assert "actionSuggestions" not in old.request_payload
        public = await service.public(session, goals.store.user, new)
        assert public["actionSuggestions"] and not public["allowActions"]


async def test_pg_specific_confirmation_requires_execute_rbac_and_read_only_worker_never_executes(goals):  # noqa: F811
    code, proposal = await pending_proposal(goals)
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code, lock=True)
        with pytest.raises(Forbidden):
            await service.confirm_action(
                session, goals.store.user, row, row.lock_version, "PA-test", "digest-original"
            )
        manager = replace(goals.store.user, func={**goals.store.user.func, "action-center": "manage"})
        await service.confirm_action(session, manager, row, row.lock_version, "PA-test", "digest-original")
        execution = (await service.steps(session, row.id))[-1]
        assert execution.operation == "execute_action" and execution.result["proposal"] == proposal
        assert execution.params["authorization"]["confirmedBy"] == manager.id
        assert not row.context["allowActions"] and not execution.result.get("runId")
    assert await service.claim(code, 1, read_only=True) is None


async def test_pg_read_only_can_present_a_new_suggestion_but_cannot_confirm_it(goals):  # noqa: F811
    code, _proposal = await pending_proposal(goals)
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code, lock=True)
        row.context = {**row.context, "readOnlyConstraint": True}
        assert service.action_suggestions_allowed(row) and not service.action_execution_allowed(row)
        manager = replace(goals.store.user, func={**goals.store.user.func, "action-center": "manage"})
        with pytest.raises(AppError):
            await service.confirm_action(
                session, manager, row, row.lock_version, "PA-test", "digest-original"
            )
        assert row.state == "waiting_confirmation" and not row.context.get("activeActionStep")


@pytest.mark.parametrize(
    "policy",
    [
        {"mode": "suggest", "callers": ["AI", "人"]},
        {"mode": "confirm", "callers": ["人"]},
        {"mode": "confirm", "callers": ["AI"]},
    ],
)
async def test_pg_concrete_confirmation_rechecks_execution_policy_before_queuing(goals, policy):  # noqa: F811
    code, _ = await pending_proposal(goals)
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code, lock=True)
        row.contract = {**row.contract, "actions": [{"id": "A1", "version": "v1", "policy": policy}]}
        manager = replace(goals.store.user, func={**goals.store.user.func, "action-center": "manage"})
        with pytest.raises(AppError):
            await service.confirm_action(
                session, manager, row, row.lock_version, "PA-test", "digest-original"
            )
        assert row.state == "waiting_confirmation" and not row.context.get("activeActionStep")


@pytest.mark.parametrize("confirmed", [False, True])
async def test_pg_read_only_message_withdraws_unsent_confirmation_and_keeps_goal_budget(goals, confirmed):  # noqa: F811
    code, _ = await pending_proposal(goals)
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code, lock=True)
        if confirmed:
            manager = replace(goals.store.user, func={**goals.store.user.func, "action-center": "manage"})
            await service.confirm_action(
                session, manager, row, row.lock_version, "PA-test", "digest-original"
            )
        row.reads_used = 3
        goal = row.goal
        await service.message(
            session,
            goals.store.user,
            row,
            row.lock_version,
            "only-read",
            "先别改，只告诉结果",
            read_only_constraint=True,
        )
        assert row.goal == goal and row.goal_revision == 1 and row.reads_used == 3
        assert not service.action_execution_allowed(row) and not row.context.get("activeProposalStep")
        assert not row.context.get("activeActionStep")
        with pytest.raises(AppError):
            await service.confirm_action(
                session, goals.store.user, row, row.lock_version, "PA-test", "digest-original"
            )
        with pytest.raises(AppError):
            await service.message(
                session,
                goals.store.user,
                row,
                row.lock_version,
                "relax",
                "可以改",
                read_only_constraint=False,
            )
    work = await service.claim(code, 1, read_only=True)
    assert work["operation"] == "plan"


async def test_pg_read_only_message_preserves_original_run_and_pauses_new_dispatch(goals):  # noqa: F811
    code, proposal = await pending_proposal(goals)
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code, lock=True)
        step = await service.add_agent_step(session, row, "execute_action")
        step.result = {"proposal": proposal, "runId": "ACT-original", "outcome": "unknown"}
        row.context = {**row.context, "activeActionStep": step.kind}
        row.state = "unknown"
        await service.message(
            session,
            goals.store.user,
            row,
            row.lock_version,
            "stop",
            "只读不要重发",
            read_only_constraint=True,
        )
        assert row.state == "paused" and row.context["activeActionStep"] == step.kind
        assert step.result["runId"] == "ACT-original" and step.result["outcome"] == "unknown"
    assert await service.claim(code, 1, read_only=True) is None


async def test_pg_explicit_revision_alone_can_relax_read_only_and_keeps_old_proposal(goals):  # noqa: F811
    code, proposal = await pending_proposal(goals)
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code, lock=True)
        await service.message(
            session, goals.store.user, row, row.lock_version, "read", "先只读", read_only_constraint=True
        )
        await service.revise(
            session,
            goals.store.user,
            row,
            row.lock_version,
            "revision",
            "核查后提出建议",
            suggestion_mode="confirm-required",
            read_only_constraint=False,
        )
        assert row.goal_revision == 2 and service.action_suggestions_allowed(row)
        assert not row.context.get("activeProposalStep")
        assert any(
            (step.result or {}).get("proposal") == proposal for step in await service.steps(session, row.id)
        )


async def test_pg_clarification_uses_real_catalog_names_with_identifier_fallback(goals):  # noqa: F811
    code = await create_suggestion(goals)
    work = await service.claim(code, 1)
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code, lock=True)
        row.contract = {
            **catalog(row.contract["fingerprint"]),
            "relations": [{"id": "R1", "name": "平台关联装备"}],
        }
    await service.finish(
        code, 1, work, result={"kind": "clarify", "question": "请选择关系", "options": ["R1", "O1", "A1"]}
    )
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code)
        assert row.context["question"]["options"] == [
            {"id": "R1", "label": "平台关联装备"},
            {"id": "O1", "label": "Source"},
            {"id": "A1", "label": "A1"},
        ]
