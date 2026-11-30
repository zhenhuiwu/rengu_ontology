"""Comprehensive regression tests for:
1. Cross-Heterogeneous-Engine Federated Operators (PG / DM8 / Elasticsearch)
2. Complex Functions AST Sandbox, `algo` Optimization Library & `ont` SDK Composition
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import Column, Integer, MetaData, Numeric, String, Table, select

from app.core.errors import AppError
from app.modules.functions import runtime
from app.modules.ontology_algebra.ast import ObjectSetAggregate as AggregateSpec, ObjectSetEvaluateIn
from app.modules.ontology_algebra.federated import (
    engine_profile,
    evaluate_heterogeneous_interface,
    execute_es_grouped_aggregate,
    execute_federated_object_set,
    RelationPlan,
    same_sql_engine,
)


# ---------------------------------------------------------------------------
# 1. Complex Functions AST Sandbox & `algo` Optimization Library
# ---------------------------------------------------------------------------


def test_lambda_higher_order_and_helper_as_key():
    code = """
import functools

def score_of(item):
    return item["priority"] * 10 - item["days"]

def rank_orders(orders: list[dict]) -> dict:
    by_lambda = sorted(orders, key=lambda o: (-o["priority"], o["days"]))
    best = max(orders, key=score_of)
    worst = min(orders, key=lambda o: score_of(o))
    urgent = filter(lambda o: o["priority"] >= 2, orders)
    names = map(lambda o: o["id"], urgent)
    total_days = functools.reduce(lambda acc, o: acc + o["days"], orders, 0)
    copy_list = list(orders)
    copy_list.sort(key=lambda o: o["days"], reverse=True)
    return {
        "sortedIds": [o["id"] for o in by_lambda],
        "bestId": best["id"],
        "worstId": worst["id"],
        "urgentIds": names,
        "totalDays": total_days,
        "longestFirst": [o["id"] for o in copy_list],
    }
"""
    orders = [
        {"id": "O1", "priority": 1, "days": 5},
        {"id": "O2", "priority": 3, "days": 2},
        {"id": "O3", "priority": 3, "days": 1},
        {"id": "O4", "priority": 2, "days": 4},
    ]
    out = runtime.run(code, "rank_orders", {"orders": orders}, timeout_s=5)
    assert out["sortedIds"] == ["O3", "O2", "O4", "O1"]
    assert out["bestId"] == "O3"
    assert out["worstId"] == "O1"
    assert out["urgentIds"] == ["O2", "O3", "O4"]
    assert out["totalDays"] == 12
    assert out["longestFirst"][0] == "O1"


def test_sets_unpacking_collections_itertools_and_safe_try_except():
    code = """
import collections
import itertools
import decimal

def analyze_sets(a: list[str], b: list[str], raw_nums: list[str], base: dict) -> dict:
    sa = {x.upper() for x in a}
    sb = set([x.upper() for x in b])
    common = sorted(list(sa & sb))
    only_a = sorted(list(sa - sb))
    merged_list = [*common, *only_a]
    merged_dict = {**base, "count": len(merged_list)}
    parsed = []
    errors = 0
    for s in raw_nums:
        try:
            parsed.append(float(s))
        except ValueError:
            errors += 1
    cnt = collections.Counter(a + b)
    pairs = itertools.combinations(sorted(list(sa)), 2)
    return {
        "common": common,
        "onlyA": only_a,
        "mergedDict": merged_dict,
        "sumVal": decimal.round_half_up(decimal.decimal_sum(parsed), 2),
        "errors": errors,
        "counts": cnt,
        "pairCount": len(pairs),
    }
"""
    out = runtime.run(
        code,
        "analyze_sets",
        {"a": ["s1", "s2", "s3"], "b": ["s2", "s4"], "raw_nums": ["10.125", "bad", "20.225"], "base": {"tag": "ok"}},
        timeout_s=5,
    )
    assert out["common"] == ["S2"]
    assert out["onlyA"] == ["S1", "S3"]
    assert out["mergedDict"] == {"tag": "ok", "count": 3}
    assert out["sumVal"] == 30.35
    assert out["errors"] == 1
    assert out["counts"]["s2"] == 2
    assert out["pairCount"] == 3


def test_algo_scheduling_knapsack_graph_and_scoring():
    code = """
import algo

