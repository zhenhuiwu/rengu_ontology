"""Definitions only: planner behavior with in-memory executor/model responses, no source I/O."""

import json
import time
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.modules.qa import federated_agent as agent


CATALOG = {"fingerprint": "visible-v1", "objects": {
    "Device": {"id": "Device", "name": "设备", "table": "device", "kind": "local"},
    "Situation": {"id": "Situation", "name": "态势", "table": "situation", "kind": "elasticsearch"},
}, "relations": {"DeviceSituation": {"id": "DeviceSituation", "name": "设备态势"}}}


def command(id="base", *, navigation=None):
    return {"id": id, "object": "Situation" if navigation else "Device",
            "sql": "SELECT id, name FROM situation" if navigation else "SELECT id, name FROM device",
            "navigation": navigation, "latest": None}


def plan(steps, finish=None, **extra):
    return {"steps": steps, "finish": finish, "context": {"mode": "new", "sourceTurnId": None}, **extra}


FINISH = {"baseStep": "base", "attachments": [], "fields": [], "filters": [], "groupBy": [],
          "aggregates": [], "order": [], "limit": None}


class Model:
    def __init__(self, replies=()):
        self.replies = iter(replies)
        self.calls = []

    async def generate_sql(self, messages):
        self.calls.append(messages)
        reply = next(self.replies)
        return reply if isinstance(reply, str) else json.dumps({"queryPlan": reply})


@pytest.mark.asyncio
async def test_discovery_keeps_repairs_in_the_callers_evidence_loop(executor):
    model = Model()
    initial = plan([command()], FINISH)
    initial["context"]["delta"] = {"replace": ["filters.status"]}
    with pytest.raises(AppError, match="新问题不提供续问delta"):
        await agent.run_plan(SimpleNamespace(info={}), None, model, None, CATALOG,
                             initial, "读取设备", repair=False)
    assert not model.calls
    assert not Executor.instances[-1].calls


class Executor:
    instances = []
    error = None
    value_candidates = {}
    row_counts = {}

    def close(self):
        pass

    def __init__(self, session, conn, user, catalog, on_status=None):
        self.records = []
        self.calls = []
        self.instances.append(self)

    async def query(self, value):
        if self.error is not None:
            raise self.error
        signature = value["object"] + value["sql"] + str(value["navigation"])
        reused = any(row["signature"] == signature for row in self.records)
        summary = {"id": value["id"], "object": value["object"], "rowCount": self.row_counts.get(value["id"], 1), "complete": True,
                   "signature": signature, "reused": reused, "source": {"sourceType": "fixture"}}
        if self.value_candidates.get(value["id"]):
            summary["valueCandidates"] = self.value_candidates[value["id"]]
        self.records.append(summary)
        self.calls.append(value)
        return summary

    def summaries(self):
        return self.records

    async def validate_catalog(self):
        return None

    def finish(self, value):
        return {"keys": ["名称"], "rows": [["真实读取值"]], "dataSources": [],
                "execution": {"steps": self.records}, "plan": {"steps": self.calls, "finish": value},
                "total": 1, "truncated": False}


@pytest.fixture
def executor(monkeypatch):
    from app.modules.qa import federated_query
    Executor.instances = []
    Executor.error = None
    Executor.value_candidates, Executor.row_counts = {}, {}
    monkeypatch.setattr(federated_query, "Executor", Executor)
    return Executor


async def test_initial_dependency_plan_executes_in_order_without_a_confirmation_model_call(executor):
    model, session = Model(), SimpleNamespace(info={})
    detail = command("detail", navigation={"fromStep": "base", "relationId": "DeviceSituation"})
    result = await agent.run_plan(session, None, model, None, CATALOG, plan([detail, command()], FINISH), "读取设备态势")
    assert [value["id"] for value in executor.instances[0].calls] == ["base", "detail"]
    assert model.calls == []
    assert result["execution"]["kind"] == "federated-query-v1"
    assert result["execution"]["catalogFingerprint"] == "visible-v1"
    assert session.info["qa_query_execution"] == result["execution"]


