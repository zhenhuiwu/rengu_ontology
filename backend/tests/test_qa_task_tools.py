"""Current-only object tools and explicit relationship sample identity contracts."""

from unittest.mock import AsyncMock

import pytest

from app.common.auth import resolve_user
from app.core.errors import AppError
from app.modules.qa import task_tools as tools
from tests.qa_task_action_support import OBJECT, OBJECT_ID, bootstrap_task_actions


@pytest.mark.parametrize(
    "extra",
    [
        {"sql": "SELECT * FROM secret"},
        {"code": "print(1)"},
        {"asOf": None},
        {"as_of": "2026-11-01T00:00:00Z"},
    ],
)
async def test_read_tool_rejects_free_query_and_history_before_dispatch(extra):
    budget = AsyncMock()
    with pytest.raises(AppError) as error:
        await tools.read_objects(
            object(), object(), {"objectType": "Device", "fields": ["id"], **extra}, budget
        )
    assert error.value.code == "QA_TASK_TOOL_INVALID"
    budget.assert_not_awaited()


def test_object_identity_references_preserve_text_and_integer_types():
    from pydantic import ValidationError

    value = tools.ReadObjectsIn.model_validate(
        {"objectType": "Device", "fields": ["id"], "objectIds": [7, "7"]}
    )
    assert type(value.object_ids[0]) is int and type(value.object_ids[1]) is str
    assert (
        tools.ReadObjectsIn.model_validate(
            {"objectType": "Device", "fields": ["id"], "objectIds": []}
        ).object_ids
        == []
    )
    with pytest.raises(ValidationError):
        tools.ReadObjectsIn.model_validate({"objectType": "Device", "fields": ["id"], "objectIds": [True]})


async def test_relation_wrapper_preserves_two_actual_read_reservations_and_primary_identity(monkeypatch):
    contract = {
        "relation": {"id": "L-real"},
        "source": {"objectType": "Source", "primaryKey": "pk", "relationKey": "foreign"},
        "target": {"objectType": "Target", "primaryKey": "target_pk", "relationKey": "join_key"},
    }
    monkeypatch.setattr(tools.checks, "inspection_contract", AsyncMock(return_value=contract))

    async def inspect(session, user, captured, step, reserve):
        assert captured == contract and step == "relation"
        await reserve()
        await reserve()
        return {
            "summary": {"orphans": 1},
            "findings": [
                {"code": "RELATION_ORPHAN", "sampleIds": ["source-id"], "message": "orphan"},
                {"code": "TARGET_KEY_DUPLICATE", "sampleIds": ["target-id"], "message": "duplicate"},
            ],
        }

    monkeypatch.setattr(tools.checks, "inspect_relation", inspect)
    reserve = AsyncMock()
    result = await tools.inspect_relation(object(), object(), {"relationId": "L-real"}, reserve)
    assert reserve.await_count == 2
    assert result["findings"][0]["sampleIdentity"] == {
        "role": "source",
        "objectType": "Source",
        "property": "pk",
    }
    assert result["findings"][1]["sampleIdentity"]["property"] == "target_pk"
    assert result["source"]["relationKey"] == "foreign" and "objectIds" in result["sampleIdMeaning"]


@pytest.fixture(scope="session")
async def committed_tools(engine):
    return await bootstrap_task_actions(engine)


async def test_real_read_tool_uses_only_whitelisted_fields_and_current_source(committed_tools, session):
    user = await resolve_user(session, "U010001")
    reserve = AsyncMock()
    result = await tools.read_objects(
        session,
        user,
        {
            "kind": "read_objects",
            "objectType": OBJECT,
            "fields": ["enabled"],
            "objectIds": [OBJECT_ID],
            "purpose": "读取实际启用状态",
        },
        reserve,
    )
    reserve.assert_awaited_once()
    assert result["total"] == 1 and result["complete"] and result["primaryKey"] == "object_key"
    assert set(result["rows"][0]) == {"object_key", "enabled"}
    assert type(result["rows"][0]["enabled"]) is bool
    assert result["sourceRead"]["dataSources"][0]["readAt"] and result["readMode"] == "current"


async def test_real_read_tool_cannot_ignore_unknown_fields_or_filters(committed_tools, session):
    user = await resolve_user(session, "U010001")
    reserve = AsyncMock()
    with pytest.raises(AppError) as error:
        await tools.read_objects(session, user, {"objectType": OBJECT, "fields": ["not-authorized"]}, reserve)
    assert error.value.code == "QA_TASK_ACCESS_REVOKED"
    reserve.assert_not_awaited()
