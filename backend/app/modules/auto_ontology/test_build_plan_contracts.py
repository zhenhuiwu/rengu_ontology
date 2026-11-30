"""Targeted regression definitions. No database, model calls, or external execution."""

import pytest
from pydantic import ValidationError

from app.modules.auto_ontology.assistant_contracts import clean_json
from app.modules.auto_ontology.build_plans import PlanIn, resolve_patch
from app.modules.auto_ontology.definition_edit import edit_sections, replacement_patch
from app.modules.delivery.contracts import dependency_pins, portable, references, remap, rename_function_source
from app.modules.delivery.sdk import generate as generate_sdk, schema_type, ts_type


def test_dependency_contract_and_real_saved_identity():
    value = PlanIn.model_validate({"title": "订单构建", "steps": [
        {"key": "orders", "target": "object", "patch": {"api": "Order", "name": "订单"}},
        {"key": "created", "target": "event", "dependsOn": ["orders"], "patch": {"api": "OrderCreated", "objKind": "${orders}"}},
    ]})
    steps = [{**step.model_dump(), "state": "pending"} for step in value.steps]
    with pytest.raises(Exception, match="请先完成依赖步骤"):
        resolve_patch(steps, steps[1])
    steps[0].update(state="applied", receipt={"targetId": "Order-actual"})
    assert resolve_patch(steps, steps[1])["objKind"] == "Order-actual"
    steps[1]["dependsOn"] = []
    with pytest.raises(ValidationError):
        PlanIn.model_validate({"title": value.title, "steps": [{k: v for k, v in step.items() if k in {"key", "target", "targetId", "dependsOn", "patch"}} for step in steps]})


def test_generation_errors_locate_contract_failure_without_raw_input():
    from app.modules.auto_ontology.build_plans import generation_error
    with pytest.raises(ValidationError) as caught:
        PlanIn.model_validate({"title": "绑定", "steps": [{"key": "binding", "target": "read_binding", "patch": {}}]})
    error = generation_error(caught.value, "核对原定义")
    assert "steps.0.patch" in error.message
    assert all("input" not in issue for issue in error.details["issues"])
    rejected = generation_error(ValueError("Bearer private-value"), "生成")
    assert "private-value" not in rejected.message


def test_row_patch_preserves_other_configuration_and_explicit_delete():
    base = {"params": [
        {"api": "id", "name": "编号", "type": "字符串", "required": True, "def": "", "rule": ""},
        {"api": "value", "name": "值", "type": "数字", "required": False, "def": "3", "rule": ">0"},
    ], "config": {"sysId": "SYS-1", "endpoint": "/apply", "idemKey": "id"}}
    result = edit_sections("action", base, {"params": [{"api": "value", "name": "新值"}], "config": {"endpoint": "/v2/apply"}})
    params = next(section for section in result if section["section"] == "params")
    assert params["rows"][0]["after"] == {**base["params"][1], "name": "新值"}
    assert len(params["rows"]) == 1
    config = next(section for section in result if section["section"] == "config")
    assert config["rows"][0]["after"] == {**base["config"], "endpoint": "/v2/apply"}
    deleted = edit_sections("action", base, {"params": [{"api": "value", "_delete": True}]})
    assert deleted[0]["rows"][0]["op"] == "delete"
    assert base["params"][1]["name"] == "值"


def test_new_object_identity_and_credential_boundary():
    sections = edit_sections("object", {}, {"api": "Order", "properties": [{"api": "id", "name": "编号", "type": "string", "pk": True}]})
    assert sections[0]["rows"][0]["after"] == "Order"
    assert sections[1]["rows"][0]["op"] == "add"
    assert sections[1]["rows"][0]["after"]["filterable"] is True
    assert sections[1]["rows"][0]["after"]["sortable"] is True
    assert sections[1]["rows"][0]["after"]["listed"] is True
    assert sections[1]["rows"][0]["after"]["searchable"] is True
    edited = edit_sections(
        "object",
        {"api": "Order", "properties": [{"api": "id", "name": "编号", "type": "string", "pk": True}]},
        {"properties": [{"api": "due_date", "name": "截止日期", "type": "date"}, {"api": "secret_note", "name": "机密", "type": "string", "sensitive": True}]},
    )
    rows = {r["key"]: r["after"] for r in edited[0]["rows"]}
    assert rows["due_date"]["filterable"] is True
    assert rows["due_date"]["sortable"] is True
    assert rows["due_date"]["listed"] is True
    assert "filterable" not in rows["secret_note"]
    for value in ({"password": "hidden"}, {"nested": {"authorization": "hidden"}}, {"note": "Bearer abc"}):
        with pytest.raises(ValueError):
            clean_json(value)


