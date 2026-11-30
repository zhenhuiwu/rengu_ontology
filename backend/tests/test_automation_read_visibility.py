"""Unexecuted regressions: workflow copies cannot bypass the action/source visibility contract."""

import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from app.common.auth import CurrentUser
from app.core.errors import AppError, Forbidden
from app.modules.automation import service

SECRET = "private-object-parameter"
HIDDEN = "参数不可用：无法确认全部引用对象的可见性"
VIEWER = CurrentUser(id="user", name="流程查看者")


def run_fixture():
    stamp = datetime.fromisoformat("2026-11-05T12:00:00+08:00")
    run = SimpleNamespace(
        id=1,
        code="FLOW-public",
        definition={"code": "flow_public", "literal": SECRET},
        name="流程",
        version=1,
        state="waiting_action",
        phase="forward",
        cursor="call",
        actor="user",
        inputs={"objectId": SECRET},
        origin={"kind": "event", "objectId": SECRET, "payload": {"value": SECRET}},
        error_code="FAILED",
        error_message=SECRET,
        started_at=stamp,
        created_at=stamp,
        finished_at=None,
        expires_at=None,
    )
    rows = [
        SimpleNamespace(
            step_key=key,
            phase="forward",
            name=key,
            kind=kind,
            state="succeeded",
            attempts=1,
            action_run_id=1 if kind == "action" else None,
            inputs={"value": SECRET},
            result={"value": SECRET},
            history=[{"detail": SECRET}],
            error_code="FAILED",
            error_message=SECRET,
            started_at=stamp,
            finished_at=stamp,
        )
        for key, kind in (("call", "action"), ("copy", "function"))
    ]
    return run, rows


@pytest.mark.parametrize("hidden", [True, False])
async def test_action_parameter_visibility_applies_to_the_whole_run(hidden):
    run, rows = run_fixture()
    record = SimpleNamespace(code="ACT-public")
    dto = {
        "id": "ACT-public",
        "paramsUnavailable": HIDDEN if hidden else None,
        "params": None if hidden else {"value": SECRET},
    }
    actions = SimpleNamespace(
        get=AsyncMock(return_value=record),
        detail=AsyncMock(return_value=SimpleNamespace(model_dump=Mock(return_value=dto))),
    )
    session = SimpleNamespace(scalars=AsyncMock(return_value=rows), get=AsyncMock(return_value=record))
    with (
        patch.object(service, "get_run", AsyncMock(return_value=run)),
        patch.object(
            service, "authorize_read", AsyncMock(return_value=SimpleNamespace(steps=[]))
        ) as authorize,
        patch("app.modules.governance.retained_functions.authorize_plan_record", AsyncMock()),
        patch("app.modules.dynamic.catalog.get_list_catalog", AsyncMock(return_value=object())),
        patch("app.modules.dynamic.service.ActionService", Mock(return_value=actions)),
    ):
        result = await service.detail(session, VIEWER, run.code)
    authorize.assert_awaited_once_with(
        session, authorize.call_args.args[1], run.definition, origin=run.origin
    )
    assert result["id"] == "FLOW-public" and result["steps"][0]["action"]["id"] == "ACT-public"
    assert result["steps"][1]["state"] == "succeeded"
    if hidden:
        assert SECRET not in json.dumps(result, ensure_ascii=False)
        assert result["inputs"] is result["definition"] is None and result["origin"] == {}
        assert result["valuesUnavailable"] == HIDDEN
        assert all(
            item["inputs"] is None and item["result"] is None and item["history"] == []
            for item in result["steps"]
        )
    else:
        assert result["inputs"] == run.inputs and result["definition"] == run.definition
        assert result["steps"][1]["result"] == rows[1].result and result["errorMessage"] == SECRET
    assert rows[1].result == {"value": SECRET}, "reading cannot mutate retained execution evidence"


def test_list_summary_never_emits_unverified_origin_or_error_values():
    run, _ = run_fixture()
    result = service.run_summary(run)
    assert SECRET not in json.dumps(result, ensure_ascii=False)
    assert result["id"] == "FLOW-public" and result["automationId"] == "flow_public"


async def test_action_governance_failure_hides_values_and_keeps_run_status():
    run, rows = run_fixture()
    actions = SimpleNamespace(
        get=AsyncMock(side_effect=Forbidden("不可读", code="GOVERNANCE_DYNAMIC_DENIED"))
    )
    session = SimpleNamespace(
        scalars=AsyncMock(return_value=rows), get=AsyncMock(return_value=SimpleNamespace(code="ACT-public"))
    )
    with (
        patch.object(service, "get_run", AsyncMock(return_value=run)),
        patch.object(service, "authorize_read", AsyncMock(return_value=SimpleNamespace(steps=[]))),
        patch("app.modules.governance.retained_functions.authorize_plan_record", AsyncMock()),
        patch("app.modules.dynamic.catalog.get_list_catalog", AsyncMock(return_value=object())),
        patch("app.modules.dynamic.service.ActionService", Mock(return_value=actions)),
    ):
        result = await service.detail(session, VIEWER, run.code)
    assert result["id"] == run.code and result["state"] == run.state
    assert result["valuesUnavailable"] and SECRET not in json.dumps(result, ensure_ascii=False)


