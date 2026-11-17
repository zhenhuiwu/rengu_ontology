"""Current revision gestures are distinct from preferences for new matters."""

from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.modules.qa import goal_runtime, task_service, workbench_service
from app.modules.qa.workbench_router import DispatchIn


@pytest.fixture
def dispatch_context(monkeypatch):
    user = SimpleNamespace(id="U1", ontology_id=23, tenant_id="T1")
    active = SimpleNamespace(
        code="old-task",
        lock_version=4,
        goal_revision=1,
        goal="原事项",
        state="completed",
        task_type="goal-agent-v1",
        question_id=None,
        context={
            "allowActions": False,
            "conversationId": "S-existing",
            "goalRuntime": {"mode": "auto", "authorization": "approved_plan", "deliverable": "business"},
        },
    )
    conversation = SimpleNamespace(id=7, owner_id=1, turns=[])
    session = SimpleNamespace(
        info={},
        scalar=AsyncMock(return_value=0),
        flush=AsyncMock(),
        refresh=AsyncMock(),
        add=lambda row: None,
    )
    monkeypatch.setattr(workbench_service, "human", lambda value: None)
    monkeypatch.setattr(workbench_service, "require_ontology_id", lambda value: 23)
    monkeypatch.setattr(workbench_service.qa, "effective_user", AsyncMock(return_value=(1, None)))
    monkeypatch.setattr(workbench_service.qa, "read_session", AsyncMock(return_value=conversation))
    monkeypatch.setattr(workbench_service, "request_lock", AsyncMock())
    monkeypatch.setattr(workbench_service, "accepted", AsyncMock(return_value=None))
    monkeypatch.setattr(workbench_service, "linked", AsyncMock(return_value=[active]))
    monkeypatch.setattr(workbench_service.tasks, "own", AsyncMock(return_value=active))
    monkeypatch.setattr(workbench_service, "task_availability", AsyncMock(return_value={"ready": True}))
    monkeypatch.setattr(workbench_service, "task_schema_ready", AsyncMock())
    monkeypatch.setattr(
        workbench_service, "get_adapter", lambda value: SimpleNamespace(xact_lock=AsyncMock())
    )
    monkeypatch.setattr(workbench_service, "response", AsyncMock(return_value={"accepted": True}))
    runtime_revision = AsyncMock()
    monkeypatch.setattr(goal_runtime, "revise", runtime_revision)

    async def submit(body, decision):
        parsed = workbench_service.parse(json.dumps(decision), body.message, None, active)
        monkeypatch.setattr(workbench_service, "classify", AsyncMock(return_value=(parsed, 0, 4, None)))
        return await workbench_service.dispatch(session, user, SimpleNamespace(read_only=False), body)

    return SimpleNamespace(
        user=user, active=active, session=session, submit=submit, revision=runtime_revision
    )


@pytest.mark.parametrize(
    "preference,override,expected",
    [
        ("auto", None, "plan"),
        ("plan", None, "plan"),
        ("auto", "plan", "plan"),
        ("plan", "auto", "auto"),
    ],
)
@pytest.mark.asyncio
async def test_new_matter_preference_never_overrides_approved_plan_without_current_revision_gesture(
    dispatch_context,
    preference,
    override,
    expected,
):
    value = dispatch_context
    body = DispatchIn(
        message="调整当前事项",
        client_message_id="current-message",
        session_id="S-existing",
        goal_mode=preference,
        revision_mode=override,
    )
    await value.submit(body, {"kind": "revise", "revisionKind": "refine", "evidenceQuote": "调整当前事项"})
    assert value.revision.await_args.args[3]["mode"] == expected
    assert value.active.context["readOnlyConstraint"] is False
    command = value.active.context["commands"]["current-message"]
    if override is None:
        assert "goalMode" not in command
    else:
        assert command["goalMode"] == override


@pytest.mark.parametrize("preference", ["plan", "auto"])
@pytest.mark.asyncio
async def test_runtime_auto_without_legacy_readonly_field_remains_auto_during_plain_refinement(
    dispatch_context, preference
):
    value = dispatch_context
    value.active.context["goalRuntime"].pop("authorization")
    body = DispatchIn(
        message="调整当前事项",
        client_message_id="current-message",
        session_id="S-existing",
        goal_mode=preference,
    )
    await value.submit(body, {"kind": "revise", "revisionKind": "refine", "evidenceQuote": "调整当前事项"})
    assert value.revision.await_args.args[3]["mode"] == "auto"
    assert value.active.context["readOnlyConstraint"] is False


@pytest.mark.parametrize("source", ["field", "saved-constraint"])
@pytest.mark.asyncio
async def test_current_runtime_readonly_survives_explicit_auto_until_user_lifts_it(dispatch_context, source):
    value = dispatch_context
    if source == "field":
        value.active.context["readOnlyConstraint"] = True
    else:
        value.active.context["workbenchConstraints"] = [
            {"readOnly": True, "goalRevision": 1, "quote": "只读"}
        ]
    body = DispatchIn(
        message="调整当前检查范围",
        client_message_id="current-message",
        session_id="S-existing",
        goal_mode="auto",
        revision_mode="auto",
    )
    await value.submit(
        body, {"kind": "revise", "revisionKind": "refine", "evidenceQuote": "调整当前检查范围"}
    )
    assert value.revision.await_args.args[3]["mode"] == "plan"
    assert value.active.context["readOnlyConstraint"] is True


