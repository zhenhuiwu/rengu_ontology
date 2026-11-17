"""Definition-only regression checks; run only when backend tests are requested."""

from types import SimpleNamespace

import pytest

from app.modules.qa import federated_context, query_context


def pending_conversation(*, new=False):
    release = SimpleNamespace(id=7, ver="v7", ontology_id=8)
    fields = {"kind": "answer", "status": "done", "is_seed": False, "session_id": 3,
              "ontology_id": 8, "release_id": 7, "answered_ver": "v7", "sql_text": None}
    boundary = query_context.session_context(8, 4, None, None)
    plan = {"steps": [{"id": "base", "object": "Device", "sql": "SELECT id FROM devices", "navigation": None, "latest": None}],
            "finish": {"baseStep": "base"}, "context": {"mode": "new", "sourceTurnId": None}}
    source = SimpleNamespace(**fields, code="S1-T1", question="查询设备和最新态势",
        snapshot={"answer": {"card": "table", "table": {"items": [{"c0": "private-old-row"}]}}},
        sem_plan={"conversation": boundary, "runtime": "old-scan", "queryExecution": {
            "kind": "federated-query-v1", "catalogFingerprint": "stable", "plan": plan}})
    pending = {"kind": "query-clarification-v1", "scope": "query", "sourceKind": "federated",
               "question": "只看A区设备，最新状态应该选哪一个？", "options": ["运行", "故障"],
               "sourceTurnId": None if new else source.code}
    clarification = SimpleNamespace(**fields, code="S1-T2", question=pending["question"],
        snapshot={"answer": {"card": "clarify", "clarify": {"context": "query"}}},
        sem_plan={"conversation": boundary, "runtime": "old-scan", "queryCatalogFingerprint": "stable", "pending": pending})
    conversation = SimpleNamespace(id=3, owner_id=4, ontology_id=8, scope=None, caliber=None, turns=[source, clarification])
    return conversation, release, source, clarification


def test_federated_pending_survives_mirror_scan_change_without_relaxing_legacy_sql_runtime():
    conversation, release, source, _ = pending_conversation()
    assert query_context.pending_clarification(conversation, release, 8, 4, runtime="new-scan") is None
    pending = federated_context.pending_clarification(conversation, release, 8, 4, catalog_fingerprint="stable")
    previous = federated_context.previous_plan(conversation, release, 8, 4, runtime="new-scan", catalog_fingerprint="stable")
    assert pending["question"].startswith("只看A区") and pending["options"] == ["运行", "故障"]
    assert pending["sourceTurnId"] == previous["sourceTurnId"] == source.code
    assert "private-old-row" not in str((pending, previous))


def test_new_partial_clarification_restores_question_for_a_short_answer_without_borrowing_an_old_plan():
    conversation, release, _, _ = pending_conversation(new=True)
    pending = federated_context.pending_clarification(conversation, release, 8, 4, catalog_fingerprint="stable")
    assert pending["sourceTurnId"] is None and pending["question"].startswith("只看A区")
    assert federated_context.previous_plan(conversation, release, 8, 4, catalog_fingerprint="stable") is None
    assert set(pending) == {"kind", "scope", "sourceKind", "question", "options", "sourceTurnId"}


@pytest.mark.parametrize("changed", ["owner", "ontology", "session", "release", "source", "catalog", "scope", "reset"])
def test_federated_pending_preserves_all_history_and_catalog_trust_boundaries(changed):
    conversation, release, source, clarification = pending_conversation()
    if changed == "owner":
        conversation.owner_id = 9
    elif changed == "ontology":
        conversation.ontology_id = 9
    elif changed == "session":
        clarification.session_id = 99
    elif changed == "release":
        clarification.release_id = 99
    elif changed == "source":
        clarification.sem_plan["pending"]["sourceTurnId"] = "OtherSession-T1"
    elif changed == "catalog":
        clarification.sem_plan["queryCatalogFingerprint"] = "changed"
    elif changed == "scope":
        conversation.scope = "different"
    else:
        from copy import deepcopy
        reset = deepcopy(clarification)
        reset.code, reset.snapshot = "S1-T3", {"answer": {"card": "text", "text": "新话题"}}
        reset.sem_plan["contextReset"] = True
        conversation.turns.append(reset)
    assert federated_context.pending_clarification(conversation, release, 8, 4, catalog_fingerprint="stable") is None