def test_whole_replacement_deletes_missing_rows_and_qa_keys():
    current = {"params": [
        {"api": "id", "name": "编号", "type": "字符串", "required": True, "def": "", "rule": ""},
        {"api": "old", "name": "旧参数", "type": "字符串", "required": False, "def": "", "rule": ""},
    ], "desc": "保留说明"}
    patch = replacement_patch("action", current, {"params": [current["params"][0]]})
    assert patch == {"params": [current["params"][0], {"api": "old", "_delete": True}]}
    assert edit_sections("action", current, patch)[0]["rows"][0]["op"] == "delete"
    assert replacement_patch("dimension", {"qa": {"one": 1, "two": 2}}, {"qa": {"one": 3}}) == {"qa": {"one": 3, "two": None}}
    with pytest.raises(Exception, match="显式填写清空值"):
        replacement_patch("action", current, {"params": [{"api": "id", "name": "编号"}]})


def test_delivery_references_only_touch_declared_ids_and_preserve_literals():
    original = {"name": "Old", "objKind": "Old", "condition": "Old.note == 'Old' AND rule_fn('FN-old', 'v3', Old.id) > 0"}
    translated = remap(original, {("object", "Old"): "New", ("function", "FN-old"): "FN-new"}, "rule", version_mapping={("function", "FN-old"): "v1"})
    assert translated["name"] == "Old"
    assert translated["objKind"] == "New"
    assert "New.note" in translated["condition"]
    assert "'Old'" in translated["condition"]
    assert "'FN-new', 'v1'" in translated["condition"]
    assert dependency_pins("rule", original) == [{"target": "function", "id": "FN-old", "version": "v3"}]
    metric = {"relationPlan": {"root": {"alias": "o", "objectType": "Old"}, "joins": [{"alias": "p", "relation": "Link-1"}]}, "formula": "SUM(o.score)", "desc": "FN-old"}
    aliases = {("object", "Old"): {"object/Old"}, ("relation", "Link-1"): {"relation/Link-1"}, ("function", "FN-old"): {"function/FN-old"}}
    assert references("metric", metric, aliases) == {"object/Old", "relation/Link-1"}
    action = {"params": [{"api": "input", "type": "字符串", "def": '{"value":{"function":"FN-old","version":"v3","inputs":{}}}'}]}
    assert references("action", action, aliases) == set()


def test_delivery_function_rename_only_changes_definition_name():
    source = '# old_name comment\ndef old_name(value: str) -> str:\n    """old_name documentation"""\n    return "old_name"\n'
    changed = rename_function_source(source, "old_name", "new_name")
    assert changed == source.replace("def old_name(", "def new_name(", 1)
    action, required = portable("action", {"config": {"sysId": None, "endpoint": "—"}, "policy": {"mode": "auto", "limits": {"dailyCount": 5}}})
    assert required == []
    assert action["policy"] == {"mode": "confirm"}
    rule, _ = portable("rule", {"executionMode": "auto", "trigger": {"enabled": True}, "autoStage": {"enabled": True, "executionMode": "auto", "confirmer": "user-source"}})
    assert rule["executionMode"] == rule["autoStage"]["executionMode"] == "confirm"
    assert rule["autoStage"]["confirmer"] is None


