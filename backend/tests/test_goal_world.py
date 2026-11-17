"""Decision-kernel checks supplement the live UI acceptance; they do not replace it."""

from copy import deepcopy

import pytest

from app.core.errors import AppError
from app.modules.office.service import operation_effect, operation_satisfied
from app.modules.qa.goal_world import after_receipt, summarize, verification_reads


def test_unknown_observation_never_becomes_false_and_changes_preserve_evidence_truth():
    criterion = {"kind": "metric", "metric": "count", "version": "v1", "expected": 0}
    unknown = summarize(
        {"status": "unverifiable", "actual": None, "reason": "source unavailable"}, criteria=criterion
    )
    assert unknown["facts"][0]["truth"] == "unknown"
    assert unknown["gaps"][0]["need"] == "observe"
    actual = summarize({"status": "pending", "actual": 3, "expected": 0}, unknown, criteria=criterion)
    assert actual["facts"][0]["truth"] == "false"
    assert actual["gaps"][0]["need"] == "change_state"
    assert actual["changes"][0]["truthBefore"] == "unknown"


def test_reordered_or_replaced_conditions_never_compare_unrelated_facts():
    first = {"kind": "metric", "metric": "a", "version": "v1", "expected": 0}
    second = {"kind": "metric", "metric": "b", "version": "v1", "expected": 0}
    observed = {"status": "pending", "actual": 3, "expected": 0}
    old = summarize(observed, criteria=first)
    assert not summarize({**observed, "actual": 9}, old, criteria=second)["changes"]
    combined = summarize(
        {"kind": "all", "status": "pending", "children": [observed, {**observed, "actual": 4}]},
        old,
        criteria={"kind": "all", "children": [second, first]},
    )
    assert len(combined["changes"]) == 1 and combined["changes"][0]["path"] == "root.1"


def test_write_budget_keeps_observation_and_final_acceptance_reads():
    condition = {"kind": "metric", "metric": "m", "version": "v1", "expected": 0}
    config = {"acceptance": {"kind": "all", "children": [condition, condition]}}
    assert verification_reads(config, [condition, condition]) == 6


def test_sampling_wait_does_not_hide_a_state_that_requires_intervention():
    value = summarize(
        {
            "kind": "sustained",
            "status": "pending",
            "nextCheckAt": "later",
            "children": [{"kind": "metric", "status": "pending", "actual": 5, "expected": 0}],
        }
    )
    assert {gap["need"] for gap in value["gaps"]} == {"change_state", "wait_sample"}


def test_restarted_window_waits_for_samples_without_replanning_true_business_conditions():
    value = summarize({"kind": "sustained", "status": "unverifiable", "nextCheckAt": "later",
                       "children": [{"kind": "metric", "status": "satisfied", "actual": 0, "expected": 0}]})
    assert [gap["need"] for gap in value["gaps"]] == ["wait_sample"]


def test_office_prediction_uses_the_same_transition_without_mutating_observed_state():
    ticket = {
        "status": "in_progress",
        "priority": "normal",
        "assignee": "person",
        "acceptedBy": None,
        "acceptedAt": None,
        "repairReport": "software test",
    }
    original = deepcopy(ticket)
    with pytest.raises(AppError, match="人工"):
        operation_effect("close_ticket", ticket, {})
    assert operation_effect("raise_priority", ticket, {"priority": "high"}) == {"priority": "high"}
    assert ticket == original
    verified = {**ticket, "status": "verified", "acceptedBy": "reviewer", "acceptedAt": "time"}
    assert operation_effect("close_ticket", verified, {}) == {"status": "closed"}
    assert operation_satisfied("close_ticket", {**verified, "status": "closed"}, {})
    assert not operation_satisfied("raise_priority", {**ticket, "status": "cancelled"}, {"priority": "low"})


def test_old_mirror_cannot_prove_a_completed_action_effect():
    observation = {
        "status": "satisfied",
        "children": [
            {
                "status": "satisfied",
                "evidence": {
                    "sources": [
                        {"mirrorCompleteness": "full", "dataPublishedAt": "2026-11-14T01:00:00+00:00"}
                    ]
                },
            }
        ],
    }
    receipt = {"resources": [{"receipt": {"finishedAt": "2026-11-14T02:00:00+00:00"}}]}
    assert after_receipt(observation, receipt)["status"] == "unverifiable"
