"""问数 MCP 服务：问数专属工具 + 平台工具导出（`GET /machine/tools?format=mcp`）的同一份清单。

- 入口：`POST /api/qa/v1/mcp`，MCP Streamable HTTP 的无状态子集（JSON-RPC 2.0，单请求单响应，
  `application/json`；不开 SSE 通道、不发服务端通知）。方法：`initialize` / `notifications/initialized` /
  `ping` / `tools/list` / `tools/call`。协议形状按 MCP 规范（2025-06-18）自写，不引第三方 SDK
  （官方 `mcp` Python SDK 是 MIT，可替换；pyproject 不归问数管，见 handoff）。
- 工具：
  - 问数专属（本文件）：`qa_ask`、`metric_query`（objects:read）。
  - `object_query`（objects:read）：转发到平台 `POST /machine/objects:query`，不另写对象查询。
  - 动作 / 事件 / 函数：清单就是 `machine.tools.export(..., "mcp")`（能力目录 + 密钥 scope / 白名单 +
    执行策略过滤，归 palantir），调用按导出的 binding 转发到平台机器接口（同一调用身份的请求头，
    动作带 Idempotency-Key），鉴权 / 策略 / 配额都由目标接口自己执行；问数不复制这些规则。
- 鉴权：入口 `require_api_scope("meta:read")`（同工具清单接口）；每个工具再按自己的 scope 校验，
  没有 → JSON-RPC 错误 -32001，`tools/list` 也只列有权的。qa_ask 回答里的告警引用需要 dynamic:read
  （没有就去掉）；qa_ask 落成动作建议时只回建议卡（dry-run 明细另需 actions:dry-run 且动作在密钥白名单内），
  从不暂存或执行——要执行就调导出的动作工具。人工会话（无密钥）按各工具底层接口原有的功能权限 / 行级范围校验。
- tools/list 里的取值范围（objectType / metric 枚举）取自能力目录（`static.capabilities`），不自建。
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from app.common.auth import CurrentUserDep, can_author_ontology, check_func
from app.core.errors import AppError
from app.db.session import SessionDep
from app.modules.admin.api_keys import enforce_api_allowlist, require_api_scope
from app.modules.admin.model_settings import ModelRuntime
from app.modules.qa import chain
from app.modules.qa.llm import LLMClient, configured_runtime, get_llm
from app.modules.qa.mcp_builder import (
    ParamError as _ParamError,
    get_prompt as _get_prompt,
    list_prompts as _list_prompts,
    parse_ontology_id_arg as _parse_ontology_id_arg,
    register_builder_tools as _register_builder_tools,
    run_in_workspace as _run_in_workspace,
)

# 转发到平台机器接口时沿用的调用身份请求头（Origin 用于同源浏览器内的会话调用通过 CSRF 校验）
FORWARD_HEADERS = ("authorization", "cookie", "origin", "x-ontology-id", "x-data-purpose", "x-demo-as")

PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "rengu-qa", "title": "仁谷本体与问数 MCP", "version": "1.2"}
# JSON-RPC 错误码：标准码 + 本服务自定义（-32001 权限不足）
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32700, -32600, -32601, -32602
FORBIDDEN = -32001
MAX_BATCH_SIZE = 10
_SAFE_HOST_RE = re.compile(r"^[A-Za-z0-9.\-:\[\]]{1,255}$")

mcp = APIRouter()


async def mcp_llm(
    runtime: Annotated[ModelRuntime | None, Depends(configured_runtime)] = None,
) -> LLMClient | AppError:
    """问数大模型；没配 / 停用时不让整个 MCP 入口 503，只让 qa_ask 报错。测试覆盖这个依赖。"""
    try:
        return get_llm(runtime)
    except AppError as e:
        return e


@dataclass
class Ctx:
    session: Any
    user: Any
    request: Request
    llm: LLMClient | AppError
    opener: Callable


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    scope: str
    schema: dict[str, Any]
    run: Callable[[Ctx, dict[str, Any]], Awaitable[Any]]
    manage_pages: tuple[str, ...] = ()
    read_only: bool = True

    def listing(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.schema,
            "annotations": {"readOnlyHint": self.read_only, "destructiveHint": False, "openWorldHint": False},
        }


def _key_scopes(request: Request) -> tuple[str, ...] | None:
    ctx = getattr(request.state, "api_key", None)
    return None if ctx is None else tuple(ctx.scopes)


def _tool_allowed(c: Ctx, tool: Tool) -> bool:
    scopes = _key_scopes(c.request)
    func = getattr(c.user, "func", None) or {}
    if tool.scope == "ontology:build":
        if not can_author_ontology(c.user):
            return False
        if scopes is not None and "ontology:build" not in scopes:
            return False
        return all(func.get(page) == "manage" for page in tool.manage_pages)
    if tool.manage_pages:
        return scopes is None and all(func.get(page) == "manage" for page in tool.manage_pages)
    return scopes is None or tool.scope in scopes


# ---------------------------------------------------------------- 工具实现（都走已有服务，进程内调用）


async def _qa_ask(c: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    if set(args) - {"question", "ontologyId"}:
        raise _ParamError("qa_ask 仅支持 question 与可选 ontologyId")
    target_oid = _parse_ontology_id_arg(args)
    question = str(args.get("question") or "").strip()
    if not question or len(question) > 500:
        raise _ParamError("question 必填，最多 500 字")
    if isinstance(c.llm, AppError):
        raise c.llm
    from sqlalchemy.exc import DBAPIError

    from app.modules.qa.router import QaSqlFailed

    async def _run(ws_session: Any, ws_user: Any) -> dict[str, Any]:
        if _key_scopes(c.request) is None:  # 人工会话：同工作台
            check_func(ws_user, "qa-workbench", "view")
        else:  # 密钥：objects:read 带的对象读取页面权限
            from app.modules.qa.object_source import check_object_read

            check_object_read(ws_user)
        try:
            async with c.opener(ws_user.ontology_id) as conn:
                kind, snap, rows, elapsed, _sql = await chain.answer(
                    ws_session,
                    conn,
                    c.llm,
                    ws_user,
                    question,
                    request=c.request,
                    # 决策评估的调用方：AI（MCP 问数）；没有会话轮次，轮次号用一次性编号
                    caller={"aiSessionId": "mcp", "aiRoundId": f"MCP-{uuid.uuid4().hex[:12]}", "agent": "qa-mcp"},
                )
        except DBAPIError as e:  # 同工作台：生成的 SQL 执行出错 → 换个问法（SQL 本身不出接口）
            raise QaSqlFailed(details={"reason": type(e.orig).__name__ if e.orig else type(e).__name__}) from e
        out = dict(snap)
        answer = out.get("answer")
        scopes = _key_scopes(c.request)
        if isinstance(answer, dict) and answer.get("card") == "action":
            answer = out["answer"] = _action_for_machine(answer, scopes, c.request)
        if isinstance(answer, dict) and scopes is not None and "dynamic:read" not in scopes:
            # 告警 / 规则命中 / 动态摘要属于动态层：密钥要有 dynamic:read（链路本身也按页面权限取，这里兜底）
            out["answer"] = {
                k: v for k, v in answer.items() if k not in ("alerts", "dynamicSummary", "dynamicSummaries")
            }
        return {"kind": kind, "rowCount": rows, "elapsedMs": elapsed, **out}

    return await _run_in_workspace(c, target_oid, _run, require_write=False)


def _action_for_machine(answer: dict[str, Any], scopes: tuple[str, ...] | None, request: Request) -> dict:
    """机器调用方的动作建议：没有 actions:dry-run（或动作不在密钥白名单）→ 去掉校验明细；永不带执行入口。"""
    out = dict(answer)
    action = dict(out.get("action") or {})
    allowed = scopes is None or "actions:dry-run" in scopes
    if allowed:
        try:
            enforce_api_allowlist(request, action_type=action.get("type"))
        except AppError:
            allowed = False
    if not allowed:
        action.pop("dryRun", None)
        action["dryRunHidden"] = "需要 actions:dry-run 权限"
    if isinstance(action.get("decision"), dict):  # 决策评估候选：同样按密钥收窄试运行明细，去掉暂存入口
        recs = []
        for rec in action["decision"].get("recommendations") or []:
            rec = {k: v for k, v in rec.items() if k != "handoff"}
            if scopes is not None and "actions:dry-run" not in scopes:
                rec.pop("dryRun", None)
            recs.append(rec)
        action["decision"] = {**action["decision"], "recommendations": recs}
    action["canStage"] = False  # MCP 只建议；暂存 / 确认只在问数工作台或动作中心由人完成
    out["action"] = action
    return out


def _forward_base_url(request: Request) -> str:
    """Build safe same-scheme/host base URL so forwarded browser Cookie calls pass CSRF Origin checks."""
    scheme = request.url.scheme if request.url.scheme in ("http", "https") else "http"
    raw_host = (request.headers.get("host") or request.url.netloc or "").strip()
    if raw_host and _SAFE_HOST_RE.fullmatch(raw_host):
        return f"{scheme}://{raw_host}"
    return "http://127.0.0.1"


async def _forward(
    c: Ctx,
    method: str,
    path: str,
    body: Any,
    extra: dict[str, str] | None = None,
    *,
    ontology_id: int | None = None,
) -> Any:
    """进程内转发到平台机器接口（同一应用、同一调用身份与真实来源地址）：目标接口自己做鉴权 / 策略 / 配额 / 审计。"""
    import httpx

    from app.modules.admin.api_keys import forwarded_quota_covered

    headers = {k: v for k, v in c.request.headers.items() if k.lower() in FORWARD_HEADERS}
    if ontology_id is not None:
        headers = {k: v for k, v in headers.items() if k.lower() != "x-ontology-id"}
        headers["X-Ontology-Id"] = str(ontology_id)
    orig_host = c.request.client.host if c.request.client and c.request.client.host else "127.0.0.1"
    orig_port = c.request.client.port if c.request.client and c.request.client.port is not None else 0
    transport = httpx.ASGITransport(app=c.request.app, client=(orig_host, orig_port))
    base_url = _forward_base_url(c.request)
    api_key_ctx = getattr(getattr(c.request, "state", None), "api_key", None)
    key_id = getattr(api_key_ctx, "key_id", None) if api_key_ctx is not None else None
    with forwarded_quota_covered(key_id):
        async with httpx.AsyncClient(transport=transport, base_url=base_url, timeout=60) as cli:
            res = await cli.request(method, path, json=body, headers={**headers, **(extra or {})})
    try:
        data = res.json()
    except ValueError:
        data = {"text": res.text}
    if res.status_code >= 400:
        err = data.get("error") if isinstance(data, dict) and isinstance(data.get("error"), dict) else data
        raise _Remote(res.status_code, err)
    return data


class _Remote(Exception):
    def __init__(self, status: int, body: Any):
        super().__init__(status)
        self.status, self.body = status, body


async def _object_query(c: Ctx, args: dict[str, Any]) -> Any:
    from app.core.config import api_prefix

    if set(args) - {"ontologyId", "objectType", "kw", "filters", "sort", "page", "size"}:
        raise _ParamError("object_query 包含未支持的字段")
    target_oid = _parse_ontology_id_arg(args)
    if not str(args.get("objectType") or "").strip():
        raise _ParamError("objectType 必填")
    body = {k: v for k, v in args.items() if k in ("objectType", "kw", "filters", "sort", "page", "size")}
    out = await _forward(c, "POST", f"{api_prefix('ontology')}/machine/objects:query", body, ontology_id=target_oid)
    if isinstance(out, dict):
        out.pop("facets", None)
    return out


async def _machine_tools(c: Ctx) -> dict[str, Any]:
    """平台工具导出（同 `GET /machine/tools?format=mcp`）；读不到（无权 / 出错）就当没有。"""
    from app.modules.machine import tools as machine

    try:
        async with c.session.begin_nested():
            return await machine.export(c.session, c.user, c.request, "mcp")
    except Exception:
        return {"tools": [], "bindings": {}}


def _idempotency_key(c: Ctx, name: str, args: dict[str, Any], rid: Any) -> str:
    import hashlib

    who = getattr(getattr(c.request.state, "api_key", None), "key_id", None) or getattr(c.user, "id", "")
    raw = json.dumps([str(who), name, args, rid], ensure_ascii=False, sort_keys=True, default=str)
    return "mcp-" + hashlib.sha256(raw.encode()).hexdigest()[:40]


async def _metric_query(c: Ctx, args: dict[str, Any]) -> Any:
    from pydantic import ValidationError
    from app.modules.qa.metric_query import MetricQueryIn
    from app.modules.static.metric_trial import evaluate_metric

    if set(args) - {"ontologyId", "metric", "days", "period", "snapshot", "metricVersion", "releaseVersion", "at", "groupBy", "filters"}:
        raise _ParamError("指标工具包含未支持的字段，不能忽略时间、分组或过滤条件")
    target_oid = _parse_ontology_id_arg(args)
    code = str(args.get("metric") or "").strip()
    if not code or len(code) > 64:
        raise _ParamError("metric 必填（指标编号）")
    values = {key: value for key, value in args.items() if key not in ("metric", "ontologyId")}
    values.setdefault("snapshot", False)
    values.setdefault("period", "none" if values["snapshot"] else "day")
    try:
        query = MetricQueryIn.model_validate(values)
    except ValidationError:
        raise _ParamError("指标时间、版本、分组或筛选参数不符合查询合同") from None

    async def _run(ws_session: Any, ws_user: Any) -> Any:
        ws_session.info["data_purpose"] = c.request.headers.get("X-Data-Purpose") or None
        return await evaluate_metric(
            ws_session, ws_user, code,
            days=query.days, period=query.period, snapshot=query.snapshot, at=query.at,
            metric_version=query.metric_version, ver=query.release_version,
            group_by=query.group_by, filters=query.filters,
        )

    return await _run_in_workspace(c, target_oid, _run, require_write=False)


def _int(args: dict[str, Any], key: str, default: int, lo: int, hi: int) -> int:
    v = args.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise _ParamError(f"{key} 须为 {lo}–{hi} 的整数")
    return v


_STR = {"type": "string"}
_OID_PROP = {
    "type": "integer",
    "minimum": 1,
    "description": "可选：目标本体工作空间 ID；省略时使用请求头 X-Ontology-Id 对应工作空间",
}


async def _condition_facts(c: Ctx, args: dict[str, Any]) -> Any:
    from app.modules.semantics.maintenance import facts
    from app.modules.semantics.schemas import FactQuery

    target_oid = _parse_ontology_id_arg(args)
    payload = {k: v for k, v in args.items() if k != "ontologyId"}
    try:
        body = FactQuery.model_validate(payload)
    except ValueError as error:
        raise _ParamError(str(error)) from None

    async def _run(ws_session: Any, ws_user: Any) -> Any:
        return await facts(ws_session, ws_user, body.id, after=body.after, size=body.size)

    return await _run_in_workspace(c, target_oid, _run, require_write=False)


async def _condition_query(c: Ctx, args: dict[str, Any]) -> Any:
    from app.modules.semantics.schemas import Evaluation
    from app.modules.semantics.service import evaluate

    target_oid = _parse_ontology_id_arg(args)
    code = args.get("id")
    if not isinstance(code, str) or not 1 <= len(code) <= 64:
        raise _ParamError("请选择已发布业务条件编号")
    try:
        body = Evaluation.model_validate({k: v for k, v in args.items() if k not in ("id", "ontologyId")})
    except ValueError as error:
        raise _ParamError(str(error)) from None

    async def _run(ws_session: Any, ws_user: Any) -> Any:
        return await evaluate(ws_session, ws_user, code, body.version, body.object_id)

    return await _run_in_workspace(c, target_oid, _run, require_write=False)


async def _capabilities_get(c: Ctx, args: dict[str, Any]) -> Any:
    from app.modules.static.capabilities import capabilities

    if set(args) - {"section", "ontologyId"}:
        raise _ParamError("capabilities_get 仅支持可选 section / ontologyId 字段")
    target_oid = _parse_ontology_id_arg(args)
    section = args.get("section")
    valid_sections = (
        "objects", "sharedProperties", "interfaces", "metrics", "functions",
        "conditions", "actions", "rules", "events",
    )
    if section is not None and section not in valid_sections:
        raise _ParamError(f"section 须为 {', '.join(valid_sections)} 之一")

    async def _run(ws_session: Any, ws_user: Any) -> Any:
        cat = await capabilities(ws_session, ws_user, c.request)
        if section is not None:
            return {"ontologyId": ws_user.ontology_id, "section": section, "items": cat.get(section, []), "omitted": cat.get("omitted", [])}
        return {"ontologyId": ws_user.ontology_id, **cat}

    return await _run_in_workspace(c, target_oid, _run, require_write=False)


async def _interface_search(c: Ctx, args: dict[str, Any]) -> Any:
    from urllib.parse import quote
    from app.core.config import api_prefix

    allowed = {"ontologyId", "interfaceId", "page", "size", "filters", "where", "sort", "groupBy", "aggregates"}
    if set(args) - allowed:
        raise _ParamError("interface_search 包含未支持的字段")
    target_oid = _parse_ontology_id_arg(args)
    iface_id = str(args.get("interfaceId") or "").strip()
    if not iface_id or len(iface_id) > 64 or "/" in iface_id:
        raise _ParamError("interfaceId 必填")
    body = {k: v for k, v in args.items() if k not in ("interfaceId", "ontologyId")}
    return await _forward(
        c, "POST", f"{api_prefix('qa')}/interfaces/{quote(iface_id, safe='')}/search", body, ontology_id=target_oid
    )


async def _ontology_action_execute(c: Ctx, args: dict[str, Any]) -> Any:
    from urllib.parse import quote
    from app.core.config import api_prefix

    allowed = {"ontologyId", "actionId", "objKind", "objId", "params", "expectedTypeVersion", "idempotencyKey"}
    if set(args) - allowed:
        raise _ParamError("ontology_action_execute 包含未支持的字段")
    target_oid = _parse_ontology_id_arg(args)
    action_id = str(args.get("actionId") or "").strip()
    if not action_id or len(action_id) > 64 or not re.fullmatch(r"[A-Za-z0-9_.:-]+", action_id):
        raise _ParamError("actionId 必填（来自 capabilities_get 的 actions[].id）")
    idem_key = args.get("idempotencyKey")
    if not isinstance(idem_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", idem_key):
        raise _ParamError("idempotencyKey 必填，须为 1–80 位字母、数字、下划线或连字符")
    params = args.get("params")
    if params is not None and not isinstance(params, dict):
        raise _ParamError("params 须为对象")
    body = {
        k: v
        for k, v in args.items()
        if k in ("objKind", "objId", "params", "expectedTypeVersion") and v is not None
    }
    body.setdefault("params", {})
    return await _forward(
        c,
        "POST",
        f"{api_prefix('ontology')}/machine/actions/{quote(action_id, safe='')}:execute",
        body,
        extra={"Idempotency-Key": idem_key},
        ontology_id=target_oid,
    )


async def _ontology_action_run_get(c: Ctx, args: dict[str, Any]) -> Any:
    from app.core.config import api_prefix

    if set(args) - {"ontologyId", "runId"}:
        raise _ParamError("ontology_action_run_get 仅支持 runId 与可选 ontologyId")
    target_oid = _parse_ontology_id_arg(args)
    run_id = args.get("runId")
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_id):
        raise _ParamError("runId 必填，须为有效运行编号")
    return await _forward(
        c, "GET", f"{api_prefix('ontology')}/machine/action-runs/{run_id}", None, ontology_id=target_oid
    )


async def _builder_datasources_list(c: Ctx, args: dict[str, Any]) -> Any:
    from sqlalchemy import select
    from app.common.ontology import require_ontology_id
    from app.modules.data.models import Datasource, ExternalReadBinding, GovernedBinding

    if set(args) - {"ontologyId"}:
        raise _ParamError("builder_datasources_list 仅接受可选 ontologyId")
    target_oid = _parse_ontology_id_arg(args)

    async def _run(ws_session: Any, ws_user: Any) -> Any:
        check_func(ws_user, "connections", "manage")
        oid = require_ontology_id(ws_session)
        sources = list(await ws_session.scalars(select(Datasource).where(Datasource.ontology_id == oid).order_by(Datasource.code)))
        bindings = list(await ws_session.scalars(select(GovernedBinding).where(GovernedBinding.ontology_id == oid).order_by(GovernedBinding.object_code)))
        ext_bindings = list(await ws_session.scalars(select(ExternalReadBinding).where(ExternalReadBinding.ontology_id == oid).order_by(ExternalReadBinding.object_code)))
        return {
            "ontologyId": oid,
            "datasources": [
                {
                    "code": s.code,
                    "name": s.name,
                    "type": getattr(s.type, "value", str(s.type)),
                    "status": getattr(s.status, "value", str(s.status)),
                    "database": s.database,
                }
                for s in sources
            ],
            "governedBindings": [
                {
                    "objectCode": b.object_code,
                    "tableName": b.table_name,
                    "readColumns": list(b.read_columns or []),
                    "writeColumns": list(b.write_columns or []),
                }
                for b in bindings
            ],
            "externalBindings": [
                {
                    "objectCode": b.object_code,
                    "datasourceCode": b.datasource_code,
                    "schemaName": b.schema_name,
                    "tableName": b.table_name,
                    "readColumns": list(b.read_columns or []),
                }
                for b in ext_bindings
            ],
        }

    return await _run_in_workspace(c, target_oid, _run, require_write=False)


async def _builder_provision_managed_table(c: Ctx, args: dict[str, Any]) -> Any:
    from app.modules.data.managed_storage import provision_managed_object

    if set(args) - {"objectCode", "ontologyId"}:
        raise _ParamError("builder_provision_managed_table 仅接受 objectCode / 可选 ontologyId")
    target_oid = _parse_ontology_id_arg(args)
    code = str(args.get("objectCode") or "").strip()
    if not code or len(code) > 64:
        raise _ParamError("objectCode 必填")

    async def _run(ws_session: Any, ws_user: Any) -> Any:
        check_func(ws_user, "object-types", "manage")
        check_func(ws_user, "connections", "manage")
        out = await provision_managed_object(ws_session, ws_user, code)
        return {"ontologyId": ws_user.ontology_id, **out}

    return await _run_in_workspace(c, target_oid, _run, require_write=True)


async def _builder_function_save(c: Ctx, args: dict[str, Any]) -> Any:
    from pydantic import ValidationError
    from app.modules.functions import service as fn_service
    from app.modules.functions.schemas import CreateIn, SaveIn

    target_oid = _parse_ontology_id_arg(args)
    fn_code = args.get("functionCode")
    payload = {k: v for k, v in args.items() if k not in ("functionCode", "ontologyId")}

    async def _run(ws_session: Any, ws_user: Any) -> Any:
        check_func(ws_user, "functions", "manage")
        try:
            if fn_code:
                if not isinstance(fn_code, str) or not 1 <= len(fn_code) <= 64:
                    raise _ParamError("functionCode 须为1至64位函数编号")
                parsed = SaveIn.model_validate(payload)
                out = await fn_service.save(ws_session, ws_user, parsed, fn_code)
            else:
                parsed = CreateIn.model_validate(payload)
                out = await fn_service.save(ws_session, ws_user, parsed)
        except ValidationError as exc:
            raise _ParamError(str(exc)) from None
        return {"ontologyId": ws_user.ontology_id, **out}

    return await _run_in_workspace(c, target_oid, _run, require_write=True)


async def _fetch_connector(c: Ctx, args: dict[str, Any]) -> Any:
    from sqlalchemy import select
    from app.common.ontology import require_ontology_id
    from app.core.errors import Forbidden, NotFound
    from app.modules.integration.models import ExtSystem, ExtSystemStatus
    from app.modules.integration.protocol_transports import ExtOperation, execute_connector_operation

    allowed = {"ontologyId", "systemCode", "operationCode", "inputs", "bypassCache"}
    if set(args) - allowed:
        raise _ParamError("fetch_connector 包含未支持的字段")
    target_oid = _parse_ontology_id_arg(args)
    sys_code = str(args.get("systemCode") or "").strip()
    op_code = str(args.get("operationCode") or "").strip()
    if not sys_code or len(sys_code) > 64 or not op_code or len(op_code) > 64:
        raise _ParamError("systemCode 与 operationCode 均必填且最多 64 字符")
    inputs = args.get("inputs")
    if inputs is not None and not isinstance(inputs, dict):
        raise _ParamError("inputs 须为 JSON 对象")
    bypass_cache = args.get("bypassCache", False)
    if not isinstance(bypass_cache, bool):
        raise _ParamError("bypassCache 须为布尔值")

    async def _run(ws_session: Any, ws_user: Any) -> Any:
        if _key_scopes(c.request) is None:
            check_func(ws_user, "external-systems", "view")
        else:
            from app.modules.qa.object_source import check_object_read

            check_object_read(ws_user)
        oid = require_ontology_id(ws_session)
        sys_row = await ws_session.scalar(
            select(ExtSystem).where(ExtSystem.ontology_id == oid, ExtSystem.code == sys_code)
        )
        if sys_row is None:
            raise NotFound(f"外部系统/连接器不存在：{sys_code}")
        sys_status = getattr(sys_row, "status", None)
        if sys_status in (ExtSystemStatus.disabled, "停用", "disabled"):
            raise AppError(f"外部系统/连接器已停用：{sys_code}", code="CONNECTOR_DISABLED", status_code=409)
        op_row = await ws_session.scalar(
            select(ExtOperation).where(
                ExtOperation.ontology_id == oid,
                ExtOperation.sys_id == sys_row.id,
                ExtOperation.code == op_code,
                ExtOperation.status == "active",
            )
        )
        if op_row is None:
            raise NotFound(f"外部操作不存在或已停用：{sys_code}.{op_code}")
        if op_row.purpose != "fetch":
            raise Forbidden(
                f"MCP fetch_connector 仅允许调用已启用的只读 fetch 操作，禁止调用 {op_row.purpose}",
                code="CONNECTOR_FETCH_ONLY",
                details={"systemCode": sys_code, "operationCode": op_code, "purpose": op_row.purpose},
            )
        return await execute_connector_operation(
            ws_session,
            ws_user,
            sys_code,
            op_code,
            dict(inputs or {}),
            caller_kind="mcp",
            bypass_cache=bypass_cache,
        )

    return await _run_in_workspace(c, target_oid, _run, require_write=False)


async def _query_timeseries(c: Ctx, args: dict[str, Any]) -> Any:
    from pydantic import ValidationError
    from sqlalchemy import select
    from app.common.ontology import require_ontology_id
    from app.core.errors import NotFound
    from app.modules.data.iotdb_source import IoTDBQueryIn, query_iotdb_timeseries
    from app.modules.data.models import Datasource, DsType

    allowed = {
        "ontologyId",
        "datasourceCode",
        "pathOrTable",
        "devicePath",
        "table",
        "measurements",
        "mode",
        "agg",
        "startTime",
        "endTime",
        "start",
        "end",
        "interval",
        "tagFilters",
        "limit",
    }
    if set(args) - allowed:
        raise _ParamError("query_timeseries 包含未支持的字段")
    target_oid = _parse_ontology_id_arg(args)
    payload: dict[str, Any] = {
        "datasourceCode": args.get("datasourceCode"),
        "pathOrTable": args.get("pathOrTable") or args.get("devicePath") or args.get("table") or "",
    }
    if "measurements" in args and args["measurements"] is not None:
        payload["measurements"] = args["measurements"]
    if "mode" in args and args["mode"] is not None:
        payload["mode"] = args["mode"]
    if "agg" in args and args["agg"] is not None:
        payload["agg"] = args["agg"]
    if args.get("startTime") is not None or args.get("start") is not None:
        payload["startTime"] = args.get("startTime") if args.get("startTime") is not None else args.get("start")
    if args.get("endTime") is not None or args.get("end") is not None:
        payload["endTime"] = args.get("endTime") if args.get("endTime") is not None else args.get("end")
    if args.get("interval") is not None:
        payload["interval"] = args["interval"]
    if args.get("tagFilters") is not None:
        payload["tagFilters"] = args["tagFilters"]
    if args.get("limit") is not None:
        payload["limit"] = args["limit"]
    try:
        query = IoTDBQueryIn.model_validate(payload)
    except ValidationError as exc:
        raise _ParamError(str(exc)) from None

    async def _run(ws_session: Any, ws_user: Any) -> Any:
        if _key_scopes(c.request) is None:
            check_func(ws_user, "connections", "view")
        else:
            from app.modules.qa.object_source import check_object_read

            check_object_read(ws_user)
        oid = require_ontology_id(ws_session)
        ds = await ws_session.scalar(
            select(Datasource).where(Datasource.ontology_id == oid, Datasource.code == query.datasource_code)
        )
        if ds is None:
            raise NotFound(f"IoTDB 数据源不存在：{query.datasource_code}")
        ds_type = getattr(ds, "type", None)
        if ds_type is not None and ds_type not in (DsType.iotdb, DsType.iotdb.value, "iotdb"):
            raise AppError(f"数据源「{ds.code}」不是 Apache IoTDB 时序数据源", code="DATASOURCE_TYPE_INVALID", status_code=422)
        return await query_iotdb_timeseries(
            ws_session,
            query.datasource_code,
            path_or_table=query.path_or_table,
            measurements=query.measurements,
            mode=query.mode,
            agg=query.agg,
            start_time=query.start_time,
            end_time=query.end_time,
            interval=query.interval,
            tag_filters=query.tag_filters,
            limit=query.limit,
        )

    return await _run_in_workspace(c, target_oid, _run, require_write=False)


async def _evaluate_metric_system(c: Ctx, args: dict[str, Any]) -> Any:
    from pydantic import ValidationError
    from app.modules.static.metric_systems import EvaluateSystemIn, evaluate_metric_system

    allowed = {"ontologyId", "mode", "rootMetricCode", "containerCodes", "filters"}
    if set(args) - allowed:
        raise _ParamError("evaluate_metric_system 包含未支持的字段")
    target_oid = _parse_ontology_id_arg(args)
    raw = {k: v for k, v in args.items() if k != "ontologyId"}
    try:
        body = EvaluateSystemIn.model_validate(raw)
    except ValidationError as exc:
        raise _ParamError(str(exc)) from None

    async def _run(ws_session: Any, ws_user: Any) -> Any:
        if _key_scopes(c.request) is not None:
            from app.modules.qa.object_source import check_object_read

            check_object_read(ws_user)
        return await evaluate_metric_system(body, ws_session, ws_user)

    return await _run_in_workspace(c, target_oid, _run, require_write=False)


TOOLS: dict[str, Tool] = {
    t.name: t
    for t in (
        Tool(
            "qa_ask",
            "问数",
            "用自然语言问当前或指定工作空间的数据，返回回答卡（文字 / 结果表 / 引用）。只读；不建会话。"
            "问题是要“做一件事”时只回动作建议，不会执行。",
            "objects:read",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "question": {**_STR, "maxLength": 500, "description": "问题"},
                },
                "required": ["question"],
                "additionalProperties": False,
            },
            _qa_ask,
        ),
        Tool(
            "object_query",
            "对象查询",
            "按对象类型 + 关键词 + 属性筛选 + 排序分页取对象行"
            "（平台 POST /machine/objects:query，支持可选 ontologyId 跨工作空间查询，按调用身份的行级范围）。",
            "objects:read",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "objectType": {
                        **_STR,
                        "description": "对象类型编码（GET /meta/capabilities 的 objects[].id）",
                    },
                    "kw": {**_STR, "maxLength": 100, "description": "关键词"},
                    "filters": {
                        "type": "object",
                        "description": "属性 api 名 → 取值列表，或 {min,max}（数值 / 时间闭区间）",
                    },
                    "sort": {**_STR, "description": "属性 api 名，前缀 - 倒序"},
                    "page": {"type": "integer", "minimum": 1, "default": 1},
                    "size": {"type": "integer", "minimum": 1, "maximum": 200, "default": 20},
                },
                "required": ["objectType"],
                "additionalProperties": False,
            },
            _object_query,
        ),
        Tool(
            "metric_query",
            "指标查询",
            "按已发布指标定义计算最近 N 天的指标值（按日 / 周 / 月分组；支持可选 ontologyId，当前身份可见数据）。",
            "objects:read",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "metric": {
                        **_STR,
                        "description": "指标编号（GET /meta/capabilities 的 metrics[].id，trialReady）",
                    },
                    "days": {"type": "integer", "minimum": 1, "maximum": 93, "default": 30},
                    "period": {"type": "string", "enum": ["day", "week", "month", "none"], "default": "day"},
                    "snapshot": {"type": "boolean", "default": False, "description": "整体快照，不限定时间；不能同时给days/period"},
                    "metricVersion": {**_STR, "description": "已保存的固定指标口径版本，如v1"},
                    "releaseVersion": {**_STR, "description": "完整本体发布版本，须与口径版本一致"},
                    "at": {**_STR, "description": "带时区的时间截止，作用于当前数据的业务时间字段"},
                    "groupBy": {"type": "array", "items": _STR, "maxItems": 6,
                                "description": "关系指标声明的维度编号，空数组表示整体汇总"},
                    "filters": {"type": "object", "description": "维度编号到真实类型取值数组的筛选"},
                },
                "required": ["metric"],
                "additionalProperties": False,
            },
            _metric_query,
        ),
        Tool("condition_evaluate", "业务条件核验", "按固定版本核验已发布业务条件，返回实际事实与推导证据。无需调用模型。编号从能力发现服务取得。", "objects:read",
             {"type": "object", "properties": {"ontologyId": _OID_PROP, "id": {"type": "string", "minLength": 1, "maxLength": 64},
              "version": {"type": "integer", "minimum": 1}, "objectId": {"type": "string", "minLength": 1, "maxLength": 128}},
              "required": ["id", "version", "objectId"], "additionalProperties": False}, _condition_query),
        Tool("condition_facts", "持续维护的条件事实", "分页读取本人权限及用途范围下的维护事实。过期、撤回、待重算返回未知，业务验收仍须独立核验。", "objects:read",
             {"type": "object", "properties": {"ontologyId": _OID_PROP, "id": {"type": "string", "minLength": 1, "maxLength": 64},
              "after": {"type": "integer", "minimum": 0}, "size": {"type": "integer", "minimum": 1, "maximum": 50}},
              "required": ["id"], "additionalProperties": False}, _condition_facts),
        Tool(
            "capabilities_get",
            "能力目录发现",
            "读取当前或指定工作空间的可见能力目录（对象、共享属性、接口、指标、函数、业务条件、动作、规则、事件）。",
            "meta:read",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "section": {
                        "type": "string",
                        "enum": [
                            "objects", "sharedProperties", "interfaces", "metrics",
                            "functions", "conditions", "actions", "rules", "events",
                        ],
                        "description": "可选：只读取指定分节",
                    },
                },
                "additionalProperties": False,
            },
            _capabilities_get,
        ),
        Tool(
            "interface_search",
            "共享接口查询",
            "按共享属性合同跨实现对象筛选、排序、分组和精确聚合（POST /api/qa/v1/interfaces/{id}/search，支持可选 ontologyId）。",
            "objects:read",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "interfaceId": {**_STR, "minLength": 1, "maxLength": 64, "description": "共享接口编号（interfaces[].id）"},
                    "page": {"type": "integer", "minimum": 1, "default": 1},
                    "size": {"type": "integer", "minimum": 1, "maximum": 200, "default": 20},
                    "filters": {"type": "array", "items": {"type": "object"}},
                    "where": {"type": "object"},
                    "sort": {"type": "array", "items": {"type": "object"}},
                    "groupBy": {"type": "array", "items": _STR, "maxItems": 5},
                    "aggregates": {"type": "array", "items": {"type": "object"}, "maxItems": 10},
                },
                "required": ["interfaceId"],
                "additionalProperties": False,
            },
            _interface_search,
        ),
        Tool(
            "ontology_action_execute",
            "跨工作空间执行本体动作",
            "按 capabilities_get 获取的动作编号在当前或指定工作空间执行动作（转发到 POST /machine/actions/{actionId}:execute，严格校验 actions:execute 范围、白名单、执行策略与幂等键）。适合新建工作空间后无需重连直接录入或修改业务数据。",
            "actions:execute",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "actionId": {**_STR, "minLength": 1, "maxLength": 64, "description": "动作类型编号（capabilities_get 的 actions[].id）"},
                    "objKind": {**_STR, "description": "目标对象类型编码（新建动作可省略或填目标对象编码）"},
                    "objId": {**_STR, "description": "目标对象实例主键（修改/流转动作填写）"},
                    "params": {"type": "object", "default": {}, "description": "符合动作参数合同的键值对象"},
                    "expectedTypeVersion": {**_STR, "description": "建议传入能力目录中的动作版本，防止定义变更错配"},
                    "idempotencyKey": {**_STR, "pattern": "^[A-Za-z0-9_-]{1,80}$", "description": "必填稳定幂等键（1–80 位字母/数字/下划线/连字符）"},
                },
                "required": ["actionId", "idempotencyKey"],
                "additionalProperties": False,
            },
            _ontology_action_execute,
            read_only=False,
        ),
        Tool(
            "ontology_action_run_get",
            "跨工作空间查询动作执行回执",
            "按 runId 查询当前或指定工作空间的动作执行最终状态（转发到 GET /machine/action-runs/{runId}）。返回「结果未知」时须停止重复派发并人工对账。",
            "actions:execute",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "runId": {**_STR, "pattern": "^[A-Za-z0-9_-]{1,64}$", "description": "动作执行返回的 runId"},
                },
                "required": ["runId"],
                "additionalProperties": False,
            },
            _ontology_action_run_get,
            read_only=True,
        ),
        Tool(
            "builder_datasources_list",
            "构建：查看数据连接与受控绑定",
            "列出当前或指定工作空间的数据连接（不含密码）及已生效的受控绑定。需要 ontology:build 及数据连接管理权限。",
            "ontology:build",
            {"type": "object", "properties": {"ontologyId": _OID_PROP}, "additionalProperties": False},
            _builder_datasources_list,
            manage_pages=("connections",),
            read_only=True,
        ),
        Tool(
            "builder_provision_managed_table",
            "构建：初始化平台托管物理表",
            "为正向建模的已发布对象自动创建工作空间隔离的托管 PostgreSQL 表（带 Force RLS）并完成受控绑定。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "objectCode": {**_STR, "minLength": 1, "maxLength": 64, "description": "已发布对象编码"},
                },
                "required": ["objectCode"],
                "additionalProperties": False,
            },
            _builder_provision_managed_table,
            manage_pages=("object-types", "connections"),
            read_only=False,
        ),
        Tool(
            "builder_function_save",
            "构建：保存本地本体函数或 AI 语义函数",
            "创建或更新本地 Python 本体函数（local，可使用 ont 对象上下文）或 AI 语义函数（llm）。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "functionCode": {**_STR, "description": "更新已有函数时传函数编号；新建时省略"},
                    "name": {**_STR, "description": "新建函数时的英文标识名"},
                    "title": {**_STR, "description": "函数中文名称"},
                    "desc": {**_STR, "default": ""},
                    "timeoutS": {"type": "integer", "minimum": 1, "maximum": 60, "default": 10},
                    "runtimeMode": {"type": "string", "enum": ["local", "llm"], "default": "local"},
                    "code": {**_STR, "description": "Python 函数源码（local）或 Prompt 模板（llm）"},
                    "llm": {"type": "object", "description": "runtimeMode=llm 时的结构化输入/输出 schema 与上下文绑定"},
                    "lockVersion": {"type": "integer", "minimum": 1},
                },
                "required": ["title", "code"],
                "additionalProperties": False,
            },
            _builder_function_save,
            manage_pages=("functions",),
            read_only=False,
        ),
        Tool(
            "fetch_connector",
            "外部连接器只读取数",
            "调用当前或指定工作空间已启用的外部连接器只读 fetch 操作（支持 http_rest / mcp_client / message_queue / knowledge_graph）。严格只读，不执行 action/emit。",
            "objects:read",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "systemCode": {**_STR, "minLength": 1, "maxLength": 64, "description": "外部系统/连接器编码"},
                    "operationCode": {**_STR, "minLength": 1, "maxLength": 64, "description": "已启用的 fetch 操作编码"},
                    "inputs": {"type": "object", "default": {}, "description": "操作入参键值对象"},
                    "bypassCache": {"type": "boolean", "default": False, "description": "是否绕过只读 TTL 缓存"},
                },
                "required": ["systemCode", "operationCode"],
                "additionalProperties": False,
            },
            _fetch_connector,
            read_only=True,
        ),
        Tool(
            "query_timeseries",
            "IoTDB 时序数据只读查询",
            "受控只读查询已授权 Apache IoTDB 时序数据源（支持 latest / aggregate / downsample / raw_points）。",
            "objects:read",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "datasourceCode": {**_STR, "minLength": 1, "maxLength": 64, "description": "IoTDB 数据源编码"},
                    "pathOrTable": {**_STR, "minLength": 1, "maxLength": 255, "description": "树模型设备路径（root.xxx）或 2.0 表名"},
                    "devicePath": {**_STR, "minLength": 1, "maxLength": 255, "description": "可选别名：设备路径"},
                    "table": {**_STR, "minLength": 1, "maxLength": 64, "description": "可选别名：表模型表名"},
                    "measurements": {"type": "array", "items": _STR, "maxItems": 32, "description": "测点/列列表"},
                    "mode": {"type": "string", "enum": ["latest", "aggregate", "downsample", "raw_points"], "default": "downsample"},
                    "agg": {**_STR, "default": "AVG", "description": "聚合算子（AVG / MAX / MIN / SUM / COUNT 等）"},
                    "startTime": {**_STR, "description": "开始时间（ISO8601）"},
                    "endTime": {**_STR, "description": "结束时间（ISO8601）"},
                    "start": {**_STR, "description": "可选别名：开始时间（ISO8601）"},
                    "end": {**_STR, "description": "可选别名：结束时间（ISO8601）"},
                    "interval": {**_STR, "description": "降采样窗口间隔，如 5m / 1h"},
                    "tagFilters": {"type": "object", "description": "表模型标签过滤条件"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 2000, "default": 500},
                },
                "required": ["datasourceCode"],
                "additionalProperties": False,
            },
            _query_timeseries,
            read_only=True,
        ),
        Tool(
            "evaluate_metric_system",
            "指标体系批量求值",
            "批量求值当前或指定工作空间的指标树（tree）、指标网络（network）或指标容器全景图（container_map），自动按当前访问者权限交集收敛。",
            "objects:read",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "mode": {"type": "string", "enum": ["tree", "network", "container_map"], "default": "container_map"},
                    "rootMetricCode": {**_STR, "maxLength": 64, "description": "可选：指标树根节点指标编码"},
                    "containerCodes": {"type": "array", "items": _STR, "maxItems": 32, "description": "可选：限定求值的指标容器编码列表"},
                    "filters": {"type": "object", "default": {}, "description": "可选：筛选条件"},
                },
                "additionalProperties": False,
            },
            _evaluate_metric_system,
            read_only=True,
        ),
        *_register_builder_tools(Tool),
    )
}


async def _with_catalog(c: Ctx, tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """tools/list 的取值范围来自能力目录：objectType 只列调用者读得到行的已发布对象，metric 只列可试算指标。

    目录读不到（无权 / 出错）就按原样列，调用时各工具照常校验。
    """
    from app.modules.static.capabilities import capabilities

    try:
        async with c.session.begin_nested():
            cat = await capabilities(c.session, c.user, c.request, readable_only=True)
    except Exception:
        return tools
    enums = {
        ("object_query", "objectType"): [o["id"] for o in cat.get("objects") or []]
        if "objects" in cat
        else None,
        ("interface_search", "interfaceId"): [i["id"] for i in cat.get("interfaces") or []]
        if "interfaces" in cat
        else None,
        ("metric_query", "metric"): [m["id"] for m in cat.get("metrics") or [] if m.get("trialReady")]
        if "metrics" in cat
        else None,
    }
    for t in tools:
        for (name, prop), values in enums.items():
            if t["name"] == name and values is not None:
                schema = json.loads(json.dumps(t["inputSchema"]))
                schema["properties"][prop]["enum"] = values
                t["inputSchema"] = schema
    return tools


# ---------------------------------------------------------------- JSON-RPC


def _ok(rid: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _err(rid: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    e: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        e["data"] = data
    return {"jsonrpc": "2.0", "id": rid, "error": e}


def _tool_result(value: Any, is_error: bool = False) -> dict[str, Any]:
    text = json.dumps(value, ensure_ascii=False, default=str)
    out: dict[str, Any] = {"content": [{"type": "text", "text": text}], "isError": is_error}
    if isinstance(value, dict) and not is_error:
        out["structuredContent"] = json.loads(text)
    return out


async def call_tool(c: Ctx, name: str, args: dict[str, Any], rid: Any = None) -> dict[str, Any]:
    tool = TOOLS.get(name)
    if tool is None:
        return await _call_machine(c, name, args, rid)
    scopes = _key_scopes(c.request)
    func = getattr(c.user, "func", None) or {}
    if tool.scope == "ontology:build":
        if scopes is not None and "ontology:build" not in scopes:
            return _err(rid, FORBIDDEN, "API 密钥没有本体构建权限（需要 ontology:build 范围）", {"required": "ontology:build"})
        if not can_author_ontology(c.user):
            return _err(rid, FORBIDDEN, "本体构建工具仅限工作空间所有者或编辑者本人会话及用户绑定密钥调用", {"required": "ontology:build"})
        missing = [p for p in tool.manage_pages if func.get(p) != "manage"]
        if missing:
            return _err(rid, FORBIDDEN, "缺少构建模块的管理权限", {"required": [f"{p}:manage" for p in missing]})
    elif tool.manage_pages:
        if scopes is not None:
            return _err(rid, FORBIDDEN, "构建工具仅限具备管理权限的本人会话调用", {"required": [f"{p}:manage" for p in tool.manage_pages]})
        missing = [p for p in tool.manage_pages if func.get(p) != "manage"]
        if missing:
            return _err(rid, FORBIDDEN, "缺少构建模块的管理权限", {"required": [f"{p}:manage" for p in missing]})
    elif scopes is not None and tool.scope not in scopes:
        return _err(rid, FORBIDDEN, "API 密钥没有此工具的权限", {"required": tool.scope})
    if not isinstance(args, dict):
        return _err(rid, INVALID_PARAMS, "arguments 须为对象")
    try:
        async with c.session.begin_nested():  # 工具失败不弄坏请求事务（审计等照常提交）
            value = await tool.run(c, args)
    except _ParamError as e:
        return _err(rid, INVALID_PARAMS, str(e))
    except AppError as e:  # 业务错误按 MCP 约定放进工具结果（isError），让模型看得到原因
        return _ok(rid, _tool_result({"code": e.code, "message": e.message, "details": e.details}, True))
    except _Remote as e:
        return _ok(rid, _tool_result({"status": e.status, **_as_dict(e.body)}, True))
    return _ok(rid, _tool_result(value))


def _as_dict(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {"detail": v}


async def _call_machine(c: Ctx, name: str, args: dict[str, Any], rid: Any) -> dict[str, Any]:
    """平台导出的动作 / 事件 / 函数工具：清单现取（调用时仍须在导出里），按 binding 转发。"""
    binding = (await _machine_tools(c))["bindings"].get(name)
    if binding is None:
        return _err(rid, INVALID_PARAMS, f"未知工具：{name}")
    if not isinstance(args, dict):
        return _err(rid, INVALID_PARAMS, "arguments 须为对象")
    extra = {h: _idempotency_key(c, name, args, rid) for h in binding.get("headers") or []}
    body, path = dict(args), binding["path"]
    if binding["kind"] == "action":
        if set(body) - {"objKind", "objId", "params", "expectedTypeVersion", "idempotencyKey"}:
            return _err(rid, INVALID_PARAMS, "动作工具包含未支持的字段")
        if "idempotencyKey" in body:
            key = body.pop("idempotencyKey")
            if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", key):
                return _err(rid, INVALID_PARAMS, "idempotencyKey须为1至80位字母、数字、下划线或连字符")
            extra["Idempotency-Key"] = key
    if binding["kind"] == "action_run":
        run_id = body.pop("runId", None)
        if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_id) or body:
            return _err(rid, INVALID_PARAMS, "需要有效的runId")
        path, body = path.replace("{runId}", run_id), None
    if binding["kind"] == "function_job_submit":
        key = body.pop("idempotencyKey", None)
        if not isinstance(key, str) or not 1 <= len(key) <= 200 or any(not 33 <= ord(char) <= 126 for char in key):
            return _err(rid, INVALID_PARAMS, "异步任务需要1至200位可见ASCII字符的稳定idempotencyKey")
        extra["Idempotency-Key"] = key
    if binding["kind"] == "function_job":
        job_id = body.pop("jobId", None)
        if not isinstance(job_id, str) or not re.fullmatch(r"FJ-[A-Za-z0-9_-]{1,61}", job_id) or body:
            return _err(rid, INVALID_PARAMS, "需要有效的jobId")
        path = path.replace("{jobId}", job_id)
    try:
        value = await _forward(c, binding["method"], path, body, extra)
    except _Remote as e:
        return _ok(rid, _tool_result({"status": e.status, **_as_dict(e.body)}, True))
    return _ok(rid, _tool_result(value))


async def handle(c: Ctx, msg: Any) -> dict[str, Any] | None:
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return _err(
            msg.get("id") if isinstance(msg, dict) else None, INVALID_REQUEST, "不是 JSON-RPC 2.0 请求"
        )
    method, rid, params = msg["method"], msg.get("id"), msg.get("params") or {}
    if "id" not in msg:  # 通知：不回
        return None
    if method == "initialize":
        asked = params.get("protocolVersion") if isinstance(params, dict) else None
        return _ok(
            rid,
            {
                "protocolVersion": asked if asked in SUPPORTED_VERSIONS else PROTOCOL_VERSION,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": SERVER_INFO,
                "instructions": (
                    "仁谷本体平台 MCP：支持两类能力——"
                    "1）业务查询与执行：capabilities_get / qa_ask / metric_query / object_query 及平台导出的动作/函数/事件工具；"
                    "2）外部系统专属本体 AI 创建与构建（需 ontology:build 范围）："
                    "先用 ontology_workspaces_list / ontology_workspace_create 创建专属工作空间获取 ontologyId，"
                    "再用 ontology_build_schema 查字段合同，按 ontology_build_plan_create → ontology_build_plan_apply → ontology_build_plan_verify（"
                    "或委托内置 AI 的 ontology_build_ai_generate）构建对象、托管表绑定、关系、指标、动作与规则；"
                    "内置提示模板见 prompts/get create_system_ontology。"
                ),
            },
        )
    if method == "ping":
        return _ok(rid, {})
    if method == "prompts/list":
        return _ok(rid, {"prompts": _list_prompts()})
    if method == "prompts/get":
        if not isinstance(params, dict) or not isinstance(params.get("name"), str):
            return _err(rid, INVALID_PARAMS, "缺少提示模板名 name")
        try:
            return _ok(rid, _get_prompt(params["name"], params.get("arguments")))
        except _ParamError as e:
            return _err(rid, INVALID_PARAMS, str(e))
    if method == "tools/list":
        tools = [t.listing() for t in TOOLS.values() if _tool_allowed(c, t)]
        tools = await _with_catalog(c, tools)
        taken = {t["name"] for t in tools}
        exported = (await _machine_tools(c))["tools"]
        tools += [t for t in exported if t["name"] not in taken]
        return _ok(rid, {"tools": tools})
    if method == "tools/call":
        if not isinstance(params, dict) or not isinstance(params.get("name"), str):
            return _err(rid, INVALID_PARAMS, "缺少工具名 name")
        return await call_tool(c, params["name"], params.get("arguments") or {}, rid)
    return _err(rid, METHOD_NOT_FOUND, f"不支持的方法：{method}")


async def _charge_batch_quota(c: Ctx, extra_calls: int) -> None:
    """Charge API-key quota for each batch tools/call beyond the first (which auth already counted)."""
    if extra_calls <= 0:
        return
    api_key_ctx = getattr(c.request.state, "api_key", None)
    if api_key_ctx is None:
        return
    from app.modules.admin.api_keys import RateLimited, consume_quota, security_now
    from app.modules.admin.models import ApiKey

    key_row = await c.session.get(ApiKey, api_key_ctx.key_id) if hasattr(c.session, "get") else None
    if key_row is not None:
        now = security_now()
        for _ in range(extra_calls):
            await consume_quota(c.session, key_row, now)
        return
    quota = getattr(c.user, "quota", None) or {}
    for period in ("minute", "day"):
        win = quota.get(period) or {}
        limit, used = win.get("limit"), win.get("used")
        if limit is not None and used is not None and used + extra_calls > limit:
            raise RateLimited(
                "API 密钥每分钟调用次数超出限制" if period == "minute" else "API 密钥当日调用次数超出配额",
                details={"period": period, "limit": limit},
            )


@mcp.post(
    "/mcp",
    dependencies=[Depends(require_api_scope("meta:read"))],
    summary="仁谷本体与问数 MCP（专属本体创建/AI 构建 + 问数工具 + 平台工具导出；JSON-RPC 2.0，无状态）",
)
async def mcp_endpoint(
    request: Request,
    session: SessionDep,
    user: CurrentUserDep,
    llm: Annotated[LLMClient | AppError, Depends(mcp_llm)],
    opener: Annotated[Callable, Depends(chain.qa_conn_opener)],
):
    headers = {"MCP-Protocol-Version": PROTOCOL_VERSION}
    try:
        payload = json.loads(await request.body() or b"null")
    except ValueError:
        return JSONResponse(_err(None, PARSE_ERROR, "JSON 解析失败"), headers=headers)
    c = Ctx(session, user, request, llm, opener)
    if isinstance(payload, list):  # 批量（2025-03-26 兼容）
        if not payload:
            return JSONResponse(_err(None, INVALID_REQUEST, "空批量"), headers=headers)
        if len(payload) > MAX_BATCH_SIZE:
            return JSONResponse(
                _err(None, INVALID_REQUEST, f"批量请求最多支持 {MAX_BATCH_SIZE} 条"),
                headers=headers,
            )
        tool_calls = sum(
            1 for m in payload if isinstance(m, dict) and "id" in m and m.get("method") == "tools/call"
        )
        if tool_calls > 1:
            await _charge_batch_quota(c, tool_calls - 1)
        out = [r for r in [await handle(c, m) for m in payload] if r is not None]
        return JSONResponse(out, headers=headers) if out else Response(status_code=202, headers=headers)
    res = await handle(c, payload)
    return JSONResponse(res, headers=headers) if res is not None else Response(status_code=202, headers=headers)


@mcp.delete("/mcp", include_in_schema=False)
async def mcp_close_session():
    """无状态 Streamable HTTP 会话终止确认（MCP 2025-06-18）。"""
    return Response(status_code=204, headers={"MCP-Protocol-Version": PROTOCOL_VERSION})


@mcp.get("/mcp", include_in_schema=False)
async def mcp_no_sse():
    """无状态实现不开服务端推送通道（规范允许 405）。"""
    return Response(status_code=405, headers={"Allow": "POST, DELETE"})
