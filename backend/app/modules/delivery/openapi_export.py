"""Dynamic per-ontology OpenAPI 3.1.0 specification derived from the visible capability catalog."""

from __future__ import annotations

import re
from typing import Any

from app.modules.delivery.sdk import endpoint
from app.modules.machine.tools import py_schema, type_schema


def _schema_name(prefix: str, raw: str, taken: set[str]) -> str:
    base = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{prefix}_{raw}")[:64]
    candidate, idx = base, 2
    while candidate in taken:
        candidate = f"{base[:58]}_{idx}"
        idx += 1
    taken.add(candidate)
    return candidate


def _prop_json_schema(prop_type: str | None) -> dict[str, Any]:
    kind = (prop_type or "string").strip().lower()
    if kind in {"int", "integer", "bigint", "smallint", "long", "整数"}:
        return {"type": ["integer", "null"]}
    if kind in {"float", "double", "decimal", "number", "numeric", "金额", "百分比", "小数", "数值", "数字"}:
        return {"type": ["number", "null"]}
    if kind in {"bool", "boolean", "布尔"}:
        return {"type": ["boolean", "null"]}
    if kind in {"date", "日期"}:
        return {"type": ["string", "null"], "format": "date"}
    if kind in {"datetime", "timestamp", "timestamptz", "日期时间", "时间戳"}:
        return {"type": ["string", "null"], "format": "date-time"}
    if kind in {"json", "jsonb", "object", "dict", "对象"}:
        return {"type": ["object", "null"]}
    if kind in {"array", "list", "数组", "列表"} or kind.endswith("[]"):
        return {"type": ["array", "null"], "items": {}}
    return {"type": ["string", "null"]}


