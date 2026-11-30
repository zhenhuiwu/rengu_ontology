"""Comprehensive automated maturity test suite covering Waves 1-5 + BE-1/BE-2.

Covers:
- Wave 1/2: StreamThoughtSplitter, AgentTraceBuilder, secret redaction, Chinese tool input translation, correction prompt block
- Wave 3: Unified Model Hub CRUD/routes/fallback/1-click function generation, rest_mapped/kserve_v2/openai_chat adapters,
  SSRF & external-cloud PII redaction, AIP Logic Flow multi-step chaining, Function Evals scoring & multi-model A/B runs
- Wave 4: 4-Protocol Connectors (http_rest, mcp_client, message_queue, knowledge_graph + read-only guard),
  Action Pre-Fetch config & execution, Automation fetch->branch->emit chaining & dry-run safety,
  Apache IoTDB Tree/Table SQL builder + injection guard + datasource API, Dynamic Pointer double-allowlist/fanout/degradation
- Wave 5: Metric Systems (MetricContainer, MetricRelation, MetricContainerLink CRUD, formula relation extraction,
  tree/network/container_map evaluation with bridge aggregation & denied permission intersection, structural recommendation)
- BE-1/BE-2: Capabilities L1 catalog cache + invalidation + role isolation + Wave 3/4/5 exports; ActionRunRepo aux sessionmaker
"""

from __future__ import annotations

import contextlib
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.auth import CurrentUser
from app.core import clock
from app.core.errors import AppError
from app.modules.action.models import ActionType, TypeStatus
from app.modules.admin.models import SysUser
from app.modules.automation import runner as auto_runner
from app.modules.automation.plan import Plan
from app.modules.data.dynamic_pointer import (
    expand_and_validate_pointer,
    reverse_pointer_value,
)
from app.modules.data.iotdb_source import build_iotdb_sql, execute_iotdb_rest_sql, normalize_iotdb_response
from app.modules.data.models import Datasource, DsStatus, DsSyncMode, DsType
from app.modules.dynamic.models import ActionRunDailyCounter
from app.modules.dynamic.repo import ActionRunRepo
from app.modules.functions.evals import _evaluate_output
from app.modules.functions.logic_flow import execute_logic_flow
from app.modules.functions.models import FnParam, FnVersion, Function
from app.modules.integration.models import ExtSystem, ExtSystemStatus
from app.modules.integration.protocol_transports import (
    _FETCH_CACHE,
    ExtFetchAudit,
    ExtOperation,
    normalize_kg_result,
    validate_kg_readonly_query,
)
from app.modules.models.adapters import (
    _kserve_decode_outputs,
    _kserve_encode_inputs,
    extract_json_path,
    invoke_model_endpoint,
    pin_model_url,
    redact_sensitive_payload,
    render_template,
)
from app.modules.models.router import invoke_registered_model
from app.modules.qa.trace_formatter import (
    AgentTraceBuilder,
    StreamThoughtSplitter,
    build_correction_prompt_block,
    redact_trace_text,
    translate_tool_inputs,
)
from app.modules.static import capabilities as cap_mod
from app.modules.static.catalog_cache import invalidate_ontology_catalog
from app.modules.static.metric_systems import MetricContainer, MetricContainerItem
from app.modules.static.models import (
    Cardinality,
    ConflictStrategy,
    DefStatus,
    Lifecycle,
    LinkType,
    Metric,
    MetricStatus,
    ObjectStatus,
    ObjectType,
    Property,
)
from app.modules.static.schemas import LinkTypeCreate, LinkTypeOut, PropertyCreate, PropertyOut
from app.seeds.loader import run_seeds
from tests.function_access_support import grant_fixture_roles

ONT_API = "/api/ontology/v1"
DATA_API = "/api/data/v1"
QA_API = "/api/qa/v1"


def _admin_user() -> CurrentUser:
    return CurrentUser(
        id="U010001",
        name="管理员",
        roles=("admin",),
        is_ontology_admin=True,
        ontology_id=1,
        ontology_role="owner",
        func={
            "object-types": "manage",
            "link-types": "manage",
            "metrics": "manage",
            "functions": "manage",
            "action-types": "manage",
            "action-center": "manage",
            "event-types": "manage",
            "rules": "manage",
            "connections": "manage",
            "external-systems": "manage",
            "settings": "manage",
        },
    )


def _viewer_no_metrics() -> CurrentUser:
    return CurrentUser(
        id="U010099",
        name="受限访客",
        roles=("limited",),
        is_ontology_admin=False,
        ontology_id=1,
        ontology_role="viewer",
        func={"object-types": "view"},
    )


async def _setup_workspace(users: AsyncSession) -> AsyncSession:
    await grant_fixture_roles(users)
    await run_seeds(users, ["versioning"])
    await users.flush()
    return users


# ============================================================================
# Wave 1/2: StreamThoughtSplitter, AgentTraceBuilder & Trace Redaction
# ============================================================================


def test_stream_thought_splitter_arbitrary_boundaries_and_redaction():
    # 1) Arbitrary 2-char chunk boundaries including mid-tag splits (`<thi` + `nk>`, `</th` + `ink>`)
    splitter = StreamThoughtSplitter()
    raw = "前缀<think>分析过程第一段</think>中间正文<think>二次思考未闭合"
    chunks = [raw[i : i + 2] for i in range(0, len(raw), 2)]
    reasoning_parts: list[str] = []
    content_parts: list[str] = []
    for ch in chunks:
        r, c = splitter.feed(content_delta=ch)
        if r:
            reasoning_parts.append(r)
        if c:
            content_parts.append(c)
    fr, fc = splitter.flush()
    if fr:
        reasoning_parts.append(fr)
    if fc:
        content_parts.append(fc)

    assert "".join(content_parts) == "前缀中间正文"
    assert "<think>" not in "".join(content_parts) and "</think>" not in "".join(content_parts)
    assert "".join(reasoning_parts) == "分析过程第一段二次思考未闭合"

    # 2) Secret redaction on reasoning chunks & reasoning_delta
    s2 = StreamThoughtSplitter()
    r1, c1 = s2.feed(
        content_delta="<think>携带 sk-live-secret9876543210 和 password=MySuperSecret99 与 rg_live_tok_abcdef12345</think>安全正文",
        reasoning_delta="额外思考 Bearer eyJhbGciOiJIUzI1NiJ9.abcdef ",
    )
    fr2, fc2 = s2.flush()
    full_r = r1 + fr2
    full_c = c1 + fc2
    assert full_c == "安全正文"
    assert "[已脱敏凭据]" in full_r
    for leaked in ("sk-live-secret9876543210", "MySuperSecret99", "rg_live_tok_abcdef12345", "eyJhbGciOiJIUzI1NiJ9"):
        assert leaked not in full_r
        assert leaked not in full_c


@pytest.mark.asyncio
async def test_trace_keeps_lookup_time_separate_from_model_time(monkeypatch):
    from types import SimpleNamespace
    from app.modules.qa import trace_formatter

    stamp = 0
    monkeypatch.setattr(trace_formatter, "time", SimpleNamespace(monotonic=lambda: stamp))
    trace = AgentTraceBuilder(channel="qa", started_mono=stamp)
    lookup = trace.start_step(kind="tool_call", title="查询对象")
    stamp = 2
    trace.finish_step(lookup["id"])
    assert "modelDurationMs" not in trace.build()

    async def generate():
        nonlocal stamp
        stamp += 3
        return "done"

    thinking = trace.start_step(kind="thinking", title="生成回答", model_call=True)
    assert await trace.measure_model(thinking, generate()) == "done"
    stamp += 1  # Local processing after the full model response.
    trace.finish_step(thinking["id"])
    result = trace.build()
    assert result["totalDurationMs"] == 6000
    assert result["modelDurationMs"] == 3000
    assert thinking["modelDurationMs"] == 3000
    assert thinking["durationMs"] == 4000


def test_agent_trace_builder_translation_and_correction_block():
    builder = AgentTraceBuilder(channel="qa")
    s1 = builder.start_step(kind="thinking", title="理解业务问题", reasoning="检查 token=abc123456789 范围")
    builder.finish_step(s1["id"], status="ok", summary="已确定目标对象")
    s2 = builder.start_step(
        kind="tool_call",
        title=builder.tool_display_name("query_objects"),
        tool={"name": "query_objects"},
    )
    builder.finish_step(
        s2["id"],
        status="ok",
        summary="命中 12 条对象记录",
        observation={
            "rowCount": 12,
            "matchedItems": ["OBJ-1", "secret=topsecret999"],
            "warnings": ["部分字段已脱敏"],
        },
    )
    builder.add_completed_step(
        kind="reflection",
        title="自动修正筛选口径",
        status="repaired",
        summary="已修正时间窗",
        duration_ms=45,
    )
    trace = builder.build(status="completed")
    assert trace["schemaVersion"] == 1
    assert trace["channel"] == "qa"
    assert "3 步" in trace["summary"]
    assert "查证 1 项" in trace["summary"]
    assert "自动修正 1 次" in trace["summary"]
    assert "abc123456789" not in str(trace)
    assert "topsecret999" not in str(trace)

    translated = translate_tool_inputs(
        "query_objects",
        {
            "objectType": "asset",
            "filters": {"region": "华东", "status": "异常"},
            "groupBy": ["region"],
            "direction": "forward",
            "kw": "api_key=sk-should-hide-1234567890",
        },
        object_names={"asset": "核心资产"},
        prop_names={"asset": {"region": "所属区域", "status": "运行状态"}},
    )
    by_label = {item["label"]: item["value"] for item in translated}
    assert by_label["对象类型"] == "核心资产"
    assert "所属区域=华东" in by_label["筛选条件"] and "运行状态=异常" in by_label["筛选条件"]
    assert by_label["分组维度"] == "所属区域"
    assert by_label["方向"] == "正向"
    assert "sk-should-hide" not in by_label["关键词"]

    metric_tr = translate_tool_inputs("query_metric", {"id": "M-01"}, metric_names={"M-01": "综合良率"})
    assert metric_tr == [{"label": "目标编号", "value": "综合良率"}]

    block = build_correction_prompt_block(
        {
            "stepId": "step-2",
            "stepTitle": "查询对象记录",
            "stepSummary": "原范围过滤了华北",
            "originalInputs": "region=华北 api_key=sk-1234567890abcdef",
        }
    )
    assert "step-2" in block and "原范围过滤了华北" in block
    assert "sk-1234567890abcdef" not in block
    assert build_correction_prompt_block(None) == ""
    assert redact_trace_text("fernet$AAAAAAAAAAAAAAAAAAAA") == "[已脱敏凭据]"


