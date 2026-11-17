"""Authored regressions for the production planning kernel. Execute only with user authorization."""
from copy import deepcopy
from unittest.mock import AsyncMock
import pytest
from pydantic import ValidationError
from app.modules.semantics.plan_validation import validate_grounded
from app.modules.semantics.scenario_validation import timeline
from app.modules.semantics.simulation_contract import Simulation
from app.modules.semantics import function_preview


def model(effects=(), **extra):
    writes = [{"objectType": e["objectType"], "objectId": e["objectId"], "fields": [e["field"]]} for e in effects]
    return {"preconditions": [], "lifecycle": [], "readSet": [], "writeSet": writes,
            "effects": list(effects), "unmodelled": [], "coverage": "declared_fields", **extra}


def step(id="change", depends=()):
    return {"id": id, "tool": "execute_action", "dependsOn": list(depends)}


def observed(type="Asset", id="A1", **values):
    return {"objectType": type, "objectId": id, "rows": [values],
            "fieldTypes": {key: "boolean" if isinstance(value, bool) else "string" for key, value in values.items()}}


def test_creation_is_hypothetical_and_changes_finite_collection_count():
    creation = {"objectType": "Asset", "objectId": "SIM-one", "values": {"phase": "ready"}, "fieldTypes": {"phase": "string"}}
    models = {"create": model(creations=[creation], writeSet=[{"objectType": "Asset", "objectId": "SIM-one", "fields": ["phase", "$exists"]}])}
    goal = {"expression": {"kind": "collection", "objectType": "Asset", "base": {"kind": "literal", "value": True},
            "match": {"kind": "field", "field": "phase", "value": "ready"}, "measure": "count", "op": "eq", "expected": 1}}
    before = deepcopy(models)
    result = validate_grounded([step("create")], models, [], goal)
    assert result["status"] == "valid", result
    assert result["steps"][0]["createdObjects"][0]["hypothetical"] is True
    assert result["steps"][0]["changes"][0]["before"] is None
    assert models == before


def test_relationship_move_uses_shared_text_identity_and_new_membership():
    scope = {"objectType": "Ticket", "objectId": "T1"}
    move = model([{**scope, "field": "assetId", "value": "A2"}])
    observations = [observed(code="A2", id="A2"), observed(type="Ticket", id="T1", assetId="A1")]
    goal = {"expression": {"kind": "grounded", "subject": {"objectType": "Asset", "objectId": "A2"},
        "expression": {"kind": "relation", "objectType": "Ticket", "rootField": "code", "targetField": "assetId",
            "match": {"kind": "literal", "value": True}, "measure": "count", "op": "eq", "expected": 1}}}
    assert validate_grounded([], {}, observations, goal)["status"] == "invalid"
    result = validate_grounded([step()], {"change": move}, observations, goal)
    assert result["status"] == "valid", result


def test_external_success_failure_and_unknown_are_all_reported():
    scope = {"objectType": "Asset", "objectId": "A1"}
    outcomes = [
        {"name": "完成", "result": "success", "effects": [{**scope, "field": "phase", "value": "done"}]},
        {"name": "失败", "result": "failure", "effects": []},
        {"name": "未知", "result": "unknown", "effects": []},
    ]
    action = model(coverage="scenario_model", outcomes=outcomes, externalWrite=True, simulation={"minDurationSeconds": 0, "maxDurationSeconds": 0},
                   writeSet=[{**scope, "fields": ["phase"]}])
    goal = {**scope, "expression": {"kind": "field", "field": "phase", "value": "done"}}
    result = validate_grounded([step()], {"change": action}, [observed(phase="ready")], goal)
    assert result["status"] == "conditional", result
    assert len(result["scenarios"]) == 3
    assert result["goalGuaranteedWithinModel"] is False
    assert "predictedGoal" not in result
    assert {s["outcomes"][0]["result"] for s in result["scenarios"]} == {"success", "failure", "unknown"}


def test_serial_runtime_timing_and_sustained_window_respect_deadline():
    steps = [step("first"), step("second", depends=("first",))]
    models = {key: model(simulation={"minDurationSeconds": 10, "maxDurationSeconds": 20}) for key in ("first", "second")}
    origin = "2026-11-16T00:00:00+00:00"
    result = timeline(steps, models, {"planningStart": origin, "holdSeconds": 15, "deadline": "2026-11-16T00:00:30+00:00"})
    assert result["valid"] is False
    result = timeline(steps, models, {"planningStart": origin, "holdSeconds": 15})
    assert result["earliestFinishSeconds"] == 35
    assert result["latestFinishSeconds"] == 55
    assert result["schedule"][1]["earliestStartSeconds"] == 10
    independent = timeline([step("first"), step("second")], models, {"planningStart": origin, "holdSeconds": 15})
    assert independent["earliestFinishSeconds"] == 25
    assert independent["schedule"][1]["earliestStartSeconds"] == 0


