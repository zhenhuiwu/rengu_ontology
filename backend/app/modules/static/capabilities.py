"""能力目录（只读）：当前本体可被问数 / MCP 调用的对象类型、指标、函数、已绑定动作、规则与事件类型。

- 只读当前空间的定义表（会话已按本体隔离），不支持 ?ver=（历史版本没有试算 / 执行能力）。
- 每一节按对应页面的 view 权限放行，没有权限的节列入 omitted，不报错；一节都看不到 → 403。
  API 密钥的功能权限已被 scope 收窄：meta:read 仅携带获授权定义页的 view 权限；
  元数据读取不授予函数或动作执行权（scope→页面映射见 admin/api_keys.SCOPE_PAGES）。
- 敏感属性、隐藏属性不出现；行级范围不随目录下发，只给 rowAccess（all / scoped / none）提示。
- 函数不暴露代码、样例；动作给出执行策略（action/policy 的公开函数读）和机器执行接口。
- 参数枚举（enum）：动作参数按提交校验同一个公开函数 checker.literal_enum_choices 解析；
  本地函数机器入口按发布快照严格校验注解及 Literal；试跑与规则保留原策略。没有声明的参数不带 enum 字段。
- 事件类型（static-t3）：已发布 / 变更中、未下线；载荷不带样例；ingest 给出事件接收接口，
  accepting = 已发布且来源为外部（static-t4，与 palantir-t4 入站检查一致）。
- 形状只增不改：palantir /machine/tools 基于 capabilities() 组装，新增内容一律是新键。
"""

import ast
import hashlib
import json
import re
from typing import Any

from fastapi import Request
from sqlalchemy import event, select
from sqlalchemy.orm import Session, lazyload

from app.common.auth import CurrentUser, row_filter
from app.common.row_filter import is_deny_all
from app.core.config import api_prefix
from app.core.errors import AppError, Forbidden
from app.core.schema_probe import relation_exists
from app.modules.action import policy as action_policy
from app.modules.action.checker import literal_enum_choices
from app.modules.action.models import ActionType, TypeStatus
from app.modules.action.sections import action_def
from app.modules.dynamic.rules_models import Rule, RuleStatus
from app.modules.event.models import EventType
from app.modules.functions.models import FnParam, Function
from app.modules.static.catalog_cache import (
    get_cached_catalog,
    invalidate_ontology_catalog,
    set_cached_catalog,
)
from app.modules.static.metric_trial import READINESS_BATCH_MAX, metrics_readiness
from app.modules.static.models import DefStatus, LinkType, Metric, MetricStatus, ObjectStatus, ObjectType

_CATALOG_MUTATION_TABLES = frozenset({
    "ontology_release",
    "object_type",
    "property",
    "link_type",
    "metric",
    "metric_container",
    "metric_container_item",
    "metric_relation",
    "metric_container_link",
    "function",
    "fn_param",
    "fn_version",
    "action_type",
    "action_param",
    "action_type_version",
    "submission_criterion",
    "ontology_edit_rule",
    "side_effect",
    "rule",
    "event_type",
    "event_payload_field",
    "ext_system",
    "ext_operation",
    "governance_policy",
    "business_condition",
    "object_interface",
    "shared_property",
    "sys_role",
    "ontology_role_binding",
    "ontology_member",
})


@event.listens_for(Session, "after_flush")
def _invalidate_catalog_on_flush(session, *_):
    if any(
        getattr(row, "__tablename__", "") in _CATALOG_MUTATION_TABLES
        for row in (*session.new, *session.dirty, *session.deleted)
    ):
        oid = session.info.get("ontology_id")
        session.info["_catalog_cache_dirty"] = True
        invalidate_ontology_catalog(oid if isinstance(oid, int) else None, broadcast=False)


@event.listens_for(Session, "after_transaction_end")
def _catalog_transaction_ended(session, transaction):
    if transaction.parent is None and session.info.pop("_catalog_cache_dirty", False):
        oid = session.info.get("ontology_id")
        invalidate_ontology_catalog(oid if isinstance(oid, int) else None, broadcast=False)


SECTIONS = (
    ("objects", "object-types"),
    ("sharedProperties", "object-types"),
    ("interfaces", "object-types"),
    ("metrics", "metrics"),
    ("functions", "functions"),
    ("conditions", "rules"),
    ("actions", "action-types"),
    ("rules", "rules"),
    ("events", "event-types"),
)
NOTES = [
    "只含当前版本已发布（规则 / 动作含变更中）的定义；没有权限的节见 omitted。",
    "rowAccess 只是提示：none = 调用者看不到该对象任何行，scoped = 按行级范围过滤；"
    "取数时后台照常按调用者过滤。",
    "敏感属性、隐藏属性不列出。",
    "enum 只出现在声明了取值的参数上：动作参数来自参数规则（枚举列表为元素取值）；"
    "本地函数机器调用按发布快照严格校验类型和 Literal；试跑与规则保留原策略；"
    "远程纯计算按固定版本 JSON schema 严格校验。",
]


def _can_view(user: CurrentUser, page: str) -> bool:
    return user.func.get(page, "none") in ("view", "manage")


async def _row_access(user: CurrentUser, code: str | None, cache: dict[str, str]) -> str | None:
    if not code:
        return None
    if code not in cache:
        expr = await row_filter(user, code)
        cache[code] = "all" if expr is None else "none" if is_deny_all(expr) else "scoped"
    return cache[code]


