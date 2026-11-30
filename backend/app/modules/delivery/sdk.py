"""A dependency-free TypeScript client generated from the current visible capability catalog."""

import ast
import json


def quoted(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def union(values):
    return " | ".join(dict.fromkeys(values)) or "never"


def annotation_type(node):
    if isinstance(node, ast.Constant) and node.value is None:
        return "null"
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return union([annotation_type(node.left), annotation_type(node.right)])
    if isinstance(node, ast.Subscript):
        head = node.value.id if isinstance(node.value, ast.Name) else node.value.attr if isinstance(node.value, ast.Attribute) else ""
        items = list(node.slice.elts) if isinstance(node.slice, ast.Tuple) else [node.slice]
        if head.lower() in {"list", "set", "sequence"}:
            return f"Array<{annotation_type(items[0])}>"
        if head.lower() in {"dict", "mapping"}:
            return f"{{ [key: string]: {annotation_type(items[-1])} }}"
        if head in {"Union", "Optional"}:
            return union([*[annotation_type(item) for item in items], *(["null"] if head == "Optional" else [])])
        if head == "Annotated":
            return annotation_type(items[0])
        if head == "Literal":
            return union([quoted(item.value) for item in items if isinstance(item, ast.Constant) and type(item.value) in {str, int, float, bool, type(None)}])
        if head.lower() == "tuple":
            return f"Array<{annotation_type(items[0])}>" if any(isinstance(item, ast.Constant) and item.value is Ellipsis for item in items) else "[" + ", ".join(annotation_type(item) for item in items) + "]"
    if isinstance(node, ast.Name):
        return {"str": "string", "int": "number", "float": "number", "bool": "boolean", "None": "null", "Any": "Json", "dict": "JsonObject", "list": "Json[]"}.get(node.id, "Json")
    return "Json"


def ts_type(value):
    text = str(value or "Any").strip()
    kind = text.lower()
    if kind.endswith("[]"):
        return f"Array<{ts_type(text[:-2])}>"
    if "[" in text or "|" in text:
        try:
            return annotation_type(ast.parse(text, mode="eval").body)
        except (SyntaxError, ValueError, RecursionError):
            return "Json"
    if "列表" in kind:
        return "string[]" if kind.startswith(("枚举列表", "对象引用列表", "字符串列表", "文本列表")) else "number[]" if kind.startswith(("数字列表", "数值列表", "整数列表")) else "Json[]"
    if kind in {"int", "integer", "long", "float", "double", "decimal", "number", "numeric", "整数", "金额", "百分比", "小数", "数值", "数字"}:
        return "number"
    if kind in {"bool", "boolean", "布尔"}:
        return "boolean"
    if kind in {"json", "any", "unknown"}:
        return "Json"
    if kind in {"object", "dict", "对象"}:
        return "JsonObject"
    if kind in {"array", "list", "数组"}:
        return "Json[]"
    return "string"


def schema_type(schema, root=None, depth=0):
    if schema is False:
        return "never"
    if not isinstance(schema, dict) or depth > 12:
        return "Json"
    root = schema if root is None else root
    if "$ref" in schema:
        reference, resolved = schema["$ref"], root
        if not isinstance(reference, str) or not reference.startswith("#/"):
            return "Json"
        for key in reference[2:].split("/"):
            resolved = resolved.get(key.replace("~1", "/").replace("~0", "~")) if isinstance(resolved, dict) else None
        return schema_type(resolved, root, depth + 1)
    if "const" in schema:
        value = schema["const"]
        return quoted(value) if value is None or type(value) in {str, int, float, bool} else "Json"
    if isinstance(schema.get("enum"), list):
        return union([quoted(value) for value in schema["enum"] if value is None or type(value) in {str, int, float, bool}])
    for key in ("oneOf", "anyOf", "allOf"):
        if isinstance(schema.get(key), list):
            return (" & " if key == "allOf" else " | ").join(f"({schema_type(child, root, depth + 1)})" for child in schema[key]) or "never"
    kind = schema.get("type")
    if isinstance(kind, list):
        return union([schema_type({**schema, "type": child}, root, depth + 1) for child in kind])
    if kind == "array":
        return f"Array<{schema_type(schema.get('items'), root, depth + 1)}>"
    if kind == "object" or "properties" in schema:
        properties = schema.get("properties") or {}
        required = set(schema.get("required") or [])
        fields = [f"{quoted(key)}{'' if key in required else '?'}: {schema_type(child, root, depth + 1)}" for key, child in properties.items()]
        if schema.get("additionalProperties", True) is not False:
            fields.append(f"[key: string]: {union([schema_type(schema.get('additionalProperties', True), root, depth + 1), *[schema_type(child, root, depth + 1) for child in properties.values()], 'undefined'])}")
        return "{ " + "; ".join(fields) + " }"
    return {"string": "string", "number": "number", "integer": "number", "boolean": "boolean", "null": "null"}.get(kind, "Json")


def payload_type(field):
    schema = field.get("schema")
    if field.get("type") == "对象" and isinstance(schema, dict) and isinstance(schema.get("fields"), list):
        return field_type(schema["fields"], event=True)
    if field.get("type") == "数组" and isinstance(schema, dict) and isinstance(schema.get("item"), dict):
        return f"Array<{payload_type(schema['item'])}>"
    return schema_type(schema) if isinstance(schema, dict) and "type" in schema else ts_type(field.get("type"))


def field_type(fields, *, event=False):
    rows = []
    for field in fields:
        name = field.get("api") or field.get("name")
        if not name:
            continue
        kind = union([quoted(value) for value in field["enum"]]) if field.get("enum") else payload_type(field) if event else ts_type(field.get("type"))
        if field.get("enum") and ("列表" in str(field.get("type")) or str(field.get("type")).endswith("[]")):
            kind = f"Array<{kind}>"
        required = field.get("required") is True
        if event and not required:
            kind = union([kind, "null"])
        rows.append(f"{quoted(name)}{'' if required else '?'}: {kind}")
    return "{ " + "; ".join(rows) + " }"


def endpoint(value, method):
    return {"method": method, "path": value["path"]} if isinstance(value, dict) and value.get("method") == method and isinstance(value.get("path"), str) and value["path"].startswith("/") and not value["path"].startswith("//") else None


def generate(catalog):
    objects, actions = catalog.get("objects", []), catalog.get("actions", [])
    interfaces = catalog.get("interfaces", [])
    functions, metrics = catalog.get("functions", []), catalog.get("metrics", [])
    events = [value for value in catalog.get("events", []) if (value.get("ingest") or {}).get("accepting") and endpoint(value.get("ingest"), "POST")]
    action_endpoints = {
        value["id"]: {
            "version": value.get("version"),
            "object": value.get("object") or None,
            **{key: selected for key, method in (("execute", "POST"), ("run", "GET")) if (selected := endpoint((value.get("machine") or {}).get(key), method))},
        }
        for value in actions
    }
    interface_endpoints = {value["id"]: selected for value in interfaces if (selected := endpoint(value.get("query"), "POST"))}
    function_endpoints = {value["id"]: {"version": value.get("version"), **{key: selected for key, method in (("invoke", "POST"), ("submit", "POST"), ("status", "GET"), ("query", "POST"), ("cancel", "POST")) if (selected := endpoint((value.get("machine") or {}).get(key), method))}} for value in functions}
    metric_endpoints = {value["id"]: selected for value in metrics if (selected := endpoint(value.get("query"), "POST"))}
    event_endpoints = {value["id"]: endpoint(value["ingest"], "POST") for value in events}
    lines = [
        "// Generated from the visible, current ontology. Rediscover after definition changes.",
        "export type Json = null | boolean | number | string | Json[] | { [key: string]: Json };",
        "export type JsonObject = { [key: string]: Json };",
        "export type Scalar = null | boolean | number | string;",
        "export interface ObjectRows {",
    ]
    for obj in objects:
        fields = "; ".join(f"{quoted(p['api'])}?: {ts_type(p.get('type'))} | null" for p in obj.get("properties", []))
        lines.append(f"  {quoted(obj['id'])}: {{ {fields} }};")
    lines.extend(["}", "export interface InterfaceRows {"])
    for iface in interfaces:
        fields = "; ".join(f"{quoted(p['id'])}{'' if p.get('required') else '?'}: {ts_type(p.get('type'))} | null" for p in iface.get("properties", []))
        lines.append(f"  {quoted(iface['id'])}: {{ {fields} }};")
    lines.extend(["}", "export interface ActionParams {"])
    for action in actions:
        lines.append(f"  {quoted(action['id'])}: {field_type(action.get('params', []))};")
    lines.extend(["}", "export interface ActionObjects {"])
    for action in actions:
        lines.append(f"  {quoted(action['id'])}: {quoted(action['object']) if action.get('object') else 'null'};")
    lines.extend(["}", "export interface FunctionInputs {"])
    for fn in functions:
        kind = schema_type(fn["inputSchema"]) if isinstance(fn.get("inputSchema"), dict) else field_type(fn.get("inputs", []))
        lines.append(f"  {quoted(fn['id'])}: {kind};")
    lines.extend(["}", "export interface FunctionOutputs {"])
    for fn in functions:
        outputs = fn.get("outputs", [])
        kind = schema_type(fn["outputSchema"]) if isinstance(fn.get("outputSchema"), dict) else ts_type(outputs[0].get("type")) if len(outputs) == 1 else "Json"
        lines.append(f"  {quoted(fn['id'])}: {kind};")
    lines.extend(["}", "export interface MetricDimensions {"])
    for metric in metrics:
        dimensions = [value["id"] for value in metric.get("dimensions", []) if isinstance(value, dict) and isinstance(value.get("id"), str)]
        lines.append(f"  {quoted(metric['id'])}: {union([quoted(value) for value in dimensions])};")
    lines.extend(["}", "export interface EventPayloads {"])
    for event in events:
        lines.append(f"  {quoted(event['id'])}: {field_type(event.get('payload', []), event=True)};")
    lines.extend(["}", "export interface EventObjects {"])
    for event in events:
        lines.append(f"  {quoted(event['id'])}: {quoted(event['object']) if event.get('object') else 'string'};")
    lines.extend([
        "}",
        "export type ObjectKind = keyof ObjectRows;",
        "export type InterfaceKind = keyof InterfaceRows;",
        "export type ActionKind = keyof ActionParams;",
        "export type FunctionKind = keyof FunctionInputs;",
        f"export type SyncFunctionKind = {union([quoted(key) for key, value in function_endpoints.items() if value.get('invoke') and value.get('version')])};",
        f"export type AsyncFunctionKind = {union([quoted(key) for key, value in function_endpoints.items() if value.get('submit') and value.get('version')])};",
        "export type MetricKind = keyof MetricDimensions;",
        "export type EventKind = keyof EventPayloads;",
        "export type ActionTarget<K extends ActionKind> = ActionObjects[K] extends null ? ({ objKind?: string | null; objId: string } | { obj_kind?: string | null; obj_id: string }) : ({ objKind: ActionObjects[K]; objId: string } | { obj_kind: ActionObjects[K]; obj_id: string });",
        "export type Filters<K extends ObjectKind> = Partial<{ [P in keyof ObjectRows[K]]: Exclude<ObjectRows[K][P], null>[] | { min?: Exclude<ObjectRows[K][P], null>; max?: Exclude<ObjectRows[K][P], null> } }>;",
        "export interface Query<K extends ObjectKind> { kw?: string; filters?: Filters<K>; sort?: keyof ObjectRows[K] | `-${keyof ObjectRows[K] & string}`; page?: number; size?: number; }",
        "export interface Page<T> { items: Array<{ id: string; title: string; values: T }>; total: number; page: number; size: number; bound?: boolean; boundProps?: string[]; dataSource?: Json | null; consistency?: Json; facets?: Json[]; }",
        "export interface InterfaceFilter { propertyId: string; op: 'eq' | 'ne' | 'gt' | 'gte' | 'lt' | 'lte' | 'in' | 'notIn' | 'isNull' | 'notNull'; value?: Json; }",
        "export interface InterfaceConditions { logic?: 'and' | 'or'; items: Array<InterfaceFilter | InterfaceConditions>; }",
        "export interface InterfaceSort { propertyId: string; direction?: 'asc' | 'desc'; }",
        "export interface InterfaceAggregate { id: string; op: 'count' | 'sum' | 'avg' | 'min' | 'max'; propertyId?: string | null; }",
        "export interface InterfaceSearch { page?: number; size?: number; filters?: InterfaceFilter[]; where?: InterfaceConditions | null; sort?: InterfaceSort[]; groupBy?: string[]; aggregates?: InterfaceAggregate[]; }",
        "export interface InterfacePage<T> { interfaceId: string; interfaceVersion: number; items: Array<{ objectType: string; id: string; values: T | Record<string, Json> }>; total: number; page: number; size: number; grouped: boolean; columns: Json[]; sources: Json[]; consistency?: Json; }",
        "export type CollectionPage = { [K in ObjectKind]: Page<ObjectRows[K]> & { collectionId: string; collectionVersion: number; objectType: K } }[ObjectKind];",
        "export interface CollectionQuery { kw?: string; filters?: Record<string, Scalar[] | { min?: Scalar; max?: Scalar }>; sort?: string; page?: number; size?: number; }",
        "export interface ActionRun { runId: string; status: string; outcome?: string; [key: string]: unknown; }",
        "export interface Invocation<T> { ok: boolean; functionId: string; version: string; output: T; invocationId?: string | null; ms?: number; at?: string; }",
        "export interface FunctionJob<T> { jobId: string; id?: string; functionId: string; version: string; status: string; result: T | null; resultUnavailable?: string | null; errorCode?: string | null; errorMessage?: string | null; progress?: Json; cancelRequested?: boolean; allowedOperations?: string[]; }",
        "export type MetricQuery<K extends MetricKind> = { metricVersion?: string; releaseVersion?: string; groupBy?: MetricDimensions[K][]; filters?: [MetricDimensions[K]] extends [never] ? Record<string, never> : Partial<Record<MetricDimensions[K], Scalar[]>>; page?: number; size?: number } & ({ snapshot?: true; days?: never; period?: 'none'; at?: never } | { snapshot: false; days?: number; period?: 'none' | 'day' | 'week' | 'month'; at?: string });",
        "export interface MetricResult { id: string; version: string; rows: Array<{ date?: string; value?: string | null; [key: string]: Json | undefined }>; total: number; page: number; size: number; dataCutoff?: string | null; scope?: string; [key: string]: unknown; }",
        "export interface EventEnvelope<K extends EventKind> { eventId: string; occurredAt: string; source: string; objectType: EventObjects[K]; objectId: string; payload: EventPayloads[K]; dedupKey?: string; traceId?: string; }",
        "interface Endpoint { method: 'GET' | 'POST'; path: string; }",
        "interface ActionEndpoints { version?: string | null; object?: string | null; execute?: Endpoint; run?: Endpoint; }",
        "interface FunctionEndpoints { version?: string | null; invoke?: Endpoint; submit?: Endpoint; status?: Endpoint; query?: Endpoint; cancel?: Endpoint; }",
        f"const actionEndpoints: Record<string, ActionEndpoints> = {quoted(action_endpoints)};",
        f"const interfaceEndpoints: Record<string, Endpoint> = {quoted(interface_endpoints)};",
        f"const functionEndpoints: Record<string, FunctionEndpoints> = {quoted(function_endpoints)};",
        f"const metricEndpoints: Record<string, Endpoint> = {quoted(metric_endpoints)};",
        f"const eventEndpoints: Record<string, Endpoint> = {quoted(event_endpoints)};",
        "export class OntologyClient {",
        "  constructor(readonly baseUrl: string, readonly ontologyId: number, private readonly apiKey: string, private readonly purpose?: string) {}",
        "  private async request<T>(path: string, body?: unknown, idempotencyKey?: string, signal?: AbortSignal): Promise<T> {",
        "    if (!path.startsWith('/') || path.startsWith('//')) throw new Error('Invalid capability path');",
        "    const headers: Record<string, string> = { 'X-Ontology-Id': String(this.ontologyId), Authorization: `Bearer ${this.apiKey}` };",
        "    if (body !== undefined) headers['Content-Type'] = 'application/json';",
        "    if (idempotencyKey) headers['Idempotency-Key'] = idempotencyKey;",
        "    if (this.purpose) headers['X-Data-Purpose'] = this.purpose;",
        "    const response = await fetch(`${this.baseUrl.replace(/\\/$/, '')}${path}`, { method: body === undefined ? 'GET' : 'POST', headers, body: body === undefined ? undefined : JSON.stringify(body), signal });",
        "    const value = await response.json();",
        "    if (!response.ok) throw Object.assign(new Error(value.message || `HTTP ${response.status}`), { status: response.status, code: value.code, details: value.details });",
        "    return value as T;",
        "  }",
        "  private operation(value: Endpoint | undefined): Endpoint { if (!value) throw new Error('Operation is not advertised by this capability catalog'); return value; }",
        "  capabilities(signal?: AbortSignal): Promise<Json> { return this.request('/api/ontology/v1/meta/capabilities', undefined, undefined, signal); }",
        "  query<K extends ObjectKind>(objectType: K, query: Query<K> = {}, signal?: AbortSignal): Promise<Page<ObjectRows[K]>> { return this.request('/api/ontology/v1/machine/objects:query', { objectType, ...query, withFacets: false }, undefined, signal); }",
        "  searchInterface<K extends InterfaceKind>(interfaceId: K, search: InterfaceSearch = {}, signal?: AbortSignal): Promise<InterfacePage<InterfaceRows[K]>> { const operation = this.operation(interfaceEndpoints[interfaceId]); return this.request(operation.path, search, undefined, signal); }",
        "  collection(id: string, query: CollectionQuery = {}, signal?: AbortSignal): Promise<CollectionPage> { return this.request(`/api/ontology/v1/collections/${encodeURIComponent(id)}/query`, query, undefined, signal); }",
        "  execute<K extends ActionKind>(action: K, object: ActionTarget<K>, params: ActionParams[K], idempotencyKey: string, signal?: AbortSignal, expectedTypeVersion?: string): Promise<ActionRun> {",
        "    if (!idempotencyKey.trim()) throw new Error('Idempotency-Key is required');",
        "    const definition = actionEndpoints[action]; const operation = this.operation(definition?.execute);",
        "    const rawKind = 'objId' in object ? object.objKind : object.obj_kind;",
        "    const objId = 'objId' in object ? object.objId : object.obj_id;",
        "    const version = expectedTypeVersion ?? definition?.version ?? undefined;",
        "    return this.request(operation.path, { ...(rawKind ? { objKind: rawKind } : {}), objId, ...(version ? { expectedTypeVersion: version } : {}), params }, idempotencyKey, signal);",
        "  }",
        "  run(runId: string, signal?: AbortSignal, action?: ActionKind): Promise<ActionRun> {",
        "    const operations = Object.values(actionEndpoints).map(value => value.run).filter((value): value is Endpoint => !!value);",
        "    const paths = new Set(operations.map(value => value.path));",
        "    const operation = this.operation(action ? actionEndpoints[action]?.run : paths.size === 1 ? operations[0] : undefined);",
        "    return this.request(operation.path.replace('{runId}', encodeURIComponent(runId)), undefined, undefined, signal);",
        "  }",
        "  invoke<K extends SyncFunctionKind>(functionId: K, input: FunctionInputs[K], signal?: AbortSignal): Promise<Invocation<FunctionOutputs[K]>> {",
        "    const definition = functionEndpoints[functionId]; const operation = this.operation(definition?.invoke);",
        "    return this.request(operation.path, { input, version: definition.version }, undefined, signal);",
        "  }",
        "  submit<K extends AsyncFunctionKind>(functionId: K, input: FunctionInputs[K], idempotencyKey: string, signal?: AbortSignal): Promise<FunctionJob<FunctionOutputs[K]>> {",
        "    if (!idempotencyKey.trim()) throw new Error('Idempotency-Key is required');",
        "    const definition = functionEndpoints[functionId]; const operation = this.operation(definition?.submit);",
        "    return this.request(operation.path, { input, version: definition.version, kind: 'api' }, idempotencyKey, signal);",
        "  }",
        "  private async controlJob<K extends AsyncFunctionKind>(functionId: K, jobId: string, kind: 'status' | 'query' | 'cancel', signal?: AbortSignal): Promise<FunctionJob<FunctionOutputs[K]>> {",
        "    const operation = this.operation(functionEndpoints[functionId]?.[kind]);",
        "    const result = await this.request<FunctionJob<FunctionOutputs[K]>>(operation.path.replace('{jobId}', encodeURIComponent(jobId)), operation.method === 'POST' ? {} : undefined, undefined, signal);",
        "    if (result.functionId !== functionId) throw new Error('Job does not belong to the selected function');",
        "    return result;",
        "  }",
        "  job<K extends AsyncFunctionKind>(functionId: K, jobId: string, signal?: AbortSignal): Promise<FunctionJob<FunctionOutputs[K]>> { return this.controlJob(functionId, jobId, 'status', signal); }",
        "  queryJob<K extends AsyncFunctionKind>(functionId: K, jobId: string, signal?: AbortSignal): Promise<FunctionJob<FunctionOutputs[K]>> { return this.controlJob(functionId, jobId, 'query', signal); }",
        "  cancelJob<K extends AsyncFunctionKind>(functionId: K, jobId: string, signal?: AbortSignal): Promise<FunctionJob<FunctionOutputs[K]>> { return this.controlJob(functionId, jobId, 'cancel', signal); }",
        "  metric<K extends MetricKind>(metricId: K, query: MetricQuery<K> = {}, signal?: AbortSignal): Promise<MetricResult> { const operation = this.operation(metricEndpoints[metricId]); return this.request(operation.path, query, undefined, signal); }",
        "  ingest<K extends EventKind>(eventType: K, event: EventEnvelope<K>, signal?: AbortSignal): Promise<{ eventId: string; deduped: boolean }> {",
        "    if (!event.eventId.trim()) throw new Error('eventId is required for idempotent ingress');",
        "    const operation = this.operation(eventEndpoints[eventType]);",
        "    return this.request(operation.path, { ...event, eventType }, undefined, signal);",
        "  }",
        "  async wait(runId: string, signal?: AbortSignal, timeoutMs = 60000, action?: ActionKind): Promise<ActionRun> {",
        "    const deadline = Date.now() + timeoutMs;",
        "    while (Date.now() < deadline) {",
        "      signal?.throwIfAborted();",
        "      const result = await this.run(runId, signal, action);",
        "      const state = String(result.status).toLowerCase();",
        "      if (state.includes('unknown') || state.includes('未知')) throw Object.assign(new Error('Unknown result requires reconciliation; do not replay'), { run: result });",
        "      if (['succeeded', 'failed', 'reconciled', 'withdrawn', '成功', '失败', '已对账', '已撤回'].includes(state)) return result;",
        "      await new Promise<void>((resolve, reject) => { const done = () => { signal?.removeEventListener('abort', abort); resolve(); }; const timer = setTimeout(done, 750); const abort = () => { clearTimeout(timer); signal?.removeEventListener('abort', abort); reject(signal?.reason); }; signal?.addEventListener('abort', abort, { once: true }); });",
        "    }",
        "    throw Object.assign(new Error('Run polling timed out; inspect the original runId'), { runId });",
        "  }",
        "}",
    ])
    return "\n".join(lines) + "\n"