def test_typed_sdk_uses_advertised_paths_and_real_nested_contracts():
    catalog = {"objects": [{"id": "Device", "properties": [{"api": "score", "type": "数字"}]}],
               "actions": [{"id": "Act", "object": "Device", "params": [{"api": "values", "type": "数值列表", "required": True}], "machine": {"execute": {"method": "POST", "path": "/advertised/act", "scope": "actions:execute"}, "run": {"method": "GET", "path": "/advertised/runs/{runId}"}}}],
               "functions": [{"id": "Fn", "version": "v2", "inputs": [{"name": "ids", "type": "list[str]"}], "outputs": [{"type": "int"}], "machine": {"submit": {"method": "POST", "path": "/advertised/jobs"}, "status": {"method": "GET", "path": "/advertised/jobs/{jobId}"}}}],
               "metrics": [{"id": "M", "dimensions": [{"id": "side"}], "query": {"method": "POST", "path": "/advertised/metric"}}],
               "events": [{"id": "E", "object": "Device", "payload": [{"api": "detail", "type": "对象", "required": True, "schema": {"fields": [{"api": "score", "type": "数值", "required": True, "schema": None}]}}], "ingest": {"method": "POST", "path": "/advertised/ingest", "accepting": True}}]}
    source = generate_sdk(catalog)
    assert '"score"?: number | null' in source
    assert '"Act": "Device"' in source
    assert '"values": number[]' in source
    assert '"detail": { "score": number }' in source
    assert '/advertised/jobs' in source and '/advertised/metric' in source and '/advertised/ingest' in source
    assert 'export type AsyncFunctionKind = "Fn"' in source
    assert ts_type("Optional[list[int]]") == "Array<number> | null"
    assert schema_type({"type": "object", "properties": {"enabled": {"type": "boolean"}}, "required": ["enabled"], "additionalProperties": False}) == '{ "enabled": boolean }'

async def test_read_definition_nullable_text_roundtrips(monkeypatch):
    from app.modules.auto_ontology.assistant_contracts import clean_draft
    from app.modules.auto_ontology.definition_edit import read_definition
    from app.modules.static.service import StaticService
    from app.modules.event.service import EventTypeService

    async def object_detail(self, target_id):
        return {"name": "资产", "api": target_id, "domain": None, "props": []}

    async def event_detail(self, context, target_id):
        return {"name": "事件", "api": target_id, "ruleId": None, "subscribers": []}

    monkeypatch.setattr(StaticService, "object_detail", object_detail)
    monkeypatch.setattr(EventTypeService, "one", event_detail)
    for target, target_id, field in (("object", "Asset", "domain"), ("event", "Event", "ruleId")):
        base = await read_definition(None, None, target, target_id)
        assert base[field] == ""
        assert clean_draft(target, base) == base


async def test_new_rule_opens_cr_before_normal_create(monkeypatch):
    from types import SimpleNamespace
    from app.modules.auto_ontology.build_plans import apply_new
    from app.modules.dynamic.rules_service import RuleService
    from app.modules.static.cr_write import CrWriteService
    from app.modules.dynamic import rules_router

    calls = []
    async def open_cr(self, user, target, title):
        assert target is None
        calls.append("cr")
        return "CR-1", True
    async def create(self, body):
        assert body.cr == "CR-1"
        calls.append("create")
        return {"id": "R-1"}
    async def get(self, code):
        return object()
    async def actions(self):
        return {}
    def definition(self, rule, actions):
        return {"autoStage": {"enabled": False}, "trigger": {"kind": "定时"}}
    async def apply(svc, session, user, rule_id, body):
        assert body.cr == "CR-1" and body.release_lock_version == 7
        calls.append("apply")
        return {"ver": "v1"}
    monkeypatch.setattr(CrWriteService, "open_draft_for_save", open_cr)
    monkeypatch.setattr(RuleService, "create", create)
    monkeypatch.setattr(RuleService, "get", get)
    monkeypatch.setattr(RuleService, "_actions", actions)
    monkeypatch.setattr(RuleService, "_def", definition)
    monkeypatch.setattr(rules_router, "apply_rule", apply)
    result = await apply_new({"target": "rule"}, {"releaseLockVersion": 7}, {"name": "规则"}, None, SimpleNamespace())
    assert result["targetId"] == "R-1"
    assert calls == ["cr", "create", "apply"]