async def test_duplicate_reads_cannot_keep_the_model_loop_running(executor):
    unfinished = plan([command()], reason="缺少最终关联条件")
    model = Model([unfinished, unfinished])
    with pytest.raises(AppError) as error:
        await agent.run_plan(SimpleNamespace(info={}), None, model, None, CATALOG, unfinished, "读取设备态势")
    assert error.value.code == "FEDERATED_QUERY_NO_PROGRESS"
    assert len(model.calls) == 2
    assert len({row["signature"] for row in executor.instances[0].records}) == 1


async def test_missing_information_can_be_clarified_without_publishing_partial_execution(executor):
    clarification = {"term": "关联字段", "question": "请明确设备关联哪一种态势？", "options": []}
    model, session = Model([json.dumps({"clarify": clarification})]), SimpleNamespace(info={})
    result = await agent.run_plan(session, None, model, None, CATALOG,
                                 plan([command()], reason="尚缺唯一关系"), "读取设备态势")
    assert result == {"clarification": clarification, "context": {"mode": "new", "sourceTurnId": None}}
    assert "qa_query_execution" not in session.info


async def test_continuation_clarification_keeps_its_validated_source_without_old_rows(executor):
    clarification = {"term": "状态", "question": "请明确筛选哪一种最新状态？", "options": ["运行", "故障"]}
    initial = plan([command()], reason="需要明确状态")
    initial["context"] = {"mode": "continue", "sourceTurnId": "T001"}
    previous = {"sourceTurnId": "T001", "catalogFingerprint": "visible-v1", "plan": {}, "question": "原问题"}
    result = await agent.run_plan(SimpleNamespace(info={}), None, Model([json.dumps({"clarify": clarification})]),
        None, CATALOG, initial, "其中只看指定状态", previous=previous)
    assert result == {"clarification": clarification, "context": {"mode": "continue", "sourceTurnId": "T001"}}
    assert set(result) == {"clarification", "context"}


async def test_invalid_read_shape_does_not_discard_an_already_validated_task_source(executor):
    clarification = {"term": "对象关系", "question": "请明确要关联哪种态势？", "options": []}
    initial = plan([command()], FINISH)
    initial["steps"][0]["object"] = "Unknown"
    initial["context"] = {"mode": "continue", "sourceTurnId": "T001"}
    previous = {"sourceTurnId": "T001", "catalogFingerprint": "visible-v1"}
    result = await agent.run_plan(SimpleNamespace(info={}), None, Model([json.dumps({"clarify": clarification})]),
        None, CATALOG, initial, "只补充一种态势", previous=previous)
    assert result["context"] == initial["context"] and executor.instances[0].calls == []


@pytest.mark.parametrize("intent,value", [("sql", "SELECT id FROM device"), ("metric", {"metric": {}}),
    ("query", {"sql": "SELECT id FROM device", "context": {"mode": "continue", "sourceTurnId": "T001"}})])
def test_trusted_federated_source_cannot_be_bypassed_by_sql_or_metric(intent, value):
    from app.modules.qa import chain
    assert chain._federated_handoff_problem(intent, value, {"sourceTurnId": "T001"})
    assert chain._federated_handoff_problem(intent, value, None) is None


def test_explicit_new_query_can_leave_federated_task_but_bare_sql_cannot_skip_a_new_pending_task():
    from app.modules.qa import chain
    new_query = {"sql": "SELECT id FROM device", "context": {"mode": "new", "sourceTurnId": None}}
    assert chain._federated_handoff_problem("query", new_query, {"sourceTurnId": "T001"}) is None
    pending = {"sourceKind": "federated", "sourceTurnId": None, "question": "尚待明确的新任务"}
    assert chain._federated_handoff_problem("sql", "SELECT id FROM device", pending)
    assert chain._federated_handoff_problem("metric", {"metric": {}}, pending)
    assert chain._federated_handoff_problem("queryPlan", plan([command()], FINISH), pending) is None


