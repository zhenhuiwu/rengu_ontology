"""Unexecuted suggestion edits; regression definitions, not run in local acceptance."""

from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace as Namespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError, Forbidden
from app.modules.qa import action_context, intent, query_context


def fixture():
    catalog = [{"id": "adjust", "name": "调整评分", "version": "v2", "targetKind": "Device",
                "params": [{"api": "score", "name": "评分", "type": "整数", "required": True},
                           {"api": "reason", "name": "原因", "type": "字符串", "required": False}],
                "policy": {"mode": "confirm", "aiAllowed": True}}]
    proposal = {"type": "adjust", "typeVersion": "v2", "name": "调整评分", "objKind": "Device",
                "objId": "1", "objLabel": "合成设备1", "params": {"score": 40, "reason": "检查"}}
    snapshot = intent.action_snapshot(proposal, {"passed": True, "checked": 1})
    turn = Namespace(code="S1-T1", session_id=3, ontology_id=8, release_id=7, answered_ver="v7",
              is_seed=False,
              status="done", kind="answer", sql_text=None, snapshot=snapshot,
              sem_plan={"conversation": query_context.session_context(8, 4, None, None), "runtime": "r1"})
    conversation = Namespace(id=3, owner_id=4, ontology_id=8, scope=None, caliber=None, turns=[turn])
    release = Namespace(id=7, ver="v7", ontology_id=8)
    return catalog, turn, conversation, release


def previous(conversation, release):
    return action_context.previous_action(conversation, release, 8, 4, runtime="r1")


def test_revision_keeps_typed_draft_and_produces_a_separate_suggestion():
    catalog, turn, conversation, release = fixture()
    source = deepcopy(turn.snapshot)
    draft = previous(conversation, release)
    revised, error = action_context.revision("把score改为35，其他不变，不执行。", draft, catalog)
    assert error is None and revised["params"] == {"score": 35, "reason": "检查"}
    assert revised["objId"] == "1" and revised["typeVersion"] == "v2"
    assert revised["context"]["sourceTurnId"] == turn.code
    assert revised["context"]["changes"] == {"score": 35}
    assert turn.snapshot == source and draft["params"]["score"] == 40
    new_card = intent.action_snapshot(revised, {"passed": True, "checked": 1})["answer"]["action"]
    assert new_card["mode"] == "suggest" and "runId" not in new_card
    assert new_card["typeVersion"] == "v2"
    revised_again, error = action_context.revision("把评分改为30，其他参数保持不变", draft, catalog)
    assert error is None and revised_again["params"]["score"] == 30


def test_ambiguous_or_target_edits_cannot_borrow_the_previous_target():
    catalog, _, conversation, release = fixture()
    draft = previous(conversation, release)
    for question in ("把score改为true，其他不变", "把score改为35，目标改为编号2",
                     "把未知参数改为35", "把score改为35并把原因改为检查", "把原因改为检查并将目标改成2"):
        revised, error = action_context.revision(question, draft, catalog)
        assert revised is None and error
    assert action_context.revision("查询设备评分", draft, catalog) is None
    assert action_context.revision("换个问题，把score改为35", draft, catalog) is None
    catalog[0]["version"] = "v3"
    assert action_context.revision("把score改为35", draft, catalog)[1]


def revision_value(draft, changes):
    return {"sourceTurnId": draft["sourceTurnId"], "sourceCardHash": draft["sourceCardHash"], "changes": changes}


def test_ai_revision_plan_merges_multiple_typed_parameters_without_interpreting_text():
    catalog, turn, conversation, release = fixture()
    draft = previous(conversation, release)
    original = deepcopy((draft, turn.snapshot))
    changes = {"score": 35, "reason": "只解释这些词：换个问题、动作、目标、改为；它们是参数的字面值"}
    value = revision_value(draft, changes)
    proposal, problem = action_context.revision_plan(value, draft, catalog)
    assert problem is None and proposal["params"] == changes
    assert proposal["type"] == "adjust" and proposal["typeVersion"] == "v2"
    assert proposal["objKind"] == "Device" and proposal["objId"] == "1"
    assert proposal["context"] == {"sourceTurnId": draft["sourceTurnId"], "sourceCardHash": draft["sourceCardHash"],
                                    "decision": "revised", "changes": changes}
    assert (draft, turn.snapshot) == original
    assert "runId" not in proposal and "stage" not in proposal
    proposal["params"]["score"] = 1
    assert draft["params"]["score"] == 40 and value["changes"]["score"] == 35
    partial, problem = action_context.revision_plan(revision_value(draft, {"score": 30}), draft, catalog)
    assert problem is None and partial["params"] == {"score": 30, "reason": "检查"}