def _visible_props(obj: ObjectType) -> list[dict[str, Any]]:
    return [
        {
            "api": p.api_name,
            "name": p.display_name,
            "type": p.data_type,
            **({"unit": p.unit} if p.unit else {}),
            "pk": p.is_pk,
            "title": p.is_title,
            "dimension": p.is_dimension,
            "filterable": p.filterable,
            "sortable": p.sortable,
            **({"derivation": p.derivation_json} if getattr(p, "derivation_json", None) else {}),
            **({"timeseriesSpec": p.timeseries_spec_json} if getattr(p, "timeseries_spec_json", None) else {}),
        }
        for p in obj.properties
        if not p.is_sensitive and p.visibility != "hidden"
    ]


async def _objects(session, user, access, readable_only, codes=None) -> tuple[list[dict], dict[str, ObjectType]]:
    rows = list(
        await session.scalars(
            select(ObjectType)
            .where(ObjectType.status == ObjectStatus.published)
            .where(ObjectType.code.in_(codes) if codes is not None else True)
            .order_by(ObjectType.seq, ObjectType.id)
        )
    )
    out = []
    for o in rows:
        row_access = await _row_access(user, o.code, access)
        if readable_only and row_access == "none":
            continue
        out.append(
            {
                "id": o.code,
                "api": o.api_name,
                "name": o.display_name,
                "group": o.obj_group,
                "description": o.description or "",
                "rowAccess": row_access,
                "properties": _visible_props(o),
            }
        )
    return out, {o.code: o for o in rows}


async def _metrics(session, user, codes=None) -> list[dict]:
    rows = list(
        await session.scalars(
            select(Metric).where(Metric.status == MetricStatus.published)
            .where(Metric.code.in_(codes) if codes is not None else True).order_by(Metric.seq, Metric.id)
        )
    )
    ready: dict[str, dict] = {}
    codes = [m.code for m in rows]
    for i in range(0, len(codes), READINESS_BATCH_MAX):
        batch = await metrics_readiness(session, user, codes[i : i + READINESS_BATCH_MAX])
        ready.update({item["id"]: item for item in batch["items"]})
    return [
        {
            "id": m.code,
            "api": m.api_name,
            "name": m.display_name,
            "group": m.metric_group,
            "unit": m.unit,
            "version": m.version,
            "dims": list(m.dims or []),
            "dimensions": list(ready.get(m.code, {}).get("dimensions") or []),
            "hasTimeField": bool(ready.get(m.code, {}).get("hasTimeField")),
            "query": {"method": "POST", "path": api_prefix("qa") + f"/metrics/{m.code}/query",
                      "scopes": ["meta:read", "objects:read"]},
            "trialReady": bool(ready.get(m.code, {}).get("ready")),
            **({"inputCapture": ready[m.code]["inputCapture"]} if ready.get(m.code, {}).get("inputCapture") else {}),
            "issues": list(ready.get(m.code, {}).get("issues") or []),
        }
        for m in rows
    ]


ENUM_MAX = 32


def literal_annotation_values(annotation: str) -> list | None:
    """函数入参注解 Literal["a", "b"] / typing.Literal[1, 2] → 取值列表。

    其他注解、超过 32 个取值或含非字面量 → None（不猜）。"""
    if not isinstance(annotation, str) or "Literal" not in annotation or len(annotation) > 4096:
        return None
    try:
        node = ast.parse(annotation, mode="eval").body
    except SyntaxError:
        return None
    if not isinstance(node, ast.Subscript):
        return None
    head = node.value
    if not (
        (isinstance(head, ast.Name) and head.id == "Literal")
        or (isinstance(head, ast.Attribute) and head.attr == "Literal" and isinstance(head.value, ast.Name))
    ):
        return None
    items = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
    if not 1 <= len(items) <= ENUM_MAX:
        return None
    values = []
    for item in items:
        if not isinstance(item, ast.Constant) or not isinstance(item.value, str | int | bool):
            return None
        values.append(item.value)
    return values


def _action_param(p) -> dict:
    out = {"api": p.api, "name": p.name, "type": p.type, "required": p.required}
    # 与提交校验同一解析：「枚举 / 枚举列表」类型且规则写成 a / b / c 的才算已声明取值（列表 = 元素取值）
    enum = literal_enum_choices(p.rule_text) if p.type in ("枚举", "枚举列表") else None
    if enum is not None:
        out["enum"] = enum
    return out


_LOGIC_FLOW_INPUT_VAR_RE = re.compile(r"\{\{\s*input\.([a-zA-Z_][a-zA-Z0-9_]*)\b")


def _logic_flow_param_schema(type_str: str | None, annotation_schema) -> dict[str, Any]:
    raw = str(type_str or "").strip()
    if not raw or raw == "Any":
        return {}
    simple_map: dict[str, dict[str, Any]] = {
        "string": {"type": "string"},
        "str": {"type": "string"},
        "int": {"type": "integer"},
        "integer": {"type": "integer"},
        "float": {"type": "number"},
        "number": {"type": "number"},
        "decimal": {"type": "number"},
        "bool": {"type": "boolean"},
        "boolean": {"type": "boolean"},
        "dict": {"type": "object"},
        "object": {"type": "object"},
        "json": {"type": "object"},
        "list": {"type": "array"},
        "array": {"type": "array"},
    }
    lowered = raw.lower()
    if lowered in simple_map:
        return dict(simple_map[lowered])
    try:
        return annotation_schema(raw)
    except AppError:
        return {}


