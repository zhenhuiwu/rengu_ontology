"""Historical definition readers use one release snapshot, including missing old sections."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.common.context import ViewContext
from app.common.pagination import PageParams
from app.core.errors import NotFound
from app.modules.interfaces import history


SNAPSHOT = {
    "sharedProperties": {"amount": {"id": "amount", "name": "历史金额", "type": "decimal", "unit": "元", "description": "旧合同"}},
    "objectInterfaces": {"payable": {"id": "payable", "name": "历史应付", "description": "旧接口",
        "properties": [{"propertyId": "amount", "required": True}],
        "implementations": [{"objectType": "invoice", "mapping": {"amount": "old_amount"}}],
        "rules": [{"id": "old_rule", "name": "旧公共规则"}]}},
    "objectTypes": {"invoice": {"name": "历史发票"}},
    "properties": {"invoice": {
        "old_amount": {"api": "old_amount", "name": "历史票额", "type": "integer", "unit": "元"},
        "secret": {"api": "secret", "name": "敏感字段", "type": "string", "sensitive": True},
        "hidden": {"api": "hidden", "name": "隐藏字段", "type": "string", "visibility": "hidden"},
    }},
}


def test_pre_interface_release_has_empty_lists_and_missing_details():
    for section in ("sharedProperties", "objectInterfaces"):
        assert history.list_definitions({}, section, PageParams(page=99, size=10)) == {
            "items": [], "total": 0, "page": 1, "size": 10}
    for reader, code in ((history.shared_property_detail, "amount"), (history.interface_detail, "payable"),
                         (history.interface_rules, "payable")):
        with pytest.raises(NotFound):
            reader({}, code)


def test_interface_contract_and_member_metadata_come_from_same_snapshot():
    value = history.interface_detail(SNAPSHOT, "payable")
    assert value["name"] == "历史应付"
    assert value["lockVersion"] == 0
    assert value["resolvedProperties"] == [{"id": "amount", "name": "历史金额", "type": "number", "unit": "元",
                                            "description": "旧合同", "required": True}]
    assert value["implementations"] == [{"objectType": "invoice", "mapping": {"amount": "old_amount"},
        "name": "历史发票", "properties": [{"api": "old_amount", "name": "历史票额", "type": "number", "unit": "元"}]}]
    assert value["rules"] == [{"id": "old_rule", "name": "旧公共规则"}]


def test_historical_lists_filter_before_clamping_and_paginating():
    snapshot = {"sharedProperties": {f"p{index}": {"name": f"共同属性{index}", "type": "string"} for index in range(5)}}
    page = history.list_definitions(snapshot, "sharedProperties", PageParams(page=99, size=2), "共同")
    assert (page["total"], page["page"], page["size"]) == (5, 3, 2)
    assert [item["id"] for item in page["items"]] == ["p4"]
    assert history.list_definitions(snapshot, "sharedProperties", PageParams(), "%")["total"] == 0


def test_missing_historical_object_metadata_never_uses_current_fields():
    snapshot = deepcopy(SNAPSHOT)
    snapshot.pop("objectTypes")
    snapshot.pop("properties")
    member = history.interface_detail(snapshot, "payable")["implementations"][0]
    assert member["name"] == "invoice"
    assert member["properties"] == []
    snapshot.pop("sharedProperties")
    with pytest.raises(NotFound):
        history.interface_detail(snapshot, "payable")


def test_rules_reader_returns_historical_templates_without_mutating_snapshot():
    snapshot = deepcopy(SNAPSHOT)
    value = history.interface_rules(snapshot, "payable")
    assert value["interfaceLockVersion"] == 0
    value["items"][0]["name"] = "修改返回值"
    assert snapshot["objectInterfaces"]["payable"]["rules"][0]["name"] == "旧公共规则"


@pytest.mark.asyncio
async def test_load_snapshot_uses_requested_release_repository(monkeypatch):
    repository = SimpleNamespace(by_ver_or_404=AsyncMock(return_value=SimpleNamespace(snapshot=SNAPSHOT)))
    monkeypatch.setattr(history, "ReleaseRepo", lambda session: repository)
    value = await history.load_snapshot(object(), "v2026.10.1")
    repository.by_ver_or_404.assert_awaited_once_with("v2026.10.1")
    assert value == SNAPSHOT and value is not SNAPSHOT


@pytest.mark.asyncio
async def test_historical_routes_do_not_fall_back_to_current_service_and_keep_rule_permissions(monkeypatch):
    from app.modules.interfaces import router
    from app.modules.interfaces.rules import list_interface_rules

    monkeypatch.setattr(history, "load_snapshot", AsyncMock(return_value=SNAPSHOT))
    current = AsyncMock(side_effect=AssertionError("历史GET不得读取当前定义"))
    for method in ("list_definitions", "get_shared_property", "get_interface", "interface_detail"):
        monkeypatch.setattr(router.service, method, current)
    ctx = ViewContext(ver="v2026.10.1")
    user = SimpleNamespace(func={"object-types": "view"})
    assert (await router.shared_property("amount", None, ctx))["name"] == "历史金额"
    assert (await router.shared_properties(None, PageParams(), ctx))["total"] == 1
    detail = await router.object_interface("payable", None, user, ctx)
    assert detail["name"] == "历史应付" and "rules" not in detail
    page = await router.object_interfaces(None, PageParams(), user, ctx)
    assert "rules" not in page["items"][0]
    user.func["rules"] = "view"
    assert (await list_interface_rules("payable", None, user, ctx))["items"][0]["id"] == "old_rule"
    current.assert_not_awaited()
