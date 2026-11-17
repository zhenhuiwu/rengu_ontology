"""Planner repair validates the actual read DTO and returns bounded, value-free diagnostics."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr

from app.core.errors import AppError
from app.modules.qa import task_agent as agent
from tests.test_qa_goal_agent import task


def read(**changes):
    return {
        "kind": "read_objects",
        "objectType": "O1",
        "fields": ["state"],
        "filters": {"id": ["private-filter-value"]},
        "purpose": "读取指定对象",
        **changes,
    }


@pytest.mark.parametrize(
    "data_type,value,expected",
    [
        ("string", {"op": "in", "values": ["private-filter-value"]}, "取值数组"),
        ("boolean", ["private-filter-value"], "取值数组"),
        ("integer", ["private-filter-value"], "min,max"),
        ("integer", {"min": "private-filter-value"}, "min,max"),
        ("timestamp", {"min": "private-filter-value"}, "ISO"),
    ],
)
def test_filter_failure_reports_declared_field_type_and_shape_without_values(data_type, value, expected):
    row = task()
    row.contract["objects"][0]["properties"][1]["type"] = data_type
    with pytest.raises(AppError) as error:
        agent.validate(read(filters={"state": value}), row, [])
    assert error.value.code == "VALIDATION_FAILED"
    item = error.value.details["fields"][0]
    assert item["field"] == "filters.state" and item["type"] == data_type
    assert expected in item["expected"] and "private-filter-value" not in str(error.value.details)


@pytest.mark.parametrize(
    "changes",
    [
        {"fields": ["state", "state"]},
        {"objectIds": ["x" * 65]},
        {"objectIds": ["bad\x00id"]},
        {"fields": ["bad\x00field"]},
    ],
)
def test_actual_tool_input_constraints_are_checked_before_model_tool_dispatch(changes):
    with pytest.raises(AppError) as error:
        agent.validate(read(**changes), task(), [])
    assert error.value.code == "QA_TASK_TOOL_INVALID" and error.value.details["fields"]
    assert "bad\x00" not in str(error.value.details) and "x" * 65 not in str(error.value.details)


def test_explicit_unfilterable_metadata_is_rejected_and_valid_filters_remain_unchanged():
    row = task()
    row.contract["objects"][0]["properties"][0]["filterable"] = False
    with pytest.raises(AppError) as error:
        agent.validate(read(), row, [])
    assert error.value.details["fields"][0]["field"] == "filters.id"
    assert "objectIds" in error.value.details["fields"][0]["message"]
    row.contract["objects"][0]["properties"][0]["filterable"] = True
    decision = read()
    assert agent.validate(decision, row, []) == read()


def test_underlying_enum_error_does_not_echo_rejected_value(monkeypatch):
    from app.modules.qa.explore_api import Bound

    def reject(*args):
        raise AppError(
            "筛选值格式不对",
            code="VALIDATION_FAILED",
            status_code=422,
            details={"fields": [{"field": "filters.id", "message": "未知取值 'private-enum-value'"}]},
        )

    monkeypatch.setattr(Bound, "cond", reject)
    with pytest.raises(AppError) as error:
        agent.validate(read(), task(), [])
    assert "private-enum-value" not in str(error.value.details)
    assert error.value.details["fields"][0]["field"] == "filters.id"


@pytest.mark.parametrize("duplicate_fields", [False, True])
async def test_one_budgeted_repair_has_safe_reason_and_keeps_original_filters(monkeypatch, duplicate_fields):
    bad = (
        read(fields=["state", "state"]) if duplicate_fields else read(filters={"id": "private-filter-value"})
    )
    replies = iter([json.dumps(bad), json.dumps(read())])
    seen, reserve = [], AsyncMock()

    class Model:
        def __init__(self, *args, before_dispatch=None):
            self.before = before_dispatch
            self._client = SimpleNamespace(close=AsyncMock())

        async def generate_json(self, messages):
            await self.before()
            seen.append(messages)
            return next(replies)

    monkeypatch.setattr(agent, "DashScopeLLM", Model)
    monkeypatch.setattr(
        agent,
        "load_model_runtime",
        AsyncMock(
            return_value=SimpleNamespace(
                value=SimpleNamespace(
                    enabled=True, auth_mode="key", model="unit", base_url="http://unit", timeout_sec=5
                ),
                api_key=SecretStr("unit"),
            )
        ),
    )
    decision = await agent.plan(None, task(), [], reserve)
    assert decision["filters"] == {"id": ["private-filter-value"]}
    assert reserve.await_count == 2 and len(seen) == 2
    feedback = json.dumps(seen[1][-2:], ensure_ascii=False)
    assert "private-filter-value" not in feedback and "不得清空filters" in feedback
    assert ("不重复" if duplicate_fields else "filters.id") in feedback


def test_action_impact_guide_uses_declared_dependencies_and_relation_endpoints():
    guide = agent.prompt(task(), [])[0]["content"]
    assert "conds/writeback" in guide and "from/to端点" in guide
    assert "未声明关联依赖" in guide and "不得凭常识追加" in guide