async def test_empty_value_candidates_stop_children_and_only_corrected_dependencies_are_saved(executor):
    executor.row_counts = {"base": 0}
    executor.value_candidates = {"base": [{"field": "region", "queryValue": "A", "values": ["A区"],
        "complete": True, "source": {"sourceType": "fixture"}, "readAt": "2026-11-06T00:00:00Z"}]}
    wrong = command()
    wrong["sql"] += " WHERE region = 'A' AND status = 'ready'"
    corrected = command("corrected")
    corrected["sql"] += " WHERE region = 'A区' AND status = 'ready'"
    detail = command("detail", navigation={"fromStep": "base", "relationId": "DeviceSituation"})
    corrected_detail = command("correctedDetail", navigation={"fromStep": "corrected", "relationId": "DeviceSituation"})
    finish = {**FINISH, "baseStep": "corrected", "attachments": [
        {"step": "correctedDetail", "relationId": "DeviceSituation", "kind": "left"}]}
    model, session = Model([plan([corrected, corrected_detail], finish)]), SimpleNamespace(info={})
    result = await agent.run_plan(session, None, model, None, CATALOG,
        plan([wrong, detail], {**FINISH, "attachments": [{"step": "detail", "relationId": "DeviceSituation", "kind": "left"}]}),
        "只看A区，其他条件不变")
    assert [read["id"] for read in executor.instances[0].calls] == ["base", "corrected", "correctedDetail"]
    assert [read["id"] for read in result["plan"]["steps"]] == ["corrected", "correctedDetail"]
    assert [read["id"] for read in result["execution"]["steps"]] == ["base", "corrected", "correctedDetail"]
    assert "其他条件不变" in model.calls[0][1]["content"]
    assert "valueCandidates" in model.calls[0][-1]["content"]
    assert "status = 'ready'" in result["plan"]["steps"][0]["sql"]


async def test_true_empty_read_without_candidates_does_not_request_a_model_repair(executor):
    executor.row_counts = {"base": 0}
    model = Model()
    await agent.run_plan(SimpleNamespace(info={}), None, model, None, CATALOG, plan([command()], FINISH), "读取设备")
    assert len(executor.instances[0].calls) == 1 and model.calls == []


async def test_repeated_empty_candidates_are_not_progress_and_cannot_be_finished_as_a_success(executor):
    candidate = [{"field": "region", "queryValue": "A", "values": ["A区"], "complete": True}]
    executor.row_counts = {"base": 0}
    executor.value_candidates = {"base": candidate}
    initial = plan([command()], FINISH)
    model = Model([plan([], FINISH), plan([], FINISH)])
    with pytest.raises(AppError) as error:
        await agent.run_plan(SimpleNamespace(info={}), None, model, None, CATALOG, initial, "A区设备")
    assert error.value.code == "FEDERATED_QUERY_NO_PROGRESS"
    assert len(executor.instances[0].calls) == 1 and len(model.calls) == 2


def test_replay_plan_keeps_recursive_navigation_dependencies_and_drops_unused_probes():
    commands = {"unused": command("unused"), "origin": command("origin"),
        "middle": command("middle", navigation={"fromStep": "origin", "relationId": "DeviceSituation"}),
        "final": command("final", navigation={"fromStep": "middle", "relationId": "DeviceSituation"})}
    assert [value["id"] for value in agent._required_commands(commands, {**FINISH, "baseStep": "final"})] == [
        "origin", "middle", "final"]


@pytest.mark.parametrize("code,status", [("NO_PERMISSION", 403), ("SOURCE_UNAVAILABLE", 503),
    ("FEDERATED_QUERY_INCOMPLETE", 422), ("FEDERATED_LATEST_AMBIGUOUS", 422)])
async def test_permissions_source_failure_and_incomplete_data_never_trigger_model_repair(executor, code, status):
    executor.error = AppError("不能完整读取", code=code, status_code=status)
    model = Model()
    with pytest.raises(AppError) as error:
        await agent.run_plan(SimpleNamespace(info={}), None, model, None, CATALOG, plan([command()], FINISH), "读取设备")
    assert error.value.code == code and model.calls == []


@pytest.mark.parametrize("previous", [None, {"sourceTurnId": "other", "catalogFingerprint": "visible-v1"},
    {"sourceTurnId": "T001", "catalogFingerprint": "old"}])