# ============================================================================
# Wave 3: Model Hub & Heterogeneous Adapters
# ============================================================================


@pytest.mark.asyncio
async def test_model_adapters_rest_mapped_kserve_ssrf_and_pii_redaction(monkeypatch):
    # JSONPath & native-type template rendering
    sample = {"meta": {"ver": 2}, "items": [{"score": 0.91}, {"score": 0.42}]}
    assert extract_json_path(sample, "$.items[0].score") == 0.91
    assert extract_json_path(sample, "$.items[*].score") == [0.91, 0.42]
    rendered = render_template(
        {"val": "{{input.amount}}", "label": "order-{{input.code}}", "model": "{{model}}"},
        {"input": {"amount": 88.5, "code": "ORD-1"}, "model": "xgb-v1"},
    )
    assert rendered == {"val": 88.5, "label": "order-ORD-1", "model": "xgb-v1"}

    # KServe v2 encode & decode
    encoded = _kserve_encode_inputs({"temp": 72.5, "count": 3, "active": True, "tags": ["a", "b"]})
    by_name = {t["name"]: t for t in encoded["inputs"]}
    assert by_name["temp"]["datatype"] == "FP32" and by_name["temp"]["shape"] == [1]
    assert by_name["count"]["datatype"] == "INT64"
    assert by_name["active"]["datatype"] == "BOOL"
    assert by_name["tags"]["datatype"] == "BYTES" and by_name["tags"]["shape"] == [2]
    decoded = _kserve_decode_outputs(
        {"outputs": [{"name": "prob", "data": [0.87]}, {"name": "vec", "data": [0.1, 0.9]}]}
    )
    assert decoded == {"prob": 0.87, "vec": [0.1, 0.9]}

    # PII redaction
    cleaned, redacted = redact_sensitive_payload(
        {"customer": "张三", "phone": "13800138000", "email": "a@b.com", "custom_secret": "xyz"},
        sensitive_fields={"custom_secret"},
    )
    assert cleaned["phone"] == "[已脱敏]" and cleaned["email"] == "[已脱敏]" and cleaned["custom_secret"] == "[已脱敏]"
    assert cleaned["customer"] == "张三"
    assert set(redacted) == {"phone", "email", "custom_secret"}

    # SSRF metadata & scheme rejection
    for bad_url in (
        "http://169.254.169.254/latest/meta-data/",
        "http://100.100.100.200/latest/meta-data/",
        "ftp://ml.internal/infer",
    ):
        with pytest.raises(AppError) as exc:
            await pin_model_url(bad_url)
        assert exc.value.status_code == 422

    # CIDR allowlist rejection
    with pytest.raises(AppError) as exc:
        await pin_model_url("http://127.0.0.1:8080/predict", allowlist_cidrs=["10.0.0.0/8"])
    assert exc.value.code == "MODEL_NETWORK_DENIED"

    # Mock outbound HTTP to verify rest_mapped + external_cloud redaction + kserve_v2 + openai_chat think stripping
    captured: list[dict] = []

    async def fake_post(url, body, **kwargs):
        captured.append({"url": url, "body": body})
        if url.endswith("/infer"):
            return 200, {"outputs": [{"name": "risk_score", "data": [0.76]}]}, 18
        if url.endswith("/chat/completions"):
            return 200, {
                "choices": [{"message": {"content": "<think>内部推演</think>结论正常", "reasoning_content": "逐步推理"}}],
                "usage": {"total_tokens": 42},
            }, 25
        return 200, {"result": {"risk": 0.83, "tags": ["high", "urgent"]}}, 12

    monkeypatch.setattr("app.modules.models.adapters._post_json_bounded", fake_post)

    rest_res = await invoke_model_endpoint(
        {
            "modelKey": "ext_scorer",
            "adapterType": "rest_mapped",
            "baseUrl": "https://ml.example.com",
            "modelName": "scorer-v1",
            "dataBoundary": "external_cloud",
            "adapterConfig": {
                "path": "/score",
                "requestMapping": {"features": "{{input}}", "model": "{{model}}"},
                "responseExtract": {"risk": "$.result.risk", "firstTag": "$.result.tags[0]"},
            },
        },
        {"amount": 500, "phone": "13900001111"},
    )
    assert rest_res["output"] == {"risk": 0.83, "firstTag": "high"}
    assert "phone" in rest_res["redactedFields"]
    assert captured[0]["body"]["features"]["phone"] == "[已脱敏]"

    ks_res = await invoke_model_endpoint(
        {"modelKey": "triton_m", "adapterType": "kserve_v2", "baseUrl": "http://triton:8000", "modelName": "fraud"},
        {"x": 1.5},
    )
    assert ks_res["output"] == {"risk_score": 0.76}

    llm_res = await invoke_model_endpoint(
        {"modelKey": "llm_m", "adapterType": "openai_chat", "baseUrl": "http://vllm:8000/v1", "modelName": "qwen"},
        {"prompt": "hi"},
    )
    assert llm_res["output"] == "结论正常" and llm_res["reasoning"] == "逐步推理"


@pytest.mark.asyncio
async def test_model_hub_crud_routes_fallback_and_generate_function(client, users, monkeypatch):
    await _setup_workspace(users)

    # Create primary & fallback models
    r1 = await client.post(
        f"{ONT_API}/models",
        json={
            "modelKey": "risk_primary",
            "name": "主风控评分模型",
            "scope": "ontology",
            "modelKind": "ml_sync",
            "adapterType": "rest_mapped",
            "provider": "fastapi",
            "baseUrl": "http://127.0.0.1:9001",
            "modelName": "risk-v1",
            "authType": "bearer",
            "authSecret": "super-secret-api-token",
            "adapterConfig": {
                "path": "/predict",
                "responseExtract": {"score": "$.score"},
            },
            "fallbackModelKey": "risk_backup",
        },
    )
    assert r1.status_code == 201, r1.text
    m1 = r1.json()
    assert m1["modelKey"] == "risk_primary" and m1["hasSecret"] is True
    assert "super-secret-api-token" not in r1.text

    r2 = await client.post(
        f"{ONT_API}/models",
        json={
            "modelKey": "risk_backup",
            "name": "备风控评分模型",
            "scope": "ontology",
            "modelKind": "ml_sync",
            "adapterType": "rest_mapped",
            "baseUrl": "http://127.0.0.1:9002",
            "modelName": "risk-v1-bak",
        },
    )
    assert r2.status_code == 201, r2.text

    # List & filter
    listed = (await client.get(f"{ONT_API}/models", params={"kind": "ml_sync", "kw": "risk"})).json()
    assert {item["modelKey"] for item in listed["items"]} >= {"risk_primary", "risk_backup"}

    # Update
    upd = await client.put(
        f"{ONT_API}/models/risk_primary",
        json={
            "modelKey": "risk_primary",
            "name": "主风控评分模型V2",
            "scope": "ontology",
            "modelKind": "ml_sync",
            "adapterType": "rest_mapped",
            "baseUrl": "http://127.0.0.1:9001",
            "modelName": "risk-v2",
            "fallbackModelKey": "risk_backup",
        },
    )
    assert upd.status_code == 200 and upd.json()["lockVersion"] == 2

    # Save route & verify route resolution + automatic fallback chain on 502
    from app.modules.models.router import ModelRouteIn, save_route

    saved_rt = await save_route(
        ModelRouteIn(slot="fast", primary_model_key="risk_primary", fallback_model_keys=["risk_backup"]),
        users,
        _admin_user(),
    )
    assert saved_rt["slot"] == "fast" and saved_rt["primaryModelKey"] == "risk_primary"
    routes_out = (await client.get(f"{ONT_API}/models/routes")).json()
    assert any(rt["slot"] == "fast" and rt["primaryModelKey"] == "risk_primary" for rt in routes_out["items"])

    async def fake_invoke(endpoint, payload, **kwargs):
        if endpoint["modelKey"] == "risk_primary":
            raise AppError("主模型超时", code="MODEL_UPSTREAM_ERROR", status_code=502)
        return {"output": {"score": 0.42}, "latencyMs": 11, "modelKey": endpoint["modelKey"], "redactedFields": []}

    monkeypatch.setattr("app.modules.models.router.invoke_model_endpoint", fake_invoke)
    fb_res = await invoke_registered_model(users, 1, "slot:fast", {"amount": 100})
    assert fb_res["fallbackUsed"] is True and fb_res["modelKey"] == "risk_backup" and fb_res["output"] == {"score": 0.42}

    # Test endpoint health probe (mock success)
    monkeypatch.setattr(
        "app.modules.models.router.invoke_model_endpoint",
        AsyncMock(return_value={"output": {"ok": True}, "latencyMs": 9, "redactedFields": []}),
    )
    test_res = await client.post(f"{ONT_API}/models/risk_primary:test", json={"sampleInput": {"x": 1}})
    assert test_res.status_code == 200 and test_res.json()["ok"] is True

    # 1-click generate ontology function
    gen = await client.post(
        f"{ONT_API}/models/risk_primary:generate-function",
        json={
            "functionName": "predict_asset_risk",
            "title": "预测资产风险",
            "objectType": "asset",
            "featureMapping": {"temp": "temperature"},
        },
    )
    assert gen.status_code == 200, gen.text
    assert gen.json()["modelKey"] == "risk_primary"
    assert gen.json()["function"]["status"] == "已发布"

    # Delete model
    del_r = await client.delete(f"{ONT_API}/models/risk_backup")
    assert del_r.status_code == 200 and del_r.json()["deleted"] is True


