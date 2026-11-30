"""Wave 4: Apache IoTDB (Tree Model & 2.0 Table Model) Controlled Native Read-Only Time-Series Adapter.

Never mirrors billion-row telemetry into PostgreSQL; pushes down `latest`, `aggregate`, `downsample`
(`GROUP BY TIME` / `DATE_BIN`), and bounded `raw_points` directly to IoTDB REST API v2 with strict
anti-injection validation, DNS IP pinning, and response bounds.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import os
import re
import socket
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends
from pydantic import ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.auth import CurrentUser, CurrentUserDep, check_func, resolve_user
from app.common.context import ViewContext, get_view_context, readonly_extra
from app.common.ontology import require_ontology_id
from app.core.config import get_settings
from app.core.errors import AppError, Forbidden, NotFound
from app.core.schema import ApiModel
from app.db.session import SessionDep
from app.modules.auto_ontology.introspect import Column, Table
from app.modules.data import connector
from app.modules.data.models import Datasource
from app.modules.data.secrets import decrypt_password
from app.modules.integration.adapters import forbidden_metadata_host, tls_verify

router = APIRouter(tags=["timeseries-iotdb"])

SCHEMA = "iotdb"
MAX_IOTDB_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_DOWNSAMPLE_POINTS = 1000
MAX_RAW_POINTS = 2000

_TREE_PATH_RE = re.compile(r"^root(?:\.[A-Za-z0-9_`*]{1,64}){1,12}$")
_TABLE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_MEASUREMENT_RE = re.compile(r"^[A-Za-z0-9_*-]{1,64}$")
_INTERVAL_RE = re.compile(r"^\d+(?:ms|s|m|h|d)$")
_AGG_OPS = frozenset({
    "AVG",
    "MAX_VALUE",
    "MIN_VALUE",
    "SUM",
    "COUNT",
    "FIRST_VALUE",
    "LAST_VALUE",
    "MAX",
    "MIN",
    "FIRST",
    "LAST",
})
_TREE_AGG_MAP = {
    "MAX": "MAX_VALUE",
    "MIN": "MIN_VALUE",
    "LAST": "LAST_VALUE",
    "FIRST": "FIRST_VALUE",
}
_TABLE_AGG_MAP = {
    "MAX_VALUE": "MAX",
    "MIN_VALUE": "MIN",
    "LAST_VALUE": "LAST",
    "FIRST_VALUE": "FIRST",
}


class IoTDBQueryIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    datasource_code: str = Field(min_length=1, max_length=64)
    path_or_table: str = Field(min_length=1, max_length=255)
    measurements: list[str] = Field(default_factory=list, max_length=32)
    mode: Literal["latest", "aggregate", "downsample", "raw_points"] = "downsample"
    agg: str = Field(default="AVG", max_length=24)
    start_time: str | None = None
    end_time: str | None = None
    interval: str | None = None
    tag_filters: dict[str, Any] = Field(default_factory=dict)
    limit: int = Field(default=500, ge=1, le=MAX_RAW_POINTS)


class IoTDBIntrospectIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    datasource_code: str = Field(min_length=1, max_length=64)
    scope_prefix: str = Field(default="root.**", max_length=200)
    table_name: str | None = Field(default=None, max_length=64)
    limit: int = Field(default=50, ge=1, le=200)


async def pin_iotdb_url(url: str) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Validate IoTDB HTTP(S) URL using datasource network allowlist (`RENGU_DS_ALLOWED_HOSTS`) & SSRF guard."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise AppError("IoTDB 地址须为合法的 http 或 https 地址", code="IOTDB_URL_INVALID", status_code=422)
    hostname = parts.hostname.rstrip(".").lower()
    if forbidden_metadata_host(hostname):
        raise AppError("IoTDB 地址被安全策略禁止（云元数据或链路本地地址）", code="IOTDB_URL_FORBIDDEN", status_code=422)

    allowed_hosts = {
        item.strip().lower().rstrip(".")
        for item in os.environ.get("RENGU_DS_ALLOWED_HOSTS", "").split(",")
        if item.strip()
    }
    enforce_allowlist = connector.real_connect_enabled() or get_settings().env == "prod" or bool(allowed_hosts)
    if enforce_allowlist and hostname not in allowed_hosts:
        raise AppError(
            "IoTDB 主机未列入数据源允许访问名单（RENGU_DS_ALLOWED_HOSTS）",
            code="IOTDB_HOST_NOT_ALLOWED",
            status_code=422,
        )

    port = parts.port or (443 if parts.scheme == "https" else 18080)
    try:
        records = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(hostname, port, type=socket.SOCK_STREAM),
            timeout=5.0,
        )
        ips = {ipaddress.ip_address(r[4][0].split("%")[0]) for r in records}
    except (OSError, asyncio.TimeoutError, ValueError):
        raise AppError("无法解析 IoTDB 主机地址", code="IOTDB_HOST_UNRESOLVABLE", status_code=503) from None

    if not ips:
        raise AppError("无法解析 IoTDB 主机地址", code="IOTDB_HOST_UNRESOLVABLE", status_code=503)

    for ip in ips:
        if (
            forbidden_metadata_host(str(ip))
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_unspecified
            or (isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped)
            or ip == ipaddress.ip_address("100.100.100.200")
        ):
            raise AppError("IoTDB 主机解析到受禁网络地址", code="IOTDB_URL_FORBIDDEN", status_code=422)

    chosen = sorted(ips, key=lambda item: (item.version, int(item)))[0]
    host_lit = f"[{chosen}]" if chosen.version == 6 else str(chosen)
    pinned = f"{parts.scheme}://{host_lit}:{port}{parts.path or '/'}"
    if parts.query:
        pinned += f"?{parts.query}"
    authority = f"[{hostname}]" if ":" in hostname else hostname
    headers = {"Host": f"{authority}:{port}"}
    extensions = {"sni_hostname": hostname} if parts.scheme == "https" else {}
    return pinned, headers, extensions


def validate_iotdb_tree_path(path: str) -> str:
    cleaned = (path or "").strip()
    if not _TREE_PATH_RE.fullmatch(cleaned) or ".." in cleaned or ";" in cleaned:
        raise AppError("IoTDB 树模型路径格式非法（须以 root. 开头且仅含合法路径段）", code="IOTDB_PATH_INVALID", status_code=422)
    return cleaned


def validate_iotdb_table_ident(name: str) -> str:
    cleaned = (name or "").strip()
    if not _TABLE_IDENT_RE.fullmatch(cleaned):
        raise AppError("IoTDB 表/列标识符不合法", code="IOTDB_IDENT_INVALID", status_code=422)
    return cleaned


def _parse_iso_ms(raw: str | None, *, default_delta: timedelta) -> int:
    if not raw:
        return int((datetime.now(timezone.utc) + default_delta).timestamp() * 1000)
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except ValueError:
        raise AppError("时间格式须为 ISO8601", code="IOTDB_TIME_INVALID", status_code=422) from None


def _auto_interval(start_ms: int, end_ms: int, requested: str | None) -> str:
    if requested and _INTERVAL_RE.fullmatch(requested.strip()):
        return requested.strip()
    span_s = max(1, (end_ms - start_ms) // 1000)
    bucket_s = max(1, math.ceil(span_s / 300))
    if bucket_s >= 3600:
        return f"{max(1, bucket_s // 3600)}h"
    if bucket_s >= 60:
        return f"{max(1, bucket_s // 60)}m"
    return f"{bucket_s}s"


def _resolve_time_column(ts_cfg: dict[str, Any] | None) -> str:
    raw = (ts_cfg or {}).get("timeColumn")
    if raw is None:
        raw = (ts_cfg or {}).get("time_column")
    if raw is None or not str(raw).strip():
        return "time"
    return validate_iotdb_table_ident(str(raw))


def _resolve_max_points(ts_cfg: dict[str, Any] | None) -> int:
    raw = (ts_cfg or {}).get("maxPoints")
    if raw is None:
        raw = (ts_cfg or {}).get("max_points")
    if raw is None or isinstance(raw, bool):
        return MAX_RAW_POINTS
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return MAX_RAW_POINTS
    return max(1, min(val, MAX_RAW_POINTS))


def build_iotdb_sql(
    *,
    model: str,
    path_or_table: str,
    measurements: list[str],
    mode: str,
    agg: str,
    start_ms: int | None,
    end_ms: int | None,
    interval: str | None,
    tag_filters: dict[str, Any],
    limit: int,
    time_column: str = "time",
    max_points: int | None = None,
    explicit_window: bool | None = None,
) -> str:
    """Build strictly validated, read-only IoTDB SQL for Tree Model (1.x/2.x) or Table Model (2.x)."""
    agg_u = (agg or "AVG").strip().upper()
    if agg_u not in _AGG_OPS:
        raise AppError(f"不支持的时序聚合算子：{agg}", code="IOTDB_AGG_INVALID", status_code=422)
    model_l = (model or "tree").strip().lower()
    agg_u = _TABLE_AGG_MAP.get(agg_u, agg_u) if model_l == "table" else _TREE_AGG_MAP.get(agg_u, agg_u)
    safe_cols = [m.strip() for m in (measurements or []) if m and _MEASUREMENT_RE.fullmatch(m.strip())]
    time_col = validate_iotdb_table_ident(time_column or "time")
    eff_max_points = max(1, min(int(max_points), MAX_RAW_POINTS)) if max_points is not None else MAX_RAW_POINTS
    raw_limit = max(1, min(int(limit), eff_max_points))
    downsample_limit = max(1, min(MAX_DOWNSAMPLE_POINTS, eff_max_points))

    if model_l == "table":
        tbl = validate_iotdb_table_ident(path_or_table)
        where_parts: list[str] = []
        if mode == "latest":
            if explicit_window is not False:
                if start_ms is not None:
                    where_parts.append(f"{time_col} >= {start_ms}")
                if end_ms is not None:
                    where_parts.append(f"{time_col} <= {end_ms}")
        else:
            eff_end_ms = end_ms if end_ms is not None else _parse_iso_ms(None, default_delta=timedelta(0))
            eff_start_ms = start_ms if start_ms is not None else _parse_iso_ms(None, default_delta=timedelta(hours=-24))
            where_parts.extend([f"{time_col} >= {eff_start_ms}", f"{time_col} <= {eff_end_ms}"])
        for tk, tv in (tag_filters or {}).items():
            tcol = validate_iotdb_table_ident(str(tk))
            if isinstance(tv, bool):
                where_parts.append(f"{tcol} = {'true' if tv else 'false'}")
            elif isinstance(tv, (int, float)):
                if not math.isfinite(float(tv)):
                    raise AppError("时序过滤数值不合法", code="IOTDB_FILTER_INVALID", status_code=422)
                where_parts.append(f"{tcol} = {tv}")
            else:
                esc = str(tv).replace("'", "''")
                where_parts.append(f"{tcol} = '{esc}'")
        where_clause = f" WHERE {' AND '.join(where_parts)}" if where_parts else ""
        validated_cols = [validate_iotdb_table_ident(c) for c in safe_cols]
        non_time_cols = [c for c in validated_cols if c.lower() != time_col.lower()]
        if not validated_cols:
            select_cols_sql = "*"
        elif non_time_cols:
            select_cols_sql = f"{time_col}, " + ", ".join(non_time_cols)
        else:
            select_cols_sql = time_col
        if mode == "latest":
            return f"SELECT {select_cols_sql} FROM {tbl}{where_clause} ORDER BY {time_col} DESC LIMIT 1"
        if mode == "aggregate":
            if not safe_cols:
                return f"SELECT COUNT(*) AS cnt FROM {tbl}{where_clause}"
            aggs = ", ".join(f"{agg_u}({c}) AS {c}" for c in validated_cols)
            return f"SELECT {aggs} FROM {tbl}{where_clause}"
        if mode == "downsample":
            eff_end_ms = end_ms if end_ms is not None else _parse_iso_ms(None, default_delta=timedelta(0))
            eff_start_ms = start_ms if start_ms is not None else _parse_iso_ms(None, default_delta=timedelta(hours=-24))
            iv = _auto_interval(eff_start_ms, eff_end_ms, interval)
            if not safe_cols:
                return f"SELECT DATE_BIN({iv}, {time_col}) AS bucket, COUNT(*) AS cnt FROM {tbl}{where_clause} GROUP BY 1 ORDER BY 1 LIMIT {downsample_limit}"
            aggs = ", ".join(f"{agg_u}({c}) AS {c}" for c in validated_cols)
            return f"SELECT DATE_BIN({iv}, {time_col}) AS bucket, {aggs} FROM {tbl}{where_clause} GROUP BY 1 ORDER BY 1 LIMIT {downsample_limit}"
        return f"SELECT {select_cols_sql} FROM {tbl}{where_clause} ORDER BY {time_col} ASC LIMIT {raw_limit}"

    # Tree model (default)
    path = validate_iotdb_tree_path(path_or_table)
    cols_sql = ", ".join(safe_cols) if safe_cols else "*"
    if mode == "latest":
        return f"SELECT LAST {cols_sql} FROM {path}"
    eff_end_ms = end_ms if end_ms is not None else _parse_iso_ms(None, default_delta=timedelta(0))
    eff_start_ms = start_ms if start_ms is not None else _parse_iso_ms(None, default_delta=timedelta(hours=-24))
    if mode == "aggregate":
        if not safe_cols:
            return f"SELECT COUNT(*) FROM {path} WHERE time >= {eff_start_ms} AND time <= {eff_end_ms}"
        aggs = ", ".join(f"{agg_u}({c})" for c in safe_cols)
        return f"SELECT {aggs} FROM {path} WHERE time >= {eff_start_ms} AND time <= {eff_end_ms}"
    if mode == "downsample":
        iv = _auto_interval(eff_start_ms, eff_end_ms, interval)
        aggs = ", ".join(f"{agg_u}({c})" for c in safe_cols) if safe_cols else f"{agg_u}(*)"
        return f"SELECT {aggs} FROM {path} GROUP BY ([{eff_start_ms}, {eff_end_ms}), {iv}) LIMIT {downsample_limit}"
    return f"SELECT {cols_sql} FROM {path} WHERE time >= {eff_start_ms} AND time <= {eff_end_ms} LIMIT {raw_limit}"


def _datasource_to_cfg(ds: Any) -> dict[str, Any]:
    return {
        "host": getattr(ds, "host", ""),
        "port": getattr(ds, "port", None) or 18080,
        "database": getattr(ds, "database", "") or "",
        "user": getattr(ds, "username", "") or "",
        "password": decrypt_password(getattr(ds, "password_enc", None)) or "" if getattr(ds, "password_enc", None) else "",
        "ssl": bool(getattr(ds, "ssl", False)),
        "tsdb_config": getattr(ds, "tsdb_config_json", None) or {},
    }


async def execute_iotdb_rest_sql_cfg(cfg: dict[str, Any], sql: str) -> dict[str, Any]:
    """Execute read-only SQL against IoTDB REST API v2 (`/rest/v2/query` or `/rest/table/v1/query`) using plain config dict."""
    stripped = sql.strip().upper()
    if not (stripped.startswith("SELECT ") or stripped.startswith("SHOW ") or stripped.startswith("DESC ") or stripped.startswith("COUNT ")):
        raise AppError("IoTDB 仅允许只读查询语句（SELECT / SHOW / DESC / COUNT）", code="IOTDB_READONLY_VIOLATION", status_code=422)

    scheme = "https" if cfg.get("ssl") else "http"
    port = int(cfg.get("port") or 18080)
    host = str(cfg.get("host") or "").strip()
    ts_cfg = cfg.get("tsdb_config") or cfg.get("tsdbConfig") or {}
    model = str(ts_cfg.get("iotdbModel") or "tree").lower()
    endpoint_path = "/rest/table/v1/query" if model == "table" else "/rest/v2/query"
    url = f"{scheme}://{host}:{port}{endpoint_path}"

    pinned, pin_h, ext = await pin_iotdb_url(url)
    user_name = str(cfg.get("user") or "")
    password = str(cfg.get("password") or "")
    auth = httpx.BasicAuth(user_name or "root", password) if (user_name or password) else None
    body: dict[str, Any] = {"sql": sql}
    db_name = str(cfg.get("database") or "").strip()
    if model == "table" and db_name and "*" not in db_name:
        body["database"] = db_name

    async with httpx.AsyncClient(
        timeout=15.0, verify=tls_verify(), trust_env=False, follow_redirects=False, auth=auth
    ) as client:
        async with client.stream("POST", pinned, json=body, headers={"Content-Type": "application/json", **pin_h}, extensions=ext) as resp:
            buf = bytearray()
            async for chunk in resp.aiter_bytes():
                buf.extend(chunk)
                if len(buf) > MAX_IOTDB_RESPONSE_BYTES:
                    raise AppError("IoTDB 响应超过 16 MiB 上限，请缩小时间窗或增大降采样间隔", code="IOTDB_RESPONSE_TOO_LARGE", status_code=502)
            if resp.status_code in (401, 403):
                raise AppError("IoTDB 认证失败或只读权限不足", code="IOTDB_AUTH_FAILED", status_code=502)
            if resp.status_code >= 400:
                raise AppError(f"IoTDB 查询失败（HTTP {resp.status_code}）", code="IOTDB_QUERY_FAILED", status_code=502)
            raw = json.loads(buf.decode("utf-8", errors="replace"))

    if isinstance(raw, dict) and raw.get("code") not in (None, 200):
        raise AppError(f"IoTDB 执行错误：{raw.get('message', raw.get('code'))}", code="IOTDB_EXEC_ERROR", status_code=502)
    return normalize_iotdb_response(
        raw,
        sql,
        time_column=_resolve_time_column(ts_cfg),
        max_points=_resolve_max_points(ts_cfg),
    )


async def execute_iotdb_rest_sql(ds: Datasource, sql: str) -> dict[str, Any]:
    """Execute read-only SQL against IoTDB REST API v2 (`/rest/v2/query`)."""
    stripped = sql.strip().upper()
    if not (stripped.startswith("SELECT ") or stripped.startswith("SHOW ") or stripped.startswith("DESC ") or stripped.startswith("COUNT ")):
        raise AppError("IoTDB 仅允许只读查询语句（SELECT / SHOW / DESC / COUNT）", code="IOTDB_READONLY_VIOLATION", status_code=422)
    return await execute_iotdb_rest_sql_cfg(_datasource_to_cfg(ds), sql)


async def test_iotdb_connection(cfg: dict[str, Any]) -> None:
    """Lightweight connectivity probe for saved or unsaved Apache IoTDB datasources."""
    ts_cfg = cfg.get("tsdb_config") or cfg.get("tsdbConfig") or {}
    model = str(ts_cfg.get("iotdbModel") or "tree").lower()
    probe_sql = "SHOW TABLES" if model == "table" else "SHOW DATABASES"
    try:
        await execute_iotdb_rest_sql_cfg(cfg, probe_sql)
        return
    except AppError as err:
        if err.code in ("IOTDB_AUTH_FAILED", "IOTDB_HOST_NOT_ALLOWED", "IOTDB_URL_FORBIDDEN", "IOTDB_URL_INVALID", "IOTDB_HOST_UNRESOLVABLE"):
            raise RuntimeError(err.message) from None
        # Fall back to lightweight REST /ping when REST SQL endpoint differs across IoTDB versions
        scheme = "https" if cfg.get("ssl") else "http"
        port = int(cfg.get("port") or 18080)
        host = str(cfg.get("host") or "").strip()
        pinned, pin_h, ext = await pin_iotdb_url(f"{scheme}://{host}:{port}/ping")
        async with httpx.AsyncClient(timeout=10.0, verify=tls_verify(), trust_env=False, follow_redirects=False) as client:
            resp = await client.get(pinned, headers=pin_h, extensions=ext)
            if 200 <= resp.status_code < 300:
                return
        raise RuntimeError(err.message) from None


async def list_schemas(cfg: dict[str, Any]) -> list[str]:
    await test_iotdb_connection(cfg)
    return [SCHEMA]


async def list_tables(cfg: dict[str, Any], schemas: list[str] | None = None) -> list[connector.TableInfo]:
    for s in schemas or [SCHEMA]:
        if s != SCHEMA:
            raise ValueError("Apache IoTDB schema 必须为 iotdb")
    ts_cfg = cfg.get("tsdb_config") or cfg.get("tsdbConfig") or {}
    model = str(ts_cfg.get("iotdbModel") or "tree").lower()
    out: list[connector.TableInfo] = []
    if model == "table":
        res = await execute_iotdb_rest_sql_cfg(cfg, "SHOW TABLES")
        for row in res.get("rows") or []:
            name = str(next((v for v in row.values() if v), "")).strip()
            if name:
                out.append(connector.TableInfo(SCHEMA, name, "Apache IoTDB 时序表", -1, -1))
        return out
    scope = str(cfg.get("database") or "root.**").strip() or "root.**"
    try:
        prefix = validate_iotdb_tree_path(scope)
    except AppError:
        prefix = "root.**"
    try:
        res = await execute_iotdb_rest_sql_cfg(cfg, f"SHOW DEVICES {prefix} LIMIT 200")
    except Exception:
        res = await execute_iotdb_rest_sql_cfg(cfg, "SHOW DATABASES")
    for row in res.get("rows") or []:
        name = str(row.get("Device") or row.get("device") or row.get("Database") or next((v for v in row.values() if v), "")).strip()
        if name:
            out.append(connector.TableInfo(SCHEMA, name, "Apache IoTDB 设备路径", -1, -1))
    return out


def _iotdb_dtype_to_kind(raw_type: str) -> str:
    t = (raw_type or "").strip().upper()
    if t in ("INT32", "INT64", "INT", "BIGINT", "LONG"):
        return "integer"
    if t in ("FLOAT", "DOUBLE", "DECIMAL"):
        return "decimal"
    if t in ("BOOLEAN", "BOOL"):
        return "boolean"
    if t == "TIMESTAMP":
        return "timestamp"
    if t == "DATE":
        return "date"
    return "string"


async def inspect_tables(cfg: dict[str, Any], schema: str, tables: list[str]) -> list[Table]:
    """Introspect selected IoTDB tables (Table Model 2.0) or device paths (Tree Model) into `Table` definitions."""
    if schema != SCHEMA:
        raise ValueError("Apache IoTDB schema 必须为 iotdb")
    ts_cfg = cfg.get("tsdb_config") or cfg.get("tsdbConfig") or {}
    model = str(ts_cfg.get("iotdbModel") or "tree").lower()
    time_col = _resolve_time_column(ts_cfg)
    inspected: list[Table] = []

    for target in tables:
        cleaned = (target or "").strip()
        use_table_model = model == "table" or (not cleaned.startswith("root.") and bool(_TABLE_IDENT_RE.fullmatch(cleaned)))
        if use_table_model:
            tbl = validate_iotdb_table_ident(cleaned)
            res = await execute_iotdb_rest_sql_cfg(cfg, f"DESC {tbl}")
            columns: list[Column] = []
            pk: list[str] = []
            seen: set[str] = set()
            for row in res.get("rows") or []:
                col_name = str(
                    row.get("ColumnName")
                    or row.get("column_name")
                    or row.get("Column")
                    or row.get("name")
                    or next((v for v in row.values() if v), "")
                ).strip()
                if not col_name or col_name in seen:
                    continue
                seen.add(col_name)
                dtype = str(row.get("DataType") or row.get("data_type") or row.get("Type") or "STRING").strip()
                category = str(row.get("Category") or row.get("category") or "").strip().upper()
                comment = str(row.get("Comment") or row.get("comment") or category or "").strip() or None
                kind = "timestamp" if category == "TIME" else _iotdb_dtype_to_kind(dtype)
                nullable = category not in ("TIME", "TAG")
                columns.append(Column(col_name, dtype, kind, nullable, comment))
                if category in ("TIME", "TAG"):
                    pk.append(col_name)
            if not columns:
                columns.append(Column(time_col, "TIMESTAMP", "timestamp", False, "IoTDB 时间戳"))
            if not pk:
                pk = [time_col if any(c.name == time_col for c in columns) else columns[0].name]
            inspected.append(Table(name=tbl, comment="Apache IoTDB 时序表", columns=columns, pk=pk))
        else:
            path = validate_iotdb_tree_path(cleaned)
            query_path = path if path.endswith(".*") or path.endswith(".**") else f"{path}.*"
            res = await execute_iotdb_rest_sql_cfg(cfg, f"SHOW TIMESERIES {query_path} LIMIT 200")
            columns = [Column("time", "TIMESTAMP", "timestamp", False, "IoTDB 时间戳")]
            seen = {"time"}
            for row in res.get("rows") or []:
                ts_full = str(
                    row.get("Timeseries")
                    or row.get("timeseries")
                    or row.get("Name")
                    or next((v for v in row.values() if v), "")
                ).strip()
                if not ts_full:
                    continue
                meas_name = ts_full[len(path) + 1 :] if ts_full.startswith(path + ".") else ts_full.rsplit(".", 1)[-1]
                if not meas_name or meas_name in seen:
                    continue
                seen.add(meas_name)
                dtype = str(row.get("DataType") or row.get("data_type") or row.get("Type") or "DOUBLE").strip()
                encoding = str(row.get("Encoding") or row.get("encoding") or "").strip()
                comment = f"IoTDB 测点（{ts_full}）" + (f"；编码 {encoding}" if encoding else "")
                columns.append(Column(meas_name, dtype, _iotdb_dtype_to_kind(dtype), True, comment))
            inspected.append(Table(name=path, comment="Apache IoTDB 设备路径", columns=columns, pk=["time"]))
    return inspected


async def introspect_iotdb_source(
    ds: Datasource,
    *,
    scope_prefix: str = "root.**",
    limit: int = 50,
    table_name: str | None = None,
) -> dict[str, Any]:
    """Introspect IoTDB metadata: tree (`SHOW DEVICES`, `SHOW DATABASES`, `SHOW TIMESERIES`) or table (`SHOW TABLES`, `DESC`)."""
    ts_cfg = getattr(ds, "tsdb_config_json", None) or {}
    model = str(ts_cfg.get("iotdbModel") or "tree").lower()
    if model == "table":
        if table_name:
            tbl = validate_iotdb_table_ident(table_name)
            return await execute_iotdb_rest_sql(ds, f"DESC {tbl}")
        primary = await execute_iotdb_rest_sql(ds, "SHOW TABLES")
        result = dict(primary)
        table_schemas: dict[str, list[dict[str, Any]]] = {}
        for row in (primary.get("rows") or [])[:10]:
            candidate = str(row.get("TableName") or row.get("table") or row.get("tables") or next((v for v in row.values() if v), "")).strip()
            if candidate and _TABLE_IDENT_RE.fullmatch(candidate):
                try:
                    desc_res = await execute_iotdb_rest_sql(ds, f"DESC {candidate}")
                    table_schemas[candidate] = list(desc_res.get("rows") or [])
                except Exception:
                    continue
        result["model"] = "table"
        result["tableSchemas"] = table_schemas
        return result

    prefix = validate_iotdb_tree_path(scope_prefix)
    primary = await execute_iotdb_rest_sql(ds, f"SHOW DEVICES {prefix} LIMIT {limit}")
    result = dict(primary)
    databases: list[dict[str, Any]] = []
    timeseries: list[dict[str, Any]] = []
    try:
        db_res = await execute_iotdb_rest_sql(ds, "SHOW DATABASES")
        databases = list(db_res.get("rows") or [])
    except Exception:
        pass
    try:
        ts_res = await execute_iotdb_rest_sql(ds, f"SHOW TIMESERIES {prefix} LIMIT {limit}")
        timeseries = list(ts_res.get("rows") or [])
    except Exception:
        pass
    result["model"] = "tree"
    result["databases"] = databases
    result["timeseries"] = timeseries
    return result


def normalize_iotdb_response(
    raw: Any,
    sql: str,
    *,
    time_column: str = "time",
    max_points: int = MAX_RAW_POINTS,
) -> dict[str, Any]:
    """Normalize IoTDB REST v2 (`expressions`/`timestamps`/`values`) and 2.0 Table REST (`column_names`/`dataset`) into tidy rows + series."""
    if not isinstance(raw, dict):
        return {"columns": [], "rows": [], "series": {}, "pointCount": 0, "sql": sql}

    row_cap = max(1, min(int(max_points), MAX_RAW_POINTS))
    time_names = {"time", "bucket", "timestamp", (time_column or "time").strip().lower()}

    expressions = list(raw.get("expressions") or raw.get("column_names") or raw.get("columns") or [])
    col_names = [str(col) for col in expressions]
    timestamps = list(raw.get("timestamps") or [])
    dataset = raw.get("dataset")
    values = list(raw.get("values") or [])
    rows: list[dict[str, Any]] = []
    series: dict[str, list[dict[str, Any]]] = {col: [] for col in col_names}

    def _populate_row_wise(row_list: list[Any]) -> None:
        time_col_idx = next(
            (i for i, c in enumerate(col_names) if c.lower() in time_names),
            None,
        )
        for r in row_list[:row_cap]:
            if isinstance(r, dict):
                row = dict(r)
                if not col_names:
                    for k in row:
                        if str(k) not in series:
                            col_names.append(str(k))
                            series[str(k)] = []
                rows.append(row)
                continue
            if not isinstance(r, (list, tuple)):
                continue
            row = {col_names[i] if i < len(col_names) else f"c{i}": val for i, val in enumerate(r)}
            ts_val = r[time_col_idx] if (time_col_idx is not None and time_col_idx < len(r)) else None
            if ts_val is not None:
                for i, val in enumerate(r):
                    if i == time_col_idx or val is None or i >= len(col_names):
                        continue
                    series[col_names[i]].append({"ts": ts_val, "value": val})
            rows.append(row)

    if isinstance(dataset, list):
        # IoTDB 2.0 Table Model REST API (`/rest/table/v1/query`): `column_names` + row-wise `dataset`
        _populate_row_wise(dataset)
    elif values:
        all_lists = all(isinstance(v, list) for v in values)
        if timestamps and all_lists and col_names and len(values) == len(col_names):
            # Columnar REST v2 format with explicit timestamps: values[col_idx][row_idx]
            for r_idx, ts in enumerate(timestamps[:row_cap]):
                row = {"timestamp": ts}
                for c_idx, col in enumerate(col_names):
                    val = values[c_idx][r_idx] if r_idx < len(values[c_idx]) else None
                    row[col] = val
                    if val is not None:
                        series[col].append({"ts": ts, "value": val})
                rows.append(row)
        elif all_lists and col_names and len(values) == len(col_names) and (
            "expressions" in raw
            or "timestamps" in raw
            or (values and len(values[0]) != len(col_names))
        ):
            # Columnar REST v2 format without timestamps (SHOW DATABASES / SHOW DEVICES / SHOW TIMESERIES / SELECT AVG / SELECT LAST)
            row_count = min(max((len(col_vals) for col_vals in values), default=0), row_cap)
            time_col_idx = next(
                (i for i, c in enumerate(col_names) if c.lower() in time_names),
                None,
            )
            for r_idx in range(row_count):
                row = {}
                for c_idx, col in enumerate(col_names):
                    col_vals = values[c_idx]
                    row[col] = col_vals[r_idx] if r_idx < len(col_vals) else None
                if time_col_idx is not None:
                    ts_val = row.get(col_names[time_col_idx])
                    if ts_val is not None:
                        for c_idx, col in enumerate(col_names):
                            if c_idx != time_col_idx and row[col] is not None:
                                series[col].append({"ts": ts_val, "value": row[col]})
                rows.append(row)
        elif isinstance(values[0], (list, tuple, dict)):
            # Row-wise values format
            _populate_row_wise(values)
        else:
            # Flat scalar list representing a single row
            row = {col_names[i] if i < len(col_names) else f"c{i}": val for i, val in enumerate(values)}
            rows.append(row)

    return {
        "columns": col_names,
        "rows": rows,
        "series": series,
        "pointCount": len(rows),
        "sql": sql,
    }


async def query_iotdb_timeseries(
    session: AsyncSession | None,
    datasource_code: str,
    *,
    path_or_table: str,
    measurements: list[str] | None = None,
    mode: str = "downsample",
    agg: str = "AVG",
    start_time: str | None = None,
    end_time: str | None = None,
    interval: str | None = None,
    tag_filters: dict[str, Any] | None = None,
    limit: int = 500,
    ds_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ds: Datasource | None = None
    if ds_cfg is not None:
        ts_cfg = ds_cfg.get("tsdb_config") or ds_cfg.get("tsdbConfig") or {}
    else:
        assert session is not None
        oid = require_ontology_id(session)
        ds = await session.scalar(select(Datasource).where(Datasource.ontology_id == oid, Datasource.code == datasource_code))
        if ds is None:
            raise NotFound(f"IoTDB 数据源不存在：{datasource_code}")
        ts_cfg = getattr(ds, "tsdb_config_json", None) or {}
    model = str(ts_cfg.get("iotdbModel") or "tree").lower()
    time_col = _resolve_time_column(ts_cfg)
    max_points = _resolve_max_points(ts_cfg)
    has_start = bool(start_time and str(start_time).strip())
    has_end = bool(end_time and str(end_time).strip())
    if mode == "latest" and not has_start:
        start_ms: int | None = None
        end_ms: int | None = _parse_iso_ms(end_time, default_delta=timedelta(0)) if has_end else None
        explicit_window = has_end
    else:
        end_ms = _parse_iso_ms(end_time, default_delta=timedelta(0))
        start_ms = _parse_iso_ms(start_time, default_delta=timedelta(hours=-24))
        if start_ms > end_ms:
            raise AppError("开始时间不能晚于结束时间", code="IOTDB_TIME_RANGE_INVALID", status_code=422)
        explicit_window = True
    sql = build_iotdb_sql(
        model=model,
        path_or_table=path_or_table,
        measurements=measurements or [],
        mode=mode,
        agg=agg,
        start_ms=start_ms,
        end_ms=end_ms,
        interval=interval,
        tag_filters=tag_filters or {},
        limit=min(limit, max_points),
        time_column=time_col,
        max_points=max_points,
        explicit_window=explicit_window,
    )
    if ds_cfg is not None:
        return await execute_iotdb_rest_sql_cfg(ds_cfg, sql)
    assert ds is not None
    return await execute_iotdb_rest_sql(ds, sql)


async def _resolve_preview_viewer(
    session: AsyncSession, user: CurrentUser, ctx: ViewContext
) -> CurrentUser:
    if not ctx.preview_as:
        return user
    check_func(user, "roles", "manage")
    return await resolve_user(session, ctx.preview_as)


def _check_timeseries_read_access(user: CurrentUser) -> None:
    """Allow operational viewers (object-detail / qa-workbench / metrics) and connections viewers on read-only queries."""
    ranks = {"none": 0, "view": 1, "manage": 2}
    for page_key in ("connections", "object-detail", "qa-workbench", "qa-pages", "object-search", "metrics"):
        actual = user.func.get(page_key, "none")
        if isinstance(actual, str) and ranks.get(actual, 0) >= 1:
            return
    raise Forbidden(
        "没有查询时序数据的查看权限",
        details={"required": ["connections:view", "object-detail:view", "qa-workbench:view"]},
    )


@router.post(
    "/timeseries/query",
    summary="受控只读查询 Apache IoTDB 时序数据（最新值/聚合/降采样/明细）",
    openapi_extra=readonly_extra("history", "preview"),
)
async def api_query_timeseries(
    body: IoTDBQueryIn,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContext = Depends(get_view_context),
) -> dict[str, Any]:
    effective_ctx = ctx if isinstance(ctx, ViewContext) else ViewContext()
    viewer = await _resolve_preview_viewer(session, user, effective_ctx)
    _check_timeseries_read_access(viewer)
    return await query_iotdb_timeseries(
        session,
        body.datasource_code,
        path_or_table=body.path_or_table,
        measurements=body.measurements,
        mode=body.mode,
        agg=body.agg,
        start_time=body.start_time,
        end_time=body.end_time,
        interval=body.interval,
        tag_filters=body.tag_filters,
        limit=body.limit,
    )


@router.post(
    "/timeseries/introspect",
    summary="内省 Apache IoTDB 设备路径、测点或表结构",
    openapi_extra=readonly_extra("history", "preview"),
)
async def api_introspect_iotdb(
    body: IoTDBIntrospectIn,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContext = Depends(get_view_context),
) -> dict[str, Any]:
    effective_ctx = ctx if isinstance(ctx, ViewContext) else ViewContext()
    viewer = await _resolve_preview_viewer(session, user, effective_ctx)
    check_func(viewer, "connections", "view")
    oid = require_ontology_id(session)
    ds = await session.scalar(select(Datasource).where(Datasource.ontology_id == oid, Datasource.code == body.datasource_code))
    if ds is None:
        raise NotFound(f"IoTDB 数据源不存在：{body.datasource_code}")
    return await introspect_iotdb_source(
        ds,
        scope_prefix=body.scope_prefix,
        limit=body.limit,
        table_name=body.table_name,
    )