def _extract_logic_flow_cfg(snapshot: dict[str, Any]) -> dict[str, Any]:
    cfg = snapshot.get("config") if isinstance(snapshot.get("config"), dict) else {}
    flow = snapshot.get("logicFlow") or cfg.get("logicFlow")
    if isinstance(flow, dict):
        return dict(flow)
    raw_code = snapshot.get("code")
    if isinstance(raw_code, str) and raw_code.strip():
        try:
            parsed = json.loads(raw_code)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    steps = snapshot.get("logicSteps") or cfg.get("logicSteps") or cfg.get("steps")
    return {"steps": steps} if isinstance(steps, list) else {}


def _synthesize_logic_flow_schemas(
    snapshot: dict[str, Any],
    fn_params: list[FnParam],
    annotation_schema,
) -> tuple[dict[str, Any], dict[str, Any], set[str]]:
    flow_cfg = _extract_logic_flow_cfg(snapshot)
    steps = flow_cfg.get("steps") if isinstance(flow_cfg.get("steps"), list) else []

    # 1. Input schema
    existing_in = flow_cfg.get("inputSchema")
    if isinstance(existing_in, dict) and existing_in:
        input_schema = dict(existing_in)
        required = set(input_schema.get("required") or [])
    else:
        props: dict[str, Any] = {}
        req_list: list[str] = []
        in_params = [p for p in fn_params if p.direction == "in"]
        if in_params:
            for p in in_params:
                entry = _logic_flow_param_schema(p.type, annotation_schema)
                if p.desc:
                    entry = {**entry, "description": p.desc}
                props[p.name] = entry
                req_list.append(p.name)
        elif isinstance(flow_cfg.get("inputs"), list):
            for item in flow_cfg["inputs"]:
                if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip():
                    pname = item["name"].strip()
                    entry = _logic_flow_param_schema(item.get("type"), annotation_schema)
                    if item.get("desc") or item.get("description"):
                        entry = {**entry, "description": str(item.get("desc") or item.get("description"))}
                    props[pname] = entry
                    if item.get("required", True):
                        req_list.append(pname)
        elif isinstance(flow_cfg.get("inputs"), dict):
            for pname, pspec in flow_cfg["inputs"].items():
                if isinstance(pspec, dict):
                    props[str(pname)] = _logic_flow_param_schema(pspec.get("type"), annotation_schema)
                else:
                    props[str(pname)] = _logic_flow_param_schema(str(pspec), annotation_schema)
                req_list.append(str(pname))
        if not props and steps:
            try:
                raw_steps = json.dumps(steps, ensure_ascii=False)
                for var_name in dict.fromkeys(_LOGIC_FLOW_INPUT_VAR_RE.findall(raw_steps)):
                    props[var_name] = {"type": "string"}
                    req_list.append(var_name)
            except (TypeError, ValueError):
                pass
        input_schema = {
            "type": "object",
            "properties": props,
            "required": req_list,
            "additionalProperties": not bool(props),
        }
        required = set(req_list)

    # 2. Output schema
    existing_out = flow_cfg.get("outputSchema")
    if isinstance(existing_out, dict) and existing_out:
        output_schema = dict(existing_out)
    else:
        output_schema = None
        out_params = [p for p in fn_params if p.direction == "out"]
        if out_params:
            cand = _logic_flow_param_schema(out_params[0].type, annotation_schema)
            if cand:
                output_schema = cand
        if output_schema is None:
            raw_out_decl = flow_cfg.get("output")
            if isinstance(raw_out_decl, dict) and raw_out_decl.get("type"):
                output_schema = _logic_flow_param_schema(str(raw_out_decl["type"]), annotation_schema) or {"type": "object"}
            elif isinstance(raw_out_decl, str) and raw_out_decl.strip():
                output_schema = _logic_flow_param_schema(raw_out_decl, annotation_schema) or {"type": "object"}
        if output_schema is None and steps:
            for st in reversed(steps):
                if isinstance(st, dict) and str(st.get("kind") or "").lower() == "return":
                    ret_out = st.get("output")
                    if isinstance(ret_out, dict) and ret_out:
                        output_schema = {
                            "type": "object",
                            "properties": {str(k): {} for k in ret_out},
                        }
                    break
        if output_schema is None:
            output_schema = {"type": "object"}

    return input_schema, output_schema, required


