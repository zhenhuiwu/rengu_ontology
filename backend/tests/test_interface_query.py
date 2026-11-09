"""Regression definitions; runtime business validation uses the real frontend and HTTP gateway."""

import pytest
from pydantic import ValidationError
from sqlalchemy import Integer, column

from app.core.errors import AppError
from app.modules.interfaces.service import canonical_type
from app.modules.qa.interface_query import InterfaceFilter, _literal, validate_filters


def test_missing_value_cannot_be_silently_interpreted_as_null():
    with pytest.raises(ValidationError):
        InterfaceFilter(property_id="reading", op="eq")
    assert InterfaceFilter(property_id="reading", op="eq", value=None).value is None


@pytest.mark.parametrize("op,value", [("gte", "40"), ("gt", None), ("in", [10, None]), ("eq", True)])
def test_interface_filter_does_not_guess_numeric_literals(op, value):
    with pytest.raises(AppError):
        validate_filters([InterfaceFilter(property_id="reading", op=op, value=value)],
                         {"reading": {"type": "number"}}, canonical_type)


def test_large_interface_integer_is_rejected_at_actual_column_range_without_float_overflow():
    value = 10 ** 400
    validate_filters([InterfaceFilter(property_id="reading", op="eq", value=value)],
                     {"reading": {"type": "number"}}, canonical_type)
    with pytest.raises(AppError):
        _literal(column("reading", Integer), value, "number", "reading")


def test_optional_interface_field_still_has_request_type_validation():
    with pytest.raises(AppError):
        validate_filters([InterfaceFilter(property_id="optional", op="gt", value="2026-11-07")],
                         {"optional": {"type": "string"}}, canonical_type)


def test_interface_source_times_are_seconds_without_mutating_metadata_or_scalar_types(monkeypatch):
    from copy import deepcopy
    from datetime import datetime, timedelta, timezone

    from app.core import schema
    from app.modules.data.external_mirror import display_source_metadata

    monkeypatch.setattr(schema, "_tz", lambda: timezone(timedelta(hours=8)))
    source = {
        "objectType": "2026-11-07T01:02:03Z", "dataVersion": 7, "deletionsAligned": True,
        "dataUpdatedAt": "2026-11-07T01:02:03.456Z", "dataCheckedAt": None,
        "dataSources": [{"dataPublishedAt": datetime(2026, 11, 7, 1, 2, 4, 123, tzinfo=timezone.utc)}],
        "cdc": {"lastAppliedAt": "2026-11-07T01:02:05Z", "pendingCount": 2},
    }
    original = deepcopy(source)
    displayed = display_source_metadata(source)
    assert displayed["dataUpdatedAt"] == "2026-11-07 09:02:03"
    assert displayed["dataSources"][0]["dataPublishedAt"] == "2026-11-07 09:02:04"
    assert displayed["cdc"]["lastAppliedAt"] == "2026-11-07 09:02:05"
    assert type(displayed["dataVersion"]) is int and displayed["deletionsAligned"] is True
    assert type(displayed["cdc"]["pendingCount"]) is int and displayed["dataCheckedAt"] is None
    assert displayed["objectType"] == source["objectType"]
    assert source == original