# ============================================================================
# Wave 3: AIP Logic Flow & Function Evals
# ============================================================================


@pytest.mark.asyncio
async def test_logic_flow_multistep_chaining_and_trace(users, monkeypatch):
    user = _admin_user()

    async def fake_get_object(self, obj_type, obj_id):
        return {"id": obj_id, "amount": 1500, "customerCode": "C-100"}

    async def fake_connector(session, u, sys_code, op_code, inputs, **kwargs):
        assert sys_code == "EXT-RISK" and op_code == "credit_lookup"
        assert inputs["customerCode"] == "C-100"
        return {"ok": True, "data": {"creditScore": 520}, "evidenceTier": "external_http_rest"}

    async def fake_model(session, oid, mk, payload, **kwargs):
        if mk == "risk_clf":
            assert payload["amount"] == 1500 and payload["creditScore"] == 520
            return {"output": {"riskProb": 0.88}, "latencyMs": 14}
        return {"output": '{"decision": "escalate", "reason": "低信用高金额"}', "reasoning": "综合阈值评估", "latencyMs": 22}

    monkeypatch.setattr("app.modules.functions.ontology_sdk.OntologySdk.get_object", fake_get_object)
    monkeypatch.setattr("app.modules.integration.protocol_transports.execute_connector_operation", fake_connector)
    monkeypatch.setattr("app.modules.models.router.invoke_registered_model", fake_model)

    flow = {
        "steps": [
            {"id": "s1", "name": "读取对象", "kind": "query_object", "objectType": "order", "objectId": "{{input.orderId}}"},
            {
                "id": "s2",
                "name": "外部信用取数",
                "kind": "fetch_connector",
                "systemCode": "EXT-RISK",
                "operationCode": "credit_lookup",
                "inputs": {"customerCode": "{{steps.s1.data.customerCode}}"},
            },
            {
                "id": "s3",
                "name": "风控模型打分",
                "kind": "call_model",
                "modelKey": "risk_clf",
                "payload": {"amount": "{{steps.s1.data.amount}}", "creditScore": "{{steps.s2.data.creditScore}}"},
            },
            {
                "id": "s4",
                "name": "风险阈值分流",
                "kind": "branch",
                "condition": {"left": "{{steps.s3.data.riskProb}}", "op": "gt", "right": 0.7},
                "thenStep": "s5",
                "elseStep": "s6",
            },
            {
                "id": "s5",
                "name": "生成研判建议",
                "kind": "use_llm",
                "modelKey": "slot:qa",
                "jsonMode": True,
                "prompt": "风险概率 {{steps.s3.data.riskProb}}",
            },
            {
                "id": "s6",
                "name": "输出结论",
                "kind": "return",
                "output": {
                    "orderId": "{{input.orderId}}",
                    "riskProb": "{{steps.s3.data.riskProb}}",
                    "advice": "{{steps.s5.data}}",
                },
            },
        ]
    }
    res = await execute_logic_flow(users, user, flow, {"orderId": "ORD-99"})
    assert res["output"]["orderId"] == "ORD-99"
    assert res["output"]["riskProb"] == 0.88
    assert res["output"]["advice"]["decision"] == "escalate"
    assert res["agentTrace"]["schemaVersion"] == 1
    assert len(res["agentTrace"]["steps"]) == 6
    assert res["stepOutputs"]["s2"]["evidenceTier"] == "external_http_rest"
    assert res["stepOutputs"]["s5"]["evidenceTier"] == "llm_synthesized"


@pytest.mark.asyncio
async def test_function_evals_scoring_and_multimodel_ab_run(client, users, monkeypatch):
    # Deterministic evaluator checks
    assert _evaluate_output({"a": 1}, {"a": 1}, {"kind": "exact"})[0] is True
    assert _evaluate_output({"a": 1, "b": 2}, {"a": 1}, {"kind": "subset"})[0] is True
    assert _evaluate_output({"score": 0.82}, {"score": 0.80}, {"kind": "numeric_tolerance", "field": "score", "tolerance": 0.05})[0] is True
    assert _evaluate_output({"score": 0.99}, {"score": 0.80}, {"kind": "numeric_tolerance", "field": "score", "tolerance": 0.05})[0] is False
    assert _evaluate_output({"k1": "v", "k2": 1}, None, {"kind": "required_keys", "keys": ["k1", "k2"]})[0] is True
    assert _evaluate_output({"k1": "v"}, None, {"kind": "required_keys", "keys": ["k1", "k2"]})[0] is False
    assert _evaluate_output("ok", None, {"kind": "non_null"})[0] is True

    await _setup_workspace(users)
    owner_id = await users.scalar(select(SysUser.id).where(SysUser.code == "U010001"))
    fn = Function(
        code="FN-EVAL-01",
        name="eval_demo_fn",
        title="评测示例函数",
        runtime="本地本体函数",
        status="published",
        owner_id=owner_id,
        timeout_s=5,
        description="demo",
        code_text="def eval_demo_fn(x: int) -> dict:\n    return {'score': x}",
        sample_in={"x": 1},
    )
    users.add(fn)
    await users.flush()
    users.add(
        FnVersion(
            function_id=fn.id,
            ver="v1.0.0",
            at=clock.now(),
            author_id=owner_id,
            note="init",
            snapshot={"runtimeMode": "local", "name": "eval_demo_fn", "code": fn.code_text, "timeoutS": 5},
        )
    )
    await users.flush()

    c1 = await client.post(
        f"{ONT_API}/functions/FN-EVAL-01/evals/cases",
        json={
            "name": "高风险样例",
            "input": {"x": 10},
            "expected": {"grade": "A"},
            "assertionRule": {"kind": "subset"},
            "tags": ["smoke"],
        },
    )
    assert c1.status_code == 201, c1.text
    c2 = await client.post(
        f"{ONT_API}/functions/FN-EVAL-01/evals/cases",
        json={
            "name": "数值误差样例",
            "input": {"x": 20},
            "expected": {"val": 1.0},
            "assertionRule": {"kind": "numeric_tolerance", "field": "val", "tolerance": 0.1},
        },
    )
    assert c2.status_code == 201

    async def fake_test_fn(session, user, fn_code, inp):
        mk = session.info.get("fn_eval_override_model_key")
        if mk == "model_strong":
            return {"output": {"grade": "A", "val": 1.02}}
        return {"output": {"grade": "B", "val": 1.02}}

    monkeypatch.setattr("app.modules.functions.executor.test_function", fake_test_fn, raising=False)

    run_res = await client.post(
        f"{ONT_API}/functions/FN-EVAL-01/evals:run",
        json={"modelKeys": ["model_strong", "model_weak"]},
    )
    assert run_res.status_code == 200, run_res.text
    runs = {r["modelKey"]: r for r in run_res.json()["runs"]}
    assert runs["model_strong"]["passRate"] == 1.0 and runs["model_strong"]["passedCases"] == 2
    assert runs["model_weak"]["passRate"] == 0.5 and runs["model_weak"]["passedCases"] == 1

    hist = (await client.get(f"{ONT_API}/functions/FN-EVAL-01/evals/runs")).json()
    assert hist["total"] == 2

    del_case = await client.delete(f"{ONT_API}/functions/FN-EVAL-01/evals/cases/{c2.json()['id']}")
    assert del_case.status_code == 200 and del_case.json()["deleted"] is True


# ============================================================================
# Wave 4: 4-Protocol Connectors, Action Pre-Fetch & Automation Chaining
# ============================================================================