async def test_untrusted_or_stale_continuation_cannot_execute_any_read(executor, previous):
    initial = plan([command()], FINISH)
    initial["context"] = {"mode": "continue", "sourceTurnId": "T001"}
    with pytest.raises(AppError):
        await agent.run_plan(SimpleNamespace(info={}), None, Model(), None, CATALOG, initial, "继续", previous=previous)
    assert executor.instances[0].calls == []


async def test_expired_whole_question_deadline_does_not_start_a_source_read(executor):
    with pytest.raises(AppError) as error:
        await agent.run_plan(SimpleNamespace(info={}), None, Model(), None, CATALOG,
                             plan([command()], FINISH), "读取设备", started_at=time.monotonic() - 181)
    assert error.value.code == "QUERY_TIMEOUT" and executor.instances == []


def test_public_snapshot_excludes_sql_samples_and_join_keys_and_preserves_decimal_precision():
    result = {"keys": ["精确汇总"], "rows": [[Decimal("1234567890.123456789")]], "dataSources": [],
        "plan": plan([command()], FINISH), "execution": {"steps": [
            {"id": "base", "object": "Device", "rowCount": 1, "elapsedMs": 5, "reused": False,
             "source": {"sourceType": "fixture"}, "sql": "SELECT secret FROM device", "sample": [{"secret": "private"}],
             "keys": ["private-id"]}]}}
    kind, snapshot = agent.result_snapshot(result, CATALOG, "精确汇总")
    assert kind == "answer" and snapshot["answer"]["canPin"] is False
    assert snapshot["answer"]["table"]["items"] == [{"c0": "1234567890.123456789"}]
    public = json.dumps(snapshot["answer"]["queryExecution"], ensure_ascii=False)
    assert all(value not in public for value in ("SELECT", "secret", "sample", "private-id"))


def test_public_snapshot_formats_declared_es_timestamp_but_preserves_text_and_counts():
    catalog = deepcopy(CATALOG)
    catalog["objects"]["Device"]["fields"] = {"at": {"type": "timestamp"}, "id": {"type": "string"}}
    iso = "2026-11-06T09:00:00.000Z"
    finish = {**FINISH, "fields": [
        {"step": "base", "field": "at", "label": "观测时间"},
        {"step": "base", "field": "id", "label": "编号"},
    ]}
    result = {"keys": ["观测时间", "编号"], "rows": [[iso, iso], [None, None]],
              "plan": plan([command()], finish), "execution": {"steps": []}, "dataSources": []}
    _, snapshot = agent.result_snapshot(result, catalog, "观测时间和编号")
    table = snapshot["answer"]["table"]
    assert table["items"] == [{"c0": "2026-11-06 17:00:00", "c1": iso}, {"c0": None, "c1": None}]
    assert [column.get("dataType") for column in table["columns"]] == ["timestamp", "text"]
    result.update(keys=["最新时间", "次数"], rows=[[iso, 2]], plan=plan([command()], {
        **FINISH, "aggregates": [
            {"op": "max", "step": "base", "field": "at", "label": "最新时间"},
            {"op": "count", "step": "base", "field": "at", "label": "次数"},
        ],
    }))
    _, snapshot = agent.result_snapshot(result, catalog, "最新时间和次数")
    assert snapshot["answer"]["table"]["items"] == [{"c0": "2026-11-06 17:00:00", "c1": 2}]


def test_main_intent_and_memory_envelope_recognize_query_plan():
    from app.modules.qa import chain
    raw = json.dumps({"queryPlan": plan([command()], FINISH)})
    assert chain.parse_intent(raw)[0] == "queryPlan"
    assert chain._memory_reply_candidate(raw)[2] == "queryPlan"


@pytest.mark.parametrize("wrapper", ["{}", "```json\n{}\n```", "```\n{}\n```"])
def test_standalone_json_and_unlabelled_json_fences_route_to_query_plan(wrapper):
    from app.modules.qa import chain
    value = plan([command()], FINISH)
    reply = wrapper.format(json.dumps({"queryPlan": value}))
    assert chain.parse_intent(reply) == ("queryPlan", value)
    assert chain._navigation_shape(reply)[1] is True