async def _functions(session, codes=None) -> list[dict]:
    from app.contracts.functions import annotation_schema
    from app.modules.functions.models import FnVersion
    from app.modules.functions.runtime import definition, signature
    from app.modules.functions.service import version_order

    fns = list(
        await session.scalars(select(Function).where(Function.status == "published")
                             .where(Function.code.in_(codes) if codes is not None else True).order_by(Function.name))
    )
    params: dict[int, list[FnParam]] = {}
    versions = {}
    if fns:
        for version in await session.scalars(
            select(FnVersion).where(FnVersion.function_id.in_([f.id for f in fns])).order_by(*version_order())
        ):
            versions.setdefault(version.function_id, version)
        for p in await session.scalars(
            select(FnParam)
            .where(FnParam.function_id.in_([f.id for f in fns]))
            .order_by(FnParam.function_id, FnParam.direction, FnParam.seq)
        ):
            params.setdefault(p.function_id, []).append(p)

    def shape(p: FnParam, required: set[str] | None = None) -> dict:
        enum = literal_annotation_values(p.type)
        return {
            "name": p.name,
            "type": p.type,
            **({"objectType": p.obj_type} if p.obj_type else {}),
            "desc": p.desc,
            **({"required": p.name in required} if required is not None else {}),
            **({"enum": enum} if enum is not None else {}),
        }

    result = []
    for f in fns:
        version = versions.get(f.id)
        snapshot = version.snapshot if version and isinstance(version.snapshot, dict) else {}
        mode = snapshot.get("runtimeMode", "local")
        contract = snapshot.get("llm") if mode == "llm" else snapshot.get("remote")
        input_schema = (contract or {}).get("inputSchema")
        output_schema = (contract or {}).get("outputSchema")
        machine = _function_machine(f.code, mode) if version else {}
        required = set((input_schema or {}).get("required") or []) if mode in ("llm", "remote_http", "remote_job") and isinstance(input_schema, dict) else None
        if mode == "logic_flow":
            input_schema, output_schema, required = _synthesize_logic_flow_schemas(
                snapshot, params.get(f.id, []), annotation_schema
            )
        elif mode == "local":
            try:
                if (not version or not isinstance(snapshot.get("code"), str)
                        or not isinstance(snapshot.get("name"), str)
                        or type(snapshot.get("timeoutS")) is not int or not 1 <= snapshot["timeoutS"] <= 120):
                    raise AppError(
                        "函数版本缺少可执行快照", code="FUNCTION_VERSION_UNAVAILABLE", status_code=409
                    )
                function = definition(snapshot["code"], snapshot["name"])
                required_count = len(function.args.args) - len(function.args.defaults)
                required = {arg.arg for arg in function.args.args[:required_count]}
                declared, output = signature(snapshot["code"], snapshot["name"])
                descriptions = {p.name: p.desc for p in params.get(f.id, []) if p.direction == "in"}
                input_schema = {
                    "type": "object",
                    "properties": {
                        p["name"]: {
                            **annotation_schema(p["type"]),
                            **({"description": descriptions[p["name"]]}
                               if descriptions.get(p["name"]) else {}),
                        } for p in declared
                    },
                    "required": [p["name"] for p in declared if p["name"] in required],
                    "additionalProperties": False,
                }
                output_schema = annotation_schema(output["type"])
            except AppError as error:
                machine = {"unavailable": {
                    "code": error.code, "message": "本地函数合同不可用，请检查已发布定义",
                }}
                input_schema = output_schema = None
        fn_semantic_meta: dict[str, Any] = {}
        meta_sources = [
            snapshot if isinstance(snapshot, dict) else {},
            snapshot.get("metadata") if isinstance(snapshot.get("metadata"), dict) else {},
            snapshot.get("config") if isinstance(snapshot.get("config"), dict) else {},
            contract if isinstance(contract, dict) else {},
        ]
        for camel, snake in (
            ("boundObjectTypes", "bound_object_types"),
            ("capabilityKind", "capability_kind"),
            ("executionProfile", "execution_profile"),
            ("aiUsageHint", "ai_usage_hint"),
        ):
            val = None
            for src in meta_sources:
                if camel in src and src[camel] is not None:
                    val = src[camel]
                    break
                if snake in src and src[snake] is not None:
                    val = src[snake]
                    break
            if val is None:
                val = getattr(f, snake, None)
            if val is not None:
                fn_semantic_meta[camel] = val
        result.append({
            "id": f.code,
            "name": f.name,
            "title": f.title,
            "runtime": f.runtime,
            "runtimeMode": snapshot.get("runtimeMode", "local"),
            "resourceLabels": (snapshot.get("remote") or {}).get("resourceLabels", []),
            "version": version.ver if version else None,
            "inputSchema": input_schema,
            "outputSchema": output_schema,
            "description": f.description,
            "inputs": [shape(p, required) for p in params.get(f.id, []) if p.direction == "in"],
            "outputs": [shape(p) for p in params.get(f.id, []) if p.direction == "out"],
            "machine": machine,
            **fn_semantic_meta,
        })
    return result


def _function_machine(code, mode):
    prefix = api_prefix("ontology")
    scope = "functions:invoke"
    if mode != "remote_job":
        return {"invoke": {"method": "POST", "path": f"{prefix}/machine/functions/{code}:invoke", "scope": scope}}
    return {
        "submit": {"method": "POST", "path": f"{prefix}/functions/{code}/jobs", "scope": scope,
                   "idempotencyHeader": "Idempotency-Key"},
        "status": {"method": "GET", "path": f"{prefix}/function-jobs/{{jobId}}", "scope": scope},
        "query": {"method": "POST", "path": f"{prefix}/function-jobs/{{jobId}}:query", "scope": scope},
        "cancel": {"method": "POST", "path": f"{prefix}/function-jobs/{{jobId}}:cancel", "scope": scope},
    }