def test_multi_source_history_restores_only_the_bound_plan(monkeypatch):
    plan = {"steps": [{"id": "base", "object": "Device", "sql": "SELECT id FROM devices"}],
            "finish": {"baseStep": "base"}, "context": {"mode": "new", "sourceTurnId": None}}
    turn = SimpleNamespace(kind="answer", sql_text=None, code="S1-T1", question="查询设备",
        snapshot={"answer": {"card": "table", "table": {"items": [{"c0": "private-old-row"}]}}},
        sem_plan={"queryExecution": {"kind": "federated-query-v1", "catalogFingerprint": "current", "plan": plan}})
    monkeypatch.setattr(federated_context, "history_turns", lambda *args, **kwargs: iter([turn]))
    previous = federated_context.previous_plan(None, None, 1, 1)
    assert previous["sourceTurnId"] == "S1-T1"
    assert previous["plan"] == plan and previous["plan"] is not plan
    assert "private-old-row" not in str(previous)
    assert federated_context.previous_plan(None, None, 1, 1, catalog_fingerprint="different") is None
    assert federated_context.previous_plan(None, None, 1, 1, catalog_fingerprint="current")["plan"] == plan
    turn.sql_text = "SELECT id FROM devices"
    assert federated_context.previous_plan(None, None, 1, 1) is None


def test_new_business_turn_blocks_older_federated_task(monkeypatch):
    latest = SimpleNamespace(kind="answer", sql_text="SELECT id FROM other", snapshot={}, sem_plan={})
    monkeypatch.setattr(federated_context, "history_turns", lambda *args, **kwargs: iter([latest]))
    assert federated_context.previous_plan(None, None, 1, 1) is None


async def test_new_or_non_federated_question_never_builds_a_navigation_catalog(monkeypatch):
    from app.modules.qa import federated_catalog
    async def forbidden(*args, **kwargs):
        raise AssertionError("unexpected whole-catalog construction")
    monkeypatch.setattr(federated_catalog, "build_catalog", forbidden)
    monkeypatch.setattr(federated_context, "history_turns", lambda *args, **kwargs: iter([]))
    assert await federated_context.restore(None, SimpleNamespace(ontology_id=8), None, None, 4) == (None, None)
    turn = SimpleNamespace(snapshot={"answer": {"card": "table"}}, kind="answer", sql_text=None, sem_plan={})
    monkeypatch.setattr(federated_context, "history_turns", lambda *args, **kwargs: iter([turn]))
    assert await federated_context.restore(None, SimpleNamespace(ontology_id=8), None, None, 4) == (None, None)


async def test_scoped_continuation_revalidates_original_scope_before_rebasing(monkeypatch):
    from app.core.errors import AppError
    from app.modules.qa import federated_catalog
    calls = []
    async def build(session, user, request=None, **kwargs):
        calls.append(kwargs)
        return {"fingerprint": "original", "objects": {"Device": {}}}
    monkeypatch.setattr(federated_catalog, "build_catalog", build)
    previous = {"catalogFingerprint": "original", "catalogScope": {"objectScope": ["Device"], "metricScope": []},
                "plan": {"steps": [{"object": "Device"}]}}
    value = await federated_context.continuation(None, None, previous, {"fingerprint": "expanded", "objects": {"Device": {}, "Type": {}}})
    assert calls == [{"object_codes": ["Device"], "metric_codes": []}]
    assert value["catalogFingerprint"] == "expanded" and previous["catalogFingerprint"] == "original"
    with pytest.raises(AppError):
        await federated_context.continuation(None, None, {**previous, "catalogFingerprint": "changed"}, {"objects": {"Device": {}}})
    with pytest.raises(AppError):
        await federated_context.continuation(None, None, previous, {"objects": {"Other": {}}})


def test_filter_only_followup_keeps_verified_original_semantic_provenance(monkeypatch):
    proof = {'kind': 'federated-query-v1', 'catalogFingerprint': 'current',
             'plan': {'steps': [{'id': 'base', 'object': 'Device'}], 'finish': {'baseStep': 'base'}},
             'semantics': {'version': 2, 'requirements': [{'text': '设备温度', 'field': 'temperature'}],
                           'translations': []}}
    turn = SimpleNamespace(kind='answer', sql_text=None, code='S1-T2', question='只看设备1',
                           snapshot={}, sem_plan={'queryExecution': proof})
    monkeypatch.setattr(federated_context, 'history_turns', lambda *args, **kwargs: iter([turn]))
    previous = federated_context.previous_plan(None, None, 1, 1, catalog_fingerprint='current')
    assert previous['question'] == '只看设备1'
    assert previous['semantics']['requirements'][0]['text'] == '设备温度'
    assert previous['semantics'] is not proof['semantics']
    assert federated_context.previous_plan(None, None, 1, 1, catalog_fingerprint='changed') is None


def test_explanation_returns_conditions_not_full_sql_or_navigation_keys():
    catalog = {"objects": {"Device": {"name": "设备", "fields": {"region": {"name": "区域"}}}}}
    execution = {"complete": True, "steps": [{"id": "base", "rowCount": 2,
        "readAt": "2026-11-06T09:00:00+00:00"}], "plan": {"steps": [{"id": "base", "object": "Device",
        "sql": "SELECT region FROM devices WHERE region = 'A区'", "latest": None, "navigation": None}],
        "finish": {"filters": []}}}
    details = federated_context.explain_plan(execution, catalog)
    assert "A区" in details["steps"][0]["condition"]
    assert "SELECT" not in str(details) and "FROM" not in str(details)
    assert "T09:" not in details["steps"][0]["readAt"]