@pytest.mark.parametrize("changes", [
    {}, [], '{"score":35}', {"评分": 35}, {"unknown": 35}, {"score": "35"}, {"score": True},
    {"score": 35.0}, {"reason": 35}, {"score": None}, {"score": float("nan")},
    {"score": float("inf")}, {"reason": "含\x00空字符"}, {1: 35},
    {f"p{i}": i for i in range(33)},
])
def test_ai_revision_plan_rejects_unbounded_unknown_or_coerced_values(changes):
    catalog, _, conversation, release = fixture()
    draft = previous(conversation, release)
    proposal, problem = action_context.revision_plan(revision_value(draft, changes), draft, catalog)
    assert proposal is None and problem
    assert draft["params"] == {"score": 40, "reason": "检查"}


@pytest.mark.parametrize("params", ['{"score":NaN}', {"score": float("inf")}, {"reason": "bad\x00"}])
def test_invalid_stored_suggestion_params_are_not_a_recovery_source(params):
    _, turn, conversation, release = fixture()
    turn.snapshot["answer"]["action"]["params"] = params
    assert previous(conversation, release) is None


def test_legacy_revision_and_new_proposal_reject_unavailable_parameter_contracts():
    catalog, _, conversation, release = fixture()
    draft = previous(conversation, release)
    catalog[0]["params"][0]["type"] = "Unsupported"
    assert action_context.revision("把score改为35", draft, catalog)[1]
    catalog[0]["params"][0]["type"] = "整数"
    question = "请为编号1的设备生成调整建议"
    proposal, problem = intent.parse_action_plan({
        "type": "adjust", "target": {"by": "id", "value": "1", "quote": "编号1的设备"},
        "params": {"score": float("nan")}, "reason": "合成验证",
    }, catalog, question=question)
    assert proposal is None and problem
    assert draft["params"] == {"score": 40, "reason": "检查"}


def test_ai_revision_plan_rejects_foreign_sources_targets_and_execution_authority():
    catalog, source, conversation, release = fixture()
    draft = previous(conversation, release)
    valid = revision_value(draft, {"score": 35})
    for value in (None, {}, "把评分改成35", {**valid, "sourceTurnId": "OTHER-TURN"},
                  {**valid, "sourceCardHash": "0" * 64}, {**valid, "objId": "2"},
                  {**valid, "objKind": "Other"}, {**valid, "type": "other"},
                  {**valid, "typeVersion": "v3"}, {**valid, "stage": {}}, {**valid, "runId": "ACT-1"}):
        proposal, problem = action_context.revision_plan(value, draft, catalog)
        assert proposal is None and problem
    assert action_context.revision_plan(valid, None, catalog)[1]
    for state in ({**draft, "runId": "ACT-1"}, {**draft, "status": "结果未知"},
                  {**draft, "execution": {}}, {**draft, "supersededBy": "OTHER-TURN"},
                  {**draft, "stagedAt": ""}, {**draft, "sourceCardHash": ""},
                  {**draft, "params": '{"score":40}'}, {**draft, "mode": "auto"}):
        assert action_context.revision_plan(valid, state, catalog)[1]
    for key in ("runId", "supersededBy", "executionResult"):
        source.snapshot["answer"]["action"][key] = ""
        assert previous(conversation, release) is None
        assert action_context.revision_plan(valid, previous(conversation, release), catalog)[1]
        del source.snapshot["answer"]["action"][key]


def test_ai_revision_plan_rechecks_current_definition_and_all_retained_parameter_types():
    catalog, _, conversation, release = fixture()
    draft = previous(conversation, release)
    valid = revision_value(draft, {"score": 35})
    for current in ([], None, [*catalog, deepcopy(catalog[0])],
                    [{**catalog[0], "version": "v3"}], [{**catalog[0], "targetKind": "Other"}],
                    [{**catalog[0], "params": [*catalog[0]["params"], deepcopy(catalog[0]["params"][0])]}],
                    [{**catalog[0], "params": [{"api": "score", "type": "整数"}]}]):
        proposal, problem = action_context.revision_plan(valid, draft, current)
        assert proposal is None and problem
    changed = deepcopy(catalog)
    changed[0]["params"][1]["type"] = "整数"
    assert action_context.revision_plan(valid, draft, changed)[1], "untouched values must still match current parameter types"


