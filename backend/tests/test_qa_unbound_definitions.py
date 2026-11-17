"""Unbound workspaces may explain permitted definitions without a data query."""

from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace as Namespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.core.errors import AppError
from app.modules.qa import chain, definition_answers


def assert_unbound_prompt(messages):
    prompt = messages[0]["content"]
    assert "\n===Tables \n" not in prompt
    assert '<query-skill id="sql-sources"' not in prompt
    assert "当前工作空间没有可查询的数据绑定" in prompt
    assert "不得生成SQL、编造数据" in prompt


def rule_definition():
    item = {"id": "R001", "name": "合成规则", "desc": "", "version": 2, "status": "已发布",
            "object": "Device", "rowAccess": "all", "output": "告警", "trigger": "事件"}
    value = {"id": "R001", "name": "合成规则", "version": 2, "status": "已发布", "owner": "所有者",
             "core": False, "objKind": "Device", "level": "高", "output": "告警", "desc": "",
             "conds": [{"field": "score", "op": ">", "value": "30"}], "logic": "且",
             "expr": "rule_fn('score_check', obj.score) == True", "dedupe": "对象编号", "cooldown": "1 小时",
             "trigger": {"kind": "事件", "enabled": True, "eventId": "E001", "filter": "event.accepted == True",
                         "runAsUserId": "SECRET_RUNNER", "token": "SECRET_TOKEN"},
             "actionTypeId": "A001", "autoStage": {"enabled": False, "executionMode": "confirm",
                 "actionTypeId": "A001", "confirmer": "SECRET_CONFIRMER",
                 "mapping": [{"param": "reason", "from": "固定值", "value": "SECRET_LITERAL"}]},
             "connectorPassword": "SECRET_PASSWORD", "hits": ["SECRET_RUNTIME"], "draft": {"expr": "SECRET_DRAFT"}}
    return item, value


def test_rule_definition_answer_uses_published_trigger_conditions_and_expression_without_execution_claims():
    item, value = rule_definition()
    text = definition_answers._rule_text(item, value)
    for expected in ("方式=事件", "启用=是", "E001", "event.accepted == True", "score 大于 30", "条件逻辑：且",
                     "rule_fn('score_check', obj.score)", "输出：告警", "未启用，不会自动运行", "人工确认",
                     "A001", "对象编号", "1 小时", "定义不证明已触发、命中或执行"):
        assert expected in text
    assert "SECRET" not in text and "runAsUserId" not in text and "mapping" not in text and '"op"' not in text
    inactive = deepcopy(value)
    inactive["trigger"].update(cron="0 8 * * *", timezone="Asia/Shanghai", text="仅事件触发")
    text = definition_answers._rule_text(item, inactive)
    assert "计划=" not in text and "时区=" not in text and "仅事件触发" in text and "事件类型=E001" in text
    changed = deepcopy(value)
    changed["trigger"] = {"kind": "定时", "enabled": False, "cron": "0 * * * *", "timezone": "Asia/Shanghai"}
    text = definition_answers._rule_text(item, changed)
    assert "方式=定时" in text and "启用=否" in text and "0 * * * *" in text and "Asia/Shanghai" in text
    changed["trigger"].update(eventId="INACTIVE_EVENT", filter="INACTIVE_FILTER")
    assert "INACTIVE" not in definition_answers._rule_text(item, changed)
    changed["trigger"].pop("enabled")
    assert "启用=未声明" in definition_answers._rule_text(item, changed)
    changed["conds"] = [{"metric": "margin", "metricVer": 3, "field": "毛利率", "op": "≥", "value": "18%",
                         "period": "day", "transform": "prev"}]
    text = definition_answers._rule_text(item, changed)
    assert "毛利率 大于或等于 18%" in text and "指标版本v3，按日，上期值" in text


@pytest.mark.parametrize("patch", [None, {"id": "OTHER"}, {"version": 3}, {"objKind": "Other"},
                                    {"status": "已停用"}, {"autoStage": {}}, {"trigger": {}}])
def test_rule_definition_answer_fails_closed_on_missing_or_unmatched_published_metadata(patch):
    item, value = rule_definition()
    raw = None if patch is None else {**value, **patch}
    text = definition_answers._rule_text(item, raw)
    assert "无法确认" in text or "不一致" in text
    assert "rule_fn" not in text and "SECRET" not in text
    assert definition_answers._rule_text({**item, "rowAccess": "none"}, value) == ""
    assert definition_answers._rule_text({**item, "status": "草稿"}, value) == ""