@pytest.mark.asyncio
async def test_four_protocol_connectors_and_kg_readonly_guard(client, users, monkeypatch):
    await _setup_workspace(users)
    _FETCH_CACHE.clear()

    # KG read-only validation guard
    validate_kg_readonly_query("MATCH (n:Entity {id: $id})-[r*1..2]-(m) RETURN n, r, m LIMIT $limit", "cypher")
    for bad_q in (
        "MATCH (n) DELETE n",
        "CREATE (n:Bad {id: 1})",
        "MERGE (n:X) SET n.a = 1",
        "MATCH (n) RETURN n; DROP INDEX idx",
    ):
        with pytest.raises(AppError) as exc:
            validate_kg_readonly_query(bad_q, "cypher")
        assert exc.value.status_code == 422

    # KG result normalizers (Neo4j HTTP + SPARQL JSON)
    neo_norm = normalize_kg_result(
        {
            "results": [
                {
                    "columns": ["n"],
                    "data": [
                        {
                            "row": [{"name": "泵站A"}],
                            "graph": {
                                "nodes": [{"id": "1", "labels": ["Device"], "properties": {"name": "泵站A"}}],
                                "relationships": [{"startNode": "1", "endNode": "2", "type": "FEEDS", "properties": {}}],
                            },
                        }
                    ],
                }
            ]
        }
    )
    assert len(neo_norm["nodes"]) == 1 and neo_norm["nodes"][0]["name"] == "泵站A"
    assert len(neo_norm["edges"]) == 1 and neo_norm["edges"][0]["type"] == "FEEDS"

    sparql_norm = normalize_kg_result(
        {"results": {"bindings": [{"s": {"value": "urn:item:1"}, "label": {"value": "阀门"}}]}}
    )
    assert sparql_norm["records"] == [{"s": "urn:item:1", "label": "阀门"}]

    # Create 4 ExtSystems (one per protocol)
    systems = [
        ExtSystem(
            code="SYS-REST", name="外部REST", endpoint="https://api.partner.example",
            timeout_ms=5000, status=ExtSystemStatus.ok, env="测试", protocol="http_rest",
            data_boundary="external_cloud",
        ),
        ExtSystem(
            code="SYS-MCP", name="外部MCP", endpoint="https://mcp.partner.example/rpc",
            timeout_ms=5000, status=ExtSystemStatus.ok, env="测试", protocol="mcp_client",
        ),
        ExtSystem(
            code="SYS-MQ", name="消息队列", endpoint="https://mq.partner.example",
            timeout_ms=5000, status=ExtSystemStatus.ok, env="测试", protocol="message_queue",
            protocol_config_json={"brokerKind": "http_bridge"},
        ),
        ExtSystem(
            code="SYS-KG", name="知识图谱", endpoint="https://kg.partner.example",
            timeout_ms=5000, status=ExtSystemStatus.ok, env="测试", protocol="knowledge_graph",
            protocol_config_json={"kgDialect": "cypher", "database": "neo4j"},
        ),
    ]
    users.add_all(systems)
    await users.flush()

    # Configure protocol via API & create operations
    pc = await client.put(
        f"{DATA_API}/ext-systems/SYS-REST/protocol-config",
        json={"protocol": "http_rest", "dataBoundary": "external_cloud", "authSecret": "rest-tok"},
    )
    assert pc.status_code == 200 and pc.json()["hasSecret"] is True

    op_rest = await client.post(
        f"{DATA_API}/ext-systems/SYS-REST/operations",
        json={
            "code": "credit_check",
            "name": "信用查询",
            "purpose": "fetch",
            "protocolOp": {"method": "POST", "path": "/v1/credit"},
            "responseExtract": {"score": "$.data.score"},
            "cacheTtlS": 60,
        },
    )
    assert op_rest.status_code == 201, op_rest.text

    op_mcp = await client.post(
        f"{DATA_API}/ext-systems/SYS-MCP/operations",
        json={"code": "lookup_doc", "name": "文档检索", "purpose": "fetch", "protocolOp": {"mcpTool": "search_docs"}},
    )
    assert op_mcp.status_code == 201

    op_mq = await client.post(
        f"{DATA_API}/ext-systems/SYS-MQ/operations",
        json={"code": "dispatch_alert", "name": "投递告警事件", "purpose": "emit", "protocolOp": {"method": "POST", "path": "/publish", "topic": "alerts"}},
    )
    assert op_mq.status_code == 201

    # KG write template must be rejected on create!
    bad_kg = await client.post(
        f"{DATA_API}/ext-systems/SYS-KG/operations",
        json={
            "code": "bad_write",
            "name": "非法写入",
            "purpose": "fetch",
            "protocolOp": {"kgDialect": "cypher", "queryTemplate": "CREATE (n:Hack) RETURN n"},
        },
    )
    assert bad_kg.status_code == 422

    op_kg = await client.post(
        f"{DATA_API}/ext-systems/SYS-KG/operations",
        json={
            "code": "neighbors",
            "name": "邻域溯源",
            "purpose": "fetch",
            "protocolOp": {"kgDialect": "cypher", "queryTemplate": "MATCH (n {id: $id})-[r]-(m) RETURN n, r, m LIMIT $limit"},
        },
    )
    assert op_kg.status_code == 201

    # Mock DNS pinning + httpx.AsyncClient for all 4 protocols
    monkeypatch.setattr(
        "app.modules.integration.protocol_transports.pin_model_url",
        AsyncMock(side_effect=lambda url, **kw: (url, {"Host": "mock"}, {})),
    )

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

        async def aiter_bytes(self):
            import json
            yield json.dumps(self._payload).encode("utf-8")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    seen_bodies: list[dict] = []

    class _FakeHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, json=None, **kwargs):
            seen_bodies.append({"url": url, "json": json})
            if "/publish" in url:
                return _FakeResp(200, {"published": True, "offset": 42})
            return _FakeResp(200, {"data": {"score": 785}})

        async def post(self, url, json=None, **kwargs):
            seen_bodies.append({"url": url, "json": json})
            if "mcp.partner.example" in url:
                return _FakeResp(200, {"jsonrpc": "2.0", "id": "1", "result": {"structuredContent": {"hits": 3}}})
            if "kg.partner.example" in url:
                return _FakeResp(
                    200,
                    {
                        "results": [
                            {
                                "columns": ["n"],
                                "data": [
                                    {
                                        "row": [{"id": "N1"}],
                                        "graph": {"nodes": [{"id": "N1", "labels": ["Node"], "properties": {"name": "节点1"}}], "relationships": []},
                                    }
                                ],
                            }
                        ]
                    },
                )
            return _FakeResp(200, {})

    monkeypatch.setattr("app.modules.integration.protocol_transports.httpx.AsyncClient", _FakeHttpClient)

    # 1) HTTP REST + external_cloud redaction + TTL cache hit + audit record
    r_exec1 = await client.post(
        f"{DATA_API}/ext-systems/SYS-REST/operations/credit_check:execute",
        json={"inputs": {"customer": "C1", "phone": "13800009999"}},
    )
    assert r_exec1.status_code == 200 and r_exec1.json()["data"] == {"score": 785}
    assert r_exec1.json()["fromCache"] is False
    assert "phone" in r_exec1.json()["redactedFields"]
    assert seen_bodies[0]["json"]["phone"] == "[已脱敏]"

    r_exec2 = await client.post(
        f"{DATA_API}/ext-systems/SYS-REST/operations/credit_check:execute",
        json={"inputs": {"customer": "C1", "phone": "13800009999"}},
    )
    assert r_exec2.status_code == 200 and r_exec2.json()["fromCache"] is True

    audits = list(await users.scalars(select(ExtFetchAudit).where(ExtFetchAudit.sys_code == "SYS-REST")))
    assert len(audits) == 1 and audits[0].status == "ok"

    # 2) MCP client
    r_mcp = await client.post(
        f"{DATA_API}/ext-systems/SYS-MCP/operations/lookup_doc:execute",
        json={"inputs": {"q": "维护手册"}},
    )
    assert r_mcp.status_code == 200 and r_mcp.json()["data"] == {"hits": 3}

    # 3) Message queue emit (http_bridge)
    path = f"{DATA_API}/ext-systems/SYS-MQ/operations/dispatch_alert:execute"
    headers = {"Idempotency-Key": "one-alert"}
    body = {"inputs": {"severity": "high"}}
    r_mq = await client.post(path, json=body, headers=headers)
    assert r_mq.status_code == 200 and r_mq.json()["data"]["published"] is True
    run_id = r_mq.json()["runId"]
    assert (await client.post(path, json=body, headers=headers)).json()["runId"] == run_id
    assert (await client.get(f"{DATA_API}/connector-runs/{run_id}")).json()["status"] == "succeeded"
    conflict = await client.post(path, json={"inputs": {"severity": "low"}}, headers=headers)
    assert conflict.status_code == 409
    assert sum("/publish" in item["url"] for item in seen_bodies) == 1

    # 4) Knowledge graph read-only query
    r_kg = await client.post(
        f"{DATA_API}/ext-systems/SYS-KG/operations/neighbors:execute",
        json={"inputs": {"id": "N1"}},
    )
    assert r_kg.status_code == 200 and r_kg.json()["data"]["nodes"][0]["name"] == "节点1"


