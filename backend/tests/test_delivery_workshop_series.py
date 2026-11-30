from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.modules.delivery import workshop_series as series


def _source(model="table", **fields):
    ds = SimpleNamespace(code="target", database="site", tsdb_config_json={"iotdbModel": model, "allowedPattern": "sensor_*"}
                         if model == "table" else {"iotdbModel": "tree", "scopePrefix": "root.site"},
                         lock_version=2)
    if model == "tree":
        ds.database = "root.site"
    return {"kind": "datasource", "connection": ds, **fields}


def test_location_checks_actual_connection_scope_and_keeps_row_tags_and_measurements():
    source = _source(measurements=["pressure", "temp"])
    binding = series.SeriesBinding(source="table", pathOrTable="sensor_log", measurements=["pressure"],
                                   tagFilters={"line": 3})
    got = series._location(source, binding, ["sensor_log"], {"device": "b"}, {"requiresTags": True})
    assert got == {"datasourceCode": "target", "pathOrTable": "sensor_log", "measurements": ["pressure"],
                   "tagFilters": {"line": 3, "device": "b"}}
    with pytest.raises(AppError):
        series._location(source, binding.model_copy(update={"measurements": ["other"]}), ["sensor_log"], {}, {})
    with pytest.raises(AppError):
        series._location(source, binding, ["sensor_log"], {"line": 2}, {})
    with pytest.raises(AppError):
        series._location(source, binding.model_copy(update={"path_or_table": "private_log"}), ["private_log"], {}, {})


def test_tree_query_cannot_discard_tag_scope_or_replace_specific_series_with_wildcard():
    source = _source("tree")
    binding = series.SeriesBinding(source="field", measurements=["temp"])
    assert series._location(source, binding, ["root.site.one"], {}, {})["pathOrTable"] == "root.site.one"
    with pytest.raises(AppError):
        series._location(source, binding, ["root.other.one"], {}, {})
    with pytest.raises(AppError):
        series._location(source, binding, ["root.site.one"], {}, {"requiresTags": True})
    with pytest.raises(AppError):
        series._location(source, binding.model_copy(update={"measurements": ["*"]}), ["root.site.one"], {}, {})
    with pytest.raises(AppError):
        series._location(source, binding.model_copy(update={"measurements": []}), ["root.site.one"], {},
                         {"requiresMeasurements": True})


@pytest.mark.asyncio
async def test_destination_connection_alone_can_bind_and_saved_location_is_rechecked(monkeypatch):
    source = _source()

    async def definitions(session, user, selected, operation):
        return {"datasource/target": source}

    async def authorized(session, user, plan):
        assert plan["query"]["datasourceCode"] == "target"

    monkeypatch.setattr(series, "_definitions", definitions)
    monkeypatch.setattr(series.page_execution, "authorize_timeseries_access", authorized)
    binding = {"source": "datasource/target", "pathOrTable": "sensor_log", "measurements": ["temp"], "tagFilters": {"line": 8}}
    card = {"requiresTags": True, "requiresMeasurements": True, "series": {"mode": "downsample", "agg": "AVG", "window": "7d"}}
    fields, basis = await series.resolve(None, None, binding, card)
    plan = fields["sem_plan"]["execution"]
    assert plan["query"]["window"] == "7d" and basis["location"]["tagFilters"] == {"line": 8}
    await series.authorize_saved(None, None, plan)
    plan["query"]["tagFilters"] = {}
    with pytest.raises(AppError):
        await series.authorize_saved(None, None, plan)
