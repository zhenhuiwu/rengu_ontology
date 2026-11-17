"""Unified routing uses the existing persistent QA/task contracts, with no external effects."""

import json
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import func, select

from app.core import clock
from app.core.errors import AppError
from app.modules.admin import model_settings
from app.modules.admin.models import SysUser, UserStatus
from app.modules.dynamic.models import ActionRun
from app.modules.qa import chain, federated_catalog, query_context, task_agent
from app.modules.qa import task_service as tasks
from app.modules.qa import workbench_service as service
from app.modules.qa.models import QaSession, QaTurn, TurnKind, TurnStatus
from app.modules.qa.task_models import QaTask
from app.modules.qa.workbench_router import DispatchIn
from tests.function_access_support import grant_fixture_roles

pytest_plugins = ("tests.test_qa_read_tasks",)

URL = "/api/qa/v1/workbench"
AUTH = {"X-Demo-As": "U010001", "X-Ontology-Id": "1"}


@pytest.fixture
async def workbench(users, client, monkeypatch):
    users.add(SysUser(code="WB-OTHER", name="Synthetic other owner", status=UserStatus.active))
    await users.flush()
    await grant_fixture_roles(users, {"U010001": "R-01", "WB-OTHER": "R-01"})
    decisions = []

    async def route(session, user, conversation, message, nonce, active, expected):
        decision = decisions.pop(0)
        pending = next(
            (
                {"id": turn.code, "message": turn.question}
                for turn in conversation.turns
                if turn.code == decision.get("source_turn_id")
            ),
            None,
        )
        return service.Decision(**decision), 1, expected, pending

    monkeypatch.setattr(service, "classify", route)
    monkeypatch.setattr(
        task_agent,
        "contract",
        AsyncMock(return_value={"fingerprint": "synthetic", "objects": [], "relations": [], "actions": []}),
    )
    return SimpleNamespace(client=client, decisions=decisions, session=users)


async def submit(store, message, nonce, **fields):
    return await store.client.post(
        URL + "/dispatch", headers=AUTH, json={"message": message, "clientMessageId": nonce, **fields}
    )


async def test_delete_conversation_hides_linked_task_without_changing_execution_state(workbench):
    workbench.decisions.append({"kind": "start_task"})
    response = await submit(workbench, "核对设备字典关联", "delete-session-test")
    assert response.status_code == 200, response.text
    result = response.json()
    sid, tid = result["sessionId"], result["task"]["id"]
    original = await workbench.session.scalar(select(QaTask).where(QaTask.code == tid))
    original_state = original.state
    denied = await workbench.client.delete(
        f"/api/qa/v1/sessions/{sid}", headers={**AUTH, "X-Demo-As": "WB-OTHER"}
    )
    assert denied.status_code == 404
    preview = await workbench.client.delete(f"/api/qa/v1/sessions/{sid}?ver=historical", headers=AUTH)
    assert preview.status_code == 403
    deleted = await workbench.client.delete(f"/api/qa/v1/sessions/{sid}", headers=AUTH)
    assert deleted.status_code == 204, deleted.text
    history = (await workbench.client.get(URL + "/history", headers=AUTH)).json()
    assert all(item["id"] not in (sid, tid) for item in history["items"])
    await workbench.session.refresh(original)
    assert original.state == original_state and original.context["historyHidden"] is True
    assert (await workbench.client.get(URL + f"/sessions/{sid}", headers=AUTH)).status_code == 404


