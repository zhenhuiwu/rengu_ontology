"""Offline boundary checks for assistant previews; no model or database required."""
import json
from types import SimpleNamespace

import pytest

from app.modules.auto_ontology.assistant import accepted_history, clean_plan, clean_reply


def test_preview_rejects_unapproved_fields():
    assert clean_reply("function", {"draft": {"name": "score", "code": "def score(x):\n    return x"}})["draft"]["name"] == "score"
    for invalid in ({"draft": {"sql": "DROP TABLE x"}}, {"draft": {"timeoutS": 0}}, {"target": "action", "draft": {}}):
        try:
            clean_reply("function", invalid)
        except ValueError:
            continue
        raise AssertionError("invalid preview accepted")


def _item(role, content):
    return SimpleNamespace(role=role, content=content)


def _plan(intent, target, draft=None, **extra):
    draft = draft or {}
    return {"intent": intent, "target": target, "fields": list(draft), "dropFields": [], "draft": draft,
            "message": "说明", "warnings": [], **extra}


def test_structured_plan_requires_explicit_intent_and_exact_patch_fields():
    assert clean_plan(_plan("revise_draft", "knowledge", {"type": "term"}))["draft"] == {"type": "术语"}
    for invalid in (
        {"target": "knowledge", "draft": {}, "message": "旧格式", "warnings": []},
        _plan("explain", "knowledge", {"definition": "不能顺手改写"}),
        _plan("revise_draft", "knowledge", {"type": "术语", "definition": "不代表"}, fields=["type"]),
        _plan("edit_selected", "knowledge", {}, fields=["type"]),
        _plan("new_module", "auto"),
        _plan("unknown", "knowledge"),
        _plan("explain", "knowledge", dropFields=["definition"]),
        _plan("revise_draft", "knowledge", {"type": "术语"}, dropFields=["type"]),
        _plan("revise_draft", "knowledge", dropFields=["definition", "definition"]),
        _plan("revise_draft", "knowledge", dropFields=["unknown"]),
        _plan("new_module", "knowledge", dropFields=["definition"]),
        _plan("edit_selected", "knowledge", dropFields=["definition"]),
    ):
        with pytest.raises(ValueError):
            clean_plan(invalid)


def test_follow_up_keeps_user_text_when_previous_preview_does_not_match():
    preview = json.dumps({"target": "metric", "message": "请补充公式", "draft": {}, "warnings": []}, ensure_ascii=False)
    history = accepted_history("dimension", [_item("user", "构建一个指标"), _item("assistant", preview), _item("assistant", "普通文本")], None)
    assert history == [{"role": "user", "content": "构建一个指标"}]


def test_follow_up_keeps_preview_for_the_same_target():
    preview = json.dumps({"target": "metric", "message": "请补充公式", "draft": {"name": "任务数"}, "warnings": []}, ensure_ascii=False)
    history = accepted_history("metric", [_item("user", "构建一个指标"), _item("assistant", preview)], None)
    assert json.loads(history[1]["content"])["draft"]["name"] == "任务数"


def test_knowledge_type_uses_the_existing_form_enum():
    for code, label in (("term", "术语"), ("rule", "业务规则"),
                        ("fiscal_calendar", "财务日历"), ("metric_note", "口径说明")):
        for value in (code, label, f" {label} "):
            preview = clean_reply("knowledge", {"draft": {"name": "合成知识", "type": value}})
            assert preview["draft"]["type"] == label
    for value in ("knowledge", "业务知识", "integer", "", "unknown"):
        with pytest.raises(ValueError, match="知识类型"):
            clean_reply("knowledge", {"draft": {"type": value}})
    assert clean_reply("knowledge", {"draft": {"definition": "仅修改定义"}})["draft"] == {"definition": "仅修改定义"}


