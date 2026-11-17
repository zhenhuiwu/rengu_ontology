"""Real metadata paging and prompt construction, without business data or model calls."""

import json

import pytest

from app.core.errors import AppError
from app.modules.qa import resource_discovery as discovery
from app.modules.qa import task_agent
from tests.test_qa_goal_agent import task


def catalog(size):
    return {
        "schemaVersion": 3,
        "fingerprint": "fixture",
        "objects": [
            {
                "id": f"O{i:05}",
                "name": f"设备类型{i}",
                "properties": [
                    {"api": f"field{j}", "type": "string", "description": "说明" * 500} for j in range(25)
                ],
            }
            for i in range(size)
        ],
        "relations": [],
        "actions": [],
    }


def test_prompt_is_independent_of_catalog_size_and_tail_resource_remains_discoverable():
    small, large = catalog(10), catalog(5000)
    first = task_agent.prompt(task(contract=small), [])
    last = task_agent.prompt(task(contract=large), [])
    assert abs(len(json.dumps(first)) - len(json.dumps(last))) < 20
    assert "field24" not in json.dumps(last)
    found = discovery.search(large, "O04999")
    assert found["total"] == 1 and found["items"][0]["id"] == "O04999"
    result = discovery.read(large, "objects", "O04999", path=["properties"], offset=20)
    assert result["total"] == 25 and result["nextOffset"] is None
    assert result["data"][-1]["value"]["api"] == "field24"
    more = result["data"][-1]["value"]["description"]
    assert more["readMore"]
    text = discovery.read(large, "objects", "O04999", path=more["path"], offset=500)
    assert len(text["data"]) == 500 and text["nextOffset"] is None


def test_search_browsing_pages_and_read_enforce_visibility():
    source = catalog(23)
    source["objects"].append({"id": "SECRET", "name": "secret", "rowAccess": "none"})
    ids, offset = [], 0
    while offset is not None:
        page = discovery.search(source, "", offset=offset)
        ids.extend(item["id"] for item in page["items"])
        offset = page["nextOffset"]
        assert page["total"] == 23
    assert len(set(ids)) == 23 and "SECRET" not in ids
    with pytest.raises(AppError):
        discovery.read(source, "objects", "SECRET")
    with pytest.raises(AppError):
        discovery.read(source, "objects", "O00000", path=["properties", "900"])


def test_relation_discovery_uses_authorized_endpoint_names_and_fuzzy_fallback_only_when_needed():
    source = catalog(2)
    source["objects"][0]["name"] = "设备实例"
    source["objects"][1]["name"] = "类型字典"
    source["relations"] = [{"id": "L1", "name": "型号归属", "from": "O00000", "to": "O00001"}]
    result = discovery.search(source, "设备 类型", section="relations")
    assert result["items"][0]["fromName"] == "设备实例"
    assert result["items"][0]["toName"] == "类型字典"
    assert discovery.search(source, "设备和字典", section="relations")["items"][0]["id"] == "L1"
    assert discovery.search(catalog(100), "设备类型99")["total"] == 1


def test_discovery_decisions_are_typed_and_metadata_is_not_completion_evidence():
    row = task(contract=catalog(1))
    decision = task_agent.parse(
        json.dumps(
            {"kind": "read_definition", "section": "objects", "resourceId": "O00000", "path": ["properties"]}
        )
    )
    assert task_agent.validate(decision, row, []) == decision
    with pytest.raises(AppError):
        task_agent.parse('{"kind":"search_resources","query":"x","offset":-1}')
    with pytest.raises(AppError):
        task_agent.validate(decision, row, [], followup=True)
    from tests.test_qa_goal_agent import evidence, finish

    item = evidence(operation="read_definition")
    item.result = discovery.read(row.contract, "objects", "O00000")
    with pytest.raises(AppError):
        task_agent.validate(finish(), row, [item])


def test_data_tool_requires_definition_from_same_catalog_and_revision():
    from tests.test_qa_goal_agent import evidence

    row = task(contract=catalog(1))
    request = {
        "kind": "read_objects",
        "objectType": "O00000",
        "fields": ["field0"],
        "filters": {},
        "objectIds": [],
        "purpose": "核对字段",
    }
    with pytest.raises(AppError, match="先读取"):
        task_agent.validate(request, row, [])
    item = evidence(operation="read_definition")
    item.result = discovery.read(row.contract, "objects", "O00000")
    assert task_agent.validate(request, row, [item]) == request
    item.result["fingerprint"] = "stale"
    with pytest.raises(AppError, match="先读取"):
        task_agent.validate(request, row, [item])


def test_result_page_paths_start_at_the_actual_result_and_remain_addressable():
    result = {"resources": [{"receipt": {"result": {"sumSquares": 4}}}]}
    page = discovery.read_value(result, section="evidence", resource_id="r1s016", fingerprint="1",
                                path=["resources", 0, "receipt", "result"])
    assert page["data"] == {"sumSquares": 4}
    assert page["nextOffset"] is None
    for path, offset in [([True], 0), ([], -1), (["missing"], 0)]:
        with pytest.raises(AppError):
            discovery.read_value(result, section="evidence", resource_id="r1s016", fingerprint="1",
                                 path=path, offset=offset)
