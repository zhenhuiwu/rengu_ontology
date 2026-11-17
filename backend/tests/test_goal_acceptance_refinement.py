"""A proposed refinement may add requirements but cannot remove the fixed business standard."""

from copy import deepcopy

import pytest

from app.core.errors import AppError
from app.modules.qa.goal_contracts import Acceptance
from app.modules.qa.goal_runtime import effective_acceptance


def condition(value):
    return Acceptance(
        kind="object", object_type="Asset", object_id="A", field="priority", expected=value
    ).model_dump(mode="json", by_alias=True)


def test_refinement_preserves_original_and_repeated_normalization_does_not_grow():
    fixed, strengthened = condition("normal"), condition("high")
    config = {"acceptance": fixed, "requirementContractVersion": 1}
    original = deepcopy(config)
    combined = effective_acceptance(config, strengthened)
    assert combined["kind"] == "all"
    assert combined["children"] == [fixed, strengthened]
    assert effective_acceptance(config, combined) == combined
    assert config == original


def test_weaker_or_alternative_condition_still_keeps_fixed_standard():
    fixed = condition("high")
    weaker = Acceptance(
        kind="any", children=[Acceptance.model_validate(condition("low")), Acceptance.model_validate(fixed)]
    ).model_dump(mode="json", by_alias=True)
    result = effective_acceptance({"acceptance": fixed, "requirementContractVersion": 1}, weaker)
    assert result["kind"] == "all" and result["children"][0] == fixed


def test_legacy_contract_does_not_change_its_interpretation():
    with pytest.raises(AppError, match="不能修改"):
        effective_acceptance({"acceptance": condition("normal")}, condition("high"))