def test_external_contract_never_defaults_unknown_to_unchanged():
    with pytest.raises(ValidationError):
        Simulation.model_validate({"outcomes": [{"name": "未知", "result": "unknown", "effects": []}]})
    with pytest.raises(ValidationError):
        Simulation.model_validate({"minDurationSeconds": 20, "maxDurationSeconds": 10})


@pytest.mark.asyncio
async def test_pure_function_preview_uses_exact_published_code_without_execution_service(monkeypatch):
    snapshot = {"runtimeMode": "local", "name": "scale", "code": "def scale(x: int) -> int:\n    return x * 3", "timeoutS": 1}
    read = AsyncMock(return_value=snapshot)
    monkeypatch.setattr(function_preview, "version_snapshot", read)
    versions = []
    value = await function_preview.source_value(None, None, {"function": "F1", "version": "v2", "inputs": {"x": {"param": "amount"}}}, {"amount": 4}, versions)
    assert value == 12
    assert versions == [{"kind": "functions", "id": "F1", "version": "v2"}]
    read.return_value = {**snapshot, "runtimeMode": "remote_job", "remote": {"outputSchema": {"type": "integer"}}}
    with pytest.raises(ValueError, match="远程或异步"):
        await function_preview.source_value(None, None, {"function": "F1", "version": "v2", "inputs": {}}, {}, [])
    versions = []
    value = await function_preview.source_value(None, None, {"function": "F1", "version": "v2", "inputs": {}, "evidence": 9}, {}, versions)
    assert value == 9
    assert versions == [{"kind": "functions", "id": "F1", "version": "v2"}]


def test_workflow_time_follows_control_flow_and_published_spans():
    from types import SimpleNamespace
    from app.modules.semantics.workflow_time import parallel_of, repeated, walk

    def item(step_id, kind="action", **extra):
        return SimpleNamespace(id=step_id, kind=kind, next=extra.get("next"), otherwise=extra.get("otherwise"),
                               repeat_count=extra.get("repeat_count", 1), calls=extra.get("calls", []))

    serial = SimpleNamespace(steps=[item("a"), item("b")])
    spans = {"a": {"min": 10, "max": 20}, "b": {"min": 5, "max": 5}}
    result = walk(serial, spans)
    assert result["bounded"] is True
    assert result["minDurationSeconds"] == 15 and result["maxDurationSeconds"] == 25
    branch = SimpleNamespace(steps=[item("gate", "branch", next="left", otherwise="right"),
                                    item("left", next="__end__"), item("right", next="__end__")])
    result = walk(branch, {"left": {"min": 3, "max": 8}, "right": {"min": 1, "max": 2}})
    assert result["minDurationSeconds"] == 3 and result["maxDurationSeconds"] == 8
    assert "分支耗时取较长一侧" in result["risks"]
    missing = walk(serial, {"a": {"min": 1, "max": 1}, "b": {"reason": "函数步骤没有已发布耗时合同"}})
    assert missing["bounded"] is False and "函数步骤" in missing["reason"]
    child = {"bounded": True, "minDurationSeconds": 2, "maxDurationSeconds": 4}
    assert repeated(child, 3) == {"min": 6, "max": 12}
    assert "32" in repeated(child, 33)["reason"]
    assert parallel_of([child, {"bounded": True, "minDurationSeconds": 1, "maxDurationSeconds": 9}])["max"] == 9


@pytest.mark.asyncio
async def test_validation_timeout_stops_the_child_process():
    from app.modules.semantics.bounded_process import run_bounded, sleep_for

    assert await run_bounded(sleep_for, (0,), 15) == "done"
    with pytest.raises(TimeoutError):
        await run_bounded(sleep_for, (30,), 0.4)


def test_zero_denominator_remains_unverifiable():
    goal = {"expression": {"kind": "collection", "objectType": "Asset", "base": {"kind": "literal", "value": True},
                          "match": {"kind": "literal", "value": True}, "measure": "ratio", "op": "eq", "expected": 1}}
    assert validate_grounded([], {}, [], goal)["status"] == "unverifiable"



def test_future_step_output_reference_requires_the_dependency():
    from app.modules.qa.goal_contracts import Plan
    body = {"summary": "计算后更新", "acceptance": {"kind": "object", "objectType": "Asset", "objectId": "A1", "field": "phase", "expected": "done"},
        "steps": [{"id": "compute", "name": "计算", "tool": "invoke_function", "arguments": {}},
                  {"id": "apply", "name": "更新", "tool": "execute_action", "arguments": {"params": {"count": {"$plan": {"stepId": "compute", "path": ["output"]}}}}, "dependsOn": []}]}
    with pytest.raises(ValidationError):
        Plan.model_validate(body)
    body["steps"][1]["dependsOn"] = ["compute"]
    assert Plan.model_validate(body).steps[1].depends_on == ["compute"]


