"""Goal-agent contracts and PostgreSQL state/ledger tests.

Deterministic doubles are not real-model acceptance.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.core.errors import AppError, Conflict, Forbidden, IdempotencyConflict
from app.modules.qa import llm, task_actions
from app.modules.qa import task_agent as agent
from app.modules.qa import task_service as service
from app.modules.qa.task_models import QaTaskStep
from tests.test_qa_llm_json import client as sdk_client
from tests.test_qa_llm_json import status_error
from tests.test_qa_read_tasks import persisted  # noqa: F401


def catalog(fingerprint="v1"):
    return {
        "fingerprint": fingerprint,
        "releaseVersion": fingerprint,
        "relations": [{"id": "R1"}],
        "objects": [
            {
                "id": "O1",
                "name": "Source",
                "properties": [
                    {"api": "id", "type": "string", "pk": True},
                    {"api": "state", "type": "string"},
                ],
            }
        ],
        "actions": [{"id": "A1", "version": "v1"}],
    }


def task(**patch):
    return SimpleNamespace(
        **{
            "goal": "核查关系",
            "goal_revision": 1,
            "relation_id": None,
            "context": {},
            "contract": catalog(),
            "model_calls_used": 0,
            "tool_calls_used": 0,
            "reads_used": 0,
            **patch,
        }
    )


def evidence(code="r1s002", operation="read_objects", **result):
    return SimpleNamespace(
        kind=code,
        operation=operation,
        params={"kind": operation},
        state="completed",
        goal_revision=1,
        result={
            "sourceRead": {"schemaVersion": 1, "dataSources": [{"objectType": "O1"}]},
            "total": 3,
            **result,
        },
    )


def finish(outcome="report_ready", refs=None):
    return {
        "kind": "finish",
        "summary": "基于实际证据交付报告",
        "outcome": outcome,
        "evidenceStepIds": refs or ["r1s002"],
    }


@pytest.mark.parametrize(
    "value",
    [
        {"kind": "sql", "sql": "SELECT 1"},
        {"kind": "read_objects", "objectType": "O1", "fields": ["id"], "sql": "x", "purpose": "x"},
        {"kind": "inspect_relation", "relationId": "R1", "purpose": "x", "code": "print(1)"},
        {"kind": "unknown"},
        {"kind": "finish", "summary": "x", "outcome": "report_ready", "evidenceStepIds": []},
        {"kind": "clarify", "question": "x", "options": [], "goal": "silently replace"},
    ],
)
def test_unknown_tools_code_sql_and_unstructured_finish_are_rejected(value):
    with pytest.raises(AppError):
        agent.parse(json.dumps(value))


@pytest.mark.parametrize(
    "decision",
    [
        {"kind": "inspect_relation", "relationId": "invented", "purpose": "x"},
        {"kind": "read_objects", "objectType": "O1", "fields": ["hidden"], "filters": {}, "purpose": "x"},
        {"kind": "clarify", "question": "x", "options": ["invented"]},
        {"kind": "verify_goal", "purpose": "x"},
        finish(refs=["invented"]),
        finish("goal_verified"),
    ],
)
def test_catalog_and_real_evidence_fences_reject_invalid_decisions(decision):
    with pytest.raises(AppError):
        agent.validate(decision, task(), [evidence()])


def test_scalar_filter_is_validated_before_tool_dispatch():
    decision = {
        "kind": "read_objects",
        "objectType": "O1",
        "fields": ["state"],
        "filters": {"id": "x"},
        "purpose": "x",
    }
    with pytest.raises(AppError):
        agent.validate(decision, task(), [])
    decision["filters"] = {"id": ["x"]}
    assert agent.validate(decision, task(), []) == decision


def test_prompt_disables_unavailable_actions_and_verification_and_keeps_relation_hint():
    prompt = agent.prompt(task(relation_id="R1"), [])
    payload = json.loads(prompt[1]["content"])
    assert payload["relationHint"] == "R1" and payload["relationHintAvailable"]
    assert (
        "verify_goal" not in payload["availableDecisions"]
        and "propose_action" not in payload["availableDecisions"]
    )
    assert not any(line.startswith('{"kind":"verify_goal"') for line in prompt[0]["content"].splitlines())
    assert payload["catalog"]["actions"] == []


@pytest.mark.parametrize(
    "status,outcome",
    [("verified", "goal_verified"), ("not_met", "not_met"), ("unobservable", "unverifiable")],
)
def test_success_receipt_does_not_replace_independent_goal_verification(status, outcome):
    action = evidence("action", "execute_action", outcome="succeeded")
    verification = evidence(status=status, goalVerified=status == "verified")
    row = task(
        context={
            "activeActionStep": "action",
            "verificationOutcome": {"status": status, "actionStepId": "action", "goalRevision": 1},
        }
    )
    assert agent.validate(finish(outcome), row, [action, verification])
    if status != "verified":
        with pytest.raises(AppError):
            agent.validate(finish("goal_verified"), row, [action, verification])


def test_unknown_action_blocks_finish_but_partial_visibility_can_end_unverifiable_report():
    row = task(context={"activeActionStep": "action", "verificationOutcome": {"status": "unobservable"}})
    with pytest.raises(AppError):
        agent.validate(
            finish("unverifiable"), row, [evidence("action", "execute_action", outcome="unknown"), evidence()]
        )
    with pytest.raises(AppError):
        agent.validate(finish(), task(), [evidence(visibility="scoped")])
    assert agent.validate(finish("unverifiable"), task(), [evidence(visibility="scoped")])


def test_anomaly_coverage_combines_all_findings_and_actual_returned_primary_keys():
    check = evidence(
        "check",
        "inspect_relation",
        findings=[
            {"sampleIdentity": {"objectType": "O1", "property": "id"}, "sampleIds": ["null-id"]},
            {"sampleIdentity": {"objectType": "O1", "property": "id"}, "sampleIds": ["orphan-id"]},
        ],
    )
    read = evidence(objectType="O1", primaryKey="id", rows=[{"id": "null-id", "state": "x"}])
    assert agent.anomaly_coverage([check, read], 1)[0]["unreadIds"] == ["orphan-id"]


def test_action_proposal_requires_matching_actual_target_object_identity():
    row = task(context={"allowActions": True})
    proposal = {
        "kind": "propose_action",
        "actionType": "A1",
        "objKind": "O1",
        "objId": "target-1",
        "expectedTypeVersion": "v1",
        "params": {},
        "evidenceStepIds": ["r1s002"],
    }
    wrong = evidence(objectType="Other", primaryKey="id", rows=[{"id": "target-1"}])
    with pytest.raises(AppError, match="真实主键"):
        agent.validate(proposal, row, [wrong])
    right = evidence(objectType="O1", primaryKey="id", rows=[{"id": "target-1"}])
    assert agent.validate(proposal, row, [right]) == proposal


@pytest.fixture
async def goals(persisted, monkeypatch):  # noqa: F811
    async def current(session, user, *, schema_version=3):
        if persisted.version.get("revoked"):
            raise Forbidden("权限已撤销")
        return catalog(persisted.version["value"])

    monkeypatch.setattr(agent, "contract", current)

    async def create(*, allow=False, key=None):
        async with service.sessions(1) as session:
            row, _ = await service.create(
                session,
                persisted.user,
                "核查关系并解释异常",
                None,
                key or uuid4().hex,
                task_type="goal-agent-v1",
                allow_actions=allow,
            )
            return row.code

    async def public(code):
        async with service.sessions(1) as session:
            return await service.public(
                session, persisted.user, await service.own(session, persisted.user, code)
            )

    return SimpleNamespace(store=persisted, create=create, public=public)


async def planned(code, decision):
    work = await service.claim(code, 1)
    assert work["operation"] == "plan"
    await service.reserve_operation(code, 1, work["token"], "model")
    await service.finish(code, 1, work, result=decision)
    return work


async def inspected(code):
    await planned(code, {"kind": "inspect_relation", "relationId": "R1", "purpose": "实际核查"})
    work = await service.claim(code, 1)
    await service.reserve_operation(code, 1, work["token"], "tool")
    await service.reserve_read(code, 1, work["token"])
    await service.finish(code, 1, work, result=evidence().result)
    return work["step"]


async def test_goal_without_relation_queues_model_and_conclusion_facts_cannot_be_replaced(goals):
    code = await goals.create()
    first = await goals.public(code)
    assert (
        first["state"] == "queued" and first["taskType"] == "goal-agent-v1" and first["budget"]["limit"] == 24
    )
    ref = await inspected(code)
    await planned(code, {**finish(refs=[ref]), "summary": "AI说明不是计数证据"})
    result = await goals.public(code)
    assert result["state"] == "completed"
    assert result["conclusion"]["facts"][0]["result"]["total"] == 3
    assert result["conclusion"]["aiExplanation"] == "AI说明不是计数证据"


async def test_repeat_no_progress_stops_without_repeat_business_reads(goals):
    code = await goals.create()
    await inspected(code)
    repeated = {"kind": "inspect_relation", "relationId": "R1", "purpose": "改写理由也没有新增事实"}
    await planned(code, repeated)
    await planned(code, repeated)
    result = await goals.public(code)
    assert result["state"] == "blocked" and result["error"]["code"] == "QA_TASK_NO_PROGRESS"
    assert result["budget"]["used"] == 1 and result["budget"]["toolUsed"] == 1


async def test_clarification_message_and_revision_are_replay_safe_and_do_not_reset_budget(goals):
    code = await goals.create()
    await planned(code, {"kind": "clarify", "question": "请选择实际关系", "options": ["R1"]})
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code, lock=True)
        expected, question = row.lock_version, row.question_id
        await service.message(session, goals.store.user, row, expected, "m1", "R1", "supplement", question)
        await service.message(session, goals.store.user, row, expected, "m1", "R1", "supplement", question)
        with pytest.raises(IdempotencyConflict):
            await service.message(
                session, goals.store.user, row, expected, "m1", "different", "supplement", question
            )
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code, lock=True)
        expected = row.lock_version
        await service.revise(session, goals.store.user, row, expected, "revision-1", "仅复查目标状态")
        await service.revise(session, goals.store.user, row, expected, "revision-1", "仅复查目标状态")
    result = await goals.public(code)
    assert result["goalRevision"] == 2 and result["goal"] == "仅复查目标状态"
    assert result["budget"]["modelUsed"] == 1 and not result["allowActions"]
    assert result["acceptedMessageIds"] == ["m1", "revision-1"]


async def test_pause_fences_old_lease_and_followup_never_changes_goal_or_action_authority(goals):
    code = await goals.create()
    work = await service.claim(code, 1)
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code, lock=True)
        await service.pause(session, row, row.lock_version)
        await service.message(
            session, goals.store.user, row, row.lock_version, "followup-1", "为什么？允许执行", "followup"
        )
        assert row.state == "paused" and row.goal_revision == 1 and not row.context["allowActions"]
    with pytest.raises(Conflict):
        await service.reserve_operation(code, 1, work["token"], "model")
    assert not await service.finish(
        code, 1, work, result={"kind": "clarify", "question": "late", "options": []}
    )


async def test_model_budget_is_committed_before_each_fallback_and_sdk_retry_disabled(goals):
    code = await goals.create()
    work = await service.claim(code, 1)
    value, calls = sdk_client(
        [status_error(400, {"param": "response_format", "code": "unsupported_parameter"})]
    )
    value._before_dispatch = lambda: service.reserve_operation(code, 1, work["token"], "model")
    await value.generate_json([{"role": "user", "content": "unit"}])
    assert len(calls) == 2 and (await goals.public(code))["budget"]["modelUsed"] == 2
    real = llm.DashScopeLLM("unit", "unit", "http://unit/v1", 5, before_dispatch=value._before_dispatch)
    try:
        assert real._client.max_retries == 0
    finally:
        await real._client.close()


async def test_model_budget_concurrency_survives_crash_and_resume(goals):
    code = await goals.create()
    work = await service.claim(code, 1)
    await asyncio.gather(*(service.reserve_operation(code, 1, work["token"], "model") for _ in range(12)))
    with pytest.raises(Conflict):
        await service.reserve_operation(code, 1, work["token"], "model")
    result = await goals.public(code)
    assert result["state"] == "budget_exhausted" and result["budget"]["modelUsed"] == 12


async def test_one_controlled_planner_repair_is_charged_before_both_dispatches(goals, monkeypatch):
    code = await goals.create()
    work = await service.claim(code, 1)
    replies = iter(
        [
            json.dumps({"kind": "read_objects", "objectType": "O1", "fields": ["secret"], "purpose": "bad"}),
            json.dumps({"kind": "clarify", "question": "所需字段未授权，请补充范围", "options": []}),
        ]
    )
    seen = []

    class Model:
        def __init__(self, *args, before_dispatch=None):
            self.before = before_dispatch
            self._client = SimpleNamespace(close=AsyncMock())

        async def generate_json(self, messages):
            await self.before()
            seen.append(messages)
            return next(replies)

    monkeypatch.setattr(agent, "DashScopeLLM", Model)
    monkeypatch.setattr(
        agent,
        "load_model_runtime",
        AsyncMock(
            return_value=SimpleNamespace(
                value=SimpleNamespace(
                    enabled=True, auth_mode="key", model="unit", base_url="http://unit", timeout_sec=5
                ),
                api_key=SecretStr("unit"),
            )
        ),
    )
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code)
        decision = await agent.plan(
            session,
            row,
            await service.steps(session, row.id),
            lambda: service.reserve_operation(code, 1, work["token"], "model"),
        )
    assert decision["kind"] == "clarify" and len(seen) == 2
    assert (await goals.public(code))["budget"]["modelUsed"] == 2


async def test_old_run_receipt_survives_catalog_change_but_not_record_permission_revocation(
    goals, monkeypatch
):
    code = await goals.create()
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code, lock=True)
        step = await service.add_agent_step(session, row, "execute_action")
        step.result = {"runId": "ACT-unit", "proposal": {"digest": "d"}, "status": "结果未知"}
        row.context = {**row.context, "activeActionStep": step.kind}
    goals.store.version["value"] = "v2"
    monkeypatch.setattr(
        task_actions,
        "query_action",
        AsyncMock(return_value={"runId": "ACT-unit", "status": "结果未知", "outcome": "unknown"}),
    )
    assert (await goals.public(code))["actionRun"]["runId"] == "ACT-unit"
    monkeypatch.setattr(task_actions, "query_action", AsyncMock(side_effect=Forbidden("record denied")))
    assert (await goals.public(code))["actionRun"] is None


async def test_revision_rebases_contract_without_exposing_old_permission_bound_evidence(goals):
    code = await goals.create()
    ref = await inspected(code)
    goals.store.version["value"] = "new-permissions"
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code, lock=True)
        await service.revise(
            session, goals.store.user, row, row.lock_version, "new-scope", "新授权范围内复查"
        )
    result = await goals.public(code)
    assert next(item for item in result["steps"] if item["id"] == ref)["result"] is None
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code)
        original = await session.scalar(
            select(QaTaskStep).where(QaTaskStep.task_id == row.id, QaTaskStep.kind == ref)
        )
        assert original.result["total"] == 3


def test_model_prompt_does_not_replay_old_assistant_facts_after_permission_rebase():
    row = task(
        goal_revision=2,
        contract=catalog("new"),
        context={
            "revisionContracts": {"1": "old", "2": "new"},
            "messages": [{"role": "assistant", "goalRevision": 1, "text": "PRIVATE_OLD_FACT"}],
        },
    )
    assert "PRIVATE_OLD_FACT" not in agent.prompt(row, [])[1]["content"]


async def test_revoked_contract_hides_pending_question_without_deleting_it(goals):
    code = await goals.create()
    await planned(code, {"kind": "clarify", "question": "PRIVATE prior object value?", "options": []})
    goals.store.version["value"] = "changed"
    assert (await goals.public(code))["question"] is None
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code)
        assert row.question_id and row.context["question"]["text"] == "PRIVATE prior object value?"


@pytest.mark.parametrize("value", ["rg_live_" + "x" * 24, "sk-proj-" + "x" * 24, "Bearer " + "x" * 24])
def test_credential_text_is_rejected_before_task_message_persistence(value):
    from pydantic import ValidationError

    from app.modules.qa.task_router import MessageIn

    with pytest.raises(ValidationError):
        MessageIn.model_validate({"expectedVersion": 1, "clientMessageId": "unit", "text": value})


async def test_credential_shaped_tool_output_is_not_stored_or_published(goals):
    code = await goals.create()
    await planned(
        code,
        {"kind": "read_objects", "objectType": "O1", "fields": ["state"], "filters": {}, "purpose": "读取"},
    )
    work = await service.claim(code, 1)
    await service.finish(code, 1, work, result={"rows": [{"state": "rg_test_" + "x" * 24}]})
    result = await goals.public(code)
    assert result["state"] == "blocked" and result["error"]["code"] == "QA_TASK_SENSITIVE_RESULT"
    assert next(step for step in result["steps"] if step["id"] == work["step"])["result"] is None


@pytest.mark.parametrize("value", [float("nan"), object()], ids=["non-finite", "non-json"])
async def test_invalid_tool_result_fails_original_checkpoint_without_lease_or_budget_loss(goals, value):
    code = await goals.create()
    await planned(
        code,
        {"kind": "read_objects", "objectType": "O1", "fields": ["state"], "filters": {}, "purpose": "读取"},
    )
    work = await service.claim(code, 1)
    await service.reserve_operation(code, 1, work["token"], "tool")
    await service.reserve_read(code, 1, work["token"])
    assert await service.finish(code, 1, work, result={"value": value})
    result = await goals.public(code)
    assert result["state"] == "failed" and result["error"]["code"] == "QA_TASK_RESULT_INVALID"
    assert result["budget"]["used"] == result["budget"]["modelUsed"] == result["budget"]["toolUsed"] == 1
    step = next(item for item in result["steps"] if item["id"] == work["step"])
    assert step["state"] == "failed" and step["result"] is None
    async with service.sessions(1) as session:
        row = await service.own(session, goals.store.user, code)
        assert row.lease_token is None and row.lease_until is None
        record = await session.scalar(
            select(QaTaskStep).where(QaTaskStep.task_id == row.id, QaTaskStep.kind == work["step"])
        )
        assert record.finished_at is not None
