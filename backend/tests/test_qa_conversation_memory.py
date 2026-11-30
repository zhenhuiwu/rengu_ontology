"""Memory contract definitions only; not executed during frontend acceptance."""

import json
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from app.core.errors import AppError
from app.modules.qa import conversation_memory as memory, query_context


def fixture(count=25, *, long=False):
    release = NS(id=7, ver="v7", ontology_id=8)
    conversation = NS(id=3, owner_id=4, ontology_id=8, scope=None, caliber=None, turns=[])
    for index in range(count):
        add(conversation, "请叫我林工，代号蓝桥42。" if index == 0 else f"普通问题{index}" + ("问" * 400 if long else ""))
    return conversation, release


def add(conversation, question, *, answer=None):
    turn = NS(code=f"T{len(conversation.turns) + 1}", seq=len(conversation.turns) + 1,
        session_id=3, ontology_id=8, release_id=7, answered_ver="v7", is_seed=False, status="done", kind="answer",
        question=question, sql_text=None, snapshot={"answer": answer or {"card": "text", "text": "好的"}},
        sem_plan={"conversation": query_context.session_context(8, 4, None, None), "runtime": "r1"})
    conversation.turns.append(turn)
    return turn


def prepare(conversation, release):
    return memory.prepare(conversation, release, 8, 4, runtime="r1")


def note(turn_id="T1", quote="请叫我林工", text="用户希望称呼林工"):
    return {"text": text, "sources": [{"turnId": turn_id, "quote": quote}]}


def envelope(notes):
    return json.dumps({"reply": {"chat": {"text": "林工", "resetContext": False}}, "memory": {"notes": notes}}, ensure_ascii=False)


def test_lazy_compaction_keeps_tail_and_never_serializes_internal_turns():
    conversation, release = fixture()
    ctx = prepare(conversation, release)
    batch = ctx["compaction"]
    assert len(batch["turns"]) == 12 and batch["throughTurnId"] == "T12" and batch["throughSeq"] == 12
    assert batch["previousNotes"] == [] and len(conversation.turns) - batch["throughSeq"] >= 8
    public = json.loads(memory.prompt_lines(ctx)[0])
    assert public["available"] is True and public["eligibleCount"] == 25
    assert not any(key.startswith("_") for key in public)
    assert "snapshot" not in json.dumps(public) and "sem_plan" not in json.dumps(public)
    short, release = fixture(2)
    assert prepare(short, release)["compaction"] is None
    assert json.loads(memory.prompt_lines(prepare(short, release))[0])["available"] is True
    assert memory.prepare(short, release, 8, 4, runtime=None) is None


@pytest.mark.asyncio
async def test_interactive_model_receives_only_public_memory(caplog):
    from app.modules.qa import answer_entry
    from app.modules.qa.llm import FakeLLM

    conversation, release = fixture(40)
    ctx = prepare(conversation, release)
    llm = FakeLLM(json.dumps({"kind": "answer", "basis": "context", "text": "好的"}))
    caplog.set_level("INFO", logger="app.qa.timing")
    await answer_entry.answer(NS(info={"ontology_id": 8}), None, llm, NS(ontology_id=8, func={}),
                              "你好", memory_context=ctx)
    payload = json.loads(llm.prompts[0][1]["content"])
    assert payload["memory"] == json.loads(memory.prompt_lines(ctx)[0])
    assert any("qa_total " in record.getMessage() and "modelCount=1 " in record.getMessage()
               for record in caplog.records)


def test_checkpoint_survives_jsonb_key_reordering_and_does_not_rewrite_originals():
    conversation, release = fixture()
    original = [turn.question for turn in conversation.turns]
    inner, checkpoint, trace = memory.unwrap(envelope([note()]), prepare(conversation, release))
    assert json.loads(inner)["chat"]["text"] == "林工" and trace["decision"] == "updated"
    assert checkpoint["processedThroughTurnId"] == "T12"
    checkpoint["boundary"] = dict(reversed(list(checkpoint["boundary"].items())))
    holder = add(conversation, "保存摘要后的下一轮")
    holder.sem_plan["memory"] = checkpoint
    restored = prepare(conversation, release)
    assert restored["notes"] == [note()] and restored["compaction"] is None
    assert [turn.question for turn in conversation.turns[:25]] == original
    add(conversation, "坏摘要不能覆盖旧摘要").sem_plan["memory"] = {"kind": "bad"}
    assert prepare(conversation, release)["notes"] == [note()]


