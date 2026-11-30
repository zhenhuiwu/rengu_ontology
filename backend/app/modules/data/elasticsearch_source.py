"""Read-only Elasticsearch 8/9 REST transport and explicit ontology field mapping."""
from __future__ import annotations

import hashlib
import json
import re
import ssl
from datetime import UTC, datetime
from urllib.parse import quote

import httpx

from app.modules.auto_ontology.introspect import Column, Table

SCHEMA = "elasticsearch"
MAX_INDICES = 2000
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_INTEGER = {"byte", "short", "integer", "long", "unsigned_long"}
_DECIMAL = {"half_float", "float", "double", "scaled_float"}
_JSON = {"object", "nested", "flattened", "geo_point", "geo_shape", "dense_vector", "sparse_vector", "rank_features", "histogram", "aggregate_metric_double"}


class ElasticsearchError(ValueError):
    """Only fixed, credential-free messages cross the source boundary."""


class SnapshotExpiredError(ElasticsearchError):
    pass


def valid_index(name):
    return isinstance(name, str) and len(name.encode("utf-8")) <= 255 and bool(re.fullmatch(r"[a-z0-9][a-z0-9_.-]*", name))


def valid_index_pattern(pattern):
    """Validate an allowlisted multi-index glob or data stream pattern (never system `.`-prefixed, never bare `*`)."""
    return (
        isinstance(pattern, str)
        and bool(pattern)
        and len(pattern.encode("utf-8")) <= 255
        and not pattern.startswith(".")
        and ".." not in pattern
        and bool(re.fullmatch(r"[a-z0-9][a-z0-9_.*?-]*", pattern))
    )


def _glob_within_allowlist(target: str, allow_pattern: str) -> bool:
    """Verify `target` (concrete index or glob pattern) is strictly contained within `allow_pattern`."""
    from fnmatch import fnmatchcase

    allow = (allow_pattern or "").strip()
    if not allow:
        return False
    if allow == "*":
        return valid_index(target) or valid_index_pattern(target)
    # Require `target` to share the non-wildcard prefix & suffix of `allow` so a broader wildcard can never escape!
    first_wild = min((i for i, ch in enumerate(allow) if ch in "*?"), default=len(allow))
    prefix = allow[:first_wild]
    if prefix and not target.startswith(prefix):
        return False
    last_wild = max((i for i, ch in enumerate(allow) if ch in "*?"), default=-1)
    suffix = allow[last_wild + 1 :] if last_wild >= 0 else ""
    if suffix and not target.endswith(suffix):
        return False
    return fnmatchcase(target, allow)


def resolve_dynamic_template_target(cfg, template_spec, index=None) -> str:
    """Validate and resolve a `dynamic_template` ES index glob or data stream prefix against allowlists."""
    spec = template_spec if isinstance(template_spec, dict) else {}
    raw_target = (
        index
        or spec.get("indexPattern")
        or spec.get("pattern")
        or (f"{spec['dataStreamPrefix']}*" if isinstance(spec.get("dataStreamPrefix"), str) and spec["dataStreamPrefix"].strip() and "*" not in spec["dataStreamPrefix"] else spec.get("dataStreamPrefix"))
        or (f"{spec['indexPrefix']}*" if isinstance(spec.get("indexPrefix"), str) and spec["indexPrefix"].strip() and "*" not in spec["indexPrefix"] else spec.get("indexPrefix"))
    )
    target = str(raw_target or "").strip()
    if not valid_index_pattern(target):
        raise ElasticsearchError("Elasticsearch 动态模板索引模式无效或指向系统索引")

    ds_scope = _pattern(cfg)
    if not _glob_within_allowlist(target, ds_scope):
        raise ElasticsearchError("动态模板索引模式超出数据源授权范围")

    allowlist = []
    if isinstance(spec.get("allowedPattern"), str) and spec["allowedPattern"].strip():
        allowlist.append(spec["allowedPattern"].strip())
    if isinstance(spec.get("allowedPatterns"), list):
        allowlist.extend(str(p).strip() for p in spec["allowedPatterns"] if isinstance(p, str) and p.strip())
    if allowlist and not any(_glob_within_allowlist(target, pat) for pat in allowlist):
        raise ElasticsearchError("动态模板索引模式不在声明的白名单范围内")
    return target


