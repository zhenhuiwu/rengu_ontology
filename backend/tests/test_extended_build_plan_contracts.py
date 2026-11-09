"""Extended plans use explicit dependencies and exclude credentials before persistence."""
import pytest
from pydantic import ValidationError
from app.modules.auto_ontology.build_plans import PlanIn, resolve_patch


def test_interface_and_lifecycle_dependencies_keep_real_receipts():
    plan = PlanIn.model_validate({"title": "资产", "steps": [
        {"key": "state", "target": "shared_property", "patch": {"id": "state", "name": "状态", "type": "string"}},
        {"key": "contract", "target": "interface", "dependsOn": ["state"], "patch": {"id": "Asset", "name": "资产", "properties": [{"propertyId": "${state}", "required": True}], "implementations": [{"objectType": "Device", "mapping": {"${state}": "status"}}]}},
    ]})
    result = resolve_patch([{"key": "state", "state": "applied", "receipt": {"targetId": "state"}}], plan.steps[1].model_dump())
    assert result["properties"] == [{"propertyId": "state", "required": True}]
    assert result["implementations"][0]["mapping"] == {"state": "status"}
    with pytest.raises(ValidationError):
        PlanIn.model_validate({"title": "连接", "steps": [{"key": "db", "target": "connection", "patch": {"name": "source"}}]})
    with pytest.raises(ValidationError):
        PlanIn.model_validate({"title": "连接", "steps": [{"key": "db", "target": "connection", "targetId": "DS-001", "patch": {"password": "never-store"}}]})


def test_binding_can_depend_on_new_object_but_cannot_carry_credentials():
    plan = PlanIn.model_validate({"title": "对象接入", "steps": [
        {"key": "obj", "target": "object", "patch": {"api": "Asset", "name": "资产"}},
        {"key": "read", "target": "read_binding", "dependsOn": ["obj"], "patch": {"objectType": "${obj}", "readColumns": ["id", "name"], "writeColumns": []}},
    ]})
    resolved = resolve_patch([{"key": "obj", "state": "applied", "receipt": {"targetId": "Asset"}}], plan.steps[1].model_dump())
    assert resolved["objectType"] == "Asset"
    with pytest.raises(ValidationError):
        PlanIn.model_validate({"title": "对象接入", "steps": [{"key": "read", "target": "read_binding", "patch": {"objectType": "Asset", "password": "not-allowed"}}]})