@pytest.mark.parametrize("notes", [
    [note("OTHER")], [note(quote="我叫别人")], [note("T25", "普通问题24")],
    [{**note(), "extra": "no"}], [note(text="x" * 241)],
    [{"text": "missing source", "sources": []}], [note()] * 13,
])
def test_bad_summary_is_deferred_without_destroying_a_valid_business_reply(notes):
    conversation, release = fixture()
    inner, checkpoint, trace = memory.unwrap(envelope(notes), prepare(conversation, release))
    assert json.loads(inner)["chat"]["text"] == "林工"
    assert checkpoint is None and trace["decision"] == "deferred"
    assert all(turn.sem_plan.get("memory") is None for turn in conversation.turns)


@pytest.mark.parametrize("bad_memory", [
    '{"notes":[],"notes":[]}', '{"notes":NaN}', '{"notes":Infinity}',
    '{"notes":[{"text":"note","sources":[],"sources":[]}]}',
])
def test_invalid_json_inside_memory_does_not_destroy_valid_inner_reply(bad_memory):
    conversation, release = fixture()
    raw = '{"reply":{"chat":{"text":"合法回答","resetContext":false}},"memory":' + bad_memory + '}'
    inner, checkpoint, trace = memory.unwrap(raw, prepare(conversation, release))
    assert json.loads(inner) == {"chat": {"text": "合法回答", "resetContext": False}}
    assert checkpoint is None and trace["decision"] == "deferred"
    invalid_reply = '{"reply":{"chat":{"text":"a","text":"b","resetContext":false}},"memory":{"notes":[]}}'
    assert memory.unwrap(invalid_reply, prepare(conversation, release))[0] == invalid_reply


def test_unrequested_missing_and_live_boundary_changes_never_advance_the_checkpoint():
    conversation, release = fixture(2)
    inner, checkpoint, trace = memory.unwrap(envelope([note()]), prepare(conversation, release))
    assert json.loads(inner)["chat"] and checkpoint is None and trace["reason"] == "unexpected-memory"
    conversation, release = fixture()
    ctx = prepare(conversation, release)
    raw = '{"chat":{"text":"正常回答","resetContext":false}}'
    assert memory.unwrap(raw, ctx)[0] == raw and memory.unwrap(raw, ctx)[1] is None
    conversation.turns[0].sem_plan["runtime"] = "changed"
    assert memory.unwrap(envelope([note()]), ctx)[1] is None
    assert memory.lookup(ctx, {"turnIds": ["T1"], "terms": [], "order": "oldest"})["records"] == []


def test_old_note_sources_are_revalidated_and_only_batch_or_previous_sources_are_eligible():
    conversation, release = fixture()
    checkpoint = memory.unwrap(envelope([note()]), prepare(conversation, release))[1]
    add(conversation, "保存摘要").sem_plan["memory"] = checkpoint
    for index in range(12):
        add(conversation, f"后来问题{index}")
    ctx = prepare(conversation, release)
    assert ctx["compaction"] and ctx["compaction"]["turns"][0]["turnId"] == "T13"
    assert memory.unwrap(envelope([note()]), ctx)[1] is not None
    assert memory.unwrap(envelope([note("T2", "普通问题1")]), ctx)[1] is None
    conversation.turns[0].question = "用户已不再提供这段原话"
    assert prepare(conversation, release)["notes"] == []


