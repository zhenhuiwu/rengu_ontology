"""Small regression definitions for the AI edit boundary; no LLM or database fixtures."""
import pytest

from app.core.errors import AppError
from app.modules.auto_ontology.definition_edit import edit_sections, rule_values


def test_selected_patch_preserves_unselected_fields_and_property_rows():
    base = {
        "name": "订单", "api": "Order", "desc": "原说明",
        "properties": [
            {"api": "id", "name": "编号", "type": "string", "source": "order_id", "pk": True},
            {"api": "amount", "name": "金额", "type": "float", "source": "total", "sensitive": True},
        ],
    }
    sections = edit_sections("object", base, {"properties": [{"api": "amount", "name": "订单金额"}]})
    assert sections == [{"section": "properties", "rows": [{
        "key": "amount", "op": "update", "before": base["properties"][1],
        "after": {**base["properties"][1], "name": "订单金额"},
    }]}]
    assert base["properties"][1]["name"] == "金额"
    assert edit_sections("object", base, {"desc": "新说明"}) == [{
        "section": "def", "rows": [{"key": "desc", "op": "update", "before": "原说明", "after": "新说明"}],
    }]


def test_edit_rejects_identity_changes_and_invalid_property_contract():
    for patch in ({"api": "Other"}, {"properties": [{"api": "id", "required": True}]}):
        with pytest.raises(AppError):
            edit_sections("object", {"api": "Order", "properties": []}, patch)


def test_original_sections_and_explicit_empty_metric_time_field():
    assert edit_sections("knowledge", {"name": "旧术语"}, {"name": "新术语"})[0]["section"] == "content"
    assert edit_sections("dictionary", {"name": "原字典"}, {"name": "新字典"})[0]["section"] == "def"
    assert edit_sections("metric", {"timeField": "Order.created_at"}, {"timeField": ""})[0]["rows"][0]["op"] == "delete"
    assert edit_sections("relation", {"desc": "说明"}, {"desc": "说明"}) == []


def test_rule_preview_uses_explicit_expression_and_retains_mode():
    definition = {"name": "规则", "expr": "Order.total > 10", "trigger": {"kind": "事件", "eventId": "Created"}, "autoStage": {"actionTypeId": "Notify", "executionMode": "auto", "mapping": [{"param": "id"}]}}
    values = rule_values(definition)
    assert values["condition"] == definition["expr"]
    assert values["executionMode"] == "auto"
    assert values["eventType"] == "Created"
    assert "mapping" not in values
