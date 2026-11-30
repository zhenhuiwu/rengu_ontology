"""Focused query contracts; not part of the frontend acceptance execution."""
import asyncio
from types import SimpleNamespace
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.modules.dynamic.rule_runtime import date_number
from app.modules.qa.interface_query import InterfaceSearch
from app.modules.ontology_algebra.duck_runtime import decode, encode, federation
from app.modules.interfaces.inheritance import slots, members
from app.core.errors import AppError


def test_inheritance_projects_members_and_rejects_conflicts():
    definitions = {
        "Base": {"properties": [{"propertyId": "status", "required": True}]},
        "Child": {"parents": ["Base"], "properties": [{"propertyId": "score"}],
                  "implementations": [{"objectType": "Device", "mapping": {"status": "state", "score": "rating"}}]},
    }
    assert {p["propertyId"] for p in slots("Child", definitions)} == {"status", "score"}
    assert members("Base", definitions) == [{"objectType": "Device", "mapping": {"status": "state"}}]
    definitions["Base"]["implementations"] = [{"objectType": "Device", "mapping": {"status": "wrong"}}]
    with pytest.raises(AppError):
        members("Base", definitions)
    definitions["Base"]["parents"] = ["Child"]
    with pytest.raises(AppError):
        slots("Child", definitions)


def test_nested_or_is_bounded_and_dates_share_absolute_time():
    query = InterfaceSearch.model_validate({"where": {"logic": "or", "items": [
        {"propertyId": "score", "op": "gt", "value": 10},
        {"logic": "and", "items": [{"propertyId": "score", "op": "lt", "value": 5}]},
    ]}})
    assert query.where.items[1].logic == "and"
    with pytest.raises(ValidationError):
        InterfaceSearch.model_validate({"where": {"logic": "or", "items": []}})
    assert date_number("2026-11-09T08:00:00+08:00") == date_number(datetime(2026, 11, 9, tzinfo=timezone.utc))
    assert date_number("2026-11-09") == date_number(date(2026, 11, 9))


@pytest.mark.asyncio
@pytest.mark.parametrize("deep_offset", [1, 32768])
async def test_global_numeric_sort_and_weighted_aggregation(monkeypatch, deep_offset):
    from app.modules.ontology_algebra import duck_runtime

    monkeypatch.setattr(duck_runtime, "DEEP_PAGE_OFFSET", deep_offset)
    async with federation() as engine:
        table = await engine.stage({"id": "string", "score": "number"})
        await engine.append(table, [{"id": str(index), "score": score}
                                   for index, score in enumerate((2, 10, 6, None), 1)])
        page, total, _, _ = await engine.select(table, fields=["id"], sort=[("score", "asc")], page=2, size=2)
        assert total == 4 and [row["id"] for row in page] == ["2", "4"]
        result, _, _, kinds = await engine.select(table, fields=[], page=1, size=10,
            aggregates=[("mean", "avg", "score"), ("total", "count", None)])
        assert {key: decode(value, kinds[key], integral_numbers=True) for key, value in result[0].items()} == {
            "mean": 6, "total": 4,
        }


def test_date_rule_keeps_source_time_for_display():
    from sqlalchemy import Column, DateTime, MetaData, Table
    from app.modules.dynamic.rule_runtime import Expression, parse_expression
    prop = SimpleNamespace(api_name="observed_at", display_name="观测时间", data_type="datetime",
        source_column="observed_at", backing_column=None, is_sensitive=False, visibility="public", transform=None)
    obj = SimpleNamespace(code="Observation", api_name="Observation", display_name="观测", properties=[prop])
    gov = SimpleNamespace(source_sql=None, storage_kind="elasticsearch", projection=None,
        table=Table("observations", MetaData(), Column("observed_at", DateTime(timezone=True))))
    expression = Expression(parse_expression("date_value(Observation.observed_at) > 0"), obj, gov)
    matched, display = asyncio.run(expression.run({"observed_at": "2026-11-06T09:00:00Z"}, datetime.now(timezone.utc)))
    assert matched and "2026-11-06 17:00:00" in display and "1793955600" not in display


@pytest.mark.asyncio
async def test_decimal_values_keep_digits_beyond_default_context():
    amount = "12345678901234567890123456789.123456789"
    assert encode(amount, "number") == amount
    async with federation() as engine:
        table = await engine.stage({"amount": "number"})
        await engine.append(table, [{"amount": amount}, {"amount": "0.000000001"}])
        result, _, _, _ = await engine.select(table, fields=[], page=1, size=1,
            aggregates=[("total", "sum", "amount")])
    assert Decimal(result[0]["total"]) == Decimal("12345678901234567890123456789.123456790")
