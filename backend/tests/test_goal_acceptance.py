from datetime import UTC, datetime, timedelta

import pytest

from app.modules.qa.goal_acceptance import compare, evaluate
from app.modules.qa.goal_contracts import Acceptance


@pytest.mark.parametrize("actual,op,expected,answer", [
    (1,"eq",1,True),(1,"ne",2,True),(2,"gt",1,True),(2,"gte",2,True),
    (1,"lt",2,True),(2,"lte",2,True),(None,"isNull",None,True),
    (1,"notNull",None,True),(1,"ne",None,True),(None,"ne",None,False),(2,"between",[1,3],True),
])
def test_native_comparisons(actual,op,expected,answer):
    assert compare(actual,op,expected) is answer


def test_boolean_and_identifier_are_not_silently_numbers():
    with pytest.raises(ValueError):
        compare(True,"eq",1)
    with pytest.raises(ValueError):
        compare("001", "eq", 1)
    assert compare("9007199254740993", "gt", 9007199254740992, numeric=True)
    with pytest.raises(ValueError):
        Acceptance.model_validate({"kind":"metric","metric":"m","version":"v1","expected":"5"})


async def test_effect_success_is_not_business_success_and_empty_ratio_is_unknown():
    stamp = datetime(2026,11,13,tzinfo=UTC)
    async def read(kind,params):
        return {"rows":[{"value":"7.2"}],"total":0,"matched":0,"complete":True,"observedAt":stamp.isoformat()}
    metric = {"kind":"metric","metric":"m","version":"v1","op":"lt","expected":5}
    result = await evaluate(metric,{},read,stamp)
    assert result["status"] == "pending"
    ratio = {"kind":"collection","objectType":"asset","measure":"ratio","op":"gte","expected":0.9}
    assert (await evaluate(ratio,{},read,stamp))["status"] == "unverifiable"


async def test_sustained_conditions_persist_samples_and_reset_on_gap():
    start = datetime(2026,11,13,tzinfo=UTC)
    current, calls = start, []
    async def read(kind,params):
        calls.append(params)
        return {"rows":[{"value":1}],"complete":True,"observedAt":current.isoformat()}
    spec = {"kind":"sustained","durationSeconds":120,"intervalSeconds":60,"maxGapSeconds":90,
            "children":[{"kind":"metric","metric":"m","version":"v1","op":"gte","expected":1}]}
    initial = await evaluate(spec,{},read,current)
    current = start + timedelta(seconds=10)
    repeated = await evaluate(spec,initial["state"],read,current)
    assert len(calls) == 1 and repeated["status"] == "pending"
    current = start + timedelta(seconds=60)
    second = await evaluate(spec,repeated["state"],read,current)
    assert second["elapsedSeconds"] == 60
    current = start + timedelta(seconds=180)
    reset = await evaluate(spec,second["state"],read,current)
    assert reset["elapsedSeconds"] == 0
    assert reset["status"] == "unverifiable" and reset["sampleGapSeconds"] == 120
    current = start + timedelta(seconds=240)
    middle = await evaluate(spec,reset["state"],read,current)
    current = start + timedelta(seconds=300)
    final = await evaluate(spec,middle["state"],read,current)
    assert final["status"] == "satisfied"


async def test_query_cannot_replace_acceptance_identity_and_stale_data_is_unknown():
    stamp = datetime(2026,11,13,tzinfo=UTC)
    async def read(kind, params):
        assert params["objectType"] == "asset" and params["objectIds"] == ["a"]
        return {"rows":[{"state":"ready"}],"complete":True,"observedAt":(stamp-timedelta(hours=1)).isoformat()}
    spec = {"kind":"object","objectType":"asset","objectId":"a","field":"state","expected":"ready",
            "query":{"objectType":"other","objectIds":["b"]}}
    assert (await evaluate(spec,{},read,stamp))["status"] == "unverifiable"


async def test_freshness_uses_read_completion_clock():
    started = datetime(2026,11,14,tzinfo=UTC)
    completed = started+timedelta(milliseconds=250)
    async def read(kind,params):
        return {"rows":[{"status":"closed"}],"complete":True,"observedAt":completed.isoformat()}
    spec={"kind":"object","objectType":"asset","objectId":"a","field":"status","expected":"closed"}
    actual=await evaluate(spec,{},read,started,clock=lambda: completed)
    assert actual["status"] == "satisfied"


async def test_zero_scheduling_tolerance_is_unverifiable_not_an_endless_sampling_loop():
    async def read(kind, params):
        raise AssertionError("invalid sampling contract should not keep consuming reads")
    spec = {"kind": "sustained", "durationSeconds": 30, "intervalSeconds": 10, "maxGapSeconds": 10,
            "children": [{"kind": "metric", "metric": "m", "version": "v1", "expected": 0}]}
    result = await evaluate(spec, {}, read, datetime(2026, 11, 14, tzinfo=UTC))
    assert result["status"] == "unverifiable" and result["nextCheckAt"] is None


async def test_completed_window_rechecks_current_state_without_inventing_extra_observation_time():
    start = datetime(2026, 11, 14, tzinfo=UTC)
    current, value, calls = start, 1, []
    async def read(kind, params):
        calls.append(current)
        return {"rows": [{"value": value}], "complete": True, "observedAt": current.isoformat()}
    spec = {"kind": "sustained", "durationSeconds": 30, "intervalSeconds": 10, "maxGapSeconds": 12,
            "children": [{"kind": "metric", "metric": "m", "version": "v1", "expected": 1}]}
    state = {}
    for second in (0, 10, 20, 30):
        current = start + timedelta(seconds=second)
        result = await evaluate(spec, state, read, current)
        state = result["state"]
    assert result["status"] == "satisfied"
    current = start + timedelta(seconds=90)
    checked = await evaluate(spec, state, read, current)
    assert len(calls) == 5 and checked["status"] == "satisfied" and checked["elapsedSeconds"] == 30
    value = 0
    current += timedelta(seconds=1)
    assert (await evaluate(spec, checked["state"], read, current))["status"] == "pending"
