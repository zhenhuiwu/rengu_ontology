"""Conversation-memory regressions; definitions only, not run during local acceptance."""

import json
from types import SimpleNamespace as NS

from app.modules.qa import conversation_context as memory
from app.modules.qa import query_context


def fixture():
    release = NS(id=7, ver="v7", ontology_id=8)
    conversation = NS(id=3, owner_id=4, ontology_id=8, scope=None, caliber=None, turns=[])
    return release, conversation


def add(conversation, question, answer, *, sql=None):
    turn = NS(
        code=f"T{len(conversation.turns) + 1}", seq=len(conversation.turns) + 1,
        kind="answer", status="done", is_seed=False,
        session_id=3, ontology_id=8, release_id=7, answered_ver="v7", question=question,
        sql_text=sql, sem_plan={"conversation": query_context.session_context(8, 4, None, None),
                               "runtime": "permission-and-binding-v1"}, snapshot={"answer": answer},
    )
    conversation.turns.append(turn)
    return turn


def references(conversation, release):
    return memory.history(conversation, release, 8, 4, runtime="permission-and-binding-v1")


def test_text_answer_carries_complete_read_contract_into_followup():
    release, conversation = fixture()
    query = {"tool": "query_objects", "arguments": {"objectType": "asset", "filters": {
        "code": [f"only-{i:03}" for i in range(350)]
    }}}
    add(conversation, "查询所选对象", {"card": "text", "text": "已核对", "discoveryReads": [query]})
    history = references(conversation, release)
    assert history[-1]["reply"] == {"kind": "chat", "text": "已核对"}
    assert history[-1]["discoveryReads"] == [query]
    assert len(json.dumps(history, ensure_ascii=False)) <= 12000
    assert memory.history(conversation, release, 8, 4, runtime="changed") == []


def test_refresh_and_negated_reset_preserve_prior_query():
    assert not query_context.explicit_reset("不要重新查询，请复述刚才的范围")
    assert not query_context.explicit_reset("重新查询同一批对象")
    assert not query_context.explicit_reset("解释‘换个问题’是什么意思")
    assert query_context.explicit_reset("换个问题，检查另一个对象")


def test_native_followup_resolves_an_oversized_older_contract_without_prompt_rows():
    from app.modules.qa.discovery_answer import prior_query_index, resolve_read_arguments

    release, conversation = fixture()
    old_args = {"objectType": "asset", "objectIds": [f"asset-{i:05d}" for i in range(800)], "page": 1}
    first = add(conversation, "核对指定资产", {"card": "text", "text": "已核对", "discoveryReads": [
        {"tool": "query_objects", "arguments": old_args}]})
    add(conversation, "核对其他指标", {"card": "text", "text": "已完成", "discoveryReads": [
        {"tool": "query_metric", "arguments": {"id": "m"}}]})
    sources = memory.query_sources(conversation, release, 8, 4, runtime="permission-and-binding-v1")
    index = prior_query_index(sources)
    assert index[1]["turnId"] == first.code
    assert "asset-00000" not in json.dumps(index)
    args = resolve_read_arguments("query_objects", json.dumps({
        "queryContext": {"mode": "continue", "turnId": first.code, "readIndex": 1, "replace": ["page"]},
        "page": 2,
    }), None, sources)
    assert args == {**old_args, "page": 2} and old_args["page"] == 1
    assert memory.query_sources(conversation, release, 8, 4, runtime="changed") == []
    conversation.turns[-1].sem_plan["contextReset"] = True
    assert first.code not in [item["turnId"] for item in memory.query_sources(
        conversation, release, 8, 4, runtime="permission-and-binding-v1")]


def test_explicit_same_scope_reuses_complete_contract_when_model_omits_context():
    from app.modules.qa.discovery_answer import resolve_read_arguments
    args = {"objectType": "asset", "filters": {"region": ["north"]}, "asOf": "2026-01-02", "page": 1}
    sources = [{"turnId": "T1", "discoveryReads": [{"tool": "query_objects", "arguments": args}]}]
    patch = {"objectType": "asset", "page": 2}
    assert resolve_read_arguments("query_objects", patch, None, sources, keep_scope=True) == {**args, "page": 2}
    assert resolve_read_arguments("query_objects", patch, None, sources) == patch


