"""Regression definitions only; no database/runtime verification is implied."""

import json
from decimal import Decimal

import pytest

from app.core.errors import AppError
from app.modules.dynamic.lifecycle_contract import contract, evaluate_lifecycle


def machine(guard="", effect=""):
    return {
        "field": "phase",
        "states": [{"key": "ready", "kind": "初始"}, {"key": "done", "kind": "终态"}],
        "transitions": [
            {
                "id": "T1",
                "from": "ready",
                "to": "done",
                "trigger": "动作",
                "actionId": "finish",
                "guard": guard,
                "effect": effect,
            }
        ],
    }


def test_selected_state_and_same_transaction_effect():
    plan = machine(
        json.dumps({"v": 1, "all": [{"field": "count", "op": "gte", "value": 2}]}),
        json.dumps({"v": 1, "set": {"closed": {"param": "closed"}}, "note": "保留旧说明"}),
    )
    transition, effects = evaluate_lifecycle(
        plan,
        {"phase": "ready", "status": "irrelevant", "count": 2},
        {"phase": "done"},
        action_code="finish",
        params={"closed": True},
    )
    assert transition["id"] == "T1" and effects == {"closed": True}
    with pytest.raises(AppError) as exc:
        evaluate_lifecycle(plan, {"phase": "ready", "count": 1}, {"phase": "done"}, action_code="finish")
    assert exc.value.code == "LIFECYCLE_GUARD_FAILED"


def test_legacy_notes_only_block_their_state_transition():
    plan = machine("人工确认已完成")
    assert evaluate_lifecycle(plan, {"phase": "ready"}, {"name": "new"}) == (None, {})
    assert evaluate_lifecycle(plan, {"phase": "ready"}, {"phase": "ready"}) == (None, {})
    with pytest.raises(AppError) as exc:
        evaluate_lifecycle(plan, {"phase": "ready"}, {"phase": "done"}, action_code="finish")
    assert exc.value.code == "LIFECYCLE_CONTRACT_MIGRATION_REQUIRED"
    assert contract("人工确认已完成", "guard", legacy=True) is None


def test_creation_requires_initial_state_and_action_source_is_exact():
    plan = machine()
    assert evaluate_lifecycle(plan, None, {"phase": "ready"}) == (None, {})
    with pytest.raises(AppError) as exc:
        evaluate_lifecycle(plan, None, {"phase": "done"})
    assert exc.value.code == "LIFECYCLE_INITIAL_STATE_REQUIRED"
    with pytest.raises(AppError) as exc:
        evaluate_lifecycle(plan, {"phase": "ready"}, {"phase": "done"}, action_code="another")
    assert exc.value.code == "LIFECYCLE_TRANSITION_DENIED"


def test_effect_cannot_change_state_or_conflict_with_action_edits():
    for effects, after in [
        ({"phase": {"value": "ready"}}, {"phase": "done"}),
        ({"closed": {"value": True}}, {"phase": "done", "closed": 1}),
    ]:
        with pytest.raises(AppError):
            evaluate_lifecycle(
                machine(effect=json.dumps({"v": 1, "set": effects})),
                {"phase": "ready"},
                after,
                action_code="finish",
            )


@pytest.mark.parametrize(
    "text", ['{"v":true,"all":[]}', '{"v":1,"all":[{"field":"x","op":"exec","value":"x"}]}']
)
def test_unrecognized_contract_never_becomes_executable(text):
    with pytest.raises(AppError):
        contract(text, "guard")


def test_actual_decimal_guard_does_not_round_money_into_an_equal_float():
    from app.modules.dynamic.lifecycle_contract import guard_passed

    assert guard_passed([{"field": "amount", "op": "eq", "value": 0.1}], {"amount": Decimal("0.10")})
    assert not guard_passed(
        [{"field": "amount", "op": "eq", "value": 9007199254740992}], {"amount": Decimal("9007199254740993")}
    )
