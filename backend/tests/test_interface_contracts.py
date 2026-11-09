"""Contract regressions; definition-only fakes, no business data or external services."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError
from app.modules.interfaces.schemas import ObjectInterfacePut
from app.modules.interfaces.service import canonical_type, validate_interface


@pytest.mark.parametrize("declared,expected", [
    ("金额", "number"), ("integer", "number"), ("decimal", "number"),
    ("枚举", "string"), ("日期时间", "datetime"), ("JSONB", "json"), ("text[]", "array"),
])
def test_declared_type_families(declared, expected):
    assert canonical_type(declared) == expected


@pytest.mark.asyncio
async def test_mapping_uses_each_members_public_api(monkeypatch):
    import app.modules.interfaces.rules as rules

    monkeypatch.setattr(rules, "validate_interface_rules", AsyncMock())
    slot = SimpleNamespace(code="total", name="金额", type="number", unit="元", description="")
    row = SimpleNamespace(ontology_id=7, code="payable", rules=[],
                          properties=[{"propertyId": "total", "required": True}], implementations=[
                              {"objectType": "order", "mapping": {"total": "totalAmount"}},
                              {"objectType": "invoice", "mapping": {"total": "invoice_sum"}},
                          ])
    def obj(code, api):
        return SimpleNamespace(code=code, properties=[SimpleNamespace(
            api_name=api, data_type="decimal", unit="元", is_sensitive=False, visibility="normal")])
    session = SimpleNamespace(info={"ontology_id": 7}, scalars=AsyncMock(side_effect=[
        [slot], [obj("order", "totalAmount"), obj("invoice", "invoice_sum")]]))
    resolved = await validate_interface(session, row)
    assert resolved[0]["id"] == "total"
    assert resolved[0]["required"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("mapping,kind,unit,sensitive,visibility", [
    ({}, "decimal", "元", False, "normal"),
    ({"total": "TOTAL_PHYSICAL_COLUMN"}, "decimal", "元", False, "normal"),
    ({"total": "amount"}, "string", "元", False, "normal"),
    ({"total": "amount"}, "decimal", "美元", False, "normal"),
    ({"total": "amount"}, "decimal", "元", True, "normal"),
    ({"total": "amount"}, "decimal", "元", False, "hidden"),
])
async def test_invalid_contracts_block_before_publication(mapping, kind, unit, sensitive, visibility):
    slot = SimpleNamespace(code="total", name="金额", type="number", unit="元", description="")
    row = SimpleNamespace(ontology_id=7, code="payable", properties=[{"propertyId": "total", "required": True}],
                          implementations=[{"objectType": "order", "mapping": mapping}], rules=[])
    obj = SimpleNamespace(code="order", properties=[SimpleNamespace(
        api_name="amount", data_type=kind, unit=unit, is_sensitive=sensitive, visibility=visibility)])
    session = SimpleNamespace(info={"ontology_id": 7}, scalars=AsyncMock(side_effect=[[slot], [obj]]))
    with pytest.raises(AppError, match="映射|必需|类型|单位") as error:
        await validate_interface(session, row)
    assert error.value.code == "INTERFACE_CONTRACT_INVALID"


def test_ordinary_interface_put_cannot_replace_rules():
    with pytest.raises(ValueError):
        ObjectInterfacePut.model_validate({"name": "应付", "lockVersion": 2, "rules": []})


@pytest.mark.asyncio
async def test_name_edit_preserves_omitted_contract_and_members(monkeypatch):
    from app.modules.interfaces import service

    original_properties = [{"propertyId": "total", "required": True}]
    original_members = [{"objectType": "order", "mapping": {"total": "amount"}}]
    original_rules = [{"id": "positive"}]
    row = SimpleNamespace(name="旧名", description="说明", lock_version=3,
                          properties=original_properties, implementations=original_members, rules=original_rules)
    monkeypatch.setattr(service, "acquire_contract_lock", AsyncMock())
    monkeypatch.setattr(service, "get_interface", AsyncMock(return_value=row))
    monkeypatch.setattr(service, "publish_contract_change", AsyncMock(return_value="v2026.11.1"))
    monkeypatch.setattr(service, "interface_detail", AsyncMock(return_value={"id": "payable"}))
    body = ObjectInterfacePut.model_validate({"name": "新名", "lockVersion": 3})
    await service.save_interface(None, None, body, "payable")
    assert row.name == "新名"
    assert row.description == "说明"
    assert row.properties is original_properties
    assert row.implementations is original_members
    assert row.rules is original_rules


@pytest.mark.asyncio
@pytest.mark.parametrize("registered_section", ["sharedProperties", "objectInterfaces"])
async def test_legacy_restore_validates_retained_interfaces_when_new_builder_is_registered(registered_section):
    from app.modules.versioning.sections import isolated_sections, restore_sections

    slots = [{"propertyId": "total", "required": True}]
    implementations = [{"objectType": "order", "mapping": {"total": "totalAmount"}}]
    interface = SimpleNamespace(ontology_id=7, code="payable", properties=slots,
                                implementations=implementations, rules=[])
    shared = SimpleNamespace(code="total", name="金额", type="number", unit="元", description="")
    concrete_property = SimpleNamespace(api_name="totalAmount", data_type="decimal", unit="元",
                                        is_sensitive=False, visibility="normal")
    concrete = SimpleNamespace(code="order", properties=[concrete_property])
    snapshot = {"objectTypes": {"order": {"name": "历史订单"}},
                "properties": {"order": {"totalAmount": {"type": "string"}}}}
    transaction = AsyncMock()
    session = SimpleNamespace(info={"ontology_id": 7}, begin_nested=lambda: transaction,
                              scalars=AsyncMock(side_effect=[[interface], [shared], [concrete]]))

    async def restore_properties(_session, content, *, release_id):
        concrete_property.data_type = content["order"]["totalAmount"]["type"]

    objects_builder = SimpleNamespace(section="objectTypes", restore_section=AsyncMock())
    properties_builder = SimpleNamespace(section="properties", restore_section=AsyncMock(side_effect=restore_properties))
    new_builder = SimpleNamespace(section=registered_section, restore_section=AsyncMock())
    with isolated_sections(objects_builder, properties_builder, new_builder):
        with pytest.raises(AppError, match="类型.*不兼容") as error:
            await restore_sections(session, snapshot, 42)

    assert error.value.code == "INTERFACE_CONTRACT_INVALID"
    objects_builder.restore_section.assert_awaited_once_with(session, snapshot["objectTypes"], release_id=42)
    properties_builder.restore_section.assert_awaited_once_with(session, snapshot["properties"], release_id=42)
    new_builder.restore_section.assert_not_awaited()
    assert interface.properties is slots
    assert interface.implementations is implementations
    assert transaction.__aexit__.await_args.args[0] is AppError
