"""Published definition portability without a database, worker, or business call."""

import ast
import json
import shutil
import subprocess

import pytest

from app.core.errors import AppError
from app.modules.delivery import logic_assets as assets


def test_condition_fixed_versions_and_only_contractual_locations_are_mapped():
    raw = {"name": "检查", "objectType": "part", "expression": {"kind": "all", "children": [
        {"kind": "condition", "condition": "check", "version": 8},
        {"kind": "metric", "metric": "cost", "metricVersion": "v3", "value": 10,
         "resourceVersion": "c" * 64, "query": {"filters": {"region": ["part"]}, "releaseVersion": "source-release"}},
        {"kind": "relation", "relation": "line", "resourceVersion": "a" * 64, "value": 1},
    ]}}
    portable, requirements = assets.portable("condition", raw)
    assert "resourceVersion" not in json.dumps(portable)
    assert "source-release" not in json.dumps(portable)
    assert [item["choicesFrom"] for item in requirements] == ["releases"]
    seen = []

    def version(kind, code, old):
        seen.append((kind, code, old))
        return 2 if type(old) is int else "v1"

    mapped = assets.visit("condition", portable, lambda kind, code, required: code + "-new", version)
    assert seen == [("condition", "check", 8), ("metric", "cost", "v3")]
    assert mapped["objectType"] == "part-new"
    check, metric, relation = mapped["expression"]["children"]
    assert (check["condition"], check["version"]) == ("check-new", 2)
    assert metric["query"]["filters"] == {"region-new": ["part"]}
    assert relation["relation"] == "line-new"


@pytest.mark.asyncio
async def test_saga_literals_require_destination_bindings_without_changing_call_signature():
    raw = {"api": "flow", "name": "转交", "enabled": True, "definition": {"failure": "compensate", "steps": [
        {"id": "assign", "name": "转交", "kind": "action", "target": "move", "version": "v4",
         "objectId": {"value": "source-item"}, "params": {"assigned": {"value": ["source-owner"]}},
         "compensation": {"target": "undo", "version": "v2", "objectId": {"value": "source-item"}}},
        {"id": "group", "name": "逐项", "kind": "foreach", "collection": {"id": "set", "version": 4},
         "calls": [{"target": "child", "version": 3}]},
    ]}, "objectParameters": [{"stepId": "assign", "parameter": "assigned", "objectType": "member", "multiple": True}]}
    template, requirements = assets.portable("automation", raw)
    assert "source-item" not in json.dumps([template, requirements])
    assert "source-owner" not in json.dumps([template, requirements])
    node = {"target": "automation", "draft": template, "requirements": requirements}
    mapped = assets.visit("automation", template, lambda kind, code, required: code + "-new",
                          lambda kind, code, revision: 1 if type(revision) is int else "v1")
    with pytest.raises(AppError) as exc:
        await assets.bind(None, None, node, {}, mapped)
    assert exc.value.code == "PACKAGE_MAPPING_INVALID"
    chosen = {r["key"]: f"destination-{i}" for i, r in enumerate(requirements)}
    bound, evidence = await assets.bind(None, None, node, {"assetBindings": chosen}, mapped)
    step, group = bound["definition"]["steps"]
    assert step["objectId"]["value"] == chosen["assign.object"]
    assert step["params"]["assigned"]["value"] == [chosen["assign.params.assigned.0"]]
    assert step["compensation"] == {"target": "undo-new", "version": "v1",
                                    "objectId": {"value": chosen["assign.compensationObject"]}}
    assert group["calls"] == [{"target": "child-new", "version": 1}]
    assert group["collection"] == {"id": "set-new", "version": 1}
    assert "inputs" not in bound["definition"]
    assert evidence == chosen