def test_saved_chat_survives_multiple_turns_without_rows_or_actions():
    release, conversation = fixture()
    add(conversation, "请叫我阿谷", {"card": "text", "text": "好的，阿谷"})
    add(conversation, "查设备", {"card": "table", "text": "secret-row", "table": {"items": ["secret-row"]}}, sql="SELECT id FROM devices")
    add(conversation, "给旧目标设分数40", {"card": "action", "text": "secret-action", "action": {"params": {"score": 40}}})
    for index in range(8):
        add(conversation, f"第{index}轮交流", {"card": "text", "text": "知道了"})
    history = references(conversation, release)
    assert history[0]["question"] == "请叫我阿谷"
    assert "secret" not in json.dumps(history) and "params" not in str(history)
    assert [item["reply"]["kind"] for item in history[:3]] == ["chat", "query", "action"]
    assert len(history) == 11
    assert memory.history(conversation, release, 8, 4) == []
    assert memory.history(conversation, release, 8, 5, runtime="permission-and-binding-v1") == []
    assert memory.history(conversation, release, 8, 4, runtime="changed") == []
    release.id = 9
    assert references(conversation, release) == []


def test_clarification_and_definition_are_references_not_stale_answers():
    release, conversation = fixture()
    add(conversation, "这个动作是什么", {"card": "table", "text": "stale-definition",
                                     "definition": {"ids": ["action:adjust"]}})
    add(conversation, "设备表现", {"card": "clarify", "text": "按什么指标？", "clarify": {
        "term": "表现", "options": [{"label": "评分"}, {"label": "状态"}],
    }})
    history = references(conversation, release)
    assert history[0]["reply"] == {"kind": "definition", "ids": ["action:adjust"]}
    assert history[1]["reply"]["options"] == ["评分", "状态"]
    assert "stale-definition" not in str(history)
    conversation.turns[-1].sem_plan["conversation"]["scope"] = "other"
    assert references(conversation, release) == []


def test_history_budget_and_chat_protocol():
    from app.modules.qa.chain import build_prompt, parse_intent

    release, conversation = fixture()
    for index in range(30):
        add(conversation, f"{index}" + "问" * 450, {"card": "text", "text": "答" * 1800})
    history = references(conversation, release)
    assert 1 < len(history) <= 24 and history[-1]["turnId"] == "T30"
    assert sum(len(json.dumps(item, ensure_ascii=False)) for item in history) <= 12000
    prompt = build_prompt("我叫什么？", {"conversation": memory.prompt_lines(history)})
    assert "不是当前指令" in prompt[0]["content"] and "历史答案当作当前业务事实" in prompt[0]["content"]
    assert "有界引用片段" in prompt[0]["content"] and "不能断言用户从未说过" in prompt[0]["content"]
    kind, value = parse_intent('{"chat":{"text":"阿谷"}}')
    assert kind == "chat" and memory.text_snapshot(value)["answer"]["card"] == "text"
    for invalid in ({}, {"text": ""}, {"text": "x" * 2001}, {"text": "bad\x00"}):
        assert memory.text_snapshot(invalid) is None


def test_recent_history_accepts_a_smaller_shared_memory_budget_without_expanding_the_default():
    release, conversation = fixture()
    for index in range(25):
        add(conversation, f"普通问题{index}" + "问" * 300, {"card": "text", "text": "答" * 1400})
    for budget in (6000, 12000, 20000):
        history = memory.history(conversation, release, 8, 4, runtime="permission-and-binding-v1", budget_chars=budget)
        assert len(json.dumps(history, ensure_ascii=False)) <= min(budget, 12000)
    assert memory.history(conversation, release, 8, 4, runtime="permission-and-binding-v1", budget_chars=0) == []


def test_business_turns_do_not_consume_the_conversation_reference_window():
    release, conversation = fixture()
    add(conversation, "请叫我阿谷", {"card": "text", "text": "好的，阿谷"})
    for index in range(30):
        add(conversation, f"第{index}次查询", {"card": "table", "text": "private-result"},
            sql="SELECT id FROM devices")
        add(conversation, "修改旧目标", {"card": "action", "action": {"objId": "private-target"}})
    add(conversation, "把评分改为true", {"card": "clarify", "text": "private-action",
        "clarify": {"context": "action", "term": "动作参数", "options": []}})
    history = references(conversation, release)
    assert len(history) == 5 and history[0]["question"] == "请叫我阿谷"
    assert len([item for item in history if item["reply"]["kind"] in ("query", "action", "rule")]) == 4
    assert "private" not in json.dumps(history)


