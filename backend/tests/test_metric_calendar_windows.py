from datetime import date

from app.modules.static.metric_program import evaluate, previous_bucket
from app.modules.static.metric_trial import parse_formula


def test_calendar_windows_keep_day_and_iso_week_alignment():
    assert previous_bucket("MOM", date(2024, 3, 31), "day", 1) == date(2024, 2, 29)
    assert previous_bucket("YOY", date(2024, 2, 29), "day", 1) == date(2023, 2, 28)
    assert previous_bucket("YOY", date(2020, 12, 28), "week", 1) is None


async def test_calendar_windows_compare_the_original_group_and_keep_zero_undefined():
    points = [
        {"date": "2024-02-01", "value": "4", "dimensions": {"team": "A"}},
        {"date": "2025-01-01", "value": "0", "dimensions": {"team": "A"}},
        {"date": "2025-02-01", "value": "6", "dimensions": {"team": "A"}},
    ]

    async def load(code, version, padding):
        assert (code, version) == ("volume", "v1")
        assert padding in (31, 366)
        return {"rows": points}

    for name, expected in (("MOM", None), ("YOY", "50.0")):
        value = await evaluate(parse_formula(f"{name}(METRIC('volume','v1'))"), load,
                               period="month", snapshot=False, start=date(2025, 2, 1), end=date(2025, 2, 28))
        assert value["rows"] == [{"date": "2025-02-01", "dimensions": {"team": "A"}, "value": expected}]