@pytest.mark.asyncio
async def test_execution_reference_uses_completed_real_evidence_not_the_preview():
    from types import SimpleNamespace
    from app.core.errors import AppError
    from app.modules.qa.goal_runtime import resolve_arguments
    task = SimpleNamespace(id=4, goal_revision=1, context={"goalRuntime": {"done": {}}})
    reference = {"$plan": {"stepId": "compute", "path": ["output"]}}
    with pytest.raises(AppError, match="前序步骤尚未完成"):
        await resolve_arguments(None, task, reference)
    predicted = await function_preview.arguments(None, task, reference, {"compute": {"output": 12}})
    assert predicted == 12
    task.context["goalRuntime"]["done"]["compute"] = "r1s004"
    session = SimpleNamespace(scalar=AsyncMock(return_value=SimpleNamespace(result={"output": 42})))
    actual = await resolve_arguments(session, task, reference)
    assert actual == 42



def test_creation_defaults_are_known_only_for_literal_database_defaults():
    from sqlalchemy import Boolean, Column, String, text
    from app.modules.semantics.planning_edits import default_value
    assert default_value(Column("archived", Boolean, nullable=False, server_default=text("false"))) is False
    assert default_value(Column("label", String(80), server_default=text("'O''Brien'::text"))) == "O'Brien"
    with pytest.raises(ValueError):
        default_value(Column("label", String(80), server_default=text("some_function()")))


def test_shared_creation_template_helper_does_not_move_the_invocation_decorator():
    from inspect import iscoroutinefunction, unwrap
    from app.modules.integration.action_edits import creation_values, business_edits
    assert not iscoroutinefunction(creation_values)
    assert unwrap(business_edits).__name__ == "business_edits"



def test_unknown_external_field_never_becomes_null_or_an_unchanged_value():
    scope = {"objectType": "Asset", "objectId": "A1"}
    action = model(outcomes=[
        {"name": "完成", "result": "success", "effects": [{**scope, "field": "phase", "value": "done"}]},
        {"name": "失败", "result": "failure", "effects": []},
        {"name": "未知", "result": "unknown", "effects": [{**scope, "field": "phase", "unknown": True}]},
    ], simulation={"minDurationSeconds": 0, "maxDurationSeconds": 0}, externalWrite=True,
        writeSet=[{**scope, "fields": ["phase"]}], coverage="scenario_model")
    result = validate_grounded([step()], {"change": action}, [observed(phase="ready")],
        {**scope, "expression": {"kind": "field", "field": "phase", "op": "isNull"}})
    unknown = next(s for s in result["scenarios"] if s["outcomes"][0]["result"] == "unknown")
    assert unknown["status"] == "unverifiable"


@pytest.mark.asyncio
async def test_window_wait_preserves_budget_and_the_queued_step(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from app.modules.qa import goal_runtime
    from app.modules.semantics import simulation_contract
    instant = datetime(2026, 11, 16, tzinfo=timezone.utc)
    config = {"plan": {"steps": [{"id": "apply", "tool": "execute_action", "arguments": {"id": "A1"}, "dependsOn": []}]},
              "done": {}, "deadline": (instant + timedelta(minutes=10)).isoformat()}
    task = SimpleNamespace(expires_at=instant + timedelta(seconds=300), context={"goalRuntime": config})
    monkeypatch.setattr(goal_runtime.task_service, "now", lambda: instant)
    enqueue = AsyncMock(); monkeypatch.setattr(goal_runtime, "enqueue_tool", enqueue)
    monkeypatch.setattr(goal_runtime, "resolve_arguments", AsyncMock(return_value={"id": "A1"}))
    monkeypatch.setattr(simulation_contract, "action_window", AsyncMock(return_value={"notBefore": instant + timedelta(seconds=60)}))
    await goal_runtime.advance(None, task, config)
    assert task.state == "waiting_action" and config["phase"] == "waiting_time_window"
    assert config["remainingSeconds"] == 300
    assert task.next_wake_at == instant + timedelta(seconds=60)
    assert enqueue.await_count == 1
    assert enqueue.await_args.kwargs["plan_step"] == "apply"



def test_an_idempotent_replay_does_not_create_a_second_object():
    creation = {"objectType": "Asset", "objectId": "SIM-one", "values": {"phase": "ready"}, "fieldTypes": {"phase": "string"}}
    models = {"create": model(creations=[creation]),
              "repeat": model(coverage="idempotent_replay", replayOf="create")}
    goal = {"expression": {"kind": "collection", "objectType": "Asset", "base": {"kind": "literal", "value": True},
            "match": {"kind": "literal", "value": True}, "measure": "count", "op": "eq", "expected": 2}}
    result = validate_grounded([step("create"), step("repeat", ["create"])], models, [], goal)
    assert result["status"] == "invalid"