@pytest.mark.parametrize("hidden", [True, False])
async def test_pending_action_literals_use_the_current_parameter_and_target_visibility(hidden):
    from app.modules.automation.plan import Plan

    run, rows = run_fixture()
    plan = Plan.model_validate(
        {
            "steps": [
                {
                    "id": "call",
                    "name": "动作",
                    "kind": "action",
                    "target": "known_action",
                    "version": "v1",
                    "objectId": {"value": SECRET},
                    "params": {"reference": {"value": SECRET}},
                }
            ]
        }
    )
    run.definition = {**plan.model_dump(mode="json", by_alias=True), "code": "flow_public"}
    rows[0].action_run_id = None
    session = SimpleNamespace(
        scalars=AsyncMock(
            side_effect=[rows, [SimpleNamespace(code="known_action", version="v1", target_kind="Thing")]]
        )
    )
    with (
        patch.object(service, "get_run", AsyncMock(return_value=run)),
        patch.object(service, "authorize_read", AsyncMock(return_value=plan)),
        patch("app.modules.governance.retained_functions.authorize_plan_record", AsyncMock()),
        patch("app.modules.dynamic.catalog.get_list_catalog", AsyncMock(return_value=object())),
        patch("app.modules.dynamic.service.ActionService", Mock()),
        patch(
            "app.modules.dynamic.run_visibility.parameters_visibility",
            AsyncMock(return_value={-1: HIDDEN} if hidden else {}),
        ) as parameters,
        patch(
            "app.modules.dynamic.row_scope.visible_references",
            AsyncMock(return_value=set() if hidden else {("Thing", SECRET)}),
        ),
    ):
        result = await service.detail(session, VIEWER, run.code)
    pending = parameters.await_args.args[2]
    assert pending[0].params == {"reference": SECRET} and pending[0].object_id == SECRET
    if hidden:
        assert SECRET not in json.dumps(result, ensure_ascii=False)
        assert result["valuesUnavailable"] == HIDDEN
    else:
        assert result["inputs"] == run.inputs and result["definition"] == run.definition


async def test_current_source_object_visibility_is_required():
    raw = {
        "steps": [{"id": "calculate", "name": "计算", "kind": "function", "target": "fn", "version": "v1"}]
    }
    with (
        patch("app.modules.governance.policy.enforce", AsyncMock()),
        patch("app.modules.dynamic.row_scope.visible_references", AsyncMock(return_value=set())),
        pytest.raises(AppError) as exc,
    ):
        await service.authorize_read(
            object(), object(), raw, origin={"kind": "manual", "objectKind": "Thing", "objectId": SECRET}
        )
    assert exc.value.code == "ACTION_REFERENCE_UNAVAILABLE" and exc.value.status_code == 403


@pytest.mark.parametrize("same_payload", [False, True])
async def test_event_values_require_the_same_currently_visible_source(same_payload):
    from sqlalchemy import true

    raw = {
        "steps": [{"id": "calculate", "name": "计算", "kind": "function", "target": "fn", "version": "v1"}]
    }
    source = SimpleNamespace(obj_kind="Thing", object_id="1", payload={"value": "original"})
    origin = {
        "kind": "event",
        "objectKind": "Thing",
        "objectId": "1",
        "eventId": "EV-public",
        "payload": source.payload if same_payload else {"value": SECRET},
    }
    session = SimpleNamespace(scalar=AsyncMock(return_value=source))
    with (
        patch("app.modules.governance.policy.enforce", AsyncMock()),
        patch("app.modules.dynamic.row_scope.visible_references", AsyncMock(return_value={("Thing", "1")})),
        patch("app.modules.event.exceptions.visible_events", AsyncMock(return_value=true())),
        patch("app.modules.governance.dynamic_guard.authorize_record", AsyncMock()),
        patch("app.modules.governance.dynamic_guard.event_payload", AsyncMock()),
    ):
        if same_payload:
            await service.authorize_read(session, object(), raw, origin=origin)
        else:
            with pytest.raises(AppError) as exc:
                await service.authorize_read(session, object(), raw, origin=origin)
            assert exc.value.code == "ACTION_REFERENCE_UNAVAILABLE"