@pytest.mark.asyncio
async def test_rule_definition_evidence_bulk_reads_only_catalog_visible_published_ids(monkeypatch):
    item, value = rule_definition()

    @asynccontextmanager
    async def nested():
        yield

    session = Namespace(info={}, begin_nested=nested, scalar=AsyncMock(return_value={
        "R001": value, "R-HIDDEN": {**value, "id": "R-HIDDEN", "expr": "SECRET_HIDDEN"},
        "R-DRAFT": {**value, "id": "R-DRAFT", "expr": "SECRET_UNPUBLISHED"}}))
    user = Namespace(ontology_id=8, func={})
    catalog = {"rules": [item, {**item, "id": "R-HIDDEN", "rowAccess": "none"}]}
    monkeypatch.setattr(definition_answers, "capabilities", AsyncMock(return_value=catalog))
    monkeypatch.setattr(definition_answers, "StaticService", lambda *args: Namespace())
    evidence = await definition_answers.evidence(session, user)
    assert list(evidence) == ["rules:R001"] and "rule_fn" in evidence["rules:R001"]
    assert "SECRET" not in str(evidence)
    session.scalar.assert_awaited_once()
    assert session.info["qa_rule_run_catalog"] == [{"id": "R001", "name": "合成规则", "version": 2}]
    snapshot = definition_answers.snapshot(["rules:R001"], evidence)
    assert "定义不证明已触发、命中或执行" in snapshot["answer"]["text"]
    assert definition_answers.snapshot(["rules:R-HIDDEN"], evidence) is None
    session.scalar.reset_mock()
    monkeypatch.setattr(definition_answers, "capabilities", AsyncMock(return_value={}))
    assert await definition_answers.evidence(session, user) == {}
    session.scalar.assert_not_awaited()
    assert session.info["qa_rule_run_catalog"] == []


@pytest.mark.asyncio
async def test_unbound_definition_uses_only_visible_source(monkeypatch):
    async def evidence(*args):
        return {"knowledge:K001": "业务知识「巡检合格」（K001）：评分>=90。"}

    async def generate(llm, messages):
        assert "评分>=90" in messages[0]["content"]
        assert_unbound_prompt(messages)
        return '{"definition":{"ids":["knowledge:K001"],"resetContext":false}}'

    monkeypatch.setattr(definition_answers, "evidence", evidence)
    monkeypatch.setattr(chain, "timed_generate_json", generate)
    session = Namespace(info={})
    result = await chain.unbound_definition_answer(session, None, None, None, "巡检合格的标准是什么？")
    assert "评分>=90" in result["answer"]["text"]
    assert "依据" in result["answer"]["text"]
    assert result["answer"]["canPin"] is False
    assert result["contextReset"] is False
    assert session.info["qa_query_context"]["decision"] == "keep"


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [None, "true", 1])
async def test_unbound_definition_repairs_missing_or_non_boolean_reset_once(monkeypatch, invalid):
    import json

    monkeypatch.setattr(definition_answers, "evidence", AsyncMock(return_value={"objects:Device": "设备定义"}))
    value = {"ids": ["objects:Device"]}
    if invalid is not None:
        value["resetContext"] = invalid
    generate = AsyncMock(side_effect=[json.dumps({"definition": value}),
        '{"definition":{"ids":["objects:Device"],"resetContext":true}}'])
    monkeypatch.setattr(chain, "timed_generate_json", generate)
    session = Namespace(info={})
    question = "换个话题，解释设备定义"
    result = await chain.unbound_definition_answer(session, None, None, None, question)
    assert result["contextReset"] is True and generate.await_count == 2
    assert session.info["qa_query_context"] == {"kind": "ai-definition-context-v1", "planner": "ai-definition-v1",
        "source": None, "decision": "reset", "contextReset": True}
    repair_messages = generate.await_args_list[1].args[1]
    assert repair_messages[1]["content"] == question
    assert "不能机械补false" in repair_messages[-1]["content"]
    assert "内部" not in result["answer"]["text"]