@pytest.mark.asyncio
async def test_action_prefetch_config_and_execution_api(client, users, monkeypatch):
    await _setup_workspace(users)
    at = ActionType(
        code="ACT-PREFETCH-01",
        name="紧急调拨",
        api="emergency_transfer",
        grp="运营",
        status=TypeStatus.published,
        version="v1",
        target="库存对象",
        target_api="Inventory",
        target_kind="inventory",
        owner="管理员",
        desc_tpl="调拨库存",
        runners="管理员",
        approval="免审",
    )
    users.add(at)
    await users.flush()

    # Save prefetch configuration
    put_res = await client.put(
        f"{ONT_API}/action-types/ACT-PREFETCH-01/prefetch-config",
        json={
            "prefetchEnrichments": [
                {
                    "id": "pf_stock",
                    "title": "实时仓位查询",
                    "systemCode": "WMS",
                    "operationCode": "live_stock",
                    "inputMapping": {"sku": "object.sku", "qty": "params.qty"},
                    "timeoutMs": 5000,
                    "required": True,
                    "paramBindings": {"suggestedQty": {"expr": "pf_stock.recommended"}},
                },
                {
                    "id": "pf_eta",
                    "title": "物流时效查询",
                    "systemCode": "TMS",
                    "operationCode": "eta_check",
                    "inputMapping": {"orderId": "objectId"},
                    "required": False,
                },
            ]
        },
    )
    assert put_res.status_code == 200, put_res.text
    assert len(put_res.json()["prefetchEnrichments"]) == 2

    # Action detail endpoint must return prefetchEnrichments!
    detail_res = await client.get(f"{ONT_API}/action-types/ACT-PREFETCH-01")
    assert detail_res.status_code == 200, detail_res.text
    assert len(detail_res.json()["prefetchEnrichments"]) == 2

    # Execute prefetch: 1 succeeds with param default, 1 degrades/fails -> partial failure never aborts chain!
    async def fake_connector(session, user, sys_code, op_code, inputs, **kwargs):
        if sys_code == "WMS":
            assert inputs["sku"] == "SKU-88" and inputs["qty"] == 50
            return {
                "ok": True,
                "data": {"available": 120, "recommended": 40},
                "protocol": "http_rest",
                "fetchedAt": "2026-10-25T15:42:00+08:00",
            }
        raise AppError("物流接口超时", code="CONNECTOR_UPSTREAM_ERROR", status_code=502)

    monkeypatch.setattr("app.modules.integration.protocol_transports.execute_connector_operation", fake_connector)
    monkeypatch.setattr("app.modules.functions.ontology_sdk.OntologySdk.get_object", AsyncMock(return_value={"sku": "SKU-88"}))

    pf_res = await client.post(
        f"{ONT_API}/action-types/ACT-PREFETCH-01:prefetch",
        json={"objectId": "INV-001", "params": {"qty": 50}},
    )
    assert pf_res.status_code == 200, pf_res.text
    body = pf_res.json()
    assert body["hasErrors"] is True
    assert len(body["items"]) == 2
    ok_item = next(it for it in body["items"] if it["systemCode"] == "WMS")
    err_item = next(it for it in body["items"] if it["systemCode"] == "TMS")
    assert ok_item["ok"] is True and ok_item["data"] == {"available": 120, "recommended": 40}
    assert ok_item["operationCode"] == "live_stock" and isinstance(ok_item["latencyMs"], int)
    assert err_item["ok"] is False and "物流接口超时" in (err_item["error"] or "")
    assert body["paramDefaults"]["suggestedQty"] == 40


@pytest.mark.asyncio
async def test_automation_fetch_branch_emit_chaining_and_dry_run(monkeypatch):
    plan = Plan.model_validate(
        {
            "inputs": [{"api": "custId", "name": "客户编号", "type": "string", "required": True}],
            "steps": [
                {
                    "id": "fetch_risk",
                    "name": "拉取外部风控",
                    "kind": "fetch",
                    "target": "RISK.score",
                    "params": {"customerId": {"source": "input", "path": "custId"}},
                },
                {
                    "id": "check_score",
                    "name": "判断分数阈值",
                    "kind": "branch",
                    "condition": {
                        "left": {"source": "step", "path": "fetch_risk.creditScore"},
                        "op": "gte",
                        "right": {"source": "literal", "value": 700},
                    },
                    "next": "emit_ok",
                    "otherwise": "__end__",
                },
                {
                    "id": "emit_ok",
                    "name": "投递准入事件",
                    "kind": "emit",
                    "target": "MQ.approved_topic",
                    "params": {
                        "customerId": {"source": "input", "path": "custId"},
                        "score": {"source": "step", "path": "fetch_risk.creditScore"},
                    },
                },
            ],
        }
    )

    calls: list[dict] = []

    async def fake_connector(session, user, sys_code, op_code, inputs, **kwargs):
        calls.append({"sys": sys_code, "op": op_code, "inputs": inputs, "caller": kwargs.get("caller_kind")})
        if sys_code == "RISK":
            return {"ok": True, "data": {"creditScore": 760, "tier": "gold"}, "protocol": "http_rest", "latencyMs": 8}
        return {"ok": True, "data": {"published": True, "messageId": "msg-001"}, "protocol": "message_queue", "latencyMs": 5}

    monkeypatch.setattr("app.modules.integration.protocol_transports.execute_connector_operation", fake_connector)
    monkeypatch.setattr(auto_runner, "execution_actor", AsyncMock(return_value=_admin_user()))
    monkeypatch.setattr(auto_runner, "plan_of", lambda _: plan)

    def _make_run(code: str, origin: dict):
        run = SimpleNamespace(
            id=1, code=code, version=1, state="running", phase="forward", cursor="fetch_risk",
            inputs={"custId": "C-77"}, origin=origin, expires_at=None,
            error_code=None, error_message=None, finished_at=None,
        )
        rows = {
            ("forward", s.id): SimpleNamespace(
                step_key=s.id, phase="forward", kind=s.kind, state="pending",
                attempts=0, inputs=None, result=None, history=[], action_run_id=None,
                function_job_id=None, started_at=None, finished_at=None,
                error_code=None, error_message=None,
            )
            for s in plan.steps
        }
        return run, rows

    # 1) Dry-run mode: fetch runs read-only, branch routes to emit_ok, emit NEVER calls external connector!
    dry_run_obj, dry_rows = _make_run("FLOW-DRY-1", {"kind": "manual", "dryRun": True})
    monkeypatch.setattr(auto_runner, "locked_run", AsyncMock(return_value=dry_run_obj))
    monkeypatch.setattr(auto_runner, "step_rows", AsyncMock(return_value=dry_rows))

    assert await auto_runner.advance(SimpleNamespace(), "FLOW-DRY-1") == {"continue": True}
    assert dry_rows[("forward", "fetch_risk")].result["creditScore"] == 760
    assert await auto_runner.advance(SimpleNamespace(), "FLOW-DRY-1") == {"continue": True}
    assert dry_run_obj.cursor == "emit_ok"
    assert await auto_runner.advance(SimpleNamespace(), "FLOW-DRY-1") == {"continue": True}
    assert dry_run_obj.state == "succeeded"
    emit_res_dry = dry_rows[("forward", "emit_ok")].result
    assert emit_res_dry["dryRun"] is True and emit_res_dry["published"] is False and emit_res_dry["skippedExternal"] is True
    assert len(calls) == 1 and calls[0]["sys"] == "RISK"  # emit was NEVER sent externally!

    # 2) Live mode: fetch -> branch -> emit sends once with deterministic idempotencyKey + structured audit
    calls.clear()
    live_run, live_rows = _make_run("FLOW-LIVE-1", {"kind": "manual"})
    monkeypatch.setattr(auto_runner, "locked_run", AsyncMock(return_value=live_run))
    monkeypatch.setattr(auto_runner, "step_rows", AsyncMock(return_value=live_rows))

    for _ in range(3):
        assert await auto_runner.advance(SimpleNamespace(), "FLOW-LIVE-1") == {"continue": True}
    assert live_run.state == "succeeded"
    assert len(calls) == 2 and calls[1]["sys"] == "MQ" and calls[1]["inputs"]["score"] == 760
    idem = calls[1]["inputs"]["idempotencyKey"]
    assert isinstance(idem, str) and len(idem) == 64
    assert live_rows[("forward", "emit_ok")].result["audit"]["idempotencyKey"] == idem
    assert live_rows[("forward", "emit_ok")].result["messageId"] == "msg-001"

    # Re-executing same emit step respects idempotencyKey (zero duplicate external publish!)
    emit_step = live_rows[("forward", "emit_ok")]
    emit_spec = plan.steps[2]
    replay = await auto_runner.execute_connector_step(
        SimpleNamespace(), _admin_user(), live_run, emit_step, emit_spec, auto_runner.context_of(live_run, live_rows)
    )
    assert replay["idempotentReplay"] is True
    assert len(calls) == 2


# ============================================================================
# Wave 4: Apache IoTDB + Dynamic Pointer Engine + Extended Schemas
# ============================================================================