def _machine(code: str, key_context) -> dict:
    prefix = api_prefix("ontology")
    out: dict[str, Any] = {
        "execute": {
            "method": "POST",
            "path": f"{prefix}/machine/actions/{code}:execute",
            "scope": "actions:execute",
            "idempotencyHeader": "Idempotency-Key",
        },
        "run": {
            "method": "GET",
            "path": f"{prefix}/machine/action-runs/{{runId}}",
            "scope": "actions:execute",
        },
    }
    if key_context is not None:  # API 密钥调用：提示这把密钥能不能直接执行
        allow = key_context.action_types
        out["keyAllowed"] = "actions:execute" in key_context.scopes and (allow is None or code in allow)
    return out


def action_details(value: dict) -> dict:
    """Public declarations only; execution mappings and transport configuration stay private."""
    def text(raw):
        if not isinstance(raw, str):
            return ""
        if raw.lstrip().startswith(("{", "[")):
            return "已配置结构化映射（不在目录展开）"
        return raw

    def criterion(row):
        out = {key:text(row.get(key)) for key in ("kind","name","expr","fail")}
        from app.modules.semantics.contracts import reference
        try:
            ref = reference(row.get("expr"))
        except AppError:
            ref = None
        if ref:
            out["expr"] = json.dumps({"v":2,"condition":{"id":ref[0],"version":ref[1]}},ensure_ascii=False,separators=(",",":"))
        return out

    writeback = value.get("writeback") or {}
    return {
        "desc": text(value.get("desc")),
        "conds": [criterion(row) for row in value.get("conds") or []],
        "writeback": {
            "edits": [
                {key: text(row.get(key)) for key in ("op", "obj", "field")}
                for row in writeback.get("edits") or []
            ],
            "effects": [
                {
                    **{key: text(row.get(key)) for key in ("kind", "when", "note")},
                    "target": "" if row.get("kind") == "Webhook" else text(row.get("target")),
                    **({"targetHidden": True} if row.get("kind") == "Webhook" else {}),
                }
                for row in writeback.get("effects") or []
            ],
        },
    }


async def _actions(session, user, objects, access, key_context, codes=None) -> list[dict]:
    from app.modules.integration.action_edits import CREATE_PLACEHOLDER_ID, is_create_only_action

    rows = [
        a
        for a in await session.scalars(
            select(ActionType)
            .where(
                ActionType.status.in_([TypeStatus.published, TypeStatus.changing]),
                ActionType.retired_release_id.is_(None),
                ActionType.code.in_(codes) if codes is not None else True,
            )
            .order_by(ActionType.code)
        )
        if a.target_kind or a.target_api
    ]
    stored = await action_policy.version_policies(session, [(a.id, a.version) for a in rows if a.version])
    out = []
    for a in rows:
        obj = objects.get(a.target_kind or "")
        definition = action_def(a)
        out.append(
            {
                "id": a.code,
                "api": a.api,
                "name": a.name,
                "group": a.grp,
                "version": a.version,
                "status": a.status.value,
                "object": a.target_kind,
                "objectApi": a.target_api or (obj.api_name if obj else ""),
                "rowAccess": await _row_access(user, a.target_kind, access),
                "params": [_action_param(p) for p in a.params],
                **action_details(definition),
                **({"defaultObjectId": CREATE_PLACEHOLDER_ID} if is_create_only_action(definition) else {}),
                **({"simulation": {key: a.simulation.get(key) for key in ("schemaVersion", "minDurationSeconds", "maxDurationSeconds", "notBefore", "deadline")},
                    "simulationOutcomes": [{"name": o["name"], "result": o["result"]} for o in a.simulation.get("outcomes", [])]}
                   if getattr(a, "simulation", None) is not None else {}),
                "external": a.system.name if a.system is not None else None,
                **({"httpLifecycle": a.http_mapping["lifecycle"]}
                   if isinstance(a.http_mapping, dict) and isinstance(a.http_mapping.get("lifecycle"), dict) else {}),
                "policy": action_policy.stored(stored.get(a.id)).dump(),
                "machine": _machine(a.code, key_context),
            }
        )
    return out


async def _rules(session, user, access, codes=None) -> list[dict]:
    rows = list(
        await session.scalars(
            select(Rule)
            .where(Rule.status.in_([RuleStatus.published, RuleStatus.changing]), Rule.version.is_not(None))
            .where(Rule.code.in_(codes) if codes is not None else True)
            .order_by(Rule.code)
        )
    )
    action_codes: dict[int, str] = {}
    ids = {r.action_type_id for r in rows if r.action_type_id}
    if ids:
        action_codes = dict(
            (
                await session.execute(select(ActionType.id, ActionType.code).where(ActionType.id.in_(ids)))
            ).all()
        )
    def _compact_rule_conds(raw: Any) -> list[dict[str, Any]]:
        if not isinstance(raw, list):
            return []
        keep = ("metric", "metricVer", "field", "op", "value", "label", "conditionId")
        out_conds: list[dict[str, Any]] = []
        for item in raw[:6]:
            if isinstance(item, dict):
                cleaned = {k: item[k] for k in keep if k in item and item[k] is not None}
                if cleaned:
                    out_conds.append(cleaned)
        return out_conds

    return [
        {
            "id": r.code,
            "name": r.name,
            "desc": r.desc,
            "version": r.version,
            "status": r.status.value,
            "object": r.obj_kind,
            "rowAccess": await _row_access(user, r.obj_kind, access),
            "level": getattr(r.level, "value", r.level),
            "output": r.output.value,
            "trigger": (r.trigger or {}).get("kind"),
            "triggerEnabled": (r.trigger or {}).get("enabled") is True,
            **({"eventId": (r.trigger or {}).get("eventId")}
               if (r.trigger or {}).get("kind") == "事件" and (r.trigger or {}).get("eventId") else {}),
            **({"schedule": {"cron": r.trigger.get("cron"), "timezone": r.trigger.get("timezone") or "Asia/Shanghai"}}
               if (r.trigger or {}).get("kind") == "定时" else {}),
            **({"logic": r.logic} if r.logic else {}),
            **({"expr": (r.expr or "")[:240]} if r.expr else {}),
            **({"conds": compact_conds} if (compact_conds := _compact_rule_conds(r.conds)) else {}),
            "actionType": action_codes.get(r.action_type_id) if r.action_type_id else None,
        }
        for r in rows
    ]


