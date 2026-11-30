from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.modules.delivery import workshop_assets as assets
from app.modules.delivery.contracts import digest, remap
from app.modules.delivery.service import validate_manifest
from app.modules.qa.models import CardViz


def test_application_manifest_requires_workshop_collection_and_metric_pin():
    fixture = Path(__file__).resolve().parents[2] / "docs/ai/delivery-workshop-acceptance-package.json"
    manifest = json.loads(fixture.read_text(encoding="utf-8"))
    order = validate_manifest(manifest)
    page = manifest["nodes"]["workshop/review_page"]
    assert all(order.index(dep) < order.index("workshop/review_page") for dep in page["dependsOn"])
    draft = remap(page["draft"], {("object", "delivery_review_item"): "O7", ("collection", "set_review"): "S1",
        ("metric", "delivery_review_count"): "M2"}, "workshop", version_mapping={("metric", "delivery_review_count"): "v4"},
        application=True)
    assert draft["workshop"]["objectType"] == "O7" and draft["workshop"]["collectionId"] == "S1"
    assert draft["cards"][0]["metricId"] == "M2" and draft["cards"][0]["query"]["metricVersion"] == "v4"
    assert draft["cards"][1]["query"]["rootMetricCode"] == "M2"
    assert draft["workshop"]["filters"] == {"phase": ["待复核"]}
    broken = deepcopy(manifest)
    broken["nodes"]["workshop/review_page"]["dependsOn"].remove("collection/set_review")
    broken["digest"] = digest({k: v for k, v in broken.items() if k != "digest"})
    with pytest.raises(AppError) as missing:
        validate_manifest(broken)
    assert missing.value.code == "PACKAGE_DEPENDENCY_MISSING"


@pytest.mark.asyncio
async def test_workshop_maps_nested_identity_literals_without_erasing_other_filters():
    config = {"objectType": "product", "kw": "needle", "objectIds": ["source-item"],
              "filters": {"status": ["product"]}, "widgets": ["object_table"],
              "expression": {"kind": "filter", "source": {"kind": "base", "objectType": "product"},
                             "filters": {"key": {"op": "eq", "value": 413}}}}
    catalog = {"objects": [{"id": "product", "primaryKey": "key",
        "properties": [{"api": "key", "pk": True}, {"api": "status", "type": "string"}]}], "relations": []}
    draft = {"name": "范围", "workshop": config, "cards": []}
    assets._protect_scopes("workshop", draft, catalog)
    portable, needs = assets.portable("workshop", draft)
    assert "source-item" not in json.dumps(portable) and "413" not in json.dumps(portable)
    assert [(r["input"], r["objectType"]) for r in needs] == [("objectIds", "product"), ("objectId", "product")]
    mapped = assets.visit("workshop", portable, lambda kind, code, required: "dest", lambda *args: args[-1])
    node = {"target": "workshop", "draft": portable, "requirements": needs}
    with pytest.raises(AppError):
        await assets.bind(None, None, node, {}, mapped)
    bound, evidence = await assets.bind(None, None, node, {"assetBindings": {
        needs[0]["key"]: ["selected-item"], needs[1]["key"]: "912"}}, mapped)
    assert bound["_resolvedInputs"] == {needs[0]["key"]: ["selected-item"], needs[1]["key"]: 912}
    assert len(evidence) == 2
    assert mapped["workshop"]["filters"] == {"status": ["product"]}
    assert mapped["workshop"]["kw"] == "needle"


def test_physical_card_bindings_exclude_source_paths_and_preserve_layout_and_time_policy():
    def card(viz, kind, **query):
        return SimpleNamespace(title=viz.value, viz=viz, pending_cr=None,
                               sem_plan={"execution": {"kind": kind, "query": query}})
    series = card(CardViz.timeseries, "timeseries-query-v1", datasourceCode="source-db", pathOrTable="private.path",
                  window="7d", agg="sum", interval="2h", tagFilters={"device": "private-key"})
    containers = card(CardViz.metric_tree, "metric-system-v1", containerCodes=["source-container"],
                      rootMetricCode="sales", mode="tree", period="month")
    draft = {"name": "组合图", "workshop": {"objectType": "object", "widgets": ["report_cards", "object_table"]},
             "cards": [assets._card_definition(series), assets._card_definition(containers)]}
    stored, requirements = assets.portable("workshop", draft)
    payload = json.dumps([stored, requirements])
    assert all(secret not in payload for secret in ("source-db", "private.path", "private-key", "source-container"))
    assert stored["cards"][0]["series"]["window"] == "7d"
    assert "startTime" not in stored["cards"][0]["series"]
    assert stored["cards"][0]["requiresTags"]
    assert stored["cards"][0]["destinationSeries"] and requirements[0]["choicesFrom"] == "workshopSeries"
    legacy_series = deepcopy(draft["cards"][0])
    legacy_series.pop("requiresMeasurements")
    legacy_series.pop("destinationSeries")
    legacy_series["destinationCard"] = True
    _, old_requirements = assets.portable("workshop", {**draft, "cards": [legacy_series]})
    assert old_requirements[0]["choicesFrom"] == "workshopCards_timeseries_timeseries-query-v1"
    assert stored["cards"][1]["query"]["period"] == "month"
    mapped = assets.visit("workshop", stored, lambda kind, code, required: "mapped-" + code, lambda *args: args[-1])
    assert mapped["cards"][1]["query"]["rootMetricCode"] == "mapped-sales"
    assert len(requirements) == 2


def test_historical_cache_only_card_requires_a_local_replacement():
    card = SimpleNamespace(title="旧卡片", viz=CardViz.table, pending_cr=None, sem_plan={},
                           result_cache={"items": [{"id": "source-instance"}]})
    draft = {"name": "保留旧卡片", "workshop": {"objectType": "object"}, "cards": [assets._card_definition(card)]}
    portable, requirements = assets.portable("workshop", draft)
    assert "source-instance" not in json.dumps(portable)
    assert portable["cards"][0]["title"] == "旧卡片"
    assert requirements[0]["choicesFrom"] == "workshopCards_table_destination-query-v1"
