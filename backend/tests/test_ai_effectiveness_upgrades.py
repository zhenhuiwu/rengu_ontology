"""Offline unit tests for AI effectiveness upgrades (accuracy, stability, speed). Run only with user authorization."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openai import APIStatusError

from app.modules.admin.model_settings import ModelValue
from app.modules.auto_ontology import build_conversation, llm as auto_llm
from app.modules.qa import aggregate_request, discovery_ai, discovery_answer, entity_grounding, llm as qa_llm


def _status_error(status: int, body: dict) -> APIStatusError:
    response = SimpleNamespace(status_code=status, headers={}, request=SimpleNamespace())
    return APIStatusError("provider rejected request", response=response, body=body)


def test_strip_thinking_tags_and_extract_json_object():
    raw = '<think>分析用户需求 {"draft": true}</think>\n```json\n{"kind":"answer","text":"完成"}\n```\n补充说明'
    extracted = qa_llm.extract_json_object_text(raw)
    assert json.loads(extracted) == {"kind": "answer", "text": "完成"}
    assert auto_llm.parse_reply(raw) == {"kind": "answer", "text": "完成"}
    with pytest.raises(auto_llm.LlmError, match="没有返回 JSON"):
        auto_llm.parse_reply("{bad")


def test_dynamic_guide_and_native_tools_prune_absent_capabilities():
    minimal_subgraph = {
        "objects": [{"id": "Item", "name": "条目", "dataReady": True, "properties": [{"api": "id", "name": "编号", "type": "string"}]}],
        "relations": [],
    }
    guide_json = discovery_ai.build_discovery_guide(minimal_subgraph, native_tools=False)
    assert "query_objects" in guide_json
    assert "query_metric" not in guide_json
    assert "invoke_function" not in guide_json
    assert "evaluate_condition" not in guide_json
    assert "simulate_action_what_if" not in guide_json

    native_tools = discovery_ai.build_native_tools(minimal_subgraph)
    names = {t["function"]["name"] for t in native_tools}
    assert "query_objects" in names and "ask_clarification" in names
    assert "query_metric" not in names and "query_relation" not in names and "search_resources" not in names


def test_normalize_tool_arguments_translates_aliases_chinese_labels_and_unique_versions():
    subgraph = {
        "objects": [
            {
                "id": "OrderLine",
                "name": "订单行",
                "properties": [
                    {"api": "line_no", "name": "行号", "type": "string"},
                    {"api": "followup_status", "name": "跟进状态", "type": "enum"},
                    {"api": "ordered_qty", "name": "订购数量", "type": "number"},
                ],
            }
        ],
        "metrics": [{"id": "M01", "name": "待核实占比", "version": "v2", "trialReady": True}],
        "conditions": [{"id": "C01", "name": "超期未交付", "version": 3}],
    }
    q_args = discovery_ai.normalize_tool_arguments(
        "query_objects",
        {
            "object_type": "订单行",
            "filter": {"跟进状态": "待核实"},
            "group_by": ["跟进状态"],
            "orderBy": "-订购数量",
            "limit": "25",
            "aggregates": [{"op": "sum", "field": "订购数量", "name": "totalQty"}],
        },
        subgraph,
    )
    assert q_args["objectType"] == "OrderLine"
    assert q_args["filters"] == {"followup_status": "待核实"}
    assert q_args["groupBy"] == ["followup_status"]
    assert q_args["sort"] == "-ordered_qty"
    assert q_args["size"] == 25
    assert q_args["aggregates"][0]["field"] == "ordered_qty"

    m_args = discovery_ai.normalize_tool_arguments("query_metric", {"id": "待核实占比", "input": {"snapshot": True}}, subgraph)
    assert m_args["id"] == "M01" and m_args["version"] == "v2"

    c_args = discovery_ai.normalize_tool_arguments("evaluate_condition", {"conditionId": "C01", "object_id": "L-1"}, subgraph)
    assert c_args == {"id": "C01", "version": 3, "objectId": "L-1"}


def test_normalize_json_decision_repairs_omissions_and_preserves_duplicate_key_check():
    records = [{"tool": "query_objects", "arguments": {"objectType": "Item"}, "result": {"rows": [{"id": "1"}]}}]
    grounded = {"subgraph": {"objects": []}}
    raw = '<think>ok</think>```json\n{"text":"共1条记录","table_from":"1"}\n```'
    normalized = json.loads(discovery_ai.normalize_json_decision(raw, records, grounded))
    assert normalized["kind"] == "answer"
    assert normalized["basis"] == "data"
    assert normalized["evidence"] == [1]
    assert normalized["tableFrom"] == 1

    with pytest.raises(ValueError, match="重复字段"):
        discovery_ai.normalize_json_decision(
            '{"kind":"answer","evidence":[1],"text":"x","evidence":[2]}',
            records,
            grounded,
            strict_unique_keys=True,
        )


def test_exact_aggregate_and_metric_snapshot_fast_paths():
    grounded = {
        "objectNames": {"Item": "条目"},
        "preloadedDefinitions": {("objects", "Item"), ("metrics", "M01")},
        "subgraph": {
            "objects": [
                {
                    "id": "Item",
                    "name": "条目",
                    "dataReady": True,
                    "properties": [
                        {"api": "status", "name": "状态", "type": "string"},
                        {"api": "amount", "name": "金额", "type": "decimal"},
                    ],
                }
            ],
            "metrics": [{"id": "M01", "name": "核实率", "version": "v1", "trialReady": True}],
        },
    }
    assert aggregate_request.exact_aggregate("各状态的条目数量", grounded) == {
        "objectType": "Item",
        "aggregates": [{"op": "count", "name": "recordCount"}],
        "groupBy": ["status"],
    }
    assert aggregate_request.exact_aggregate("列出所有条目", grounded) == {"objectType": "Item", "page": 1, "size": 20}
    assert aggregate_request.exact_metric_snapshot("当前核实率是多少？", grounded) == {
        "id": "M01",
        "version": "v1",
        "input": {"snapshot": True, "groupBy": []},
    }


def test_entity_grounding_extracts_compact_alphanumeric_codes():
    tokens = entity_grounding.extract_candidate_entity_tokens("查一下 P002 和 PO-202611-001 的详情", {"详情"})
    assert "P002" in tokens and "PO-202611-001" in tokens


def test_build_conversation_normalizes_implicit_depends_on_and_initial_questions():
    raw_plan = {
        "title": "设备台账",
        "steps": [
            {"key": "asset", "target": "object", "patch": {"name": "设备", "api": "Asset"}},
            {"key": "repair", "target": "action", "patch": {"name": "报修", "api": "Repair", "targetKind": "${asset}"}},
        ],
    }
    fixed = build_conversation._normalize_plan_candidate(raw_plan, "建立设备与报修动作", has_previous_plan=False)
    assert fixed["steps"][1]["dependsOn"] == ["asset"]
    assert fixed["questions"][0]["steps"] == ["asset", "repair"]


def test_model_value_accepts_optional_fast_model():
    v1 = ModelValue(provider="openai", model="qwen-plus", fast_model="  ", base_url="https://example.com/v1", timeout_sec=30.0, enabled=True)
    assert v1.fast_model is None
    v2 = ModelValue(provider="openai", model="qwen-plus", fast_model="qwen-flash", base_url="https://example.com/v1", timeout_sec=30.0, enabled=True)
    assert v2.fast_model == "qwen-flash"


@pytest.mark.asyncio
async def test_native_tool_calling_streams_visible_text_and_falls_back_on_unsupported():
    class FakeStream:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def __aiter__(self):
            chunks = [
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="<think>内部思考</think>"), finish_reason=None)]),
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="查询结果共有 3 条。"), finish_reason="stop")]),
            ]
            for c in chunks:
                yield c

    seen: list[str] = []

    async def on_content(text: str):
        seen.append(text)

    client = qa_llm.DashScopeLLM.__new__(qa_llm.DashScopeLLM)
    client.model = "qwen-plus"
    client.fast_model = "qwen-flash"
    client._no_auth = True
    client._json_supported = True
    client._tools_supported = True
    client._before_dispatch = None
    client._streaming = False
    client._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(return_value=FakeStream()))))

    assert client.fast_variant().model == "qwen-flash"
    res = await client.generate_with_tools(
        [{"role": "user", "content": "hi"}],
        discovery_ai.build_native_tools(None),
        on_content=on_content,
    )
    assert res.content == "查询结果共有 3 条。"
    assert not any("<think>" in s for s in seen)

    # Verify automatic fallback flag when provider rejects tools
    client._client.chat.completions.create = AsyncMock(
        side_effect=_status_error(400, {"param": "tools", "code": "unsupported_parameter", "message": "tools not supported"})
    )
    with pytest.raises(qa_llm.ToolsUnsupported):
        await client.generate_with_tools([{"role": "user", "content": "hi"}], discovery_ai.build_native_tools(None))
    assert client._tools_supported is False


def test_preview_text_handles_thinking_prefix_and_code_fence():
    records = [{"tool": "query_objects", "arguments": {}, "result": {"rows": []}}]
    graph = {"subgraph": None}
    raw = '<think>推理</think>\n```json\n{"kind":"answer","basis":"data","evidence":[1],"tableFrom":1,"resetContext":false,"text":"统计结果'
    assert discovery_answer._preview_text(raw, records, graph) == "统计结果"


def test_vote_in_accepts_optional_feedback_reason_and_fix_kind():
    from app.modules.qa.schemas import VoteIn

    plain = VoteIn.model_validate({"vote": "up"})
    assert plain.vote == "up" and plain.reason is None and plain.fix_kind is None
    detailed = VoteIn.model_validate({"vote": "down", "reason": "销售额应按不含税口径", "fixKind": "synonym"})
    assert detailed.vote == "down" and detailed.reason == "销售额应按不含税口径" and detailed.fix_kind == "synonym"


def test_query_object_set_recursive_normalization_and_field_hints():
    subgraph = {
        "objects": [
            {
                "id": "customer",
                "name": "客户",
                "properties": [
                    {"api": "customer_id", "name": "客户编号", "type": "string"},
                    {"api": "region_code", "name": "所在区域", "type": "string"},
                ],
            },
            {
                "id": "order",
                "name": "订单",
                "properties": [
                    {"api": "order_id", "name": "订单编号", "type": "string"},
                    {"api": "amount", "name": "订单金额", "type": "number"},
                    {"api": "status", "name": "订单状态", "type": "string"},
                ],
            },
        ],
        "relations": [
            {"id": "rel_order_customer", "name": "下单客户", "from": "order", "to": "customer"},
        ],
    }
    raw = {
        "expression": {
            "kind": "traverse",
            "source": {
                "kind": "filter",
                "source": {"kind": "base", "object_type": "客户"},
                "filter": {"所在区域": "EC"},
            },
            "id": "下单客户",
        },
        "group_by": ["订单状态"],
        "aggregates": [{"op": "sum", "field": "订单金额", "name": "total_amount"}],
        "order_by": "-订单金额",
        "limit": "20",
    }
    fixed = discovery_ai.normalize_tool_arguments("query_object_set", raw, subgraph)
    assert fixed["expression"]["relationId"] == "rel_order_customer"
    assert fixed["expression"]["direction"] == "reverse"
    assert fixed["expression"]["source"]["source"]["objectType"] == "customer"
    assert fixed["expression"]["source"]["filters"] == {"region_code": "EC"}
    assert fixed["groupBy"] == ["status"]
    assert fixed["aggregates"][0]["field"] == "amount"
    assert fixed["sort"] == "-amount"
    assert fixed["size"] == 20

    hints = discovery_ai.available_fields_hint("query_object_set", fixed, {"subgraph": subgraph})
    assert hints is not None
    assert {h["api"] for h in hints} == {"order_id", "amount", "status"}


@pytest.mark.asyncio
async def test_semantic_retrieval_offline_cosine_and_hybrid_embedding_blend():
    from app.modules.qa import semantic_retrieval

    docs = [
        "华东大区大客户月度成交金额趋势",
        "仓库库存周转率与缺货预警明细",
    ]
    lex = semantic_retrieval.lexical_cosine_scores("大客户每月的成交额变化", docs)
    assert len(lex) == 2
    assert lex[0] > lex[1] and lex[0] > 0.2

    fake_embed_client = SimpleNamespace(
        embeddings=SimpleNamespace(
            create=AsyncMock(
                return_value=SimpleNamespace(
                    data=[
                        SimpleNamespace(index=0, embedding=[1.0, 0.0]),
                        SimpleNamespace(index=1, embedding=[0.95, 0.05]),
                        SimpleNamespace(index=2, embedding=[0.0, 1.0]),
                    ]
                )
            )
        )
    )
    blended = await semantic_retrieval.hybrid_semantic_scores(
        "大客户每月成交额",
        docs,
        embed_client=fake_embed_client,
        embed_model="text-embedding-v3",
        base_url="https://example.test/v1",
    )
    assert blended[0] > blended[1] and blended[0] > 0.6


def test_match_enum_anchors_dimension_synonyms_and_lifecycle():
    from app.modules.qa.ontology_subgraph import match_enum_anchors

    objects_by_id = {
        "order": {
            "id": "order",
            "name": "订单",
            "properties": [
                {"api": "region_code", "name": "大区", "type": "string"},
                {"api": "status", "name": "状态", "type": "string"},
            ],
            "lifecycle": {
                "field": "status",
                "states": [
                    {"key": "pending", "name": "待审批"},
                    {"key": "done", "name": "已完成"},
                ],
            },
        }
    }
    dim_enums = [
        {
            "dimId": "dim_region",
            "dimName": "大区",
            "objectType": "order",
            "objectName": "订单",
            "property": "region_code",
            "propertyName": "大区",
            "values": [
                {"code": "SH", "name": "上海大区", "synonyms": ["魔都", "沪区"]},
                {"code": "BJ", "name": "北京大区", "synonyms": ["京区"]},
            ],
        }
    ]
    anchors = match_enum_anchors("查一下魔都目前待审批的订单", dim_enums, objects_by_id)
    by_prop = {a["property"]: a for a in anchors}
    assert by_prop["region_code"]["value"] == "SH"
    assert by_prop["region_code"]["matchedTerm"] == "魔都"
    assert by_prop["status"]["value"] == "pending"
    assert by_prop["status"]["source"] == "lifecycle"


@pytest.mark.asyncio
async def test_auto_ontology_llm_native_tools_and_fallback():
    from app.modules.auto_ontology import llm as auto_llm

    client = auto_llm.DashScopeLLM.__new__(auto_llm.DashScopeLLM)
    client._key = ""
    client.model = "qwen-plus"
    client.fast_model = "qwen-flash"
    client.base_url = "https://example.test/v1"
    client.timeout_s = 30.0
    client._json_supported = True
    client._tools_supported = True
    client._client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=AsyncMock(
                    return_value=SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                finish_reason="tool_calls",
                                message=SimpleNamespace(
                                    content="",
                                    tool_calls=[
                                        SimpleNamespace(
                                            id="tc_1",
                                            function=SimpleNamespace(name="search", arguments='{"query":"订单"}'),
                                        )
                                    ],
                                ),
                            )
                        ]
                    )
                )
            )
        )
    )
    tools = build_conversation._build_authoring_tools(has_conversation=False)
    turn = await client.generate_with_tools([{"role": "user", "content": "查订单"}], tools)
    assert len(turn.tool_calls) == 1
    assert turn.tool_calls[0].name == "search"

    client._client.chat.completions.create = AsyncMock(
        side_effect=_status_error(400, {"param": "tools", "code": "unsupported_parameter", "message": "tools not supported"})
    )
    with pytest.raises(qa_llm.ToolsUnsupported):
        await client.generate_with_tools([{"role": "user", "content": "查订单"}], tools)
    assert client._tools_supported is False


def test_build_conversation_compact_preserves_tool_call_pairs():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "init"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "tc1", "type": "function", "function": {"name": "search", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "tc1", "content": "x" * 70000},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "tc2", "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "tc2", "content": "y" * 70000},
        {"role": "user", "content": "continue"},
    ]
    compacted = build_conversation._compact_authoring_messages(
        msgs,
        {("object", "order")},
        {("ds-1", "public", "orders")},
    )
    # Must never start the tail with an orphaned role="tool" message
    roles = [m.get("role") for m in compacted]
    assert roles[0] == "system" and roles[1] == "user"
    assert compacted[3]["role"] == "assistant"
    assert compacted[4]["role"] == "tool" and compacted[4]["tool_call_id"] == "tc2"
    for idx, msg in enumerate(compacted):
        if msg.get("role") == "tool":
            assert idx > 0 and compacted[idx - 1].get("role") in ("assistant", "tool")
            if compacted[idx - 1].get("role") == "assistant":
                assert compacted[idx - 1].get("tool_calls")


def test_native_tools_include_read_result_and_followup_guidance():
    tools = discovery_ai.build_native_tools(
        {"objects": [{"id": "order", "name": "订单", "properties": [{"api": "id", "name": "编号"}]}]}
    )
    names = {t["function"]["name"] for t in tools}
    assert "read_result" in names
    guide = discovery_ai.build_discovery_guide({"objects": [{"id": "order", "name": "订单"}]}, native_tools=True)
    assert "payload.conversation" in guide
    assert "payload.previousQuery" in guide


def test_stream_preview_sanitizes_secrets_and_partial_prefixes():
    assert discovery_answer._sanitize_stream_preview("正常回答内容") == "正常回答内容"
    assert discovery_answer._sanitize_stream_preview("密钥 sk-abc123456") == ""
    assert discovery_answer._sanitize_stream_preview("token rg_live_secret") == ""
    assert discovery_answer._sanitize_stream_preview("Authorization: Bearer xyz") == ""
    assert discovery_answer._sanitize_stream_preview("即将输出 rg_li") == "即将输出 "


def test_answer_table_record_prefer_rows_picks_last_across_multiple_queries():
    decision = discovery_answer.Reply(
        kind="answer",
        basis="data",
        text="已完成两次查询。",
        evidence=[1, 2],
        table_from=None,
        reset_context=False,
    )
    records = [
        {
            "tool": "query_objects",
            "arguments": {"objectType": "customer"},
            "result": {"rows": [{"id": "C1"}, {"id": "C2"}], "complete": True},
        },
        {
            "tool": "query_object_set",
            "arguments": {"expression": {"kind": "base", "objectType": "order"}},
            "result": {"rows": [{"id": "O1", "amount": 100}, {"id": "O2", "amount": 200}], "complete": True},
        },
    ]
    # Strict JSON mode without tableFrom keeps returning None on ambiguous multi-reads
    assert discovery_answer.answer_table_record("列出订单", decision, records, prefer_rows=False) is None
    # Native tool mode picks the final non-empty result instead of dropping the table
    picked = discovery_answer.answer_table_record("列出订单", decision, records, prefer_rows=True)
    assert picked is records[1]


def test_extract_expr_filter_target_handles_nested_object_set_ast():
    subgraph = {
        "relations": [{"id": "rel_order_customer", "from": "order", "to": "customer"}],
    }
    expr_inner = {
        "kind": "traverse",
        "relationId": "rel_order_customer",
        "direction": "reverse",
        "source": {
            "kind": "filter",
            "source": {"kind": "base", "objectType": "customer"},
            "filters": {"region_code": "华东"},
        },
    }
    obj, keys, kw = discovery_answer._extract_expr_filter_target(expr_inner, subgraph)
    assert obj == "customer"
    assert keys == ["region_code"]
    assert kw == ""

    expr_outer = {
        "kind": "filter",
        "source": {
            "kind": "traverse",
            "relationId": "rel_order_customer",
            "direction": "reverse",
            "source": {"kind": "base", "objectType": "customer"},
        },
        "filters": {"status": "待审批"},
    }
    obj2, keys2, _ = discovery_answer._extract_expr_filter_target(expr_outer, subgraph)
    assert obj2 == "order"
    assert keys2 == ["status"]


def test_model_value_embedding_model_and_graph_cache_invalidation():
    from app.modules.admin.model_settings import ModelValue
    from app.modules.qa import ontology_subgraph

    mv = ModelValue(
        provider="openai",
        model="qwen-plus",
        fast_model="  qwen-flash  ",
        embedding_model="  text-embedding-v3  ",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        timeout_sec=30.0,
        enabled=True,
        auth_mode="key",
    )
    assert mv.fast_model == "qwen-flash"
    assert mv.embedding_model == "text-embedding-v3"
    mv_blank = ModelValue(
        provider="openai",
        model="qwen-plus",
        fast_model="   ",
        embedding_model="",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        timeout_sec=30.0,
        enabled=True,
        auth_mode="key",
    )
    assert mv_blank.fast_model is None
    assert mv_blank.embedding_model is None

    ontology_subgraph._GRAPH_CACHE[(999991, 1, "sigA")] = (1.0, {"objects": {}})
    ontology_subgraph._GRAPH_CACHE[(999992, 1, "sigB")] = (1.0, {"objects": {}})
    try:
        ontology_subgraph.invalidate_ontology_graph(999991)
        assert (999991, 1, "sigA") not in ontology_subgraph._GRAPH_CACHE
        assert (999992, 1, "sigB") in ontology_subgraph._GRAPH_CACHE
    finally:
        ontology_subgraph._GRAPH_CACHE.pop((999991, 1, "sigA"), None)
        ontology_subgraph._GRAPH_CACHE.pop((999992, 1, "sigB"), None)


def test_llm_capability_fallback_cache_across_instances_and_clear():
    url = "https://cap-cache-test.invalid/v1"
    qa_llm.clear_capability_cache(url)
    try:
        qa_llm._mark_capability_unsupported(url, "legacy-model", "tools")
        inst = qa_llm.DashScopeLLM("k", "legacy-model", url, 15.0, fast_model="modern-fast")
        assert inst._tools_supported is False
        assert inst._json_supported is True
        fast = inst.fast_variant()
        assert fast.model == "modern-fast"
        assert fast._tools_supported is True

        qa_llm.clear_capability_cache(url)
        inst2 = qa_llm.DashScopeLLM("k", "legacy-model", url, 15.0)
        assert inst2._tools_supported is True
    finally:
        qa_llm.clear_capability_cache(url)


def test_parse_synonym_feedback_extracts_word_and_target():
    from app.modules.qa.router import _parse_synonym_feedback

    assert _parse_synonym_feedback("魔都 -> 上海大区", "查魔都订单") == ("魔都", "上海大区")
    assert _parse_synonym_feedback("大客=重点客户", "查大客销售额") == ("大客", "重点客户")
    assert _parse_synonym_feedback("复购客", "查复购客人数") == ("复购客", None)
    assert _parse_synonym_feedback("   ", "查魔都订单") == ("查魔都订单", None)
