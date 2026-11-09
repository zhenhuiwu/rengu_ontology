"""Interface QA regressions: explicit deltas, trust boundaries and actual gateway totals."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError
from app.modules.qa import interface_intent as module


INTERFACES = [{"id": "payable", "lockVersion": 4, "properties": [
    {"id": "amount", "name": "金额", "type": "number"},
    {"id": "state", "name": "状态", "type": "string"}], "implementations": []}]
OLD_FILTERS = [{"propertyId": "amount", "op": "gte", "value": 10},
               {"propertyId": "amount", "op": "lte", "value": 100},
               {"propertyId": "state", "op": "eq", "value": "active"}]


def intent(*, continuing=False):
    return {"interfaceId": "payable", "mode": "rows", "properties": [], "filters": [],
            "context": {"mode": "continue" if continuing else "new",
                        "sourceTurnId": "Q-T001" if continuing else None, "replace": [], "remove": []}}


def previous():
    return {**intent(), "interfaceVersion": 4, "sourceTurnId": "Q-T001", "filters": deepcopy(OLD_FILTERS)}


def test_replace_removes_all_old_bounds_and_preserves_undeclared_filters():
    value = intent(continuing=True)
    value["mode"] = "count"
    value["context"]["replace"] = ["amount"]
    value["filters"] = [{"propertyId": "amount", "op": "gt", "value": 20}]
    plan = module.resolve_plan(value, previous(), INTERFACES)
    assert plan["filters"] == [OLD_FILTERS[2], value["filters"][0]]
    assert plan["mode"] == "count"


def test_count_followup_inherits_every_filter_and_remove_only_declared_field():
    value = intent(continuing=True)
    value["mode"] = "count"
    assert module.resolve_plan(value, previous(), INTERFACES)["filters"] == OLD_FILTERS
    value["context"]["remove"] = ["state"]
    assert module.resolve_plan(value, previous(), INTERFACES)["filters"] == OLD_FILTERS[:2]


def test_new_question_never_inherits_previous_conditions():
    assert module.resolve_plan(intent(), previous(), INTERFACES)["filters"] == []


def test_internal_context_repair_cannot_drop_filters_or_change_task():
    original = intent(continuing=True)
    original["filters"] = [{"propertyId": "amount", "op": "gt", "value": 20}]
    repaired = deepcopy(original)
    repaired["context"]["replace"] = ["amount"]
    assert module.repair_preserves_query(original, repaired)
    repaired["filters"] = []
    assert not module.repair_preserves_query(original, repaired)
    repaired = deepcopy(original)
    repaired["context"].update(mode="new", sourceTurnId=None)
    assert not module.repair_preserves_query(original, repaired)


@pytest.mark.parametrize("case", ["source", "version", "interface", "missing_replace", "overlap", "unknown", "sort", "reset"])
def test_ambiguous_or_unsupported_plans_cannot_read(case):
    value, old = intent(continuing=True), previous()
    if case == "source":
        value["context"]["sourceTurnId"] = "OTHER-T001"
    elif case == "version":
        old["interfaceVersion"] = 3
    elif case == "interface":
        old["interfaceId"] = "another"
    elif case == "missing_replace":
        value["filters"] = [{"propertyId": "amount", "op": "gt", "value": 50}]
    elif case == "overlap":
        value["context"].update(replace=["amount"], remove=["amount"])
    elif case == "unknown":
        value["properties"] = ["physical_amount_column"]
    elif case == "sort":
        value["sort"] = "-amount"
    with pytest.raises(AppError):
        module.resolve_plan(value, old, INTERFACES, reset=case == "reset")


def turn(plan=True, *, runtime="runtime", reset=False, card="table"):
    saved = {"conversation": {"ontologyId": 7, "ownerId": 12, "scope": None, "caliber": None},
             "runtime": runtime, "contextReset": reset}
    if plan:
        saved["interfaceQuery"] = {"kind": "interface-query-v1", **previous()}
        saved["interfaceQuery"].pop("sourceTurnId")
    return SimpleNamespace(code="Q-T001", seq=1, question="查询应付", status="done", is_seed=False,
        session_id=11, ontology_id=7, release_id=18, answered_ver="v2026.11.1", kind="answer", sql_text=None,
        sem_plan=saved, snapshot={"answer": {"card": card, "table": {"items": [{"amount": 99999}]}}})


def trusted_previous(turns, *, runtime="runtime"):
    conversation = SimpleNamespace(id=11, ontology_id=7, owner_id=12, scope=None, caliber=None, turns=turns)
    release = SimpleNamespace(id=18, ontology_id=7, ver="v2026.11.1")
    return module.previous_query(conversation, release, 7, 12, runtime=runtime)


def test_only_committed_plan_supplies_filters_not_displayed_rows():
    assert trusted_previous([turn()])["filters"] == OLD_FILTERS
    assert trusted_previous([turn(plan=False)]) is None
    assert trusted_previous([turn(runtime="older")]) is None
    assert trusted_previous([turn()], runtime=None) is None
    assert trusted_previous([turn(), turn(plan=False, reset=True, card="text")]) is None
    assert trusted_previous([turn(), turn(plan=False)]) is None


@pytest.mark.asyncio
async def test_count_uses_true_gateway_total_and_records_final_plan(monkeypatch):
    monkeypatch.setattr(module, "visible_interfaces", AsyncMock(return_value=INTERFACES))
    gateway = AsyncMock(return_value={"interfaceVersion": 4, "items": [], "total": 314,
        "columns": [{"key": "amount", "title": "金额"}, {"key": "state", "title": "状态"}], "sources": []})
    monkeypatch.setattr(module, "search_interface", gateway)
    value = intent(continuing=True)
    value["mode"] = "count"
    session = SimpleNamespace(info={})
    kind, snapshot, rows = await module.execute(session, None, None, value, previous())
    assert kind == "answer" and rows == 1
    assert snapshot["answer"]["table"]["items"] == [{"c0": 314}]
    assert snapshot["answer"]["resultTotal"] == 314
    assert gateway.await_args.args[1].size == 1
    assert session.info["qa_interface_query"]["filters"] == OLD_FILTERS


@pytest.mark.asyncio
async def test_rows_limit_preserves_real_total_and_duplicate_member_identity(monkeypatch):
    monkeypatch.setattr(module, "visible_interfaces", AsyncMock(return_value=INTERFACES))
    items = [{"objectType": f"member{index % 2}", "id": str(index // 2),
              "values": {"amount": index, "state": "active"}} for index in range(200)]
    gateway = AsyncMock(return_value={"interfaceVersion": 4, "items": items, "total": 301,
        "columns": [{"key": "amount", "title": "金额"}, {"key": "state", "title": "状态"}], "sources": []})
    monkeypatch.setattr(module, "search_interface", gateway)
    kind, snapshot, rows = await module.execute(SimpleNamespace(info={}), None, None, intent(), None)
    assert kind == "answer" and rows == 200
    assert snapshot["answer"]["table"]["total"] == 301
    assert snapshot["answer"]["truncated"] is True
    assert snapshot["answer"]["table"]["items"][0]["c0"] != snapshot["answer"]["table"]["items"][1]["c0"]
    assert gateway.await_args.args[1].size == 200


@pytest.mark.asyncio
async def test_selected_session_scope_cannot_be_silently_dropped(monkeypatch):
    gateway = AsyncMock()
    monkeypatch.setattr(module, "search_interface", gateway)
    with pytest.raises(AppError):
        await module.execute(SimpleNamespace(info={}), None, None, intent(), None, session_scope="华东")
    gateway.assert_not_awaited()


def test_intent_and_navigation_support_does_not_open_history_or_handoff_fences():
    from app.modules.qa.chain import (_federated_handoff_problem, _history_final_allowed,
        _interface_handoff_problem, _memory_reply_candidate, _navigation_shape, parse_intent)
    import json

    reply = json.dumps({"interfaceQuery": intent()}, ensure_ascii=False)
    assert parse_intent(reply)[0] == "interfaceQuery"
    assert _navigation_shape(reply)[1] is True
    assert _memory_reply_candidate(reply)[2] == "interfaceQuery"
    assert _history_final_allowed("interfaceQuery", intent()) is False
    assert _federated_handoff_problem("interfaceQuery", intent(continuing=True), {"sourceTurnId": "Q-T001"})
    assert _federated_handoff_problem("interfaceQuery", intent(), {"sourceTurnId": "Q-T001"}) is None
    assert _interface_handoff_problem("sql", "SELECT 1", previous())