def test_knowledge_history_cannot_replay_an_invalid_type():
    invalid = json.dumps({"target": "knowledge", "draft": {"type": "knowledge"}})
    valid = json.dumps({"target": "knowledge", "draft": {"type": "term"}})
    history = accepted_history("knowledge", [_item("user", "创建术语"), _item("assistant", invalid),
                                             _item("assistant", valid)], None)
    assert len(history) == 2 and history[0]["content"] == "创建术语"
    assert json.loads(history[1]["content"])["draft"]["type"] == "术语"


def test_dimension_dictionary_and_relation_enums_match_existing_contracts():
    for target, code, label in (("dimension", "dimension", "维度"), ("dictionary", "codelist", "码表")):
        for value in (code, label):
            assert clean_reply(target, {"draft": {"kind": value}})["draft"]["kind"] == label
    for code, label in (("one_to_one", "1 : 1"), ("one_to_many", "1 : N"),
                        ("many_to_one", "N : 1"), ("many_to_many", "N : M")):
        for value in (code, label):
            assert clean_reply("relation", {"draft": {"card": value}})["draft"]["card"] == label
    for target, key, value in (("dimension", "kind", "码表"), ("dimension", "kind", "codelist"),
                               ("dictionary", "kind", "维度"), ("dictionary", "kind", "dimension"),
                               ("dictionary", "kind", "dictionary"), ("relation", "card", "1:N"),
                               ("relation", "card", "relation")):
        with pytest.raises(ValueError):
            clean_reply(target, {"draft": {key: value}})
    assert clean_reply("dictionary", {"draft": {}})["draft"] == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("target,key,invalid,valid,page", [
    ("knowledge", "type", "knowledge", "术语", "glossary"),
    ("dimension", "kind", "codelist", "维度", "dimensions"),
    ("dictionary", "kind", "dimension", "码表", "dimensions"),
    ("relation", "card", "relation", "N : 1", "link-types"),
])
async def test_invalid_enum_uses_the_existing_single_repair(monkeypatch, target, key, invalid, valid, page):
    from unittest.mock import AsyncMock

    from app.modules.auto_ontology import assistant

    llm = SimpleNamespace(complete=AsyncMock(side_effect=[
        json.dumps(_plan("new_module", target, {"name": "合成定义", key: invalid})),
        json.dumps(_plan("new_module", target, {"name": "合成定义", key: valid})),
    ]))
    monkeypatch.setattr(assistant, "get_configured_llm", AsyncMock(return_value=llm))
    result = await assistant.generate(
        assistant.GenerateIn(target=target, prompt="新建一个合成定义"),
        SimpleNamespace(execute=AsyncMock(return_value=[])),
        SimpleNamespace(ontology_id=8, func={page: "manage"}),
    )
    assert result["draft"][key] == valid and llm.complete.await_count == 2
    first, repaired = (call.args[0] for call in llm.complete.await_args_list)
    assert valid in first[0]["content"] and valid in first[1]["content"]
    assert valid in repaired[-1]["content"] and "不得跨目标混写" in repaired[-1]["content"]


@pytest.mark.asyncio
async def test_auto_creation_is_one_call_and_unreadable_selection_does_not_block_it(monkeypatch):
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock

    from app.core.errors import Forbidden
    from app.modules.auto_ontology import assistant, definition_edit

    @asynccontextmanager
    async def nested():
        yield

    llm = SimpleNamespace(complete=AsyncMock(return_value=json.dumps(_plan("new_module", "knowledge", {"name": "新知识", "type": "术语"}))))
    monkeypatch.setattr(assistant, "get_configured_llm", AsyncMock(return_value=llm))
    monkeypatch.setattr(definition_edit, "edit_base", AsyncMock(side_effect=Forbidden("private selected detail")))
    result = await assistant.generate(
        assistant.GenerateIn(target="auto", prompt="新建知识", context={"selected": {"target": "knowledge", "targetId": "K-1"}}),
        SimpleNamespace(execute=AsyncMock(return_value=[]), begin_nested=nested),
        SimpleNamespace(ontology_id=8, func={"glossary": "manage"}),
    )
    assert result["intent"] == "new_module" and "edit" not in result
    assert llm.complete.await_count == 1
    context = json.loads(llm.complete.await_args.args[0][1]["content"])
    assert context["selected"] == {"available": False} and "private selected detail" not in str(context)


