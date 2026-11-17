"""Session incarnation and saved task links cannot inherit a deleted conversation."""

import json
import re
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import dialect

from app.modules.qa import router, workbench_service
from app.modules.qa.models import QaSession
from app.modules.qa.repo import task_conversation_link
from app.modules.qa.schemas import SessionCreateIn
from app.modules.qa.task_models import QaTask


def test_reused_code_needs_a_saved_turn_in_the_actual_session_and_preserves_orphan_history():
    with sqlite3.connect(":memory:") as db:
        db.executescript("""
            CREATE TABLE qa_session (id INTEGER, code TEXT);
            CREATE TABLE qa_task (code TEXT, context TEXT);
            CREATE TABLE qa_turn (id INTEGER, session_id INTEGER, sem_plan TEXT);
            INSERT INTO qa_session VALUES (2, 'S0009');
        """)
        db.execute("INSERT INTO qa_task VALUES (?, ?)", ("old-task", json.dumps({"conversationId": "S0009"})))
        old_marker = json.dumps({"workbench": {"schemaVersion": 1, "taskId": "old-task"}})
        db.execute("INSERT INTO qa_turn VALUES (1, 1, ?)", (old_marker,))
        db.execute("INSERT INTO qa_turn VALUES (2, 2, '{}')")
        linked = (
            select(QaTask.code)
            .join(QaSession, QaSession.code == QaTask.context["conversationId"].as_string())
            .where(task_conversation_link(QaSession.id, QaTask.code))
        )
        orphan = select(QaTask.code).where(
            ~select(QaSession.id)
            .where(
                QaSession.code == QaTask.context["conversationId"].as_string(),
                task_conversation_link(QaSession.id, QaTask.code),
            )
            .exists()
        )

        def rows(statement):
            sql = str(statement.compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
            return db.execute(sql).fetchall()

        assert rows(linked) == []
        assert rows(orphan) == [("old-task",)]
        db.execute("INSERT INTO qa_task VALUES (?, ?)", ("new-task", json.dumps({"conversationId": "S0009"})))
        db.execute(
            "INSERT INTO qa_turn VALUES (3, 2, ?)",
            (json.dumps({"workbench": {"schemaVersion": 1, "taskId": "new-task"}}),),
        )
        assert rows(linked) == [("new-task",)]
        assert rows(orphan) == [("old-task",)]
        db.execute("INSERT INTO qa_turn VALUES (4, 2, ?)", (old_marker,))
        assert set(rows(linked)) == {("old-task",), ("new-task",)}
        assert rows(orphan) == []


@pytest.mark.asyncio
async def test_new_session_codes_never_depend_on_the_remaining_directory(monkeypatch):
    created = []
    user = SimpleNamespace(id="U1")
    monkeypatch.setattr(router.svc, "effective_viewer", AsyncMock(return_value=(1, None, user)))
    monkeypatch.setattr(router, "_caliber", AsyncMock(return_value=None))

    async def own(*args):
        return created[-1]

    async def detail(session, row, viewer):
        return SimpleNamespace(id=row.code)

    monkeypatch.setattr(router, "_own_session", own)
    monkeypatch.setattr(router, "_detail_out", detail)
    session = SimpleNamespace(add=created.append, flush=AsyncMock())
    first = await router.create_session(SessionCreateIn(), session, user, SimpleNamespace(ver=None))
    created.clear()
    second = await router.create_session(SessionCreateIn(), session, user, SimpleNamespace(ver=None))
    assert re.fullmatch(r"S[0-9a-f]{32}", first.id)
    assert re.fullmatch(r"S[0-9a-f]{32}", second.id)
    assert first.id != second.id and len(second.id + "-T001") < 64


@pytest.mark.parametrize("old_state,revoked", [("completed", False), ("completed", True), ("running", False)])
@pytest.mark.asyncio
async def test_older_task_last_turn_shows_saved_answer_only_after_completion(monkeypatch, old_state, revoked):
    user = SimpleNamespace(ontology_id=23)
    old = SimpleNamespace(
        code="old-task", state=old_state, lock_version=1, updated_at=None, task_type="goal-agent-v1"
    )
    active = SimpleNamespace(
        code="active-task", state="running", lock_version=1, updated_at=None, task_type="goal-agent-v1"
    )
    old.goal, active.goal = "先前事项", "当前事项"
    turns = [
        SimpleNamespace(
            code=code,
            sem_plan={
                "workbench": {
                    "schemaVersion": 1,
                    "taskId": task_id,
                    "clientMessageId": code,
                }
            },
        )
        for code, task_id in [("T1", "old-task"), ("T2", "old-task"), ("T3", "active-task")]
    ]
    conversation = SimpleNamespace(owner_id=1, turns=turns)
    monkeypatch.setattr(workbench_service, "human", lambda value: None)
    monkeypatch.setattr(workbench_service, "require_ontology_id", lambda value: 23)
    monkeypatch.setattr(workbench_service, "display_time", lambda value: "saved-time")
    monkeypatch.setattr(workbench_service.qa, "effective_viewer", AsyncMock(return_value=(1, None, user)))
    monkeypatch.setattr(workbench_service.qa, "read_session", AsyncMock(return_value=conversation))
    monkeypatch.setattr(workbench_service, "task_availability", AsyncMock(return_value={"ready": True}))
    monkeypatch.setattr(workbench_service, "linked", AsyncMock(return_value=[active, old]))
    monkeypatch.setattr(
        router,
        "_detail_out",
        AsyncMock(
            return_value=SimpleNamespace(
                model_dump=lambda **kwargs: {
                    "turns": [{"id": turn.code, "kind": "system", "text": "正在处理"} for turn in turns],
                }
            )
        ),
    )

    async def public(session, viewer, record):
        if record is active:
            return {"id": record.code, "state": "running"}
        if revoked:
            return {"id": record.code, "state": old_state, "evidenceUnavailable": "权限已变化"}
        return {
            "id": record.code,
            "state": old_state,
            "conclusion": {
                "status": "report_ready",
                "aiExplanation": "先前事项已有两台设备完成登记。",
            },
        }

    projection = AsyncMock(side_effect=public)
    monkeypatch.setattr(workbench_service.tasks, "public", projection)
    result = await workbench_service.detail(None, user, SimpleNamespace(read_only=False), "S0009")
    assert result["turns"][0]["kind"] == "system"
    assert result["turns"][2]["kind"] == "system"
    if old_state == "completed":
        answer = result["turns"][1]
        assert answer["kind"] == "answer" and answer["taskReference"] == "old-task"
        assert (
            answer["answer"]["text"] == "权限已变化"
            if revoked
            else "两台设备完成登记" in answer["answer"]["text"]
        )
        assert projection.await_count == 2
    else:
        assert result["turns"][1]["kind"] == "system" and projection.await_count == 1