def optimize_ops(jobs: list[dict], items: list[dict]) -> dict:
    sched = algo.schedule_jobs(jobs, machines=["Line-A", "Line-B"], strategy="edd")
    knap = algo.knapsack_01(items, capacity=10)
    topo = algo.topological_sort(["A", "B", "C"], [["A", "B"], ["B", "C"]])
    path = algo.shortest_path(
        ["WH1", "HUB", "PLANT"],
        [["WH1", "HUB", 4], ["HUB", "PLANT", 3], ["WH1", "PLANT", 10]],
        "WH1",
        "PLANT",
    )
    score = algo.weighted_score({"quality": 90, "cost": 70}, {"quality": 0.6, "cost": 0.4}, normalize=True)
    reg = algo.linear_regression([1, 2, 3, 4], [10, 20, 30, 40])
    return {
        "makespan": sched["makespan"],
        "lateCount": sched["lateCount"],
        "knapIds": knap["selectedIds"],
        "knapValue": knap["totalValue"],
        "topoOrder": topo["order"],
        "shortest": path,
        "score": score,
        "nextForecast": reg["predictNext"],
    }
"""
    jobs = [
        {"id": "J1", "duration": 4, "due": 5},
        {"id": "J2", "duration": 3, "due": 6},
        {"id": "J3", "duration": 2, "due": 8, "depends_on": ["J1"]},
    ]
    items = [
        {"id": "I1", "weight": 6, "value": 30},
        {"id": "I2", "weight": 4, "value": 24},
        {"id": "I3", "weight": 5, "value": 25},
    ]
    out = runtime.run(code, "optimize_ops", {"jobs": jobs, "items": items}, timeout_s=5)
    assert out["makespan"] == 6.0
    assert out["lateCount"] == 0
    assert out["knapIds"] == ["I1", "I2"]
    assert out["knapValue"] == 54.0
    assert out["topoOrder"] == ["A", "B", "C"]
    assert out["shortest"] == {"found": True, "path": ["WH1", "HUB", "PLANT"], "distance": 7.0}
    assert out["score"] == 82.0
    assert out["nextForecast"] == 50.0


def test_sandbox_security_never_leaks_lambda_or_swallows_quota():
    # Cannot return a raw lambda to JSON boundary
    bad_return = """
def leak_fn() -> dict:
    f = lambda x: x + 1
    return {"fn": f}
"""
    with pytest.raises(AppError):
        runtime.run(bad_return, "leak_fn", {}, timeout_s=2)

    # try/except Exception MUST NOT swallow AppError (step budget limit)
    swallow_quota = """
def infinite_try() -> int:
    i = 0
    try:
        while True:
            i += 1
    except Exception:
        return -1
    return i