async def test_legacy_task_history_can_be_removed_by_its_owner(workbench):
    workbench.decisions.append({"kind": "start_task"})
    result = (await submit(workbench, "核对设备数据", "delete-legacy-test")).json()
    original = await workbench.session.scalar(select(QaTask).where(QaTask.code == result["task"]["id"]))
    original.context = {key: value for key, value in original.context.items() if key != "conversationId"}
    await workbench.session.flush()
    tid = original.code
    history = (await workbench.client.get(URL + "/history", headers=AUTH)).json()
    assert any(item["id"] == tid and item["kind"] == "tasklegacy" for item in history["items"])
    path = URL + f"/history/tasks/{tid}"
    assert (await workbench.client.delete(path, headers={**AUTH, "X-Demo-As": "WB-OTHER"})).status_code == 404
    assert (await workbench.client.delete(path, headers=AUTH)).status_code == 204
    assert (await workbench.client.delete(path, headers=AUTH)).status_code == 204
    history = (await workbench.client.get(URL + "/history", headers=AUTH)).json()
    assert all(item["id"] != tid for item in history["items"])
    await workbench.session.refresh(original)
    assert original.state == result["task"]["state"]


async def test_first_dispatch_clarification_and_nonce_recovery_are_atomic(workbench):
    workbench.decisions.append({"kind": "clarify", "question": "需要回答还是持续核查？"})
    first = await submit(workbench, "帮我处理一下", "clarify-1")
    assert first.status_code == 200, first.text
    original = first.json()
    assert original["route"] == "clarify" and original["turn"]["question"] == "帮我处理一下"
    assert original["turn"]["kind"] == "system"
    replay = await submit(workbench, "帮我处理一下", "clarify-1")
    assert replay.status_code == 200 and replay.json()["replayed"]
    assert replay.json()["head"] == original["head"]
    conflict = await submit(workbench, "不同内容", "clarify-1")
    assert conflict.status_code == 409
    recovered = await workbench.client.get(URL + "/requests/clarify-1", headers=AUTH)
    assert recovered.json()["accepted"] and recovered.json()["sessionId"] == original["sessionId"]
    missing = await workbench.client.get(URL + "/requests/not-sent", headers=AUTH)
    assert missing.json() == {"state": "notaccepted", "accepted": False, "clientMessageId": "not-sent"}
    history = await workbench.client.get(URL + "/history", headers=AUTH)
    assert history.status_code == 200 and history.json()["total"] == 1
    assert await workbench.session.scalar(select(func.count()).select_from(QaSession)) == 1
    assert await workbench.session.scalar(select(func.count()).select_from(QaTurn)) == 1


async def test_task_creation_discovers_relation_and_links_same_conversation(workbench):
    workbench.decisions.append(
        {"kind": "start_task", "read_only_constraint": True, "evidence_quote": "先别改"}
    )
    result = await submit(workbench, "检查平台和装备关联，先别改", "task-1")
    assert result.status_code == 200, result.text
    output = result.json()
    assert output["route"] == "task" and output["task"]["state"] == "queued"
    assert output["task"]["relationId"] is None and output["task"]["taskType"] == "goal-agent-v1"
    assert output["task"]["readOnlyConstraint"] and output["task"]["actionSuggestions"]
    assert output["task"]["budget"]["modelUsed"] == 1
    assert output["turn"]["taskReference"] == output["task"]["id"]
    detail = await workbench.client.get(URL + "/sessions/" + output["sessionId"], headers=AUTH)
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["acceptedMessageIds"] == ["task-1"]
    assert body["activeTask"]["id"] == output["task"]["id"]
    assert (
        next(turn for turn in body["turns"] if turn["id"] == output["head"])["taskReference"]
        == output["task"]["id"]
    )
    assert len(body["linkedTasks"]) == 1
    assert (await workbench.client.get(URL + "/history", headers=AUTH)).json()["total"] == 1
    again = await submit(workbench, "检查平台和装备关联，先别改", "task-1")
    assert again.json()["task"]["id"] == output["task"]["id"]
    assert await workbench.session.scalar(select(func.count()).select_from(QaTask)) == 1