def field_name(path: str) -> str:
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", path) and not path.startswith("__es_"):
        return path
    slug = re.sub(r"[^A-Za-z0-9_]", "_", path)[:35]
    return f"__es_{slug}_{hashlib.sha256(path.encode()).hexdigest()[:12]}"


def _pattern(cfg):
    value = str(cfg.get("database") or "*").strip()
    if not re.fullmatch(r"[a-z0-9_*?][a-z0-9_.*?-]*", value) or len(value) > 255:
        raise ElasticsearchError("Elasticsearch 索引范围无效，仅支持单个索引名或通配模式")
    return value


def _index_path(index):
    if not valid_index(index):
        raise ElasticsearchError("Elasticsearch 索引名称无效或属于系统索引")
    return quote(index, safe="")


def _scope(cfg, index):
    from fnmatch import fnmatchcase
    _index_path(index)
    if not fnmatchcase(index, _pattern(cfg)):
        raise ElasticsearchError("所选索引不在数据源授权范围内")


def _schema(schema):
    if schema != SCHEMA:
        raise ElasticsearchError("Elasticsearch schema 必须为 elasticsearch")


async def _request(cfg, method, path, *, body=None, params=None, ndjson: str | None = None):
    from app.modules.data import connector
    if not connector.permitted("Elasticsearch", cfg):
        raise ElasticsearchError("未授权连接此 Elasticsearch 数据源")
    pinned = connector._approved_ip(cfg)
    if not pinned:
        raise ElasticsearchError("未授权连接此 Elasticsearch 数据源")
    original = str(cfg.get("host") or "").strip().rstrip(".")
    port = int(cfg.get("port") or 9200)
    host = f"[{pinned}]" if ":" in pinned else pinned
    authority = f"[{original}]" if ":" in original else original
    headers = {"Host": f"{authority}:{port}", "Accept": "application/json"}
    if ndjson is not None:
        headers["Content-Type"] = "application/x-ndjson"
    extensions = {}
    if cfg.get("ssl"):
        extensions["sni_hostname"] = original
    auth = httpx.BasicAuth(str(cfg.get("user") or ""), str(cfg.get("password") or "")) if cfg.get("user") or cfg.get("password") else None
    try:
        async with httpx.AsyncClient(timeout=connector.CONNECT_TIMEOUT_S, verify=ssl.create_default_context(),
                                     trust_env=False, follow_redirects=False, auth=auth) as client:
            req_kwargs = {"content": ndjson.encode("utf-8")} if ndjson is not None else {"json": body}
            async with client.stream(method, f"{'https' if cfg.get('ssl') else 'http'}://{host}:{port}{path}",
                                     headers=headers, extensions=extensions, params=params, **req_kwargs) as response:
                if response.status_code in (401, 403):
                    raise ElasticsearchError("Elasticsearch 认证失败或只读权限不足")
                if response.status_code == 404:
                    if body and isinstance(body, dict) and body.get("pit"):
                        raise SnapshotExpiredError("Elasticsearch 快照已失效，请重新开始读取")
                    raise ElasticsearchError("Elasticsearch 索引或接口不存在，请刷新目录")
                if not 200 <= response.status_code < 300:
                    raise ElasticsearchError(f"Elasticsearch 只读请求失败（HTTP {response.status_code}）")
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > MAX_RESPONSE_BYTES:
                        raise ElasticsearchError("Elasticsearch 响应超过 16 MiB，请缩小查询范围或批次")
        data = json.loads(content)
        if not isinstance(data, dict):
            raise ElasticsearchError("Elasticsearch 返回的数据格式无效")
        return data
    except ElasticsearchError:
        raise
    except (httpx.HTTPError, OSError, ValueError, TypeError):
        raise ElasticsearchError("Elasticsearch 连接、TLS 校验或响应解析失败，请检查连接配置") from None