@pytest.mark.asyncio
async def test_iotdb_sql_builder_injection_guard_and_datasource_api(client, users, monkeypatch):
    await _setup_workspace(users)

    # Tree model SQL builder
    assert build_iotdb_sql(
        model="tree", path_or_table="root.plant1.lineA.d01", measurements=["temp", "rpm"],
        mode="latest", agg="AVG", start_ms=1000, end_ms=2000, interval=None, tag_filters={}, limit=100,
    ) == "SELECT LAST temp, rpm FROM root.plant1.lineA.d01"

    ds_tree = build_iotdb_sql(
        model="tree", path_or_table="root.plant1.d01", measurements=["temp"],
        mode="downsample", agg="MAX_VALUE", start_ms=0, end_ms=3600_000, interval="5m", tag_filters={}, limit=100,
    )
    assert "GROUP BY ([0, 3600000), 5m)" in ds_tree and "MAX_VALUE(temp)" in ds_tree

    # Table model 2.0 SQL builder
    ds_table = build_iotdb_sql(
        model="table", path_or_table="telemetry_readings", measurements=["temp"],
        mode="downsample", agg="AVG", start_ms=0, end_ms=3600_000, interval="1m",
        tag_filters={"device_id": "D-01"}, limit=100,
    )
    assert "DATE_BIN(1m, time)" in ds_table and "device_id = 'D-01'" in ds_table

    # SQL injection rejections on paths, tables, aggs, and non-readonly SQL
    for bad_path in ("root.a; DROP DATABASE root.a", "root..escape", "plant1.d01", "root.a OR 1=1"):
        with pytest.raises(AppError) as exc:
            build_iotdb_sql(
                model="tree", path_or_table=bad_path, measurements=["temp"],
                mode="latest", agg="AVG", start_ms=0, end_ms=1000, interval=None, tag_filters={}, limit=10,
            )
        assert exc.value.status_code == 422

    with pytest.raises(AppError):
        build_iotdb_sql(
            model="table", path_or_table="tbl; DROP TABLE x", measurements=["temp"],
            mode="raw_points", agg="AVG", start_ms=0, end_ms=1000, interval=None, tag_filters={}, limit=10,
        )

    with pytest.raises(AppError):
        await execute_iotdb_rest_sql(
            SimpleNamespace(ssl=False, host="127.0.0.1", port=18080, tsdb_config_json={}),
            "DELETE FROM root.plant1.d01",
        )

    # Response normalization
    norm = normalize_iotdb_response(
        {"expressions": ["root.p.temp"], "timestamps": [1000, 2000], "values": [[41.2, 42.5]]},
        "SELECT temp FROM root.p",
    )
    assert norm["pointCount"] == 2 and norm["series"]["root.p.temp"][1]["value"] == 42.5

    # Datasource schemas accept type="iotdb" and tsdbConfig cleanly
    from app.modules.data.schemas import DatasourceCreate, DatasourceUpdate

    iot_create_schema = DatasourceCreate.model_validate(
        {
            "name": "工厂时序库",
            "type": "iotdb",
            "host": "10.10.0.5",
            "user": "root",
            "password": "iotdb-password",
            "tsdbConfig": {"iotdbModel": "tree", "defaultInterval": "5m"},
        }
    )
    assert iot_create_schema.type == DsType.iotdb
    assert iot_create_schema.database == "root.**" and iot_create_schema.ssl is False
    assert iot_create_schema.tsdb_config == {"iotdbModel": "tree", "defaultInterval": "5m"}

    iot_upd_schema = DatasourceUpdate.model_validate(
        {
            "name": "工厂时序库V2",
            "type": "iotdb",
            "host": "10.10.0.5",
            "user": "root",
            "tsdbConfig": {"iotdbModel": "table", "defaultInterval": "1m"},
        }
    )
    assert iot_upd_schema.type == DsType.iotdb and iot_upd_schema.tsdb_config["iotdbModel"] == "table"

    # Datasource CRUD persistence of tsdbConfig + :iotdb-introspect & :iotdb-query API endpoints
    create_ds = await client.post(
        f"{DATA_API}/datasources",
        json={
            "name": "工厂时序网关库",
            "type": "PostgreSQL",
            "host": "10.10.0.5",
            "port": 18080,
            "database": "root.**",
            "user": "root",
            "password": "iotdb-password",
            "tsdbConfig": {"iotdbModel": "tree", "defaultInterval": "5m"},
        },
    )
    assert create_ds.status_code == 201, create_ds.text
    ds_body = create_ds.json()
    ds_id = ds_body["id"]
    assert ds_body["tsdbConfig"] == {"iotdbModel": "tree", "defaultInterval": "5m"}

    upd_ds = await client.put(
        f"{DATA_API}/datasources/{ds_id}",
        json={
            "name": "工厂时序网关库V2",
            "type": "PostgreSQL",
            "host": "10.10.0.5",
            "port": 18080,
            "database": "root.**",
            "user": "root",
            "tsdbConfig": {"iotdbModel": "table", "defaultInterval": "1m"},
        },
    )
    assert upd_ds.status_code == 200 and upd_ds.json()["tsdbConfig"]["iotdbModel"] == "table"

    # Mock IoTDB REST execution for :iotdb-introspect and :iotdb-query routes
    monkeypatch.setattr(
        "app.modules.data.iotdb_source.execute_iotdb_rest_sql",
        AsyncMock(return_value={"columns": ["tables"], "rows": [{"tables": "telemetry"}], "pointCount": 1, "sql": "SHOW TABLES"}),
    )
    intr = await client.post(f"{DATA_API}/datasources/{ds_id}:iotdb-introspect", json={"scopePrefix": "root.**", "limit": 10})
    assert intr.status_code == 200 and intr.json()["sql"] == "SHOW TABLES"

    qry = await client.post(
        f"{DATA_API}/datasources/{ds_id}:iotdb-query",
        json={"pathOrTable": "telemetry", "measurements": ["temp"], "mode": "downsample", "agg": "AVG"},
    )
    assert qry.status_code == 200 and qry.json()["pointCount"] == 1


@pytest.mark.asyncio
async def test_dynamic_pointer_allowlist_fanout_degradation_and_link_api(client, users, monkeypatch):
    await _setup_workspace(users)

    # Double-allowlist & template expansion/reversal unit tests
    resolved = expand_and_validate_pointer(
        "line_a",
        pointer_kind="es_index",
        pointer_template="logs_{value}",
        allowed_pattern="logs_*",
        datasource_scope="logs_*",
    )
    assert resolved == "logs_line_a"
    assert reverse_pointer_value("logs_line_a", "logs_{value}") == "line_a"

    # Reject path traversal, system indices, and out-of-scope allowlist violations
    with pytest.raises(AppError) as e_trav:
        expand_and_validate_pointer(
            "../secret", pointer_kind="es_index", pointer_template="{value}", allowed_pattern="*"
        )
    assert e_trav.value.code == "POINTER_VALUE_INVALID"

    with pytest.raises(AppError) as e_sys:
        expand_and_validate_pointer(
            ".security-7", pointer_kind="es_index", pointer_template="{value}", allowed_pattern="*"
        )
    assert e_sys.value.code == "POINTER_ES_INVALID"

    with pytest.raises(AppError) as e_link:
        expand_and_validate_pointer(
            "audit_2026", pointer_kind="es_index", pointer_template="{value}", allowed_pattern="logs_*"
        )
    assert e_link.value.code == "POINTER_OUT_OF_LINK_SCOPE"

    with pytest.raises(AppError) as e_ds:
        expand_and_validate_pointer(
            "logs_prod",
            pointer_kind="es_index",
            pointer_template="{value}",
            allowed_pattern="logs_*",
            datasource_scope="logs_dev_*",
        )
    assert e_ds.value.code == "POINTER_OUT_OF_DS_SCOPE"

    # Extended static schemas accept & serialize linkMode, pointerSpec, derivation, timeseriesSpec
    lt_in = LinkTypeCreate.model_validate(
        {
            "name": "设备关联日志",
            "from": "device",
            "to": "log_doc",
            "linkMode": "dynamic_es_index",
            "pointerSpec": {
                "targetDatasourceCode": "DS-ES-1",
                "pointerKind": "es_index",
                "sourcePointerProp": "es_index_name",
                "allowedPattern": "logs_*",
            },
        }
    )
    assert lt_in.link_mode == "dynamic_es_index"
    assert LinkTypeOut.model_validate(lt_in.model_dump(by_alias=True)).model_dump(by_alias=True)["linkMode"] == "dynamic_es_index"

    prop_in = PropertyCreate.model_validate(
        {
            "api": "risk_level",
            "name": "风险等级",
            "derivation": {"fnCode": "FN-001", "mode": "cached"},
            "timeseriesSpec": {"datasourceCode": "DS-IOT-1", "measurement": "temp"},
        }
    )
    prop_dump = PropertyOut.model_validate(prop_in.model_dump(by_alias=True)).model_dump(by_alias=True)
    assert prop_dump["derivation"]["fnCode"] == "FN-001"
    assert prop_dump["timeseriesSpec"]["measurement"] == "temp"

    # Seed ES & IoTDB datasources + LinkTypes for end-to-end /links/{link_id}:resolve-pointer tests
    es_ds = Datasource(
        code="DS-ES-PTR", name="日志ES", type=DsType.elasticsearch, host="10.0.0.10", port=9200,
        database="logs_*", username="elastic", ssl=False, status=DsStatus.ok, owner="管理员",
        object_types=[], sync_mode=DsSyncMode.manual, sync_cron="-", created_on=clock.today(),
    )
    iot_ds = Datasource(
        code="DS-IOT-PTR", name="遥测IoTDB", type=DsType.elasticsearch, host="10.0.0.11", port=18080,
        database="root.plant1.*", username="root", ssl=False, status=DsStatus.ok, owner="管理员",
        object_types=[], sync_mode=DsSyncMode.manual, sync_cron="-", created_on=clock.today(),
        tsdb_config_json={"iotdbModel": "tree"},
    )
    users.add_all([es_ds, iot_ds])
    await users.flush()

    link_es = LinkType(
        code="L-ES-PTR", display_name="设备日志指针", from_code="device", to_code="device_log",
        cardinality=Cardinality.one_to_many, key_expr="es_index", from_prop="es_index", to_prop="_index",
        join_sql="", reverse_name="所属设备", nullable=True, status=DefStatus.published, owner="管理员",
        link_mode="dynamic_es_index",
        pointer_spec_json={
            "targetDatasourceCode": "DS-ES-PTR",
            "pointerKind": "es_index",
            "sourcePointerProp": "es_index",
            "pointerTemplate": "logs_{value}",
            "allowedPattern": "logs_*",
            "maxTargetsPerQuery": 2,
            "onTargetMissing": "empty_with_warning",
        },
    )
    link_iot = LinkType(
        code="L-IOT-PTR", display_name="设备时序指针", from_code="device", to_code="telemetry",
        cardinality=Cardinality.one_to_many, key_expr="ts_path", from_prop="ts_path", to_prop="path",
        join_sql="", reverse_name="所属设备", nullable=True, status=DefStatus.published, owner="管理员",
        link_mode="dynamic_iotdb_path",
        pointer_spec_json={
            "targetDatasourceCode": "DS-IOT-PTR",
            "pointerKind": "iotdb_device",
            "sourcePointerProp": "ts_path",
            "allowedPattern": "root.plant1.*",
            "measurements": ["temp"],
        },
    )
    users.add_all([link_es, link_iot])
    await users.flush()

    # Mock ES _request: 1st target returns hits, 2nd target raises 404 (graceful degradation), 3rd truncated by cap=2!
    from app.modules.data import elasticsearch_source as es_mod

    async def fake_es_req(cfg, method, path, body=None):
        if "logs_missing" in path:
            raise es_mod.ElasticsearchError("index_not_found_exception (404)")
        return {"hits": {"hits": [{"_id": "doc-1", "_index": "logs_a", "_source": {"msg": "ok"}}]}}

    monkeypatch.setattr(es_mod, "_request", fake_es_req)

    res_es = await client.post(
        f"{DATA_API}/links/L-ES-PTR:resolve-pointer",
        json={
            "sourceRows": [
                {"id": "D1", "es_index": "a"},
                {"id": "D2", "es_index": "missing"},
                {"id": "D3", "es_index": "c_over_cap"},
            ],
            "limit": 10,
        },
    )
    assert res_es.status_code == 200, res_es.text
    es_body = res_es.json()
    assert es_body["truncated"] is True
    assert es_body["resolvedTargets"] == ["logs_a", "logs_missing"]
    assert es_body["total"] == 1 and es_body["items"][0]["__parent_pk"] == "D1"
    assert any("logs_missing" in w for w in es_body["warnings"])

    # IoTDB dynamic pointer link via API
    monkeypatch.setattr(
        "app.modules.data.dynamic_pointer.query_iotdb_timeseries",
        AsyncMock(return_value={"columns": ["temp"], "rows": [{"timestamp": 1000, "temp": 55.0}], "pointCount": 1}),
    )
    res_iot = await client.post(
        f"{DATA_API}/links/L-IOT-PTR:resolve-pointer",
        json={"sourceRow": {"id": "D9", "ts_path": "root.plant1.d09"}},
    )
    assert res_iot.status_code == 200, res_iot.text
    iot_body = res_iot.json()
    assert iot_body["linkMode"] == "dynamic_iotdb_path"
    assert iot_body["total"] == 1 and iot_body["items"][0]["__resolved_target"] == "root.plant1.d09"