async def test_constraint_before_task_survives_clarification_and_later_specific_goal(workbench):
    workbench.decisions.append(
        {
            "kind": "clarify",
            "question": "你希望我检查哪些内容？",
            "read_only_constraint": True,
            "evidence_quote": "先别修改",
        }
    )
    first = (await submit(workbench, "先别修改", "constraint-1")).json()
    stored = await workbench.session.scalar(select(QaTurn).where(QaTurn.code == first["head"]))
    assert stored.sem_plan["workbench"]["readOnlyConstraint"]
    workbench.decisions.append({"kind": "start_task", "source_turn_id": first["head"]})
    second = await submit(
        workbench,
        "检查平台与装备的关联完整性",
        "constraint-2",
        sessionId=first["sessionId"],
        expectedHead=first["head"],
    )
    assert second.status_code == 200, second.text
    assert second.json()["task"]["readOnlyConstraint"]
    task = await workbench.session.scalar(select(QaTask).where(QaTask.code == second.json()["task"]["id"]))
    assert task.context["readOnlySource"] == {"messageId": "constraint-1", "quote": "先别修改"}


@pytest.mark.parametrize("readonly", [True, False])
async def test_object_advice_task_is_suggestion_only_until_specific_confirmation(workbench, readonly):
    previous_runs = await workbench.session.scalar(select(func.count()).select_from(ActionRun))
    message = "读取目标对象状态，建议怎样调整并说明影响；" + (
        "只给方案先别修改" if readonly else "等我确认再改"
    )
    workbench.decisions.append(
        {
            "kind": "start_task",
            "read_only_constraint": True if readonly else None,
            "evidence_quote": "只给方案先别修改" if readonly else None,
        }
    )
    result = await submit(workbench, message, "advice-1")
    assert result.status_code == 200, result.text
    task = result.json()["task"]
    assert task["goal"] == message and task["actionSuggestions"]
    assert task["readOnlyConstraint"] is readonly and task["pendingAction"] is None
    assert task["state"] == "queued"
    assert await workbench.session.scalar(select(func.count()).select_from(ActionRun)) == previous_runs


async def test_goal_refinement_and_explicit_repeat_preserve_original_context(workbench):
    workbench.decisions.append({"kind": "start_task", "read_only_constraint": True, "evidence_quote": "只读"})
    first = (await submit(workbench, "只读检查平台与装备关系完整性", "refine-1")).json()
    workbench.decisions.append(
        {"kind": "revise", "revision_kind": "refine", "evidence_quote": "只检查一号平台"}
    )
    revised = await submit(
        workbench,
        "改为只检查一号平台",
        "refine-2",
        sessionId=first["sessionId"],
        expectedHead=first["head"],
        taskId=first["task"]["id"],
        expectedTaskVersion=first["task"]["version"],
    )
    assert revised.status_code == 200, revised.text
    current = revised.json()
    assert "只读检查平台与装备关系完整性" in current["task"]["goal"]
    assert "改为只检查一号平台" in current["task"]["goal"]
    assert current["task"]["goalRevision"] == 2 and current["task"]["readOnlyConstraint"]
    completed = await workbench.session.scalar(select(QaTask).where(QaTask.code == current["task"]["id"]))
    completed.state = "completed"
    await workbench.session.flush()
    workbench.decisions.append({"kind": "start_task", "use_active_goal": True, "evidence_quote": "再查一次"})
    repeat = await submit(
        workbench, "再查一次", "refine-3", sessionId=first["sessionId"], expectedHead=current["head"]
    )
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()["task"]["id"] != current["task"]["id"]
    assert current["task"]["goal"] in repeat.json()["task"]["goal"]
    assert repeat.json()["task"]["readOnlyConstraint"]


async def test_deleted_conversation_hides_original_task_and_preserves_explicit_relink(workbench):
    workbench.decisions.append({"kind": "start_task"})
    first = (await submit(workbench, "核查平台装备关系", "orphan-1")).json()
    removed = await workbench.client.delete("/api/qa/v1/sessions/" + first["sessionId"], headers=AUTH)
    assert removed.status_code == 204
    history = await workbench.client.get(URL + "/history", headers=AUTH)
    assert history.status_code == 200, history.text
    assert history.json()["items"] == []
    original = await workbench.session.scalar(select(QaTask).where(QaTask.code == first["task"]["id"]))
    assert original.context["conversationId"] == first["sessionId"]
    exposed = await workbench.client.get("/api/qa/v1/tasks/" + original.code, headers=AUTH)
    assert exposed.status_code == 200 and exposed.json()["conversationId"] is None
    workbench.decisions.append({"kind": "answer", "answer_from_task": True})
    relinked = await submit(
        workbench,
        "原结果呢？",
        "orphan-2",
        taskId=first["task"]["id"],
        expectedTaskVersion=exposed.json()["version"],
    )
    assert relinked.status_code == 200, relinked.text
    assert relinked.json()["task"]["id"] == first["task"]["id"]
    assert relinked.json()["task"]["budget"] == first["task"]["budget"]
    assert await workbench.session.scalar(select(func.count()).select_from(QaTask)) == 1


