"""Display-only time regressions; definitions are not executed by local acceptance."""

import csv
import io
import zipfile
from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime

from app.core import schema
from app.modules.qa import chain, explore_api, service


def test_seconds_display_preserves_precise_transfer_and_date_contract(monkeypatch):
    monkeypatch.setattr(schema, "_tz", lambda: ZoneInfo("Asia/Shanghai"))
    original = datetime.fromisoformat("2026-11-05T07:14:07.710833+00:00")
    assert schema.display_time(original) == "2026-11-05 15:14:07"
    assert schema.display_time(original.replace(tzinfo=None)) == "2026-11-05 07:14:07"
    assert schema.display_time(original.isoformat(), "timestamp") == "2026-11-05 15:14:07"
    assert schema.display_time("2026-11-05T07:14:07.710833Z", "timestamp") == "2026-11-05 15:14:07"
    assert schema.display_time("2026-11-05 07:14", "timestamp") == "2026-11-05 07:14:00"
    assert schema.display_time(date(2026, 11, 5)) == "2026-11-05"
    assert schema.display_time("2026-11-05", "timestamp") == "2026-11-05"
    assert schema.display_time(original.isoformat()) == original.isoformat()
    assert schema.display_time(1793862847, "timestamp") == 1793862847
    assert schema.display_time("not-a-time", "timestamp") == "not-a-time"
    saved = {"at": original.isoformat(), "id": original.isoformat()}
    projected = schema.display_time_fields(saved, ("at",))
    assert projected == {"at": "2026-11-05 15:14:07", "id": original.isoformat()}
    assert saved["at"] == original.isoformat()

    class Display(schema.ApiModel):
        at: schema.DateTimeMin

    class Transfer(schema.ApiModel):
        at: AwareDatetime

    assert Display(at=original).model_dump(mode="json")["at"] == "2026-11-05 15:14:07"
    assert Display(at="2026-11-05 07:14").at.hour == 7
    assert Display(at=original).model_dump()["at"] == original
    assert datetime.fromisoformat(Transfer(at=original).model_dump(mode="json")["at"]) == original
    assert original.microsecond == 710833 and original.utcoffset().total_seconds() == 0


def test_ontology_property_results_and_exports_share_typed_display(monkeypatch):
    monkeypatch.setattr(schema, "_tz", lambda: ZoneInfo("Asia/Shanghai"))
    original = datetime.fromisoformat("2026-11-05T07:14:07.710833+00:00")
    assert chain._cell(original) == "2026-11-05 15:14:07"
    assert chain._cell(date(2026, 11, 5)) == "2026-11-05"
    binding = SimpleNamespace(title="id", out=["id", "at", "day"], props={
        "id": SimpleNamespace(data_type="string"), "at": SimpleNamespace(data_type="timestamp"),
        "day": SimpleNamespace(data_type="date"),
    })
    row = {"__id": "1", "id": original.isoformat(), "at": original.isoformat(), "day": "2026-11-05"}
    values = explore_api._item(binding, row)["values"]
    assert values == {"id": original.isoformat(), "at": "2026-11-05 15:14:07", "day": "2026-11-05"}
    assert schema.temporal_columns([[original, date(2026, 11, 5), original.isoformat(), 1]]) == {
        0: "timestamp", 1: "date", 2: "text",
    }
    assert schema.temporal_columns([[original.isoformat(), original, 1, None], [None, "ID-1", 2, None]]) == {
        0: "text", 1: "text",
    }
    columns = [{"key": "at", "title": "时间", "dataType": "timestamp"}, {"key": "id", "title": "编号"}]
    output = list(csv.reader(io.StringIO(service.export_csv(columns, [row]).decode("utf-8-sig"))))
    assert output[1] == ["2026-11-05 15:14:07", original.isoformat()]
    with zipfile.ZipFile(io.BytesIO(service.export_xlsx(columns, [row]))) as archive:
        xml = archive.read("xl/worksheets/sheet1.xml").decode()
    assert "2026-11-05 15:14:07" in xml and original.isoformat() in xml


def test_declared_year_first_source_formats_normalize_without_guessing(monkeypatch):
    monkeypatch.setattr(schema, "_tz", lambda: ZoneInfo("Asia/Shanghai"))
    for value in ("2026/11/05 07:14:07.710833+00:00", "2026.11.05T07:14:07.710833Z",
                  "2026年11月5日 7时14分7.710833秒+00:00"):
        assert schema.display_time(value, "timestamp") == "2026-11-05 15:14:07"
        assert schema.display_time(value, "date") == "2026-11-05"
        assert schema.display_time(value) == value
    for value in ("2026/1/5", "2026.01.05", "2026年1月5日"):
        assert schema.display_time(value, "date") == "2026-01-05"
        assert schema.display_time(value, "timestamp") == "2026-01-05"
    assert schema.display_time("2026年11月5日7时14分", "timestamp") == "2026-11-05 07:14:00"
    for value in ("05/11/2026", "20261105071407", "1793862847", "2026/02/30 07:14:07",
                  "2026.11/05 07:14:07", "2026年11月5日25时14分7秒", "编号2026/11/05"):
        assert schema.display_time(value, "timestamp") == value
