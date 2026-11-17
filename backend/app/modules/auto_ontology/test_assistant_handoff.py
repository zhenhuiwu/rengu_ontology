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