@pytest.mark.parametrize("kind", ["followup", "revise"])
async def test_independent_read_only_task_does_not_restrict_older_task(workbench, kind):
    workbench.decisions.append({"kind": "start_task"})
    first = (await submit(workbench, "检查平台装备关联", "older-1")).json()
    workbench.decisions.append({"kind": "start_task", "read_only_constraint": True, "evidence_quote": "只读"})
    second = (
        await submit(
            workbench, "只读核查另一事项", "older-2", sessionId=first["sessionId"], expectedHead=first["head"]
        )
    ).json()
    older = await workbench.session.scalar(select(QaTask).where(QaTask.code == first["task"]["id"]))
    assert (
        older.context["readOnlyConstraint"] is False
    )  # A separate matter does not rewrite older constraints.
    original_goal, original_reads = older.goal, older.reads_used
    decision = {"kind": kind}
    if kind == "revise":
        decision.update(revision_kind="refine", evidence_quote="只检查一号平台")
    workbench.decisions.append(decision)
    result = await submit(
        workbench,
        "改为只检查一号平台" if kind == "revise" else "解释目前进展",
        "older-3",
        sessionId=first["sessionId"],
        expectedHead=second["head"],
        taskId=older.code,
        expectedTaskVersion=older.lock_version,
    )
    assert result.status_code == 200, result.text
    assert result.json()["task"]["readOnlyConstraint"] is False
    assert result.json()["task"]["budget"]["used"] == original_reads
    assert original_goal in result.json()["task"]["goal"]


async def test_linked_task_activity_keeps_conversation_at_top(workbench):
    workbench.decisions.extend([{"kind": "start_task"}, {"kind": "clarify", "question": "请明确"}])
    task = (await submit(workbench, "持续检查", "activity-1")).json()
    await submit(workbench, "另一事项", "activity-2")
    row = await workbench.session.scalar(select(QaTask).where(QaTask.code == task["task"]["id"]))
    row.updated_at = clock.now() + timedelta(days=1)
    row.state = "running"
    await workbench.session.flush()
    result = await workbench.client.get(URL + "/history", headers=AUTH)
    assert result.status_code == 200, result.text
    assert result.json()["items"][0]["id"] == task["sessionId"]
    assert result.json()["items"][0]["state"] == "running"


async def test_new_matter_does_not_require_unlocking_read_only_conversation(workbench):
    workbench.decisions.append({"kind": "start_task", "read_only_constraint": True, "evidence_quote": "只读"})
    first = (await submit(workbench, "只读检查设备", "scope-1")).json()
    workbench.decisions.append({"kind": "start_task"})
    second = await submit(
        workbench,
        "另一事项：准备设备维护方案，等我确认",
        "scope-2",
        sessionId=first["sessionId"],
        expectedHead=first["head"],
    )
    assert second.status_code == 200, second.text
    assert second.json()["task"]["readOnlyConstraint"] is False
    original = await workbench.client.get("/api/qa/v1/tasks/" + first["task"]["id"], headers=AUTH)
    assert original.json()["readOnlyConstraint"] is True
    detail = await workbench.client.get(URL + "/sessions/" + first["sessionId"], headers=AUTH)
    assert detail.json()["conversationReadOnly"] is False
    assert detail.json()["operationBlockedReason"] is None
    assert await workbench.session.scalar(select(func.count()).select_from(ActionRun)) == 0


