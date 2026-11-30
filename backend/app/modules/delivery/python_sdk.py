"""Zero-dependency, strongly typed Python OSDK generator from the current visible capability catalog."""

from __future__ import annotations

import ast
import keyword
import pprint
import re
from typing import Any

from app.modules.delivery.sdk import endpoint


def _safe_ident(prefix: str, raw: str, taken: set[str]) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", f"{prefix}_{raw}")
    if not cleaned or cleaned[0].isdigit() or keyword.iskeyword(cleaned):
        cleaned = f"T_{cleaned}"
    candidate, idx = cleaned, 2
    while candidate in taken:
        candidate = f"{cleaned}_{idx}"
        idx += 1
    taken.add(candidate)
    return candidate


def _py_union(parts: list[str]) -> str:
    unique = list(dict.fromkeys(p for p in parts if p))
    return " | ".join(unique) if unique else "Any"


def _py_literal(values: list[Any]) -> str:
    valid = [repr(v) for v in dict.fromkeys(values) if v is None or type(v) in {str, int, bool}]
    return f"Literal[{', '.join(valid)}]" if valid else "Any"


def _annotation_py_type(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and node.value is None:
        return "None"
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _py_union([_annotation_py_type(node.left), _annotation_py_type(node.right)])
    if isinstance(node, ast.Subscript):
        head = (
            node.value.id
            if isinstance(node.value, ast.Name)
            else node.value.attr
            if isinstance(node.value, ast.Attribute)
            else ""
        )
        items = list(node.slice.elts) if isinstance(node.slice, ast.Tuple) else [node.slice]
        if head.lower() in {"list", "set", "sequence"} and items:
            return f"list[{_annotation_py_type(items[0])}]"
        if head.lower() in {"dict", "mapping"} and items:
            return f"dict[str, {_annotation_py_type(items[-1])}]"
        if head in {"Union", "Optional"}:
            mapped = [_annotation_py_type(item) for item in items]
            if head == "Optional":
                mapped.append("None")
            return _py_union(mapped)
        if head == "Annotated" and items:
            return _annotation_py_type(items[0])
        if head == "Literal":
            vals = [
                item.value
                for item in items
                if isinstance(item, ast.Constant) and (item.value is None or type(item.value) in {str, int, bool})
            ]
            return _py_literal(vals)
        if head.lower() == "tuple" and items:
            if any(isinstance(item, ast.Constant) and item.value is Ellipsis for item in items):
                return f"list[{_annotation_py_type(items[0])}]"
            return f"tuple[{', '.join(_annotation_py_type(item) for item in items)}]"
    if isinstance(node, ast.Name):
        return {
            "str": "str",
            "int": "int",
            "float": "float",
            "bool": "bool",
            "None": "None",
            "Any": "Any",
            "object": "Any",
            "dict": "dict[str, Any]",
            "list": "list[Any]",
        }.get(node.id, "Any")
    return "Any"


def py_type(value: Any) -> str:
    text = str(value or "Any").strip()
    kind = text.lower()
    if kind.endswith("[]"):
        return f"list[{py_type(text[:-2])}]"
    if "[" in text or "|" in text:
        try:
            return _annotation_py_type(ast.parse(text, mode="eval").body)
        except (SyntaxError, ValueError, RecursionError):
            return "Any"
    if "列表" in kind:
        if kind.startswith(("枚举列表", "对象引用列表", "字符串列表", "文本列表")):
            return "list[str]"
        if kind.startswith("整数列表"):
            return "list[int]"
        if kind.startswith(("数字列表", "数值列表")):
            return "list[float]"
        return "list[Any]"
    if kind in {"int", "integer", "long", "bigint", "smallint", "整数"}:
        return "int"
    if kind in {"float", "double", "decimal", "number", "numeric", "金额", "百分比", "小数", "数值", "数字"}:
        return "int | float"
    if kind in {"bool", "boolean", "布尔"}:
        return "bool"
    if kind in {"json", "any", "unknown"}:
        return "Any"
    if kind in {"object", "dict", "对象"}:
        return "dict[str, Any]"
    if kind in {"array", "list", "数组"}:
        return "list[Any]"
    return "str"


def schema_py_type(schema: Any, root: Any = None, depth: int = 0) -> str:
    if schema is False or not isinstance(schema, dict) or depth > 12:
        return "Any"
    root = schema if root is None else root
    if "$ref" in schema:
        ref, resolved = schema["$ref"], root
        if not isinstance(ref, str) or not ref.startswith("#/"):
            return "Any"
        for part in ref[2:].split("/"):
            resolved = resolved.get(part.replace("~1", "/").replace("~0", "~")) if isinstance(resolved, dict) else None
        return schema_py_type(resolved, root, depth + 1)
    if "const" in schema:
        val = schema["const"]
        return _py_literal([val])
    if isinstance(schema.get("enum"), list):
        return _py_literal(schema["enum"])
    for comb in ("oneOf", "anyOf"):
        if isinstance(schema.get(comb), list):
            return _py_union([schema_py_type(c, root, depth + 1) for c in schema[comb]])
    kind = schema.get("type")
    if isinstance(kind, list):
        return _py_union([schema_py_type({**schema, "type": child}, root, depth + 1) for child in kind])
    if kind == "array":
        return f"list[{schema_py_type(schema.get('items'), root, depth + 1)}]"
    if kind == "object" or "properties" in schema:
        return "dict[str, Any]"
    return {
        "string": "str",
        "integer": "int",
        "number": "int | float",
        "boolean": "bool",
        "null": "None",
    }.get(kind, "Any")


def _typed_dict_line(type_name: str, entries: list[tuple[str, str, bool]]) -> str:
    fields = ", ".join(
        f"{key!r}: {'Required' if req else 'NotRequired'}[{kind}]"
        for key, kind, req in entries
    )
    return f"{type_name} = TypedDict({type_name!r}, {{{fields}}})"


def _fields_entries(fields: list[dict[str, Any]], *, event: bool = False) -> list[tuple[str, str, bool]]:
    entries: list[tuple[str, str, bool]] = []
    for field in fields:
        name = field.get("api") or field.get("name")
        if not name:
            continue
        if field.get("enum"):
            kind = _py_literal(field["enum"])
            if "列表" in str(field.get("type")) or str(field.get("type")).endswith("[]"):
                kind = f"list[{kind}]"
        elif event and isinstance(field.get("schema"), dict) and "type" in field["schema"]:
            kind = schema_py_type(field["schema"])
        else:
            kind = py_type(field.get("type"))
        required = field.get("required") is True
        if event and not required:
            kind = _py_union([kind, "None"])
        entries.append((name, kind, required))
    return entries


def _schema_entries(schema: dict[str, Any]) -> list[tuple[str, str, bool]] | None:
    if not isinstance(schema, dict) or (schema.get("type") != "object" and "properties" not in schema):
        return None
    props = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    return [
        (key, schema_py_type(child, schema), key in required)
        for key, child in props.items()
    ]


def generate_python(catalog: dict[str, Any]) -> str:
    objects = catalog.get("objects", [])
    interfaces = catalog.get("interfaces", [])
    actions = catalog.get("actions", [])
    functions = catalog.get("functions", [])
    metrics = catalog.get("metrics", [])
    events = [
        v for v in catalog.get("events", [])
        if (v.get("ingest") or {}).get("accepting") and endpoint(v.get("ingest"), "POST")
    ]

    action_endpoints = {
        v["id"]: {
            "version": v.get("version"),
            "object": v.get("object") or None,
            **{
                k: sel
                for k, m in (("execute", "POST"), ("run", "GET"))
                if (sel := endpoint((v.get("machine") or {}).get(k), m))
            },
        }
        for v in actions
    }
    interface_endpoints = {
        v["id"]: sel for v in interfaces if (sel := endpoint(v.get("query"), "POST"))
    }
    function_endpoints = {
        v["id"]: {
            "version": v.get("version"),
            "runtimeMode": v.get("runtimeMode", "local"),
            **{
                k: sel
                for k, m in (
                    ("invoke", "POST"),
                    ("submit", "POST"),
                    ("status", "GET"),
                    ("query", "POST"),
                    ("cancel", "POST"),
                )
                if (sel := endpoint((v.get("machine") or {}).get(k), m))
            },
        }
        for v in functions
    }
    metric_endpoints = {
        v["id"]: sel for v in metrics if (sel := endpoint(v.get("query"), "POST"))
    }
    event_endpoints = {v["id"]: endpoint(v["ingest"], "POST") for v in events}

    taken: set[str] = {
        "OntologyClient",
        "OntologyApiError",
        "UnknownActionResultError",
        "ObjectKind",
        "InterfaceKind",
        "ActionKind",
        "FunctionKind",
        "SyncFunctionKind",
        "AsyncFunctionKind",
        "MetricKind",
        "EventKind",
    }
    type_lines: list[str] = []

    for obj in objects:
        t_name = _safe_ident("ObjectRow", obj["id"], taken)
        entries = [
            (p["api"], _py_union([py_type(p.get("type")), "None"]), False)
            for p in obj.get("properties", [])
            if p.get("api")
        ]
        type_lines.append(_typed_dict_line(t_name, entries))

    for iface in interfaces:
        t_name = _safe_ident("InterfaceRow", iface["id"], taken)
        entries = [
            (p["id"], _py_union([py_type(p.get("type")), "None"]), bool(p.get("required")))
            for p in iface.get("properties", [])
            if p.get("id")
        ]
        type_lines.append(_typed_dict_line(t_name, entries))

    for action in actions:
        t_name = _safe_ident("ActionParams", action["id"], taken)
        type_lines.append(_typed_dict_line(t_name, _fields_entries(action.get("params", []))))

    for fn in functions:
        in_name = _safe_ident("FunctionInput", fn["id"], taken)
        schema_in = _schema_entries(fn["inputSchema"]) if isinstance(fn.get("inputSchema"), dict) else None
        in_entries = schema_in if schema_in is not None else _fields_entries(fn.get("inputs", []))
        type_lines.append(_typed_dict_line(in_name, in_entries))

        out_name = _safe_ident("FunctionOutput", fn["id"], taken)
        if isinstance(fn.get("outputSchema"), dict):
            schema_out = _schema_entries(fn["outputSchema"])
            if schema_out is not None:
                type_lines.append(_typed_dict_line(out_name, schema_out))
            else:
                type_lines.append(f"{out_name} = {schema_py_type(fn['outputSchema'])}")
        else:
            outputs = fn.get("outputs", [])
            out_t = py_type(outputs[0].get("type")) if len(outputs) == 1 else "Any"
            type_lines.append(f"{out_name} = {out_t}")

    for ev in events:
        t_name = _safe_ident("EventPayload", ev["id"], taken)
        type_lines.append(_typed_dict_line(t_name, _fields_entries(ev.get("payload", []), event=True)))

    sync_fns = [k for k, v in function_endpoints.items() if v.get("invoke") and v.get("version")]
    async_fns = [k for k, v in function_endpoints.items() if v.get("submit") and v.get("version")]

    header = [
        '"""Generated zero-dependency Python OSDK from the visible, current ontology.',
        "",
        "Rediscover after definition or release changes.",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "import json",
        "import time",
        "import urllib.error",
        "import urllib.parse",
        "import urllib.request",
        "from typing import Any, Callable, Literal, TypedDict",
        "",
        "try:",
        "    from typing import NotRequired, Required",
        "except ImportError:  # pragma: no cover",
        "    from typing_extensions import NotRequired, Required  # type: ignore[assignment]",
        "",
        f"ObjectKind = {_py_literal([o['id'] for o in objects]) if objects else 'str'}",
        f"InterfaceKind = {_py_literal([i['id'] for i in interfaces]) if interfaces else 'str'}",
        f"ActionKind = {_py_literal([a['id'] for a in actions]) if actions else 'str'}",
        f"FunctionKind = {_py_literal([f['id'] for f in functions]) if functions else 'str'}",
        f"SyncFunctionKind = {_py_literal(sync_fns) if sync_fns else 'str'}",
        f"AsyncFunctionKind = {_py_literal(async_fns) if async_fns else 'str'}",
        f"MetricKind = {_py_literal([m['id'] for m in metrics]) if metrics else 'str'}",
        f"EventKind = {_py_literal([e['id'] for e in events]) if events else 'str'}",
        "",
        *type_lines,
        "",
        f"ACTION_ENDPOINTS: dict[str, dict[str, Any]] = {pprint.pformat(action_endpoints, sort_dicts=True)}",
        f"INTERFACE_ENDPOINTS: dict[str, dict[str, str]] = {pprint.pformat(interface_endpoints, sort_dicts=True)}",
        f"FUNCTION_ENDPOINTS: dict[str, dict[str, Any]] = {pprint.pformat(function_endpoints, sort_dicts=True)}",
        f"METRIC_ENDPOINTS: dict[str, dict[str, str]] = {pprint.pformat(metric_endpoints, sort_dicts=True)}",
        f"EVENT_ENDPOINTS: dict[str, dict[str, str]] = {pprint.pformat(event_endpoints, sort_dicts=True)}",
        "",
        "",
        "class OntologyApiError(RuntimeError):",
        '    """Structured HTTP API error returned by the ontology platform."""',
        "",
        "    def __init__(self, status: int, message: str, *, code: str | None = None, details: Any = None) -> None:",
        "        super().__init__(message)",
        "        self.status = status",
        "        self.code = code",
        "        self.details = details",
        "",
        "",
        "class UnknownActionResultError(RuntimeError):",
        '    """Raised when an action run enters an unknown outcome state; never auto-retry."""',
        "",
        "    def __init__(self, message: str, *, run: dict[str, Any]) -> None:",
        "        super().__init__(message)",
        "        self.run = run",
        "",
        "",
        "TransportFn = Callable[[str, str, dict[str, str], bytes | None], tuple[int, Any]]",
        "",
        "",
        "class OntologyClient:",
        '    """Dependency-free synchronous HTTP client for external Python services and algorithms."""',
        "",
        "    def __init__(",
        "        self,",
        "        base_url: str,",
        "        ontology_id: int,",
        "        api_key: str,",
        "        *,",
        "        purpose: str | None = None,",
        "        timeout_s: float = 30.0,",
        "        transport: TransportFn | None = None,",
        "    ) -> None:",
        "        if type(ontology_id) is not int or ontology_id <= 0:",
        "            raise ValueError('ontology_id must be a positive integer')",
        "        if not isinstance(api_key, str) or not api_key.strip():",
        "            raise ValueError('Bearer api_key is required')",
        "        self.base_url = base_url.rstrip('/')",
        "        self.ontology_id = ontology_id",
        "        self._api_key = api_key.strip()",
        "        self.purpose = purpose",
        "        self.timeout_s = timeout_s",
        "        self._transport = transport",
        "",
        "    def __repr__(self) -> str:",
        "        return f'OntologyClient(base_url={self.base_url!r}, ontology_id={self.ontology_id!r}, api_key=***)'",
        "",
        "    def _request(",
        "        self,",
        "        path: str,",
        "        body: Any = None,",
        "        *,",
        "        method: str | None = None,",
        "        idempotency_key: str | None = None,",
        "    ) -> Any:",
        "        if not path.startswith('/') or path.startswith('//'):",
        "            raise ValueError('Invalid capability path')",
        "        actual_method = method or ('GET' if body is None else 'POST')",
        "        headers: dict[str, str] = {",
        "            'X-Ontology-Id': str(self.ontology_id),",
        "            'Authorization': f'Bearer {self._api_key}',",
        "            'Accept': 'application/json',",
        "        }",
        "        raw_body: bytes | None = None",
        "        if body is not None:",
        "            headers['Content-Type'] = 'application/json'",
        "            raw_body = json.dumps(body, ensure_ascii=False, allow_nan=False).encode('utf-8')",
        "        if idempotency_key:",
        "            headers['Idempotency-Key'] = idempotency_key",
        "        if self.purpose:",
        "            headers['X-Data-Purpose'] = self.purpose",
        "        url = f'{self.base_url}{path}'",
        "        if self._transport is not None:",
        "            status, payload = self._transport(actual_method, path, headers, raw_body)",
        "        else:",
        "            req = urllib.request.Request(url, data=raw_body, headers=headers, method=actual_method)",
        "            try:",
        "                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:",
        "                    status = resp.status",
        "                    text = resp.read().decode('utf-8')",
        "                    payload = json.loads(text) if text else {}",
        "            except urllib.error.HTTPError as exc:",
        "                status = exc.code",
        "                text = exc.read().decode('utf-8', errors='replace')",
        "                try:",
        "                    payload = json.loads(text) if text else {}",
        "                except ValueError:",
        "                    payload = {'message': text}",
        "        if status >= 400:",
        "            err = payload.get('error') if isinstance(payload, dict) and isinstance(payload.get('error'), dict) else payload",
        "            msg = err.get('message') if isinstance(err, dict) else None",
        "            code = err.get('code') if isinstance(err, dict) else None",
        "            details = err.get('details') if isinstance(err, dict) else None",
        "            raise OntologyApiError(status, msg or f'HTTP {status}', code=code, details=details)",
        "        return payload",
        "",
        "    @staticmethod",
        "    def _operation(op: dict[str, Any] | None) -> dict[str, Any]:",
        "        if not op or not isinstance(op.get('path'), str):",
        "            raise ValueError('Operation is not advertised by this capability catalog')",
        "        return op",
        "",
        "    def capabilities(self) -> dict[str, Any]:",
        "        return self._request('/api/ontology/v1/meta/capabilities')",
        "",
        "    def query(",
        "        self,",
        "        object_type: str,",
        "        *,",
        "        kw: str = '',",
        "        filters: dict[str, Any] | None = None,",
        "        sort: str | None = None,",
        "        page: int = 1,",
        "        size: int = 20,",
        "        as_of: str | None = None,",
        "    ) -> dict[str, Any]:",
        "        body: dict[str, Any] = {",
        "            'objectType': object_type,",
        "            'kw': kw,",
        "            'filters': filters or {},",
        "            'page': page,",
        "            'size': size,",
        "            'withFacets': False,",
        "        }",
        "        if sort is not None:",
        "            body['sort'] = sort",
        "        if as_of is not None:",
        "            body['asOf'] = as_of",
        "        return self._request('/api/ontology/v1/machine/objects:query', body)",
        "",
        "    def search_interface(",
        "        self,",
        "        interface_id: str,",
        "        *,",
        "        page: int = 1,",
        "        size: int = 20,",
        "        filters: list[dict[str, Any]] | None = None,",
        "        where: dict[str, Any] | None = None,",
        "        sort: list[dict[str, Any]] | None = None,",
        "        group_by: list[str] | None = None,",
        "        aggregates: list[dict[str, Any]] | None = None,",
        "    ) -> dict[str, Any]:",
        "        op = self._operation(INTERFACE_ENDPOINTS.get(interface_id))",
        "        body: dict[str, Any] = {'page': page, 'size': size}",
        "        if filters is not None:",
        "            body['filters'] = filters",
        "        if where is not None:",
        "            body['where'] = where",
        "        if sort is not None:",
        "            body['sort'] = sort",
        "        if group_by is not None:",
        "            body['groupBy'] = group_by",
        "        if aggregates is not None:",
        "            body['aggregates'] = aggregates",
        "        return self._request(op['path'], body)",
        "",
        "    def collection(",
        "        self,",
        "        collection_id: str,",
        "        *,",
        "        kw: str = '',",
        "        filters: dict[str, Any] | None = None,",
        "        sort: str | None = None,",
        "        page: int = 1,",
        "        size: int = 20,",
        "    ) -> dict[str, Any]:",
        "        encoded = urllib.parse.quote(collection_id, safe='')",
        "        body: dict[str, Any] = {'kw': kw, 'filters': filters or {}, 'page': page, 'size': size}",
        "        if sort is not None:",
        "            body['sort'] = sort",
        "        return self._request(f'/api/ontology/v1/collections/{encoded}/query', body)",
        "",
        "    def invoke(",
        "        self,",
        "        function_id: str,",
        "        input_data: dict[str, Any],",
        "        *,",
        "        version: str | None = None,",
        "    ) -> dict[str, Any]:",
        "        defn = FUNCTION_ENDPOINTS.get(function_id) or {}",
        "        op = self._operation(defn.get('invoke'))",
        "        pinned = version or defn.get('version')",
        "        body: dict[str, Any] = {'input': input_data}",
        "        if pinned:",
        "            body['version'] = pinned",
        "        return self._request(op['path'], body)",
        "",
        "    def submit(",
        "        self,",
        "        function_id: str,",
        "        input_data: dict[str, Any],",
        "        *,",
        "        idempotency_key: str,",
        "        version: str | None = None,",
        "    ) -> dict[str, Any]:",
        "        if not isinstance(idempotency_key, str) or not idempotency_key.strip():",
        "            raise ValueError('Idempotency-Key is required')",
        "        defn = FUNCTION_ENDPOINTS.get(function_id) or {}",
        "        op = self._operation(defn.get('submit'))",
        "        pinned = version or defn.get('version')",
        "        body: dict[str, Any] = {'input': input_data, 'kind': 'api'}",
        "        if pinned:",
        "            body['version'] = pinned",
        "        return self._request(op['path'], body, idempotency_key=idempotency_key.strip())",
        "",
        "    def _control_job(self, function_id: str, job_id: str, kind: str) -> dict[str, Any]:",
        "        defn = FUNCTION_ENDPOINTS.get(function_id) or {}",
        "        op = self._operation(defn.get(kind))",
        "        encoded = urllib.parse.quote(job_id, safe='')",
        "        path = op['path'].replace('{jobId}', encoded)",
        "        result = self._request(path, {} if op.get('method') == 'POST' else None, method=op.get('method'))",
        "        if isinstance(result, dict) and result.get('functionId') != function_id:",
        "            raise ValueError('Job does not belong to the selected function')",
        "        return result",
        "",
        "    def job(self, function_id: str, job_id: str) -> dict[str, Any]:",
        "        return self._control_job(function_id, job_id, 'status')",
        "",
        "    def query_job(self, function_id: str, job_id: str) -> dict[str, Any]:",
        "        return self._control_job(function_id, job_id, 'query')",
        "",
        "    def cancel_job(self, function_id: str, job_id: str) -> dict[str, Any]:",
        "        return self._control_job(function_id, job_id, 'cancel')",
        "",
        "    def execute(",
        "        self,",
        "        action: str,",
        "        *,",
        "        obj_id: str,",
        "        params: dict[str, Any] | None = None,",
        "        idempotency_key: str,",
        "        obj_kind: str | None = None,",
        "        expected_type_version: str | None = None,",
        "    ) -> dict[str, Any]:",
        "        if not isinstance(idempotency_key, str) or not idempotency_key.strip():",
        "            raise ValueError('Idempotency-Key is required')",
        "        defn = ACTION_ENDPOINTS.get(action) or {}",
        "        op = self._operation(defn.get('execute'))",
        "        actual_kind = obj_kind if obj_kind is not None else defn.get('object')",
        "        actual_ver = expected_type_version if expected_type_version is not None else defn.get('version')",
        "        body: dict[str, Any] = {'objId': obj_id, 'params': params or {}}",
        "        if actual_kind:",
        "            body['objKind'] = actual_kind",
        "        if actual_ver:",
        "            body['expectedTypeVersion'] = actual_ver",
        "        return self._request(op['path'], body, idempotency_key=idempotency_key.strip())",
        "",
        "    def run(self, run_id: str, *, action: str | None = None) -> dict[str, Any]:",
        "        if action:",
        "            op = self._operation((ACTION_ENDPOINTS.get(action) or {}).get('run'))",
        "        else:",
        "            ops = [v['run'] for v in ACTION_ENDPOINTS.values() if isinstance(v.get('run'), dict)]",
        "            paths = {o['path'] for o in ops}",
        "            op = self._operation(ops[0] if len(paths) == 1 else None)",
        "        encoded = urllib.parse.quote(run_id, safe='')",
        "        return self._request(op['path'].replace('{runId}', encoded), method='GET')",
        "",
        "    def wait(",
        "        self,",
        "        run_id: str,",
        "        *,",
        "        timeout_s: float = 60.0,",
        "        poll_interval_s: float = 0.75,",
        "        action: str | None = None,",
        "    ) -> dict[str, Any]:",
        "        deadline = time.monotonic() + timeout_s",
        "        while time.monotonic() < deadline:",
        "            result = self.run(run_id, action=action)",
        "            state = str(result.get('status', '')).lower()",
        "            if 'unknown' in state or '未知' in state:",
        "                raise UnknownActionResultError(",
        "                    'Unknown result requires manual reconciliation; do not replay with a new key',",
        "                    run=result,",
        "                )",
        "            if state in {'succeeded', 'failed', 'reconciled', 'withdrawn', '成功', '失败', '已对账', '已撤回'}:",
        "                return result",
        "            time.sleep(poll_interval_s)",
        "        raise TimeoutError(f'Run polling timed out for {run_id}; inspect the original runId')",
        "",
        "    def metric(",
        "        self,",
        "        metric_id: str,",
        "        *,",
        "        snapshot: bool | None = None,",
        "        days: int | None = None,",
        "        period: str | None = None,",
        "        at: str | None = None,",
        "        group_by: list[str] | None = None,",
        "        filters: dict[str, Any] | None = None,",
        "        metric_version: str | None = None,",
        "        release_version: str | None = None,",
        "        page: int = 1,",
        "        size: int = 50,",
        "    ) -> dict[str, Any]:",
        "        op = self._operation(METRIC_ENDPOINTS.get(metric_id))",
        "        if snapshot is None:",
        "            has_window = days is not None or at is not None or (period is not None and period != 'none')",
        "            actual_snapshot = not has_window",
        "        else:",
        "            actual_snapshot = snapshot",
        "        body: dict[str, Any] = {'snapshot': actual_snapshot, 'page': page, 'size': size}",
        "        if days is not None:",
        "            body['days'] = days",
        "        if period is not None:",
        "            body['period'] = period",
        "        elif not actual_snapshot and days is not None:",
        "            body['period'] = 'day'",
        "        if at is not None:",
        "            body['at'] = at",
        "        if group_by is not None:",
        "            body['groupBy'] = group_by",
        "        if filters is not None:",
        "            body['filters'] = filters",
        "        if metric_version is not None:",
        "            body['metricVersion'] = metric_version",
        "        if release_version is not None:",
        "            body['releaseVersion'] = release_version",
        "        return self._request(op['path'], body)",
        "",
        "    def ingest(",
        "        self,",
        "        event_type: str,",
        "        *,",
        "        event_id: str,",
        "        occurred_at: str,",
        "        source: str,",
        "        object_type: str,",
        "        object_id: str,",
        "        payload: dict[str, Any],",
        "        dedup_key: str | None = None,",
        "        trace_id: str | None = None,",
        "    ) -> dict[str, Any]:",
        "        if not isinstance(event_id, str) or not event_id.strip():",
        "            raise ValueError('eventId is required for idempotent ingress')",
        "        op = self._operation(EVENT_ENDPOINTS.get(event_type))",
        "        body: dict[str, Any] = {",
        "            'eventId': event_id.strip(),",
        "            'eventType': event_type,",
        "            'occurredAt': occurred_at,",
        "            'source': source,",
        "            'objectType': object_type,",
        "            'objectId': object_id,",
        "            'payload': payload,",
        "        }",
        "        if dedup_key is not None:",
        "            body['dedupKey'] = dedup_key",
        "        if trace_id is not None:",
        "            body['traceId'] = trace_id",
        "        return self._request(op['path'], body)",
    ]
    return "\n".join(header) + "\n"