@pytest.mark.parametrize("reply", ['说明文字\n{"queryPlan":{}}', '```\n{"queryPlan":\n```',
    '{"queryPlan":{"steps":[]', '{"queryPlan":{},"queryPlan":{}}'])
def test_broken_or_prose_mixed_json_is_never_extracted_as_a_partial_plan(reply):
    from app.modules.qa import chain
    assert chain._navigation_shape(reply)[1] is False
    assert chain.parse_intent(reply)[0] != "queryPlan"


async def test_navigation_format_is_repaired_once_before_intent_dispatch_and_logs_only_shape(caplog):
    from app.modules.qa import chain
    from app.modules.qa.generation_budget import GenerationBudget
    caplog.set_level("INFO", logger="app.qa.intent")
    value = plan([command()], FINISH)
    model = Model([json.dumps({"queryPlan": value})])
    messages = [{"role": "user", "content": "原始跨来源问题"}]
    repaired, used = await chain._checked_navigation_reply(model, messages, '{"queryPlan": BROKEN_PRIVATE_VALUE',
        memory_context=None, session=SimpleNamespace(info={}), budget=GenerationBudget(), repair_used=False)
    assert used is True and chain.parse_intent(repaired) == ("queryPlan", value)
    assert len(model.calls) == 1 and messages[0]["content"] == "原始跨来源问题"
    assert "shape=json-syntax" in caplog.text and "BROKEN_PRIVATE_VALUE" not in caplog.text


@pytest.mark.parametrize("memory_context,checkpoint,needs_memory", [
    (None, None, False),
    ({"compaction": None}, None, False),
    ({"compaction": {"turns": []}}, {"notes": []}, False),
    ({"compaction": {"turns": []}}, None, True),
])
async def test_navigation_repair_requires_memory_envelope_only_for_pending_compaction(
        memory_context, checkpoint, needs_memory):
    from app.modules.qa import chain
    from app.modules.qa.generation_budget import GenerationBudget
    value = plan([command()], FINISH)
    model = Model([json.dumps({"queryPlan": value})])
    messages = []
    info = {"qa_memory_update": checkpoint} if checkpoint is not None else {}
    repaired, used = await chain._checked_navigation_reply(model, messages, '{"queryPlan": INVALID',
        memory_context=memory_context, session=SimpleNamespace(info=info),
        budget=GenerationBudget(), repair_used=False)
    assert used is True and chain.parse_intent(repaired) == ("queryPlan", value)
    instruction = messages[-1]["content"]
    assert ("最外层必须为reply+memory封套" in instruction) is needs_memory
    assert ("本轮直接返回普通单意图对象" in instruction) is not needs_memory
    assert "steps、finish、context必须完整放在queryPlan意图键内部" in instruction
    assert len(model.calls) == 1


async def test_repeated_invalid_navigation_format_stops_without_a_second_repair():
    from app.modules.qa import chain
    from app.modules.qa.generation_budget import GenerationBudget
    model = Model(['{"queryPlan": INVALID'])
    with pytest.raises(AppError) as error:
        await chain._checked_navigation_reply(model, [], '{"queryPlan": INVALID', memory_context=None,
            session=SimpleNamespace(info={}), budget=GenerationBudget(), repair_used=False)
    assert error.value.code == "QA_INTENT_FORMAT" and len(model.calls) == 1


def test_legacy_plain_sql_and_sql_fences_remain_accepted():
    from app.modules.qa import chain
    for reply in ("SELECT id FROM device", "```sql\nSELECT id FROM device\n```", "```\nSELECT id FROM device\n```"):
        assert chain.parse_intent(reply) == ("sql", "SELECT id FROM device")
        assert chain._navigation_shape(reply)[1] is True
    assert "三选一输出" not in chain._GUIDELINES
    assert "queryPlan读取步骤保留真实列名" in chain._GUIDELINES


@pytest.mark.parametrize("raw", ['{"queryPlan":{},"queryPlan":{}}', '{"queryPlan":{"steps":NaN}}',
    '{"queryPlan":{},"action":{}}'])