async def test_natural_request_to_handle_same_matter_creates_revision_not_execution(workbench):
    workbench.decisions.append({"kind": "start_task", "read_only_constraint": True, "evidence_quote": "只读"})
    first = (await submit(workbench, "只读检查设备", "handle-1")).json()
    workbench.decisions.append(
        {
            "kind": "revise",
            "revision_kind": "refine",
            "read_only_constraint": False,
            "evidence_quote": "现在处理，确认后执行",
        }
    )
    result = await submit(
        workbench,
        "现在处理，确认后执行",
        "handle-2",
        sessionId=first["sessionId"],
        expectedHead=first["head"],
        expectedTaskVersion=first["task"]["version"],
    )
    assert result.status_code == 200, result.text
    assert result.json()["task"]["id"] == first["task"]["id"]
    assert result.json()["task"]["readOnlyConstraint"] is False
    assert result.json()["task"]["goalRevision"] == 2
    assert result.json()["task"]["pendingAction"] is None
    assert await workbench.session.scalar(select(func.count()).select_from(ActionRun)) == 0


async def test_supplement_question_id_is_bound_to_current_owned_question(workbench):
    workbench.decisions.append({"kind": "start_task"})
    first = (await submit(workbench, "检查平台装备关系", "question-1")).json()
    row = await workbench.session.scalar(select(QaTask).where(QaTask.code == first["task"]["id"]))
    row.state, row.question_id = "waiting_input", "current-question"
    row.context = {
        **row.context,
        "question": {"text": "核查哪种关联？", "options": [{"id": "L-one", "label": "所属装备"}]},
    }
    await workbench.session.flush()
    version = row.lock_version
    workbench.decisions.append({"kind": "supplement"})
    wrong = await submit(
        workbench,
        "所属装备",
        "question-2",
        sessionId=first["sessionId"],
        expectedHead=first["head"],
        expectedTaskVersion=version,
        questionId="old-question",
    )
    assert wrong.status_code == 409 and wrong.json()["code"] == "QA_TASK_QUESTION_CHANGED"
    workbench.decisions.append({"kind": "supplement"})
    right = await submit(
        workbench,
        "所属装备",
        "question-3",
        sessionId=first["sessionId"],
        expectedHead=first["head"],
        expectedTaskVersion=version,
        questionId="current-question",
    )
    assert right.status_code == 200, right.text
    assert right.json()["task"]["question"] is None and right.json()["task"]["goal"] == first["task"]["goal"]


async def test_answer_about_saved_result_can_tighten_execution_without_changing_goal(workbench):
    workbench.decisions.append({"kind": "start_task"})
    first = (await submit(workbench, "核查平台装备关系", "read-only-1")).json()
    workbench.decisions.append(
        {
            "kind": "answer",
            "answer_from_task": True,
            "read_only_constraint": True,
            "evidence_quote": "先别修改",
        }
    )
    result = await submit(
        workbench,
        "告诉我原结果，先别修改",
        "read-only-2",
        sessionId=first["sessionId"],
        expectedHead=first["head"],
        expectedTaskVersion=first["task"]["version"],
    )
    assert result.status_code == 200, result.text
    assert result.json()["task"]["readOnlyConstraint"]
    assert result.json()["task"]["goal"] == first["task"]["goal"]