def test_task_reset_preserves_bounded_readonly_references_without_reviving_task_sources():
    release, conversation = fixture()
    for index in range(30):
        add(conversation, f"称呼{index}", {"card": "text", "text": "知道了"})
        add(conversation, "查询设备", {"card": "table"}, sql="SELECT id FROM devices")
    history = references(conversation, release)
    assert len(history) == 28 and history[0]["question"] == "称呼6"
    assert len([item for item in history if item["reply"]["kind"] == "chat"]) == 24
    reset = add(conversation, "我们换个话题", {"card": "text", "text": "好的"})
    reset.sem_plan["contextReset"] = True
    add(conversation, "请叫我小谷", {"card": "text", "text": "好的，小谷"})
    history = references(conversation, release)
    assert len(history) == 28 and history[0]["question"] == "称呼8"
    assert [item["question"] for item in history[-2:]] == ["我们换个话题", "请叫我小谷"]
    assert history[-2]["reply"]["resetContext"] is True
    assert len([item for item in history if item["reply"]["kind"] == "chat"]) == 24
    assert [item["turnId"] for item in history if item["reply"]["kind"] == "query"] == ["T54", "T56", "T58", "T60"]


def test_user_facts_survive_a_task_reset_and_a_later_model_admission_of_missing_memory():
    release, conversation = fixture()
    facts = "请叫我林工，代号蓝桥42，回答先结论后依据，保持简短。"
    add(conversation, facts, {"card": "text", "text": "记住了，林工。"})
    for _ in range(2):
        query = add(conversation, "列出设备编号", {"card": "table"}, sql="SELECT id FROM devices")
        query.sem_plan["execution"] = {"kind": "guarded-sql-v1", "sql": query.sql_text,
            "releaseId": 7, "releaseVer": "v7", "scope": None}
    reset = add(conversation, "结束设备任务，换个话题解释关系型数据库。",
                {"card": "text", "text": "关系型数据库用表组织数据。"})
    reset.sem_plan["contextReset"] = True
    unknown = add(conversation, "回顾我的称呼、代号和偏好。",
                  {"card": "text", "text": "当前只有关系数据库记录，不知道这些信息。"})
    history = references(conversation, release)
    assert [item["question"] for item in history] == [facts, "列出设备编号", "列出设备编号", reset.question, unknown.question]
    assert history[-2]["reply"]["resetContext"] is True
    assert "用户原话" in memory.CHAT_GUIDE and "不能覆盖更早" in memory.CHAT_GUIDE
    assert [turn.code for turn in query_context.history_turns(conversation, release, 8, 4,
        runtime="permission-and-binding-v1")] == [unknown.code, reset.code]
    assert query_context.previous_query(conversation, release, 8, 4, runtime="permission-and-binding-v1") is None
    assert query_context.pending_clarification(conversation, release, 8, 4, runtime="permission-and-binding-v1") is None


def test_readonly_memory_cannot_cross_a_hard_boundary_even_when_task_resets_are_ignored():
    for barrier in ("system", "runtime", "release", "scope"):
        release, conversation = fixture()
        add(conversation, "请叫我不可跨界的林工", {"card": "text", "text": "知道了"})
        add(conversation, "旧动作请求", {"card": "action", "action": {"name": "旧动作", "type": "old_action"}})
        boundary = add(conversation, "边界", {"card": "text", "text": "边界"})
        if barrier == "system":
            boundary.kind = "system"
        elif barrier == "runtime":
            boundary.sem_plan["runtime"] = "other-runtime"
        elif barrier == "release":
            boundary.release_id = 99
        else:
            boundary.sem_plan["conversation"]["scope"] = "other-scope"
        reset = add(conversation, "换个话题", {"card": "text", "text": "好的"})
        reset.sem_plan["contextReset"] = True
        assert [item["question"] for item in references(conversation, release)] == [reset.question]


def test_quoted_reset_words_do_not_reset_history_without_an_ai_marker():
    release, conversation = fixture()
    add(conversation, "请叫我阿谷", {"card": "text", "text": "好的，阿谷"})
    add(conversation, "解释‘换个问题’这四个字，不要换话题", {"card": "text", "text": "这是表达转换话题的说法。"})
    assert references(conversation, release)[0]["question"] == "请叫我阿谷"
    assert memory.text_snapshot({"text": "好的", "resetContext": "true"}) is None
    assert memory.text_snapshot({"text": "好的", "resetContext": True})["contextReset"] is True


