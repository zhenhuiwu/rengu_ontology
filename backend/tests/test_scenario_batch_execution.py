from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError
from app.modules.ontology_algebra import scenario_runs


@pytest.mark.asyncio
async def test_long_batch_advances_ready_branch_while_other_branch_waits(monkeypatch):
    steps = [{"id": f"s{index}", "state": "queued"} for index in range(12)]
    steps[0].update(state="waiting_confirmation", runId="original")
    steps[2]["dependsOn"] = []
    batch = SimpleNamespace(release_version="release", steps=steps)
    db = SimpleNamespace(flush=AsyncMock())
    repo = SimpleNamespace(latest_metadata=AsyncMock(return_value=SimpleNamespace(ver="release")))
    receipt = AsyncMock()
    monkeypatch.setattr(scenario_runs, "authorize_execution", lambda user: None)
    monkeypatch.setattr(scenario_runs, "require_workers_enabled", AsyncMock())
    monkeypatch.setattr(scenario_runs, "get_meta_catalog", AsyncMock())
    monkeypatch.setattr(scenario_runs, "service", lambda *args: object())
    monkeypatch.setattr(scenario_runs, "ReleaseRepo", lambda session: repo)
    monkeypatch.setattr(scenario_runs, "update_receipt", receipt)

    submitted = []

    async def submit(svc, scenario, row, batch_steps, step):
        submitted.append(step["id"])
        step.update(state="succeeded", runId=f"run-{step['id']}")

    monkeypatch.setattr(scenario_runs, "submit_step", submit)

    for _ in range(10):
        await scenario_runs.advance(db, None, batch, None)

    assert submitted == [f"s{index}" for index in range(2, 12)]
    assert batch.state == "waiting_confirmation"
    assert batch.steps[0]["runId"] == "original"
    assert batch.steps[1]["state"] == "queued"


def test_virtual_object_reference_waits_for_its_producer_even_on_independent_step():
    steps = [
        {"id": "create", "state": "unknown", "generatedIdentities": [{"objectId": "temporary"}]},
        {"id": "use", "state": "queued", "dependsOn": [], "params": {"items": ["temporary"]}},
        {"id": "separate", "state": "queued", "dependsOn": []},
    ]
    refs = scenario_runs.dependencies(steps)
    assert refs["use"] == ["create"]
    for step in steps:
        step["dependsOn"] = refs[step["id"]]
    assert scenario_runs.next_step(steps, {step["id"]: step for step in steps}) is steps[2]


def test_permission_loss_keeps_submitted_run_and_stops_unstarted_steps():
    batch = SimpleNamespace(steps=[
        {"id": "done", "state": "succeeded", "runId": "finished"},
        {"id": "sent", "state": "running", "runId": "original"},
        {"id": "later", "state": "queued"},
    ])
    scenario_runs.suspend_unavailable_actor(batch)
    assert batch.state == "unknown"
    assert batch.next_poll_at is None
    assert [step["state"] for step in batch.steps] == ["succeeded", "unknown", "blocked"]
    assert batch.steps[1]["runId"] == "original"


@pytest.mark.asyncio
async def test_transient_receipt_read_keeps_the_original_run_pollable():
    step = {"id": "a", "state": "running", "runId": "original"}
    svc = SimpleNamespace(get=AsyncMock(side_effect=AppError("暂时无法查询", status_code=503)))

    await scenario_runs.update_receipt(svc, step)

    assert step["state"] == "running" and step["runId"] == "original"
    assert step["code"] == "SCENARIO_RECEIPT_RETRY"


@pytest.mark.asyncio
async def test_batch_receipt_visibility_uses_one_scoped_lookup(monkeypatch):
    db = SimpleNamespace(scalars=AsyncMock(return_value=["visible"]))
    scope = AsyncMock()
    monkeypatch.setattr(scenario_runs, "scoped_instances", scope)
    scenario = SimpleNamespace(code="scenario")
    viewer = SimpleNamespace(func={"action-center": "view"})
    batch = SimpleNamespace(code="batch", scenario_version=1, state="running", created_at=datetime.now(UTC), steps=[
        {"id": "a", "state": "succeeded", "runId": "visible"},
        {"id": "b", "state": "unknown", "runId": "removed", "resolvedObjectId": "protected"},
    ])

    result = await scenario_runs.visible_batch_output(db, viewer, scenario, batch)

    scope.assert_awaited_once()
    db.scalars.assert_awaited_once()
    assert result["steps"][0]["runId"] == "visible"
    unavailable = result["steps"][1]
    assert unavailable["state"] == "receipt_unavailable"
    assert not {"runId", "resolvedObjectId"}.intersection(unavailable)
    assert batch.steps[1]["runId"] == "removed"
