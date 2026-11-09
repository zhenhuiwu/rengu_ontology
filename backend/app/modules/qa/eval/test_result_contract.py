"""Targeted regressions, intentionally not executed during the implementation session."""

import pytest

from app.modules.qa.eval.contracts import ExpectedPlan
from app.modules.qa.eval.scoring import score


def test_complex_result_uses_executed_sql_and_typed_values():
    sql = "SELECT region, SUM(amount) AS total FROM orders GROUP BY region ORDER BY total DESC"
    expectation = {"schemaVersion": 2, "metric": "sales", "timeRange": None, "filters": [],
                   "expectedSql": sql, "result": {"rows": [{"c0": "east", "c1": 12.5}],
                   "absoluteTolerance": 0.01}}
    snapshot = {"answer": {"card": "table", "table": {"columns": [],
                         "items": [{"c0": "east", "c1": 12.501}]}}}
    assert score(expectation, snapshot, sql).status == "pass"
    snapshot["answer"]["table"]["items"][0]["c1"] = "12.5"
    assert score(expectation, snapshot, sql).status == "fail"
    assert score(expectation, {}, sql).status == "unknown"


def test_result_multiset_preserves_duplicates_and_order_contract():
    sql = "SELECT amount FROM orders ORDER BY amount DESC"
    expectation = {"schemaVersion": 2, "metric": "sales", "timeRange": None, "filters": [],
                   "expectedSql": sql, "result": {"rows": [{"c0": 2}, {"c0": 1}], "mode": "set",
                   "order": [{"field": "c0", "direction": "desc"}]}}
    snap = {"answer": {"table": {"items": [{"c0": 1}, {"c0": 2}]}}}
    assert score(expectation, snap, sql).code == "SORT_MISMATCH"
    expectation["result"]["order"] = []
    assert score(expectation, snap, sql).status == "pass"
    snap["answer"]["table"]["items"] = [{"c0": 1}, {"c0": 1}]
    assert score(expectation, snap, sql).status == "fail"


def test_scenario_turns_keep_their_own_expectations():
    plan = ExpectedPlan.model_validate({"schemaVersion": 2,
        "allowClarify": {"term": "地区", "options": ["华东", "华南"]},
        "scenario": [{"question": "华东", "expectedPlan": {"schemaVersion": 2,
            "metric": "sales", "timeRange": None, "filters": [{"field": "region", "op": "=", "value": "east"}]}}]})
    payload = plan.model_dump(mode="json", by_alias=True)
    assert payload["scenario"][0]["expectedPlan"]["filters"][0]["value"] == "east"
    assert payload["allowClarify"]["options"] == ["华东", "华南"]


def test_overlapping_tolerances_use_one_to_one_matching():
    sql = "SELECT amount FROM orders"
    expectation = {"schemaVersion": 2, "metric": "sales", "timeRange": None, "filters": [],
                   "expectedSql": sql, "result": {"rows": [{"c0": 0.09}, {"c0": 0}],
                   "mode": "set", "absoluteTolerance": 0.06}}
    snapshot = {"answer": {"table": {"items": [{"c0": 0.05}, {"c0": 0.1}]}}}
    assert score(expectation, snapshot, sql).status == "pass"


def test_big_integer_results_keep_precision_with_zero_and_small_tolerances():
    sql = "SELECT amount FROM orders"
    expected = 9007199254740992
    expectation = {"schemaVersion": 2, "metric": "sales", "timeRange": None, "filters": [],
                   "expectedSql": sql, "result": {"rows": [{"c0": expected}]}}
    snapshot = {"answer": {"table": {"items": [{"c0": expected + 1}]}}}
    assert score(expectation, snapshot, sql).code == "RESULT_VALUE_MISMATCH"
    expectation["result"]["absoluteTolerance"] = 0.01
    assert score(expectation, snapshot, sql).code == "RESULT_VALUE_MISMATCH"
    expectation["result"]["absoluteTolerance"] = 1
    assert score(expectation, snapshot, sql).status == "pass"
    expectation["result"]["absoluteTolerance"] = 0
    expectation["result"]["rows"][0]["c0"] = float(expected)
    assert score(expectation, snapshot, sql).code == "RESULT_VALUE_MISMATCH"
    expectation["result"]["absoluteTolerance"] = 0.01
    assert score(expectation, snapshot, sql).code == "RESULT_VALUE_MISMATCH"


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("mode", ["ordered", "set"])
def test_nonfinite_result_values_fail_without_fraction_conversion(value, mode):
    sql = "SELECT amount FROM orders"
    expectation = {"schemaVersion": 2, "metric": "sales", "timeRange": None, "filters": [],
                   "expectedSql": sql, "result": {"rows": [{"c0": 1}], "mode": mode}}
    snapshot = {"answer": {"table": {"items": [{"c0": value}]}}}
    assert score(expectation, snapshot, sql).code == "RESULT_VALUE_MISMATCH"
    expectation["result"]["rows"][0]["c0"] = value
    snapshot["answer"]["table"]["items"][0]["c0"] = 1
    assert score(expectation, snapshot, sql).code == "INVALID_EXPECTATION"


@pytest.mark.parametrize("value", [False, True])
def test_boolean_results_remain_distinct_from_numeric_expectations(value):
    sql = "SELECT amount FROM orders"
    expectation = {"schemaVersion": 2, "metric": "sales", "timeRange": None, "filters": [],
                   "expectedSql": sql, "result": {"rows": [{"c0": int(value)}]}}
    snapshot = {"answer": {"table": {"items": [{"c0": value}]}}}
    assert score(expectation, snapshot, sql).code == "RESULT_VALUE_MISMATCH"


