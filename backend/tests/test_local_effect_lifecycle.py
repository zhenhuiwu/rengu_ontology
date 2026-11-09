"""Unexecuted regression definitions for post-receipt local effects and state history."""

from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table

from app.core.errors import AppError
from app.modules.dynamic import lifecycle_runtime
from app.modules.integration import action_edits, emitter


async def test_callback_checks_original_params_after_target_locks():
    order = []
    user = NS(id="user")
    run = NS(code="run", obj_kind="Device", obj_id="1", params={"next": "done"})
    definition = {"targetKind": "Device"}

    async def edits(*args, **kwargs):
        assert not kwargs.get("apply")
        order.append("write-target-locks")

    async def read(*args, **kwargs):
        order.append("context-lock")

    async def check(_checker, actual, context):
        order.append("check")
        assert actual is definition and context["params"] == {"next": "done"}
        return {"failed": [{"fail": "state changed"}]}

    with patch.object(action_edits, "business_edits", edits), \
         patch.object(action_edits, "object_binding", AsyncMock(return_value=(object(), object()))), \
         patch.object(action_edits, "object_operation", AsyncMock()), \
         patch.object(action_edits, "existing_row", read), \
         patch("app.modules.integration.execution.criteria_user", AsyncMock(return_value=user)), \
         patch("app.modules.action.checker.DatabaseSubmissionChecker.run", check):
        with pytest.raises(AppError, match="条件已不满足"):
            await action_edits.recheck_local_effects(object(), user, run, definition)
    assert order == ["write-target-locks", "context-lock", "check"]


async def test_failed_recheck_cannot_apply_edits():
    session = NS(execute=AsyncMock())
    with patch.object(action_edits, "recheck_local_effects", AsyncMock(side_effect=AppError("changed"))):
        with pytest.raises(AppError):
            await action_edits.business_edits(session, object(), object(), {"writeback": {"edits": [{}]}}, apply=True)
    session.execute.assert_not_awaited()


def state_context():
    table = Table("inert_local", MetaData(), Column("id", Integer), Column("phi", String), Column("status", String))
    prop = NS(api_name="phi", display_name="阶段", source_column="phi", backing_column="phi",
              is_sensitive=False, visibility="normal", transform="")
    obj = NS(id=11, code="Device", properties=[prop])
    gov = NS(table=table, columns={c.name: c for c in table.c}, source_sql=None, projection={"id", "phi", "status"}, write_columns=None)
    run = NS(code="run", action_type_code="activate", obj_kind="Device", obj_id="1", obj_label="device", alert_id=None)
    return obj, gov, run


def state_plan():
    return {"lifecycleId": 5, "field": "phi", "version": 2,
            "states": [{"key": "ready", "kind": "初始"}, {"key": "done", "kind": "中间"}],
            "transitions": [{"id": "T1", "dbId": 44, "from": "ready", "to": "done", "trigger": "动作",
                             "actionId": "activate", "guard": "", "effect": ""}]}


async def test_true_custom_field_change_is_logged_with_run_trace():
    obj, gov, run = state_context()
    session = NS(info={"ontology_id": 9}, scalar=AsyncMock(return_value=None), add=Mock())
    with patch("app.modules.governance.policy.enforce", AsyncMock()), \
         patch.object(lifecycle_runtime, "lifecycle_plan", AsyncMock(return_value=state_plan())):
        await lifecycle_runtime.retain_action_change(session, NS(id="user"), run, obj, gov, "1",
            {"phi": "ready", "status": "unrelated"}, {"phi": "done"})
    record = session.add.call_args.args[0]
    assert (record.from_state, record.to_state, record.transition_id) == ("ready", "done", 44)
    assert record.by == "动作 run" and record.created_by == "user" and len(record.code) <= 64


@pytest.mark.parametrize("values", [{"phi": "ready"}, {"status": "done"}])
async def test_noop_and_other_fields_do_not_fabricate_state_changes(values):
    obj, gov, run = state_context()
    session = NS(info={"ontology_id": 9}, add=Mock())
    with patch.object(lifecycle_runtime, "lifecycle_plan", AsyncMock(return_value=state_plan())):
        await lifecycle_runtime.retain_action_change(session, NS(id="user"), run, obj, gov, "1", {"phi": "ready"}, values)
    session.add.assert_not_called()


async def test_same_run_state_record_is_idempotent():
    obj, gov, run = state_context()
    previous = NS(from_state="ready", to_state="done", lifecycle_id=5)
    session = NS(info={"ontology_id": 9}, scalar=AsyncMock(return_value=previous), add=Mock())
    with patch("app.modules.governance.policy.enforce", AsyncMock()), \
         patch.object(lifecycle_runtime, "lifecycle_plan", AsyncMock(return_value=state_plan())):
        await lifecycle_runtime.retain_action_change(session, NS(id="user"), run, obj, gov, "1", {"phi": "ready"}, {"phi": "done"})
    session.add.assert_not_called()


async def test_already_applied_run_never_replays_another_callback_id():
    run = NS(review_snapshot={"localEffects": {"state": "applied", "eventId": "original"}})
    session = NS(scalar=AsyncMock(return_value=run))
    with patch.object(action_edits, "business_edits", AsyncMock()) as apply, \
         patch.object(emitter, "receive", AsyncMock()) as receive:
        await emitter.DatabaseEventEmitter(session).emit("another-callback", "ActionExecuted", {"actionRunId": "run"})
    apply.assert_not_awaited()
    receive.assert_not_awaited()