@pytest.mark.asyncio
async def test_unbound_definition_rejects_repeated_invalid_reset_without_a_turn_marker(monkeypatch):
    monkeypatch.setattr(definition_answers, "evidence", AsyncMock(return_value={"objects:Device": "设备定义"}))
    generate = AsyncMock(return_value='{"definition":{"ids":["objects:Device"],"resetContext":"false"}}')
    monkeypatch.setattr(chain, "timed_generate_json", generate)
    session = Namespace(info={})
    with pytest.raises(AppError) as error:
        await chain.unbound_definition_answer(session, None, None, None, "解释设备定义")
    assert error.value.code == "QA_DEFINITION_CONTEXT_FORMAT" and generate.await_count == 2
    assert "qa_query_context" not in session.info


@pytest.mark.asyncio
async def test_unbound_definition_full_evidence_and_context_repair_share_three_generation_budget(monkeypatch):
    monkeypatch.setattr(definition_answers, "evidence", AsyncMock(return_value={"objects:Device": "设备定义", "objects:Store": "门店定义"}))
    monkeypatch.setattr(definition_answers, "select_evidence", lambda *_: {"objects:Device": "设备定义"})
    generate = AsyncMock(side_effect=['{"refuse":{"code":"NO_DATA","reason":"需要核对完整定义"}}',
        '{"definition":{"ids":["objects:Store"]}}',
        '{"definition":{"ids":["objects:Store"],"resetContext":true}}'])
    monkeypatch.setattr(chain, "timed_generate_json", generate)
    result = await chain.unbound_definition_answer(Namespace(info={}), None, None, None, "换个话题解释门店定义")
    assert result["contextReset"] is True and generate.await_count == 3
    assert "门店定义" in result["answer"]["text"]


@pytest.mark.parametrize("value", [
    {"ids": ["objects:Device"]}, {"ids": ["objects:Device"], "resetContext": "false"},
    {"ids": ["objects:Device"], "resetContext": 0},
    {"ids": ["objects:Device"], "resetContext": False, "extra": "unexpected"},
])
def test_definition_context_rejects_missing_non_boolean_and_extra_keys(value):
    session = Namespace(info={})
    assert chain._definition_context_snapshot({"answer": {"text": "设备定义"}}, value, session) is None
    assert session.info == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    "SELECT COUNT(*) FROM device",
    '{"action":{"id":"modify_device"}}',
])
async def test_unbound_definition_cannot_enable_queries_or_actions(monkeypatch, reply):
    async def evidence(*args):
        return {"knowledge:K001": "业务知识「巡检合格」（K001）：评分>=90。"}

    async def generate(*args):
        return reply

    monkeypatch.setattr(definition_answers, "evidence", evidence)
    monkeypatch.setattr(chain, "timed_generate_json", generate)
    assert await chain.unbound_definition_answer(None, None, None, None, "查询巡检数据") is None


@pytest.mark.asyncio
async def test_function_definition_evidence_keeps_only_public_signature_metadata(monkeypatch):
    @asynccontextmanager
    async def nested():
        yield

    session = Namespace(info={}, begin_nested=nested)
    item = {
        "id": "FN-001", "title": "合成函数", "description": "仅合成纯计算",
        "version": "v1.0.0", "runtimeMode": "local",
        "inputs": [{"name": "value", "type": "int", "sample": "SECRET_SAMPLE"}],
        "outputs": [{"name": "result", "type": "dict"}],
        "code": "SECRET_CODE", "sampleIn": "SECRET_INPUT",
        "remote": {"url": "https://SECRET_URL.invalid", "token": "SECRET_TOKEN"},
    }
    monkeypatch.setattr(definition_answers, "capabilities", AsyncMock(return_value={"functions": [item]}))
    monkeypatch.setattr(definition_answers, "StaticService", lambda *_: Namespace())
    evidence = await definition_answers.evidence(session, Namespace(func={}))
    assert list(evidence) == ["functions:FN-001"]
    text = evidence["functions:FN-001"]
    for expected in ("v1.0.0", "local", "value（int）", "result（dict）", "仅合成纯计算"):
        assert expected in text
    assert "SECRET" not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_ids", [None, ["functions:unknown"], ["FN-001"], "functions:FN-001"])