def _complete(data):
    shards = data.get("_shards") or {}
    if data.get("timed_out") or data.get("terminated_early") or shards.get("failed", 0):
        raise ElasticsearchError("Elasticsearch 查询超时或分片不完整，结果未发布")
    if shards and shards.get("successful", 0) < shards.get("total", 0):
        raise ElasticsearchError("Elasticsearch 分片结果不完整，结果未发布")


async def test(cfg):
    data = await _request(cfg, "GET", "/")
    version = str((data.get("version") or {}).get("number") or "")
    if version.split(".")[0] not in {"8", "9"}:
        raise ElasticsearchError("仅支持 Elasticsearch 8.x / 9.x 官方 REST API")


async def list_schemas(cfg):
    await test(cfg)
    return [SCHEMA]


async def _mappings(cfg, index=None, *, binding_mode: str = "static", template_spec=None):
    if binding_mode == "dynamic_template":
        pattern = resolve_dynamic_template_target(cfg, template_spec, index=index)
        target = quote(pattern, safe="*")
        result = await _request(cfg, "GET", f"/{target}/_mapping", params={"expand_wildcards": "open", "allow_no_indices": "true"})
        ds_scope = _pattern(cfg)
        result = {
            name: value
            for name, value in result.items()
            if valid_index(name) and _glob_within_allowlist(name, ds_scope)
        }
        if len(result) > MAX_INDICES:
            raise ElasticsearchError("Elasticsearch 动态模板匹配索引数量超过上限，请缩小索引范围")
        return result
    if index is not None:
        _scope(cfg, index)
    target = _index_path(index) if index is not None else quote(_pattern(cfg), safe="*")
    result = await _request(cfg, "GET", f"/{target}/_mapping", params={"expand_wildcards": "open", "allow_no_indices": "true"})
    result = {name: value for name, value in result.items() if valid_index(name)}
    if index is not None and set(result) != {index}:
        raise ElasticsearchError("只允许具体单个索引，不支持多索引别名或数据流作为对象来源")
    if len(result) > MAX_INDICES:
        raise ElasticsearchError("Elasticsearch 索引数量超过上限，请缩小索引范围")
    return result


def _specs(mapping):
    if (mapping.get("_source") or {}).get("enabled") is False:
        raise ElasticsearchError("索引关闭了 _source，无法安全读取对象字段")
    out = {"_id": {"path": "_id", "type": "keyword", "kind": "string", "json": False, "exact": "_id"}}
    for path, definition in sorted((mapping.get("properties") or {}).items()):
        name = field_name(path)
        if name in out:
            raise ElasticsearchError("Elasticsearch 字段编码冲突，请调整源字段名称")
        es_type = definition.get("type") or ("object" if "properties" in definition else "unknown")
        kind = ("integer" if es_type in _INTEGER else "decimal" if es_type in _DECIMAL else
                "boolean" if es_type == "boolean" else "timestamp" if es_type in {"date", "date_nanos"} else "string")
        structured = es_type in _JSON or es_type.endswith("_range") or "properties" in definition
        exact = None if structured or es_type in {"text", "match_only_text", "alias", "unknown"} else path
        exact_definition = definition
        if es_type in {"text", "match_only_text"}:
            keyword = next((key for key, value in sorted((definition.get("fields") or {}).items())
                            if value.get("type") in {"keyword", "constant_keyword", "wildcard"} and value.get("index", True)), None)
            exact = f"{path}.{keyword}" if keyword else None
            exact_definition = definition["fields"][keyword] if keyword else definition
        unsafe = []
        for candidate in (definition, exact_definition):
            for option in ("normalizer", "ignore_above", "null_value", "script"):
                if option in candidate:
                    unsafe.append(option)
            if candidate.get("ignore_malformed") is True:
                unsafe.append("ignore_malformed")
            if candidate.get("type") == "constant_keyword":
                unsafe.append("constant_keyword")
            if candidate.get("type") == "scaled_float":
                unsafe.append("scaled_float")
        if definition.get("index") is False:
            exact = None
        reason = None
        if unsafe:
            exact = None
            reason = "索引映射可能改变或省略原值（" + "、".join(sorted(set(unsafe))) + "），仅允许原值投影"
        out[name] = {"path": path, "type": es_type, "kind": kind, "json": structured, "exact": exact,
                     "exactUnavailableReason": reason}
    return out


