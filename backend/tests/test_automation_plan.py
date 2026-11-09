"""Small automation boundary regressions. No live adapters, database or LLM calls."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.core.errors import AppError
from app.modules.automation.plan import Plan
from app.modules.automation.runner import action_result
from app.modules.automation.service import require_workspace_writer
from app.modules.dynamic.models import ActionStatus


def action(key, **patch):
    return {"id": key, "name": key, "kind": "action", "target": "known_action", "version": "v1",
            "objectId": {"source": "literal", "value": "object-1"}, "params": {}, **patch}


def test_branch_result_must_dominate_the_consumer():
    branch = {"id": "branch", "name": "选择", "kind": "branch", "params": {}, "next": "left",
              "otherwise": "merge", "condition": {"left": {"value": True}, "op": "eq", "right": {"value": True}}}
    left = action("left", next="merge")
    merge = action("merge", params={"receipt": {"source": "step", "path": "left.receiptId"}})
    with pytest.raises(ValidationError, match="分支跳过"):
        Plan.model_validate({"steps": [branch, left, merge]})


def test_compensation_can_reference_its_original_forward_result():
    plan = Plan.model_validate({"steps": [action("write", compensation={
        "target": "known_undo", "version": "v2", "objectId": {"value": "object-1"},
        "params": {"receipt": {"source": "step", "path": "write.receiptId"}},
    })]})
    assert plan.steps[0].compensation.params["receipt"].path == "write.receiptId"


@pytest.mark.asyncio
async def test_unknown_action_stops_without_compensation(monkeypatch):
    from app.modules.automation import runner
    from app.modules.integration import execution

    plan = Plan.model_validate({"failure": "compensate", "steps": [action("first"), action("current")]})
    run = SimpleNamespace(state="waiting_action", phase="forward", cursor="current", error_code=None, error_message=None)
    earlier = SimpleNamespace(state="succeeded", action_run_id=1)
    pending = SimpleNamespace(state="waiting_action", action_run_id=2)
    record = SimpleNamespace(status=ActionStatus.unknown, review_snapshot={})
    session = SimpleNamespace(get=AsyncMock(return_value=record))
    monkeypatch.setattr(runner, "locked_run", AsyncMock(return_value=run))
    monkeypatch.setattr(runner, "step_rows", AsyncMock(return_value={("forward", "first"): earlier, ("forward", "current"): pending}))
    monkeypatch.setattr(runner, "plan_of", lambda _: plan)
    monkeypatch.setattr(execution, "dispatch_phase", AsyncMock(return_value=None))
    assert await runner.advance(session, "FLOW-known") is None
    assert run.state == pending.state == "blocked_unknown"
    assert run.phase == "forward" and earlier.state == "succeeded"


def test_external_success_with_pending_local_effects_is_not_step_success():
    for state in ("pending", "failed"):
        record = SimpleNamespace(status=ActionStatus.succeeded, review_snapshot={"localEffects": {"state": state}})
        assert action_result(record) == "effects"


def test_workspace_viewer_cannot_continue_background_execution():
    with pytest.raises(AppError) as error:
        require_workspace_writer(SimpleNamespace(ontology_role="viewer"))
    assert error.value.status_code == 403
