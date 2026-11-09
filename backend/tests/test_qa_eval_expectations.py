"""Small pure scoring regressions. Defined only; no model, HTTP or DB is needed."""

from copy import deepcopy

import pytest

from app.modules.qa.eval.contracts import ExpectedPlan
from app.modules.qa.eval.scoring import equal, score


def query_case():
    plan = {
        "schemaVersion": 2,
        "metric": "score_code",
        "metricApi": "score_api",
        "dims": [],
        "timeRange": {"start": "2026-11-01", "end": "2026-12-01"},
        "filters": [
            {"field": "fixture__state", "op": "!=", "value": "cancelled"},
            {"field": "fixture__score", "op": ">", "value": 42},
        ],
        "filterMode": "exact",
    }
    query = {
        "metrics": [{"name": "score_api", "label": "Score"}],
        "dimensions": [],
        "time": {"start": "2026-11-01 00:00:00", "end": "2026-12-01 00:00:00"},
        "filters": [{"dimension": p["field"], "op": p["op"], "value": p["value"]} for p in plan["filters"]],
    }
    return plan, {"answer": {"card": "table", "metricQuery": query}}


def test_time_negative_threshold_and_cancelled_condition_are_scored():
    plan, snap = query_case()
    assert score(plan, snap, None).status == "pass"
    for key, value in (("op", "="), ("value", "42")):
        broken = deepcopy(snap)
        broken["answer"]["metricQuery"]["filters"][1][key] = value
        assert score(plan, broken, None).code == "FILTER_MISMATCH"
    broken = deepcopy(snap)
    broken["answer"]["metricQuery"]["time"]["end"] = "2026-11-30"
    assert score(plan, broken, None).code == "TIME_RANGE_MISMATCH"
    no_state = {**plan, "filters": [plan["filters"][1]]}
    assert score(no_state, snap, None).code == "EXTRA_FILTER"


def test_action_requires_exact_target_and_complete_typed_parameters():
    plan = {
        "schemaVersion": 2,
        "action": "set_score",
        "target": {"objKind": "fixture", "objId": "obj2"},
        "params": {"score": 42, "enabled": True},
    }
    snap = {
        "answer": {
            "card": "action",
            "action": {
                "type": "set_score",
                "params": {"enabled": True, "score": 42},
                "stage": {"typeId": "set_score", "objKind": "fixture", "objId": "obj2"},
            },
        }
    }
    assert score(plan, snap, None).status == "pass"
    broken = deepcopy(snap)
    broken["answer"]["action"]["params"]["score"] = "42"
    assert score(plan, broken, None).code == "ACTION_PARAMS_MISMATCH"
    broken = deepcopy(snap)
    broken["answer"]["action"]["stage"]["objId"] = "obj3"
    assert score(plan, broken, None).code == "ACTION_TARGET_MISMATCH"
    assert not equal({"value": True}, {"value": 1})
    assert not equal({"value": 42}, {"value": 42, "extra": None})


def test_old_natural_language_and_unexecuted_multiturn_never_pass():
    assert score({"metric": "score", "time": "昨天", "filter": "分数超过42"}, {}, None).status == "unknown"
    plan, snap = query_case()
    assert (
        score({**plan, "scenario": ["只看状态完成", "取消状态条件"]}, snap, None).code
        == "MULTITURN_NOT_EXECUTED"
    )


def test_sql_predicates_can_find_errors_but_cannot_prove_metric_identity():
    plan = {
        "schemaVersion": 2,
        "metric": "score",
        "metricApi": "score",
        "dims": [],
        "timeRange": {"field": "created_at", "start": "2026-11-01", "end": "2026-12-01"},
        "filters": [{"field": "state", "op": "!=", "value": "cancelled"}],
    }
    sql = (
        "SELECT SUM(score) FROM fixture WHERE created_at >= '2026-11-01' "
        "AND created_at < '2026-12-01' AND NOT (state = 'cancelled')"
    )
    assert score(plan, {}, sql).code == "SQL_METRIC_IDENTITY_UNPROVEN"
    assert score(plan, {}, sql.replace("NOT (state = 'cancelled')", "state = 'cancelled'")).status == "fail"
    assert score(plan, {}, sql.replace("AND NOT", "OR NOT")).code == "SQL_EVIDENCE_UNSUPPORTED"


def test_metric_api_identity_not_labels_proves_selection():
    plan, snap = query_case()
    snap["answer"]["metricQuery"]["metrics"][0]["name"] = "other_api"
    assert score(plan, snap, None).code == "METRIC_IDENTITY_MISMATCH"


def test_empty_time_is_explicitly_unbounded_and_mixed_action_fields_are_rejected():
    plan = ExpectedPlan.model_validate({"schemaVersion": 2, "metric": "m", "timeRange": {}, "filters": []})
    assert plan.time_range is None
    with pytest.raises(ValueError, match="动作题不能夹带"):
        ExpectedPlan.model_validate(
            {
                "schemaVersion": 2,
                "action": "a",
                "target": {"objKind": "fixture", "objId": "obj2"},
                "params": {},
                "filters": [{"field": "score", "op": ">", "value": 42}],
            }
        )