@pytest.mark.asyncio
async def test_only_declared_type_patch_can_edit_the_canonical_selected_definition(monkeypatch):
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock

    from app.common import auth
    from app.modules.auto_ontology import assistant, definition_edit

    @asynccontextmanager
    async def nested():
        yield

    original = "不代替原有定义；必须逐字保留。"
    base = {"name": "已有知识", "type": "术语", "definition": original}
    edit = {"targetId": "K-1", "version": "v1", "lockVersion": 2, "baseDigest": "a" * 64}
    canonical = {"target": "knowledge", "name": "已有知识", "base": base, **edit}
    llm = SimpleNamespace(complete=AsyncMock(side_effect=[
        json.dumps(_plan("edit_selected", "knowledge", {"type": "业务规则", "definition": "不代表原有定义"}, fields=["type"])),
        json.dumps(_plan("edit_selected", "knowledge", {"type": "业务规则"})),
    ]))
    user = SimpleNamespace(id="U1", tenant_id=1, ontology_id=8, ontology_role="editor", func={"glossary": "manage"})
    monkeypatch.setattr(assistant, "get_configured_llm", AsyncMock(return_value=llm))
    monkeypatch.setattr(definition_edit, "edit_base", AsyncMock(return_value=canonical))
    monkeypatch.setattr(definition_edit, "definition_edit_base", AsyncMock(return_value=(base, edit)))
    monkeypatch.setattr(auth, "resolve_user", AsyncMock(return_value=user))
    result = await assistant.generate(
        assistant.GenerateIn(target="auto", prompt="只更新类型，定义沿用", context={"selected": {"target": "knowledge", "targetId": "K-1"}}),
        SimpleNamespace(execute=AsyncMock(return_value=[]), begin_nested=nested), user,
    )
    assert result["fields"] == ["type"] and result["draft"] == {"type": "业务规则"}
    assert result["edit"] == edit and result["editBase"]["base"]["definition"] == original
    assert base["definition"] == original and llm.complete.await_count == 2


def test_historical_plans_without_drop_fields_are_read_only_compatible():
    previous = _plan("revise_draft", "knowledge", {"definition": "旧补丁"})
    previous.pop("dropFields")
    history = accepted_history("knowledge", [_item("assistant", json.dumps(previous))], None)
    assert json.loads(history[0]["content"])["dropFields"] == []
    with pytest.raises(ValueError):
        clean_plan(previous)


@pytest.mark.asyncio
@pytest.mark.parametrize("current_draft,expected_intent,expected_calls", [
    ({"type": "术语"}, "explain", 2),
    ({"definition": "已排队补丁"}, "revise_draft", 1),
])
async def test_drop_fields_requires_an_existing_current_patch(monkeypatch, current_draft, expected_intent, expected_calls):
    from unittest.mock import AsyncMock

    from app.modules.auto_ontology import assistant

    llm = SimpleNamespace(complete=AsyncMock(side_effect=[
        json.dumps(_plan("revise_draft", "knowledge", dropFields=["definition"])),
        json.dumps(_plan("explain", "knowledge")),
    ]))
    monkeypatch.setattr(assistant, "get_configured_llm", AsyncMock(return_value=llm))
    result = await assistant.generate(
        assistant.GenerateIn(target="auto", prompt="撤销定义修改", context={"current": {"target": "knowledge", "draft": current_draft}}),
        SimpleNamespace(execute=AsyncMock(return_value=[])),
        SimpleNamespace(ontology_id=8, func={"glossary": "manage"}),
    )
    assert result["intent"] == expected_intent and llm.complete.await_count == expected_calls
    assert result["dropFields"] == (["definition"] if expected_calls == 1 else [])