def test_saga_approval_connector_and_rule_reference():
    value = {"api": "flow", "name": "复核", "definition": {"steps": [
        {"id": "review", "name": "复核", "kind": "approval",
         "approval": {"assigneeId": "source-user", "escalateTo": "source-owner", "timeoutSeconds": 60}},
        {"id": "read", "name": "读取", "kind": "fetch", "target": "source.operation"},
    ]}}
    template, requirements = assets.portable("automation", value)
    assert "source-" not in json.dumps([template, requirements])
    assert "source.operation" not in json.dumps(template)
    assert [item["choicesFrom"] for item in requirements] == ["approvers", "approvers", "fetchOperations"]
    raw = {"trigger": {"automation": {"enabled": False, "id": "flow", "version": 3,
                                      "inputs": {"s": {"source": "literal", "value": "flow"}}}}}
    rule = assets.visit("rule", raw, lambda k, c, required: "target-flow", lambda k, c, v: 1)
    assert rule["trigger"]["automation"] == {**raw["trigger"]["automation"], "id": "target-flow", "version": 1}


def test_embedded_condition_remaps_fixed_pin():
    expr = ast.parse("({'v':2,'condition':{'id':'original','version':7}} == True)", mode="eval")
    for node in ast.walk(expr):
        if isinstance(node, ast.Dict):
            assets.condition_literal(node, lambda kind, code, required: "target", lambda kind, code, old: 1)
    assert ast.literal_eval(expr.body.left) == {"v": 2, "condition": {"id": "target", "version": 1}}


@pytest.mark.asyncio
async def test_identity_predicate_requires_selected_objects_and_preserves_numeric_comparison():
    raw = {"name":"选择", "objectType":"part", "expression":{
        "kind":"field", "field":"pk", "op":"in", "value":[87354, 81793]},
        "localValues":[{"node":0, "site":"field", "field":"pk", "objectType":"part"}]}
    template, requirements = assets.portable("condition", raw)
    assert "87354" not in json.dumps([template, requirements])
    assert requirements[0]["input"] == "objectIds"
    node = {"draft":template, "target":"condition", "requirements":requirements}
    value, _ = await assets.bind(None, None, node, {"assetBindings":{"comparison.0":["912", "913"]}}, template)
    assert value["expression"]["value"] == [912, 913]


@pytest.mark.asyncio
async def test_browser_json_round_trip_of_exported_application_manifest(monkeypatch):
    from app.modules.delivery import object_bindings, service

    runtime = shutil.which("node")
    if runtime is None:
        pytest.skip("此交付测试使用前端 Node.js 运行时进行 JSON 往返")
    definition = {"name": "分数", "api": "score", "pk": "id", "properties": [
        {"api": "id", "name": "编号", "type": "string"},
        {"api": "value", "name": "得分", "type": "decimal"},
    ]}
    definitions = {
        "object/score": {"target": "object", "id": "score", "definitionVersion": None, "draft": definition},
        "condition/quality": {"target": "condition", "id": "quality", "definitionVersion": "v1", "draft": {
            "name": "合格", "objectType": "score", "expression": {"kind": "field", "field": "value", "op": "gte", "value": 95.0}}},
    }

    async def inventory(*args):
        return [{"key": key, "target": n["target"], "id": n["id"], "name": n["draft"]["name"],
                 "api": n["draft"].get("api", n["id"])} for key, n in definitions.items()]

    async def read(session, user, key):
        return definitions[key]

    async def requirement(*args):
        return {"kind":"dataBinding", "object":"score", "primaryKey":"id", "mode":"managed",
                "readProperties":["id","value"], "writeProperties":["value"]}

    monkeypatch.setattr(service, "access", lambda *args: None)
    monkeypatch.setattr(service, "package_catalog", inventory)
    monkeypatch.setattr(service, "package_node", read)
    monkeypatch.setattr(object_bindings, "source_requirement", requirement)
    exported = await service.export_package(None, None, "质量判断", ["condition/quality"])
    result = subprocess.run([runtime, "-e", "process.stdout.write(JSON.stringify(JSON.parse(require('fs').readFileSync(0,'utf8'))))"],
                            input=json.dumps(exported, ensure_ascii=False), encoding="utf-8", check=True, capture_output=True)
    imported = json.loads(result.stdout)
    assert type(imported["nodes"]["condition/quality"]["draft"]["expression"]["value"]) is int
    assert service.validate_manifest(imported) == ["object/score", "condition/quality"]