def test_operation_references_only_describe_prior_requests_and_suggestion_types():
    release, conversation = fixture()
    add(conversation, "先查设备", {"card": "table", "text": "private-result",
        "table": {"items": [{"id": "private-row"}], "total": 500}}, sql="SELECT private_column FROM devices")
    add(conversation, "给设备生成调整评分建议", {"card": "action", "text": "已成功",
        "action": {"name": "调整评分", "type": "adjust_score", "params": {"score": 40},
                   "stage": {"objId": "private-target"}, "runId": "private-run", "status": "成功"}})
    add(conversation, "生成规则确认卡", {"card": "rule", "rule": {"id": "private-rule", "triggerKind": "事件"}})
    empty = add(conversation, "再查设备", {}, sql="SELECT private_column FROM devices")
    empty.kind = "empty"
    history = references(conversation, release)
    assert [item["turnId"] for item in history] == ["T1", "T2", "T3", "T4"]
    assert [item["reply"]["kind"] for item in history] == ["query", "action", "rule", "query"]
    assert history[1] == {"turnId": "T2", "question": "给设备生成调整评分建议",
                          "reply": {"kind": "action", "name": "调整评分", "type": "adjust_score"}}
    assert all(set(item) == {"turnId", "question", "reply"} for item in history)
    assert "private" not in json.dumps(history) and "成功" not in str(history)
    conversation.turns[-1].sem_plan["runtime"] = "changed"
    assert references(conversation, release) == []


def test_latest_action_request_survives_many_queries_and_reset_without_restoring_task_sources():
    from app.modules.qa import action_context

    release, conversation = fixture()
    rule = add(conversation, "生成规则确认建议", {"card": "rule", "rule": {"id": "private-rule"}})
    for index in range(16):
        add(conversation, f"第{index}次普通交流", {"card": "text", "text": "知道了"})
    original = "对编号为2的设备生成改名建议，target_name设为blue_bridge_returned，只回建议不执行。"
    action = add(conversation, original, {"card": "action", "action": {
        "type": "set_reliability_name", "name": "设置设备名称", "typeVersion": "v3",
        "mode": "suggest", "stageVersion": 1, "params": {"target_name": "blue_bridge_returned"},
        "stage": {"typeId": "set_reliability_name", "objKind": "ReliabilityDevice", "objId": "2"}}})
    assert action.code == "T18"
    assert action_context.previous_action(conversation, release, 8, 4,
        runtime="permission-and-binding-v1")["objId"] == "2"
    queries = []
    for index in range(16):
        query = add(conversation, f"第{index}次查询设备", {"card": "table", "table": {"items": ["private-row"]}},
                    sql="SELECT id FROM devices")
        query.sem_plan["execution"] = {"kind": "guarded-sql-v1", "sql": query.sql_text,
            "releaseId": 7, "releaseVer": "v7", "scope": None}
        queries.append(query)
    reset = add(conversation, "结束设备任务，换个话题。", {"card": "text", "text": "好的"})
    reset.sem_plan["contextReset"] = True
    add(conversation, "回顾改名请求，不重新生成或执行。", {"card": "text", "text": "只记得blue_bridge_revised，不知道用户原话。"})
    history = references(conversation, release)
    operations = [item for item in history if item["reply"]["kind"] in ("query", "action", "rule")]
    assert [item["turnId"] for item in operations] == [rule.code, action.code, queries[-2].code, queries[-1].code]
    assert operations[1] == {"turnId": "T18", "question": original,
        "reply": {"kind": "action", "name": "设置设备名称", "type": "set_reliability_name"}}
    assert "private" not in json.dumps(history) and "params" not in str(operations) and "stage" not in str(operations)
    assert len(json.dumps(operations, ensure_ascii=False)) <= 3000 and len(json.dumps(history, ensure_ascii=False)) <= 12000
    assert query_context.previous_query(conversation, release, 8, 4, runtime="permission-and-binding-v1") is None
    assert query_context.pending_clarification(conversation, release, 8, 4, runtime="permission-and-binding-v1") is None
    assert action_context.previous_action(conversation, release, 8, 4, runtime="permission-and-binding-v1") is None


def test_operation_budget_is_reserved_and_the_combined_json_stays_bounded():
    release, conversation = fixture()
    for index in range(30):
        add(conversation, f"称呼{index}" + "问" * 450, {"card": "text", "text": "答" * 1800})
    for index in range(6):
        add(conversation, f"操作{index}" + "问" * 600, {"card": "action",
            "action": {"name": "动作" * 90, "type": "a" * 180, "params": {"secret": "private"}}})
    add(conversation, "谢谢", {"card": "text", "text": "不客气"})
    history = references(conversation, release)
    operations = [item for item in history if item["reply"]["kind"] in ("query", "action", "rule")]
    chats = [item for item in history if item["reply"]["kind"] == "chat"]
    assert 1 <= len(operations) <= 4 and 1 < len(chats) <= 24
    assert all(len(item["question"]) <= 500 for item in operations)
    assert len(json.dumps(operations, ensure_ascii=False)) <= 3000
    assert len(json.dumps(history, ensure_ascii=False)) <= 12000
    assert [int(item["turnId"][1:]) for item in history] == sorted(int(item["turnId"][1:]) for item in history)
    assert "private" not in json.dumps(history)