"""
    with pytest.raises(AppError) as exc_info:
        runtime.run(swallow_quota, "infinite_try", {}, timeout_s=2)
    assert exc_info.value.code == "FUNCTION_LIMIT"


# ---------------------------------------------------------------------------
# 2. Cross-Heterogeneous-Engine Federated Operators (PG / DM8 / Elasticsearch)
# ---------------------------------------------------------------------------


def _make_fake_bound(
    code: str,
    *,
    is_dm: bool = False,
    is_es: bool = False,
    url_str: str = "postgresql+asyncpg://ro:pw@pg/db",
    datasource: str = "DS-1",
    rows_handler=None,
):
    meta = MetaData()
    id_col_name = "_id" if is_es else "id"
    tbl = Table(
        f"t_{code}",
        meta,
        Column(id_col_name, String),
        Column("group_key", String),
        Column("parent_id", String),
        Column("amount", Numeric),
    )

    class _FakeResult:
        def __init__(self, data):
            self._data = data

        def mappings(self):
            return self

        def all(self):
            return self._data

        def scalar_one(self):
            return self._data

    class _FakeReader:
        async def execute(self, stmt):
            res = rows_handler(stmt)
            return _FakeResult(res)

    url_obj = SimpleNamespace(host="dm-host", port=5236, database="ERP") if is_dm else url_str
    src = SimpleNamespace(
        is_dm=is_dm,
        is_elasticsearch=is_es,
        url=url_obj,
        datasource=datasource,
        storage_kind="external",
        source_metadata={"objectType": code, "datasourceId": datasource, "sourceType": "Elasticsearch" if is_es else "达梦 DM8" if is_dm else "PostgreSQL"},
    )

    class _FakeBound:
        def __init__(self):
            self.code = code
            self.source = src
            self.cols = {
                "id": tbl.c[id_col_name],
                "group_key": tbl.c.group_key,
                "parent_id": tbl.c.parent_id,
                "amount": tbl.c.amount,
            }
            self.id_col = tbl.c[id_col_name]
            self.props = {
                "id": SimpleNamespace(api_name="id", display_name="编号", data_type="string"),
                "group_key": SimpleNamespace(api_name="group_key", display_name="分组", data_type="string"),
                "parent_id": SimpleNamespace(api_name="parent_id", display_name="上级编号", data_type="string"),
                "amount": SimpleNamespace(api_name="amount", display_name="金额", data_type="decimal"),
            }
            self.out = list(self.cols)

        def id_value(self, v):
            return str(v)

        async def stmt(self, _user):
            return select(
                self.id_col.label("__id"),
                self.cols["id"].label("id"),
                self.cols["group_key"].label("group_key"),
                self.cols["parent_id"].label("parent_id"),
                self.cols["amount"].label("amount"),
            ).select_from(tbl)

        @asynccontextmanager
        async def read(self, _session):
            yield _FakeReader()

    return _FakeBound()


def test_engine_profiles_and_same_dm8_pushdown():
    pg = _make_fake_bound("pg_a", url_str="postgresql+asyncpg://ro:pw@pg1/db")
    dm_a = _make_fake_bound("dm_a", is_dm=True, datasource="DS-DM1")
    dm_b = _make_fake_bound("dm_b", is_dm=True, datasource="DS-DM1")
    dm_other = _make_fake_bound("dm_c", is_dm=True, datasource="DS-DM2")
    es_a = _make_fake_bound("es_a", is_es=True, datasource="DS-ES1")

    assert engine_profile(dm_a).kind == "dm8"
    assert engine_profile(es_a).kind == "elasticsearch"
    assert engine_profile(es_a).supports_agg_subquery_count is False

    # Same DM8 instance supports native SQL pushdown; cross-instance & cross-engine do not
    assert same_sql_engine(dm_a, dm_b) is True
    assert same_sql_engine(dm_a, dm_other) is False
    assert same_sql_engine(pg, dm_a) is False
    assert same_sql_engine(dm_a, es_a) is False
    assert same_sql_engine(es_a, es_a) is False


@pytest.mark.asyncio
async def test_es_native_grouped_read_does_not_need_sql_subquery():
    def handler(statement):
        sql = str(statement).upper()
        assert "DISTINCT" not in sql and "GROUP BY" in sql
        return [{"group_key": "G1", "amt_sum": Decimal("120.5")},
                {"group_key": "G2", "amt_sum": Decimal("40")}]

    bound = _make_fake_bound("logs", is_es=True, rows_handler=handler)
    rows, total = await execute_es_grouped_aggregate(
        SimpleNamespace(info={}), bound, (await bound.stmt(None)).group_by(bound.cols["group_key"]),
        ["group_key"], [AggregateSpec(field="amount", op="sum", name="amt_sum")],
        sort="-amt_sum", page=1, size=10,
    )
    assert total == 2 and rows[0]["group_key"] == "G1"


@pytest.fixture
def allowed_federation(monkeypatch):
    from app.modules.governance import policy

    async def enforce(_session, _user, resources, *_args, **_kwargs):
        return {resource: {"mask": "none"} for resource in resources}

    monkeypatch.setattr(policy, "enforce", enforce)


@pytest.mark.asyncio
async def test_duckdb_semijoin_keeps_keys_after_former_row_cap(allowed_federation):
    def batches(statement):
        offset = statement._offset_clause.value
        size = statement._limit_clause.value
        return [{"id": str(index)} for index in range(offset, min(offset + size, 25001))]

    source = _make_fake_bound("source", rows_handler=batches)
    target = _make_fake_bound("target", is_dm=True, rows_handler=lambda _statement: [
        {"id": "match", "parent_id": "25000", "amount": Decimal("10.10")},
        {"id": "outside", "parent_id": "30000", "amount": Decimal("21")},
    ])
    seed = SimpleNamespace(bound=source, stmt=await source.stmt(None), primary_key="id", federated=None)
    compiled = SimpleNamespace(bound=target, stmt=await target.stmt(None), primary_key="id",
                               federated=RelationPlan(seed, "id", "parent_id"))
    body = ObjectSetEvaluateIn(expression={"kind": "base", "objectType": "target"}, fields=["amount"])
    rows, total, stats = await execute_federated_object_set(
        SimpleNamespace(info={}), None, compiled, body, ["id", "amount"],
    )
    assert total == 1 and rows == [{"id": "match", "amount": "10.1"}]
    assert stats["chunkBatches"] > 1


@pytest.mark.asyncio
async def test_heterogeneous_interface_exact_weights_and_distinct(allowed_federation):
    raw = [
        [{"__id": "1", "group_key": "G1", "amount": Decimal("100")},
         {"__id": "2", "group_key": "G1", "amount": Decimal("200")}],
        [{"__id": "3", "group_key": "G1", "amount": Decimal("300")},
         {"__id": "4", "group_key": "G2", "amount": Decimal("50")}],
        [{"__id": "5", "group_key": "G2", "amount": Decimal("150")},
         {"__id": "6", "group_key": "G2", "amount": Decimal("50")}],
    ]
    members = [
        (code, code, {"group_key": "group_key", "amount": "amount"},
         _make_fake_bound(code, is_dm=code == "dm", is_es=code == "es", rows_handler=lambda _, r=rows: r))
        for code, rows in zip(("pg", "dm", "es"), raw, strict=True)
    ]
    result = await evaluate_heterogeneous_interface(
        SimpleNamespace(info={}), None, iface_id="ledger", iface_name="台账",
        fields_meta={"group_key": {"name": "分组", "type": "string"},
                     "amount": {"name": "金额", "type": "decimal"}},
        members=members, selected_props=["group_key", "amount"], group_by=["group_key"],
        aggregates=[AggregateSpec(op="count", name="n"), AggregateSpec(field="amount", op="avg", name="mean"),
                    AggregateSpec(field="amount", op="countDistinct", name="distinct_amounts")],
        sort="group_key", page=1, size=10, kw="", extra_filters={}, as_of=None,
        started=0.0, agg_title_fn=lambda op, field, name: name,
    )
    assert result["federatedPlan"]["executionEngine"] == "duckdb"
    assert result["totalExact"]
    groups = {row["group_key"]: row for row in result["rows"]}
    assert groups["G1"]["n"] == 3 and Decimal(groups["G1"]["mean"]) == Decimal("200")
    assert groups["G2"]["distinct_amounts"] == 2 and round(Decimal(groups["G2"]["mean"]), 20) == round(Decimal(250) / 3, 20)


@pytest.mark.asyncio
async def test_interface_detail_ties_and_filtered_source_completeness(allowed_federation):
    members = []
    for code in ("z", "a", "excluded_mirror"):
        bound = _make_fake_bound(code, rows_handler=lambda _, code=code: [{"__id": "1", "group_key": code}])
        if code == "excluded_mirror":
            bound.source.storage_kind = "mirror"
        members.append((code, "同名对象", {"group_key": "group_key"}, bound))

    result = await evaluate_heterogeneous_interface(
        SimpleNamespace(info={}), None, iface_id="ledger", iface_name="台账",
        fields_meta={"group_key": {"name": "分组", "type": "string"}}, members=members,
        selected_props=["group_key"], group_by=[], aggregates=[], sort=None, page=1, size=1,
        kw="", extra_filters={"objectType": ["z", "a"]}, as_of=None, started=0.0,
        agg_title_fn=lambda _, __, name: name,
    )
    assert result["rows"][0]["group_key"] == "a"
    assert result["total"] == 2 and result["sourceComplete"]


@pytest.mark.asyncio
async def test_ontology_sdk_call_function_published_status_and_cycle_guard(monkeypatch):
    from app.modules.functions import executor, ontology_sdk

    fake_fn = SimpleNamespace(id=101, code="FN-002", name="schedule_fn", title="排产函数", status="published")
    fake_ver = SimpleNamespace(ver="v1.0", snapshot={"runtimeMode": "local", "code": "def schedule_fn(x: int) -> int:\n    return x * 2", "timeoutS": 10})
    captured: dict = {}

    class _FakeSession:
        def __init__(self):
            self.info = {
                "ontology_id": 33,
                "function_origin": {"kind": "test", "phase": "test"},
                "last_function_invocation": "INV-OUTER",
            }

        async def scalars(self, stmt):
            sql_text = str(stmt.compile(compile_kwargs={"literal_binds": True}))
            assert "'published'" in sql_text
            return [fake_fn]

        async def scalar(self, stmt):
            return fake_ver

    async def fake_invoke(snapshot, inputs, **kwargs):
        captured["kwargs"] = kwargs
        captured["inputs"] = inputs
        kwargs["session"].info["last_function_invocation"] = "INV-INNER"
        return {"doubled": inputs["x"] * 2}

    monkeypatch.setattr("app.common.auth.check_func", lambda *_a, **_k: None)
    monkeypatch.setattr(executor, "invoke_snapshot", fake_invoke)

    session = _FakeSession()
    user = SimpleNamespace(id="admin", roles=["admin"], func={"object-search": "view", "functions": "view"})
    sdk = ontology_sdk.OntologySdk(session, user, call_stack=("FN-003",))

    out = await sdk.call_function("FN-002", {"x": 21})
    assert out == {"doubled": 42}
    assert captured["kwargs"]["call_stack"] == ("FN-003", "FN-002")
    assert isinstance(captured["kwargs"]["origin"], dict)
    assert captured["kwargs"]["origin"]["parentInvocationId"] == "INV-OUTER"
    assert session.info["last_function_invocation"] == "INV-OUTER"

    # Cycle detection
    cyclic_sdk = ontology_sdk.OntologySdk(session, user, call_stack=("FN-003", "FN-002"))
    with pytest.raises(AppError) as exc:
        await cyclic_sdk.call_function("FN-002", {"x": 1})
    assert exc.value.code == "FUNCTION_CYCLE_DETECTED"


@pytest.mark.asyncio
async def test_ontology_sdk_evaluate_condition_uses_published_version(monkeypatch):
    from app.modules.functions import ontology_sdk

    fake_cond = SimpleNamespace(code="COND-01", name="逾期风险", published_version=3)
    captured: dict = {}

    class _FakeSession:
        def __init__(self):
            self.info = {"ontology_id": 33}

        async def scalar(self, stmt):
            sql_text = str(stmt.compile(compile_kwargs={"literal_binds": True}))
            assert "published_version" in sql_text
            return fake_cond

    async def fake_eval(session, user, code, rev, oid_val, *, retain=True):
        captured.update({"code": code, "rev": rev, "oid": oid_val, "retain": retain})
        return {"condition": code, "conditionName": "逾期风险", "version": rev, "truth": "true", "reasons": ["ok"]}

    monkeypatch.setattr("app.modules.semantics.service.evaluate", fake_eval)

    sdk = ontology_sdk.OntologySdk(
        _FakeSession(),
        SimpleNamespace(id="admin", func={"object-search": "view"}),
    )
    res = await sdk.evaluate_condition("COND-01", "PO-1001")
    assert res["passed"] is True
    assert res["version"] == 3
    assert captured == {"code": "COND-01", "rev": 3, "oid": "PO-1001", "retain": False}


def test_build_assistant_contract_normalization_and_create_only_detection():
    from app.modules.auto_ontology.assistant_contracts import clean_draft
    from app.modules.integration.action_edits import is_create_only_action

    obj = clean_draft("object", {
        "name": "合同台账",
        "api": "contract",
        "pk": "contract_id",
        "properties": [
            {"name": "合同编号", "api": "contract_id", "type": "str", "pk": True, "required": True, "desc": None},
            {"name": "金额", "api": "amount", "type": "number", "required": False},
        ],
    })
    assert obj["properties"][0]["type"] == "string"
    assert "required" not in obj["properties"][0]
    assert obj["properties"][1]["type"] == "decimal"

    rel = clean_draft("relation", {"name": "合同订单", "api": "c_o", "from": "contract", "to": "order", "card": "1:N"})
    assert rel["card"] == "1 : N"

    fn = clean_draft("function", {
        "name": "score_contract",
        "title": "合同评分",
        "code": "from typing import Any\ndef score_contract(amount: float) -> dict:\n    return {'score': amount}\n",
        "inputs": [{"name": "amount", "type": "float", "desc": "合同金额"}],
        "output": "评分结果",
    })
    assert "import" not in fn["code"]
    assert fn["inputDescriptions"] == [{"name": "amount", "desc": "合同金额"}]
    assert fn["outputDescription"] == "评分结果"

    fn_swapped = clean_draft("function", {
        "name": "评估断链风险",
        "title": "eval_cold_risk",
        "code": "def eval_cold_risk(temp: float) -> dict:\n    return {'high': temp > 8}\n",
    })
    assert fn_swapped["name"] == "eval_cold_risk"
    assert fn_swapped["title"] == "评估断链风险"

    fn_missing_title = clean_draft("function", {
        "name": "计算回款比例",
        "code": "def calc_payment_ratio(paid: float, total: float) -> dict:\n    return {'ratio': paid / total}\n",
    })
    assert fn_missing_title["name"] == "calc_payment_ratio"
    assert fn_missing_title["title"] == "计算回款比例"

    act = clean_draft("action", {
        "name": "新建合同",
        "api": "create_contract",
        "targetKind": "create",
        "params": [
            {"name": "合同编号", "api": "contract_id", "type": "string", "required": True, "desc": "多余说明"},
            {"name": "金额", "api": "amount", "type": "number", "required": True},
        ],
        "edits": [
            {"op": "create", "obj": "contract", "api": "contract_id", "value": "${params.contract_id}"},
            {"op": "create", "obj": "contract", "api": "amount", "value": "${params.amount}"},
        ],
    })
    assert act["targetKind"] == "contract"
    assert act["params"][0] == {"name": "合同编号", "api": "contract_id", "type": "字符串", "required": True}
    assert act["params"][1]["type"] == "数值"
    assert len(act["edits"]) == 1
    assert act["edits"][0]["op"] == "新建"
    assert act["edits"][0]["obj"] == "contract"
    assert is_create_only_action({"writeback": {"edits": act["edits"]}}) is True

    # Modify action with LLM-invented `match` key inside JSON-string field & dict field
    mod_act = clean_draft("action", {
        "name": "更新合同状态",
        "api": "update_contract_status",
        "targetKind": "contract",
        "params": [{"name": "履约状态", "api": "contract_status", "type": "string", "required": True}],
        "edits": [
            {
                "op": "update",
                "obj": "contract",
                "field": '{"match":{"contract_id":{"param":"contract_id"}},"values":{"contract_status":"${params.contract_status}"}}',
            }
        ],
    })
    import json
    parsed_mod = json.loads(mod_act["edits"][0]["field"])
    assert set(parsed_mod) == {"values"}
    assert parsed_mod["values"] == {"contract_status": {"param": "contract_status"}}

    # Metric formula & defaultFilter normalization (SQL SELECT/WHERE, FILTER(WHERE ...), Chinese operators & bare values)
    m1 = clean_draft("metric", {
        "name": "未处理冷链告警数",
        "api": "open_cold_alerts",
        "formula": "SELECT COUNT(*) FROM cold_alert WHERE handle_status 不等于 已关闭",
    })
    assert m1["formula"] == "COUNT(cold_alert)"
    assert m1["defaultFilter"] == "cold_alert.handle_status <> '已关闭'"

    m2 = clean_draft("metric", {
        "name": "履约中合同数",
        "api": "active_contract_count",
        "formula": "COUNT(contract.contract_id) FILTER (WHERE contract_status = “履约中”)",
    })
    assert m2["formula"] == "COUNT(contract.contract_id)"
    assert m2["defaultFilter"] == "contract.contract_status = '履约中'"


def test_discovery_answer_compound_query_resilience_helpers():
    from app.modules.qa.discovery_answer import (
        ToolItem,
        _format_tool_error,
        _normalize_metric_call_args,
        continued_arguments,
    )
    from app.modules.qa.goal_reads import split_filters
    from app.modules.qa.goal_tools import MetricCall

    # 1. Omitted context defaults to mode="new"
    item = ToolItem(name="query_objects", arguments={"objectType": "cold_alert"}, context=None)
    assert continued_arguments(item, []) == {"objectType": "cold_alert"}

    # 2. Scalar & op-alias filters normalize cleanly without 422
    ordinary, conditions = split_filters({
        "handle_status": "待处理",
        "temp": {"op": ">=", "value": 8.0},
        "tags": ["紧急"],
        "notes": None,
    })
    assert ordinary == {"tags": ["紧急"]}
    by_prop = {c.property_id: c for c in conditions}
    assert by_prop["handle_status"].op == "eq" and by_prop["handle_status"].value == "待处理"
    assert by_prop["temp"].op == "gte" and by_prop["temp"].value == 8.0
    assert by_prop["notes"].op == "isNull"

    # 3. Legacy/empty metric input keys normalize cleanly for MetricCall validation
    norm_metric = _normalize_metric_call_args({
        "id": "open_alerts",
        "version": "v1",
        "input": {"dimensions": [], "filters": [], "time": {"grain": "none"}, "snapshot": True},
    })
    parsed_mc = MetricCall.model_validate(norm_metric)
    assert parsed_mc.id == "open_alerts"
    assert parsed_mc.input.snapshot is True

    # 4. Field-level details preserved in formatted AppError
    err = AppError(
        "筛选值格式不对",
        code="VALIDATION_FAILED",
        status_code=422,
        details={"fields": [{"field": "filters.handle_status", "message": "枚举类筛选应为取值数组"}]},
    )
    formatted = _format_tool_error(err)
    assert "filters.handle_status" in formatted
    assert "枚举类筛选应为取值数组" in formatted