def test_supplemental_model_reply_rejects_ambiguous_or_non_json_values(raw):
    with pytest.raises(AppError) as error:
        agent._parse_reply(raw)
    assert error.value.code == "FEDERATED_QUERY_INVALID"


@pytest.mark.parametrize("raw,shape", [('{"queryPlan":{},"queryPlan":{}}', "json-duplicate-key"),
    ('{"queryPlan":{"value":NaN}}', "json-nonfinite"), ('{"queryPlan": INVALID', "json-syntax")])
def test_format_diagnostics_distinguish_only_safe_failure_categories(raw, shape):
    assert agent.inspect_reply(raw) == (shape, None)


def test_es_single_source_guide_keeps_date_labels_and_federated_raw_read_contract_separate():
    assert agent.ES_SQL_GUIDE not in agent.GUIDE
    assert "CAST(DATE_TRUNC('day', observed_at AT TIME ZONE 'UTC') AS DATE)" in agent.ES_SQL_GUIDE
    assert "'month'" in agent.ES_SQL_GUIDE and "'Asia/Shanghai'" in agent.ES_SQL_GUIDE
    assert '不要 TO_CHAR' in agent.ES_SQL_GUIDE and '不得擅自改变用户时区' in agent.ES_SQL_GUIDE
    assert 'read SQL 仍只能投影真实列' in agent.ES_SQL_GUIDE


def continuation_case():
    cat = deepcopy(CATALOG)
    cat['objects']['Device']['fields'] = {name: {} for name in ('id', 'name', 'region', 'score')}
    old_read = {**command(), 'sql': "SELECT id, name, region, score FROM device WHERE region = 'A区' AND score >= 10 AND score <= 80"}
    old_finish = {**deepcopy(FINISH), 'fields': [{'step': 'base', 'field': 'name', 'label': '名称'}], 'limit': 5}
    previous = {'sourceTurnId': 'T001', 'catalogFingerprint': 'visible-v1',
                'plan': plan([old_read], old_finish)}
    initial = plan([{**command(), 'sql': "SELECT id, name, region, score FROM device WHERE region = 'B区'"}], deepcopy(old_finish))
    initial['context'] = {'mode': 'continue', 'sourceTurnId': 'T001', 'delta': {
        'replace': [{'step': 'base', 'field': 'region'}], 'remove': [], 'shapeChanged': False,
        'latestChanged': [], 'orderChanged': False, 'limitChanged': False}}
    return cat, previous, initial


async def test_continuation_merges_once_before_read_and_persists_the_actual_merged_plan(executor):
    cat, previous, initial = continuation_case()
    result = await agent.run_plan(SimpleNamespace(info={}), None, Model(), None, cat, initial, 'A区改B区，其他不变', previous=previous)
    reads = executor.instances[0].calls
    assert len(reads) == 1 and 'B区' in reads[0]['sql']
    assert '>= 10' in reads[0]['sql'] and '<= 80' in reads[0]['sql']
    assert result['plan']['steps'] == reads
    assert result['plan']['finish'] == previous['plan']['finish']
    assert result['plan']['context'] == initial['context']


async def test_missing_continuation_delta_is_repaired_before_any_read_and_keeps_task_identity(executor):
    cat, previous, corrected = continuation_case()
    initial = deepcopy(corrected)
    initial['context'].pop('delta')
    model = Model([corrected])
    result = await agent.run_plan(SimpleNamespace(info={}), None, model, None, cat, initial, '改B区', previous=previous)
    assert len(model.calls) == 1 and 'delta' in model.calls[0][-1]['content']
    assert len(executor.instances[0].calls) == 1
    assert result['plan']['context'] == corrected['context']


async def test_continuation_repair_cannot_drift_delta_or_switch_to_new(executor):
    cat, previous, initial = continuation_case()
    initial['finish'] = None
    initial['reason'] = '先读一些数据'
    drift = deepcopy(initial)
    drift['finish'] = deepcopy(FINISH)
    drift['context']['delta']['replace'] = []
    model = Model([drift])
    with pytest.raises(AppError) as caught:
        await agent.run_plan(SimpleNamespace(info={}), None, model, None, cat, initial, '改B区', previous=previous)
    assert caught.value.code == 'FEDERATED_QUERY_NO_PROGRESS'
    assert executor.instances[0].calls == [] and len(model.calls) == 1