def _ingest(et: EventType, key_context) -> dict:
    # 事件接收挂在 /internal/v1（app/api.py），不在本体前缀下；HTTP 入站只收已发布且来源为外部的类型
    # （event/ingress.py receive：非外部 → 403 EVENT_SOURCE_NOT_EXTERNAL）。复用 palantir-t4 的
    # machine.tools.INGESTIBLE（=「与入站一致：只接受外部来源」）；tools 顶层导入本模块，故函数内导入防循环。
    from app.modules.machine.tools import INGESTIBLE

    out: dict[str, Any] = {
        "method": "POST",
        "path": "/internal/v1/events",
        "scope": "events:ingest",
        "eventType": et.code,
        "accepting": et.status == TypeStatus.published and et.source in INGESTIBLE,
    }
    if key_context is not None:
        allow = getattr(key_context, "event_types", None)
        out["keyAllowed"] = "events:ingest" in key_context.scopes and (
            allow is None or et.code in allow or et.api in allow
        )
    return out


async def _events(session, user, access, key_context, codes=None) -> list[dict]:
    rows = list(
        await session.scalars(
            select(EventType)
            .options(lazyload(EventType.subscribers))  # 订阅方含路由信息，目录不读也不预加载
            .where(
                EventType.status.in_([TypeStatus.published, TypeStatus.changing]),
                EventType.retired_release_id.is_(None),
                EventType.code.in_(codes) if codes is not None else True,
            )
            .order_by(EventType.code)
        )
    )
    return [
        {
            "id": e.code,
            "api": e.api,
            "name": e.name,
            "version": e.version,
            "status": e.status.value,
            "source": e.source.value,
            "object": e.obj_kind,
            "objectApi": e.object_api,
            "rowAccess": await _row_access(user, e.obj_kind, access),
            "ruleId": e.rule_code,
            "description": e.description,
            "payload": [
                {"api": f.api, "name": f.name, "type": f.type, "required": f.required, "desc": f.description,
                 **({"schema": f.schema} if f.schema is not None else {})}
                for f in e.payload
            ],
            "ingest": _ingest(e, key_context),
        }
        for e in rows
    ]


def catalog_scope_key(
    user: CurrentUser,
    key_context: Any,
    readable_only: bool,
    data_purpose: Any,
) -> str:
    """Deterministic per-principal/role/scope fingerprint so L1 cache NEVER leaks across roles or users."""
    payload = {
        "userId": user.id,
        "tenantId": user.tenant_id,
        "roles": list(user.roles or ()),
        "ontologyRole": user.ontology_role,
        "isAdmin": bool(user.is_ontology_admin),
        "isSvc": bool(user.is_service_account),
        "func": sorted((user.func or {}).items()),
        "rowFilters": user.row_filters or {},
        "attrs": user.attrs or {},
        "apiScopes": list(user.api_scopes) if user.api_scopes is not None else None,
        "actionAllow": list(user.action_allowlist) if user.action_allowlist is not None else None,
        "eventAllow": list(user.event_allowlist) if user.event_allowlist is not None else None,
        "fnAllow": list(user.function_allowlist) if user.function_allowlist is not None else None,
        "keyScopes": sorted(getattr(key_context, "scopes", ()) or ()) if key_context is not None else None,
        "keyActions": (
            sorted(getattr(key_context, "action_types", ()) or ())
            if key_context is not None and getattr(key_context, "action_types", None) is not None
            else None
        ),
        "keyEvents": (
            sorted(getattr(key_context, "event_types", ()) or ())
            if key_context is not None and getattr(key_context, "event_types", None) is not None
            else None
        ),
        "readableOnly": bool(readable_only),
        "purpose": data_purpose,
    }
    raw = json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


async def _catalog_cache_namespace(
    session,
    oid: int,
    user: CurrentUser,
    key_context: Any,
    readable_only: bool,
) -> str | None:
    from app.modules.qa.catalog_revision import snapshot_token

    token = await snapshot_token(session)
    if token is None:
        return None
    scope = catalog_scope_key(user, key_context, readable_only, session.info.get("data_purpose"))
    return f"capabilities:{token}:{scope}"