@pytest.mark.parametrize("choice", ["平台所属装备", "L-actual-choice"])
async def test_bound_real_candidate_resumes_original_task_without_reinterpreting_click(
    workbench, monkeypatch, choice
):
    workbench.decisions.append({"kind": "start_task", "read_only_constraint": True})
    response = await submit(workbench, "只读检查平台装备关联", "bound-choice-start")
    assert response.status_code == 200, response.text
    first = response.json()
    row = await workbench.session.scalar(select(QaTask).where(QaTask.code == first["task"]["id"]))
    row.state, row.question_id = "waiting_input", "actual-question"
    row.context = {
        **row.context,
        "question": {
            "text": "核查哪条业务关系？",
            "options": [
                {"id": "L-actual-choice", "label": "平台所属装备"},
                {"id": "L-other-choice", "label": "平台搭载装备"},
            ],
        },
    }
    await workbench.session.flush()
    version, model_used, original_goal = row.lock_version, row.model_calls_used, row.goal
    classifier = AsyncMock(
        return_value=(service.Decision(kind="clarify", question="不应重新解释点击"), 1, version, None)
    )
    monkeypatch.setattr(service, "classify", classifier)
    result = await submit(
        workbench,
        choice,
        "bound-choice-reply",
        sessionId=first["sessionId"],
        expectedHead=first["head"],
        taskId=row.code,
        expectedTaskVersion=version,
        questionId="actual-question",
    )
    assert result.status_code == 200, result.text
    output = result.json()
    assert output["operation"] == "supplement" and output["route"] == "task"
    assert output["task"]["id"] == row.code and output["task"]["goal"] == original_goal
    assert output["task"]["question"] is None and output["task"]["state"] == "queued"
    assert output["task"]["readOnlyConstraint"] and output["task"]["budget"]["modelUsed"] == model_used
    classifier.assert_not_awaited()


@pytest.mark.parametrize("scenario", ["stale-question", "not-waiting", "unknown-option", "same-name"])
async def test_candidate_fast_path_never_borrows_stale_or_ambiguous_choices(workbench, monkeypatch, scenario):
    workbench.decisions.append({"kind": "start_task"})
    response = await submit(workbench, "核查关联", "choice-guard-start")
    assert response.status_code == 200, response.text
    first = response.json()
    row = await workbench.session.scalar(select(QaTask).where(QaTask.code == first["task"]["id"]))
    row.state, row.question_id = "waiting_input", "actual-question"
    options = [{"id": "L-1", "label": "真实关系"}]
    if scenario == "same-name":
        options.append({"id": "L-2", "label": "真实关系"})
    if scenario == "not-waiting":
        row.state = "queued"
    row.context = {**row.context, "question": {"text": "哪条关系？", "options": options}}
    await workbench.session.flush()
    classifier = AsyncMock(
        return_value=(service.Decision(kind="clarify", question="请明确真实关系"), 1, row.lock_version, None)
    )
    monkeypatch.setattr(service, "classify", classifier)
    result = await submit(
        workbench,
        "不存在的选项" if scenario == "unknown-option" else "真实关系",
        "choice-guard-reply",
        sessionId=first["sessionId"],
        expectedHead=first["head"],
        taskId=row.code,
        expectedTaskVersion=row.lock_version,
        questionId="old-question" if scenario == "stale-question" else "actual-question",
    )
    if scenario in ("stale-question", "not-waiting"):
        assert result.status_code == 409 and result.json()["code"] == "QA_TASK_QUESTION_CHANGED"
        classifier.assert_not_awaited()
    else:
        assert result.status_code == 200 and result.json()["route"] == "clarify"
        assert result.json()["task"] is None
        classifier.assert_awaited_once()


def test_saved_task_summary_uses_chinese_facts_and_keeps_source_warnings():
    text = service.summary_text(
        {
            "conclusion": {
                "summary": {"sourceRows": 59, "targetRows": 9, "orphans": 0},
                "warnings": [{"message": "CDC重连中，实时新鲜度未知"}],
            }
        }
    )
    assert "源对象记录数：59" in text and "目标对象记录数：9" in text and "无匹配目标的记录：0" in text
    assert "CDC重连中" in text and "没有重新读取业务数据" in text
    assert "sourceRows" not in text and "{" not in text
    assert service.summary_text({"evidenceUnavailable": "权限已变化"}) == "权限已变化"


async def test_head_conflict_and_other_owner_do_not_dispatch(workbench):
    workbench.decisions.append({"kind": "clarify", "question": "请明确"})
    first = (await submit(workbench, "原问题", "owner-1")).json()
    stale = await submit(workbench, "不能覆盖", "owner-2", sessionId=first["sessionId"], expectedHead=None)
    assert stale.status_code == 409 and not workbench.decisions
    denied = await workbench.client.get(
        URL + "/sessions/" + first["sessionId"], headers={"X-Demo-As": "WB-OTHER", "X-Ontology-Id": "1"}
    )
    assert denied.status_code == 404


