"""Wave 4 Focused 4-Protocol Connectors (http_rest, mcp_client, message_queue, knowledge_graph) + Fetch-Then-Chain.

Provides:
- First-class `ExtOperation` (`probe` / `fetch` / `action` / `emit`) & separate `ExtFetchAudit`
- 4 focused protocol transports sharing DNS Pinning, CIDR allowlists, Fernet secrets, external-cloud redaction & TTL read cache
- Outbound MCP Server tool discovery (`POST /ext-systems/{sys_id}:discover-mcp-tools`)
- Parameterized read-only Knowledge Graph queries (`cypher` / `ngql` / `sparql` / `graphrag_http`) with strict anti-injection guard
- Action Pre-Fetch Enrichment executor (`execute_action_prefetches`) for decision-support cards + param prefill
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
import re
import socket
import time
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Header, Query
from pydantic import ConfigDict, Field, field_validator
from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.common.auth import CurrentUser, CurrentUserDep, check_func
from app.common.ontology import require_ontology_id
from app.core import clock
from app.core.config import get_settings
from app.core.errors import AppError, Conflict, Forbidden, NotFound
from app.core.schema import ApiModel
from app.core.schema_probe import relation_exists
from app.db.base import Base
from app.db.session import SessionDep
from app.db.types import JsonType
from app.modules.data.secrets import decrypt_password, encrypt_password
from app.modules.integration.adapters import forbidden_metadata_host, tls_verify
from app.modules.integration import connector_receipts
from app.modules.integration.models import ExtSystem, ExtSystemStatus
from app.modules.models.adapters import extract_json_path, pin_model_url, redact_sensitive_payload, render_template

router = APIRouter(tags=["connectors"])


def _is_ext_system_disabled(sys_row: Any) -> bool:
    status = getattr(sys_row, "status", None)
    if status == ExtSystemStatus.disabled:
        return True
    raw = getattr(status, "value", status)
    return str(raw or "").strip().lower() in ("停用", "disabled", "inactive")


def _ensure_ext_system_active(sys_row: Any) -> None:
    if _is_ext_system_disabled(sys_row):
        code = getattr(sys_row, "code", "")
        raise Conflict(f"外部系统/连接器已停用：{code}", code="CONNECTOR_DISABLED")


def _check_fetch_catalog_access(user: CurrentUser) -> None:
    """Allow authorized viewers across external-systems, action-types, automation/rules, and functions."""
    ranks = {"none": 0, "view": 1, "manage": 2}
    for page_key in ("external-systems", "action-types", "automation", "rules", "functions"):
        actual = user.func.get(page_key, "none")
        if isinstance(actual, str) and ranks.get(actual, 0) >= 1:
            return
    raise Forbidden(
        "没有查看连接器只读操作目录的权限",
        details={"required": ["external-systems:view", "action-types:view", "automation:view", "rules:view", "functions:view"]},
    )


def _audit_caller_kind(caller_kind: str, purpose: str) -> str:
    base = (caller_kind or "api").strip() or "api"
    p = (purpose or "fetch").strip() or "fetch"
    if p != "fetch" and p not in base:
        return f"{base}:{p}"[:32]
    return base[:32]

ProtocolKind = Literal["http_rest", "mcp_client", "message_queue", "knowledge_graph"]
OperationPurpose = Literal["probe", "fetch", "action", "emit"]

# Bounded process-local read-only TTL cache for `fetch` operations (key -> (expires_mono, data))
_FETCH_CACHE: dict[str, tuple[float, Any]] = {}
_OAUTH_TOKEN_CACHE: dict[str, tuple[float, str]] = {}
_MCP_SESSION_IDS: dict[int, str] = {}
_MAX_FETCH_CACHE = 1024
_MAX_MCP_SESSIONS = 256

# Strict anti-injection guard for Knowledge Graph read-only templates (Cypher / nGQL / SPARQL)
_KG_WRITE_FORBIDDEN_RE = re.compile(
    r"(?i)\b(?:CREATE|MERGE|DELETE|DETACH|SET|REMOVE|DROP|ALTER|INSERT|UPDATE|UPSERT|CLEAR|LOAD|GRANT|REVOKE|CALL\s+dbms)\b"
)


class ExtOperation(Base):
    __tablename__ = "ext_operation"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ontology_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sys_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("ext_system.id", ondelete="CASCADE"), nullable=False)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    purpose: Mapped[str] = mapped_column(String(16), nullable=False, default="fetch")
    protocol_op_json: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False, default=dict)
    input_schema: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False, default=dict)
    output_schema: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False, default=dict)
    request_mapping: Mapped[Any] = mapped_column(JsonType, nullable=True)
    response_extract: Mapped[Any] = mapped_column(JsonType, nullable=True)
    cache_ttl_s: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    timeout_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=8000)
    fallback_policy: Mapped[str] = mapped_column(String(24), nullable=False, default="return_degraded_null")
    bound_object_types: Mapped[list[str]] = mapped_column(JsonType, nullable=False, default=list)
    ai_usage_hint: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ExtFetchAudit(Base):
    __tablename__ = "ext_fetch_audit"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ontology_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    op_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    sys_code: Mapped[str] = mapped_column(String(64), nullable=False)
    op_code: Mapped[str] = mapped_column(String(64), nullable=False)
    protocol: Mapped[str] = mapped_column(String(32), nullable=False)
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    caller_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    elapsed_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    from_cache: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ok")
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_key: Mapped[str | None] = mapped_column(String(128))
    principal: Mapped[str | None] = mapped_column(String(64))
    request_digest: Mapped[str | None] = mapped_column(String(64))
    receipt: Mapped[dict | None] = mapped_column(JsonType)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProtocolConfigIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    protocol: ProtocolKind = "http_rest"
    protocol_config: dict[str, Any] = Field(default_factory=dict)
    auth_secret: str | None = Field(default=None, max_length=2048)
    network_allowlist: list[str] = Field(default_factory=list, max_length=32)
    data_boundary: Literal["internal_only", "external_cloud"] = "internal_only"

    @field_validator("network_allowlist")
    @classmethod
    def _valid_network_allowlist(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for entry in values:
            if not isinstance(entry, str) or not entry.strip():
                raise ValueError("网段白名单条目不能为空，须为合法 CIDR（如 10.0.0.0/8）")
            cidr = entry.strip()
            try:
                ipaddress.ip_network(cidr, strict=False)
            except ValueError:
                raise ValueError(f"无效的网段白名单 CIDR 格式：{cidr}") from None
            cleaned.append(cidr)
        return cleaned


class OperationIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    code: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_.-]{1,62}$")
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=1000)
    purpose: OperationPurpose = "fetch"
    protocol_op: dict[str, Any] = Field(default_factory=dict)
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    request_mapping: Any = None
    response_extract: Any = None
    cache_ttl_s: int = Field(default=0, ge=0, le=3600)
    timeout_ms: int = Field(default=8000, ge=500, le=60000)
    fallback_policy: Literal["fail_step", "return_degraded_null"] = "return_degraded_null"
    bound_object_types: list[str] = Field(default_factory=list, max_length=32)
    ai_usage_hint: str = Field(default="", max_length=300)
    status: Literal["active", "disabled"] = "active"


class OperationUpdateIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=1000)
    purpose: OperationPurpose | None = None
    protocol_op: dict[str, Any] | None = None
    input_schema: dict[str, Any] | None = None
    output_schema: dict[str, Any] | None = None
    request_mapping: Any = None
    response_extract: Any = None
    cache_ttl_s: int | None = Field(default=None, ge=0, le=3600)
    timeout_ms: int | None = Field(default=None, ge=500, le=60000)
    fallback_policy: Literal["fail_step", "return_degraded_null"] | None = None
    bound_object_types: list[str] | None = Field(default=None, max_length=32)
    ai_usage_hint: str | None = Field(default=None, max_length=300)
    status: Literal["active", "disabled"] | None = None


class ExecuteOperationIn(ApiModel):
    inputs: dict[str, Any] = Field(default_factory=dict)
    bypass_cache: bool = False


class McpImportToolsIn(ApiModel):
    tools: list[dict[str, Any]] = Field(min_length=1, max_length=50)


def validate_kg_readonly_query(query: str, dialect: str) -> None:
    q = (query or "").strip()
    if not q or len(q) > 8192:
        raise AppError("知识图谱查询模板为空或超长", code="KG_QUERY_INVALID", status_code=422)
    if ";" in q:
        raise AppError("知识图谱查询模板禁止多语句分号", code="KG_QUERY_FORBIDDEN", status_code=422)
    if _KG_WRITE_FORBIDDEN_RE.search(q):
        raise AppError(f"知识图谱（{dialect}）仅允许只读检索模板，禁止写入/变更子句", code="KG_READONLY_VIOLATION", status_code=422)


def normalize_kg_result(raw: Any) -> dict[str, Any]:
    """Normalize Cypher / nGQL / SPARQL / GraphRAG responses into `{nodes, edges, paths, records, summary}`."""
    if isinstance(raw, dict) and {"nodes", "edges"} <= set(raw.keys()):
        nodes = list(raw.get("nodes") or [])[:200]
        edges = list(raw.get("edges") or [])[:400]
        paths = list(raw.get("paths") or [])[:50]
        records = list(raw.get("records") or [])[:200]
        summary = str(raw.get("summary") or f"命中 {len(nodes)} 个实体节点、{len(edges)} 条关系边")
        return {"nodes": nodes, "edges": edges, "paths": paths, "records": records, "summary": summary}

    # SPARQL JSON results format (`head.vars`, `results.bindings`)
    if isinstance(raw, dict) and isinstance(raw.get("results"), dict) and isinstance(raw["results"].get("bindings"), list):
        records = [
            {k: (v.get("value") if isinstance(v, dict) else v) for k, v in row.items()}
            for row in raw["results"]["bindings"][:200]
            if isinstance(row, dict)
        ]
        return {"nodes": [], "edges": [], "paths": [], "records": records, "summary": f"SPARQL 命中 {len(records)} 条三元组记录"}

    # Neo4j HTTP Transaction API format (`results: [{columns, data: [{row, graph}]}]`)
    if isinstance(raw, dict) and isinstance(raw.get("results"), list) and raw["results"]:
        first = raw["results"][0] if isinstance(raw["results"][0], dict) else {}
        cols = first.get("columns") or []
        nodes_map: dict[str, dict[str, Any]] = {}
        edges_list: list[dict[str, Any]] = []
        records_list: list[dict[str, Any]] = []
        for entry in (first.get("data") or [])[:200]:
            if not isinstance(entry, dict):
                continue
            row = entry.get("row")
            if isinstance(row, list) and cols:
                records_list.append({str(c): row[i] if i < len(row) else None for i, c in enumerate(cols)})
            graph = entry.get("graph")
            if isinstance(graph, dict):
                for n in graph.get("nodes") or []:
                    if isinstance(n, dict) and n.get("id") is not None:
                        nid = str(n["id"])
                        props = n.get("properties") or {}
                        nodes_map[nid] = {
                            "id": nid,
                            "label": (n.get("labels") or ["Entity"])[0],
                            "name": str(props.get("name") or props.get("title") or props.get("code") or nid),
                            "props": props,
                        }
                for rel in graph.get("relationships") or []:
                    if isinstance(rel, dict):
                        edges_list.append({
                            "source": str(rel.get("startNode") or ""),
                            "target": str(rel.get("endNode") or ""),
                            "type": str(rel.get("type") or "RELATED"),
                            "props": rel.get("properties") or {},
                        })
        return {
            "nodes": list(nodes_map.values())[:200],
            "edges": edges_list[:400],
            "paths": [],
            "records": records_list[:200],
            "summary": f"知识图谱命中 {len(nodes_map)} 个节点、{len(edges_list)} 条边、{len(records_list)} 条记录",
        }

    if isinstance(raw, list):
        return {"nodes": [], "edges": [], "paths": [], "records": raw[:200], "summary": f"命中 {len(raw[:200])} 条图谱记录"}
    return {"nodes": [], "edges": [], "paths": [], "records": [raw] if raw is not None else [], "summary": "知识图谱查询完成"}


async def _build_sys_headers(sys_row: ExtSystem) -> dict[str, str]:
    headers: dict[str, str] = {}
    p_cfg = getattr(sys_row, "protocol_config_json", None) or {}
    auth_cipher = getattr(sys_row, "auth_cipher", None)
    secret = decrypt_password(auth_cipher) if auth_cipher else None
    auth_type = (sys_row.auth_type or "").lower()
    o2_cfg = p_cfg.get("oauth2")
    use_oauth2 = isinstance(o2_cfg, dict) and (
        bool(str(o2_cfg.get("tokenUrl") or "").strip())
        or ("oauth2" in auth_type or "oauth 2" in auth_type)
    )

    if use_oauth2:
        o2 = o2_cfg
        token_url = str(o2.get("tokenUrl") or "").strip()
        cache_key = f"{sys_row.id}:{token_url}"
        cached = _OAUTH_TOKEN_CACHE.get(cache_key)
        if cached and time.monotonic() < cached[0]:
            headers["Authorization"] = f"Bearer {cached[1]}"
        elif token_url and secret:
            cid = str(o2.get("clientId") or "")
            pinned, pin_h, ext = await pin_model_url(token_url, allowlist_cidrs=getattr(sys_row, "network_allowlist_json", None))
            async with httpx.AsyncClient(timeout=10.0, verify=tls_verify(), trust_env=False, follow_redirects=False) as client:
                r = await client.post(
                    pinned,
                    data={"grant_type": "client_credentials", "client_id": cid, "client_secret": secret, "scope": str(o2.get("scope") or "")},
                    headers=pin_h,
                    extensions=ext,
                )
                if r.status_code < 300:
                    tok_body = r.json()
                    tok = str(tok_body.get("access_token") or "")
                    ttl = max(30, int(tok_body.get("expires_in") or 300) - 30)
                    if tok:
                        _OAUTH_TOKEN_CACHE[cache_key] = (time.monotonic() + ttl, tok)
                        headers["Authorization"] = f"Bearer {tok}"
    elif secret:
        header_name = str(p_cfg.get("authHeader") or "Authorization").strip() or "Authorization"
        if "basic" in auth_type:
            headers["Authorization"] = "Basic " + base64.b64encode(secret.encode("utf-8")).decode("ascii")
        elif "api" in auth_type and header_name.lower() != "authorization":
            headers[header_name] = secret
        else:
            headers[header_name] = f"Bearer {secret}"
    extra = p_cfg.get("headers")
    if isinstance(extra, dict):
        for k, v in extra.items():
            if isinstance(k, str) and isinstance(v, str) and k.lower() != "host":
                headers[k] = v
    return headers


def _effective_timeout_s(op: ExtOperation, timeout_ms_override: int | None = None, *, max_s: float = 60.0) -> float:
    raw_ms = timeout_ms_override if timeout_ms_override is not None else getattr(op, "timeout_ms", 8000)
    return max(0.5, min(float(raw_ms) / 1000.0, max_s))


async def _exec_http_rest(
    sys_row: ExtSystem,
    op: ExtOperation,
    inputs: dict[str, Any],
    *,
    timeout_ms_override: int | None = None,
) -> Any:
    _ensure_ext_system_active(sys_row)
    op_cfg = op.protocol_op_json or {}
    method = str(op_cfg.get("method") or ("GET" if op.purpose == "fetch" else "POST")).upper()
    if op.purpose == "fetch" and method not in ("GET", "POST"):
        raise AppError("只读信息获取接口仅支持 GET 或只读 POST", code="CONNECTOR_METHOD_INVALID", status_code=422)
    raw_path = str(op_cfg.get("path") or "/")
    rendered_path = str(render_template(raw_path, {"input": inputs}))
    base = (sys_row.endpoint or "").rstrip("/")
    url = f"{base}{rendered_path if rendered_path.startswith('/') else '/' + rendered_path}"
    query_params = render_template(op_cfg.get("queryParams") or {}, {"input": inputs})
    headers = await _build_sys_headers(sys_row)
    allowlist = getattr(sys_row, "network_allowlist_json", None) or []
    pinned, pin_h, ext = await pin_model_url(url, allowlist_cidrs=allowlist)
    merged_h = {"Accept": "application/json", **pin_h, **headers}

    if key := connector_receipts.delivery_id.get():
        merged_h["Idempotency-Key"] = key
    req_body = None
    if method != "GET":
        req_body = render_template(op.request_mapping, {"input": inputs}) if op.request_mapping is not None else inputs

    timeout_s = _effective_timeout_s(op, timeout_ms_override, max_s=60.0)
    async with httpx.AsyncClient(timeout=timeout_s, verify=tls_verify(), trust_env=False, follow_redirects=False) as client:
        async with client.stream(
            method,
            pinned,
            params=query_params if isinstance(query_params, dict) and query_params else None,
            json=req_body if req_body is not None else None,
            headers=merged_h,
            extensions=ext,
        ) as resp:
            buf = bytearray()
            async for chunk in resp.aiter_bytes():
                buf.extend(chunk)
                if len(buf) > 5 * 1024 * 1024:
                    raise AppError("外部 HTTP 响应超过 5 MiB 上限", code="CONNECTOR_RESPONSE_TOO_LARGE", status_code=502)
            if resp.status_code >= 400:
                raise AppError(f"外部 HTTP 接口调用失败（HTTP {resp.status_code}）", code="CONNECTOR_UPSTREAM_ERROR",
                               status_code=502, details={"upstreamStatus": resp.status_code})
            if key and (resp.status_code == 202 or resp.status_code >= 300):
                raise AppError("外部接口尚未确认写入完成", code="CONNECTOR_RESULT_UNCONFIRMED", status_code=502)
            raw_text = buf.decode("utf-8", errors="replace")
            try:
                body = json.loads(raw_text) if raw_text.strip() else {}
            except ValueError:
                body = {"rawText": raw_text[:4000]}

    extract_spec = op.response_extract
    if isinstance(extract_spec, str) and extract_spec.strip():
        return extract_json_path(body, extract_spec)
    if isinstance(extract_spec, dict) and extract_spec:
        return {k: extract_json_path(body, str(v)) for k, v in extract_spec.items()}
    return body


def _response_header(resp: Any, name: str) -> str:
    headers = getattr(resp, "headers", None)
    if not headers:
        return ""
    if hasattr(headers, "get"):
        direct = headers.get(name) or headers.get(name.lower())
        if direct:
            return str(direct)
        target = name.lower()
        for k, v in headers.items():
            if str(k).lower() == target:
                return str(v)
    return ""


def _parse_mcp_sse_frames(raw_text: str, *, expected_id: str | None = None) -> dict[str, Any]:
    """Parse Streamable HTTP SSE (`text/event-stream`) frames containing JSON-RPC `data: {...}` payloads."""
    frames: list[dict[str, Any]] = []
    data_lines: list[str] = []

    def _flush() -> None:
        if not data_lines:
            return
        chunk = "\n".join(data_lines).strip()
        data_lines.clear()
        if not chunk or chunk == "[DONE]":
            return
        try:
            obj = json.loads(chunk)
            if isinstance(obj, dict):
                frames.append(obj)
        except ValueError:
            pass

    for line in (raw_text or "").splitlines():
        if not line.strip():
            _flush()
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
    _flush()

    if not frames:
        raise AppError("外部 MCP SSE 流未返回有效 JSON-RPC 帧", code="MCP_UPSTREAM_ERROR", status_code=502)
    if expected_id is not None:
        for frame in reversed(frames):
            if str(frame.get("id")) == str(expected_id) and ("result" in frame or "error" in frame):
                return frame
    for frame in reversed(frames):
        if "result" in frame or "error" in frame:
            return frame
    return frames[-1]


def _parse_mcp_response(resp: Any, *, expected_id: str | None = None) -> Any:
    ctype = _response_header(resp, "content-type").lower()
    if "text/event-stream" in ctype:
        raw_text = getattr(resp, "text", None)
        if raw_text is None:
            content = getattr(resp, "content", b"")
            raw_text = content.decode("utf-8", errors="replace") if isinstance(content, (bytes, bytearray)) else str(content)
        return _parse_mcp_sse_frames(raw_text, expected_id=expected_id)
    return resp.json()


def _remember_mcp_session(sys_id: int | None, resp: Any) -> None:
    if sys_id is None:
        return
    sid = _response_header(resp, "mcp-session-id").strip()
    if sid:
        if len(_MCP_SESSION_IDS) >= _MAX_MCP_SESSIONS and sys_id not in _MCP_SESSION_IDS:
            _MCP_SESSION_IDS.pop(next(iter(_MCP_SESSION_IDS)))
        _MCP_SESSION_IDS[sys_id] = sid


def _mcp_session_header(sys_row: ExtSystem) -> dict[str, str]:
    p_cfg = getattr(sys_row, "protocol_config_json", None) or {}
    sys_id = getattr(sys_row, "id", None)
    sid = (
        (_MCP_SESSION_IDS.get(sys_id) if sys_id is not None else None)
        or (str(p_cfg.get("sessionId") or "").strip() if isinstance(p_cfg, dict) else "")
    )
    return {"Mcp-Session-Id": sid} if sid else {}


async def _validate_broker_endpoint(
    endpoint: str,
    *,
    broker_kind: str,
    allowlist_cidrs: list[str] | None = None,
) -> str:
    """Validate MQ broker host/IP against SSRF, cloud metadata IPs, and CIDR allowlist before connecting."""
    raw = (endpoint or "").strip()
    if not raw:
        raise AppError("消息队列端点地址为空", code="MQ_ENDPOINT_INVALID", status_code=422)

    default_ports = {"redis_streams": 6379, "kafka": 9092, "rabbitmq": 5672}
    default_port = default_ports.get(broker_kind, 9092)
    targets: list[tuple[str, int]] = []
    normalized = raw

    if broker_kind == "kafka":
        stripped = raw
        if "://" in raw:
            parts = urlsplit(raw)
            if parts.scheme.lower() != "kafka":
                raise AppError("Kafka 原生连接地址须为 kafka://host:port 或 host:port", code="MQ_ENDPOINT_INVALID", status_code=422)
            stripped = parts.netloc
        brokers = [b.strip() for b in stripped.split(",") if b.strip()]
        if not brokers:
            raise AppError("Kafka Broker 地址无效", code="MQ_ENDPOINT_INVALID", status_code=422)
        for item in brokers:
            sub = urlsplit(f"kafka://{item}")
            if not sub.hostname or "@" in sub.netloc:
                raise AppError("Kafka Broker 地址无效或包含非法凭据", code="MQ_ENDPOINT_INVALID", status_code=422)
            targets.append((sub.hostname.rstrip(".").lower(), sub.port or default_port))
        normalized = ",".join(brokers)
    else:
        parts = urlsplit(raw)
        allowed_schemes = {"redis_streams": ("redis", "rediss"), "rabbitmq": ("amqp", "amqps")}.get(broker_kind, ())
        if parts.scheme.lower() not in allowed_schemes or not parts.hostname:
            raise AppError(f"消息队列（{broker_kind}）端点协议不合法", code="MQ_ENDPOINT_INVALID", status_code=422)
        targets.append((parts.hostname.rstrip(".").lower(), parts.port or default_port))

    networks = []
    for c in allowlist_cidrs or ():
        if not isinstance(c, str):
            raise AppError("无效的网段白名单格式", code="INVALID_CIDR", status_code=422)
        cidr = c.strip()
        if not cidr:
            continue
        try:
            networks.append(ipaddress.ip_network(cidr, strict=False))
        except ValueError:
            raise AppError("无效的网段白名单格式", code="INVALID_CIDR", status_code=422) from None
    env = get_settings().env

    for hostname, port in targets:
        if forbidden_metadata_host(hostname):
            raise AppError("消息队列地址被安全策略禁止（云元数据或链路本地地址）", code="MQ_URL_FORBIDDEN", status_code=422)
        try:
            records = await asyncio.wait_for(
                asyncio.get_running_loop().getaddrinfo(hostname, port, type=socket.SOCK_STREAM),
                timeout=5.0,
            )
            ips = {ipaddress.ip_address(r[4][0].split("%")[0]) for r in records}
        except (OSError, asyncio.TimeoutError, ValueError):
            raise AppError(f"无法解析消息队列主机地址：{hostname}", code="MQ_HOST_UNRESOLVABLE", status_code=503) from None
        if not ips:
            raise AppError(f"无法解析消息队列主机地址：{hostname}", code="MQ_HOST_UNRESOLVABLE", status_code=503)
        for ip in ips:
            if (
                forbidden_metadata_host(str(ip))
                or ip.is_link_local
                or ip.is_multicast
                or ip.is_unspecified
                or (isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped)
                or ip == ipaddress.ip_address("100.100.100.200")
            ):
                raise AppError("消息队列端点解析到受禁地址", code="MQ_URL_FORBIDDEN", status_code=422)
            if ip.is_loopback and env == "prod" and not any(ip in net for net in networks):
                raise AppError("生产环境禁止消息队列指向未授权本机回环地址", code="MQ_URL_FORBIDDEN", status_code=422)
            if networks and not any(ip in net for net in networks):
                raise AppError("消息队列 IP 不在配置的允许网段白名单中", code="MQ_NETWORK_DENIED", status_code=422)

    return normalized


async def _exec_mcp_client(
    sys_row: ExtSystem,
    op: ExtOperation,
    inputs: dict[str, Any],
    *,
    timeout_ms_override: int | None = None,
    delivery_key: str | None = None,
) -> Any:
    """Outbound MCP JSON-RPC over Streamable HTTP (supports JSON + SSE `text/event-stream` & `Mcp-Session-Id`)."""
    _ensure_ext_system_active(sys_row)
    op_cfg = op.protocol_op_json or {}
    tool_name = str(op_cfg.get("mcpTool") or op.code)
    url = (sys_row.endpoint or "").strip()
    headers = await _build_sys_headers(sys_row)
    allowlist = getattr(sys_row, "network_allowlist_json", None) or []
    pinned, pin_h, ext = await pin_model_url(url, allowlist_cidrs=allowlist)
    key = delivery_key or connector_receipts.delivery_id.get()
    rpc_id = key or f"rengu-{int(time.time() * 1000)}"
    rpc_body = {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": inputs},
    }
    req_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        **_mcp_session_header(sys_row),
        **pin_h,
        **headers,
    }
    if key:
        req_headers["Idempotency-Key"] = key
    timeout_s = _effective_timeout_s(op, timeout_ms_override, max_s=60.0)
    async with httpx.AsyncClient(timeout=timeout_s, verify=tls_verify(), trust_env=False, follow_redirects=False) as client:
        resp = await client.post(
            pinned,
            json=rpc_body,
            headers=req_headers,
            extensions=ext,
        )
        if resp.status_code in (400, 404) and getattr(sys_row, "id", None) in _MCP_SESSION_IDS:
            _MCP_SESSION_IDS.pop(sys_row.id, None)
        if resp.status_code >= 400:
            raise AppError(f"外部 MCP 服务调用失败（HTTP {resp.status_code}）", code="MCP_UPSTREAM_ERROR",
                           status_code=502, details={"upstreamStatus": resp.status_code})
        _remember_mcp_session(getattr(sys_row, "id", None), resp)
        payload = _parse_mcp_response(resp, expected_id=rpc_id)
    if key and (not isinstance(payload, dict) or payload.get("id") != rpc_id
                or ("error" not in payload and not isinstance(payload.get("result"), dict))):
        raise AppError("外部 MCP 回执与本次写入不匹配", code="CONNECTOR_RESULT_UNCONFIRMED", status_code=502)
    if isinstance(payload, dict) and payload.get("error"):
        err = payload["error"]
        raise AppError(f"外部 MCP 工具返回错误：{err.get('message', err)}", code="MCP_TOOL_ERROR", status_code=502)
    result = payload.get("result") if isinstance(payload, dict) else payload
    if isinstance(result, dict) and result.get("isError") is True:
        raise AppError("外部 MCP 工具报告执行错误", code="MCP_TOOL_ERROR", status_code=502)
    if isinstance(result, dict) and isinstance(result.get("structuredContent"), dict):
        return result["structuredContent"]
    if isinstance(result, dict) and isinstance(result.get("content"), list):
        texts = [c.get("text", "") for c in result["content"] if isinstance(c, dict) and c.get("type") == "text"]
        joined = "\n".join(texts).strip()
        try:
            return json.loads(joined)
        except ValueError:
            return {"text": joined, "content": result["content"]}
    return result


async def _exec_message_queue(
    sys_row: ExtSystem,
    op: ExtOperation,
    inputs: dict[str, Any],
    *,
    timeout_ms_override: int | None = None,
) -> Any:
    """Message Queue connector supporting Kafka / RabbitMQ / RocketMQ / Redis Streams (emit & snapshot fetch)."""
    _ensure_ext_system_active(sys_row)
    p_cfg = getattr(sys_row, "protocol_config_json", None) or {}
    op_cfg = op.protocol_op_json or {}
    broker_kind = str(p_cfg.get("brokerKind") or "redis_streams").lower()
    topic = str(op_cfg.get("topic") or op_cfg.get("queue") or op.code)
    payload_body = render_template(op.request_mapping, {"input": inputs}) if op.request_mapping is not None else inputs
    allowlist = getattr(sys_row, "network_allowlist_json", None) or []
    timeout_s = _effective_timeout_s(op, timeout_ms_override, max_s=60.0)

    if broker_kind == "http_bridge":
        # Lightweight HTTP/REST MQ Proxy (e.g. Kafka REST Proxy / RocketMQ HTTP Proxy / RabbitMQ HTTP API)
        return await _exec_http_rest(
            sys_row, op, {"topic": topic, "payload": payload_body, **inputs}, timeout_ms_override=timeout_ms_override
        )

    if broker_kind == "redis_streams":
        if op.purpose not in ("emit", "fetch", "probe"):
            raise AppError("Redis Streams 仅支持 emit 投递或 fetch/probe 快照读取", code="MQ_PURPOSE_FORBIDDEN", status_code=422)
        safe_endpoint = await _validate_broker_endpoint(sys_row.endpoint, broker_kind="redis_streams", allowlist_cidrs=allowlist)
        try:
            import redis.asyncio as aioredis  # type: ignore[import-not-found]
        except ImportError:
            raise AppError("未安装 redis 异步驱动，可安装 redis 包或改用 http_bridge 模式连接队列", code="MQ_DRIVER_MISSING", status_code=503) from None
        client = aioredis.from_url(safe_endpoint, decode_responses=True)
        try:
            async with asyncio.timeout(timeout_s):
                if op.purpose == "emit":
                    event = {"payload": json.dumps(payload_body, ensure_ascii=False)}
                    if key := connector_receipts.delivery_id.get():
                        event["eventId"] = key
                    msg_id = await client.xadd(topic, event, maxlen=10000)
                    return {"published": True, "topic": topic, "messageId": str(msg_id)}
                entries = await client.xrevrange(topic, count=min(int(inputs.get("limit") or 10), 100))
                parsed = []
                for eid, fields in entries:
                    raw_p = fields.get("payload")
                    try:
                        parsed.append({"messageId": eid, "payload": json.loads(raw_p) if raw_p else fields})
                    except ValueError:
                        parsed.append({"messageId": eid, "payload": raw_p})
                return {"topic": topic, "messages": parsed, "count": len(parsed)}
        finally:
            await client.aclose()

    if broker_kind == "kafka":
        if op.purpose != "emit":
            raise AppError("Kafka 原生通道仅允许 purpose=emit 的投递操作，禁止非投递操作写入消息", code="MQ_PURPOSE_FORBIDDEN", status_code=422)
        bootstrap = await _validate_broker_endpoint(sys_row.endpoint, broker_kind="kafka", allowlist_cidrs=allowlist)
        try:
            from aiokafka import AIOKafkaProducer  # type: ignore[import-not-found]
        except ImportError:
            raise AppError("未安装 aiokafka 驱动，请安装 aiokafka 或使用 Kafka REST Proxy（http_bridge）", code="MQ_DRIVER_MISSING", status_code=503) from None
        producer = AIOKafkaProducer(bootstrap_servers=bootstrap)
        async with asyncio.timeout(timeout_s):
            await producer.start()
            try:
                meta = await producer.send_and_wait(
                    topic,
                    json.dumps(payload_body, ensure_ascii=False).encode("utf-8"),
                    key=str(inputs.get("messageKey") or "").encode("utf-8") or None,
                    headers=[("eventId", key.encode())] if (key := connector_receipts.delivery_id.get()) else [],
                )
                return {"published": True, "topic": topic, "partition": meta.partition, "offset": meta.offset}
            finally:
                await producer.stop()

    if broker_kind == "rabbitmq":
        if op.purpose != "emit":
            raise AppError("RabbitMQ 原生通道仅允许 purpose=emit 的投递操作，禁止非投递操作写入消息", code="MQ_PURPOSE_FORBIDDEN", status_code=422)
        safe_amqp = await _validate_broker_endpoint(sys_row.endpoint, broker_kind="rabbitmq", allowlist_cidrs=allowlist)
        try:
            import aio_pika  # type: ignore[import-not-found]
        except ImportError:
            raise AppError("未安装 aio-pika 驱动，请安装 aio-pika 或使用 RabbitMQ HTTP API（http_bridge）", code="MQ_DRIVER_MISSING", status_code=503) from None
        routing_key = str(op_cfg.get("routingKey") or "").strip() or str(p_cfg.get("routingKey") or "").strip() or topic
        async with asyncio.timeout(timeout_s):
            conn = await aio_pika.connect_robust(safe_amqp)
            async with conn:
                ch = await conn.channel()
                await ch.default_exchange.publish(
                    aio_pika.Message(body=json.dumps(payload_body, ensure_ascii=False).encode("utf-8"),
                                     message_id=connector_receipts.delivery_id.get()),
                    routing_key=routing_key,
                )
        return {"published": True, "routingKey": routing_key}

    raise AppError(f"暂不支持的消息队列引擎：{broker_kind}", code="MQ_BROKER_UNSUPPORTED", status_code=422)


def _interpolate_cypher_max_hops(query_tpl: str, max_hops: int) -> str:
    """Safely substitute validated integer `1..6` into Cypher variable-length path bounds (Neo4j forbids `$maxHops` in patterns)."""
    hops_int = max(1, min(int(max_hops), 6))
    rendered = re.sub(r"(\*\s*(?:\d+\s*\.\.\s*)?)\$maxHops\b", rf"\g<1>{hops_int}", query_tpl)
    rendered = re.sub(r"\{\{\s*maxHops\s*\}\}", str(hops_int), rendered)
    return rendered


async def _exec_knowledge_graph(
    sys_row: ExtSystem,
    op: ExtOperation,
    inputs: dict[str, Any],
    *,
    timeout_ms_override: int | None = None,
) -> dict[str, Any]:
    """Parameterized read-only Knowledge Graph query supporting Cypher, nGQL, SPARQL, and GraphRAG HTTP."""
    _ensure_ext_system_active(sys_row)
    p_cfg = getattr(sys_row, "protocol_config_json", None) or {}
    op_cfg = op.protocol_op_json or {}
    dialect = str(op_cfg.get("kgDialect") or p_cfg.get("kgDialect") or "graphrag_http").lower()
    raw_hops = inputs.get("maxHops") if inputs.get("maxHops") is not None else op_cfg.get("maxHops", 3)
    try:
        hops_parsed = int(raw_hops)
    except (TypeError, ValueError):
        raise AppError("知识图谱 maxHops 须为 1 至 6 的整数", code="KG_PARAMS_INVALID", status_code=422) from None
    max_hops = max(1, min(hops_parsed, 6))
    limit = max(1, min(int(inputs.get("limit") or op_cfg.get("limit") or 50), 200))
    params = {**inputs, "maxHops": max_hops, "limit": limit}

    headers = await _build_sys_headers(sys_row)
    allowlist = getattr(sys_row, "network_allowlist_json", None) or []
    timeout_s = _effective_timeout_s(op, timeout_ms_override, max_s=60.0)

    if dialect == "graphrag_http":
        raw = await _exec_http_rest(sys_row, op, params, timeout_ms_override=timeout_ms_override)
        return normalize_kg_result(raw)

    query_tpl = str(op_cfg.get("queryTemplate") or "").strip()
    validate_kg_readonly_query(query_tpl, dialect)

    if dialect == "cypher":
        db_name = str(p_cfg.get("database") or "neo4j")
        base = (sys_row.endpoint or "").rstrip("/")
        url = f"{base}/db/{db_name}/tx/commit" if "/tx/" not in base else base
        pinned, pin_h, ext = await pin_model_url(url, allowlist_cidrs=allowlist)
        safe_statement = _interpolate_cypher_max_hops(query_tpl, max_hops)
        validate_kg_readonly_query(safe_statement, dialect)
        body = {
            "statements": [
                {"statement": safe_statement, "parameters": params, "resultDataContents": ["row", "graph"]}
            ]
        }
        async with httpx.AsyncClient(timeout=timeout_s, verify=tls_verify(), trust_env=False, follow_redirects=False) as client:
            resp = await client.post(
                pinned,
                json=body,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "Access-Mode": "READ",
                    **pin_h,
                    **headers,
                },
                extensions=ext,
            )
            if resp.status_code >= 400:
                raise AppError(f"Cypher 知识图谱查询失败（HTTP {resp.status_code}）", code="KG_UPSTREAM_ERROR", status_code=502)
            raw = resp.json()
        if isinstance(raw, dict) and raw.get("errors"):
            raise AppError(f"Cypher 查询报错：{raw['errors'][0].get('message', '')}", code="KG_QUERY_ERROR", status_code=502)
        return normalize_kg_result(raw)

    if dialect == "sparql":
        # Safe parameterized SPARQL literal substitution (strictly escaped literals only)
        def _sparql_lit(val: Any) -> str:
            if isinstance(val, bool):
                return "true" if val else "false"
            if isinstance(val, (int, float)):
                return str(val)
            escaped = str(val).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
            return f'"{escaped}"'

        rendered_sparql = re.sub(
            r"\$([A-Za-z_][A-Za-z0-9_]*)",
            lambda m: _sparql_lit(params.get(m.group(1), "")),
            query_tpl,
        )
        pinned, pin_h, ext = await pin_model_url(sys_row.endpoint, allowlist_cidrs=allowlist)
        async with httpx.AsyncClient(timeout=timeout_s, verify=tls_verify(), trust_env=False, follow_redirects=False) as client:
            resp = await client.post(
                pinned,
                data={"query": rendered_sparql},
                headers={"Accept": "application/sparql-results+json", **pin_h, **headers},
                extensions=ext,
            )
            if resp.status_code >= 400:
                raise AppError(f"SPARQL 知识图谱查询失败（HTTP {resp.status_code}）", code="KG_UPSTREAM_ERROR", status_code=502)
            return normalize_kg_result(resp.json())

    if dialect == "ngql":
        # NebulaGraph HTTP/REST gateway or parameterized endpoint
        pinned, pin_h, ext = await pin_model_url(sys_row.endpoint, allowlist_cidrs=allowlist)
        space = str(p_cfg.get("space") or "")
        body = {"space": space, "query": query_tpl, "parameters": params}
        async with httpx.AsyncClient(timeout=timeout_s, verify=tls_verify(), trust_env=False, follow_redirects=False) as client:
            resp = await client.post(
                pinned,
                json=body,
                headers={"Content-Type": "application/json", "Accept": "application/json", **pin_h, **headers},
                extensions=ext,
            )
            if resp.status_code >= 400:
                raise AppError(f"NebulaGraph 知识图谱查询失败（HTTP {resp.status_code}）", code="KG_UPSTREAM_ERROR", status_code=502)
            return normalize_kg_result(resp.json())

    raise AppError(f"不支持的知识图谱方言：{dialect}", code="KG_DIALECT_UNSUPPORTED", status_code=422)


async def execute_connector_operation(
    session: AsyncSession,
    user: CurrentUser,
    sys_code: str,
    op_code: str,
    inputs: dict[str, Any],
    *,
    caller_kind: str = "api",
    bypass_cache: bool = False,
    sensitive_fields: set[str] | None = None,
    allowed_purposes: tuple[str, ...] | None = None,
    trace_id: str | None = None,
    timeout_ms_override: int | None = None,
    definition: tuple[ExtSystem, ExtOperation] | None = None,
    delivery_key: str | None = None,
) -> dict[str, Any]:
    """Execute a registered `ExtOperation` across any of the 4 focused protocols with cache, redaction & audit."""
    oid = require_ontology_id(session)
    if definition is not None:
        sys_row, op = definition
    else:
        sys_row = await session.scalar(select(ExtSystem).where(ExtSystem.ontology_id == oid, ExtSystem.code == sys_code))
        if sys_row is None:
            raise NotFound(f"外部系统/连接器不存在：{sys_code}")
        _ensure_ext_system_active(sys_row)
        op = await session.scalar(
            select(ExtOperation).where(
                ExtOperation.ontology_id == oid,
                ExtOperation.sys_id == sys_row.id,
                ExtOperation.code == op_code,
                ExtOperation.status == "active",
            )
        )
    if op is None:
        raise NotFound(f"外部操作不存在或已停用：{sys_code}.{op_code}")
    if allowed_purposes is not None and op.purpose not in allowed_purposes:
        raise AppError(
            f"当前调用上下文仅允许执行 {'/'.join(allowed_purposes)} 操作，禁止执行 {sys_code}.{op_code}（用途：{op.purpose}）",
            code="CONNECTOR_PURPOSE_FORBIDDEN",
            status_code=422,
        )

    protocol = str(getattr(sys_row, "protocol", "http_rest") or "http_rest").lower()
    safe_inputs = dict(inputs or {})
    redacted_fields: list[str] = []
    if getattr(sys_row, "data_boundary", "internal_only") == "external_cloud":
        safe_inputs, redacted_fields = redact_sensitive_payload(safe_inputs, sensitive_fields=sensitive_fields)

    cache_key = f"{oid}:{sys_row.id}:{op.id}:{json.dumps(safe_inputs, sort_keys=True, default=str)}"
    if op.purpose == "fetch" and op.cache_ttl_s > 0 and not bypass_cache:
        hit = _FETCH_CACHE.get(cache_key)
        if hit and time.monotonic() < hit[0]:
            return {
                "ok": True,
                "data": hit[1],
                "purpose": op.purpose,
                "fromCache": True,
                "degraded": False,
                "protocol": protocol,
                "evidenceTier": f"external_{protocol}",
                "fetchedAt": clock.now().isoformat(),
            }

    clamped_timeout_ms: int | None = None
    if timeout_ms_override is not None and not isinstance(timeout_ms_override, bool):
        try:
            clamped_timeout_ms = max(500, min(int(timeout_ms_override), 60000))
        except (TypeError, ValueError):
            clamped_timeout_ms = None

    audit_caller = _audit_caller_kind(caller_kind, op.purpose)
    safe_trace_id = str(trace_id)[:64] if trace_id else None
    started = time.monotonic()
    delivery_token = connector_receipts.delivery_id.set(delivery_key)
    try:
        if protocol == "mcp_client":
            data = await _exec_mcp_client(sys_row, op, safe_inputs, timeout_ms_override=clamped_timeout_ms)
        elif protocol == "message_queue":
            data = await _exec_message_queue(sys_row, op, safe_inputs, timeout_ms_override=clamped_timeout_ms)
        elif protocol == "knowledge_graph":
            data = await _exec_knowledge_graph(sys_row, op, safe_inputs, timeout_ms_override=clamped_timeout_ms)
        else:
            data = await _exec_http_rest(sys_row, op, safe_inputs, timeout_ms_override=clamped_timeout_ms)

        elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
        if op.purpose == "fetch" and op.cache_ttl_s > 0:
            if len(_FETCH_CACHE) >= _MAX_FETCH_CACHE:
                _FETCH_CACHE.pop(next(iter(_FETCH_CACHE)))
            _FETCH_CACHE[cache_key] = (time.monotonic() + op.cache_ttl_s, data)

        if definition is None and await relation_exists(session, "public.ext_fetch_audit"):
            session.add(
                ExtFetchAudit(
                    ontology_id=oid,
                    op_id=op.id,
                    sys_code=sys_row.code,
                    op_code=op.code,
                    protocol=protocol,
                    actor=f"{user.name}（{user.id}）",
                    caller_kind=audit_caller,
                    trace_id=safe_trace_id,
                    elapsed_ms=elapsed_ms,
                    from_cache=False,
                    status="ok",
                    at=clock.now(),
                )
            )
            await session.flush()

        return {
            "ok": True,
            "data": data,
            "purpose": op.purpose,
            "fromCache": False,
            "degraded": False,
            "latencyMs": elapsed_ms,
            "protocol": protocol,
            "evidenceTier": f"external_{protocol}",
            "redactedFields": redacted_fields,
            "fetchedAt": clock.now().isoformat(),
        }
    except Exception as err:
        elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
        err_code = err.code if isinstance(err, AppError) else type(err).__name__
        if definition is None and await relation_exists(session, "public.ext_fetch_audit"):
            session.add(
                ExtFetchAudit(
                    ontology_id=oid,
                    op_id=op.id,
                    sys_code=sys_row.code,
                    op_code=op.code,
                    protocol=protocol,
                    actor=f"{user.name}（{user.id}）",
                    caller_kind=audit_caller,
                    trace_id=safe_trace_id,
                    elapsed_ms=elapsed_ms,
                    from_cache=False,
                    status="degraded" if (op.purpose == "fetch" and op.fallback_policy == "return_degraded_null") else "error",
                    error_code=str(err_code)[:64],
                    at=clock.now(),
                )
            )
            await session.flush()
        if op.purpose == "fetch" and op.fallback_policy == "return_degraded_null":
            return {
                "ok": False,
                "data": None,
                "purpose": op.purpose,
                "fromCache": False,
                "degraded": True,
                "latencyMs": elapsed_ms,
                "protocol": protocol,
                "evidenceTier": f"external_{protocol}",
                "errorCode": err_code,
                "errorMessage": err.message if isinstance(err, AppError) else str(err)[:240],
                "fetchedAt": clock.now().isoformat(),
            }
        raise

    finally:
        connector_receipts.delivery_id.reset(delivery_token)


async def execute_action_prefetches(
    session: AsyncSession,
    user: CurrentUser,
    enrichments: list[dict[str, Any]],
    object_values: dict[str, Any],
) -> dict[str, Any]:
    """Execute Action Pre-Fetch Enrichments (信息1辅助下一步): returns decision-support cards, param defaults & preFetch context."""
    cards: list[dict[str, Any]] = []
    param_defaults: dict[str, Any] = {}
    param_options: dict[str, list[Any]] = {}
    prefetch_ctx: dict[str, Any] = {}

    has_op_table = (
        hasattr(session, "scalar")
        and hasattr(session, "info")
        and session.info.get("ontology_id") is not None
        and await relation_exists(session, "public.ext_operation")
    )

    for spec in (enrichments or [])[:4]:
        alias = str(spec.get("alias") or "").strip()
        op_ref = str(spec.get("connectorOp") or "")
        if not alias or "." not in op_ref:
            continue
        sys_code, op_code = op_ref.split(".", 1)
        if has_op_table:
            oid = require_ontology_id(session)
            reg_op = await session.scalar(
                select(ExtOperation)
                .join(ExtSystem, ExtSystem.id == ExtOperation.sys_id)
                .where(
                    ExtOperation.ontology_id == oid,
                    ExtSystem.ontology_id == oid,
                    ExtSystem.code == sys_code,
                    ExtOperation.code == op_code,
                )
            )
            if reg_op is not None and reg_op.purpose not in ("fetch", "probe"):
                raise AppError(
                    f"动作前置预取仅允许执行只读操作（fetch / probe），禁止执行 {sys_code}.{op_code}（用途：{reg_op.purpose}）",
                    code="PREFETCH_PURPOSE_FORBIDDEN",
                    status_code=422,
                )
        mapped_inputs: dict[str, Any] = {}
        for k, src in (spec.get("inputs") or {}).items():
            if isinstance(src, str) and src.startswith("object."):
                mapped_inputs[k] = object_values.get(src[7:])
            else:
                mapped_inputs[k] = src

        raw_timeout_ms = spec.get("timeoutMs") if spec.get("timeoutMs") is not None else spec.get("timeout_ms")
        res = await execute_connector_operation(
            session,
            user,
            sys_code,
            op_code,
            mapped_inputs,
            caller_kind="action_prefetch",
            allowed_purposes=("fetch", "probe"),
            timeout_ms_override=raw_timeout_ms,
        )
        data = res.get("data")
        prefetch_ctx[alias] = data
        ui_card = spec.get("uiCard") or {}
        display_fields = []
        for f in ui_card.get("fields") or []:
            val = extract_json_path(data, str(f.get("path") or "")) if data is not None else None
            display_fields.append({"label": f.get("label") or f.get("path"), "value": val, "unit": f.get("unit") or ""})
        cards.append({
            "alias": alias,
            "title": ui_card.get("title") or f"{sys_code}.{op_code}",
            "ok": res.get("ok", False),
            "degraded": res.get("degraded", False),
            "protocol": res.get("protocol"),
            "fetchedAt": res.get("fetchedAt"),
            "errorMessage": res.get("errorMessage"),
            "fields": display_fields,
            "raw": data if not display_fields else None,
        })
        if data is not None:
            for pname, binding in (spec.get("paramBindings") or {}).items():
                if not isinstance(binding, dict):
                    continue
                expr = str(binding.get("expr") or "")
                prefix = f"{alias}."
                sub_path = expr[len(prefix):] if expr.startswith(prefix) else expr
                extracted = extract_json_path(data, sub_path)
                if binding.get("mode") == "options" and isinstance(extracted, list):
                    param_options[pname] = extracted[:100]
                elif extracted is not None:
                    param_defaults[pname] = extracted

    return {
        "cards": cards,
        "paramDefaults": param_defaults,
        "paramOptions": param_options,
        "preFetch": prefetch_ctx,
    }


def _op_out(op: ExtOperation, sys_code: str = "", protocol: str = "http_rest") -> dict[str, Any]:
    return {
        "id": op.id,
        "sysCode": sys_code,
        "protocol": protocol,
        "code": op.code,
        "name": op.name,
        "description": op.description,
        "purpose": op.purpose,
        "protocolOp": op.protocol_op_json or {},
        "inputSchema": op.input_schema or {},
        "outputSchema": op.output_schema or {},
        "requestMapping": op.request_mapping,
        "responseExtract": op.response_extract,
        "cacheTtlS": op.cache_ttl_s,
        "timeoutMs": op.timeout_ms,
        "fallbackPolicy": op.fallback_policy,
        "boundObjectTypes": op.bound_object_types or [],
        "aiUsageHint": op.ai_usage_hint,
        "status": op.status,
        "lockVersion": op.lock_version,
    }


@router.put("/ext-systems/{sys_code}/protocol-config", summary="配置外部系统协议（http_rest / mcp_client / message_queue / knowledge_graph）")
async def save_protocol_config(sys_code: str, body: ProtocolConfigIn, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "external-systems", "manage")
    oid = require_ontology_id(session)
    sys_row = await session.scalar(select(ExtSystem).where(ExtSystem.ontology_id == oid, ExtSystem.code == sys_code))
    if sys_row is None:
        raise NotFound("外部系统不存在")
    sys_row.protocol = body.protocol  # type: ignore[attr-defined]
    sys_row.protocol_config_json = body.protocol_config  # type: ignore[attr-defined]
    if body.auth_secret:
        sys_row.auth_cipher = encrypt_password(body.auth_secret)  # type: ignore[attr-defined]
    sys_row.network_allowlist_json = body.network_allowlist  # type: ignore[attr-defined]
    sys_row.data_boundary = body.data_boundary  # type: ignore[attr-defined]
    await session.flush()
    return {
        "sysCode": sys_row.code,
        "protocol": body.protocol,
        "dataBoundary": body.data_boundary,
        "hasSecret": bool(getattr(sys_row, "auth_cipher", None)),
    }


@router.get("/ext-systems/{sys_code}/operations", summary="列出连接器操作（probe / fetch / action / emit）")
async def list_operations(
    sys_code: str,
    session: SessionDep,
    user: CurrentUserDep,
    purpose: OperationPurpose | None = Query(default=None),
) -> dict[str, Any]:
    check_func(user, "external-systems", "view")
    oid = require_ontology_id(session)
    sys_row = await session.scalar(select(ExtSystem).where(ExtSystem.ontology_id == oid, ExtSystem.code == sys_code))
    if sys_row is None:
        raise NotFound("外部系统不存在")
    if not await relation_exists(session, "public.ext_operation"):
        return {"items": [], "total": 0}
    stmt = select(ExtOperation).where(ExtOperation.ontology_id == oid, ExtOperation.sys_id == sys_row.id)
    if purpose:
        stmt = stmt.where(ExtOperation.purpose == purpose)
    rows = list(await session.scalars(stmt.order_by(ExtOperation.purpose.asc(), ExtOperation.id.asc())))
    proto = str(getattr(sys_row, "protocol", "http_rest") or "http_rest")
    return {"items": [_op_out(r, sys_row.code, proto) for r in rows], "total": len(rows)}


@router.post("/ext-systems/{sys_code}/operations", summary="新增连接器操作（支持 fetch / action / emit / probe）", status_code=201)
async def create_operation(sys_code: str, body: OperationIn, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "external-systems", "manage")
    oid = require_ontology_id(session)
    sys_row = await session.scalar(select(ExtSystem).where(ExtSystem.ontology_id == oid, ExtSystem.code == sys_code))
    if sys_row is None:
        raise NotFound("外部系统不存在")
    proto = str(getattr(sys_row, "protocol", "http_rest") or "http_rest")
    if proto == "knowledge_graph" and body.protocol_op.get("queryTemplate"):
        validate_kg_readonly_query(str(body.protocol_op["queryTemplate"]), str(body.protocol_op.get("kgDialect") or "cypher"))
    dup = await session.scalar(
        select(ExtOperation).where(ExtOperation.ontology_id == oid, ExtOperation.sys_id == sys_row.id, ExtOperation.code == body.code)
    )
    if dup is not None:
        raise Conflict("操作编码已存在", code="DUPLICATE_KEY")
    now = clock.now()
    row = ExtOperation(
        ontology_id=oid,
        sys_id=sys_row.id,
        code=body.code,
        name=body.name.strip(),
        description=body.description.strip(),
        purpose=body.purpose,
        protocol_op_json=body.protocol_op,
        input_schema=body.input_schema,
        output_schema=body.output_schema,
        request_mapping=body.request_mapping,
        response_extract=body.response_extract,
        cache_ttl_s=body.cache_ttl_s,
        timeout_ms=body.timeout_ms,
        fallback_policy=body.fallback_policy,
        bound_object_types=body.bound_object_types,
        ai_usage_hint=body.ai_usage_hint.strip(),
        status=body.status,
        created_by=user.id,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    await session.flush()
    return _op_out(row, sys_row.code, proto)


def _invalidate_op_cache(oid: int, sys_id: int, op_id: int) -> None:
    prefix = f"{oid}:{sys_id}:{op_id}:"
    for key in [k for k in _FETCH_CACHE if k.startswith(prefix)]:
        _FETCH_CACHE.pop(key, None)


@router.put("/ext-systems/{sys_code}/operations/{op_code}", summary="更新连接器操作定义")
async def update_operation(
    sys_code: str,
    op_code: str,
    body: OperationUpdateIn,
    session: SessionDep,
    user: CurrentUserDep,
) -> dict[str, Any]:
    check_func(user, "external-systems", "manage")
    oid = require_ontology_id(session)
    sys_row = await session.scalar(select(ExtSystem).where(ExtSystem.ontology_id == oid, ExtSystem.code == sys_code))
    if sys_row is None:
        raise NotFound("外部系统不存在")
    row = await session.scalar(
        select(ExtOperation).where(
            ExtOperation.ontology_id == oid,
            ExtOperation.sys_id == sys_row.id,
            ExtOperation.code == op_code,
        )
    )
    if row is None:
        raise NotFound(f"外部操作不存在：{sys_code}.{op_code}")
    proto = str(getattr(sys_row, "protocol", "http_rest") or "http_rest")
    fields = body.model_fields_set
    if "protocol_op" in fields and body.protocol_op is not None:
        if proto == "knowledge_graph" and body.protocol_op.get("queryTemplate"):
            validate_kg_readonly_query(
                str(body.protocol_op["queryTemplate"]),
                str(body.protocol_op.get("kgDialect") or "cypher"),
            )
        row.protocol_op_json = body.protocol_op
    if "name" in fields and body.name is not None:
        row.name = body.name.strip()
    if "description" in fields and body.description is not None:
        row.description = body.description.strip()
    if "purpose" in fields and body.purpose is not None:
        row.purpose = body.purpose
    if "input_schema" in fields and body.input_schema is not None:
        row.input_schema = body.input_schema
    if "output_schema" in fields and body.output_schema is not None:
        row.output_schema = body.output_schema
    if "request_mapping" in fields:
        row.request_mapping = body.request_mapping
    if "response_extract" in fields:
        row.response_extract = body.response_extract
    if "cache_ttl_s" in fields and body.cache_ttl_s is not None:
        row.cache_ttl_s = body.cache_ttl_s
    if "timeout_ms" in fields and body.timeout_ms is not None:
        row.timeout_ms = body.timeout_ms
    if "fallback_policy" in fields and body.fallback_policy is not None:
        row.fallback_policy = body.fallback_policy
    if "bound_object_types" in fields and body.bound_object_types is not None:
        row.bound_object_types = body.bound_object_types
    if "ai_usage_hint" in fields and body.ai_usage_hint is not None:
        row.ai_usage_hint = body.ai_usage_hint.strip()
    if "status" in fields and body.status is not None:
        row.status = body.status
    row.lock_version = int(row.lock_version or 1) + 1
    row.updated_at = clock.now()
    await session.flush()
    _invalidate_op_cache(oid, sys_row.id, row.id)
    return _op_out(row, sys_row.code, proto)


@router.delete("/ext-systems/{sys_code}/operations/{op_code}", summary="删除连接器操作")
async def delete_operation(
    sys_code: str,
    op_code: str,
    session: SessionDep,
    user: CurrentUserDep,
) -> dict[str, Any]:
    check_func(user, "external-systems", "manage")
    oid = require_ontology_id(session)
    sys_row = await session.scalar(select(ExtSystem).where(ExtSystem.ontology_id == oid, ExtSystem.code == sys_code))
    if sys_row is None:
        raise NotFound("外部系统不存在")
    row = await session.scalar(
        select(ExtOperation).where(
            ExtOperation.ontology_id == oid,
            ExtOperation.sys_id == sys_row.id,
            ExtOperation.code == op_code,
        )
    )
    if row is None:
        raise NotFound(f"外部操作不存在：{sys_code}.{op_code}")
    op_id = row.id
    await session.delete(row)
    await session.flush()
    _invalidate_op_cache(oid, sys_row.id, op_id)
    return {"deleted": True, "sysCode": sys_code, "code": op_code}


@router.post("/ext-systems/{sys_code}/operations/{op_code}:execute", summary="执行或试调连接器操作（fetch / emit / query_kg）")
async def execute_operation_api(
    sys_code: str, op_code: str, body: ExecuteOperationIn, session: SessionDep, user: CurrentUserDep,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    check_func(user, "external-systems", "view")
    if idempotency_key:
        prior = await connector_receipts.lookup(session, user, key=idempotency_key)
        if prior is not None:
            check_func(user, "external-systems", "manage")
            return connector_receipts.replay(prior, sys_code, op_code, body.inputs)
    oid = require_ontology_id(session)
    sys_row = await session.scalar(select(ExtSystem).where(ExtSystem.ontology_id == oid, ExtSystem.code == sys_code))
    if sys_row is None:
        raise NotFound(f"外部系统/连接器不存在：{sys_code}")
    _ensure_ext_system_active(sys_row)
    op = await session.scalar(
        select(ExtOperation).where(
            ExtOperation.ontology_id == oid,
            ExtOperation.sys_id == sys_row.id,
            ExtOperation.code == op_code,
            ExtOperation.status == "active",
        )
    )
    if op is None:
        raise NotFound(f"外部操作不存在或已停用：{sys_code}.{op_code}")
    if op.purpose in ("action", "emit"):
        check_func(user, "external-systems", "manage")
        return await connector_receipts.dispatch(session, user, sys_row, op, body.inputs, idempotency_key)
    return await execute_connector_operation(
        session, user, sys_code, op_code, body.inputs, caller_kind="api", bypass_cache=body.bypass_cache,
        allowed_purposes=("probe", "fetch"),
    )


@router.get("/connector-runs/{run_id}")
async def connector_run(run_id: str, session: SessionDep, user: CurrentUserDep):
    check_func(user, "external-systems", "manage")
    return connector_receipts.public(await connector_receipts.lookup(session, user, run_id=run_id))


@router.get("/ext-systems/{sys_code}/operations/{op_code}/receipt")
async def connector_request_receipt(sys_code: str, op_code: str, session: SessionDep, user: CurrentUserDep,
                                    key: str = Header(alias="Idempotency-Key")):
    check_func(user, "external-systems", "manage")
    row = await connector_receipts.lookup(session, user, key=key)
    if not row or (row.sys_code, row.op_code) != (sys_code, op_code):
        raise NotFound("执行回执不存在")
    return connector_receipts.public(row)


class ReconcileConnectorIn(ApiModel):
    outcome: Literal["succeeded", "failed"]
    note: str = Field(min_length=1, max_length=500)


@router.post("/connector-runs/{run_id}:reconcile")
async def reconcile_connector(run_id: str, body: ReconcileConnectorIn, session: SessionDep, user: CurrentUserDep):
    check_func(user, "external-systems", "manage")
    row = await connector_receipts.lookup(session, user, run_id=run_id, lock=True)
    receipt = connector_receipts.public(row)
    if receipt["status"] != "unknown":
        if row.status == body.outcome and receipt["reconciliation"]:
            return receipt
        raise Conflict("仅结果未知的执行可以对账", code="CONNECTOR_RUN_STATE")
    if not body.note.strip():
        raise AppError("请填写外部核验依据", code="CONNECTOR_RECONCILIATION_REQUIRED", status_code=422)
    row.status, row.error_code = body.outcome, None
    row.receipt = {k: v for k, v in row.receipt.items() if k != "result"}
    row.receipt = {**row.receipt, "reconciliation": {"by": user.id, "note": body.note.strip(), "at": clock.now().isoformat()}}
    await session.flush()
    return connector_receipts.public(row)


@router.post("/ext-systems/{sys_code}:discover-mcp-tools", summary="从外部 MCP Server 发现并列出可导入工具清单")
async def discover_mcp_tools(sys_code: str, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "external-systems", "manage")
    oid = require_ontology_id(session)
    sys_row = await session.scalar(select(ExtSystem).where(ExtSystem.ontology_id == oid, ExtSystem.code == sys_code))
    if sys_row is None:
        raise NotFound("外部系统不存在")
    _ensure_ext_system_active(sys_row)
    headers = await _build_sys_headers(sys_row)
    allowlist = getattr(sys_row, "network_allowlist_json", None) or []
    pinned, pin_h, ext = await pin_model_url(sys_row.endpoint, allowlist_cidrs=allowlist)
    req_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        **_mcp_session_header(sys_row),
        **pin_h,
        **headers,
    }
    async with httpx.AsyncClient(timeout=15.0, verify=tls_verify(), trust_env=False, follow_redirects=False) as client:
        resp = await client.post(
            pinned,
            json={"jsonrpc": "2.0", "id": "discover-1", "method": "tools/list", "params": {}},
            headers=req_headers,
            extensions=ext,
        )
        if resp.status_code in (400, 404) and sys_row.id in _MCP_SESSION_IDS:
            _MCP_SESSION_IDS.pop(sys_row.id, None)
        if resp.status_code >= 400:
            raise AppError(f"外部 MCP Server 工具发现失败（HTTP {resp.status_code}）", code="MCP_DISCOVER_FAILED", status_code=502)
        _remember_mcp_session(sys_row.id, resp)
        payload = _parse_mcp_response(resp, expected_id="discover-1")
    tools = ((payload.get("result") or {}) if isinstance(payload, dict) else {}).get("tools") or []
    return {"sysCode": sys_code, "tools": tools, "total": len(tools)}


@router.post("/ext-systems/{sys_code}:import-mcp-tools", summary="将外部 MCP 工具批量导入为本体 fetch / action 操作")
async def import_mcp_tools(sys_code: str, body: McpImportToolsIn, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "external-systems", "manage")
    oid = require_ontology_id(session)
    sys_row = await session.scalar(select(ExtSystem).where(ExtSystem.ontology_id == oid, ExtSystem.code == sys_code))
    if sys_row is None:
        raise NotFound("外部系统不存在")
    imported = []
    now = clock.now()
    for t in body.tools:
        raw_name = str(t.get("name") or "").strip()
        if not raw_name:
            continue
        code = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_name)[:62]
        purpose = "action" if t.get("purpose") == "action" else "fetch"
        existing = await session.scalar(
            select(ExtOperation).where(ExtOperation.ontology_id == oid, ExtOperation.sys_id == sys_row.id, ExtOperation.code == code)
        )
        if existing is None:
            existing = ExtOperation(
                ontology_id=oid,
                sys_id=sys_row.id,
                code=code,
                name=str(t.get("title") or raw_name)[:128],
                description=str(t.get("description") or "")[:1000],
                purpose=purpose,
                protocol_op_json={"mcpTool": raw_name},
                input_schema=t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {},
                output_schema={},
                cache_ttl_s=15 if purpose == "fetch" else 0,
                ai_usage_hint=str(t.get("description") or "")[:300],
                created_by=user.id,
                created_at=now,
                updated_at=now,
            )
            session.add(existing)
        else:
            existing.description = str(t.get("description") or existing.description)[:1000]
            existing.purpose = purpose
            existing.input_schema = t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else existing.input_schema
            existing.updated_at = now
        imported.append({"code": code, "purpose": purpose})
    await session.flush()
    return {"sysCode": sys_code, "imported": imported, "count": len(imported)}


@router.get("/connectors/fetch-operations", summary="汇总当前工作空间全部已启用的只读 fetch 连接器（供 AI/Logic Flow/动作辅助发现）")
async def list_all_fetch_operations(session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    _check_fetch_catalog_access(user)
    oid = require_ontology_id(session)
    if not await relation_exists(session, "public.ext_operation"):
        return {"items": [], "total": 0}
    rows = (
        await session.execute(
            select(ExtOperation, ExtSystem.code, ExtSystem.protocol, ExtSystem.status)
            .join(ExtSystem, ExtSystem.id == ExtOperation.sys_id)
            .where(
                ExtOperation.ontology_id == oid,
                ExtSystem.ontology_id == oid,
                ExtOperation.purpose == "fetch",
                ExtOperation.status == "active",
                ExtSystem.status != ExtSystemStatus.disabled,
            )
            .order_by(ExtSystem.code.asc(), ExtOperation.code.asc())
        )
    ).all()
    items = [
        _op_out(op, sc, str(proto or "http_rest"))
        for op, sc, proto, sys_status in rows
        if sys_status != ExtSystemStatus.disabled
    ]
    return {"items": items, "total": len(items)}