async def _relations(session, denied_objects: set[str] | None = None) -> list[dict[str, Any]]:
    """Export published relation definitions (with linkMode & pointerSpec) for global search and AI discovery."""
    denied = denied_objects or set()
    rows = list(
        await session.scalars(
            select(LinkType)
            .where(LinkType.status == DefStatus.published)
            .order_by(LinkType.seq, LinkType.id)
        )
    )
    out: list[dict[str, Any]] = []
    for lt in rows:
        if lt.from_code in denied or lt.to_code in denied:
            continue
        entry: dict[str, Any] = {
            "id": lt.code,
            "api": lt.api_name or lt.code,
            "name": lt.display_name,
            "description": lt.description or "",
            "from": lt.from_code,
            "to": lt.to_code,
            "cardinality": lt.cardinality.value,
            "fromProp": lt.from_prop,
            "toProp": lt.to_prop,
            "reverse": lt.reverse_name or "",
            "nullable": bool(lt.nullable),
            "linkMode": getattr(lt, "link_mode", None) or "value_join",
        }
        if lt.via:
            entry["via"] = lt.via
        if getattr(lt, "pointer_spec_json", None):
            entry["pointerSpec"] = lt.pointer_spec_json
        out.append(entry)
    return out


async def _connectors(session, oid: int) -> list[dict[str, Any]]:
    """Export enabled read-only/probe connector operations (`fetch` / `probe`) for AI & MCP discovery."""
    if not await relation_exists(session, "public.ext_operation"):
        return []
    from app.modules.integration.models import ExtSystem, ExtSystemStatus
    from app.modules.integration.protocol_transports import ExtOperation

    rows = (
        await session.execute(
            select(ExtOperation, ExtSystem.code, ExtSystem.name, ExtSystem.protocol)
            .join(ExtSystem, ExtSystem.id == ExtOperation.sys_id)
            .where(
                ExtOperation.ontology_id == oid,
                ExtOperation.status == "active",
                ExtOperation.purpose.in_(("fetch", "probe")),
                ExtSystem.status != ExtSystemStatus.disabled,
            )
            .order_by(ExtSystem.code.asc(), ExtOperation.code.asc())
        )
    ).all()
    prefix = api_prefix("data")
    return [
        {
            "id": f"{sys_code}.{op.code}",
            "code": op.code,
            "name": op.name,
            "description": op.description or "",
            "systemCode": sys_code,
            "systemName": sys_name,
            "protocol": str(proto or "http_rest"),
            "purpose": op.purpose,
            "opKind": op.purpose,
            "inputSchema": op.input_schema or {},
            "outputSchema": op.output_schema or {},
            "boundObjectTypes": list(op.bound_object_types or []),
            "aiUsageHint": op.ai_usage_hint or "",
            "cacheTtlS": op.cache_ttl_s,
            "execute": {
                "method": "POST",
                "path": f"{prefix}/ext-systems/{sys_code}/operations/{op.code}:execute",
            },
        }
        for op, sys_code, sys_name, proto in rows
    ]


async def _metric_containers(session, oid: int, denied_metrics: set[str]) -> list[dict[str, Any]]:
    """Export published/active MetricContainer hierarchy summaries with governance permission intersection."""
    if not await relation_exists(session, "public.metric_container"):
        return []
    from app.modules.static.metric_systems import MetricContainer, MetricContainerItem

    containers = list(
        await session.scalars(
            select(MetricContainer)
            .where(
                MetricContainer.ontology_id == oid,
                MetricContainer.status.in_(("active", "published")),
            )
            .order_by(MetricContainer.seq.asc(), MetricContainer.id.asc())
        )
    )
    if not containers:
        return []
    items = list(
        await session.scalars(
            select(MetricContainerItem)
            .where(
                MetricContainerItem.ontology_id == oid,
                MetricContainerItem.container_id.in_([c.id for c in containers]),
            )
            .order_by(MetricContainerItem.seq.asc(), MetricContainerItem.id.asc())
        )
    )
    by_cid: dict[int, list[str]] = {}
    for it in items:
        if it.metric_code not in denied_metrics:
            by_cid.setdefault(it.container_id, []).append(it.metric_code)
    return [
        {
            "id": c.code,
            "code": c.code,
            "name": c.name,
            "description": c.description or "",
            "owner": c.owner or "",
            "boundObjectTypes": list(c.bound_object_types or []),
            "headlineMetricCodes": [mc for mc in (c.headline_metric_codes or []) if mc not in denied_metrics],
            "metricCodes": by_cid.get(c.id, []),
            "defaultLayout": c.default_layout,
            "status": c.status,
        }
        for c in containers
    ]


