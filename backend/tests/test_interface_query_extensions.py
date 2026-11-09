"""Focused query contracts; not part of the frontend acceptance execution."""
import sqlite3
import asyncio
from types import SimpleNamespace
from datetime import date, datetime, timezone

import pytest
from pydantic import ValidationError

from app.modules.dynamic.rule_runtime import date_number
from app.modules.qa.interface_query import InterfaceSearch
from app.modules.qa.interface_results import ExactAverage, ExactSum, comparison, select_result, scalar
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


def test_global_numeric_sort_and_weighted_aggregation():
    with sqlite3.connect(":memory:") as db:
        db.create_collation("c0", comparison("number"))
        db.create_aggregate("exact_sum", 1, ExactSum)
        db.create_aggregate("exact_avg", 1, ExactAverage)
        db.execute("CREATE TABLE rows(object_type TEXT,object_id TEXT,payload TEXT,c0 TEXT COLLATE c0)")
        db.executemany("INSERT INTO rows VALUES(?,?,?,?)", [
            ("A", "1", '{"id":"1"}', "2"), ("A", "2", '{"id":"2"}', "10"),
            ("B", "3", '{"id":"3"}', "6"), ("B", "4", '{"id":"4"}', None),
        ])
        fields = {"score": {"name": "评分", "type": "number"}}
        page = select_result(db, InterfaceSearch.model_validate({"size": 2, "page": 2,
            "sort": [{"propertyId": "score", "direction": "asc"}]}), fields, {"score": "c0"})
        assert [row["id"] for row in page["items"]] == ["2", "4"]
        query = InterfaceSearch.model_validate({"aggregates": [
            {"id": "mean", "op": "avg", "propertyId": "score"}, {"id": "total", "op": "count"},
        ]})
        result = select_result(db, query, fields, {"score": "c0"})
        assert result["items"][0]["values"] == {"mean": 6, "total": 4}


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


def test_decimal_values_keep_digits_beyond_default_context():
    amount = "123456789012345678901234567890.123456789"
    assert scalar(amount, "number") == amount
    total = ExactSum()
    total.step(amount)
    total.step("0.000000001")
    assert total.finalize() == "123456789012345678901234567890.123456790"
