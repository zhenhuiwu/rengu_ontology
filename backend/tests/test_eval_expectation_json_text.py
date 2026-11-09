"""Lossless browser expectation contracts, reserved for an authorized backend test run."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.modules.qa.eval import router
from app.modules.qa.eval.contracts import CreateExpectationIn, ExpectedPlan


RESULT = {"rows": [{"integer": 9007199254740993, "safe": 42, "boolean": True, "text": "9007199254740993"}]}


@pytest.mark.parametrize("as_text", [False, True])
def test_result_accepts_objects_and_json_text_without_changing_scalar_types(as_text):
    plan = ExpectedPlan.model_validate({"metric": "metric-id", "timeRange": None, "filters": [],
                                       "result": json.dumps(RESULT) if as_text else RESULT})
    value = plan.model_dump(mode="json", by_alias=True)["result"]["rows"][0]
    assert value == RESULT["rows"][0]
    assert type(value["integer"]) is int and type(value["safe"]) is int
    assert type(value["boolean"]) is bool and type(value["text"]) is str


@pytest.mark.parametrize("nested_result_as_text", [False, True])
def test_scenario_json_text_normalizes_to_the_existing_object_contract(nested_result_as_text):
    expected = {"metric": "metric-id", "timeRange": None, "filters": [],
                "result": json.dumps(RESULT) if nested_result_as_text else RESULT}
    body = CreateExpectationIn.model_validate({"question": "exact integer", "expectedPlan": {
        "metric": "metric-id", "timeRange": None, "filters": [], "result": json.dumps(RESULT),
        "scenario": ["legacy follow-up", {"question": "again", "expectedPlan": json.dumps(expected)}]}})
    normalized = body.expected_plan.model_dump(mode="json", by_alias=True)
    assert normalized["scenario"][0] == "legacy follow-up"
    assert normalized["scenario"][1]["expectedPlan"]["result"]["rows"] == RESULT["rows"]
    assert normalized["result"]["rows"] == RESULT["rows"]
    assert isinstance(normalized["scenario"][1]["expectedPlan"], dict)


@pytest.mark.parametrize("invalid", ['{"rows":[', '[]', 'null', '{"rows":[{"value":1},{"other":2}]}'])
def test_json_text_keeps_existing_result_validation(invalid):
    with pytest.raises(ValidationError):
        ExpectedPlan.model_validate({"metric": "metric-id", "timeRange": None, "filters": [], "result": invalid})


def test_scenario_text_cannot_bypass_the_no_nested_scenario_rule():
    expected = {"metric": "metric-id", "timeRange": None, "filters": [], "scenario": ["nested"]}
    with pytest.raises(ValidationError):
        ExpectedPlan.model_validate({"metric": "metric-id", "timeRange": None, "filters": [],
            "scenario": [{"question": "again", "expectedPlan": json.dumps(expected)}]})


async def test_get_expectation_supplies_exact_text_for_result_and_each_structured_turn(monkeypatch):
    expected = {"metric": "metric-id", "timeRange": None, "filters": [], "result": RESULT}
    stored = {**expected, "scenario": ["legacy follow-up", {"question": "again", "expectedPlan": expected}]}
    row = SimpleNamespace(code="EQ-exact", question="exact integer", expect=stored, group_name=None, meta={})
    monkeypatch.setattr(router, "question", AsyncMock(return_value=row))
    response = await router.expectation(row.code, object(), object())
    assert "9007199254740993" in response["resultJson"]
    assert json.loads(response["resultJson"]) == RESULT
    assert response["scenarioExpectedJson"][0] is None
    assert json.loads(response["scenarioExpectedJson"][1]) == expected
    assert response["expectedPlan"]["scenario"][0] == "legacy follow-up"