async def field_specs(cfg, index, *, binding_mode: str = "static", template_spec=None):
    if binding_mode == "dynamic_template":
        mappings = await _mappings(cfg, index, binding_mode="dynamic_template", template_spec=template_spec)
        merged = {"_id": {"path": "_id", "type": "keyword", "kind": "string", "json": False, "exact": "_id"}}
        for _idx_name, entry in sorted(mappings.items()):
            specs = _specs(entry.get("mappings") or {})
            for fname, fspec in specs.items():
                if fname not in merged:
                    merged[fname] = fspec
                elif merged[fname]["kind"] != fspec["kind"]:
                    # Mark conflicting exact pushdown unavailable across heterogeneous rollover indices
                    merged[fname] = {**merged[fname], "exact": None, "exactUnavailableReason": "多索引字段类型存在差异，仅允许原值投影"}
        return merged
    return _specs((await _mappings(cfg, index))[index].get("mappings") or {})


def _table(index, specs):
    columns = []
    for name, spec in specs.items():
        note = "文档编号；Elasticsearch _id" if name == "_id" else f"{spec['path']}；Elasticsearch 原字段"
        if spec["json"]:
            note += "；对象、嵌套或复合值保留为完整 JSON 文本，不展开"
        elif spec["kind"] == "string" and name != "_id":
            note += "；多值数组保留为完整 JSON 文本"
        elif name != "_id":
            note += "；仅支持标量，多值数组须单独配置 JSON 字段后读取"
        columns.append(Column(name, spec["type"], spec["kind"], name != "_id", note))
    return Table(index, None, columns, ["_id"])


async def list_tables(cfg, schemas=None):
    from app.modules.data.connector import TableInfo
    for schema in schemas or [SCHEMA]:
        _schema(schema)
    return [TableInfo(SCHEMA, index, "Elasticsearch 索引（文档数未统计）", len(_specs(value.get("mappings") or {})), -1)
            for index, value in sorted((await _mappings(cfg)).items())]


async def inspect_tables(cfg, schema, tables):
    _schema(schema)
    return [_table(index, await field_specs(cfg, index)) for index in tables]


async def search(cfg, index, body, params=None, *, binding_mode: str = "static", template_spec=None):
    if not isinstance(body, dict):
        raise ElasticsearchError("Elasticsearch 查询体必须为 JSON 对象")
    extra_params = {**(params or {}), "allow_partial_search_results": "false"}
    if binding_mode == "dynamic_template":
        target = resolve_dynamic_template_target(cfg, template_spec, index=index)
        path = f"/{quote(target, safe='*')}/_search"
        extra_params.setdefault("expand_wildcards", "open")
        extra_params.setdefault("ignore_unavailable", "true")
    elif index is None:
        if not isinstance(body.get("pit"), dict) or not body["pit"].get("id"):
            raise ElasticsearchError("跨索引查询需要已授权的读取快照")
        path = "/_search"
    else:
        _scope(cfg, index)
        path = f"/{_index_path(index)}/_search"
    result = await _request(cfg, "POST", path, body=body, params=extra_params)
    _complete(result)
    if not isinstance(result.get("hits"), dict) or not isinstance(result["hits"].get("hits"), list):
        raise ElasticsearchError("Elasticsearch 查询响应缺少完整文档结果")
    return result


