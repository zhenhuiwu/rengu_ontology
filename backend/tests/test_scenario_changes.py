import hashlib

from app.modules.integration.action_edits import generated_object_identity
from app.modules.ontology_algebra.scenario_runs import dependencies, next_step
from app.modules.ontology_algebra.scenario_simulation import (
    Baseline,
    Footprint,
    baseline_digest,
    compare_truth,
    comparison_truth,
    merge_changes,
    merge_relations,
)


def test_ordered_changes_keep_baseline_and_propagate_contract_evidence():
    change = {"objectType": "object", "objectId": "item", "operation": "modify", "evidenceKind": "state_verified"}
    first = {**change, "fields": [{"field": "status", "before": "initial", "after": "local"}]}
    second = {**change, "evidenceKind": "contract_predicted",
              "fields": [{"field": "status", "before": "local", "after": "predicted"}]}
    assert merge_changes([first, second]) == [{**second, "fields": [{"field": "status", "before": "initial", "after": "predicted"}]}]


def test_unknown_on_both_sides_of_preview_retains_the_reason():
    key = ("rule", "type", "record")
    state = {key: {"name": "rule", "value": "unknown", "message": "missing event"}}
    [row] = compare_truth(state, state, set())
    assert row["impactKind"] == "unknown"
    assert row["before"] == row["after"] == "unknown"
    assert row["message"] == "missing event"


def test_unknown_rule_evidence_does_not_become_a_resolved_alert():
    key = ("rule", "object", "item")
    before = {key: {"name": "rule", "value": "true"}}
    after = {key: {"name": "rule", "value": "unknown"}}
    [difference] = compare_truth(before, after, {("object", "item")})
    assert difference["impactKind"] == "unknown"
    assert difference["evidenceKind"] == "contract_predicted"


def test_comparison_keeps_the_unchanged_observation_from_the_other_plan():
    key = ("condition", "root", "root-1")
    before = {key: {"name": "condition", "value": "false", "dependencies": ["component"]}}
    after = {key: {**before[key], "value": "true"}}
    left = {"conditions": compare_truth(before, after, {("component", "component-1")}, include_unchanged=True), "rules": []}
    right = {"conditions": compare_truth(before, before, set(), include_unchanged=True), "rules": []}

    comparison_truth(left, right)

    [changed], [unchanged] = left["conditions"], right["conditions"]
    assert (changed["before"], changed["after"], changed["evidenceKind"]) == ("false", "true", "contract_predicted")
    assert (unchanged["before"], unchanged["after"], unchanged["impactKind"]) == ("false", "false", "unchanged")


def test_comparison_coverage_does_not_expand_the_execution_baseline_fingerprint():
    key = ("left", "left-1")
    other = ("right", "right-1")
    plan = Footprint({"action": {"version": 1}}, {key[0]}, {key}, set(), set())
    baseline = Baseline({key: {"status": "initial"}}, [], {}, {}, {}, [], [])
    shared = baseline._replace(objects={**baseline.objects, other: {"status": "different"}},
                               metric_definitions=[({"id": "metric"}, {}, {other[0]})],
                               metrics={"metric": {"status": "available", "value": "12"}})

    assert baseline_digest(1, plan, shared) == baseline_digest(1, plan, baseline)


def test_execution_baseline_tracks_readable_static_link_endpoints():
    source, target = ("root", "a"), ("component", "b")
    relation = ("link", *source, *target)
    plan = Footprint({}, {source[0], target[0]}, {source}, {relation}, {source, target})
    baseline = Baseline({source: {"status": "initial"}, target: {"status": "ready"}}, [], {}, {}, {}, [(*relation, 1)], [])
    changed = baseline._replace(objects={**baseline.objects, target: {"status": "changed"}})
    assert baseline_digest(1, plan, baseline) != baseline_digest(1, plan, changed)

    single = baseline._replace(objects={source: baseline.objects[source]})
    shared = baseline._replace(objects={**single.objects, target: None})
    assert baseline_digest(1, plan, single) == baseline_digest(1, plan, shared)


def test_ordered_relation_changes_fold_only_the_same_direction_and_endpoints():
    link = {"relationId": "link", "fromObjectId": "a", "toObjectId": "b", "operation": "link",
            "evidenceKind": "contract_predicted"}
    unlink = {**link, "operation": "unlink", "evidenceKind": "state_verified"}
    reversed_link = {**link, "fromObjectId": "b", "toObjectId": "a"}

    assert merge_relations([link, reversed_link, unlink]) == [reversed_link]


def test_generated_object_id_preserves_existing_run_identity_contract():
    assert generated_object_identity(12, "ACT-1", "Example", 0) == "NEW-" + hashlib.sha256(b"12:ACT-1:Example").hexdigest()[:24]
    assert generated_object_identity(12, "ACT-1", "Example", 2) == "NEW-" + hashlib.sha256(b"12:ACT-1:Example:2").hexdigest()[:24]


def test_unknown_receipt_gates_only_dependent_scenario_steps():
    steps = [{"id": "first", "state": "unknown"}, {"id": "after", "state": "queued"},
             {"id": "independent", "state": "queued", "dependsOn": []}]
    resolved = dependencies(steps)
    for item in steps:
        item["dependsOn"] = resolved[item["id"]]
    index = {item["id"]: item for item in steps}

    assert next_step(steps, index) is steps[2]
    assert steps[1]["state"] == "queued"

    steps[0]["state"] = "failed"
    assert next_step(steps, index) is steps[2]
    assert steps[1]["state"] == "blocked"