async def capabilities(
    session,
    user: CurrentUser,
    request: Request | None = None,
    *,
    ver: str | None = None,
    readable_only: bool = False,
) -> dict[str, Any]:
    if ver:
        raise AppError(
            "能力目录只提供当前版本", code="VALIDATION_FAILED", status_code=422, details={"ver": ver}
        )
    allowed = {name: _can_view(user, page) for name, page in SECTIONS}
    if not any(allowed.values()):
        raise Forbidden("没有任何能力目录分节的查看权限", details={"pages": [p for _, p in SECTIONS]})
    key_context = getattr(request.state, "api_key", None) if request is not None else None

    oid = session.info.get("ontology_id") if hasattr(session, "info") else None
    cache_ns: str | None = None
    if isinstance(oid, int) and oid > 0:
        cache_ns = await _catalog_cache_namespace(session, oid, user, key_context, readable_only)
        if cache_ns is not None:
            cached = get_cached_catalog(oid, cache_ns)
            if cached is not None:
                return cached

    access: dict[str, str] = {}
    out: dict[str, Any] = {"notes": NOTES, "omitted": []}
    objects: dict[str, ObjectType] = {}
    if allowed["objects"]:
        out["objects"], objects = await _objects(session, user, access, readable_only)
    if allowed["metrics"]:
        out["metrics"] = await _metrics(session, user)
    if allowed["functions"]:
        out["functions"] = await _functions(session)
    if allowed["actions"]:
        out["actions"] = await _actions(session, user, objects, access, key_context)
    if allowed["rules"]:
        out["rules"] = await _rules(session, user, access)
    if allowed["events"]:
        out["events"] = await _events(session, user, access, key_context)
    out["omitted"] = [
        {"section": name, "page": page, "reason": "NO_PERMISSION"}
        for name, page in SECTIONS
        if not allowed[name]
    ]
    pre_filter_objects = {o["id"] for o in out.get("objects", [])} if allowed["objects"] else set()
    pre_filter_metrics = {m["id"] for m in out.get("metrics", [])} if allowed["metrics"] else set()
    from app.modules.governance.catalog import filter_catalog
    out = await filter_catalog(session, user, out)
    post_filter_objects = {o["id"] for o in out.get("objects", [])} if allowed["objects"] else set()
    denied_objects = pre_filter_objects - post_filter_objects
    post_filter_metrics = {m["id"] for m in out.get("metrics", [])} if allowed["metrics"] else set()
    denied_metrics = pre_filter_metrics - post_filter_metrics

    if _can_view(user, "link-types") or _can_view(user, "relations") or allowed["objects"]:
        out["relations"] = await _relations(session, denied_objects)

    if allowed["interfaces"]:
        await _interface_catalog(session, out)
    if allowed["conditions"]:
        from app.modules.semantics import service as conditions
        from app.modules.semantics.models import BusinessCondition
        out["conditions"] = []
        if await conditions.ready(session):
            for row in await session.scalars(select(BusinessCondition).where(
                BusinessCondition.enabled.is_(True), BusinessCondition.retired.is_(False),
                BusinessCondition.published_version > 0)):
                try:
                    definition = await conditions.snapshot(session, user, row.code)
                    await conditions.compile_definition(session, user, definition, root=row.code, inactive_refs=True)
                    out["conditions"].append({"id": row.code, "version": row.published_version,
                                              **definition, "semanticsVersion": 2, "effect": "read_only"})
                except AppError as error:
                    if error.status_code not in (403, 404):
                        raise
    if isinstance(oid, int) and oid > 0:
        if _can_view(user, "external-systems") or allowed["objects"] or allowed["actions"]:
            out["connectors"] = await _connectors(session, oid)
        if allowed["metrics"]:
            out["metricContainers"] = await _metric_containers(session, oid, denied_metrics)
    from app.modules.office.service import capability as office_capability

    if office := await office_capability(session, user):
        out["applications"] = {"officeMaintenance": office}
    if cache_ns is not None and cache_ns == await _catalog_cache_namespace(session, oid, user, key_context, readable_only):
        set_cached_catalog(oid, cache_ns, out)
    return out


async def _interface_catalog(session, out: dict) -> None:
    """Derive interface discovery from already authorized concrete objects and properties."""
    from app.common.ontology import require_ontology_id
    from app.modules.interfaces.models import ObjectInterface, SharedProperty
    from app.modules.interfaces.service import canonical_type, shared_property_detail

    oid = require_ontology_id(session)
    shared = {row.code: row for row in await session.scalars(
        select(SharedProperty).where(SharedProperty.ontology_id == oid).order_by(SharedProperty.code))}
    out["sharedProperties"] = [shared_property_detail(row) for row in shared.values()]
    out["interfaces"] = []
    objects = {obj["id"]: obj for obj in out.get("objects", [])}
    for obj in objects.values():
        obj["interfaces"] = []
    from app.modules.interfaces.inheritance import graph, slots as inherited_slots, members as inherited_members
    definitions = await graph(session)
    for row in await session.scalars(select(ObjectInterface).where(
            ObjectInterface.ontology_id == oid).order_by(ObjectInterface.code)):
        resolved = []
        for slot in inherited_slots(row.code, definitions):
            prop = shared.get(slot.get("propertyId"))
            if prop is not None:
                resolved.append({"id": prop.code, "name": prop.name, "type": canonical_type(prop.type),
                                 "unit": prop.unit or "", "description": prop.description or "",
                                 "required": bool(slot.get("required"))})
        members = []
        required = {prop["id"] for prop in resolved if prop["required"]}
        slots = {prop["id"] for prop in resolved}
        for member in inherited_members(row.code, definitions):
            obj = objects.get(member.get("objectType"))
            if obj is None:
                continue
            visible = {prop["api"] for prop in obj["properties"]}
            mapping = {key: value for key, value in (member.get("mapping") or {}).items()
                       if key in slots and value in visible}
            if not required.issubset(mapping):
                continue
            members.append({"objectType": obj["id"], "name": obj["name"], "mapping": mapping,
                            "rowAccess": obj.get("rowAccess")})
            obj["interfaces"].append({"id": row.code, "mapping": mapping})
        out["interfaces"].append({"id": row.code, "name": row.name, "description": row.description or "",
                                  "lockVersion": row.lock_version, "parents": row.parents or [], "properties": resolved,
                                  "implementations": members,
                                  "query": {"method": "POST", "path": api_prefix("qa") + f"/interfaces/{row.code}/search",
                                            "scope": "objects:read"}})
