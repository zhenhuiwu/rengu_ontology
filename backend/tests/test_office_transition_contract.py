"""Office planning reuses original transition and completion services over immutable observations."""

from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app.common.condition_values import combine
from app.core.clock import now
from app.modules.office import agent, service
from app.modules.semantics import engine, office_transition as module


def ticket(**changes):
    return {
        "id": "T1",
        "status": "open",
        "priority": "normal",
        "assignee": None,
        "assigneeEligible": False,
        "repairReport": "",
        "reportedBy": None,
        "acceptedBy": None,
        "acceptedAt": None,
        **changes,
    }


def goal(task_ticket):
    return NS(
        context={
            "goalRuntime": {
                "scope": [{"objectType": "office.asset", "objectIds": ["A1"]}],
                "officeTargets": {"A1": task_ticket},
            }
        }
    )


def step(identity, operation, *, assignee=None, priority="normal", dependencies=()):
    return {
        "id": identity,
        "tool": "office_operation",
        "arguments": {"assetId": "A1", "operation": operation, "assignee": assignee, "priority": priority},
        "dependsOn": list(dependencies),
    }


def truth(result, states):
    node = result["expression"]
    if node["kind"] == "not":
        return not truth({"expression": node["children"][0]}, states)
    values = []
    for child in node["children"]:
        subject = states[child["subject"]["objectId"]]
        values.append(
            engine.evaluate(
                child["expression"],
                {field: {"status": "observed", "value": value} for field, value in subject.items()},
            )["truth"]
        )
    return combine("all", values) == "true"


@pytest.mark.asyncio
async def test_ordered_steps_reuse_original_effects_and_keep_real_snapshot_unchanged(monkeypatch):
    observed = {
        "tickets": {"A1": None},
        "assets": [{"id": "A1"}],
        "complete": True,
        "observedAt": now().isoformat(),
        "sources": [],
    }
    original = deepcopy(observed)
    read = AsyncMock(return_value=observed)
    monkeypatch.setattr(service, "read_scope", read)
    monkeypatch.setattr(service, "members", AsyncMock(return_value=[{"id": "P1"}]))
    reserve = AsyncMock()
    steps = [
        step("open", "open_ticket"),
        step("assign", "assign_ticket", assignee="P1", dependencies=["open"]),
        step("priority", "raise_priority", priority="high", dependencies=["assign"]),
    ]
    result = await module.build(None, None, goal(None), steps, reserve_read=reserve)
    assert not result["issues"] and observed == original
    read.assert_awaited_once()
    reserve.assert_awaited_once()
    assert result["observations"][0]["rows"][0]["ticketExists"] is False
    projected = module.state(None)
    for planned in steps:
        model = result["models"][planned["id"]]
        expected_before = {
            item["field"]: item["value"] for item in model["preconditions"][0]["expression"]["children"]
        }
        assert expected_before == projected
        projected.update({effect["field"]: effect["value"] for effect in model["effects"]})
    assert (
        projected["status"] == "assigned" and projected["assignee"] == "P1" and projected["priorityRank"] == 2
    )
    assert truth(
        module.acceptance({"assetIds": ["A1"], "outcome": "assigned", "priority": "high", "assignee": "P1"}),
        {"A1": projected},
    )
    from app.modules.semantics.plan_validation import validate_grounded
    checked = validate_grounded(steps, result["models"], result["observations"],
        module.acceptance({"assetIds":["A1"],"outcome":"assigned","priority":"high","assignee":"P1"}))
    assert checked["status"] == "valid", checked


@pytest.mark.parametrize(
    "current",
    [
        None,
        ticket(),
        ticket(status="assigned", assignee="P1", assigneeEligible=True),
        ticket(status="cancelled", assignee="P1", assigneeEligible=True),
        ticket(
            status="closed",
            assignee="P1",
            repairReport="done",
            reportedBy="P1",
            acceptedBy="P2",
            acceptedAt="time",
        ),
        ticket(status="closed", assignee="P1", repairReport="done", acceptedBy="P2", acceptedAt="time"),
    ],
)
@pytest.mark.parametrize("outcome", ["exists", "assigned", "closed"])
def test_synthetic_acceptance_matches_original_business_acceptance(current, outcome):
    node = {
        "kind": "office_ticket",
        "assetIds": ["A1"],
        "outcome": outcome,
        "priority": "normal",
        "assignee": None,
    }
    if outcome == "exists":
        expected = bool(
            current
            and current["status"] != "cancelled"
            and service.PRIORITY[current["priority"]] >= service.PRIORITY["normal"]
        )
    else:
        expected = (
            agent.acceptance(
                {
                    "assetIds": ["A1"],
                    "outcome": outcome,
                    "preferredAssignee": None,
                    "plan": {"priority": "normal", "steps": []},
                },
                {"tickets": {"A1": current}, "observedAt": "now"},
            )["status"]
            == "achieved"
        )
    assert truth(module.acceptance(node), {"A1": module.state(current)}) == expected
    assert truth(module.acceptance({**node, "op": "ne"}), {"A1": module.state(current)}) is not expected


@pytest.mark.asyncio
async def test_close_waits_for_real_feedback_and_assign_checks_current_members(monkeypatch):
    observed = {
        "tickets": {"A1": ticket(status="in_progress", assignee="P1", assigneeEligible=True)},
        "complete": True,
        "observedAt": now().isoformat(),
        "sources": [],
    }
    monkeypatch.setattr(service, "read_scope", AsyncMock(return_value=observed))
    monkeypatch.setattr(service, "members", AsyncMock(return_value=[]))
    result = await module.build(None, None, goal("T1"), [step("close", "close_ticket")])
    assert result["models"]["close"]["unmodelled"][0]["waitForHuman"] is True
    assert result["models"]["close"]["effects"] == [] and not result["issues"]
    result = await module.build(None, None, goal("T1"), [step("assign", "assign_ticket", assignee="P1")])
    assert result["issues"][0]["code"] == "OFFICE_ASSIGNEE_INVALID"


@pytest.mark.asyncio
async def test_invalid_transition_and_partial_evidence_are_not_valid_plans(monkeypatch):
    observed = {
        "tickets": {"A1": ticket(status="closed")},
        "complete": True,
        "observedAt": now().isoformat(),
        "sources": [],
    }
    monkeypatch.setattr(service, "read_scope", AsyncMock(return_value=observed))
    result = await module.build(None, None, goal("T1"), [step("raise", "raise_priority", priority="high")])
    assert result["issues"] and result["models"] == {}
    observed["complete"] = False
    with pytest.raises(ValueError, match="完整"):
        await module.build(None, None, goal("T1"), [], asset_ids=["A1"])
