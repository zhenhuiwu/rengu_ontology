"""Unit tests for the final closure upgrades:
1. Pure-function (`kind="function"` + `$connector` live refs) and trigger (`kind="trigger"`) acceptance kinds.
2. Goal Agent `list_goal_triggers` and `save_goal_trigger` tools + authorization.
3. Safe empty-scope `start_automation` and `scopeAutoBound` cross-object expansion (preserving user-pinned scope isolation).
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.core.errors import AppError
from app.modules.qa import goal_acceptance, goal_events, goal_reads, goal_runtime, goal_tools, task_service
from app.modules.qa.goal_contracts import Acceptance


def _make_user(*, func_perms=None):
    return SimpleNamespace(
        id="U010001",
        name="管理员",
        ontology_id=45,
        ontology_role="owner",
        is_service_account=False,
        func=func_perms or {
            "external-systems": "manage",
            "functions": "manage",
            "rules": "manage",
            "action-center": "manage",
            "event-types": "view",
            "object-search": "view",
        },
        attrs={},
        row_filters={},
    )


def _make_settings(*, auto_write=True, actions=("act_auto",), automations=("flow_resp",), rules=("R-001",), objects=("ObjA", "ObjB")):
    return SimpleNamespace(
        enabled=True,
        domain="general",
        is_virtual=not auto_write,
        auto_write_allowed=auto_write,
        definition={
            "domain": "general",
            "enabled": True,
            "actions": list(actions),
            "automations": list(automations),
            "rules": list(rules),
            "writableObjects": list(objects),
            "explicitlyConfigured": auto_write,
            "autoWriteAllowed": auto_write,
        },
    )


def test_function_and_trigger_acceptance_contracts():
    fn_spec = Acceptance.model_validate(
        {
            "kind": "function",
            "functionId": "FN-DIST",
            "functionVersion": "v1.0.0",
            "inputs": {
                "start_lon": {
                    "$connector": {
                        "sysCode": "EXT-01",
                        "opCode": "live_state",
                        "inputs": {"roomId": 100},
                        "extractPath": ["data", "entities", {"where": {"id": "A"}}, "lon"],
                    }
                },
                "end_lon": 120.5,
            },
            "extractPath": ["distanceNm"],
            "op": "lt",
            "expected": 5,
        }
    )
    dumped = fn_spec.model_dump(mode="json", by_alias=True)
    assert dumped["kind"] == "function"
    assert dumped["functionId"] == "FN-DIST"
    assert dumped["functionVersion"] == "v1.0.0"
    assert "sysCode" not in dumped and "triggerCode" not in dumped
    assert dumped["extractPath"] == ["distanceNm"]

    # Rejects invalid $connector keys or missing extractPath
    with pytest.raises(ValidationError):
        Acceptance.model_validate(
            {
                "kind": "function",
                "functionId": "FN-DIST",
                "functionVersion": "v1",
                "inputs": {"x": {"$connector": {"sysCode": "EXT-01", "opCode": "live_state"}}},
                "op": "lt",
                "expected": 5,
            }
        )

    # Trigger acceptance validation
    trig_spec = Acceptance.model_validate({"kind": "trigger", "triggerName": "哨兵触发器", "op": "eq", "expected": True})
    tdumped = trig_spec.model_dump(mode="json", by_alias=True)
    assert tdumped["kind"] == "trigger"
    assert tdumped["triggerName"] == "哨兵触发器"
    assert "functionId" not in tdumped and "inputs" not in tdumped

    with pytest.raises(ValidationError):
        Acceptance.model_validate({"kind": "trigger", "op": "eq", "expected": True})


@pytest.mark.asyncio
async def test_verify_function_acceptance_deduplicates_connector_and_evaluates_distance(monkeypatch):
    from app.core import schema_probe
    from app.modules.integration import protocol_transports
    from app.modules.machine import router as machine_router
    from app.modules.qa import readonly

    now = datetime(2026, 11, 30, 8, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(task_service, "now", lambda: now)

    class _DummyCtx:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(readonly, "shared_local_reads", lambda session: _DummyCtx())
    monkeypatch.setattr(schema_probe, "relation_exists", AsyncMock(return_value=True))
    monkeypatch.setattr("app.common.ontology.require_ontology_id", lambda session: 45)

    sys_row = SimpleNamespace(id=1, code="EXT-01", name="外部推演")
    op_row = SimpleNamespace(id=2, code="live_state", name="实时态势", purpose="fetch", status="active")

    class _FakeSession:
        def __init__(self):
            self.info = {}
            self._calls = 0

        async def scalar(self, stmt):
            self._calls += 1
            return sys_row if self._calls % 2 == 1 else op_row

    live_payload = {
        "ok": True,
        "degraded": False,
        "fromCache": False,
        "protocol": "http",
        "fetchedAt": now.isoformat(),
        "data": {
            "entities": [
                {"entityId": "1002", "lon": 117.50, "lat": 16.50},
                {"entityId": "2001", "lon": 117.52, "lat": 16.52},
            ]
        },
    }
    conn_mock = AsyncMock(return_value=live_payload)
    monkeypatch.setattr(protocol_transports, "execute_connector_operation", conn_mock)

    fn_mock = AsyncMock(return_value={"ok": True, "invocationId": "FI-1", "output": {"distanceNm": 3.4}})
    monkeypatch.setattr(machine_router, "function_invoke", fn_mock)

    criteria = {
        "kind": "function",
        "functionId": "FN-DIST",
        "functionVersion": "v1.0.0",
        "inputs": {
            "start_lon": {
                "$connector": {
                    "sysCode": "EXT-01",
                    "opCode": "live_state",
                    "inputs": {"roomId": 88001},
                    "extractPath": ["data", "entities", {"where": {"entityId": "1002"}}, "lon"],
                }
            },
            "start_lat": {
                "$connector": {
                    "sysCode": "EXT-01",
                    "opCode": "live_state",
                    "inputs": {"roomId": 88001},
                    "extractPath": ["data", "entities", {"where": {"entityId": "1002"}}, "lat"],
                }
            },
            "end_lon": {
                "$connector": {
                    "sysCode": "EXT-01",
                    "opCode": "live_state",
                    "inputs": {"roomId": 88001},
                    "extractPath": ["data", "entities", {"where": {"entityId": "2001"}}, "lon"],
                }
            },
            "end_lat": {
                "$connector": {
                    "sysCode": "EXT-01",
                    "opCode": "live_state",
                    "inputs": {"roomId": 88001},
                    "extractPath": ["data", "entities", {"where": {"entityId": "2001"}}, "lat"],
                }
            },
        },
        "extractPath": ["distanceNm"],
        "op": "lt",
        "expected": 5,
    }
    task = SimpleNamespace(code="QT-FN-1", context={"goalRuntime": {"acceptance": criteria, "scope": []}})
    res = await goal_runtime.verify(_FakeSession(), _make_user(), task)

    assert res["status"] == "satisfied"
    assert res["actual"] == 3.4
    # All 4 $connector references share the same (EXT-01, live_state, {"roomId": 88001}) -> fetched ONCE!
    assert conn_mock.await_count == 1
    assert fn_mock.await_count == 1
    invoked_body = fn_mock.await_args.args[1]
    assert invoked_body.input == {
        "start_lon": 117.50,
        "start_lat": 16.50,
        "end_lon": 117.52,
        "end_lat": 16.52,
    }
    summary = goal_acceptance.success_summary(res, {"root": "球面距离 小于 5"})
    assert "3.4" in summary


@pytest.mark.asyncio
async def test_trigger_acceptance_and_goal_trigger_tools(monkeypatch):
    now = datetime(2026, 11, 30, 8, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(task_service, "now", lambda: now)

    # 1. Specs & tool classification
    assert "list_goal_triggers" in goal_tools.READ_TOOLS
    assert "save_goal_trigger" in goal_tools.WRITE_TOOLS
    names = {item["name"] for item in goal_tools.specs()}
    assert {"list_goal_triggers", "save_goal_trigger"} <= names

    # 2. validate_call checks event placeholders early
    monkeypatch.setattr(
        goal_events,
        "event_schema",
        AsyncMock(return_value={"id": "EvtTrack", "fields": {"entity_id": "string", "room_id": "integer"}}),
    )
    valid_trigger_args = {
        "kind": "event",
        "name": "新目标持续哨兵",
        "enabled": True,
        "eventType": "EvtTrack",
        "businessKey": "objectId",
        "template": {
            "goal": "处理房间 ${objectId} 发现的新目标 ${payload.entity_id}",
            "mode": "auto",
            "deliverable": "business",
            "scope": [],
        },
    }
    await goal_tools.validate_call(None, _make_user(), "save_goal_trigger", valid_trigger_args)

    bad_trigger_args = {
        **valid_trigger_args,
        "template": {**valid_trigger_args["template"], "goal": "引用不存在字段 ${payload.unknown_x}"},
    }
    with pytest.raises(AppError) as exc_bad:
        await goal_tools.validate_call(None, _make_user(), "save_goal_trigger", bad_trigger_args)
    assert exc_bad.value.code == "GOAL_TEMPLATE_INVALID"

    # 3. Trigger acceptance evaluates enabled vs missing
    async def _read_enabled(kind, args):
        assert kind == "trigger"
        return {
            "enabled": True,
            "exists": True,
            "trigger": {"id": "GT-001", "name": "新目标持续哨兵", "enabled": True},
            "complete": True,
            "observedAt": now.isoformat(),
        }

    eval_ok = await goal_acceptance.evaluate(
        {"kind": "trigger", "triggerName": "新目标持续哨兵", "op": "eq", "expected": True},
        {},
        _read_enabled,
        now,
    )
    assert eval_ok["status"] == "satisfied"
    assert "新目标持续哨兵" in goal_acceptance.success_summary(eval_ok)

    # 4. authorize_write allows save_goal_trigger without object scope
    monkeypatch.setattr(goal_runtime, "profile", AsyncMock(return_value=_make_settings(auto_write=True)))
    monkeypatch.setattr(goal_runtime, "require_workers_enabled", AsyncMock(return_value=None))
    monkeypatch.setattr(task_service, "explicit_read_only", lambda task: False)
    task = SimpleNamespace(
        code="QT-TRIG-1",
        state="running",
        context={
            "goalRuntime": {
                "mode": "auto",
                "deliverable": "business",
                "scope": [],
                "acceptance": {"kind": "trigger", "triggerName": "新目标持续哨兵", "op": "eq", "expected": True},
            }
        },
    )
    await goal_runtime.authorize_write(None, _make_user(), task, "save_goal_trigger", valid_trigger_args, preview=False)


@pytest.mark.asyncio
async def test_safe_workflow_without_scope_and_adaptive_scope_expansion(monkeypatch):
    user = _make_user()
    settings = _make_settings(auto_write=True, actions=("act_auto",), automations=("flow_resp",), rules=("R-001",))
    monkeypatch.setattr(goal_runtime, "profile", AsyncMock(return_value=settings))
    monkeypatch.setattr(goal_runtime, "require_workers_enabled", AsyncMock(return_value=None))
    monkeypatch.setattr(task_service, "explicit_read_only", lambda task: False)

    # 1. start_automation succeeds with empty scope in auto mode when allowlisted + autoWriteAllowed
    task_auto = SimpleNamespace(
        code="QT-WF-1",
        state="running",
        context={
            "goalRuntime": {
                "mode": "auto",
                "deliverable": "business",
                "scope": [],
                "acceptance": {"kind": "object", "objectType": "ObjA", "objectId": "A1", "field": "status", "op": "eq", "expected": 1},
            }
        },
    )
    await goal_runtime.authorize_write(None, user, task_auto, "start_automation", {"id": "flow_resp", "version": 1}, preview=False)

    # Disallowed workflow still blocked
    with pytest.raises(AppError) as exc_wf:
        await goal_runtime.authorize_write(None, user, task_auto, "start_automation", {"id": "flow_other", "version": 1}, preview=False)
    assert exc_wf.value.code == "GOAL_TOOL_NOT_ALLOWED"

    # run_rule STILL requires explicit scope
    with pytest.raises(AppError) as exc_rule:
        await goal_runtime.authorize_write(None, user, task_auto, "run_rule", {"id": "R-001", "version": 1}, preview=False)
    assert exc_rule.value.code == "GOAL_WRITE_SCOPE"

    # 2. scopeAutoBound=True allows cross-object expansion for auto-policy actions after RLS verification
    monkeypatch.setattr(goal_runtime, "_is_create_only_action", AsyncMock(return_value=False))
    monkeypatch.setattr(goal_runtime, "_is_auto_policy_action", AsyncMock(return_value=True))
    monkeypatch.setattr(goal_reads, "objects", AsyncMock(return_value={"rows": [{"id": "B1"}], "primaryKey": "id"}))

    auto_bound_cfg = {
        "mode": "auto",
        "scope": [{"objectType": "ObjA", "objectIds": ["A1"]}],
        "scopeAutoBound": True,
    }
    await goal_runtime.authorize_object_scope(
        None, user, auto_bound_cfg, "act_auto", "ObjB", "B1", preview=True, auto_write_ok=True
    )
    # Workflow-originated action with empty/auto-bound scope also succeeds
    await goal_runtime.authorize_object_scope(
        None,
        user,
        auto_bound_cfg,
        "act_auto",
        "ObjB",
        "B1",
        preview=False,
        auto_write_ok=True,
        allow_workflow_auto_scope=True,
    )

    # 3. User-pinned scope (no scopeAutoBound) MUST STILL block cross-object writes even in auto mode or workflow!
    user_pinned_cfg = {
        "mode": "auto",
        "scope": [{"objectType": "ObjA", "objectIds": ["A1"]}],
    }
    with pytest.raises(AppError) as exc_pinned:
        await goal_runtime.authorize_object_scope(
            None,
            user,
            user_pinned_cfg,
            "act_auto",
            "ObjB",
            "B1",
            preview=False,
            auto_write_ok=True,
            allow_workflow_auto_scope=True,
        )
    assert exc_pinned.value.code == "GOAL_WRITE_SCOPE"


@pytest.mark.asyncio
async def test_event_schema_uses_release_repo_latest_not_nonexistent_current(monkeypatch):
    from app.modules.qa import resource_catalog
    from app.modules.versioning.repo import ReleaseRepo

    assert hasattr(ReleaseRepo, "latest") and not hasattr(ReleaseRepo, "current")

    event_row = SimpleNamespace(code="EvtDemo", version="v2", obj_kind="ObjA")
    release = SimpleNamespace(
        snapshot={
            "eventTypes": {
                "EvtDemo": {
                    "version": "v2",
                    "payload": [{"api": "entity_id", "name": "目标", "type": "string"}],
                }
            }
        }
    )

    class _FakeSession:
        async def scalar(self, stmt):
            return event_row

    monkeypatch.setattr(resource_catalog, "definition", AsyncMock(return_value={"id": "EvtDemo"}))
    monkeypatch.setattr(ReleaseRepo, "latest", AsyncMock(return_value=release))

    schema = await goal_events.event_schema(_FakeSession(), _make_user(), "EvtDemo")
    assert schema["id"] == "EvtDemo"
    assert schema["version"] == "v2"
    assert schema["fields"] == {"entity_id": "string"}


@pytest.mark.asyncio
async def test_commit_goal_verify_unverifiable_does_not_raise_slice_keyerror(monkeypatch):
    from datetime import UTC, datetime

    now = datetime(2026, 11, 30, 8, 30, 0, tzinfo=UTC)
    monkeypatch.setattr(task_service, "now", lambda: now)
    monkeypatch.setattr(task_service, "actor", AsyncMock(return_value=_make_user()))
    monkeypatch.setattr(goal_runtime, "_refresh_goal_trace", AsyncMock(return_value=None))

    task = SimpleNamespace(
        id=99,
        code="QT-UNVER-1",
        state="running",
        goal_revision=1,
        expires_at=None,
        next_wake_at=None,
        error_code=None,
        error_message=None,
        context={
            "goalRuntime": {
                "mode": "auto",
                "deliverable": "business",
                "scope": [],
                "acceptance": None,
                "acceptanceLabels": {"root": "目标验收"},
                "eventRevision": 0,
            }
        },
    )
    step = SimpleNamespace(operation="goal_verify", kind="r1s003", params={})
    result = {"status": "unverifiable", "reason": "目标尚无验收条件", "state": {}, "eventRevision": 0}

    await goal_runtime.commit(None, task, step, result)
    assert task.state == "blocked"
    assert task.error_code == "GOAL_UNVERIFIABLE"
    assert "目标尚无验收条件" in (task.error_message or "")