async def test_continuation_candidate_cannot_rewrite_an_already_read_step(executor):
    cat, previous, initial = continuation_case()
    executor.row_counts = {'base': 0}
    executor.value_candidates = {'base': [{'field': 'region', 'queryValue': 'B', 'values': ['B区'], 'complete': True}]}
    initial['steps'][0]['sql'] = "SELECT id, name, region, score FROM device WHERE region = 'B'"
    repaired = deepcopy(initial)
    repaired['steps'][0]['sql'] = "SELECT id, name, region, score FROM device WHERE region = 'B区'"
    clarification = {'term': '地区筛选', 'question': '是否按B区作为新问题重新查询？', 'options': ['按B区重新查询']}
    model = Model([repaired, json.dumps({'clarify': clarification})])
    result = await agent.run_plan(SimpleNamespace(info={}), None, model, None, cat, initial, '只看B区', previous=previous)
    assert len(executor.instances[0].calls) == 1
    assert result['clarification'] == clarification and result['context'] == initial['context']


async def test_supplemental_planning_reuses_a_deep_copy_of_the_original_skill_and_clock_context(executor):
    planning = [{'role': 'system', 'content': 'selected skills; clock=2026-11-07T08:00:00+08:00; code R means运行'},
                {'role': 'user', 'content': '查询原文'}]
    before = deepcopy(planning)
    model = Model([plan([], FINISH)])
    await agent.run_plan(SimpleNamespace(info={}), None, model, None, CATALOG,
                         plan([command()], reason='缺少最终展示'), '查询原文', planning_messages=planning)
    assert model.calls[0][:len(before)] == before and planning == before


async def test_undeclared_shape_is_repaired_before_any_source_read_without_losing_filters(executor):
    cat, previous, initial = continuation_case()
    initial['steps'][0]['sql'] = "SELECT id, score FROM device WHERE region = 'B区'"
    initial['finish']['fields'] = [{'step': 'base', 'field': 'score', 'label': '评分'}]
    repaired = deepcopy(initial)
    repaired['context']['delta']['shapeChanged'] = True
    model = Model([repaired])
    result = await agent.run_plan(SimpleNamespace(info={}), None, model, None, cat, initial, '地区改B区，并改看评分', previous=previous)
    assert len(model.calls) == 1 and len(executor.instances[0].calls) == 1
    assert result['plan']['finish']['fields'] == repaired['finish']['fields']
    assert result['plan']['context']['delta']['shapeChanged'] is True
    assert '>= 10' in executor.instances[0].calls[0]['sql'] and '<= 80' in executor.instances[0].calls[0]['sql']


async def test_shape_flag_repair_does_not_allow_other_delta_changes(executor):
    cat, previous, initial = continuation_case()
    initial['finish']['fields'] = [{'step': 'base', 'field': 'score', 'label': '评分'}]
    malicious = deepcopy(initial)
    malicious['context']['delta'].update(shapeChanged=True, remove=[{'step': 'base', 'field': 'score'}])
    with pytest.raises(AppError) as caught:
        await agent.run_plan(SimpleNamespace(info={}), None, Model([malicious]), None, cat, initial, '改看评分', previous=previous)
    assert caught.value.code == 'FEDERATED_QUERY_NO_PROGRESS' and executor.instances[0].calls == []


async def test_server_reported_filter_delta_can_be_added_before_any_successful_read(executor):
    cat, previous, initial = continuation_case()
    initial['steps'][0]['sql'] += ' AND score > 20 AND score <= 80'
    corrected = deepcopy(initial)
    corrected['context']['delta']['replace'].append({'step': 'base', 'field': 'score'})
    model = Model([corrected])
    result = await agent.run_plan(SimpleNamespace(info={}), None, model, None, cat, initial, '地区改B区，下限改为大于20，上限不变', previous=previous)
    assert len(model.calls) == 1 and len(executor.instances[0].calls) == 1
    assert result['plan']['context'] == corrected['context']
    sql = executor.instances[0].calls[0]['sql']
    assert '> 20' in sql and '<= 80' in sql and '>= 10' not in sql and 'B区' in sql