async def test_unbound_definition_repairs_missing_or_unknown_ids_once(monkeypatch, invalid_ids):
    import json

    monkeypatch.setattr(definition_answers, "evidence", AsyncMock(return_value={"functions:FN-001": "函数定义"}))
    value = {"resetContext": False}
    if invalid_ids is not None:
        value["ids"] = invalid_ids
    generate = AsyncMock(side_effect=[json.dumps({"definition": value}),
        '{"definition":{"ids":["functions:FN-001"],"resetContext":false}}'])
    monkeypatch.setattr(chain, "timed_generate_json", generate)
    result = await chain.unbound_definition_answer(Namespace(info={}), None, None, None, "解释内部函数")
    assert generate.await_count == 2
    assert result["answer"]["definition"]["ids"] == ["functions:FN-001"]


@pytest.mark.asyncio
async def test_unbound_json_contract_repairs_bare_resource_id_with_full_allowed_ids(monkeypatch):
    import json

    evidence = {"functions:FN-001": "函数「合成函数」（FN-001）：仅合成纯计算。",
                "knowledge:K001": "业务知识「验收说明」（K001）：仅合成定义。"}
    monkeypatch.setattr(definition_answers, "evidence", AsyncMock(return_value=evidence))
    generate = AsyncMock(side_effect=[
        '{"definition":{"ids":["FN-001"],"resetContext":false}}',
        '{"definition":{"ids":["functions:FN-001"],"resetContext":false}}',
    ])
    sql = AsyncMock(side_effect=AssertionError("unbound definitions must use JSON generation"))
    monkeypatch.setattr(chain, "timed_generate_json", generate)
    monkeypatch.setattr(chain, "timed_generate_sql", sql)
    result = await chain.unbound_definition_answer(Namespace(info={}), None, None, None,
                                                   "请简短说明当前本体里已创建的函数")
    assert result["answer"]["definition"]["ids"] == ["functions:FN-001"]
    assert generate.await_count == 2
    assert "二元组第一个元素" in generate.await_args_list[0].args[1][0]["content"]
    repair = generate.await_args_list[1].args[1][-1]["content"]
    assert json.dumps(list(evidence), ensure_ascii=False) in repair
    assert "完整保留类型前缀" in repair and "不使用正文裸编号" in repair
    sql.assert_not_awaited()


@pytest.mark.asyncio
async def test_unbound_definition_repeated_unknown_id_returns_format_error(monkeypatch):
    monkeypatch.setattr(definition_answers, "evidence", AsyncMock(return_value={"functions:FN-001": "函数定义"}))
    generate = AsyncMock(return_value='{"definition":{"ids":["functions:unknown"],"resetContext":false}}')
    monkeypatch.setattr(chain, "timed_generate_json", generate)
    with pytest.raises(AppError) as error:
        await chain.unbound_definition_answer(Namespace(info={}), None, None, None, "解释内部函数")
    assert error.value.code == "QA_DEFINITION_CONTEXT_FORMAT" and generate.await_count == 2


