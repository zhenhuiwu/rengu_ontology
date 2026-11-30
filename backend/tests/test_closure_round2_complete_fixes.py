"""Regression tests for Round-2 complete platform closure (6 generic gaps):
1. List-valued `$connector` passthrough (`connectorMeasure="list"` + `fields`) for `kind="function"`.
2. `workbench_service.parse()` `approvalRequired` guard against post-action verification phrases.
3. Shared `goal_events.validate_event_trigger()` early `filters`/`businessKey` prefix validation in `goal_tools.validate_call()`.
4. `retire_goal_trigger` & `list_trigger_receipts` tools + retirement `kind="trigger"` verification.
5. Sub-minute `intervalSeconds` schedule triggers (`15..3600s`) + autonomous goal in-app notifications (`source_kind="goal"`).
6. First-turn read-only `candidateObjectsLiveState` prefetch when natural-language goal starts with empty `scope`.
"""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.core.errors import AppError, Conflict
from app.modules.qa import (
    goal_acceptance,
    goal_events,
    goal_reads,
    goal_runtime,
    goal_tools,
    task_service,
    workbench_service,
)
from app.modules.qa.goal_contracts import Acceptance, TriggerInput


def _make_user():
    return SimpleNamespace(
        id="U010001",
        name="管理员",
        ontology_id=45,
        ontology_role="owner",
        is_service_account=False,
        func={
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


def _make_settings(*, auto_write=True):
    return SimpleNamespace(
        enabled=True,
        domain="general",
        is_virtual=not auto_write,
        auto_write_allowed=auto_write,
        definition={
            "domain": "general",
            "enabled": True,
            "actions": ["act_a"],
            "automations": ["flow_a"],
            "rules": ["R-001"],
            "writableObjects": ["ObjA"],
            "explicitlyConfigured": auto_write,
            "autoWriteAllowed": auto_write,
        },
    )


@pytest.mark.asyncio
async def test_function_acceptance_supports_list_valued_connector_passthrough_with_fields(monkeypatch):
    from app.core import schema_probe
    from app.modules.integration import protocol_transports
    from app.modules.machine import router as machine_router
    from app.modules.qa import readonly

    # 1. Contract validation: fields requires connectorMeasure="list"
    with pytest.raises(ValidationError):
        Acceptance.model_validate(
            {
                "kind": "function",
                "functionId": "FN-MIN-DIST",
                "functionVersion": "v1",
                "inputs": {
                    "targets": {
                        "$connector": {
                            "sysCode": "EXT-01",
                            "opCode": "live",
                            "extractPath": ["data", "entities"],
                            "connectorMeasure": "value",
                            "fields": ["id", "lon"],
                        }
                    }
                },
                "op": "lt",
                "expected": 10,
            }
        )

    now = datetime(2026, 11, 30, 9, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(task_service, "now", lambda: now)

    class _DummyCtx:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(readonly, "shared_local_reads", lambda session: _DummyCtx())
    monkeypatch.setattr(schema_probe, "relation_exists", AsyncMock(return_value=True))
    monkeypatch.setattr("app.common.ontology.require_ontology_id", lambda session: 45)

    sys_row = SimpleNamespace(id=1, code="EXT-01", name="外部实时源")
    op_row = SimpleNamespace(id=2, code="live", name="实时态势", purpose="fetch", status="active")

    class _FakeSession:
        def __init__(self):
            self.info = {}
            self._calls = 0

        async def scalar(self, stmt):
            self._calls += 1
            return sys_row if self._calls % 2 == 1 else op_row

    conn_mock = AsyncMock(
        return_value={
            "ok": True,
            "degraded": False,
            "fromCache": False,
            "protocol": "http",
            "fetchedAt": now.isoformat(),
            "data": {
                "entities": [
                    {"entityId": "1001", "camp": 1, "lon": 114.2, "lat": 16.4, "trail": [[1, 2]] * 50},
                    {"entityId": "2001", "camp": 2, "lon": 114.3, "lat": 16.45, "trail": [[3, 4]] * 50},
                    {"entityId": "2002", "camp": 2, "lon": 115.0, "lat": 17.0, "trail": [[5, 6]] * 50},
                ]
            },
        }
    )
    monkeypatch.setattr(protocol_transports, "execute_connector_operation", conn_mock)
    fn_mock = AsyncMock(return_value={"ok": True, "invocationId": "FI-LIST-1", "output": {"minDistanceNm": 6.4}})
    monkeypatch.setattr(machine_router, "function_invoke", fn_mock)

    criteria = {
        "kind": "function",
        "functionId": "FN-MIN-DIST",
        "functionVersion": "v1",
        "inputs": {
            "origin_lon": {
                "$connector": {
                    "sysCode": "EXT-01",
                    "opCode": "live",
                    "inputs": {"roomId": 88001},
                    "extractPath": ["data", "entities", {"where": {"entityId": "1001"}}, "lon"],
                }
            },
            "targets": {
                "$connector": {
                    "sysCode": "EXT-01",
                    "opCode": "live",
                    "inputs": {"roomId": 88001},
                    "extractPath": ["data", "entities", {"filter": {"camp": 2}}],
                    "connectorMeasure": "list",
                    "fields": ["entityId", "lon", "lat"],
                }
            },
        },
        "extractPath": ["minDistanceNm"],
        "op": "lt",
        "expected": 10,
    }
    task = SimpleNamespace(code="QT-LIST-1", context={"goalRuntime": {"acceptance": criteria, "scope": []}})
    res = await goal_runtime.verify(_FakeSession(), _make_user(), task)

    assert res["status"] == "satisfied"
    assert res["actual"] == 6.4
    assert conn_mock.await_count == 1  # Deduplicated across scalar + list refs
    invoked_inputs = fn_mock.await_args.args[1].input
    assert invoked_inputs["origin_lon"] == 114.2
    assert invoked_inputs["targets"] == [
        {"entityId": "2001", "lon": 114.3, "lat": 16.45},
        {"entityId": "2002", "lon": 115.0, "lat": 17.0},
    ]


def test_workbench_parse_clears_false_approval_required_on_post_verification_quotes():
    msg_verify = "请帮我创建一个持续哨兵事件触发器，并用触发器验收确认它已启用生效。"
    raw_verify = json.dumps(
        {
            "kind": "start_task",
            "approvalRequired": True,
            "evidenceQuote": "并用触发器验收确认它已启用生效",
        },
        ensure_ascii=False,
    )
    decision_verify = workbench_service.parse(raw_verify, msg_verify, None, None)
    assert decision_verify.kind == "start_task"
    assert decision_verify.approval_required is False

    # Genuine pre-execution approval MUST still remain True
    msg_pre = "请帮我创建一个持续哨兵事件触发器，执行前先让我审批确认后再落库。"
    raw_pre = json.dumps(
        {
            "kind": "start_task",
            "approvalRequired": True,
            "evidenceQuote": "执行前先让我审批确认后再落库",
        },
        ensure_ascii=False,
    )
    decision_pre = workbench_service.parse(raw_pre, msg_pre, None, None)
    assert decision_pre.approval_required is True


@pytest.mark.asyncio
async def test_save_goal_trigger_validates_filters_prefix_early_in_validate_call(monkeypatch):
    monkeypatch.setattr(
        goal_events,
        "event_schema",
        AsyncMock(
            return_value={
                "id": "EvtTrack",
                "native": False,
                "object": "Room",
                "fields": {"platform_side": "字符串", "room_id": "整数"},
            }
        ),
    )
    base = {
        "kind": "event",
        "name": "蓝方监测哨兵",
        "enabled": True,
        "eventType": "EvtTrack",
        "businessKey": "objectId",
        "template": {
            "goal": "核查 ${objectId}",
            "mode": "auto",
            "deliverable": "report",
            "scope": [],
        },
    }

    # Missing payload. prefix fails fast in validate_call with actionable guidance
    with pytest.raises(AppError) as exc:
        await goal_tools.validate_call(
            None, _make_user(), "save_goal_trigger", {**base, "filters": {"platform_side": "blue"}}
        )
    assert exc.value.code == "GOAL_TEMPLATE_INVALID"
    assert "payload.platform_side" in exc.value.message

    # Proper payload. prefix passes cleanly
    await goal_tools.validate_call(
        None,
        _make_user(),
        "save_goal_trigger",
        {**base, "filters": {"payload.platform_side": "blue", "payload.room_id": 88001}},
    )


@pytest.mark.asyncio
async def test_retire_goal_trigger_and_list_trigger_receipts_tools(monkeypatch):
    now = datetime(2026, 11, 30, 9, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(task_service, "now", lambda: now)

    assert "list_trigger_receipts" in goal_tools.READ_TOOLS
    assert "retire_goal_trigger" in goal_tools.WRITE_TOOLS
    names = {item["name"] for item in goal_tools.specs()}
    assert {"list_trigger_receipts", "retire_goal_trigger"} <= names

    # validate_call checks ownership & version conflict on retire_goal_trigger
    active_row = SimpleNamespace(code="GT-001", lock_version=2, retired_at=None)
    monkeypatch.setattr(goal_events, "own", AsyncMock(return_value=active_row))
    await goal_tools.validate_call(None, _make_user(), "retire_goal_trigger", {"code": "GT-001", "version": 2})

    with pytest.raises(AppError) as exc_ver:
        await goal_tools.validate_call(None, _make_user(), "retire_goal_trigger", {"code": "GT-001", "version": 1})
    assert exc_ver.value.code == "VERSION_CONFLICT"

    # authorize_write allows retire_goal_trigger without object scope
    monkeypatch.setattr(goal_runtime, "profile", AsyncMock(return_value=_make_settings(auto_write=True)))
    monkeypatch.setattr(goal_runtime, "require_workers_enabled", AsyncMock(return_value=None))
    monkeypatch.setattr(task_service, "explicit_read_only", lambda task: False)
    task = SimpleNamespace(
        code="QT-RET-1",
        state="running",
        context={
            "goalRuntime": {
                "mode": "auto",
                "deliverable": "business",
                "scope": [],
                "acceptance": {"kind": "trigger", "triggerCode": "GT-001", "op": "eq", "expected": False},
            }
        },
    )
    await goal_runtime.authorize_write(
        None, _make_user(), task, "retire_goal_trigger", {"code": "GT-001", "version": 2}, preview=False
    )

    # Retirement summary renders dedicated Chinese text
    eval_res = await goal_acceptance.evaluate(
        {"kind": "trigger", "triggerCode": "GT-001", "op": "eq", "expected": False},
        {},
        AsyncMock(
            return_value={
                "enabled": False,
                "exists": False,
                "retired": True,
                "trigger": None,
                "complete": True,
                "observedAt": now.isoformat(),
            }
        ),
        now,
    )
    assert eval_res["status"] == "satisfied"
    assert "已停用并归档" in goal_acceptance.success_summary(eval_res, {"root": "持续监测触发器「测试哨兵」未启用"})


@pytest.mark.asyncio
async def test_sub_minute_interval_schedule_trigger_validation_and_discovery(monkeypatch):
    tpl = {"goal": "巡检实时态势", "mode": "auto", "deliverable": "report", "scope": []}

    # Accepts intervalSeconds without cron
    trig = TriggerInput.model_validate(
        {"kind": "schedule", "name": "20秒周期哨兵", "intervalSeconds": 20, "template": tpl}
    )
    assert trig.interval_seconds == 20 and trig.cron is None

    # Rejects both cron and intervalSeconds
    with pytest.raises(ValidationError):
        TriggerInput.model_validate(
            {"kind": "schedule", "name": "冲突哨兵", "cron": "*/5 * * * *", "intervalSeconds": 20, "template": tpl}
        )

    # Rejects intervalSeconds < 15
    with pytest.raises(ValidationError):
        TriggerInput.model_validate(
            {"kind": "schedule", "name": "过快哨兵", "intervalSeconds": 5, "template": tpl}
        )

    # Rejects intervalSeconds on event trigger
    with pytest.raises(ValidationError):
        TriggerInput.model_validate(
            {"kind": "event", "name": "事件错误", "eventType": "EvtA", "intervalSeconds": 30, "template": tpl}
        )

    # discover_schedules advances intervalSeconds trigger cleanly
    now = datetime(2026, 11, 30, 9, 0, 30, tzinfo=UTC)
    monkeypatch.setattr(task_service, "now", lambda: now)
    binding = SimpleNamespace(
        id=11,
        code="GT-INT-1",
        name="20秒周期哨兵",
        enabled=True,
        retired_at=None,
        definition={"kind": "schedule", "intervalSeconds": 20, "timezone": "Asia/Shanghai", "template": tpl},
        contract={"kind": "schedule", "intervalSeconds": 20, "nextAt": (now - timedelta(seconds=2)).isoformat()},
        last_error=None,
    )

    class _FakeSession:
        async def scalar(self, stmt):
            return binding

    proc_mock = AsyncMock()
    monkeypatch.setattr(goal_events, "_process_schedule", proc_mock)
    ran = await goal_events.discover_schedules(_FakeSession(), [binding])
    assert ran == 1
    assert proc_mock.await_count == 1
    assert binding.contract["nextAt"] == (now + timedelta(seconds=20)).isoformat()


@pytest.mark.asyncio
async def test_first_turn_candidate_live_state_prefetch_extracts_tokens_and_stays_read_only(monkeypatch):
    tokens = goal_runtime._extract_candidate_live_tokens(
        "请核查 88001 房间里「直-9C反潜直升机01」和 172号052D驱逐舰 的最新状态"
    )
    assert "直-9C反潜直升机01" in tokens
    assert "172号052D驱逐舰" in tokens
    assert "88001" in tokens

    class _Nested:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *args):
            return False

    class _FakeSession:
        def begin_nested(self):
            return _Nested()

    calls = []

    async def _fake_objects(session, user, args):
        calls.append(args)
        if args["objectType"] == "SimuRoomRuntime" and args.get("kw") == "88001":
            return {"rows": [{"id": "RM-88001", "room_id": 88001, "status": 1}]}
        return {"rows": []}

    monkeypatch.setattr(goal_reads, "objects", _fake_objects)
    subgraph = {
        "objects": [
            {"id": "SimuRoomRuntime", "name": "推演运行房间", "rowAccess": "all", "bound": True},
        ]
    }
    found = await goal_runtime._prefetch_candidate_live_state(
        _FakeSession(), _make_user(), "检查 88001 房间状态", subgraph
    )
    assert len(found) == 1
    assert found[0]["objectType"] == "SimuRoomRuntime"
    assert found[0]["readOnlyPreview"] is True
    assert found[0]["rows"][0]["id"] == "RM-88001"
    assert len(calls) <= 3


@pytest.mark.asyncio
async def test_post_write_wait_stall_detection_wakes_planner_and_blocks_repeated_wait(monkeypatch):
    now = datetime(2026, 11, 30, 10, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(task_service, "now", lambda: now)
    monkeypatch.setattr(task_service, "actor", AsyncMock(return_value=_make_user()))
    enqueued: list[tuple[str, dict]] = []

    async def _fake_add_step(session, task, op, params=None):
        enqueued.append((op, dict(params or {})))
        return SimpleNamespace(kind=f"s{len(enqueued)}", operation=op, params=params or {})

    monkeypatch.setattr(task_service, "add_agent_step", _fake_add_step)
    monkeypatch.setattr(goal_runtime, "_refresh_goal_trace", AsyncMock())
    monkeypatch.setattr(goal_runtime, "data_wait_due_at", AsyncMock(return_value=now + timedelta(seconds=30)))
    monkeypatch.setattr(goal_runtime, "prepare_acceptance", AsyncMock(return_value={}))

    from app.modules.qa import goal_requirements
    monkeypatch.setattr(goal_requirements, "require_complete", AsyncMock(return_value=[]))

    base_config = {
        "mode": "auto",
        "deliverable": "business",
        "scope": [{"objectType": "SimuRoomRuntime", "objectIds": ["RM-88001"]}],
        "deadline": (now + timedelta(minutes=30)).isoformat(),
        "acceptance": {
            "kind": "all",
            "children": [
                {"kind": "connector", "sysCode": "EXT-N01", "opCode": "room_live_state", "inputs": {"roomId": 88001}, "extractPath": ["data", "entities", {"where": {"entityId": "1001"}}, "speed"], "op": "eq", "expected": 20},
                {"kind": "connector", "sysCode": "EXT-N01", "opCode": "room_live_state", "inputs": {"roomId": 88001}, "extractPath": ["data", "entities", {"where": {"entityId": "1002"}}, "speed"], "op": "eq", "expected": 20},
            ],
        },
        "hasCompletedWrite": True,
        "eventRevision": 0,
        "waitReason": "等待航速生效",
    }

    def _verify_result(s1: float, s2: float):
        return {
            "kind": "all",
            "status": "pending",
            "children": [
                {"kind": "connector", "status": "pending", "actual": s1, "expected": 20},
                {"kind": "connector", "status": "pending", "actual": s2, "expected": 20},
            ],
            "state": {},
            "eventRevision": 0,
        }

    # Verify _pending_leaf_values collects only non-satisfied leaves
    leaves = goal_runtime._pending_leaf_values(
        {
            "kind": "all",
            "status": "pending",
            "children": [
                {"kind": "connector", "status": "satisfied", "actual": 55, "expected": 55},
                {"kind": "connector", "status": "pending", "actual": 18.0, "expected": 20},
            ],
        }
    )
    assert len(leaves) == 1 and leaves[0]["actual"] == 18.0

    task = SimpleNamespace(
        id=1,
        code="QT-STALL-1",
        goal="两舰转向并设为20节",
        goal_revision=1,
        state="running",
        next_wake_at=None,
        error_code=None,
        error_message=None,
        context={"goalRuntime": dict(base_config)},
    )
    step = SimpleNamespace(
        kind="r1s015",
        operation="goal_verify",
        params={"monitoringData": True, "waitAtEventRevision": 0},
    )

    # Poll 1: records initial stalled baseline (waitStallCount == 1), continues polling
    await goal_runtime.commit(None, task, step, _verify_result(18.0, 16.0))
    cfg = task.context["goalRuntime"]
    assert task.state == "waiting_action"
    assert cfg["phase"] == "waiting_data"
    assert cfg["waitStallCount"] == 1
    assert enqueued[-1][0] == "goal_verify"

    # Poll 2: value changes (progress!) -> waitStallCount resets to 1, continues polling
    await goal_runtime.commit(None, task, step, _verify_result(19.0, 16.0))
    cfg = task.context["goalRuntime"]
    assert task.state == "waiting_action"
    assert cfg["waitStallCount"] == 1
    assert cfg["lastWaitValues"][0]["actual"] == 19.0

    # Poll 3: identical unchanged value -> waitStallCount hits 2 -> wakes goal_plan with GOAL_WAIT_NO_PROGRESS
    await goal_runtime.commit(None, task, step, _verify_result(19.0, 16.0))
    cfg = task.context["goalRuntime"]
    assert task.state == "queued"
    assert cfg["phase"] == "planning"
    assert cfg["lastIssue"]["code"] == "GOAL_WAIT_NO_PROGRESS"
    assert "waitStallCount" not in cfg and "lastWaitValues" not in cfg
    assert enqueued[-1][0] == "goal_plan"

    # Planner immediately trying wait again without watchCriteria is rejected with GOAL_WAIT_NO_PROGRESS
    plan_step = SimpleNamespace(kind="r1s018", operation="goal_plan", params={})
    with pytest.raises(Conflict) as exc_wait:
        await goal_runtime.commit(
            None,
            task,
            plan_step,
            {"decision": {"kind": "wait", "reason": "再等等"}, "eventRevision": 0},
        )
    assert exc_wait.value.code == "GOAL_WAIT_NO_PROGRESS"

    # Pure read-only monitor is NEVER interrupted even on repeated identical polls
    ro_task = SimpleNamespace(
        id=2,
        code="QT-RO-MON",
        goal="监控状态变化",
        goal_revision=1,
        state="running",
        next_wake_at=None,
        error_code=None,
        error_message=None,
        context={"readOnlyConstraint": True, "goalRuntime": {**base_config, "hasCompletedWrite": True}},
    )
    for _ in range(3):
        await goal_runtime.commit(None, ro_task, step, _verify_result(18.0, 16.0))
        assert ro_task.context["goalRuntime"]["phase"] == "waiting_data"
        assert "lastIssue" not in ro_task.context["goalRuntime"]


@pytest.mark.asyncio
async def test_has_completed_write_flag_on_sync_and_async_writes(monkeypatch):
    now = datetime(2026, 11, 30, 10, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(task_service, "now", lambda: now)
    monkeypatch.setattr(task_service, "actor", AsyncMock(return_value=_make_user()))
    monkeypatch.setattr(task_service, "add_agent_step", AsyncMock())
    monkeypatch.setattr(goal_runtime, "_refresh_goal_trace", AsyncMock())
    monkeypatch.setattr(goal_runtime, "remember_tool", AsyncMock())
    monkeypatch.setattr(goal_runtime, "is_write", AsyncMock(return_value=True))
    monkeypatch.setattr(goal_runtime, "advance", AsyncMock())
    monkeypatch.setattr(goal_runtime, "enqueue_tool", AsyncMock())

    # 1. Sync write in goal_tool sets hasCompletedWrite=True and clears GOAL_WAIT_NO_PROGRESS
    t1 = SimpleNamespace(
        id=10,
        code="QT-W1",
        goal_revision=1,
        state="running",
        next_wake_at=None,
        error_code=None,
        error_message=None,
        context={
            "goalRuntime": {
                "mode": "auto",
                "scope": [],
                "done": {},
                "lastIssue": {"code": "GOAL_WAIT_NO_PROGRESS", "message": "old"},
                "waitStallCount": 1,
            }
        },
    )
    s1 = SimpleNamespace(
        kind="r1s003",
        operation="goal_tool",
        params={"tool": "execute_action", "arguments": {"id": "act1"}, "operationKey": "k1", "planStepId": "p1"},
    )
    await goal_runtime.commit(None, t1, s1, {"ok": True})
    assert t1.context["goalRuntime"]["hasCompletedWrite"] is True
    assert "lastIssue" not in t1.context["goalRuntime"]

    # 2. Async goal_wait with deferred=True does NOT set hasCompletedWrite yet
    t2 = SimpleNamespace(
        id=11,
        code="QT-W2",
        goal_revision=1,
        state="running",
        next_wake_at=None,
        error_code=None,
        error_message=None,
        context={
            "goalRuntime": {
                "mode": "auto",
                "scope": [],
                "done": {},
                "waiting": {"tool": "execute_action", "arguments": {"id": "act1"}, "deferred": True, "planStepId": "p1"},
            }
        },
    )
    s2 = SimpleNamespace(kind="r1s004", operation="goal_wait", params={})
    await goal_runtime.commit(None, t2, s2, {"status": "succeeded"})
    assert t2.context["goalRuntime"].get("hasCompletedWrite") is not True

    # 3. Async goal_wait with deferred=False and succeeded sets hasCompletedWrite=True
    t2.context["goalRuntime"]["waiting"] = {
        "tool": "execute_action",
        "arguments": {"id": "act1"},
        "deferred": False,
        "planStepId": "p1",
    }
    await goal_runtime.commit(None, t2, s2, {"status": "succeeded"})
    assert t2.context["goalRuntime"]["hasCompletedWrite"] is True


def test_sandbox_turn_and_speed_reject_ignored_params_and_package_contract_synced():
    repo_root = Path(__file__).resolve().parents[2]
    sandbox_path = repo_root / "scripts" / "ruoyi_sim_sandbox.py"
    spec = importlib.util.spec_from_file_location("ruoyi_sim_sandbox_test_mod", sandbox_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    st = mod.SimSandboxState()
    st.rooms[88001] = {
        "roomId": 88001,
        "roomRecordId": "RM-88001",
        "simTimeMs": 1000,
        "running": True,
        "paused": False,
        "status": 1,
        "timeScale": 1.0,
        "seq": 0,
        "esFrames": [],
        "entities": {
            "1001": {"entityId": "1001", "name": "172号052D驱逐舰", "camp": 1, "lon": 120.0, "lat": 24.0, "alt": 0.0, "angle": 85.0, "speed": 18.0, "isDel": False},
            "1002": {"entityId": "1002", "name": "571号054A护卫舰", "camp": 1, "lon": 120.1, "lat": 24.1, "alt": 0.0, "angle": 90.0, "speed": 16.0, "isDel": False},
        },
    }

    # turn + speed must fail loudly (not silently drop speed)
    with pytest.raises(ValueError, match="maneuver"):
        st.do_turn({"roomId": 88001, "entityId": "1001", "direction": 55, "speed": 20})
    assert st.rooms[88001]["entities"]["1001"]["angle"] == 85.0
    assert st.rooms[88001]["entities"]["1001"]["speed"] == 18.0

    # speed + direction must fail loudly
    with pytest.raises(ValueError, match="maneuver"):
        st.do_speed({"roomId": 88001, "entityId": "1001", "speed": 20, "direction": 55})

    # batch_control with turn+speed fails whole batch loudly with actionable guidance
    with pytest.raises(ValueError, match="maneuver"):
        st.do_batch_control({
            "roomId": 88001,
            "commandsJson": json.dumps([
                {"entityId": "1001", "action": "turn", "direction": 55, "speed": 20},
                {"entityId": "1002", "action": "turn", "direction": 120, "speed": 20},
            ]),
        })

    # batch_control with action='maneuver' updates both direction and speed atomically
    res = st.do_batch_control({
        "roomId": 88001,
        "commandsJson": json.dumps([
            {"entityId": "1001", "action": "maneuver", "direction": 55, "speed": 20},
            {"entityId": "1002", "action": "maneuver", "direction": 120, "speed": 20},
        ]),
    })
    assert res["succeeded"] == 2 and res["failed"] == 0
    assert st.rooms[88001]["entities"]["1001"]["angle"] == 55.0
    assert st.rooms[88001]["entities"]["1001"]["speed"] == 20.0
    assert st.rooms[88001]["entities"]["1002"]["angle"] == 120.0
    assert st.rooms[88001]["entities"]["1002"]["speed"] == 20.0

    # Package JSON reflects clarified ruoyi_batch_control contract and <=64-char param name with empty rule
    pkg = json.loads((repo_root / "docs" / "ruoyi-simulation-ontology-package.v2.json").read_text(encoding="utf-8"))
    batch_node = pkg["nodes"]["action/ruoyi_batch_control"]["draft"]
    assert "action='maneuver'" in batch_node["desc"]
    assert "action='turn'" in batch_node["desc"]
    assert "释浮标" not in batch_node["desc"] and "释无人机" not in batch_node["desc"]
    cmd_param = next(p for p in batch_node["params"] if p["api"] == "commandsJson")
    assert len(cmd_param["name"]) <= 64
    assert not cmd_param.get("rule")
