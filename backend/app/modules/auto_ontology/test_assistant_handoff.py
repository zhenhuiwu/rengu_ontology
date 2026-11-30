"""Regression sources for the two-assistant workflow. Execution requires user authorization."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from app.core.errors import Conflict, Forbidden
from app.modules.auto_ontology import handoff, conversations, build_plans as plans
from app.modules.qa import ontology_readiness, retained, goal_reads


def actor():
    return SimpleNamespace(id="owner", ontology_id=731, tenant_id=None, ontology_role="owner",
                           func={"releases": "manage", "object-types": "manage"})


@pytest.mark.asyncio
async def test_repeated_handoff_reuses_the_existing_conversation(monkeypatch):
    row = SimpleNamespace(code="BUILDCHAT-original")
    session = SimpleNamespace(info={}, scalar=AsyncMock(return_value=row))
    monkeypatch.setattr(handoff, "get_adapter", lambda _: SimpleNamespace(xact_lock=AsyncMock()))
    monkeypatch.setattr(conversations, "owned", AsyncMock(return_value=row))
    monkeypatch.setattr(conversations, "page", AsyncMock(return_value={"id": row.code}))
    inspect = AsyncMock(side_effect=AssertionError("A retry must retain its original conversation"))
    monkeypatch.setattr(ontology_readiness, "inspect", inspect)
    value = await handoff.create_handoff(session, actor(), {"kind": "qa_answer", "turnId": "T1"}, "原问题", [])
    assert value["id"] == row.code
    inspect.assert_not_called()


@pytest.mark.asyncio
async def test_handoff_requires_ownership_of_the_original_answer(monkeypatch):
    session = SimpleNamespace(scalar=AsyncMock(return_value=SimpleNamespace(is_seed=False)))
    monkeypatch.setattr(conversations, "ready", AsyncMock())
    monkeypatch.setattr(retained, "authorize_history", AsyncMock(side_effect=Forbidden("不是当前账号的原问题")))
    create = AsyncMock()
    monkeypatch.setattr(handoff, "create_handoff", create)
    with pytest.raises(Forbidden):
        await handoff.from_answer(handoff.FromAnswer(sessionId="S1", turnId="T1"), session, actor())
    create.assert_not_called()


@pytest.mark.asyncio
async def test_handoff_preserves_the_full_question_and_recoverable_message(monkeypatch):
    saved = []
    session = SimpleNamespace(info={}, scalar=AsyncMock(return_value=None), add=saved.append, flush=AsyncMock())
    row = SimpleNamespace(id=9, code="BUILDCHAT-source", lock_version=1, message_count=0)
    monkeypatch.setattr(handoff, "get_adapter", lambda _: SimpleNamespace(xact_lock=AsyncMock()))
    monkeypatch.setattr(conversations, "create", AsyncMock(return_value={"id": row.code}))
    monkeypatch.setattr(conversations, "owned", AsyncMock(return_value=row))
    monkeypatch.setattr(conversations, "page", AsyncMock(return_value={"id": row.code}))
    monkeypatch.setattr(ontology_readiness, "inspect", AsyncMock(return_value={
        "objectType": "Subject", "name": "主体", "readiness": "needs_configuration", "requestedFields": ["state"],
    }))
    question = "保留全部业务约束" * 400
    await handoff.create_handoff(session, actor(), {"kind": "qa_answer", "sessionId": "S1", "turnId": "T1"},
                                 question, [{"objectType": "Subject", "fields": ["state"]}])
    assert row.origin["question"] == question
    assert row.origin["requests"] == [{"objectType": "Subject", "fields": ["state"]}]
    assert len(saved) == 1 and saved[0].role == "user" and saved[0].source == "qa_handoff"
    request = conversations.MessageIn(prompt=saved[0].content, requestId=UUID(saved[0].request_key), version=1)
    assert saved[0].request_digest == plans.digest(request.model_dump(mode="json", exclude={"requestId", "version", "lockVersion"}))


@pytest.mark.asyncio
async def test_resolved_gap_does_not_create_an_unnecessary_build(monkeypatch):
    session = SimpleNamespace(info={}, scalar=AsyncMock(return_value=None))
    monkeypatch.setattr(handoff, "get_adapter", lambda _: SimpleNamespace(xact_lock=AsyncMock()))
    monkeypatch.setattr(ontology_readiness, "inspect", AsyncMock(return_value={"readiness": "configured"}))
    create = AsyncMock()
    monkeypatch.setattr(conversations, "create", create)
    with pytest.raises(Conflict) as error:
        await handoff.create_handoff(session, actor(), {"kind": "qa_goal", "taskId": "G1"}, "原目标", [{"objectType": "Subject"}])
    assert error.value.code == "BUILD_HANDOFF_ALREADY_READY"
    create.assert_not_called()


@pytest.mark.asyncio
async def test_explicit_read_check_keeps_empty_results_distinct_from_business_success(monkeypatch):
    row = SimpleNamespace(specification={}, steps=[{"key": "subject", "target": "object", "state": "applied",
        "receipt": {"targetId": "Subject"}, "patch": {"name": "主体"}, "appliedFields": ["name"]}])
    monkeypatch.setattr(plans, "original_definition", AsyncMock(return_value={"version": "v2", "base": {"name": "主体"}}))
    monkeypatch.setattr(ontology_readiness, "inspect", AsyncMock(return_value={"objectType": "Subject",
        "readiness": "configured", "primaryKey": "id", "requestedFields": ["name"], "dataRead": False}))
    read = AsyncMock(return_value={"rows": [], "sourceComplete": True, "observedAt": "2026-11-17T00:00:00Z"})
    monkeypatch.setattr(goal_reads, "objects", read)
    value = await plans.verify_saved(None, actor(), row)
    assert value["dataReads"] == []
    read.assert_not_called()
    value = await plans.verify_saved(None, actor(), row, read_data=True)
    assert value["dataReads"][0]["state"] == "empty" and not value["behaviorVerified"]
    assert read.await_args.kwargs == {"include_total": False}
    assert read.await_args.args[2]["fields"] == ["id", "name"]


def test_readiness_for_a_smaller_field_set_does_not_clear_unverified_gaps():
    records = [{"tool": "inspect_readiness", "result": {"objectType": "Subject", "name": "主体",
        "readiness": "needs_configuration", "requestedFields": ["state"]}}]
    records.append({"tool": "inspect_readiness", "result": {"objectType": "Subject", "readiness": "configured", "requestedFields": []}})
    assert ontology_readiness.construction_needs(records)
    records.append({"tool": "inspect_readiness", "result": {"objectType": "Subject", "readiness": "configured", "requestedFields": ["state"]}})
    assert ontology_readiness.construction_needs(records) == []


@pytest.mark.asyncio
async def test_hidden_title_is_not_exposed_by_readiness(monkeypatch):
    primary = SimpleNamespace(api_name="id", is_pk=True, is_title=False, is_sensitive=False, visibility="normal")
    hidden = SimpleNamespace(api_name="private_title", is_pk=False, is_title=True, is_sensitive=True, visibility="hidden")
    from app.modules.static.models import ObjectStatus
    obj = SimpleNamespace(code="Subject", ontology_id=731, display_name="主体", lock_version=1,
                          status=ObjectStatus.published, pk_property="id", properties=[primary, hidden])
    from app.modules.qa import resource_catalog, explore_api
    monkeypatch.setattr(resource_catalog, "definition", AsyncMock(return_value={"properties": [{"api": "id"}]}))
    monkeypatch.setattr(explore_api, "_bind", AsyncMock(return_value=(obj, SimpleNamespace(out=["id"]))))
    result = await ontology_readiness.inspect(SimpleNamespace(scalar=AsyncMock(return_value=obj)), actor(), {"objectType": "Subject"})
    assert "private_title" not in str(result)
    assert result["readiness"] == "needs_configuration"


def test_frozen_time_anchor_preserves_original_yesterday_across_days():
    from datetime import datetime, timezone, timedelta
    from app.modules.qa.discovery_answer import build_time_anchor

    asked_at = datetime(2026, 11, 20, 13, 45, 0, tzinfo=timezone(timedelta(hours=8)))
    anchor = build_time_anchor(asked_at, frozen=True)
    assert anchor["frozen"] is True
    assert anchor["today"] == "2026-11-20"
    assert anchor["yesterday"] == "2026-11-19"
    assert anchor["throughYesterdayMaxDate"] == "2026-11-19"
    assert anchor["throughYesterdayBefore"] == "2026-11-20"
    assert "2026-11-19" in anchor["note"]


@pytest.mark.asyncio
async def test_return_to_question_replays_same_turn_on_repeat_click(monkeypatch):
    from app.common import sql_guard
    from app.modules.qa import query_context, router as qa_router, service as qa_svc, workbench_service
    from app.modules.versioning.repo import ReleaseRepo

    user = SimpleNamespace(
        id="owner", ontology_id=731, tenant_id=None, ontology_role="owner",
        is_service_account=False, api_key_prefix=None, api_scopes=None,
        func={"releases": "manage", "object-types": "manage", "qa-workbench": "view"},
    )
    ctx = SimpleNamespace(read_only=False, ver=None, preview_as=None)
    build_row = SimpleNamespace(
        code="BUILDCHAT-1",
        origin={"kind": "qa_answer", "sessionId": "S1", "turnId": "S1-T001", "question": "截至昨天，哪些对象逾期未收齐"},
    )
    source_turn = SimpleNamespace(
        code="S1-T001", session_id=11, is_seed=False, question="截至昨天，哪些对象逾期未收齐",
        snapshot={"answer": {"card": "text", "text": "缺少字段"}}, sem_plan={}, refs=None,
    )
    source_session = SimpleNamespace(id=11, code="S1", scope="华东", caliber="不含税")
    existing_turn = SimpleNamespace(code="S1-T002")
    session = SimpleNamespace(
        info={},
        scalar=AsyncMock(return_value=source_turn),
        get=AsyncMock(return_value=source_session),
        flush=AsyncMock(),
    )
    monkeypatch.setattr(conversations, "owned", AsyncMock(return_value=build_row))
    monkeypatch.setattr(retained, "authorize_history", AsyncMock())
    monkeypatch.setattr(retained, "project_turn", AsyncMock(return_value={"id": "S1-T002"}))
    monkeypatch.setattr(qa_svc, "effective_user", AsyncMock(return_value=(1, user)))
    monkeypatch.setattr(sql_guard, "ensure_governed_tables", AsyncMock())
    monkeypatch.setattr(ReleaseRepo, "latest", AsyncMock(return_value=SimpleNamespace(id=5, ver="v5")))
    monkeypatch.setattr(query_context, "runtime_fingerprint", AsyncMock(return_value="fp-v5"))
    monkeypatch.setattr(workbench_service, "request_lock", AsyncMock())
    monkeypatch.setattr(workbench_service, "accepted", AsyncMock(return_value=existing_turn))
    ask_once = AsyncMock(side_effect=AssertionError("Repeated click must replay existing continuation turn"))
    monkeypatch.setattr(qa_router, "_ask_once", ask_once)

    result = await handoff.return_to_question("BUILDCHAT-1", None, session, user, ctx)
    assert result["mode"] == "answer"
    assert result["turnId"] == "S1-T002"
    assert result["replayed"] is True
    ask_once.assert_not_called()


@pytest.mark.asyncio
async def test_return_to_question_for_write_goal_only_restores_task_and_receipts(monkeypatch):
    from app.modules.qa import router as qa_router, task_service

    user = SimpleNamespace(
        id="owner", ontology_id=731, tenant_id=None, ontology_role="owner",
        is_service_account=False, api_key_prefix=None, api_scopes=None,
        func={"releases": "manage", "object-types": "manage", "qa-workbench": "view"},
    )
    ctx = SimpleNamespace(read_only=False, ver=None, preview_as=None)
    build_row = SimpleNamespace(
        code="BUILDCHAT-write",
        origin={"kind": "qa_goal", "taskId": "QT-1", "sessionId": "S1", "hasWriteOperation": True},
    )
    original_task = SimpleNamespace(code="QT-1", context={"conversationId": "S1"})
    monkeypatch.setattr(conversations, "owned", AsyncMock(return_value=build_row))
    monkeypatch.setattr(task_service, "own", AsyncMock(return_value=original_task))
    monkeypatch.setattr(task_service, "public", AsyncMock(return_value={"id": "QT-1", "state": "waiting_input"}))
    ask_once = AsyncMock(side_effect=AssertionError("Write goal must never auto-re-execute"))
    monkeypatch.setattr(qa_router, "_ask_once", ask_once)

    result = await handoff.return_to_question("BUILDCHAT-write", None, SimpleNamespace(info={}), user, ctx)
    assert result == {
        "mode": "restore_task",
        "sessionId": "S1",
        "taskId": "QT-1",
        "turnId": None,
        "replayed": False,
        "task": {"id": "QT-1", "state": "waiting_input"},
    }
    ask_once.assert_not_called()


@pytest.mark.asyncio
async def test_return_to_question_preserves_original_time_scope_caliber_and_reads(monkeypatch):
    from contextlib import asynccontextmanager
    from datetime import datetime, timedelta, timezone
    from app.common import sql_guard
    from app.modules.qa import chain, query_context, router as qa_router, service as qa_svc, workbench_service
    from app.modules.versioning.repo import ReleaseRepo

    tz = timezone(timedelta(hours=8))
    original_asked_at = datetime(2026, 11, 20, 9, 30, 0, tzinfo=tz)
    user = SimpleNamespace(
        id="owner", ontology_id=731, tenant_id=None, ontology_role="owner",
        is_service_account=False, api_key_prefix=None, api_scopes=None,
        func={"releases": "manage", "object-types": "manage", "qa-workbench": "view"},
    )
    ctx = SimpleNamespace(read_only=False, ver=None, preview_as=None)
    original_reads = [{"tool": "query_objects", "arguments": {"objectType": "Subject", "filters": {"status": "open"}}}]
    build_row = SimpleNamespace(
        code="BUILDCHAT-read",
        origin={
            "kind": "qa_answer",
            "sessionId": "S1",
            "turnId": "S1-T001",
            "question": "截至昨天，哪些主体仍逾期未收齐",
            "askedAt": original_asked_at.isoformat(),
            "sessionScope": "华东",
            "sessionCaliber": "不含税",
            "originalReads": original_reads,
            "requests": [{"objectType": "Subject", "fields": ["due_date"]}],
            "hasWriteOperation": False,
        },
    )
    source_turn = SimpleNamespace(
        code="S1-T001", session_id=11, is_seed=False, question="截至昨天，哪些主体仍逾期未收齐",
        asked_at=original_asked_at, snapshot={"answer": {"card": "text"}}, sem_plan={}, refs=None,
    )
    source_session = SimpleNamespace(id=11, code="S1", scope="华北", caliber="含税")
    new_turn = SimpleNamespace(code="S1-T002", sem_plan={}, snapshot={"answer": {"card": "table"}})
    captured = {}

    async def fake_ask_once(*args, **kwargs):
        captured.update(kwargs)
        return new_turn

    @asynccontextmanager
    async def fake_conn(_oid):
        yield SimpleNamespace()

    session = SimpleNamespace(
        info={},
        scalar=AsyncMock(return_value=source_turn),
        get=AsyncMock(return_value=source_session),
        flush=AsyncMock(),
    )
    monkeypatch.setattr(conversations, "owned", AsyncMock(return_value=build_row))
    monkeypatch.setattr(retained, "authorize_history", AsyncMock())
    monkeypatch.setattr(retained, "project_turn", AsyncMock(return_value={"id": "S1-T002"}))
    monkeypatch.setattr(qa_svc, "effective_user", AsyncMock(return_value=(1, user)))
    monkeypatch.setattr(sql_guard, "ensure_governed_tables", AsyncMock())
    monkeypatch.setattr(ReleaseRepo, "latest", AsyncMock(return_value=SimpleNamespace(id=6, ver="v6")))
    monkeypatch.setattr(query_context, "runtime_fingerprint", AsyncMock(return_value="fp-v6"))
    monkeypatch.setattr(workbench_service, "request_lock", AsyncMock())
    monkeypatch.setattr(workbench_service, "accepted", AsyncMock(return_value=None))
    monkeypatch.setattr(
        ontology_readiness,
        "inspect",
        AsyncMock(return_value={"objectType": "Subject", "name": "主体", "readiness": "configured", "requestedFields": ["due_date"], "gaps": []}),
    )
    monkeypatch.setattr(chain, "open_qa_conn", fake_conn)
    monkeypatch.setattr(qa_router, "_ask_once", fake_ask_once)

    result = await handoff.return_to_question("BUILDCHAT-read", None, session, user, ctx, llm=SimpleNamespace())
    assert result["mode"] == "answer"
    assert result["turnId"] == "S1-T002"
    assert result["replayed"] is False
    assert captured["reference_time"] == original_asked_at
    assert captured["scope_override"] == "华东"
    assert captured["caliber_override"] == "不含税"
    assert captured["continuation_context"]["originalYesterday"] == "2026-11-19"
    assert captured["continuation_context"]["originalReads"] == original_reads
    assert captured["continuation_meta"]["referenceDate"] == "2026-11-20"
    assert new_turn.sem_plan["workbench"]["operation"] == "handoff_resume"
    assert new_turn.sem_plan["workbench"]["clientMessageId"].startswith("handoff-")
    assert build_row.origin["lastContinuation"]["turnId"] == "S1-T002"