@pytest.mark.asyncio
async def test_unbound_definition_preserves_ordinary_clarification(monkeypatch):
    monkeypatch.setattr(definition_answers, "evidence", AsyncMock(return_value={"functions:FN-001": "函数定义"}))
    generate = AsyncMock(return_value='{"clarify":{"term":"函数","question":"需要哪个函数的定义？",'
        '"options":["合成函数"],"context":{"scope":"none","sourceTurnId":null,"sourceCardHash":null}}}')
    monkeypatch.setattr(chain, "timed_generate_json", generate)
    result = await chain.unbound_definition_answer(Namespace(info={}), None, None, None, "解释内部函数")
    assert result["answer"]["card"] == "clarify"
    assert result["answer"]["text"] == "需要哪个函数的定义？"
    assert result["answer"]["clarify"]["context"] == "none" and generate.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("question,reply,expected", [
    ("巡检标准是什么", '{"refuse":{"code":"NO_DATA","reason":"没有可见定义"}}', "没有可见定义"),
    ("你好，请叫我阿谷", '{"chat":{"text":"你好，阿谷"}}', "你好，阿谷"),
])
async def test_unbound_empty_evidence_preserves_chat_and_explicit_refusal(monkeypatch, question, reply, expected):
    async def evidence(*args):
        return {}

    async def generate(llm, messages):
        assert_unbound_prompt(messages)
        return reply

    monkeypatch.setattr(definition_answers, "evidence", evidence)
    monkeypatch.setattr(chain, "timed_generate_json", generate)
    result = await chain.unbound_definition_answer(None, None, None, None, question)
    assert (result.get("answer", {}).get("text") or result.get("bold")) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("forbidden", [
    '{"query":{"sql":"SELECT * FROM device","context":{}}}',
    '{"action":{"type":"adjust","params":{}}}', '{"ruleRun":{"id":"R001"}}',
])
async def test_unbound_recall_cannot_become_a_business_request(monkeypatch, forbidden):
    from app.modules.qa import conversation_memory

    monkeypatch.setattr(definition_answers, "evidence", AsyncMock(return_value={}))
    monkeypatch.setattr(conversation_memory, "prompt_lines", lambda _: ['{"available":true,"notes":[]}'])
    lookup = Mock(return_value={"records": [
        {"turnId": "T1", "seq": 1, "question": "请称呼我周工", "reply": {"kind": "chat", "text": "好的"}}], "truncated": False})
    monkeypatch.setattr(conversation_memory, "lookup", lookup)
    generate = AsyncMock(side_effect=['{"historyLookup":{"turnIds":["T1"],"terms":[],"order":"oldest"}}',
        forbidden, '{"chat":{"text":"你希望称呼周工。","resetContext":false}}'])
    monkeypatch.setattr(chain, "timed_generate_json", generate)
    session, statuses = Namespace(info={}), []
    business = AsyncMock(side_effect=AssertionError("回顾不能启动业务默认计算"))
    result = await chain.unbound_definition_answer(session, None, None, None, "之前怎么称呼我？",
        memory_context={"compaction": None}, on_status=lambda *args: statuses.append(args), on_business=business)
    assert result["answer"]["sourceLabel"] == "本会话原始记录" and result["contextReset"] is False
    assert generate.await_count == 3 and lookup.call_count == 1
    assert session.info["qa_memory_recall"]["sourceIds"] == ["T1"] and "qa_action_context" not in session.info
    assert statuses == [("linking", "正在检索本会话原始记录")]
    business.assert_not_awaited()


@pytest.mark.asyncio
async def test_unbound_bad_memory_is_deferred_without_losing_a_valid_definition(monkeypatch):
    from app.modules.qa import conversation_memory

    monkeypatch.setattr(definition_answers, "evidence", AsyncMock(return_value={"objects:Device": "设备定义"}))
    monkeypatch.setattr(conversation_memory, "prompt_lines", lambda _: ['{"available":true,"compaction":{"turns":[]}}'])
    generate = AsyncMock(return_value='{"reply":{"definition":{"ids":["objects:Device"],"resetContext":true}},"memory":{"notes":"invalid"}}')
    monkeypatch.setattr(chain, "timed_generate_json", generate)
    session = Namespace(info={})
    result = await chain.unbound_definition_answer(session, None, None, None, "换个话题解释设备定义",
        memory_context={"compaction": {"turns": []}})
    assert result["contextReset"] is True and "设备定义" in result["answer"]["text"]
    assert session.info["qa_memory_trace"]["decision"] == "deferred" and "qa_memory_update" not in session.info
    assert generate.await_count == 2


@pytest.mark.asyncio
async def test_unbound_lookup_and_definition_context_repair_never_start_a_fourth_generation(monkeypatch):
    from app.modules.qa import conversation_memory

    monkeypatch.setattr(definition_answers, "evidence", AsyncMock(return_value={"objects:Device": "设备定义"}))
    monkeypatch.setattr(conversation_memory, "prompt_lines", lambda _: ['{"available":true,"notes":[]}'])
    monkeypatch.setattr(conversation_memory, "lookup", lambda *_: {"records": [], "truncated": False})
    generate = AsyncMock(side_effect=['{"historyLookup":{"turnIds":[],"terms":["设备"],"order":"oldest"}}',
        '{"definition":{"ids":["objects:Device"]}}', '{"definition":{"ids":["objects:Device"],"resetContext":"false"}}'])
    monkeypatch.setattr(chain, "timed_generate_json", generate)
    with pytest.raises(AppError) as error:
        await chain.unbound_definition_answer(Namespace(info={}), None, None, None, "回顾设备定义",
            memory_context={"compaction": None})
    assert error.value.code == "QA_DEFINITION_CONTEXT_FORMAT" and generate.await_count == 3