@pytest.mark.parametrize('drift', ['drop_replace', 'other_field', 'remove', 'shape', 'latest', 'source'])
async def test_filter_delta_repair_cannot_change_anything_outside_server_reported_fields(executor, drift):
    cat, previous, initial = continuation_case()
    initial['steps'][0]['sql'] += ' AND score > 20'
    corrected = deepcopy(initial)
    corrected['context']['delta']['replace'].append({'step': 'base', 'field': 'score'})
    if drift == 'drop_replace':
        corrected['context']['delta']['replace'] = [{'step': 'base', 'field': 'score'}]
    elif drift == 'other_field':
        corrected['context']['delta']['replace'].append({'step': 'base', 'field': 'name'})
    elif drift == 'remove':
        corrected['context']['delta']['remove'].append({'step': 'base', 'field': 'name'})
    elif drift == 'shape':
        corrected['context']['delta']['shapeChanged'] = True
    elif drift == 'latest':
        corrected['context']['delta']['latestChanged'] = ['base']
    else:
        corrected['context']['sourceTurnId'] = 'other'
    with pytest.raises(AppError) as caught:
        await agent.run_plan(SimpleNamespace(info={}), None, Model([corrected]), None, cat, initial, '改条件', previous=previous)
    assert caught.value.code == 'FEDERATED_QUERY_NO_PROGRESS' and executor.instances[0].calls == []


@pytest.mark.parametrize('details', [
    {'repair': 'filterDelta', 'fields': [{'step': 'base', 'field': 'unknown'}]},
    {'repair': 'filterDelta', 'fields': [{'step': 'unknown', 'field': 'score'}]},
    {'repair': 'filterDelta', 'fields': [{'step': 'base', 'field': 'score'}], 'extra': True},
    {'repair': 'filterDelta', 'fields': [{'step': 'base', 'field': 'score'}] * 2},
    {'repair': 'other', 'fields': [{'step': 'base', 'field': 'score'}]},
])
def test_filter_delta_repair_evidence_requires_whitelisted_shape_and_registered_fields(details):
    cat, previous, _ = continuation_case()
    assert agent._filter_delta_fields(details, previous, cat) == set()


async def test_filter_delta_cannot_be_unlocked_after_a_successful_read(executor, monkeypatch):
    cat, previous, initial = continuation_case()
    cat['objects']['Situation']['fields'] = {'id': {}, 'name': {}}
    detail = command('detail', navigation={'fromStep': 'base', 'relationId': 'DeviceSituation'})
    attachment = {'step': 'detail', 'relationId': 'DeviceSituation', 'kind': 'left'}
    previous['plan']['steps'].append(deepcopy(detail))
    previous['plan']['finish']['attachments'] = [deepcopy(attachment)]
    initial['steps'].append(detail)
    initial['finish']['attachments'] = [attachment]
    original_query = executor.query

    async def guarded_query(self, value):
        if value['id'] == 'detail':
            raise AppError('unsupported source syntax', code='ES_QUERY_UNSUPPORTED', status_code=422)
        return await original_query(self, value)

    monkeypatch.setattr(executor, 'query', guarded_query)
    undeclared = deepcopy(initial)
    undeclared['steps'][0]['sql'] += ' AND score > 20'
    corrected = deepcopy(undeclared)
    corrected['context']['delta']['replace'].append({'step': 'base', 'field': 'score'})
    model = Model([undeclared, corrected])
    with pytest.raises(AppError) as caught:
        await agent.run_plan(SimpleNamespace(info={}), None, model, None, cat, initial, '改条件', previous=previous)
    assert caught.value.code == 'FEDERATED_QUERY_NO_PROGRESS'
    assert len(executor.instances[0].calls) == 1 and executor.instances[0].calls[0]['id'] == 'base'
