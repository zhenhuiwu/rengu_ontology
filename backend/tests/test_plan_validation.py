"""Grounded ontology plans exercise the real Unified Planning validator without executing actions."""

from copy import deepcopy

from app.modules.semantics.plan_validation import validate_grounded


def setup():
    subject = {"objectType": "Asset", "objectId": "A1"}
    observation = {
        **subject,
        "rows": [{"phase": "ready", "location": "", "count": "0.1", "flag": False}],
        "fieldTypes": {"phase": "string", "location": "string", "count": "decimal", "flag": "boolean"},
    }
    first = {"id": "register", "tool": "execute_action", "dependsOn": []}
    second = {"id": "finish", "tool": "execute_action", "dependsOn": ["register"]}

    def model(field, value, preconditions=()):
        return {
            "unmodelled": [],
            "preconditions": list(preconditions),
            "lifecycle": [],
            "readSet": [{**subject, "fields": [field, "location"]}],
            "writeSet": [{**subject, "fields": [field]}],
            "effects": [{**subject, "field": field, "value": value}],
        }

    models = {
        "register": model("location", "Office"),
        "finish": model(
            "phase",
            "done",
            [{**subject, "expression": {"kind": "field", "field": "location", "value": "Office"}}],
        ),
    }
    goal = {**subject, "expression": {"kind": "field", "field": "phase", "value": "done"}}
    return [first, second], models, [observation], goal


def test_two_steps_use_projected_predecessor_state_and_real_validator():
    steps, models, observations, goal = setup()
    original = deepcopy(observations)
    result = validate_grounded(steps, models, observations, goal)
    assert result["status"] == "valid", result
    assert result["predictedGoal"]
    assert result["steps"][1]["changes"][0]["before"] == "ready"
    assert observations == original


def test_missing_dependency_and_wrong_order_are_not_accepted():
    steps, models, observations, goal = setup()
    steps[1]["dependsOn"] = []
    assert (
        validate_grounded(steps, models, observations, goal)["issues"][0]["code"] == "PLAN_DEPENDENCY_MISSING"
    )
    steps = [steps[1]]
    assert validate_grounded(steps, models, observations, goal)["status"] == "invalid"


def test_pure_read_step_preserves_state_and_dependency_path():
    steps, models, observations, goal = setup()
    steps.insert(1, {"id": "observe", "tool": "read_office", "dependsOn": ["register"]})
    steps[2]["dependsOn"] = ["observe"]
    result = validate_grounded(steps, models, observations, goal)
    assert result["status"] == "valid", result
    assert result["steps"][1]["changes"] == []


def test_effect_success_without_goal_satisfaction_is_invalid():
    steps, models, observations, goal = setup()
    result = validate_grounded(steps[:1], models, observations, goal)
    assert result["status"] == "invalid"
    assert not result["predictedGoal"]


def test_unmodelled_effects_and_missing_facts_are_unverifiable():
    steps, models, observations, goal = setup()
    models["finish"]["unmodelled"] = [{"reason": "external receipt required"}]
    assert validate_grounded(steps, models, observations, goal)["status"] == "unverifiable"
    models["finish"]["unmodelled"] = []
    del observations[0]["rows"][0]["phase"]
    assert validate_grounded(steps, models, observations, goal)["status"] == "unverifiable"


def test_numeric_precision_and_null_do_not_become_default_false():
    steps, models, observations, goal = setup()
    goal["expression"] = {"kind": "field", "field": "count", "value": 0.1}
    observations[0]["rows"][0]["count"] = "0.10000000000000001"
    assert validate_grounded([], {}, observations, goal)["status"] == "invalid"
    observations[0]["rows"][0]["phase"] = None
    goal["expression"] = {"kind": "field", "field": "phase", "op": "isNull"}
    assert validate_grounded([], {}, observations, goal)["status"] == "valid"


def test_negation_of_uncomparable_null_remains_unverifiable():
    _, _, observations, goal = setup()
    observations[0]["rows"][0]["count"] = None
    goal["expression"] = {
        "kind": "not",
        "children": [{"kind": "field", "field": "count", "op": "gt", "value": 1}],
    }
    assert validate_grounded([], {}, observations, goal)["status"] == "unverifiable"
    goal["expression"] = {
        "kind": "any",
        "children": [goal["expression"], {"kind": "field", "field": "flag", "value": False}],
    }
    assert validate_grounded([], {}, observations, goal)["status"] == "valid"


def test_text_encoding_is_never_used_as_numeric_order():
    _, _, observations, goal = setup()
    goal["expression"] = {"kind": "field", "field": "phase", "op": "gte", "value": "done"}
    assert validate_grounded([], {}, observations, goal)["status"] == "unverifiable"
    observations[0]["rows"][0]["count"] = None
    goal["expression"] = {"kind": "field", "field": "count", "op": "ne", "value": 1}
    assert validate_grounded([], {}, observations, goal)["status"] == "valid"