def test_ai_revision_plan_preserves_json_arrays_and_does_not_share_mutable_values():
    catalog, source, conversation, release = fixture()
    catalog[0]["params"].extend([{"api": "labels", "name": "标签", "type": "枚举列表"},
                                 {"api": "enabled", "name": "启用", "type": "布尔"},
                                 {"api": "ratio", "name": "比例", "type": "小数"}])
    source.snapshot["answer"]["action"]["params"].update(labels=["原标签"], enabled=False, ratio=0.5)
    draft = previous(conversation, release)
    changes = {"labels": ["新标签"], "enabled": True, "ratio": 0.75}
    proposal, problem = action_context.revision_plan(revision_value(draft, changes), draft, catalog)
    assert problem is None and proposal["params"] == {**draft["params"], **changes}
    assert proposal["params"]["enabled"] is True and type(proposal["params"]["ratio"]) is float
    proposal["params"]["labels"].append("仅修改返回值")
    assert changes["labels"] == ["新标签"] and draft["params"]["labels"] == ["原标签"]
    assert proposal["context"]["changes"]["labels"] == ["新标签"]
    for invalid in ({"labels": [1]}, {"enabled": "true"}, {"ratio": True}, {"ratio": float("inf")}):
        assert action_context.revision_plan(revision_value(draft, invalid), draft, catalog)[1]


def test_ai_revision_plan_accepts_the_explicit_change_count_limit_without_dropping_untouched_values():
    catalog, _, conversation, release = fixture()
    catalog[0]["params"].extend({"api": f"p{i}", "type": "整数"} for i in range(32))
    draft = previous(conversation, release)
    changes = {"score": 35, **{f"p{i}": i for i in range(31)}}
    assert len(changes) == 32
    proposal, problem = action_context.revision_plan(revision_value(draft, changes), draft, catalog)
    assert problem is None and proposal["params"] == {**draft["params"], **changes}
    assert proposal["params"]["reason"] == "检查"
    changes["p31"] = 31
    assert action_context.revision_plan(revision_value(draft, changes), draft, catalog)[1]


def test_executed_legacy_and_cross_boundary_cards_are_never_edit_sources():
    _, turn, conversation, release = fixture()
    card = turn.snapshot["answer"]["action"]
    for key, value in (("runId", "ACT-1"), ("runId", ""), ("execution", {}), ("status", "成功"),
                       ("supersededBy", "S1-T2"), ("supersededBy", "")):
        card[key] = value
        assert previous(conversation, release) is None
        del card[key]
    del card["typeVersion"]
    assert previous(conversation, release) is None
    card["typeVersion"] = "v2"
    assert action_context.previous_action(conversation, release, 8, 5, runtime="r1") is None
    assert action_context.previous_action(conversation, release, 8, 4, runtime="changed") is None
    release.id = 8
    assert previous(conversation, release) is None


def add_reply(conversation, source, question, answer, *, trace=None, sql=None):
    turn = deepcopy(source)
    turn.code = f"S1-T{len(conversation.turns) + 1}"
    turn.question, turn.sql_text, turn.snapshot = question, sql, {"answer": answer}
    if trace is not None:
        turn.sem_plan["actionContext"] = trace
    conversation.turns.append(turn)
    return turn


def test_action_draft_crosses_neutral_replies_and_recovers_after_parameter_clarification():
    catalog, source, conversation, release = fixture()
    add_reply(conversation, source, "谢谢", {"card": "text", "text": "不客气"})
    add_reply(conversation, source, "解释动作定义", {"card": "table", "definition": {"ids": ["action:adjust"]}})
    draft = previous(conversation, release)
    assert draft["sourceTurnId"] == source.code
    trace = {"sourceTurnId": source.code, "sourceCardHash": draft["sourceCardHash"],
             "decision": "clarification-required"}
    add_reply(conversation, source, "把评分改为true", {"card": "clarify", "clarify": {"context": "action"}},
              trace=trace)
    restored = previous(conversation, release)
    revised, error = action_context.revision("把评分改为35", restored, catalog)
    assert error is None and revised["params"] == {"score": 35, "reason": "检查"}
    assert revised["objId"] == "1" and restored["sourceCardHash"] == draft["sourceCardHash"]
    source.snapshot["answer"]["action"]["runId"] = "ACT-1"
    assert previous(conversation, release) is None