async def test_single_answer_executes_existing_chain_once_without_second_post(workbench, monkeypatch):
    workbench.decisions.append({"kind": "answer"})

    @asynccontextmanager
    async def connection(oid):
        assert oid == 1
        yield None

    answer = AsyncMock(return_value=("answer", {"answer": {"card": "text", "text": "合成回答"}}, 0, 1, None))
    monkeypatch.setattr(chain, "open_qa_conn", connection)
    monkeypatch.setattr(chain, "answer", answer)
    monkeypatch.setattr("app.modules.qa.llm.get_llm", lambda *args: None)
    monkeypatch.setattr(query_context, "runtime_fingerprint", AsyncMock(return_value="runtime"))
    monkeypatch.setattr(
        federated_catalog, "build_catalog", AsyncMock(return_value={"fingerprint": "catalog"})
    )
    result = await submit(workbench, "本体是什么？", "answer-1")
    assert result.status_code == 200, result.text
    output = result.json()
    assert output["answerTurn"]["answer"]["text"] == "合成回答"
    replay = await submit(workbench, "本体是什么？", "answer-1")
    assert replay.json()["answerTurn"]["id"] == output["answerTurn"]["id"]
    answer.assert_awaited_once()


@pytest.mark.parametrize(
    "value",
    [
        {"kind": "confirm"},
        {"kind": "start_task", "sql": "SELECT 1"},
        {"kind": "resume", "evidenceQuote": "不存在"},
        {"kind": "followup", "readOnlyConstraint": False, "evidenceQuote": "继续查"},
        {"kind": "answer", "answerFromTask": True},
        {"kind": "clarify"},
        {"kind": "answer", "sourceTurnId": "invented"},
    ],
)
def test_untrusted_intent_cannot_execute_change_goal_or_invent_context(value):
    with pytest.raises(AppError):
        service.parse(json.dumps(value), "继续查", None, None)


def test_semantic_router_can_choose_different_valid_intents_without_keyword_branching():
    active = SimpleNamespace(task_type="goal-agent-v1")
    for kind in ("answer", "followup", "resume", "start_task"):
        decision = service.parse(
            json.dumps({"kind": kind, "evidenceQuote": "继续查"}), "继续查", None, active
        )
        assert decision.kind == kind
    with pytest.raises(AppError):
        service.parse(json.dumps({"kind": "revise", "readOnlyConstraint": False}), "换个目标", None, active)


def test_goal_change_cannot_masquerade_as_supplement_without_a_question():
    active = SimpleNamespace(task_type="goal-agent-v1", state="running")
    with pytest.raises(AppError, match="没有待补充问题"):
        service.parse('{"kind":"supplement"}', "现在处理", None, active)
    active.state = "waiting_input"
    assert service.parse('{"kind":"supplement"}', "补充内容", None, active).kind == "supplement"


@pytest.mark.parametrize("kind", ["answer", "start_task", "followup"])
def test_unused_boolean_defaults_never_lift_existing_read_only_constraint(kind):
    active = SimpleNamespace(task_type="goal-agent-v1")
    result = service.parse(
        json.dumps(
            {"kind": kind, "readOnlyConstraint": False, "answerFromTask": None, "useActiveGoal": None}
        ),
        "原问题",
        None,
        active,
    )
    assert result.read_only_constraint is None and not result.answer_from_task and not result.use_active_goal


@pytest.mark.parametrize(
    "state",
    [
        "queued",
        "running",
        "waiting_input",
        "blocked",
        "budget_exhausted",
        "paused",
        "failed",
        "cancelled",
        "unknown",
        "waiting_action",
        "waiting_confirmation",
    ],
)
def test_incomplete_original_goal_cannot_be_cloned_by_misclassified_supplement(state):
    with pytest.raises(AppError) as error:
        service.parse(
            json.dumps({"kind": "start_task", "useActiveGoal": True, "evidenceQuote": "再查一次"}),
            "再查一次",
            None,
            SimpleNamespace(task_type="goal-agent-v1", state=state),
        )
    assert error.value.code == "QA_DISPATCH_INVALID"


