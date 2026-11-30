"""Capability-pruned prompting, OpenAI-compatible native tools, deterministic argument normalization, and self-repair diagnostics for ontology QA."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from typing import Any

from app.modules.qa.llm import extract_json_object_text

CONTINUABLE_READS = frozenset({"query_objects", "query_interface", "query_metric", "query_relation", "query_object_set"})

DATA_TOOLS = frozenset(
    {
        "query_objects",
        "query_object_set",
        "query_object_timeline",
        "simulate_action_what_if",
        "query_relation",
        "query_interface",
        "query_metric",
        "evaluate_metric_system",
        "recommend_metric_system",
        "query_plan",
        "invoke_function",
        "submit_function",
        "inspect_action",
        "evaluate_condition",
        "read_condition_facts",
        "fetch_connector",
        "query_knowledge_graph",
        "query_timeseries",
    }
)

_CAPABILITY_KIND_LABELS = {
    "compute": "确定性计算",
    "predict": "预测评分模型",
    "optimize": "运筹优化",
    "extract": "信息抽取",
    "classify": "分类诊断",
    "semantic": "AI语义推理",
    "logic_flow": "多步逻辑流",
    "action_logic": "动作推演",
}

_EXEC_PROFILE_LABELS = {
    "fast_sync": "极速同步",
    "llm_sync": "语义推理",
    "heavy_async": "长算力异步",
}


def capability_flags(subgraph: dict[str, Any] | None) -> dict[str, bool]:
    """Compute which ontology tool families are actually applicable for the authorized subgraph."""
    if not isinstance(subgraph, dict):
        return {
            "objects": True,
            "relations": True,
            "metrics": True,
            "functions": True,
            "conditions": True,
            "interfaces": True,
            "actions": True,
            "discovery": True,
            "connectors": False,
            "knowledge_graphs": False,
            "timeseries": False,
        }
    return {
        "objects": bool(subgraph.get("objects")),
        "relations": bool(subgraph.get("relations")),
        "metrics": bool(subgraph.get("metrics")),
        "functions": bool(subgraph.get("functions")),
        "conditions": bool(subgraph.get("conditions")),
        "interfaces": bool(subgraph.get("interfaces")),
        "actions": bool(subgraph.get("actions")),
        "discovery": bool(subgraph.get("otherVisibleObjects")) or not bool(subgraph.get("objects")),
        "connectors": bool(subgraph.get("connectors")),
        "knowledge_graphs": bool(subgraph.get("knowledgeGraphs")),
        "timeseries": bool(subgraph.get("timeseriesSources")),
    }


def _safe_fn_tool_name(fn: dict[str, Any], used: set[str]) -> str:
    raw = str(fn.get("apiName") or fn.get("id") or "func").strip().lower()
    cleaned = re.sub(r"[^a-z0-9_-]+", "_", raw).strip("_") or "func"
    base = f"fn_{cleaned}"[:56]
    cand = base
    suffix = 2
    while cand in used:
        cand = f"{base[:52]}_{suffix}"
        suffix += 1
    used.add(cand)
    return cand


def dynamic_function_tool_map(subgraph: dict[str, Any] | None, *, max_tools: int = 6) -> dict[str, dict[str, Any]]:
    """Map dynamically exposed typed function tool names (`fn_*`) to Top-K published AI-eligible functions."""
    if not isinstance(subgraph, dict):
        return {}
    fns = [
        fn
        for fn in (subgraph.get("functions") or [])
        if isinstance(fn, dict)
        and fn.get("id")
        and fn.get("version") is not None
    ]
    if not fns:
        return {}
    used: set[str] = set(DATA_TOOLS) | {
        "search_resources",
        "explore_ontology",
        "read_definition",
        "inspect_readiness",
        "navigation_catalog",
        "read_result",
        "ask_clarification",
    }
    mapping: dict[str, dict[str, Any]] = {}
    for fn in fns[:max_tools]:
        tname = _safe_fn_tool_name(fn, used)
        mapping[tname] = fn
    return mapping


def _function_tool_parameters(fn: dict[str, Any]) -> dict[str, Any]:
    schema = fn.get("inputSchema")
    if isinstance(schema, dict) and schema.get("type") == "object" and isinstance(schema.get("properties"), dict):
        out: dict[str, Any] = {
            "type": "object",
            "properties": deepcopy(schema["properties"]),
        }
        if isinstance(schema.get("required"), list) and schema["required"]:
            out["required"] = list(schema["required"])
        return out
    props: dict[str, Any] = {}
    required: list[str] = []
    for inp in fn.get("inputs") or []:
        if not isinstance(inp, dict) or not inp.get("name"):
            continue
        pname = str(inp["name"])
        raw_t = str(inp.get("type") or "string").lower()
        jtype = "string"
        if raw_t in ("int", "integer"):
            jtype = "integer"
        elif raw_t in ("float", "number", "decimal"):
            jtype = "number"
        elif raw_t in ("bool", "boolean"):
            jtype = "boolean"
        elif raw_t.startswith("list") or raw_t.startswith("array"):
            jtype = "array"
        elif raw_t.startswith("dict") or raw_t == "object":
            jtype = "object"
        p_schema: dict[str, Any] = {"type": jtype}
        desc_parts = [str(inp.get("desc") or "").strip()]
        if inp.get("objectType"):
            desc_parts.append(f"关联对象类型：{inp['objectType']}")
        desc = "；".join(p for p in desc_parts if p)
        if desc:
            p_schema["description"] = desc
        if isinstance(inp.get("enum"), list) and inp["enum"]:
            p_schema["enum"] = inp["enum"]
        props[pname] = p_schema
        if inp.get("required"):
            required.append(pname)
    out = {"type": "object", "properties": props}
    if required:
        out["required"] = required
    return out


def build_discovery_guide(subgraph: dict[str, Any] | None, *, native_tools: bool = False) -> str:
    """Build a compact, capability-pruned system prompt so models only see tools relevant to this workspace."""
    flags = capability_flags(subgraph)
    header = (
        "你是仁谷本体原生业务助手（Ontology-Native AI），完全基于当前本体的已发布对象图谱与受控能力推理。"
        "payload.conversation 与前序对话消息记录本会话历史问答，用于理解上下文指代、承接上一轮助手主动给出的下一步建议及回顾用户自述事实；"
        "它们不代表当前最新业务数据或操作授权，涉及业务数据时须通过本轮只读工具重新查证。"
        "linkedTaskRequest 是同一会话关联目标的历史用户原话和状态，仅供解释指代、复述约定；它不代表本轮操作授权，也不证明当前业务数据。"
        "payload.previousQuery 与 priorQueryRefs 只提供历史查询条件。工具返回 evidenceOrigin=current_turn 代表本轮实际执行；如果沿用旧条件重新读取，请按本轮结果说明。"
    )
    if native_tools:
        protocol = (
            "需要业务数据、统计、指标、函数、条件核验、外部实时信息、知识图谱、时序监测或动作检查时，直接通过工具调用获取真实证据（支持单轮并行调用多个只读工具，并支持按证据结果自主多步深入验证）；"
            "每次调用工具时，可在同轮 content 中用 1～2 句简洁自然中文交代本步推理动机与核查意图；"
            "业务条件不明确时调用 ask_clarification；拿齐证据或仅解释本体定义时直接输出自然中文回答。"
        )
    else:
        protocol = (
            "严格只输出一个合法JSON对象，仅允许以下3种顶层结构之一：\n"
            'A) 单工具调用：{"kind":"tool","name":"工具名","arguments":{...},"context":{"mode":"new"}}\n'
            'B) 批量工具调用（推荐，最多6项）：{"kind":"tools","calls":[{"name":"工具名","arguments":{...},"context":{"mode":"new"}}]}\n'
            'C) 最终回复或澄清：{"kind":"answer"|"clarify","basis":"data"|"definition"|"context"|"knowledge","evidence":[1,2],"tableFrom":null,"resetContext":false,"text":"结论与依据"}。先输出上述元数据，正文 text 放在最后，字段均只出现一次。'
        )

    tool_lines: list[str] = []
    if not native_tools:
        if flags["objects"]:
            tool_lines.append(
                '- query_objects: arguments={"objectType":"对象id","kw":"","fields":["属性api"],"filters":{"属性api":"值" 或 {"op":"eq|ne|gt|gte|lt|lte|in|notIn|isNull|notNull","value":...}},"objectIds":["主键"],"page":1,"size":50,"sort":"-属性api","groupBy":[],"aggregates":[{"field":"属性api","op":"count|countDistinct|sum|min|max|avg","name":"value"}]}；须带 context={"mode":"new"}（续问用 {"mode":"continue","turnId":"...","readIndex":1,"replace":["page"],"remove":[]}）。'
            )
            tool_lines.append(
                '- query_object_set（跨关系筛选、多跳遍历、集合交并差、跨关系分组统计及 asOf 历史回放，无200行截断）: arguments={"expression":<Expr>,"fields":[],"groupBy":[],"aggregates":[],"sort":null,"page":1,"size":50,"asOf":null}；<Expr>支持 base{objectType} / interface{interfaceId} / filter{source,filters,kw,objectIds} / traverse{source,relationId,direction,recursive,maxHops} / union|intersect|subtract{left,right}。'
            )
            tool_lines.append(
                '- query_object_timeline（查实例变更前后对比、写回单号或获取历史回放时点 beforeAsOf/afterAsOf）: arguments={"objectType":"对象id","objectId":"可选主键值","limit":20}。'
            )
            tool_lines.append(
                '- inspect_readiness: arguments={"objectType":"对象id","fields":[]}（当对象 dataReady=false 或缺少所需字段映射/主键时定位工程缺口）。'
            )
        if flags["relations"]:
            tool_lines.append(
                '- query_relation: arguments={"id":"关系id","mode":"navigate","objectType":"起点对象id","objectIds":["主键"],"sourceFilters":{},"direction":"forward"|"reverse","fields":[],"page":1,"relatedPage":1}；须带 context。优先参考 ontologySubgraph.navigationPaths（支持常规关系与动态索引/时序路径指针关系）。'
            )
        if flags["metrics"]:
            tool_lines.append(
                '- query_metric: arguments={"id":"指标id","version":"固定版本","input":{"snapshot":true,"groupBy":[],"filters":{}}}（查快照用 snapshot=true 且不传 days/period/at；查趋势用 snapshot=false, days=30, period="day|week|month"，filters 为 {"维度api":["值"]}）。'
            )
            tool_lines.append(
                '- evaluate_metric_system（批量计算并返回交互式指标树/指标网络/全局指标容器拓扑）: arguments={"mode":"tree"|"network"|"container_map","rootMetricCode":null,"containerCodes":[],"filters":{},"period":null,"days":null}。'
            )
        if flags["metrics"] or flags["objects"]:
            tool_lines.append(
                '- recommend_metric_system（基于当前本体对象与指标结构化推荐指标树与容器体系）: arguments={"goal":"分析目标或经营诉求"}。'
            )
        if flags["functions"]:
            tool_lines.append(
                '- invoke_function: arguments={"id":"函数id","version":"固定版本","input":{按函数inputSchema传参}}。'
            )
            tool_lines.append(
                '- submit_function（提交异步长算力函数 remote_job 任务并返回可追踪回执卡片）: arguments={"id":"函数id","version":"固定版本","input":{按函数inputSchema传参}}。'
            )
            for fn_tool_name, fn_meta in dynamic_function_tool_map(subgraph).items():
                cap_label = _CAPABILITY_KIND_LABELS.get(str(fn_meta.get("capabilityKind") or "compute"), "本体函数")
                mode_tag = "异步长算力" if fn_meta.get("runtimeMode") == "remote_job" else _EXEC_PROFILE_LABELS.get(str(fn_meta.get("executionProfile") or "fast_sync"), "同步")
                p_schema = _function_tool_parameters(fn_meta)
                p_keys = list((p_schema.get("properties") or {}).keys())[:10]
                hint = f"（{fn_meta['aiUsageHint'][:80]}）" if fn_meta.get("aiUsageHint") else ""
                tool_lines.append(
                    f'- {fn_tool_name}（[{cap_label}·{mode_tag}] {fn_meta.get("name") or fn_meta["id"]}{hint}）: arguments={{{", ".join(json.dumps(k, ensure_ascii=False) + ":..." for k in p_keys)}}}。'
                )
        if flags["interfaces"]:
            tool_lines.append(
                '- query_interface: arguments={"id":"接口id","version":1,"input":{"filters":[],"groupBy":[],"aggregates":[],"page":1,"size":50}}。'
            )
        if flags["conditions"]:
            tool_lines.append(
                '- evaluate_condition: arguments={"id":"条件id","version":1,"objectId":"对象主键值"}；read_condition_facts: arguments={"id":"条件id","after":null,"size":50}。'
            )
        if flags["actions"]:
            tool_lines.append(
                '- inspect_action: arguments={"id":"动作id","version":"固定版本","objectType":"目标对象id","objectId":"主键值","params":{}}（只读检查前置条件与预计效果，不执行写入）。'
            )
            tool_lines.append(
                '- simulate_action_what_if: arguments={"actionId":"动作id","objectId":"主键值或null","params":{},"outcome":"可选的已发布情景名称"}。报告通过或拒绝、已核验变化、合同预测和未知项；不把预演当成已执行。'
            )
        if flags["connectors"]:
            tool_lines.append(
                '- fetch_connector（只读获取外部 HTTP/MCP/MQ 实时上下文）: arguments={"sysCode":"连接器编码","opCode":"只读操作编码","inputs":{...},"bypassCache":false}。'
            )
        if flags["knowledge_graphs"]:
            tool_lines.append(
                '- query_knowledge_graph（参数化只读外部知识图谱检索）: arguments={"sysCode":"知识图谱编码","opCode":"查询模板编码","inputs":{...}}。'
            )
        if flags["timeseries"]:
            tool_lines.append(
                '- query_timeseries（IoTDB 受控只读时序查询）: arguments={"datasourceCode":"数据源编码","pathOrTable":"路径或表名","measurements":[],"mode":"latest|aggregate|downsample|raw_points","agg":"AVG","startTime":null,"endTime":null,"interval":null,"limit":200}。'
            )
        if flags["discovery"]:
            tool_lines.append(
                '- search_resources / explore_ontology / read_definition: 仅在所需对象或能力不在 ontologySubgraph 时调用（read_definition arguments={"kind":"objects|relations|metrics|functions|actions|conditions|interfaces","id":"编号"}）。'
            )
        else:
            tool_lines.append(
                "- 当前可见对象及能力已全部预载在 ontologySubgraph 中，直接调用数据/计算工具，无需重复调用 search_resources 或 read_definition。"
            )

    rules = [
        "1. 优先复用 ontologySubgraph 已锚定的对象、属性、关系、指标、函数、条件、动作、entityAnchors（实库实体锚点）与 enumAnchors/enumValues（码表/生命周期枚举精准取值），直接用于精确过滤，无需盲猜。",
        "2. 用户指定字段或统计口径时，一次取齐所需证据，按提问顺序给出结果及影响解读的限制。普通明细查询只展示所问字段。复杂归因、多跳排障和跨源联查可以分步查证；缺字段或来源时调 inspect_readiness 定位缺口。",
        "3. 按指定主键精确查询且来源完整时，0 条是有效结果。其他筛选若返回 0 条并附有 filterHints，可核对名称与编码；保持用户指定的范围。",
        "4. 相对时间表述严格按 payload.timeAnchor 换算为明确日期区间；timeAnchor.frozen=true 时严守原提问日边界。若 payload 含 correctionDirective（用户精准纠偏指令），须优先按用户修正意见调整对应步骤口径并重新查证。",
        "5. 优先对照 glossary、synonyms、phraseMappings、enumAnchors、certifiedReferences 和 preferredPaths；指标和函数调对应工具。判断业务条件是否命中须有当前对象及对应版本的有效核验依据；普通取数问题不用主动做条件诊断或推荐动作。交代影响结论的外部来源。",
        "6. 正文一律使用自然中文业务名称，严禁在面向用户的正文中夹杂底层英文 API 编码或内部 JSON 键名（业务单号除外）；短段落组织，分组统计先交代总量再解释关键差异，禁止编造行。需要真实写入时引导使用审批/自动模式。",
    ]
    if native_tools:
        rules.append(
            "7. 多轮追问或简短承接（如“列出清单”“继续查”“看详情”或接受上一轮助手给出的下一步建议）时，优先结合前序对话消息与 payload.conversation 中已明确的主题、对象范围与上一轮建议，直接调用只读工具查证并回答，切忌忽略上下文重复调用 ask_clarification 反问。"
            "需沿用历史查询范围、追加条件或翻页时，参考 payload.previousQuery 或从 priorQueryRefs 选择对应轮次和读取序号，"
            "在该查询工具的 queryContext 传 mode=continue、turnId、readIndex。只提供本轮变化的参数，用 replace/remove 声明变动路径。"
            "服务端继承完整筛选、主键范围和时点。同一会话换对象或独立新问直接发起新查询。"
        )
    else:
        rules.append(
            '7. 多轮追问或简短承接上一轮助手建议时，优先结合前序对话与 payload.conversation 中已明确的主题和对象直接查证，不要忽略上下文重复澄清。'
            'basis="data" 须在 evidence 引用本轮实际查询/计算序号（1起）；分组统计/对比/趋势/明细用 tableFrom 指向最直接的证据（界面另展真实表格，正文无需重复制表），单一数值 tableFrom 取 null。'
            '沿用既有范围时，参考 payload.previousQuery 或用 priorQueryRefs 中的 turnId 和 readIndex 填写工具调用的 context；只在 replace/remove 声明本轮实际改动。'
        )

    parts = [header, protocol]
    if tool_lines:
        parts.append("【可用工具契约】\n" + "\n".join(tool_lines))
    parts.append("【本体图谱推理准则】\n" + "\n".join(rules))
    return "\n\n".join(parts)


def build_native_tools(subgraph: dict[str, Any] | None, *, read_context_schema=None) -> list[dict[str, Any]]:
    """Build OpenAI-compatible function tool definitions dynamically pruned to the active workspace."""
    flags = capability_flags(subgraph)

    def _fn(name: str, description: str, properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
        if read_context_schema and name in CONTINUABLE_READS:
            properties = {**properties, "queryContext": read_context_schema}
        schema: dict[str, Any] = {"type": "object", "properties": properties}
        if required and read_context_schema and name in CONTINUABLE_READS:
            description += " 新查询必填：" + "、".join(required) + "。续问可通过 queryContext 继承。"
        elif required:
            schema["required"] = required
        return {"type": "function", "function": {"name": name, "description": description, "parameters": schema}}

    tools: list[dict[str, Any]] = []
    if flags["objects"]:
        tools.append(
            _fn(
                "query_objects",
                "查询单个本体对象的受控记录、筛选、排序、分页或单对象分组聚合统计。",
                {
                    "objectType": {"type": "string", "description": "对象类型编号（id）"},
                    "kw": {"type": "string", "description": "可选全文检索关键词"},
                    "fields": {"type": "array", "items": {"type": "string"}, "description": "需要返回的属性 api 列表"},
                    "filters": {"type": "object", "description": "按属性 api 精确过滤，值可为标量或 {op, value}"},
                    "objectIds": {"type": "array", "items": {"type": "string"}, "description": "精确对象主键列表"},
                    "page": {"type": "integer", "minimum": 1},
                    "size": {"type": "integer", "minimum": 1, "maximum": 200},
                    "sort": {"type": "string", "description": "排序属性 api，降序加负号前缀如 -amount"},
                    "groupBy": {"type": "array", "items": {"type": "string"}, "description": "分组属性 api 列表"},
                    "aggregates": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "field": {"type": "string"},
                                "op": {"type": "string", "enum": ["count", "countDistinct", "sum", "min", "max", "avg"]},
                                "name": {"type": "string"},
                            },
                            "required": ["op"],
                        },
                    },
                },
                ["objectType"],
            )
        )
        tools.append(
            _fn(
                "query_object_set",
                "通过对象集代数表达式执行跨关系筛选、多跳遍历、集合交并差、跨关系分组统计及 asOf 双时态历史回放。",
                {
                    "expression": {"type": "object", "description": "ObjectSetExpr（base/interface/filter/traverse/union/intersect/subtract）"},
                    "fields": {"type": "array", "items": {"type": "string"}},
                    "groupBy": {"type": "array", "items": {"type": "string"}},
                    "aggregates": {"type": "array", "items": {"type": "object"}},
                    "sort": {"type": ["string", "null"]},
                    "page": {"type": "integer", "minimum": 1},
                    "size": {"type": "integer", "minimum": 1, "maximum": 200},
                    "asOf": {"type": ["string", "null"], "description": "可选 ISO8601 带时区历史回放时间点"},
                },
                ["expression"],
            )
        )
        tools.append(
            _fn(
                "query_object_timeline",
                "查询对象的双时态变更账本、修改前后值对比与写回单号。",
                {
                    "objectType": {"type": "string"},
                    "objectId": {"type": ["string", "null"]},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 60},
                },
                ["objectType"],
            )
        )
        tools.append(
            _fn(
                "inspect_readiness",
                "诊断对象主键、发布状态、属性映射与读取来源的工程就绪缺口。",
                {
                    "objectType": {"type": "string"},
                    "fields": {"type": "array", "items": {"type": "string"}},
                },
                ["objectType"],
            )
        )
    if flags["relations"]:
        tools.append(
            _fn(
                "query_relation",
                "沿已发布关系类型从起点对象导航查询关联目标对象记录。",
                {
                    "id": {"type": "string", "description": "关系类型编号"},
                    "mode": {"type": "string", "enum": ["navigate"]},
                    "objectType": {"type": "string", "description": "起点对象编号"},
                    "objectIds": {"type": "array", "items": {"type": "string"}},
                    "sourceFilters": {"type": "object"},
                    "sourceFields": {"type": "array", "items": {"type": "string"}, "description": "普通关联中需随目标一并返回的起点属性"},
                    "direction": {"type": "string", "enum": ["forward", "reverse"]},
                    "fields": {"type": "array", "items": {"type": "string"}},
                    "page": {"type": "integer", "minimum": 1},
                    "relatedPage": {"type": "integer", "minimum": 1},
                },
                ["id", "objectType"],
            )
        )
    if flags["metrics"]:
        tools.append(
            _fn(
                "query_metric",
                "按已发布固定版本执行本体指标计算（快照总值、维度分组或时序趋势）。",
                {
                    "id": {"type": "string", "description": "指标编号"},
                    "version": {"type": "string", "description": "已发布版本号，如 v1"},
                    "input": {
                        "type": "object",
                        "description": "快照用 {snapshot:true, groupBy:[], filters:{}}；趋势用 {snapshot:false, days:30, period:'day'|'week'|'month', groupBy:[], filters:{}}",
                    },
                },
                ["id"],
            )
        )
        tools.append(
            _fn(
                "evaluate_metric_system",
                "批量实时评估当前本体的指标树、指标影响网络或全局指标容器拓扑，并在回答中直接渲染交互式指标图谱可视化卡片。",
                {
                    "mode": {
                        "type": "string",
                        "enum": ["tree", "network", "container_map"],
                        "description": "可视化与评估模式：tree（指标拆解树）、network（指标影响网络）或 container_map（全局指标容器拓扑）",
                    },
                    "rootMetricCode": {"type": ["string", "null"], "description": "可选根指标编码（tree/network 模式聚焦起点）"},
                    "containerCodes": {"type": "array", "items": {"type": "string"}, "description": "可选仅评估的指标容器编码列表"},
                    "filters": {"type": "object", "description": "可选公共维度筛选条件"},
                    "period": {"type": ["string", "null"], "description": "可选周期，如 day/week/month/7d/30d"},
                    "days": {"type": ["integer", "null"], "minimum": 1, "maximum": 93},
                },
                ["mode"],
            )
        )
    if flags["metrics"] or flags["objects"]:
        tools.append(
            _fn(
                "recommend_metric_system",
                "结合当前本体已发布对象类型、数值属性与现有指标，为业务分析目标结构化推荐指标拆解树与指标容器体系。",
                {
                    "goal": {"type": "string", "description": "需要构建指标体系的业务目标或分析主题"},
                },
                ["goal"],
            )
        )
    if flags["functions"]:
        tools.append(
            _fn(
                "invoke_function",
                "按已发布固定版本同步调用本体计算函数或 AI 语义函数。",
                {
                    "id": {"type": "string"},
                    "version": {"type": "string"},
                    "input": {"type": "object"},
                },
                ["id", "input"],
            )
        )
        tools.append(
            _fn(
                "submit_function",
                "按已发布固定版本提交异步长算力计算函数（runtimeMode=remote_job）任务，返回持久任务编号与可追踪状态卡片。",
                {
                    "id": {"type": "string", "description": "函数编号"},
                    "version": {"type": "string", "description": "已发布固定版本号"},
                    "input": {"type": "object", "description": "按函数 inputSchema 传入的结构化入参"},
                },
                ["id", "input"],
            )
        )
        # Wave 3 WP-FM5: Expose Top-K published AI-eligible functions directly as strongly-typed tools
        for fn_tool_name, fn_meta in dynamic_function_tool_map(subgraph).items():
            cap_label = _CAPABILITY_KIND_LABELS.get(str(fn_meta.get("capabilityKind") or "compute"), "本体函数")
            prof_label = (
                "异步长算力任务"
                if fn_meta.get("runtimeMode") == "remote_job"
                else _EXEC_PROFILE_LABELS.get(str(fn_meta.get("executionProfile") or "fast_sync"), "同步")
            )
            desc_parts = [f"[{cap_label} · {prof_label}] {fn_meta.get('name') or fn_meta['id']}"]
            if fn_meta.get("description"):
                desc_parts.append(str(fn_meta["description"])[:120])
            if fn_meta.get("aiUsageHint"):
                desc_parts.append(f"适用时机：{str(fn_meta['aiUsageHint'])[:140]}")
            bound_objs = fn_meta.get("boundObjectTypes") or fn_meta.get("objectTypes") or []
            if bound_objs:
                desc_parts.append(f"关联对象：{'、'.join(str(x) for x in bound_objs[:4])}")
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": fn_tool_name,
                        "description": "；".join(desc_parts),
                        "parameters": _function_tool_parameters(fn_meta),
                    },
                }
            )
    if flags["interfaces"]:
        tools.append(
            _fn(
                "query_interface",
                "跨实现同一对象接口的多个对象类型执行统一搜索、排序与聚合。",
                {
                    "id": {"type": "string"},
                    "version": {"type": ["integer", "string"]},
                    "input": {"type": "object"},
                },
                ["id"],
            )
        )
    if flags["conditions"]:
        tools.append(
            _fn(
                "evaluate_condition",
                "对指定对象实例按已发布版本实时核验业务条件真假。",
                {
                    "id": {"type": "string"},
                    "version": {"type": "integer"},
                    "objectId": {"type": "string"},
                },
                ["id", "objectId"],
            )
        )
        tools.append(
            _fn(
                "read_condition_facts",
                "分页读取持续维护的业务条件事实记录。",
                {
                    "id": {"type": "string"},
                    "after": {"type": ["string", "null"]},
                    "size": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                ["id"],
            )
        )
    if flags["actions"]:
        tools.append(
            _fn(
                "inspect_action",
                "只读核验动作前置提交条件与预计字段效果，不执行写入。",
                {
                    "id": {"type": "string"},
                    "version": {"type": "string"},
                    "objectType": {"type": "string"},
                    "objectId": {"type": ["string", "null"]},
                    "params": {"type": "object"},
                },
                ["id"],
            )
        )
        tools.append(
            _fn(
                "simulate_action_what_if",
                "用当前基线预演已发布动作。说明对象、关系、指标和规则变化，区分本地实算、合同预测和未知，预演不会提交动作。",
                {
                    "actionId": {"type": "string"},
                    "objectId": {"type": ["string", "null"]},
                    "actionVersion": {"type": "string", "description": "可选的已发布动作版本"},
                    "outcome": {"type": "string", "description": "可选的已发布合同情景名称；省略时采用默认情景"},
                    "params": {"type": "object"},
                },
                ["actionId"],
            )
        )
    if flags.get("connectors"):
        tools.append(
            _fn(
                "fetch_connector",
                "只读调用已启用的外部系统/MCP/消息队列连接器（purpose=fetch），获取实时外部信息以辅助本体推理。",
                {
                    "sysCode": {"type": "string", "description": "外部连接器编码（见 ontologySubgraph.connectors）"},
                    "opCode": {"type": "string", "description": "只读操作编码"},
                    "inputs": {"type": "object", "description": "按操作 inputSchema 传入的结构化入参"},
                    "bypassCache": {"type": "boolean", "description": "是否绕过短 TTL 只读缓存"},
                },
                ["sysCode", "opCode"],
            )
        )
    if flags.get("knowledge_graphs"):
        tools.append(
            _fn(
                "query_knowledge_graph",
                "执行外部知识图谱（Cypher/nGQL/SPARQL/GraphRAG）已注册的只读参数化检索模板，返回实体节点、关系边与根因路径。",
                {
                    "sysCode": {"type": "string", "description": "知识图谱连接器编码（见 ontologySubgraph.knowledgeGraphs）"},
                    "opCode": {"type": "string", "description": "只读图谱查询模板编码"},
                    "inputs": {"type": "object", "description": "模板绑定参数（可含 maxHops、limit 等）"},
                },
                ["sysCode", "opCode"],
            )
        )
    if flags.get("timeseries"):
        tools.append(
            _fn(
                "query_timeseries",
                "对已接入的 Apache IoTDB 时序数据源执行受控只读查询（最新值 latest、区间聚合 aggregate、降采样 downsample 或明细 raw_points）。",
                {
                    "datasourceCode": {"type": "string", "description": "IoTDB 数据源编码（见 ontologySubgraph.timeseriesSources）"},
                    "pathOrTable": {"type": "string", "description": "树模型设备路径（如 root.plant1.d1）或表模型表名"},
                    "measurements": {"type": "array", "items": {"type": "string"}, "description": "可选测点/列名称列表"},
                    "mode": {"type": "string", "enum": ["latest", "aggregate", "downsample", "raw_points"]},
                    "agg": {"type": "string", "description": "聚合算子，如 AVG、MAX_VALUE、MIN_VALUE、SUM、COUNT"},
                    "startTime": {"type": ["string", "null"], "description": "ISO8601 开始时间"},
                    "endTime": {"type": ["string", "null"], "description": "ISO8601 结束时间"},
                    "interval": {"type": ["string", "null"], "description": "降采样窗口，如 5m、1h"},
                    "tagFilters": {"type": "object", "description": "表模型标签等值过滤"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 2000},
                },
                ["datasourceCode", "pathOrTable"],
            )
        )
    if flags["discovery"]:
        tools.append(
            _fn(
                "search_resources",
                "按关键词搜索当前工作空间中未预载到子图的其他已发布对象或能力。",
                {
                    "query": {"type": "string"},
                    "kind": {
                        "type": "string",
                        "enum": ["objects", "relations", "metrics", "functions", "actions", "conditions", "interfaces"],
                    },
                    "cursor": {"type": ["string", "null"]},
                },
                ["query"],
            )
        )
        tools.append(
            _fn(
                "explore_ontology",
                "探索指定对象类型的相邻关系与挂载能力。",
                {"objectType": {"type": "string"}},
                ["objectType"],
            )
        )
        tools.append(
            _fn(
                "read_definition",
                "读取未预载到子图的能力详细定义。",
                {
                    "kind": {
                        "type": "string",
                        "enum": ["objects", "relations", "metrics", "functions", "actions", "conditions", "interfaces"],
                    },
                    "id": {"type": "string"},
                },
                ["kind", "id"],
            )
        )
    tools.append(
        _fn(
            "read_result",
            "按证据序号回看本轮早期已读取的完整结果（仅在早期工具结果因长度被压缩后按需调用）。",
            {
                "index": {"type": "integer", "minimum": 1, "description": "证据序号（从 1 开始）"},
                "offset": {"type": "integer", "minimum": 0},
            },
        )
    )
    tools.append(
        _fn(
            "ask_clarification",
            "仅当结合当前问题与前序对话上下文（前序问答消息及 payload.conversation）后，仍缺少必要业务条件或存在无法消歧的多义口径时调用；若用户是在简短承接上一轮助手给出的明确建议或延续当前已明确主题，禁止调用本工具，应直接查询回答。",
            {
                "text": {"type": "string", "description": "面向用户的简洁中文澄清说明"},
            },
            ["text"],
        )
    )
    return tools


def _object_lookup(subgraph: dict[str, Any] | None) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    if not isinstance(subgraph, dict):
        return {}, {}
    by_id: dict[str, dict[str, Any]] = {}
    name_counts: dict[str, list[str]] = {}
    for obj in subgraph.get("objects") or []:
        if not isinstance(obj, dict) or not obj.get("id"):
            continue
        oid = str(obj["id"])
        by_id[oid] = obj
        if obj.get("name"):
            name_counts.setdefault(str(obj["name"]).strip().lower(), []).append(oid)
    unique_names = {name: ids[0] for name, ids in name_counts.items() if len(ids) == 1}
    return by_id, unique_names


def _prop_name_map(obj: dict[str, Any] | None) -> dict[str, str]:
    if not isinstance(obj, dict):
        return {}
    apis = {str(p["api"]) for p in obj.get("properties") or [] if isinstance(p, dict) and p.get("api")}
    name_counts: dict[str, list[str]] = {}
    for p in obj.get("properties") or []:
        if not isinstance(p, dict) or not p.get("api"):
            continue
        api = str(p["api"])
        name = str(p.get("name") or "").strip()
        if name and name not in apis:
            name_counts.setdefault(name.lower(), []).append(api)
    return {name: matched[0] for name, matched in name_counts.items() if len(matched) == 1}


def _resolve_prop(field: Any, prop_map: dict[str, str]) -> Any:
    if not isinstance(field, str) or not field.strip():
        return field
    raw = field.strip()
    return prop_map.get(raw.lower(), raw)


def _resolve_cap_id_and_version(
    items: list[dict[str, Any]],
    raw_id: Any,
    raw_version: Any,
    *,
    int_version: bool = False,
) -> tuple[Any, Any]:
    if not items:
        return raw_id, raw_version
    by_id = {str(item["id"]): item for item in items if isinstance(item, dict) and item.get("id")}
    resolved_id = raw_id
    if isinstance(raw_id, str) and raw_id not in by_id:
        matches = [
            str(item["id"])
            for item in items
            if isinstance(item, dict) and str(item.get("name") or "").strip().lower() == raw_id.strip().lower()
        ]
        if len(matches) == 1:
            resolved_id = matches[0]
    resolved_version = raw_version
    if resolved_id in by_id and (resolved_version is None or resolved_version == ""):
        cand = by_id[resolved_id].get("version")
        if cand is not None and cand != "":
            resolved_version = cand
    if int_version and isinstance(resolved_version, str):
        m = re.fullmatch(r"v?(\d+)", resolved_version.strip(), re.I)
        if m:
            resolved_version = int(m.group(1))
    return resolved_id, resolved_version


def _relation_lookup(subgraph: dict[str, Any] | None) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    if not isinstance(subgraph, dict):
        return {}, {}
    by_id: dict[str, dict[str, Any]] = {}
    name_counts: dict[str, list[str]] = {}
    for rel in subgraph.get("relations") or []:
        if not isinstance(rel, dict) or not rel.get("id"):
            continue
        rid = str(rel["id"])
        by_id[rid] = rel
        if rel.get("name"):
            name_counts.setdefault(str(rel["name"]).strip().lower(), []).append(rid)
    unique_names = {name: ids[0] for name, ids in name_counts.items() if len(ids) == 1}
    return by_id, unique_names


def _normalize_object_set_expr(
    expr: Any,
    objects_by_id: dict[str, dict[str, Any]],
    obj_names: dict[str, str],
    rels_by_id: dict[str, dict[str, Any]],
    rel_names: dict[str, str],
    ifaces: list[dict[str, Any]],
    *,
    depth: int = 0,
) -> tuple[Any, str | None]:
    """Recursively normalize ObjectSetExpr aliases, Chinese names, and infer the terminal object type."""
    if not isinstance(expr, dict) or depth > 10:
        return expr, None
    node = deepcopy(expr)
    kind = node.get("kind")

    if kind == "base":
        if "object_type" in node and "objectType" not in node:
            node["objectType"] = node.pop("object_type")
        oid = node.get("objectType")
        if isinstance(oid, str) and oid not in objects_by_id:
            oid = obj_names.get(oid.strip().lower(), oid)
            node["objectType"] = oid
        return node, oid if isinstance(oid, str) else None

    if kind == "interface":
        if "interface_id" in node and "interfaceId" not in node:
            node["interfaceId"] = node.pop("interface_id")
        if isinstance(node.get("interfaceId"), str):
            rid, _ = _resolve_cap_id_and_version(ifaces, node["interfaceId"], None)
            node["interfaceId"] = rid
        return node, None

    if kind == "filter":
        for alias, canonical in (("filter", "filters"), ("object_ids", "objectIds")):
            if alias in node and canonical not in node:
                node[canonical] = node.pop(alias)
            elif alias in node:
                node.pop(alias)
        src, src_oid = _normalize_object_set_expr(
            node.get("source"),
            objects_by_id,
            obj_names,
            rels_by_id,
            rel_names,
            ifaces,
            depth=depth + 1,
        )
        node["source"] = src
        prop_map = _prop_name_map(objects_by_id.get(src_oid or ""))
        if prop_map and isinstance(node.get("filters"), dict):
            node["filters"] = {_resolve_prop(k, prop_map): v for k, v in node["filters"].items()}
        return node, src_oid

    if kind == "traverse":
        for alias, canonical in (
            ("relation_id", "relationId"),
            ("id", "relationId"),
            ("max_hops", "maxHops"),
            ("include_self", "includeSelf"),
        ):
            if alias in node and canonical not in node:
                node[canonical] = node.pop(alias)
            elif alias in node:
                node.pop(alias)
        if isinstance(node.get("maxHops"), str) and node["maxHops"].strip().isdigit():
            node["maxHops"] = int(node["maxHops"].strip())
        src, src_oid = _normalize_object_set_expr(
            node.get("source"),
            objects_by_id,
            obj_names,
            rels_by_id,
            rel_names,
            ifaces,
            depth=depth + 1,
        )
        node["source"] = src
        rid = node.get("relationId")
        if isinstance(rid, str) and rid not in rels_by_id:
            rid = rel_names.get(rid.strip().lower(), rid)
            node["relationId"] = rid
        rel = rels_by_id.get(str(rid or ""))
        target_oid: str | None = None
        if rel is not None:
            direction = node.get("direction")
            if direction == "forward":
                target_oid = rel.get("to")
            elif direction == "reverse":
                target_oid = rel.get("from")
            elif src_oid == rel.get("from"):
                target_oid = rel.get("to")
            elif src_oid == rel.get("to"):
                node["direction"] = "reverse"
                target_oid = rel.get("from")
        return node, target_oid

    if kind in ("union", "intersect", "subtract"):
        left, left_oid = _normalize_object_set_expr(
            node.get("left"),
            objects_by_id,
            obj_names,
            rels_by_id,
            rel_names,
            ifaces,
            depth=depth + 1,
        )
        right, right_oid = _normalize_object_set_expr(
            node.get("right"),
            objects_by_id,
            obj_names,
            rels_by_id,
            rel_names,
            ifaces,
            depth=depth + 1,
        )
        node["left"] = left
        node["right"] = right
        return node, left_oid or right_oid

    return node, None


def _normalize_projection_fields(args: dict[str, Any], obj_meta: dict[str, Any] | None) -> None:
    prop_map = _prop_name_map(obj_meta)
    if not prop_map:
        return
    if isinstance(args.get("fields"), list):
        args["fields"] = [_resolve_prop(f, prop_map) for f in args["fields"]]
    if isinstance(args.get("groupBy"), list):
        args["groupBy"] = [_resolve_prop(f, prop_map) for f in args["groupBy"]]
    if isinstance(args.get("filters"), dict):
        args["filters"] = {_resolve_prop(k, prop_map): v for k, v in args["filters"].items()}
    if isinstance(args.get("sort"), str) and args["sort"].strip():
        s = args["sort"].strip()
        prefix = "-" if s.startswith("-") else ""
        args["sort"] = prefix + str(_resolve_prop(s.removeprefix("-"), prop_map))
    if isinstance(args.get("aggregates"), list):
        for agg in args["aggregates"]:
            if isinstance(agg, dict) and agg.get("field"):
                agg["field"] = _resolve_prop(agg["field"], prop_map)


def normalize_tool_arguments(tool_name: str, arguments: Any, subgraph: dict[str, Any] | None) -> dict[str, Any]:
    """Deterministically normalize harmless LLM parameter aliases, Chinese property labels, and unique versions."""
    if isinstance(arguments, str):
        try:
            parsed = json.loads(extract_json_object_text(arguments))
            args = parsed if isinstance(parsed, dict) else {}
        except ValueError:
            args = {}
    elif isinstance(arguments, dict):
        args = deepcopy(arguments)
    else:
        args = {}

    objects_by_id, obj_names = _object_lookup(subgraph)
    rels_by_id, rel_names = _relation_lookup(subgraph)

    def _resolve_object_type(val: Any) -> Any:
        if isinstance(val, str) and val not in objects_by_id:
            return obj_names.get(val.strip().lower(), val)
        return val

    if tool_name == "query_objects":
        for alias, canonical in (
            ("object_type", "objectType"),
            ("group_by", "groupBy"),
            ("object_ids", "objectIds"),
            ("filter", "filters"),
            ("orderBy", "sort"),
            ("order_by", "sort"),
            ("limit", "size"),
        ):
            if alias in args and canonical not in args:
                args[canonical] = args.pop(alias)
            elif alias in args:
                args.pop(alias)
        if "objectType" in args:
            args["objectType"] = _resolve_object_type(args["objectType"])
        for num_key in ("page", "size"):
            if isinstance(args.get(num_key), str) and args[num_key].strip().isdigit():
                args[num_key] = int(args[num_key].strip())
        obj_meta = objects_by_id.get(str(args.get("objectType") or ""))
        _normalize_projection_fields(args, obj_meta)
        return args

    if tool_name == "query_object_set":
        for alias, canonical in (
            ("group_by", "groupBy"),
            ("as_of", "asOf"),
            ("orderBy", "sort"),
            ("order_by", "sort"),
            ("limit", "size"),
            ("include_pending_overlay", "includePendingOverlay"),
        ):
            if alias in args and canonical not in args:
                args[canonical] = args.pop(alias)
            elif alias in args:
                args.pop(alias)
        for num_key in ("page", "size"):
            if isinstance(args.get(num_key), str) and args[num_key].strip().isdigit():
                args[num_key] = int(args[num_key].strip())
        if isinstance(args.get("expression"), dict):
            ifaces = (subgraph.get("interfaces") or []) if isinstance(subgraph, dict) else []
            norm_expr, terminal_oid = _normalize_object_set_expr(
                args["expression"],
                objects_by_id,
                obj_names,
                rels_by_id,
                rel_names,
                ifaces,
            )
            args["expression"] = norm_expr
            if terminal_oid:
                _normalize_projection_fields(args, objects_by_id.get(terminal_oid))
        return args

    if tool_name == "query_relation":
        for alias, canonical in (
            ("relationId", "id"),
            ("relation_id", "id"),
            ("object_type", "objectType"),
            ("object_ids", "objectIds"),
            ("source_filters", "sourceFilters"),
            ("source_fields", "sourceFields"),
            ("source_kw", "sourceKw"),
            ("related_page", "relatedPage"),
        ):
            if alias in args and canonical not in args:
                args[canonical] = args.pop(alias)
        args.setdefault("mode", "navigate")
        if isinstance(args.get("id"), str) and args["id"] not in rels_by_id:
            args["id"] = rel_names.get(args["id"].strip().lower(), args["id"])
        if "objectType" in args:
            args["objectType"] = _resolve_object_type(args["objectType"])
        src_oid = str(args.get("objectType") or "")
        src_prop_map = _prop_name_map(objects_by_id.get(src_oid))
        if src_prop_map and isinstance(args.get("sourceFields"), list):
            args["sourceFields"] = [_resolve_prop(f, src_prop_map) for f in args["sourceFields"]]
        if src_prop_map and isinstance(args.get("sourceFilters"), dict):
            args["sourceFilters"] = {_resolve_prop(k, src_prop_map): v for k, v in args["sourceFilters"].items()}
        rel_meta = rels_by_id.get(str(args.get("id") or ""))
        if rel_meta and isinstance(args.get("fields"), list):
            direction = args.get("direction")
            dst_oid = rel_meta.get("to") if (direction == "forward" or (direction is None and src_oid == rel_meta.get("from"))) else rel_meta.get("from")
            dst_prop_map = _prop_name_map(objects_by_id.get(str(dst_oid or "")))
            if dst_prop_map:
                args["fields"] = [_resolve_prop(f, dst_prop_map) for f in args["fields"]]
        return args

    if tool_name == "query_object_timeline":
        if "object_type" in args and "objectType" not in args:
            args["objectType"] = args.pop("object_type")
        if "object_id" in args and "objectId" not in args:
            args["objectId"] = args.pop("object_id")
        if "objectType" in args:
            args["objectType"] = _resolve_object_type(args["objectType"])
        return args

    if tool_name == "simulate_action_what_if":
        if "action_id" in args and "actionId" not in args:
            args["actionId"] = args.pop("action_id")
        if "object_id" in args and "objectId" not in args:
            args["objectId"] = args.pop("object_id")
        if isinstance(subgraph, dict) and args.get("actionId"):
            act_id, _ = _resolve_cap_id_and_version(subgraph.get("actions") or [], args["actionId"], None)
            args["actionId"] = act_id
        return args

    if tool_name == "inspect_readiness":
        if "object_type" in args and "objectType" not in args:
            args["objectType"] = args.pop("object_type")
        if "objectType" in args:
            args["objectType"] = _resolve_object_type(args["objectType"])
        return args

    if isinstance(subgraph, dict):
        if tool_name == "query_metric":
            if "metricId" in args and "id" not in args:
                args["id"] = args.pop("metricId")
            rid, rver = _resolve_cap_id_and_version(subgraph.get("metrics") or [], args.get("id"), args.get("version"))
            if rid is not None:
                args["id"] = rid
            if rver is not None:
                args["version"] = rver
            return args
        if tool_name in ("invoke_function", "submit_function"):
            if "functionId" in args and "id" not in args:
                args["id"] = args.pop("functionId")
            rid, rver = _resolve_cap_id_and_version(subgraph.get("functions") or [], args.get("id"), args.get("version"))
            if rid is not None:
                args["id"] = rid
            if rver is not None:
                args["version"] = rver
            return args
        if tool_name == "evaluate_condition":
            if "object_id" in args and "objectId" not in args:
                args["objectId"] = args.pop("object_id")
            if "conditionId" in args and "id" not in args:
                args["id"] = args.pop("conditionId")
            rid, rver = _resolve_cap_id_and_version(
                subgraph.get("conditions") or [], args.get("id"), args.get("version"), int_version=True
            )
            if rid is not None:
                args["id"] = rid
            if rver is not None:
                args["version"] = rver
            return args
        if tool_name == "inspect_action":
            if "actionId" in args and "id" not in args:
                args["id"] = args.pop("actionId")
            if "object_type" in args and "objectType" not in args:
                args["objectType"] = args.pop("object_type")
            if "object_id" in args and "objectId" not in args:
                args["objectId"] = args.pop("object_id")
            if "objectType" in args:
                args["objectType"] = _resolve_object_type(args["objectType"])
            rid, rver = _resolve_cap_id_and_version(subgraph.get("actions") or [], args.get("id"), args.get("version"))
            if rid is not None:
                args["id"] = rid
            if rver is not None:
                args["version"] = rver
            return args
        if tool_name == "query_interface":
            if "interfaceId" in args and "id" not in args:
                args["id"] = args.pop("interfaceId")
            rid, rver = _resolve_cap_id_and_version(
                subgraph.get("interfaces") or [], args.get("id"), args.get("version")
            )
            if rid is not None:
                args["id"] = rid
            if rver is not None:
                args["version"] = rver
            return args

    if tool_name == "evaluate_metric_system":
        for alias, canonical in (
            ("root_metric_code", "rootMetricCode"),
            ("rootMetric", "rootMetricCode"),
            ("container_codes", "containerCodes"),
            ("containers", "containerCodes"),
            ("filter", "filters"),
        ):
            if alias in args and canonical not in args:
                args[canonical] = args.pop(alias)
            elif alias in args:
                args.pop(alias)
        if args.get("mode") not in ("tree", "network", "container_map"):
            args["mode"] = "tree" if args.get("rootMetricCode") else "container_map"
        if isinstance(args.get("days"), str) and args["days"].strip().isdigit():
            args["days"] = int(args["days"].strip())
        if isinstance(subgraph, dict) and args.get("rootMetricCode"):
            rid, _ = _resolve_cap_id_and_version(subgraph.get("metrics") or [], args["rootMetricCode"], None)
            if rid is not None:
                args["rootMetricCode"] = rid
        if not isinstance(args.get("filters"), dict):
            args["filters"] = {}
        return args

    if tool_name == "recommend_metric_system":
        for alias in ("objective", "topic", "query", "question"):
            if alias in args and "goal" not in args:
                args["goal"] = args.pop(alias)
        args["goal"] = str(args.get("goal") or "").strip()[:500]
        return args

    if tool_name in ("fetch_connector", "query_knowledge_graph"):
        for alias, canonical in (
            ("sys_code", "sysCode"),
            ("systemCode", "sysCode"),
            ("system_id", "sysCode"),
            ("systemId", "sysCode"),
            ("system", "sysCode"),
            ("op_code", "opCode"),
            ("operationCode", "opCode"),
            ("operation_id", "opCode"),
            ("operationId", "opCode"),
            ("operation", "opCode"),
            ("input", "inputs"),
            ("params", "inputs"),
            ("bypass_cache", "bypassCache"),
        ):
            if alias in args and canonical not in args:
                args[canonical] = args.pop(alias)
            elif alias in args:
                args.pop(alias)
        # Allow shorthand "SYS.OP" in sysCode or opCode
        if isinstance(args.get("sysCode"), str) and "." in args["sysCode"] and not args.get("opCode"):
            sc, oc = args["sysCode"].split(".", 1)
            args["sysCode"], args["opCode"] = sc.strip(), oc.strip()
        if not isinstance(args.get("inputs"), dict):
            args["inputs"] = {}
        return args

    if tool_name == "query_timeseries":
        for alias, canonical in (
            ("datasource_code", "datasourceCode"),
            ("datasource_id", "datasourceCode"),
            ("datasourceId", "datasourceCode"),
            ("datasource", "datasourceCode"),
            ("path_or_table", "pathOrTable"),
            ("path", "pathOrTable"),
            ("table", "pathOrTable"),
            ("start_time", "startTime"),
            ("end_time", "endTime"),
            ("tag_filters", "tagFilters"),
        ):
            if alias in args and canonical not in args:
                args[canonical] = args.pop(alias)
            elif alias in args:
                args.pop(alias)
        if isinstance(args.get("limit"), str) and args["limit"].strip().isdigit():
            args["limit"] = int(args["limit"].strip())
        if isinstance(subgraph, dict) and isinstance(args.get("datasourceCode"), str):
            ts_list = subgraph.get("timeseriesSources") or []
            by_code = {str(x.get("code")) for x in ts_list if isinstance(x, dict) and x.get("code")}
            if args["datasourceCode"] not in by_code:
                matches = [
                    str(x["code"])
                    for x in ts_list
                    if isinstance(x, dict)
                    and str(x.get("name") or "").strip().lower() == args["datasourceCode"].strip().lower()
                ]
                if len(matches) == 1:
                    args["datasourceCode"] = matches[0]
        return args

    return args


def normalize_json_decision(
    raw: str,
    records: list[dict[str, Any]],
    grounded: dict[str, Any],
    *,
    strict_unique_keys: bool = False,
) -> str:
    """Clean thinking tags/fences and repair harmless structural omissions before Pydantic validation."""
    extracted = extract_json_object_text(raw)
    if not extracted or not extracted.startswith("{"):
        return raw

    def _check_unique(pairs):
        out = dict(pairs)
        if len(out) != len(pairs):
            raise ValueError("回复包含重复字段")
        return out

    try:
        parsed = json.loads(extracted, object_pairs_hook=_check_unique if strict_unique_keys else None)
    except json.JSONDecodeError:
        return extracted
    if not isinstance(parsed, dict):
        return extracted

    data = dict(parsed)
    kind = data.get("kind")
    if kind is None:
        if isinstance(data.get("calls"), list):
            data["kind"] = "tools"
        elif isinstance(data.get("name"), str):
            data["kind"] = "tool"
        elif isinstance(data.get("text"), str):
            data["kind"] = "answer"
        kind = data.get("kind")

    subgraph = grounded.get("subgraph") if isinstance(grounded, dict) else None
    dyn_fn_map = dynamic_function_tool_map(subgraph)

    def _rewrite_call(name: str, raw_args: Any, context) -> tuple[str, dict[str, Any]]:
        if name in CONTINUABLE_READS and isinstance(context, dict) and context.get("mode") == "continue" and isinstance(raw_args, dict):
            # Defaults belong to the final resolved call, not to its patch.
            return name, raw_args
        if name in dyn_fn_map:
            fn_meta = dyn_fn_map[name]
            parsed_in = normalize_tool_arguments(name, raw_args, subgraph)
            target_tool = "submit_function" if fn_meta.get("runtimeMode") == "remote_job" else "invoke_function"
            return target_tool, {
                "id": fn_meta["id"],
                "version": fn_meta["version"],
                "input": parsed_in,
            }
        return name, normalize_tool_arguments(name, raw_args, subgraph)

    if kind == "tool" and isinstance(data.get("name"), str):
        data["name"], data["arguments"] = _rewrite_call(data["name"], data.get("arguments"), data.get("context"))
        if data.get("context") == {}:
            data["context"] = None
    elif kind == "tools" and isinstance(data.get("calls"), list):
        fixed_calls = []
        for item in data["calls"]:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                entry = dict(item)
                entry["name"], entry["arguments"] = _rewrite_call(entry["name"], entry.get("arguments"), entry.get("context"))
                if entry.get("context") == {}:
                    entry["context"] = None
                fixed_calls.append(entry)
            else:
                fixed_calls.append(item)
        data["calls"] = fixed_calls
    elif kind in ("answer", "clarify"):
        if "table_from" in data and "tableFrom" not in data:
            data["tableFrom"] = data.pop("table_from")
        if "reset_context" in data and "resetContext" not in data:
            data["resetContext"] = data.pop("reset_context")
        tf = data.get("tableFrom")
        if isinstance(tf, str) and tf.strip().isdigit():
            data["tableFrom"] = int(tf.strip())
        elif tf == "":
            data["tableFrom"] = None
        if isinstance(data.get("evidence"), list):
            coerced = []
            for item in data["evidence"]:
                if isinstance(item, str) and item.strip().isdigit():
                    coerced.append(int(item.strip()))
                else:
                    coerced.append(item)
            data["evidence"] = list(dict.fromkeys(coerced))
        elif data.get("evidence") is None:
            data["evidence"] = []

        data_indices = [i + 1 for i, rec in enumerate(records) if rec.get("tool") in DATA_TOOLS and not rec.get("error")]
        if not data.get("basis"):
            if data_indices:
                data["basis"] = "data"
            elif records or subgraph is not None:
                data["basis"] = "definition"
            else:
                data["basis"] = "context"
        if data.get("basis") == "data" and not data.get("evidence") and data_indices:
            data["evidence"] = data_indices[:24]
        tf_val = data.get("tableFrom")
        if (
            type(tf_val) is int
            and 1 <= tf_val <= len(records)
            and isinstance(data.get("evidence"), list)
            and tf_val not in data["evidence"]
        ):
            data["evidence"] = [*data["evidence"], tf_val][:24]

    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def available_fields_hint(tool_name: str, args: dict[str, Any], grounded: dict[str, Any]) -> list[dict[str, str]] | None:
    """Return authorized property api/name hints for an object when a query fails on field names."""
    if tool_name not in ("query_objects", "query_relation", "query_object_set", "query_object_timeline"):
        return None
    subgraph = grounded.get("subgraph") if isinstance(grounded, dict) else None
    if not isinstance(subgraph, dict):
        return None
    obj_id = args.get("objectType")
    if (not isinstance(obj_id, str) or not obj_id) and tool_name == "query_object_set" and isinstance(args.get("expression"), dict):
        objects_by_id, obj_names = _object_lookup(subgraph)
        rels_by_id, rel_names = _relation_lookup(subgraph)
        _, terminal_oid = _normalize_object_set_expr(
            args["expression"],
            objects_by_id,
            obj_names,
            rels_by_id,
            rel_names,
            subgraph.get("interfaces") or [],
        )
        obj_id = terminal_oid
    if not isinstance(obj_id, str) or not obj_id:
        return None
    obj = next((o for o in subgraph.get("objects") or [] if isinstance(o, dict) and o.get("id") == obj_id), None)
    if not obj:
        return None
    props = [
        {"api": str(p["api"]), "name": str(p.get("name") or p["api"]), "type": str(p.get("type") or "")}
        for p in (obj.get("properties") or [])[:30]
        if isinstance(p, dict) and p.get("api")
    ]
    return props or None


def extract_sample_filter_hints(sample_result: dict[str, Any], filter_keys: list[str]) -> dict[str, list[Any]]:
    """Extract distinct real sample values for filtered fields from a bounded RLS-safe sample read."""
    rows = sample_result.get("rows") if isinstance(sample_result, dict) else None
    if not isinstance(rows, list) or not rows:
        return {}
    hints: dict[str, list[Any]] = {}
    targets = list(dict.fromkeys(k for k in filter_keys if isinstance(k, str) and k))
    if not targets:
        # For keyword-only empty searches, surface sample values of first few short text columns
        first_row = rows[0] if isinstance(rows[0], dict) else {}
        targets = [k for k, v in first_row.items() if isinstance(v, str) and len(v) <= 60][:5]
    for key in targets[:8]:
        values: list[Any] = []
        for row in rows:
            if not isinstance(row, dict) or key not in row:
                continue
            val = row[key]
            if val is None or val == "":
                continue
            if isinstance(val, str) and len(val) > 80:
                val = val[:80]
            if val not in values:
                values.append(val)
            if len(values) >= 6:
                break
        if values:
            hints[key] = values
    return hints
