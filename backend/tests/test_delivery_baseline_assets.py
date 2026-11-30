from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError
from app.modules.delivery import baseline_assets as assets
from app.modules.delivery.contracts import dependency_pins, references, remap


def examples():
    directory = Path(__file__).resolve().parents[2] / "frontend/src/assets/examples"
    return [case for name in ("procurement-acceptance", "cross-source-acceptance")
            for case in json.loads((directory / (name + ".json")).read_text(encoding="utf-8"))["cases"]]


def test_seven_use_case_dependencies_and_pins_follow_the_imported_definitions():
    draft = {"api": "sample", "name": "可迁移应用", "cases": examples()}
    aliases = {("object", "po_line"): {"object/po_line"}, ("metric", "metric_9ac9d5c5ef2d21b3"): {"metric/M1"},
               ("evalQuestion", "EQ-c22f5ae851cd4833995d"): {"evalQuestion/Q1"},
               ("action", "external_followup_status"): {"action/A1"}, ("action", "submit_followup_ticket"): {"action/A2"},
               ("automation", "flow_545633d23d42f7a8"): {"automation/F1"}, ("object", "capacity_order"): {"object/O2"},
               ("relation", "capacity_receipts"): {"relation/R1"}}
    assert references("businessBaseline", draft, aliases, application=True) == set.union(*aliases.values())
    assert dependency_pins("businessBaseline", draft, application=True) == [
        {"target": "metric", "id": "metric_9ac9d5c5ef2d21b3", "version": "v1"}]
    mapped = remap(draft, {k: "dst-" + k[1] for k in aliases}, "businessBaseline",
                   version_mapping={("metric", "metric_9ac9d5c5ef2d21b3"): "v4"}, application=True)
    cases = mapped["cases"]
    assert cases[0]["query"]["expression"]["source"]["objectType"] == "dst-po_line"
    assert cases[1]["query"]["metricVersion"] == "v4"
    assert cases[2]["questionId"].startswith("dst-")
    assert all(cases[i]["actionId"].startswith("dst-") for i in (3, 4))
    assert cases[5]["automationId"].startswith("dst-")
    assert cases[6]["pageQuery"]["expression"]["relationId"] == "dst-capacity_receipts"
    assert cases[0]["expected"] == draft["cases"][0]["expected"]


@pytest.mark.asyncio
async def test_destination_interface_and_runtime_samples_keep_aggregate_and_page_in_sync():
    capacity = examples()[-1]
    expr = {"kind": "filter", "source": {"kind": "interface", "interfaceId": "source-interface"}, "kw": "old"}
    for key in ("pageQuery", "aggregateQuery"):
        capacity[key]["expression"] = deepcopy(expr)
    value, slots = assets.portable("businessBaseline", {"api":"cap", "name":"容量", "cases":[capacity]})
    fixture = json.loads(next(r["source"] for r in slots if r.get("input") == "json"))
    fixture["expression.kw"] = "new"
    option = {"assetBindings": {"0.fixture": fixture, "0.source.interface": "target-interface"}}
    user = SimpleNamespace(func={"object-types": "view"}, ontology_id=3)
    session = SimpleNamespace(scalar=AsyncMock(return_value=9))
    result, evidence = await assets.bind(session, user, {"target":"businessBaseline","draft":value,
                                        "requirements":slots}, option, value)
    query = result["cases"][0]
    assert query["aggregateQuery"]["expression"] == query["pageQuery"]["expression"] == {
        "kind":"filter", "source":{"kind":"interface","interfaceId":"target-interface"}, "kw":"new"}
    assert evidence["0.source.interface"] == ["target-interface", 9]
    assert value["cases"][0]["pageQuery"]["expression"]["kw"] == "old"


def test_no_run_receipts_or_credentials_are_valid_package_fields():
    draft = {"api": "sample", "name":"清单", "cases":[examples()[0]]}
    with pytest.raises(AppError):
        assets.clean("businessBaseline", {**draft, "evidence":{"runId":"R"}})
    draft["cases"][0]["expected"]["rows"] = [{"password":"example"}]
    with pytest.raises(ValueError):
        assets.clean("businessBaseline", draft)