@pytest.mark.parametrize("text", ["\x00", "\ud800", "x" * 501, "Bearer " + "a" * 32])
def test_dispatch_dto_rejects_unsafe_or_unbounded_text(text):
    with pytest.raises(ValidationError):
        DispatchIn(message=text, clientMessageId="nonce")


def test_workbench_control_marker_does_not_erase_trusted_qa_continuation():
    conversation = SimpleNamespace(id=4, ontology_id=1, owner_id=2, scope=None, caliber=None, turns=[])
    release = SimpleNamespace(id=5, ver="v1", ontology_id=1)
    prior = SimpleNamespace(
        kind=TurnKind.answer,
        is_seed=False,
        status=TurnStatus.done,
        session_id=4,
        ontology_id=1,
        release_id=5,
        answered_ver="v1",
        sem_plan={"conversation": query_context.session_context(1, 2, None, None), "runtime": "r"},
    )
    control = SimpleNamespace(
        kind=TurnKind.system,
        is_seed=False,
        status=TurnStatus.done,
        session_id=4,
        ontology_id=1,
        sem_plan={"workbench": {"schemaVersion": 1, "clientMessageId": "nonce"}},
    )
    conversation.turns = [prior, control]
    assert list(query_context.history_turns(conversation, release, 1, 2, runtime="r")) == [prior]
    control.sem_plan = {"workbench": {"schemaVersion": 0, "clientMessageId": "nonce"}}
    assert not list(query_context.history_turns(conversation, release, 1, 2, runtime="r"))


@pytest.mark.parametrize("scenario", ["success", "expired", "network_failure"])
async def test_actual_routing_dispatch_budget_persists_and_expired_chat_does_not_reset_task(
    persisted, monkeypatch, scenario
):
    code, _ = await persisted.create()
    expired = scenario == "expired"
    if expired:
        async with tasks.sessions(1) as session:
            row = await tasks.own(session, persisted.user, code, lock=True)
            row.expires_at = tasks.now() - timedelta(seconds=1)
            row.model_calls_used = 12

    instances = []
    network_error = AppError("合成连接失败", code="QA_LLM_FAILED", status_code=502)

    class Model:
        def __init__(self, *args, before_dispatch):
            self.reserve = before_dispatch
            self._client = SimpleNamespace(close=AsyncMock())
            self.calls = 0
            instances.append(self)

        async def generate_json(self, messages):
            self.calls += 1
            await self.reserve()
            if scenario == "network_failure":
                raise network_error
            return json.dumps({"kind": "answer", "answerFromTask": True})

    monkeypatch.setattr(service, "DashScopeLLM", Model)
    monkeypatch.setattr(
        model_settings,
        "load_model_runtime",
        AsyncMock(
            return_value=SimpleNamespace(
                api_key=SecretStr("synthetic-only"),
                value=SimpleNamespace(
                    enabled=True, auth_mode="key", model="offline", base_url="http://127.0.0.1", timeout_sec=1
                ),
            )
        ),
    )
    async with tasks.sessions(1) as session:
        active = await tasks.own(session, persisted.user, code)
        call = service.classify(
            session,
            persisted.user,
            SimpleNamespace(turns=[]),
            "原结果是什么？",
            "route-1",
            active,
            active.lock_version,
        )
        if scenario == "network_failure":
            with pytest.raises(AppError) as caught:
                await call
            assert caught.value is network_error
        else:
            decision, calls, _version, _ = await call
            assert decision.answer_from_task and calls == 1
    assert instances[0].calls == 1
    instances[0]._client.close.assert_awaited_once()
    async with tasks.sessions(1) as session:
        row = await tasks.own(session, persisted.user, code)
        assert row.model_calls_used == (12 if expired else 1)
        assert row.expires_at < tasks.now() if expired else row.expires_at is None