def generate_openapi(catalog: dict[str, Any], *, ontology_id: int) -> dict[str, Any]:
    objects = catalog.get("objects", [])
    interfaces = catalog.get("interfaces", [])
    actions = catalog.get("actions", [])
    functions = catalog.get("functions", [])
    metrics = catalog.get("metrics", [])
    events = [
        ev for ev in catalog.get("events", [])
        if (ev.get("ingest") or {}).get("accepting") and endpoint(ev.get("ingest"), "POST")
    ]

    taken: set[str] = {"ErrorEnvelope", "ActionRunReceipt", "InterfaceSearchRequest"}
    schemas: dict[str, Any] = {
        "ErrorEnvelope": {
            "type": "object",
            "properties": {
                "code": {"type": "string"},
                "message": {"type": "string"},
                "details": {},
            },
        },
        "ActionRunReceipt": {
            "type": "object",
            "properties": {
                "runId": {"type": "string"},
                "status": {
                    "type": "string",
                    "description": "When status is 结果未知/unknown, stop retries and reconcile manually.",
                },
                "typeVersion": {"type": ["string", "null"]},
                "extRef": {"type": ["string", "null"]},
                "reconcile": {"type": ["string", "null"]},
            },
            "required": ["runId", "status"],
        },
        "InterfaceSearchRequest": {
            "type": "object",
            "properties": {
                "page": {"type": "integer", "minimum": 1, "default": 1},
                "size": {"type": "integer", "minimum": 1, "maximum": 200, "default": 10},
                "filters": {"type": "array", "items": {"type": "object"}},
                "where": {"type": ["object", "null"]},
                "sort": {"type": "array", "items": {"type": "object"}},
                "groupBy": {"type": "array", "items": {"type": "string"}},
                "aggregates": {"type": "array", "items": {"type": "object"}},
            },
            "additionalProperties": False,
        },
    }

    paths: dict[str, dict[str, Any]] = {
        "/api/ontology/v1/meta/capabilities": {
            "get": {
                "operationId": "getCapabilities",
                "summary": "Read current ontology capability catalog",
                "tags": ["meta"],
                "parameters": [{"$ref": "#/components/parameters/XOntologyId"}],
                "responses": {
                    "200": {
                        "description": "Visible capability catalog",
                        "content": {"application/json": {"schema": {"type": "object"}}},
                    }
                },
            }
        }
    }

    object_ids = [obj["id"] for obj in objects if obj.get("id")]
    for obj in objects:
        s_name = _schema_name("Object", obj["id"], taken)
        schemas[s_name] = {
            "type": "object",
            "description": obj.get("description") or obj.get("name") or obj["id"],
            "properties": {
                p["api"]: {
                    **_prop_json_schema(p.get("type")),
                    "description": p.get("name") or p["api"],
                }
                for p in obj.get("properties", [])
                if p.get("api")
            },
        }

    paths["/api/ontology/v1/machine/objects:query"] = {
        "post": {
            "operationId": "queryObjects",
            "summary": "Query authorized object instances",
            "tags": ["objects"],
            "parameters": [{"$ref": "#/components/parameters/XOntologyId"}],
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "properties": {
                                "objectType": {
                                    "type": "string",
                                    **({"enum": object_ids} if object_ids else {}),
                                },
                                "kw": {"type": "string", "default": ""},
                                "filters": {"type": "object"},
                                "sort": {"type": ["string", "null"]},
                                "page": {"type": "integer", "minimum": 1, "default": 1},
                                "size": {"type": "integer", "minimum": 1, "maximum": 200, "default": 20},
                                "withFacets": {"type": "boolean", "default": False},
                            },
                            "required": ["objectType"],
                            "additionalProperties": False,
                        }
                    }
                },
            },
            "responses": {
                "200": {
                    "description": "Paginated object instances",
                    "content": {"application/json": {"schema": {"type": "object"}}},
                }
            },
        }
    }

    for iface in interfaces:
        q_ep = endpoint(iface.get("query"), "POST")
        if not q_ep:
            continue
        s_name = _schema_name("Interface", iface["id"], taken)
        schemas[s_name] = {
            "type": "object",
            "description": iface.get("description") or iface.get("name") or iface["id"],
            "properties": {
                p["id"]: {
                    **_prop_json_schema(p.get("type")),
                    "description": p.get("name") or p["id"],
                }
                for p in iface.get("properties", [])
                if p.get("id")
            },
        }
        paths.setdefault(q_ep["path"], {})["post"] = {
            "operationId": _schema_name("searchInterface", iface["id"], taken),
            "summary": f"Search shared interface {iface.get('name') or iface['id']}",
            "tags": ["interfaces"],
            "parameters": [{"$ref": "#/components/parameters/XOntologyId"}],
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/InterfaceSearchRequest"}}},
            },
            "responses": {
                "200": {
                    "description": "Paginated or aggregated interface rows",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "properties": {
                                    "interfaceId": {"type": "string"},
                                    "interfaceVersion": {"type": "integer"},
                                    "items": {
                                        "type": "array",
                                        "items": {
                                            "type": "object",
                                            "properties": {
                                                "objectType": {"type": "string"},
                                                "id": {"type": "string"},
                                                "values": {"$ref": f"#/components/schemas/{s_name}"},
                                            },
                                        },
                                    },
                                    "total": {"type": "integer"},
                                    "page": {"type": "integer"},
                                    "size": {"type": "integer"},
                                    "grouped": {"type": "boolean"},
                                },
                            }
                        }
                    },
                }
            },
        }

    for fn in functions:
        machine = fn.get("machine") or {}
        if machine.get("unavailable"):
            continue
        in_schema = fn.get("inputSchema")
        if not isinstance(in_schema, dict):
            props = {}
            req = []
            for p in fn.get("inputs", []):
                if not p.get("name"):
                    continue
                try:
                    props[p["name"]] = py_schema(p.get("type") or "Any")
                except Exception:
                    props[p["name"]] = {}
                if p.get("required", True) is not False:
                    req.append(p["name"])
            in_schema = {"type": "object", "properties": props, "required": req, "additionalProperties": False}
        out_schema = fn.get("outputSchema") if isinstance(fn.get("outputSchema"), dict) else {}
        in_name = _schema_name("FunctionInput", fn["id"], taken)
        out_name = _schema_name("FunctionOutput", fn["id"], taken)
        schemas[in_name] = in_schema
        schemas[out_name] = out_schema

        if inv_ep := endpoint(machine.get("invoke"), "POST"):
            paths.setdefault(inv_ep["path"], {})["post"] = {
                "operationId": _schema_name("invokeFunction", fn["id"], taken),
                "summary": f"Invoke {fn.get('runtimeMode', 'local')} function {fn.get('title') or fn['name']}",
                "description": fn.get("description") or "",
                "tags": ["functions"],
                "parameters": [{"$ref": "#/components/parameters/XOntologyId"}],
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "properties": {
                                    "input": {"$ref": f"#/components/schemas/{in_name}"},
                                    **(
                                        {"version": {"type": "string", "enum": [fn["version"]]}}
                                        if fn.get("version")
                                        else {}
                                    ),
                                },
                                "required": ["input"],
                                "additionalProperties": False,
                            }
                        }
                    },
                },
                "responses": {
                    "200": {
                        "description": "Function invocation result",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "ok": {"type": "boolean"},
                                        "functionId": {"type": "string"},
                                        "version": {"type": "string"},
                                        "output": {"$ref": f"#/components/schemas/{out_name}"},
                                        "ms": {"type": "integer"},
                                    },
                                    "required": ["ok", "functionId", "version", "output"],
                                }
                            }
                        },
                    }
                },
            }
        elif sub_ep := endpoint(machine.get("submit"), "POST"):
            paths.setdefault(sub_ep["path"], {})["post"] = {
                "operationId": _schema_name("submitFunctionJob", fn["id"], taken),
                "summary": f"Submit async function job {fn.get('title') or fn['name']}",
                "tags": ["functions"],
                "parameters": [
                    {"$ref": "#/components/parameters/XOntologyId"},
                    {"$ref": "#/components/parameters/IdempotencyKey"},
                ],
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "properties": {
                                    "input": {"$ref": f"#/components/schemas/{in_name}"},
                                    "kind": {"type": "string", "default": "api"},
                                    **(
                                        {"version": {"type": "string", "enum": [fn["version"]]}}
                                        if fn.get("version")
                                        else {}
                                    ),
                                },
                                "required": ["input"],
                            }
                        }
                    },
                },
                "responses": {"200": {"description": "Submitted job record"}},
            }

    run_paths_added: set[str] = set()
    for act in actions:
        machine = act.get("machine") or {}
        if ex_ep := endpoint(machine.get("execute"), "POST"):
            p_name = _schema_name("ActionParams", act["id"], taken)
            param_props = {
                p["api"]: {**type_schema(p["type"], p.get("enum")), "description": p.get("name") or p["api"]}
                for p in act.get("params", [])
                if p.get("api") and not p["api"].startswith("_")
            }
            param_req = [p["api"] for p in act.get("params", []) if p.get("required") and p.get("api") in param_props]
            schemas[p_name] = {
                "type": "object",
                "properties": param_props,
                "required": param_req,
                "additionalProperties": False,
            }
            body_props: dict[str, Any] = {
                "objId": {"type": "string", "minLength": 1, "maxLength": 64},
                "params": {"$ref": f"#/components/schemas/{p_name}"},
            }
            body_req = ["objId", "params"]
            if act.get("object"):
                body_props["objKind"] = {"type": "string", "enum": [act["object"]]}
                body_req.append("objKind")
            if act.get("version"):
                body_props["expectedTypeVersion"] = {"type": "string", "enum": [act["version"]]}
            paths.setdefault(ex_ep["path"], {})["post"] = {
                "operationId": _schema_name("executeAction", act["id"], taken),
                "summary": f"Execute action {act.get('name') or act['id']}",
                "description": act.get("desc") or "",
                "tags": ["actions"],
                "parameters": [
                    {"$ref": "#/components/parameters/XOntologyId"},
                    {"$ref": "#/components/parameters/IdempotencyKey"},
                ],
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "properties": body_props,
                                "required": body_req,
                                "additionalProperties": False,
                            }
                        }
                    },
                },
                "responses": {
                    "200": {
                        "description": "Action execution receipt (poll runId for terminal status)",
                        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ActionRunReceipt"}}},
                    }
                },
            }
        if (run_ep := endpoint(machine.get("run"), "GET")) and run_ep["path"] not in run_paths_added:
            run_paths_added.add(run_ep["path"])
            paths.setdefault(run_ep["path"], {})["get"] = {
                "operationId": "getActionRunReceipt",
                "summary": "Inspect action execution receipt by runId",
                "tags": ["actions"],
                "parameters": [
                    {"$ref": "#/components/parameters/XOntologyId"},
                    {"name": "runId", "in": "path", "required": True, "schema": {"type": "string"}},
                ],
                "responses": {
                    "200": {
                        "description": "Action run receipt",
                        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ActionRunReceipt"}}},
                    }
                },
            }

    for met in metrics:
        if q_ep := endpoint(met.get("query"), "POST"):
            dims = [d["id"] for d in met.get("dimensions", []) if isinstance(d, dict) and isinstance(d.get("id"), str)]
            paths.setdefault(q_ep["path"], {})["post"] = {
                "operationId": _schema_name("queryMetric", met["id"], taken),
                "summary": f"Evaluate metric {met.get('name') or met['id']}",
                "tags": ["metrics"],
                "parameters": [{"$ref": "#/components/parameters/XOntologyId"}],
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "properties": {
                                    "snapshot": {"type": "boolean", "default": True},
                                    "days": {"type": "integer", "minimum": 1, "maximum": 93},
                                    "period": {"type": "string", "enum": ["none", "day", "week", "month"]},
                                    "groupBy": {
                                        "type": "array",
                                        "items": {"type": "string", **({"enum": dims} if dims else {})},
                                    },
                                    "filters": {"type": "object"},
                                },
                            }
                        }
                    },
                },
                "responses": {"200": {"description": "Metric evaluation rows"}},
            }

    if events:
        envelope_refs = []
        for ev in events:
            ev_name = _schema_name("EventEnvelope", ev["id"], taken)
            fields = ev.get("payload") or []
            payload_props = {
                f["api"]: type_schema(f["type"], f.get("enum"))
                for f in fields
                if f.get("api")
            }
            kinds = [k for k in dict.fromkeys([ev.get("objectApi"), ev.get("object")]) if k]
            schemas[ev_name] = {
                "type": "object",
                "properties": {
                    "eventId": {"type": "string", "minLength": 1},
                    "eventType": {"type": "string", "const": ev.get("api") or ev["id"]},
                    "occurredAt": {"type": "string", "format": "date-time"},
                    "source": {"type": "string", "minLength": 1},
                    "objectType": {"type": "string", **({"enum": kinds} if kinds else {})},
                    "objectId": {"type": "string", "minLength": 1},
                    "payload": {
                        "type": "object",
                        "properties": payload_props,
                        "required": [f["api"] for f in fields if f.get("required") and f.get("api") in payload_props],
                        "additionalProperties": False,
                    },
                    "dedupKey": {"type": "string"},
                    "traceId": {"type": "string"},
                },
                "required": ["eventId", "eventType", "occurredAt", "source", "objectType", "objectId", "payload"],
                "additionalProperties": False,
            }
            envelope_refs.append({"$ref": f"#/components/schemas/{ev_name}"})
        ingest_path = events[0]["ingest"]["path"]
        paths.setdefault(ingest_path, {})["post"] = {
            "operationId": "ingestExternalEvent",
            "summary": "Idempotent external event ingress",
            "tags": ["events"],
            "parameters": [{"$ref": "#/components/parameters/XOntologyId"}],
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": {"oneOf": envelope_refs}}},
            },
            "responses": {"200": {"description": "Event ingress receipt"}},
        }

    return {
        "openapi": "3.1.0",
        "info": {
            "title": f"Rengu Ontology Machine API (Workspace {ontology_id})",
            "version": "1.0.0",
            "description": (
                "Dynamically generated OpenAPI 3.1 contract for the current ontology's visible objects, "
                "shared interfaces, Python/AIP Logic functions, governed actions, metrics, and external events."
            ),
        },
        "security": [{"BearerAuth": []}],
        "paths": paths,
        "components": {
            "securitySchemes": {
                "BearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "description": "Scoped machine API key (rg_live_... / rg_test_...)",
                }
            },
            "parameters": {
                "XOntologyId": {
                    "name": "X-Ontology-Id",
                    "in": "header",
                    "required": True,
                    "schema": {"type": "integer", "const": ontology_id},
                    "description": "Explicit ontology workspace ID",
                },
                "IdempotencyKey": {
                    "name": "Idempotency-Key",
                    "in": "header",
                    "required": True,
                    "schema": {"type": "string", "minLength": 1, "maxLength": 80},
                    "description": "Stable caller-generated idempotency key; never rotate when outcome is unknown.",
                },
            },
            "schemas": schemas,
        },
    }