# ============================================================================
# Wave 5: Metric Systems (Tree, Network, Containers, Bridge Aggregation, Permissions, Recommend)
# ============================================================================


@pytest.mark.asyncio
async def test_metric_systems_crud_extract_evaluate_permissions_and_recommend(client, users):
    await _setup_workspace(users)

    # Seed published objects & metrics with formula dependencies
    users.add_all(
        [
            ObjectType(
                code="obj_order", api_name="BizOrder", display_name="业务订单", obj_group="交易域",
                conflict_strategy=ConflictStrategy.latest_source_ts, lifecycle=Lifecycle.active,
                status=ObjectStatus.published, seq=1,
            ),
            ObjectType(
                code="obj_asset", api_name="BizAsset", display_name="生产资产", obj_group="制造域",
                conflict_strategy=ConflictStrategy.latest_source_ts, lifecycle=Lifecycle.active,
                status=ObjectStatus.published, seq=2,
            ),
            Metric(
                code="M_REV", api_name="gross_revenue", display_name="总营收", metric_group="销售",
                unit="万元", version="v1", status=MetricStatus.published, owner="管理员",
                value=Decimal("1200"), prev=Decimal("1000"), seq=1,
            ),
            Metric(
                code="M_COST", api_name="total_cost", display_name="总成本", metric_group="财务",
                unit="万元", version="v1", status=MetricStatus.published, owner="管理员",
                value=Decimal("700"), prev=Decimal("650"), seq=2,
            ),
            Metric(
                code="M_PROFIT", api_name="net_profit", display_name="净利润", metric_group="财务",
                unit="万元", version="v1", status=MetricStatus.published, owner="管理员",
                formula="METRIC('M_REV') - METRIC('M_COST')",
                value=Decimal("500"), prev=Decimal("350"), seq=3,
            ),
        ]
    )
    await users.flush()

    # Create 2 MetricContainers
    c1 = await client.post(
        f"{ONT_API}/metric-containers",
        json={"code": "MC_SALES", "name": "销售指标容器", "headlineMetricCodes": ["M_REV"], "metricCodes": ["M_REV"]},
    )
    assert c1.status_code == 201, c1.text
    c2 = await client.post(
        f"{ONT_API}/metric-containers",
        json={"code": "MC_FIN", "name": "财务指标容器", "headlineMetricCodes": ["M_PROFIT"], "metricCodes": ["M_PROFIT", "M_COST"]},
    )
    assert c2.status_code == 201, c2.text

    # Explicit metric relation + auto-extract from formula
    rel = await client.post(
        f"{ONT_API}/metric-relations",
        json={
            "fromMetricCode": "M_REV",
            "toMetricCode": "M_PROFIT",
            "relationKind": "drives",
            "operator": "+",
            "polarity": "positive",
            "weight": 1.0,
        },
    )
    assert rel.status_code == 201, rel.text

    ext = await client.post(f"{ONT_API}/metric-relations:extract-from-formulas")
    assert ext.status_code == 200 and ext.json()["extractedCount"] == 2

    # Explicit container link
    cl = await client.post(
        f"{ONT_API}/metric-container-links",
        json={
            "fromContainerCode": "MC_SALES",
            "toContainerCode": "MC_FIN",
            "linkKind": "upstream_supply",
            "label": "营收传导至利润",
        },
    )
    assert cl.status_code == 201, cl.text

    # Evaluate across tree / network / container_map modes
    for mode in ("tree", "network", "container_map"):
        ev = await client.post(
            f"{QA_API}/metric-systems:evaluate",
            json={"mode": mode, "rootMetricCode": "M_PROFIT"},
        )
        assert ev.status_code == 200, ev.text
        body = ev.json()
        assert body["mode"] == mode
        nodes_by_code = {n["code"]: n for n in body["nodes"]}
        # This legacy formula has no pinned versions. Its stored value cannot stand in for a live result.
        assert nodes_by_code["M_PROFIT"]["denied"] is False
        assert nodes_by_code["M_PROFIT"]["value"] is None and nodes_by_code["M_PROFIT"]["error"]
        assert nodes_by_code["M_REV"]["value"] == 1200.0
        # Cross-container bridge aggregation onto explicit MC_SALES -> MC_FIN link
        sales_to_fin = next(
            lk for lk in body["containerLinks"] if lk["fromContainer"] == "MC_SALES" and lk["toContainer"] == "MC_FIN"
        )
        assert any(b["fromMetric"] == "M_REV" and b["toMetric"] == "M_PROFIT" for b in sales_to_fin["bridges"])

    filtered = await client.post(f"{QA_API}/metric-systems:evaluate",
                                 json={"mode": "tree", "rootMetricCode": "M_COST", "filters": {"dimension": ["x"]}})
    assert filtered.status_code == 200, filtered.text
    filtered_nodes = {n["code"]: n for n in filtered.json()["nodes"]}
    assert filtered_nodes["M_COST"]["value"] is None and filtered_nodes["M_COST"]["error"]
    assert filtered_nodes["M_REV"]["value"] is None and not filtered_nodes["M_REV"].get("error")

    # Permission intersection: member without metrics:view sees topology with denied=True and zero leaked values!
    from app.modules.admin.models import UserStatus
    from app.modules.ontology.models import OntologyMember
    from app.modules.static.metric_systems import EvaluateSystemIn, evaluate_metric_system

    limited_user = SysUser(code="U099001", name="无指标用户", status=UserStatus.active)
    users.add(limited_user)
    await users.flush()
    users.add(OntologyMember(ontology_id=1, user_id=limited_user.id, role="editor"))
    await users.flush()

    ev_denied = await client.post(
        f"{QA_API}/metric-systems:evaluate",
        json={"mode": "container_map"},
        headers={"X-Demo-As": "U099001"},
    )
    assert ev_denied.status_code == 200, ev_denied.text
    denied_nodes = ev_denied.json()["nodes"]
    assert len(denied_nodes) >= 3
    assert all(n["denied"] is True and n["value"] is None and n["prev"] is None and n["momPct"] is None for n in denied_nodes)

    direct_denied = await evaluate_metric_system(EvaluateSystemIn(mode="tree"), users, _viewer_no_metrics())
    assert all(n["denied"] is True and n["value"] is None for n in direct_denied["nodes"])

    # Structural Metric System Recommendation
    rec = await client.post(f"{QA_API}/metric-systems:recommend", json={"goal": "构建全链路经营指标树"})
    assert rec.status_code == 200, rec.text
    rec_body = rec.json()
    assert rec_body["vizType"] == "metric_tree"
    assert len(rec_body["containers"]) >= 2 and len(rec_body["nodes"]) >= 4 and len(rec_body["edges"]) >= 2