async def msearch(cfg, searches: list[tuple[str, dict]]) -> list[dict]:
    """Batched read-only Elasticsearch `_msearch` across validated target indices/patterns."""
    if not searches:
        return []
    ds_scope = _pattern(cfg)
    lines: list[str] = []
    for target, query_body in searches:
        if not (valid_index(target) or valid_index_pattern(target)):
            raise ElasticsearchError(f"Elasticsearch 批量查询目标非法：{target}")
        if not _glob_within_allowlist(target, ds_scope):
            raise ElasticsearchError(f"所选索引 {target} 不在数据源授权范围内")
        if not isinstance(query_body, dict):
            raise ElasticsearchError("Elasticsearch 查询体必须为 JSON 对象")
        header = {"index": target, "ignore_unavailable": True, "allow_no_indices": True}
        lines.append(json.dumps(header, ensure_ascii=False, separators=(",", ":")))
        lines.append(json.dumps(query_body, ensure_ascii=False, separators=(",", ":")))
    ndjson = "\n".join(lines) + "\n"
    data = await _request(cfg, "POST", "/_msearch", ndjson=ndjson)
    responses = data.get("responses")
    if not isinstance(responses, list):
        raise ElasticsearchError("Elasticsearch 批量查询响应缺少 responses 列表")
    return responses


def project_hit(hit, specs, columns):
    source = hit.get("_source")
    if not isinstance(source, dict) and any(name != "_id" for name in columns):
        raise ElasticsearchError("Elasticsearch 文档缺少 _source，未返回不完整对象")
    row = {}
    for name in columns:
        if name not in specs:
            raise ElasticsearchError("读取字段不在索引映射内，请刷新对象定义")
        spec = specs[name]
        if spec["type"] == "alias":
            raise ElasticsearchError("Elasticsearch 字段别名没有独立 _source 值，请改用原字段映射")
        value = hit.get("_id") if name == "_id" else source.get(spec["path"])
        if isinstance(value, (list, dict)):
            if spec["kind"] != "string":
                raise ElasticsearchError("数值、布尔或日期字段出现多值数组，不能按标量读取或聚合；请配置 JSON 字段")
            value = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        elif value is not None:
            kind = spec["kind"]
            if kind == "timestamp":
                values = (hit.get("fields") or {}).get(spec["path"])
                if isinstance(values, list) and len(values) == 1:
                    value = values[0]
                elif isinstance(value, (int, float)):
                    value = datetime.fromtimestamp(value / 1000, UTC).isoformat()
            elif kind == "integer" and type(value) is not int:
                raise ElasticsearchError("Elasticsearch 整数字段原值类型不匹配，请清洗源数据或配置文本字段")
            elif kind == "decimal" and type(value) not in (int, float):
                raise ElasticsearchError("Elasticsearch 数值字段原值类型不匹配，请清洗源数据或配置文本字段")
            elif kind == "boolean" and type(value) is not bool:
                raise ElasticsearchError("Elasticsearch 布尔字段原值类型不匹配，请清洗源数据或配置文本字段")
            elif kind == "string" and type(value) is not str:
                value = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        row[name] = value
    return row


def source_projection(specs, columns):
    if not set(columns) <= specs.keys():
        raise ElasticsearchError("读取字段不在索引映射内")
    return [specs[name]["path"] for name in columns if name != "_id"]


def date_projection(specs, columns):
    return [{"field": specs[name]["path"], "format": "strict_date_optional_time_nanos"}
            for name in columns if name in specs and specs[name]["kind"] == "timestamp"]


async def get_documents(cfg, index, ids, columns):
    if not ids or len(ids) > 1000:
        raise ElasticsearchError("按 ID 读取需要 1 至 1000 个文档编号")
    specs = await field_specs(cfg, index)
    data = await search(cfg, index, {"size": len(ids), "query": {"ids": {"values": ids}},
                                     "_source": source_projection(specs, columns), "fields": date_projection(specs, columns)})
    return [project_hit(hit, specs, columns) for hit in data.get("hits", {}).get("hits", [])]


async def close_snapshot(cfg, cursor):
    if cursor and cursor.get("pitId"):
        await _request(cfg, "DELETE", "/_pit", body={"id": cursor["pitId"]})


async def open_snapshot(cfg, index):
    _scope(cfg, index)
    result = await _request(cfg, "POST", f"/{_index_path(index)}/_pit", params={"keep_alive": "2m", "allow_partial_search_results": "false"})
    _complete(result)
    if not isinstance(result.get("id"), str) or not result["id"]:
        raise ElasticsearchError("Elasticsearch 未返回读取快照")
    return result["id"]