async def test_selected_queue_conditions_keep_the_original_job(monkeypatch):
    import json
    from types import SimpleNamespace
    from app.db import dialects
    from app.modules.qa.eval.queue import isolate_selected
    from app.modules.qa.models import RunStatus

    calls = []
    class Session:
        info = {"ontology_id": 10}
        async def scalar(self, statement, values=None):
            calls.append((str(statement), values))
            if len(calls) == 1:
                return SimpleNamespace(ontology_id=10, queue_job_id=42, status=RunStatus.queued)
            return 42 if len(calls) == 2 else None
    class Adapter:
        async def try_xact_lock(self, session, key):
            assert key == "qa.eval_run.10.ER-selected"
            return True
    monkeypatch.setattr(dialects, "get_adapter", lambda session: Adapter())
    assert await isolate_selected(Session(), "ER-selected", 42) == "qa-eval.selected.10.42"
    sql, values = calls[1]
    assert "status='todo'" in sql and "queueing_lock=:queue_lock" in sql
    assert "worker_id IS NULL" in sql and values["id"] == 42
    assert json.loads(values["args"]) == {"run_code": "ER-selected", "ontology_id": 10}


async def test_idle_check_uses_normal_run_submission_lock_before_reading_status(monkeypatch):
    from types import SimpleNamespace
    from app.db import dialects
    from app.modules.qa.eval import router

    locked = []

    async def lock(session, key):
        locked.append(key)

    async def active(statement):
        assert locked == ["qa.eval_run.code"]
        return None

    monkeypatch.setattr(dialects, "get_adapter", lambda session: SimpleNamespace(xact_lock=lock))
    await router.require_idle(SimpleNamespace(scalar=active))


@pytest.mark.parametrize("boundary", ["2026-11-10", "2026-11-10T00:00:00+08:00"])
@pytest.mark.parametrize("direct_source", [False, True])
@pytest.mark.parametrize("interfaces", [[], ["available interface"]])
@pytest.mark.parametrize("value", [9007199254740993, None])
async def test_exact_default_metric_keeps_fixed_execution_proof_and_scores_without_model(monkeypatch, boundary, direct_source, interfaces, value):
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from zoneinfo import ZoneInfo
    from app.modules.qa import chain, interface_intent, metric_defaults, query_context, semantic
    from app.modules.static import metric_trial

    default = SimpleNamespace(direct_source=direct_source, bare_metric=True, code="M-fixed", name="默认汇总", version="v3", days=7,
        lower="2026-11-03", upper=boundary, timezone="Asia/Shanghai", note="默认最近7天")
    manifest = {"metrics": [{"name": "fixed_api", "type": "program", "label": default.name,
        "config": {"meta": {"rengu": {"id": default.code, "version": default.version}}}}]}
    sources = [{"sourceType": "Elasticsearch", "readMode": "native"}]
    evaluated = {"id": default.code, "version": default.version, "rows": [{"value": str(value) if value is not None else None}],
                 "dataCutoff": "2026-11-09", "executionContractDigest": "fixed-contract", "dataSources": sources}
    execute = AsyncMock(return_value=evaluated)
    monkeypatch.setattr(chain, "refuse_precheck", lambda *args: None)
    monkeypatch.setattr(interface_intent, "context_lines", AsyncMock(return_value=interfaces))
    monkeypatch.setattr(metric_defaults, "resolve_default", AsyncMock(return_value=(default, None)))
    monkeypatch.setattr(semantic, "metric_layer", AsyncMock(return_value=manifest))
    monkeypatch.setattr(metric_trial, "evaluate_metric", execute)
    session = SimpleNamespace(info={"ontology_id": 17})
    kind, snapshot, count, _, sql = await chain.answer(session, None, None,
        SimpleNamespace(ontology_id=17), default.name)
    assert kind == "answer" and count == 1 and sql is None
    query = snapshot["answer"]["metricQuery"]
    assert query["versions"] == {"fixed_api": "v3"}
    assert query["time"] == {"start": default.lower, "end": boundary, "grain": "none"}
    assert snapshot["answer"]["table"]["items"] == [{"c0": value}]
    assert snapshot["answer"]["dataSources"] == sources
    assert snapshot["answer"]["basis"]["definitionVersions"][0]["version"] == "v3"
    if value is None:
        assert snapshot["answer"]["text"].startswith("本次指标结果为空")
        assert "没有查到" not in snapshot["answer"]["text"]
    proof = session.info["qa_metric_execution"]
    assert proof["body"] == query_context.metric_body({**query, "metrics": ["fixed_api"]})
    assert proof["manifestDigest"] == query_context.metric_manifest_digest(manifest)
    kwargs = execute.await_args.kwargs
    assert kwargs["metric_version"] == "v3" and kwargs["timezone"] == default.timezone
    assert kwargs["group_by"] == [] and kwargs["filters"] == {}
    assert kwargs["at"] == datetime(2026, 11, 10, tzinfo=ZoneInfo(default.timezone)) - timedelta(microseconds=1)
    expectation = {"schemaVersion": 2, "metric": default.code, "metricApi": "fixed_api",
        "timeRange": {"start": default.lower, "end": boundary}, "filters": [], "result": {"rows": [{"c0": value}]}}
    assert score(expectation, snapshot, sql).status == "pass"
    expectation["result"]["rows"][0]["c0"] = value + 1 if value is not None else 0
    assert score(expectation, snapshot, sql).code == "RESULT_VALUE_MISMATCH"