# ============================================================================
# BE-1 Catalog Cache + Wave 3/4/5 Capability Export & BE-2 Aux Sessionmaker
# ============================================================================


@pytest.mark.asyncio
async def test_capabilities_l1_cache_invalidation_and_wave345_exports(users, monkeypatch):
    await _setup_workspace(users)
    invalidate_ontology_catalog(1)

    owner_id = await users.scalar(select(SysUser.id).where(SysUser.code == "U010001"))
    # Object with derived + timeseries properties
    obj = ObjectType(
        code="device_cap", api_name="DeviceCap", display_name="监控设备", obj_group="物联网",
        conflict_strategy=ConflictStrategy.latest_source_ts, lifecycle=Lifecycle.active,
        status=ObjectStatus.published, seq=1,
    )
    users.add(obj)
    await users.flush()
    users.add(
        Property(
            object_type_id=obj.id, api_name="health_score", display_name="健康分",
            data_type="number", prop_group="指标", source_column="",
            derivation_json={"fnCode": "FN-CAP-META", "mode": "live"},
            timeseries_spec_json={"datasourceCode": "DS-IOT", "measurement": "temp"},
            seq=1,
        )
    )
    # Function with semantic metadata inside published FnVersion snapshot
    fn = Function(
        code="FN-CAP-META", name="cap_meta_fn", title="语义元数据函数", runtime="本地本体函数",
        status="published", owner_id=owner_id, timeout_s=5, description="desc",
        code_text="def cap_meta_fn(x: int) -> int:\n    return x", sample_in={"x": 1},
    )
    users.add(fn)
    await users.flush()
    users.add(FnParam(function_id=fn.id, direction="in", seq=0, name="x", type="int", desc="输入"))
    users.add(FnParam(function_id=fn.id, direction="out", seq=0, name="result", type="int", desc="输出"))
    users.add(
        FnVersion(
            function_id=fn.id, ver="v1.0.0", at=clock.now(), author_id=owner_id, note="v1",
            snapshot={
                "runtimeMode": "local",
                "name": "cap_meta_fn",
                "code": fn.code_text,
                "timeoutS": 5,
                "boundObjectTypes": ["device_cap"],
                "capabilityKind": "risk_scoring",
                "executionProfile": "fast_sync",
                "aiUsageHint": "评估设备健康得分",
            },
        )
    )
    # Connectors: 1 active fetch, 1 active probe, 1 emit (must NOT be exported!), 1 disabled fetch (must NOT be exported!)
    sys_ok = ExtSystem(
        code="SYS-CAP", name="实时取数系统", endpoint="https://cap.example.com",
        timeout_ms=5000, status=ExtSystemStatus.ok, env="测试", protocol="mcp_client",
    )
    users.add(sys_ok)
    await users.flush()
    now = clock.now()
    users.add_all(
        [
            ExtOperation(
                ontology_id=1, sys_id=sys_ok.id, code="fetch_live", name="实时取数",
                purpose="fetch", input_schema={"type": "object"}, status="active",
                created_at=now, updated_at=now,
            ),
            ExtOperation(
                ontology_id=1, sys_id=sys_ok.id, code="health_probe", name="连通探活",
                purpose="probe", input_schema={}, status="active",
                created_at=now, updated_at=now,
            ),
            ExtOperation(
                ontology_id=1, sys_id=sys_ok.id, code="push_emit", name="消息投递",
                purpose="emit", input_schema={}, status="active",
                created_at=now, updated_at=now,
            ),
            ExtOperation(
                ontology_id=1, sys_id=sys_ok.id, code="disabled_fetch", name="已停用",
                purpose="fetch", input_schema={}, status="disabled",
                created_at=now, updated_at=now,
            ),
        ]
    )
    # MetricContainer
    mc = MetricContainer(
        ontology_id=1, code="MC-CAP-1", name="设备效能容器", headline_metric_codes=["M_EFF"],
        default_layout="tree", status="active", created_at=now, updated_at=now,
    )
    users.add(mc)
    await users.flush()
    users.add(MetricContainerItem(ontology_id=1, container_id=mc.id, metric_code="M_EFF", role="headline", seq=0))
    await users.flush()

    # Spy on _objects to verify L1 cache HIT, cross-role isolation, and explicit invalidation
    orig_objects = cap_mod._objects
    object_calls = 0

    async def spy_objects(*args, **kwargs):
        nonlocal object_calls
        object_calls += 1
        return await orig_objects(*args, **kwargs)

    monkeypatch.setattr(cap_mod, "_objects", spy_objects)

    admin = _admin_user()
    cat1 = await cap_mod.capabilities(users, admin)
    assert object_calls == 1

    # Verify Wave 3/4/5 exports
    dev_obj = next(o for o in cat1["objects"] if o["id"] == "device_cap")
    hs_prop = next(p for p in dev_obj["properties"] if p["api"] == "health_score")
    assert hs_prop["derivation"]["fnCode"] == "FN-CAP-META"
    assert hs_prop["timeseriesSpec"]["measurement"] == "temp"

    fn_item = next(f for f in cat1["functions"] if f["id"] == "FN-CAP-META")
    assert fn_item["boundObjectTypes"] == ["device_cap"]
    assert fn_item["capabilityKind"] == "risk_scoring"
    assert fn_item["executionProfile"] == "fast_sync"
    assert fn_item["aiUsageHint"] == "评估设备健康得分"

    conn_codes = {c["code"] for c in cat1["connectors"]}
    assert conn_codes == {"fetch_live", "health_probe"}
    assert all(c["systemCode"] == "SYS-CAP" and c["protocol"] == "mcp_client" for c in cat1["connectors"])
    assert "cap.example.com" not in str(cat1["connectors"])

    assert any(c["code"] == "MC-CAP-1" and c["metricCodes"] == ["M_EFF"] for c in cat1["metricContainers"])

    # 2nd call for same admin hits L1 cache!
    cat2 = await cap_mod.capabilities(users, admin)
    assert object_calls == 1
    assert cat2["connectors"] == cat1["connectors"]

    # Call for restricted user NEVER reuses admin cache and omits metrics/metricContainers!
    limited = _viewer_no_metrics()
    cat_limited = await cap_mod.capabilities(users, limited)
    assert object_calls == 2
    assert "metrics" not in cat_limited and "metricContainers" not in cat_limited

    # Explicit invalidation forces cache miss on next admin call!
    invalidate_ontology_catalog(1)
    await cap_mod.capabilities(users, admin)
    assert object_calls == 3


@pytest.mark.asyncio
async def test_action_run_repo_uses_aux_sessionmaker_and_sqlite_fallback(monkeypatch):
    # 1) Verify PostgreSQL path uses get_aux_sessionmaker() instead of ad-hoc NullPool engine!
    aux_called = 0

    class _FakeAllocSession:
        def __init__(self):
            self.info = {}
            self._counter = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        @contextlib.asynccontextmanager
        async def begin(self):
            yield

        async def scalar(self, stmt):
            return self._counter

        def add(self, obj):
            self._counter = obj

        async def flush(self):
            pass

    fake_alloc = _FakeAllocSession()

    def fake_get_aux_sm():
        nonlocal aux_called
        aux_called += 1
        return lambda: fake_alloc

    class _FakeAdapter:
        async def xact_lock(self, session, key):
            pass

    monkeypatch.setattr("app.modules.dynamic.repo.get_aux_sessionmaker", fake_get_aux_sm)
    monkeypatch.setattr("app.modules.dynamic.repo.set_ontology_scope", AsyncMock())
    monkeypatch.setattr("app.modules.dynamic.repo.get_adapter", lambda _: _FakeAdapter())

    pg_session = SimpleNamespace(
        info={"ontology_id": 1},
        scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: ["ACT-20261025-0005"])),
        get_bind=lambda: SimpleNamespace(engine=SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))),
    )
    code = await ActionRunRepo(pg_session).next_code("20261025")
    assert aux_called == 1
    assert code == "ACT-20261025-0006"

    # 2) Verify SQLite fallback works in-session without touching Postgres aux pool!
    counter_holder: dict[str, ActionRunDailyCounter] = {}

    class _FakeSqliteSession:
        info = {"ontology_id": 1}

        async def scalars(self, stmt):
            return SimpleNamespace(all=lambda: [])

        def get_bind(self):
            return SimpleNamespace(engine=SimpleNamespace(dialect=SimpleNamespace(name="sqlite")))

        @contextlib.asynccontextmanager
        async def begin_nested(self):
            yield

        async def scalar(self, stmt):
            return counter_holder.get("c")

        def add(self, obj):
            counter_holder["c"] = obj

        async def flush(self):
            pass

    sq_repo = ActionRunRepo(_FakeSqliteSession())
    assert await sq_repo.next_code("20261025") == "ACT-20261025-0001"
    assert await sq_repo.next_code("20261025") == "ACT-20261025-0002"
    assert aux_called == 1  # Aux sessionmaker was NOT invoked for SQLite