def test_compaction_and_previous_notes_have_independent_character_budgets():
    conversation, release = fixture(40, long=True)
    notes = [note(quote="林工", text=f"偏好{index}" + "甲" * 230) for index in range(12)]
    checkpoint = memory.unwrap(envelope(notes), prepare(conversation, release))[1]
    assert checkpoint and 3000 < len(memory._dump(notes)) <= 4000
    add(conversation, "保存较长摘要").sem_plan["memory"] = checkpoint
    ctx = prepare(conversation, release)
    batch = ctx["compaction"]
    assert 6 < len(batch["turns"]) <= 12
    assert len(memory._dump({key: value for key, value in batch.items() if key != "previousNotes"})) <= 6000
    assert len([turn for turn in conversation.turns if turn.seq > batch["throughSeq"]]) >= 8
    conversation, release = fixture(9)
    for turn in conversation.turns:
        turn.snapshot["answer"]["text"] = "答" * 2000
    assert len(prepare(conversation, release)["compaction"]["turns"]) == 1


def test_lookup_reads_actual_user_requests_with_safe_projections_and_explicit_order():
    conversation, release = fixture()
    action = add(conversation, "给设备2改名为blue_bridge_returned", answer={"card": "action", "text": "private-result",
        "action": {"name": "设置名称", "type": "rename", "params": {"name": "private-param"},
                   "runId": "private-run", "status": "成功", "stage": {"objId": "private-target"}}})
    add(conversation, "只读查询Score", answer={"card": "table", "table": {"items": ["private-row"]}}).sql_text = "SELECT private_column FROM devices"
    reset = add(conversation, "结束旧任务，换个话题")
    reset.sem_plan["contextReset"] = True
    ctx = prepare(conversation, release)
    exact = memory.lookup(ctx, {"turnIds": [action.code], "terms": [], "order": "oldest"})
    assert exact["records"] == [{"turnId": action.code, "seq": action.seq, "question": action.question,
                                  "reply": {"kind": "action", "name": "设置名称", "type": "rename"}}]
    assert "private" not in json.dumps(exact) and "status" not in json.dumps(exact)
    assert memory.lookup(ctx, {"turnIds": [], "terms": ["score"], "order": "newest"})["records"][0]["reply"] == {"kind": "query"}
    oldest = memory.lookup(ctx, {"turnIds": [], "terms": ["普通问题"], "order": "oldest"})
    newest = memory.lookup(ctx, {"turnIds": [], "terms": ["普通问题"], "order": "newest"})
    assert len(oldest["records"]) == 6 and oldest["truncated"] is True
    assert oldest["records"][0]["turnId"] == "T2" and newest["records"][0]["turnId"] == "T25"
    assert len(memory._dump(oldest["records"])) <= 6000
    assert query_context.previous_query(conversation, release, 8, 4, runtime="r1") is None


@pytest.mark.parametrize("value", [
    {"turnIds": [], "terms": [], "order": "oldest"},
    {"turnIds": ["T1"], "terms": ["林工"], "order": "oldest"},
    {"turnIds": ["T1", "T1"], "terms": [], "order": "oldest"},
    {"turnIds": [], "terms": ["x"] * 6, "order": "oldest"},
    {"turnIds": ["T1"], "terms": [], "order": "bad"},
    {"turnIds": ["T1"], "terms": [], "order": "oldest", "extra": "no"},
])
def test_lookup_strict_contract_is_checked_even_without_available_history(value):
    with pytest.raises(AppError) as exc:
        memory.lookup(None, value)
    assert exc.value.code == "QA_HISTORY_LOOKUP_INVALID"


def test_lookup_character_limit_and_cross_session_boundary():
    conversation, release = fixture()
    for turn in conversation.turns:
        turn.question = "问" * 1000
        turn.snapshot["answer"]["text"] = "答" * 2000
    ctx = prepare(conversation, release)
    result = memory.lookup(ctx, {"turnIds": [], "terms": ["问"], "order": "oldest"})
    assert result["truncated"] is True and len(memory._dump(result["records"])) <= 6000
    conversation.owner_id = 99
    assert memory.lookup(ctx, {"turnIds": ["T1"], "terms": [], "order": "oldest"})["records"] == []
    assert memory.prepare(conversation, release, 8, 4, runtime="r1") is None
