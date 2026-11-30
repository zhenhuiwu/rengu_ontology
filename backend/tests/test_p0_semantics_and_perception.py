"""Unit tests for P0 semantic enrichment, fast event discovery, connector list perception, and watchCriteria."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.modules.qa import goal_acceptance, goal_runtime
from app.modules.qa.goal_contracts import DECISION, Acceptance


def test_connector_acceptance_filter_count_and_exists_contract_validation():
    spec = Acceptance.model_validate(
        {
            "kind": "connector",
            "sysCode": "EXT-01",
            "opCode": "live_state",
            "extractPath": [
                "data",
                "entities",
                {"filter": {"camp": 2, "lon": {"op": "between", "value": [119.5, 122.5]}, "speed": {"op": "gt", "value": 0}}},
            ],
            "connectorMeasure": "count",
            "op": "gte",
            "expected": 1,
        }
    )
    dumped = spec.model_dump(mode="json", by_alias=True)
    assert dumped["connectorMeasure"] == "count"

    exists_spec = Acceptance.model_validate(
        {
            "kind": "connector",
            "sysCode": "EXT-01",
            "opCode": "live_state",
            "extractPath": ["data", "entities", {"filter": {"camp": 2}}],
            "connectorMeasure": "exists",
            "op": "eq",
            "expected": True,
        }
    )
    assert exists_spec.connector_measure == "exists"

    # Default value mode omits connectorMeasure to keep legacy digests stable.
    scalar_spec = Acceptance.model_validate(
        {
            "kind": "connector",
            "sysCode": "EXT-01",
            "opCode": "live_state",
            "extractPath": ["data", "entities", {"where": {"entityId": "1001"}}, "speed"],
            "op": "eq",
            "expected": 25,
        }
    )
    assert "connectorMeasure" not in scalar_spec.model_dump(mode="json", by_alias=True)


@pytest.mark.asyncio
async def test_connector_filter_handles_zero_one_and_many_matches_without_error():
    now = datetime(2026, 11, 30, 14, 0, tzinfo=UTC)
    payloads = [
        {"data": {"entities": [{"entityId": "1001", "camp": 1, "lon": 120.0, "lat": 23.0, "speed": 20}]}},
        {
            "data": {
                "entities": [
                    {"entityId": "1001", "camp": 1, "lon": 120.0, "lat": 23.0, "speed": 20},
                    {"entityId": "2001", "camp": 2, "lon": 120.8, "lat": 23.5, "speed": 12},
                    {"entityId": "2002", "camp": 2, "lon": 121.2, "lat": 24.0, "speed": 15},
                ]
            }
        },
    ]
    idx = {"i": 0}

    async def fake_read(kind, args):
        assert kind == "connector"
        return {"ok": True, "degraded": False, "complete": True, "observedAt": now.isoformat(), "data": payloads[idx["i"]]}

    spec = {
        "kind": "connector",
        "sysCode": "EXT-01",
        "opCode": "live_state",
        "extractPath": [
            "data",
            "entities",
            {
                "filter": {
                    "camp": 2,
                    "lon": {"op": "between", "value": [119.5, 122.5]},
                    "lat": {"op": "between", "value": [21.5, 25.5]},
                }
            },
        ],
        "connectorMeasure": "count",
        "op": "gte",
        "expected": 1,
    }

    # 0 matches -> pending (NOT unverifiable!)
    res0 = await goal_acceptance.evaluate(spec, {}, fake_read, now)
    assert res0["status"] == "pending"
    assert res0["actual"] == 0
    assert res0["evidence"]["matchedCount"] == 0

    # 2 matches -> satisfied with preview of matched entities
    idx["i"] = 1
    res2 = await goal_acceptance.evaluate(spec, {}, fake_read, now)
    assert res2["status"] == "satisfied"
    assert res2["actual"] == 2
    assert res2["evidence"]["matchedCount"] == 2
    assert len(res2["evidence"]["matchedPreview"]) == 2

    # exists mode -> True
    exists_spec = {**spec, "connectorMeasure": "exists", "op": "eq", "expected": True}
    res_ex = await goal_acceptance.evaluate(exists_spec, {}, fake_read, now)
    assert res_ex["status"] == "satisfied"
    assert res_ex["actual"] is True


@pytest.mark.asyncio
async def test_watch_criteria_prevents_partial_jitter_wakeup_and_wakes_plan_only_when_satisfied(monkeypatch):
    stamp = datetime(2026, 11, 30, 14, 0, tzinfo=UTC)
    monkeypatch.setattr(goal_runtime.task_service, "now", lambda: stamp)
    monkeypatch.setattr(goal_runtime.task_service, "actor", AsyncMock(return_value=None))
    monkeypatch.setattr(goal_runtime, "_refresh_goal_trace", AsyncMock())
    add = AsyncMock()
    monkeypatch.setattr(goal_runtime.task_service, "add_agent_step", add)

    watch = {
        "kind": "all",
        "children": [
            {"kind": "connector", "sysCode": "EXT-01", "opCode": "live_state", "extractPath": ["lon"], "op": "between", "expected": [119.5, 122.5]},
            {"kind": "connector", "sysCode": "EXT-01", "opCode": "live_state", "extractPath": ["lat"], "op": "between", "expected": [21.5, 25.5]},
        ],
    }
    decision = DECISION.validate_python(
        {
            "kind": "wait",
            "reason": "等待目标进入经纬度区域后再调整航速",
            "watchCriteria": watch,
            "pollIntervalSeconds": 20,
        }
    )
    assert decision.watch_criteria is not None

    config = {
        "watchCriteria": watch,
        "watchState": {},
        "deadline": (stamp + timedelta(hours=1)).isoformat(),
        "eventRevision": 1,
        "requestedDataPollIntervalSeconds": 20,
    }
    task = SimpleNamespace(
        context={"readOnlyConstraint": False, "goalRuntime": config},
        expires_at=stamp + timedelta(seconds=120),
        state="running",
        next_wake_at=None,
    )

    # Initial wait schedules goal_verify with watchingPrecondition=True on 20s interval
    await goal_runtime.wait_for_data(None, task, config, "等待进入目标区域")
    assert task.state == "waiting_action"
    assert task.next_wake_at == stamp + timedelta(seconds=20)
    assert add.await_args.args[2] == "goal_verify"
    assert add.await_args.args[3]["watchingPrecondition"] is True

    # Partial satisfaction (lon satisfied, lat pending -> overall pending): must NOT wake goal_plan!
    step1 = SimpleNamespace(kind="s1", goal_revision=1, operation="goal_verify", params=add.await_args.args[3])
    await goal_runtime.commit(
        None,
        task,
        step1,
        {
            "kind": "all",
            "status": "pending",
            "eventRevision": 1,
            "children": [
                {"kind": "connector", "status": "satisfied", "actual": 120.5},
                {"kind": "connector", "status": "pending", "actual": 18.0},
            ],
        },
    )
    assert task.state == "waiting_action"
    assert task.context["goalRuntime"]["phase"] == "waiting_data"
    assert "watchCriteria" in task.context["goalRuntime"]
    assert add.await_args.args[2] == "goal_verify"

    # Full satisfaction (both lon & lat satisfied): clears watchCriteria, stores lastWatchTriggered, wakes goal_plan!
    step2 = SimpleNamespace(kind="s2", goal_revision=1, operation="goal_verify", params=add.await_args.args[3])
    await goal_runtime.commit(
        None,
        task,
        step2,
        {
            "kind": "all",
            "status": "satisfied",
            "eventRevision": 1,
            "children": [
                {"kind": "connector", "status": "satisfied", "actual": 120.5},
                {"kind": "connector", "status": "satisfied", "actual": 23.0},
            ],
        },
    )
    rt = task.context["goalRuntime"]
    assert task.state == "queued"
    assert rt["phase"] == "planning"
    assert "watchCriteria" not in rt
    assert rt["lastWatchTriggered"]["result"]["status"] == "satisfied"
    assert add.await_args.args[2] == "goal_plan"


@pytest.mark.asyncio
async def test_task_worker_sweep_runs_goal_events_without_heavy_maintenance(monkeypatch):
    from contextlib import asynccontextmanager
    from app.modules.qa import goal_events, task_worker

    discover_mock = AsyncMock(return_value=0)
    maintain_mock = AsyncMock()
    monkeypatch.setattr(goal_events, "discover", discover_mock)
    monkeypatch.setattr(task_worker, "maintain_workspace", maintain_mock)

    class _FakeSession:
        async def commit(self):
            return None

        async def execute(self, *_args, **_kwargs):
            return []

    @asynccontextmanager
    async def _fake_scoped(_oid):
        yield _FakeSession()

    monkeypatch.setattr(task_worker, "scoped_sessions", lambda oid: lambda: _fake_scoped(oid))

    await task_worker.sweep(ontology_id=45, include_maintenance=False, include_events=True)
    discover_mock.assert_awaited_once()
    maintain_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_extract_subgraph_includes_enriched_rules_conditions_connectors_and_automations(monkeypatch):
    from app.modules.qa import ontology_subgraph

    fake_graph = {
        "objects": {
            "SimuRoomRuntime": {
                "id": "SimuRoomRuntime",
                "name": "推演运行房间",
                "api": "SimuRoomRuntime",
                "description": "房间运行态",
                "rowAccess": "all",
                "properties": [{"api": "status", "name": "运行状态", "type": "integer", "pk": False}],
            }
        },
        "relations": [],
        "interfaces": [],
        "metrics": [],
        "conditions": [
            {
                "id": "cond_room_running",
                "name": "推演房间处于运行中",
                "version": 1,
                "objectType": "SimuRoomRuntime",
                "description": "检查房间状态为1",
                "expression": {"kind": "field", "field": "status", "op": "eq", "value": 1},
            }
        ],
        "functions": [],
        "actions": [
            {
                "id": "ruoyi_simu_control",
                "name": "仿真推演控制",
                "version": "v1",
                "object": "SimuRoomRuntime",
                "desc": "控制推演暂停/继续",
                "params": [],
                "conds": [],
                "writeback": {},
                "policy": {"mode": "auto"},
            }
        ],
        "rules": [
            {
                "id": "R-004",
                "name": "战术武器发控与交战高危告警",
                "desc": "收到高危事件时触发告警",
                "version": 1,
                "object": "SimuRoomRuntime",
                "rowAccess": "all",
                "level": "高",
                "output": "告警",
                "trigger": "事件",
                "triggerEnabled": False,
                "eventId": "SimuTacticalEvent",
                "logic": "或",
                "expr": "eventClassify == 1",
                "conds": [{"field": "eventClassify", "op": "eq", "value": 1}],
                "actionType": "ruoyi_simu_control",
            }
        ],
        "events": [],
        "glossary": [],
        "phrases": [],
        "dimEnums": [],
        "synonyms": [],
        "certified": [],
        "preferredPaths": [],
        "connectors": [
            {
                "sysCode": "EXT-N01",
                "sysName": "RuoYi",
                "opCode": "room_live_state",
                "name": "房间实时态势",
                "description": "获取实时兵力态势",
                "protocol": "http_rest",
                "inputSchema": {"type": "object"},
                "outputSchema": {"type": "object", "properties": {"data": {"type": "object"}}},
                "boundObjectTypes": ["SimuRoomRuntime"],
            }
        ],
        "knowledgeGraphs": [],
        "timeseriesSources": [],
    }

    from app.modules.qa import entity_grounding
    monkeypatch.setattr(ontology_subgraph, "build_authorized_graph", AsyncMock(return_value=fake_graph))
    monkeypatch.setattr(entity_grounding, "ground_entities_in_question", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        ontology_subgraph,
        "_automation_references",
        AsyncMock(return_value=[{"id": "flow_1", "name": "处置流程", "version": 1, "inputs": [], "referenceOnly": True}]),
    )
    from app.modules.qa import semantic_retrieval
    monkeypatch.setattr(semantic_retrieval, "resolve_embedding_config", AsyncMock(return_value={}))
    monkeypatch.setattr(semantic_retrieval, "batch_hybrid_semantic_scores", AsyncMock(return_value={}))

    fake_session = SimpleNamespace(scalars=AsyncMock(), info={"ontology_id": 45})
    fake_user = SimpleNamespace(func={"rules": "view", "object-search": "view"}, event_allowlist=None)
    res = await ontology_subgraph.extract_subgraph(
        fake_session,
        fake_user,
        "查看推演运行房间告警规则与实时态势",
        include_rule_references=True,
    )
    sub = res["subgraph"]
    assert sub["ruleReferences"][0]["eventId"] == "SimuTacticalEvent"
    assert sub["ruleReferences"][0]["actionType"] == "ruoyi_simu_control"
    assert sub["ruleReferences"][0]["conditions"] == [{"field": "eventClassify", "op": "eq", "value": 1}]
    assert sub["conditions"][0]["expression"] == {"kind": "field", "field": "status", "op": "eq", "value": 1}
    assert sub["connectors"][0]["outputSchema"]["type"] == "object"
    assert sub["automations"][0]["id"] == "flow_1"