@pytest.mark.parametrize("barrier", ["query", "rule", "reset", "runtime", "hash", "source", "system"])
def test_action_draft_cannot_be_retrieved_past_a_task_or_trust_boundary(barrier):
    _, source, conversation, release = fixture()
    draft = previous(conversation, release)
    if barrier in ("hash", "source"):
        trace = {"sourceTurnId": source.code, "sourceCardHash": draft["sourceCardHash"],
                 "decision": "clarification-required"}
        trace["sourceCardHash" if barrier == "hash" else "sourceTurnId"] = "wrong"
        add_reply(conversation, source, "修改参数", {"card": "clarify", "clarify": {"context": "action"}}, trace=trace)
    else:
        reply = add_reply(conversation, source, "我们换个话题" if barrier == "reset" else "下一问",
                          {"card": "rule" if barrier == "rule" else "table" if barrier == "query" else "text"},
                          sql="SELECT id FROM devices" if barrier == "query" else None)
        if barrier == "runtime":
            reply.sem_plan["runtime"] = "changed"
        elif barrier == "reset":
            reply.sem_plan["contextReset"] = True
        elif barrier == "system":
            reply.kind = "system"
    assert previous(conversation, release) is None


def test_reset_words_without_a_committed_marker_do_not_select_an_action_boundary():
    _, source, conversation, release = fixture()
    reply = add_reply(conversation, source, "解释‘换个话题’这几个字，不要结束原任务", {"card": "text"})
    assert previous(conversation, release)["sourceTurnId"] == source.code
    reply.sem_plan["contextReset"] = True
    assert previous(conversation, release) is None


@pytest.mark.asyncio
async def test_revision_target_requires_current_unique_visible_row(monkeypatch):
    from app.modules.integration import action_edits
    from app.modules.qa import object_source
    from app.modules.qa import dynamic_ctx, explore_api
    import sqlalchemy as sa

    @asynccontextmanager
    async def nested():
        yield

    session, user = Namespace(begin_nested=nested, info={"ontology_id": 8}), Namespace(ontology_id=8)
    table = sa.table("device", sa.column("id", sa.Integer))
    bound = Namespace(code="Device", out=["id"], cols={"id": table.c.id}, id_col=table.c.id)
    bind = AsyncMock(return_value=(None, bound))
    access = AsyncMock()
    monkeypatch.setattr(explore_api, "_bind", bind)
    monkeypatch.setattr(dynamic_ctx, "_identity_access", access)
    row = AsyncMock(return_value={"id": "1"})
    binding = AsyncMock(return_value=("object", "binding"))
    monkeypatch.setattr(object_source, "check_object_read", lambda viewer: None)
    monkeypatch.setattr(action_edits, "object_binding", binding)
    monkeypatch.setattr(action_edits, "existing_row", row)
    proposal = {"objKind": "Device", "objId": "1"}
    assert await action_context.current_target(session, user, proposal)
    access.assert_awaited_once_with(session, user, bound, filter_keys=["id"])
    row.assert_awaited_once_with(session, user, "object", "binding", "1", lock=False)
    row.side_effect = Forbidden("secret underlying source")
    with pytest.raises(AppError) as denied:
        await action_context.current_target(session, user, proposal)
    assert denied.value.status_code == 403 and "secret" not in denied.value.message
    binding.side_effect = AppError("secret binding details", code="ACTION_EDITS_UNAVAILABLE", status_code=503)
    assert not await action_context.current_target(session, user, proposal)
    binding.side_effect = None
    access.side_effect = AppError("masked identity secret", code="GOVERNANCE_MASK_REQUIRED", status_code=403)
    row.reset_mock()
    with pytest.raises(AppError) as masked:
        await action_context.current_target(session, user, proposal)
    assert masked.value.code == "GOVERNANCE_MASK_REQUIRED" and "secret" not in masked.value.message
    row.assert_not_awaited()
    access.side_effect = None
    assert not await action_context.current_target(session, Namespace(ontology_id=9), proposal)

    def no_read(viewer):
        raise Forbidden("no object read")

    monkeypatch.setattr(object_source, "check_object_read", no_read)
    with pytest.raises(Forbidden):
        await action_context.current_target(session, user, proposal)
