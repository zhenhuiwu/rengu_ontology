from pydantic import ValidationError

from app.modules.dynamic.cr_link import rule_sections
from app.modules.dynamic.rules_schemas import AutoStageIn


def test_rule_execution_mode_contract():
    assert AutoStageIn(enabled=True).execution_mode == "confirm"
    assert AutoStageIn(enabled=True, executionMode="auto").execution_mode == "auto"
    try:
        AutoStageIn(enabled=True, executionMode="invalid")
    except ValidationError:
        pass
    else:
        raise AssertionError("unknown execution modes must be rejected")
    old = {"autoStage": {"enabled": True}}
    unchanged = {"autoStage": {"enabled": True, "executionMode": "confirm"}}
    automatic = {"autoStage": {"enabled": True, "executionMode": "auto"}}
    assert not rule_sections(old, unchanged)["config"]
    assert rule_sections(old, automatic)["config"][0]["key"] == "autoStage.executionMode"


def test_typed_rule_literals_preserve_scalar_and_legacy_types():
    from app.modules.action.checker import param_valid
    from app.modules.dynamic.rule_mapping import mapping_value
    from app.modules.dynamic.rules_schemas import MappingIn

    for value in (0, False, 4.5, "40", "office-ui-20261105"):
        row = MappingIn(param="参数", **{"from": "固定值", "value": value})
        stored = row.model_dump(by_alias=True, exclude_unset=True)
        actual = mapping_value(stored, {})
        assert actual == value and type(actual) is type(value)
    assert mapping_value({"from": "固定值：40"}, {}) == "40"
    assert mapping_value({"from": "事件.score"}, {"事件.score": 43}) == 43
    assert not param_valid("整数", mapping_value({"from": "固定值", "value": "40"}, {}))
    for payload in ({"from": "固定值"}, {"from": "固定值", "value": []},
                    {"from": "固定值", "value": float("nan")}, {"from": "事件.score", "value": 40}):
        try:
            MappingIn(param="参数", **payload)
        except ValidationError:
            pass
        else:
            raise AssertionError("invalid typed literal contract was accepted")
    def definition(value):
        return {"autoStage": {"mapping": [{"param": "参数", "from": "固定值", "value": value}]}}
    assert rule_sections(definition(40), definition(41))["mapping"]
    assert rule_sections(definition(False), definition(0))["mapping"]
    assert not rule_sections(definition(40), definition(40))["mapping"]


def test_rule_mapping_sources_are_selected_event_paths_only():
    from app.modules.dynamic.rule_mapping import mapping_sources

    fields = [{"api": "score", "name": "得分", "type": "整数"}]
    sources = mapping_sources(fields)
    assert {"事件.score", "事件.得分", "固定值", "告警.ID"} <= sources
    assert "事件.initiator" not in sources and "事件.idemKey" not in sources
    assert not any(source.startswith("事件.") for source in mapping_sources())