@pytest.mark.asyncio
async def test_explicit_lifting_uses_original_evidence_path_and_current_revision_gesture(dispatch_context):
    value = dispatch_context
    value.active.context["readOnlyConstraint"] = True
    body = DispatchIn(
        message="现在请处理该设备",
        client_message_id="current-message",
        session_id="S-existing",
        goal_mode="plan",
        revision_mode="auto",
    )
    await value.submit(
        body,
        {
            "kind": "revise",
            "revisionKind": "refine",
            "readOnlyConstraint": False,
            "evidenceQuote": "现在请处理该设备",
        },
    )
    assert value.revision.await_args.args[3]["mode"] == "auto"
    assert value.active.context["readOnlyConstraint"] is False


@pytest.mark.parametrize("preference", ["plan", "auto"])
@pytest.mark.parametrize("legacy_write", [False, True])
@pytest.mark.asyncio
async def test_legacy_refinement_keeps_its_original_allow_actions_fallback(
    dispatch_context, monkeypatch, preference, legacy_write
):
    value = dispatch_context
    value.active.context.pop("goalRuntime")
    value.active.context["allowActions"] = legacy_write
    legacy_revision = AsyncMock()
    monkeypatch.setattr(task_service, "revise", legacy_revision)
    body = DispatchIn(
        message="调整当前事项",
        client_message_id="current-message",
        session_id="S-existing",
        goal_mode=preference,
    )
    await value.submit(body, {"kind": "revise", "revisionKind": "refine", "evidenceQuote": "调整当前事项"})
    assert legacy_revision.await_args.kwargs["read_only_constraint"] is not legacy_write
    assert legacy_revision.await_args.kwargs["goal_mode"] is None


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("preference", ["plan", "auto"])
@pytest.mark.asyncio
async def test_independent_new_matter_uses_preference_and_does_not_inherit_old_readonly(
    dispatch_context, monkeypatch, legacy, preference
):
    value = dispatch_context
    value.active.context["readOnlyConstraint"] = True
    if legacy:
        value.active.context.pop("goalRuntime")
    original = deepcopy(value.active.context)
    new_task = SimpleNamespace(code="new-task", model_calls_used=0, context={}, goal_revision=1)
    create = AsyncMock(return_value=(new_task, True))
    monkeypatch.setattr(task_service, "create", create)
    monkeypatch.setattr(goal_runtime, "schema_ready", AsyncMock(return_value=True))
    value.session.scalar.side_effect = [SimpleNamespace(enabled=True), 0]
    body = DispatchIn(
        message="为另一台设备安排维修",
        client_message_id="new-matter",
        session_id="S-existing",
        goal_mode=preference,
        revision_mode="auto" if preference == "plan" else "plan",
    )
    await value.submit(body, {"kind": "start_task", "deliverable": "business"})
    assert create.await_args.kwargs["runtime_goal"]["mode"] == preference
    assert create.await_args.kwargs["read_only_constraint"] is False
    assert value.active.context == original


@pytest.mark.parametrize("read_only", [False, True])
@pytest.mark.parametrize("mode", ["plan", "auto"])
@pytest.mark.asyncio
async def test_runtime_creation_records_explicit_readonly_without_using_legacy_allow_actions(
    monkeypatch, read_only, mode
):
    monkeypatch.setattr(task_service, "human", lambda value: None)
    monkeypatch.setattr(task_service, "require_ontology_id", lambda value: 23)
    monkeypatch.setattr(task_service, "get_adapter", lambda value: SimpleNamespace(xact_lock=AsyncMock()))
    monkeypatch.setattr(task_service, "require_workers_enabled", AsyncMock())
    monkeypatch.setattr(task_service, "current_contract", AsyncMock(return_value={"fingerprint": "current"}))
    monkeypatch.setattr(task_service, "add_agent_step", AsyncMock())
    prepare = AsyncMock(side_effect=lambda session, user, body: body)
    monkeypatch.setattr(goal_runtime, "prepare", prepare)
    session = SimpleNamespace(
        info={}, scalar=AsyncMock(side_effect=[None, 1]), add=lambda row: None, flush=AsyncMock()
    )
    user = SimpleNamespace(id="U1", tenant_id="T1")
    row, created = await task_service.create(
        session,
        user,
        "核对并处理",
        None,
        "current-request",
        task_type="goal-agent-v1",
        read_only_constraint=read_only,
        runtime_goal={"mode": mode, "scope": [], "deliverable": "business"},
    )
    assert created and row.context["allowActions"] is False
    assert row.context["readOnlyConstraint"] is read_only
    assert row.context["goalRuntime"]["mode"] == ("plan" if read_only else mode)
    assert task_service.explicit_read_only(row) is read_only


@pytest.mark.parametrize("mode", [None, "plan", "auto"])
def test_revision_mode_is_nullable_compatible_and_validated(mode):
    body = DispatchIn(message="调整", client_message_id="current-message", revision_mode=mode)
    assert body.revision_mode == mode and body.goal_mode == "plan"
    assert body.model_dump(by_alias=True)["revisionMode"] == mode
    with pytest.raises(ValidationError):
        DispatchIn(message="调整", client_message_id="current-message", revision_mode="execute-anything")