@pytest.mark.asyncio
async def test_unbound_broken_envelope_repairs_json_without_becoming_sql(monkeypatch):
    from app.modules.qa import conversation_memory

    monkeypatch.setattr(definition_answers, "evidence", AsyncMock(return_value={}))
    monkeypatch.setattr(conversation_memory, "prompt_lines", lambda _: ['{"available":true,"compaction":{"turns":[]}}'])
    generate = AsyncMock(side_effect=['{"reply":{"chat":{"text":"陆工"未转义"}}',
        '{"reply":{"chat":{"text":"好的，陆工。","resetContext":false}},"memory":{"notes":"still-invalid"}}'])
    monkeypatch.setattr(chain, "timed_generate_json", generate)
    session = Namespace(info={})
    result = await chain.unbound_definition_answer(session, None, None, None, "请称呼我陆工，只记录偏好",
        memory_context={"compaction": {"turns": []}})
    assert result["answer"]["text"] == "好的，陆工。" and generate.await_count == 2
    assert session.info["qa_memory_trace"]["decision"] == "deferred"


@pytest.mark.asyncio
async def test_unbound_lookup_then_one_envelope_repair_stays_within_three_generations(monkeypatch):
    from app.modules.qa import conversation_memory

    monkeypatch.setattr(definition_answers, "evidence", AsyncMock(return_value={}))
    monkeypatch.setattr(conversation_memory, "prompt_lines", lambda _: ['{"available":true,"compaction":{"turns":[]}}'])
    lookup = Mock(return_value={"records": [], "truncated": False})
    monkeypatch.setattr(conversation_memory, "lookup", lookup)
    final = '{"chat":{"text":"当前召回记录不足。","resetContext":false}}'
    generate = AsyncMock(side_effect=['{"historyLookup":{"turnIds":[],"terms":["代号"],"order":"oldest"}}', final, final])
    monkeypatch.setattr(chain, "timed_generate_json", generate)
    session = Namespace(info={})
    result = await chain.unbound_definition_answer(session, None, None, None, "回顾之前的代号",
        memory_context={"compaction": {"turns": []}})
    assert result["answer"]["sourceLabel"] == "本会话原始记录" and result["answer"]["text"] == "当前召回记录不足。"
    assert generate.await_count == 3 and lookup.call_count == 1


@pytest.mark.asyncio
async def test_unbound_two_lookups_precisely_read_original_question_before_final_answer(monkeypatch):
    from app.modules.qa import conversation_memory

    monkeypatch.setattr(definition_answers, "evidence", AsyncMock(return_value={}))
    monkeypatch.setattr(conversation_memory, "prompt_lines", lambda _: ['{"available":true,"notes":[]}'])
    lookup = Mock(side_effect=[{"records": [{"turnId": "T046", "seq": 46, "question": "回顾最早评分范围",
        "reply": {"kind": "chat", "text": "原话指向T006，请以该用户原话为准"}}], "truncated": True},
        {"records": [{"turnId": "T006", "seq": 6, "question": "查询score至少20且不超过45的设备",
        "reply": {"kind": "query"}}], "truncated": False}])
    monkeypatch.setattr(conversation_memory, "lookup", lookup)
    generate = AsyncMock(side_effect=['{"historyLookup":{"turnIds":[],"terms":["评分"],"order":"oldest"}}',
        '{"historyLookup":{"turnIds":["T006"],"terms":[],"order":"oldest"}}',
        '{"chat":{"text":"最早原话为score至少20且不超过45，来源T006。","resetContext":false}}'])
    monkeypatch.setattr(chain, "timed_generate_json", generate)
    session = Namespace(info={})
    result = await chain.unbound_definition_answer(session, None, None, None, "回顾最早设置的评分区间",
        memory_context={"compaction": None})
    assert result["answer"]["text"] == "最早原话为score至少20且不超过45，来源T006。"
    assert result["answer"]["sourceLabel"] == "本会话原始记录" and generate.await_count == 3
    assert lookup.call_count == 2 and lookup.call_args_list[1].args[1]["turnIds"] == ["T006"]
    assert session.info["qa_memory_recall"] == {"kind": "readonly-history-v1", "sourceIds": ["T046", "T006"],
        "lookups": 2, "truncated": True}


