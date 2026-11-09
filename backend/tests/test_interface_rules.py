"""Focused contract checks; these tests never connect to business data or execute actions."""

import asyncio
from types import SimpleNamespace

from pydantic import ValidationError

from app.core.errors import AppError
from app.modules.dynamic.rule_editor import assert_unmanaged_rule, interface_rule_origin, reject_interface_origin
from app.modules.interfaces.rules import (
    ConditionIn, TemplateIn, compile_conditions, concrete_rule_id, condition_value,
    validate_interface_rules,
)


def test_shared_rule_compiles_explicit_fields_and_preserves_literal_types():
    body = TemplateIn.model_validate({
        "interfaceLockVersion": 1, "id": "low-score", "name": "低分", "logic": "且",
        "conditions": [{"propertyId": "score", "op": "<", "value": 40},
                       {"propertyId": "status", "op": "=", "value": "true"}],
    })
    shared = {"score": SimpleNamespace(type="number"), "status": SimpleNamespace(type="string")}
    obj = SimpleNamespace(api_name="Customer", properties=[
        SimpleNamespace(api_name="credit_score", display_name="得分", is_sensitive=False, visibility="normal", transform=""),
        SimpleNamespace(api_name="state", display_name="状态", is_sensitive=False, visibility="normal", transform=""),
    ])
    conditions, expression = compile_conditions(body, obj, {"mapping": {"score": "credit_score", "status": "state"}}, shared)
    assert expression == "(Customer.credit_score < 40) AND (Customer.state == 'true')"
    assert conditions[0]["value"] == "40" and conditions[1]["value"] == '"true"'
    assert concrete_rule_id("Party", "low-score", "Customer") == concrete_rule_id("Party", "low-score", "Customer")
    assert concrete_rule_id("Party", "low-score", "Customer") != concrete_rule_id("Party", "low-score", "Supplier")
    assert len(concrete_rule_id("Party", "low-score", "Customer")) <= 32


def test_shared_rule_rejects_collection_literals_and_wrong_scalar_types():
    for value in ([], {}, float("nan")):
        try:
            TemplateIn.model_validate({"interfaceLockVersion": 1, "id": "rule", "name": "规则",
                                       "conditions": [{"propertyId": "score", "op": "=", "value": value}]})
        except ValidationError:
            pass
        else:
            raise AssertionError("non-scalar/non-finite threshold was accepted")
    for value in ("40", True):
        try:
            condition_value(ConditionIn(propertyId="score", op="<", value=value), "number")
        except AppError:
            pass
        else:
            raise AssertionError("numeric threshold silently changed type")
    assert condition_value(ConditionIn(propertyId="flag", op="=", value=False), "boolean") is False


def test_temporal_rules_reject_unbound_text_literals_but_allow_null_checks():
    for kind, value in (("date", "2026-11-07"), ("datetime", "2026-11-07T08:00:00+08:00")):
        try:
            condition_value(ConditionIn(propertyId="at", op="=", value=value), kind)
        except AppError as exc:
            assert exc.code == "INTERFACE_RULE_INVALID" and exc.status_code == 422
        else:
            raise AssertionError("temporal text threshold would silently compare unequal to a real date")
        assert condition_value(ConditionIn(propertyId="at", op="=", value=None), kind) is None
        assert condition_value(ConditionIn(propertyId="at", op="!=", value=None), kind) is None


def test_shared_rule_requires_each_implementation_field_and_event_mapping(monkeypatch):
    async def shared_contract(*_):
        return {"score": SimpleNamespace(type="number")}

    monkeypatch.setattr("app.modules.interfaces.rules.rule_contract", shared_contract)
    row = SimpleNamespace(properties=[{"propertyId": "score"}], implementations=[
        {"objectType": "customer", "mapping": {"score": "credit_score"}},
        {"objectType": "supplier", "mapping": {}},
    ], rules=[{"id": "low", "name": "低分", "conditions": [{"propertyId": "score", "op": "<", "value": 40}]}])
    try:
        asyncio.run(validate_interface_rules(None, row))
    except AppError:
        pass
    else:
        raise AssertionError("missing explicit implementation mapping was accepted")
    row.implementations[1]["mapping"] = {"score": "supplier_score"}
    asyncio.run(validate_interface_rules(None, row))
    row.rules[0]["trigger"] = {"kind": "事件", "events": {"customer": "CustomerChanged"}}
    try:
        asyncio.run(validate_interface_rules(None, row))
    except AppError:
        pass
    else:
        raise AssertionError("missing member event mapping was accepted")


def test_managed_rules_reject_direct_edits_but_ordinary_rules_remain_editable():
    assert_unmanaged_rule(SimpleNamespace(trigger={"kind": "定时"}))
    try:
        assert_unmanaged_rule(SimpleNamespace(trigger={"interfaceOrigin": {"interfaceId": "Party", "ruleId": "low"}}))
    except AppError as exc:
        assert exc.code == "INTERFACE_RULE_MANAGED" and exc.status_code == 409
    else:
        raise AssertionError("managed rule was directly editable")


def test_ordinary_trigger_cannot_forge_interface_origin_and_corrupt_origin_is_explicit():
    reject_interface_origin({"kind": "定时"})
    for value in (None, "broken", [], {}, {"interfaceId": "Party", "ruleId": "low"}):
        try:
            reject_interface_origin({"kind": "定时", "interfaceOrigin": value})
        except AppError as exc:
            assert exc.code == "INTERFACE_RULE_ORIGIN_RESERVED" and exc.status_code == 409
        else:
            raise AssertionError("ordinary rule accepted a reserved interface origin")
    for value in (None, "broken", [], {}, {"interfaceId": 1, "ruleId": "low"}):
        try:
            interface_rule_origin(SimpleNamespace(trigger={"interfaceOrigin": value}))
        except AppError as exc:
            assert exc.code == "INTERFACE_RULE_ORIGIN_INVALID" and exc.status_code == 409
        else:
            raise AssertionError("corrupt origin did not fail explicitly")