async def read_batch(cfg, schema, index, columns, cursor, limit):
    _schema(schema)
    _scope(cfg, index)
    if not 1 <= limit <= 1000:
        raise ElasticsearchError("Elasticsearch 批次大小必须为 1 至 1000")
    specs = await field_specs(cfg, index)
    cursor = dict(cursor or {})
    if not cursor.get("pitId"):
        cursor["pitId"] = await open_snapshot(cfg, index)
    body = {"size": limit, "pit": {"id": cursor["pitId"], "keep_alive": "5m"},
            "sort": [{"_shard_doc": "asc"}], "track_total_hits": False,
            "_source": source_projection(specs, columns), "fields": date_projection(specs, columns)}
    if cursor.get("searchAfter") is not None:
        body["search_after"] = cursor["searchAfter"]
    data = await search(cfg, None, body)
    cursor["pitId"] = data.get("pit_id") or cursor["pitId"]
    hits = data.get("hits", {}).get("hits", [])
    rows = [project_hit(hit, specs, columns) for hit in hits]
    if hits:
        if not isinstance(hits[-1].get("sort"), list):
            raise ElasticsearchError("Elasticsearch 未返回稳定分页游标")
        cursor["searchAfter"] = hits[-1]["sort"]
    complete = len(hits) < limit
    if complete:
        await close_snapshot(cfg, cursor)
    return rows, cursor, complete


async def sample_distinct(cfg, schema, tables):
    _schema(schema)
    out = {}
    for table in tables:
        specs = await field_specs(cfg, table.name)
        columns = [c.name for c in table.columns if c.kind == "string" and c.name != "_id"][:40]
        if not columns:
            continue
        result = await search(cfg, table.name, {"size": 100, "_source": source_projection(specs, columns)})
        for hit in result.get("hits", {}).get("hits", []):
            for name, value in project_hit(hit, specs, columns).items():
                if value is not None:
                    out.setdefault(table.name, {}).setdefault(name, set()).add(str(value))
    return {table: {name: sorted(values) for name, values in fields.items()} for table, fields in out.items()}


def self_check():
    """Pure contract checks; does not access a source or platform database."""
    assert valid_index("orders-2026.11") and not valid_index(".security")
    assert not valid_index("orders,secret") and not valid_index("orders/_search")
    assert field_name("@timestamp") == field_name("@timestamp")
    assert len(field_name("x" * 200)) <= 64
    specs = _specs({"properties": {"tags": {"type": "keyword"}, "amount": {"type": "double"},
                                    "name": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
                                    "detail": {"type": "nested", "properties": {"name": {"type": "keyword"}}}}})
    assert specs["name"]["exact"] == "name.keyword" and specs["detail"]["json"]
    unsafe = _specs({"properties": {"name": {"type": "text", "fields": {
        "keyword": {"type": "keyword", "ignore_above": 256}}}, "status": {"type": "keyword", "normalizer": "lowercase"}}})
    assert unsafe["name"]["exact"] is None and unsafe["name"]["exactUnavailableReason"]
    assert unsafe["status"]["exact"] is None
    assert project_hit({"_source": {"status": "OK"}}, unsafe, ["status"])["status"] == "OK"
    row = project_hit({"_id": "1", "_source": {"tags": ["a", "b"], "detail": [{"name": "x"}], "amount": 1.5}},
                      specs, ["_id", "tags", "detail", "amount"])
    assert row == {"_id": "1", "tags": '["a","b"]', "detail": '[{"name":"x"}]', "amount": 1.5}
    for operation in (lambda: project_hit({"_source": {"amount": [1, 2]}}, specs, ["amount"]),
                      lambda: _complete({"_shards": {"total": 2, "successful": 1, "skipped": 1}}),
                      lambda: _complete({"timed_out": True})):
        try:
            operation()
        except ElasticsearchError:
            pass
        else:
            raise AssertionError("unsafe source result accepted")


if __name__ == "__main__":
    self_check()