@pytest.mark.asyncio
async def test_unbound_third_lookup_is_blocked_without_a_fourth_generation(monkeypatch):
    from app.modules.qa import conversation_memory

    monkeypatch.setattr(definition_answers, "evidence", AsyncMock(return_value={}))
    monkeypatch.setattr(conversation_memory, "prompt_lines", lambda _: ['{"available":true,"notes":[]}'])
    lookup = Mock(return_value={"records": [], "truncated": False})
    monkeypatch.setattr(conversation_memory, "lookup", lookup)
    generate = AsyncMock(return_value='{"historyLookup":{"turnIds":[],"terms":["score"],"order":"oldest"}}')
    monkeypatch.setattr(chain, "timed_generate_json", generate)
    with pytest.raises(AppError) as error:
        await chain.unbound_definition_answer(Namespace(info={}), None, None, None, "回顾最早区间",
            memory_context={"compaction": None})
    assert error.value.code == "QA_HISTORY_RECALL_LIMIT" and generate.await_count == 3 and lookup.call_count == 2


@pytest.mark.asyncio
async def test_memory_business_intent_still_checks_original_defaults_for_unbound_direct_metric(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.modules.qa import conversation_memory, federated_catalog, metric_defaults, readonly, semantic
    from app.modules.qa.llm import FakeLLM
    from app.modules.static import metric_trial

    monkeypatch.setattr(chain, "refuse_precheck", lambda *_: None)
    monkeypatch.setattr(chain, "build_context", AsyncMock(side_effect=chain.DataNotConfigured()))
    catalog = AsyncMock(return_value={"objects": {}})
    monkeypatch.setattr(federated_catalog, "build_catalog", catalog)

    @asynccontextmanager
    async def local_read(*args):
        yield

    monkeypatch.setattr(readonly, "local_read", local_read)
    monkeypatch.setattr(definition_answers, "evidence", AsyncMock(return_value={}))
    monkeypatch.setattr(conversation_memory, "prompt_lines", lambda _: ['{"available":true,"notes":[]}'])
    llm = FakeLLM('{"metric":{"metrics":["fixture_metric"]}}')

    async def resolve(*args):
        assert len(llm.prompts) == 1
        return Namespace(direct_source=True, code="M1", name="指标", version="v1", days=7, note="默认最近7天",
                         lower="2026-11-01", upper="2026-11-08", timezone="Asia/Shanghai"), None

    monkeypatch.setattr(metric_defaults, "resolve_default", resolve)
    monkeypatch.setattr(semantic, "metric_layer", AsyncMock(return_value={"metrics": [
        {"name": "fixture_metric", "config": {"meta": {"rengu": {"id": "M1", "version": "v1"}}}}]}))
    sources = [{"sourceType": "PostgreSQL", "readMode": "mirror", "objectType": "FixtureDevice",
                "dataVersion": 17}]
    evaluate = AsyncMock(return_value={"id": "M1", "rows": [{"value": 7}], "version": "v1",
                                      "dataCutoff": "2026-11-06", "dataSources": sources,
                                      "mirrorCompleteness": "partial"})
    monkeypatch.setattr(metric_trial, "evaluate_metric", evaluate)
    session, user = Namespace(info={"ontology_id": 1}), Namespace(ontology_id=1, func={})
    result = await chain.answer(session, None, llm, user, "fixture_metric",
                                memory_context={"compaction": None})
    assert result[0] == "answer" and result[2] == 1 and result[4] is None
    assert result[1]["answer"]["table"]["items"] == [{"c0": 7}]
    evaluate.assert_awaited_once_with(session, user, "M1", days=7, period="none", metric_version="v1",
        timezone="Asia/Shanghai", at=datetime(2026, 11, 7, 23, 59, 59, 999999, ZoneInfo("Asia/Shanghai")),
        group_by=[], filters={})
    assert result[1]["answer"]["dataSources"] == sources
    assert result[1]["answer"]["mirrorCompleteness"] == "partial"
    assert "尚未完整完成" in result[1]["answer"]["basis"]["notes"][0]
    catalog.assert_awaited_once_with(session, user, None)
    assert session.info["qa_metric_execution"]["body"]["versions"] == {"fixture_metric": "v1"}
