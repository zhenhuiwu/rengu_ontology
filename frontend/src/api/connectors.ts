/** Wave 4 Connectors (4-Protocol), Apache IoTDB Time-Series, Dynamic Index Pointers & Action Pre-Fetch API client. */
import { apiClient, isApiError, type RequestOptions } from './http';

const dataApi = apiClient('integration'); // /api/data/v1
const actionApi = apiClient('action'); // /api/ontology/v1
const enc = encodeURIComponent;

// ---------- 4-Protocol External Connectors ----------

export type ConnectorProtocol = 'http_rest' | 'mcp_client' | 'message_queue' | 'knowledge_graph';
export type OperationPurpose = 'probe' | 'fetch' | 'action' | 'emit';
export type ConnectorDataBoundary = 'internal_only' | 'external_cloud';
export type OperationFallbackPolicy = 'fail_step' | 'return_degraded_null';

export interface ProtocolConfigIn {
  protocol: ConnectorProtocol;
  protocolConfig: Record<string, unknown>;
  authSecret?: string | null;
  networkAllowlist?: string[];
  dataBoundary: ConnectorDataBoundary;
}

export interface ProtocolConfigOut {
  sysCode: string;
  protocol: ConnectorProtocol;
  protocolConfig?: Record<string, unknown>;
  networkAllowlist?: string[];
  dataBoundary: ConnectorDataBoundary;
  hasSecret: boolean;
}

export interface ExtOperation {
  id: number;
  sysCode: string;
  protocol: ConnectorProtocol;
  code: string;
  name: string;
  description: string;
  purpose: OperationPurpose;
  protocolOp: Record<string, unknown>;
  inputSchema: Record<string, unknown>;
  outputSchema: Record<string, unknown>;
  requestMapping: unknown;
  responseExtract: unknown;
  cacheTtlS: number;
  timeoutMs: number;
  fallbackPolicy: OperationFallbackPolicy;
  boundObjectTypes: string[];
  aiUsageHint: string;
  status: 'active' | 'disabled';
  lockVersion: number;
}

export interface ExtOperationIn {
  code: string;
  name: string;
  description?: string;
  purpose: OperationPurpose;
  protocolOp: Record<string, unknown>;
  inputSchema?: Record<string, unknown>;
  outputSchema?: Record<string, unknown>;
  requestMapping?: unknown;
  responseExtract?: unknown;
  cacheTtlS?: number;
  timeoutMs?: number;
  fallbackPolicy?: OperationFallbackPolicy;
  boundObjectTypes?: string[];
  aiUsageHint?: string;
  status?: 'active' | 'disabled';
}

export interface ExtOperationExecResult {
  runId?: string;
  status?: 'running' | 'succeeded' | 'failed' | 'unknown';
  reconciliation?: { by: string; note: string; at: string } | null;
  ok: boolean;
  data: unknown;
  fromCache?: boolean;
  degraded?: boolean;
  latencyMs?: number;
  protocol?: string;
  evidenceTier?: string;
  redactedFields?: string[];
  errorCode?: string;
  errorMessage?: string;
  fetchedAt?: string;
}

export interface McpDiscoveredTool {
  name: string;
  title?: string;
  description?: string;
  inputSchema?: Record<string, unknown>;
}

export interface McpImportToolItem {
  name: string;
  title?: string;
  description?: string;
  purpose: 'fetch' | 'action';
  inputSchema?: Record<string, unknown>;
}

export const isConnectorsReal = () => dataApi.isReal();

export const saveConnectorProtocolConfig = (sysCode: string, body: ProtocolConfigIn, options: RequestOptions = {}) =>
  dataApi.put<ProtocolConfigOut>(`/ext-systems/${enc(sysCode)}/protocol-config`, body, options);

export const listConnectorOperations = (
  sysCode: string,
  purpose?: OperationPurpose | '',
  options: RequestOptions = {},
) =>
  dataApi.get<{ items: ExtOperation[]; total: number }>(`/ext-systems/${enc(sysCode)}/operations`, {
    ...options,
    query: { ...(options.query ?? {}), purpose: purpose || undefined },
  });

export const createConnectorOperation = (sysCode: string, body: ExtOperationIn, options: RequestOptions = {}) =>
  dataApi.post<ExtOperation>(`/ext-systems/${enc(sysCode)}/operations`, body, options);

export type ExtOperationUpdateIn = Partial<Omit<ExtOperationIn, 'code'>>;

export const updateExtOperation = (
  sysCode: string,
  opCode: string,
  body: ExtOperationUpdateIn,
  options: RequestOptions = {},
) => dataApi.put<ExtOperation>(`/ext-systems/${enc(sysCode)}/operations/${enc(opCode)}`, body, options);

export const deleteExtOperation = (sysCode: string, opCode: string, options: RequestOptions = {}) =>
  dataApi.delete<{ deleted: boolean; sysCode?: string; code?: string }>(
    `/ext-systems/${enc(sysCode)}/operations/${enc(opCode)}`,
    options,
  );

export const executeConnectorOperation = (
  sysCode: string,
  opCode: string,
  body: { inputs: Record<string, unknown>; bypassCache?: boolean },
  options: RequestOptions = {},
) =>
  dataApi.post<ExtOperationExecResult>(
    `/ext-systems/${enc(sysCode)}/operations/${enc(opCode)}:execute`,
    body,
    options,
  );

export const getConnectorReceipt = (sys: string, op: string, key: string) =>
  dataApi.get<ExtOperationExecResult>(`/ext-systems/${enc(sys)}/operations/${enc(op)}/receipt`, { headers: { 'Idempotency-Key': key } });

export const reconcileConnectorRun = (run: string, outcome: 'succeeded' | 'failed', note: string) =>
  dataApi.post<ExtOperationExecResult>(`/connector-runs/${enc(run)}:reconcile`, { outcome, note });

export const discoverMcpTools = (sysCode: string, options: RequestOptions = {}) =>
  dataApi.post<{ sysCode: string; tools: McpDiscoveredTool[]; total: number }>(
    `/ext-systems/${enc(sysCode)}:discover-mcp-tools`,
    {},
    options,
  );

export const importMcpTools = (sysCode: string, tools: McpImportToolItem[], options: RequestOptions = {}) =>
  dataApi.post<{ sysCode: string; imported: { code: string; purpose: string }[]; count: number }>(
    `/ext-systems/${enc(sysCode)}:import-mcp-tools`,
    { tools },
    options,
  );

export const listAllFetchOperations = (options: RequestOptions = {}) =>
  dataApi.get<{ items: ExtOperation[]; total: number }>('/connectors/fetch-operations', options);

// ---------- Apache IoTDB Time-Series (`/api/data/v1/timeseries/*`) ----------

export interface IoTDBTsdbConfig {
  iotdbModel: 'tree' | 'table';
  transport?: 'rest_v2' | 'rpc';
  rootPrefix?: string;
  timeColumn?: string;
  maxPoints?: number;
  readOnly?: boolean;
}

export interface IoTDBQueryResult {
  columns: string[];
  rows: Record<string, unknown>[];
  series: Record<string, { ts: number | string; value: unknown }[]>;
  pointCount?: number;
  sql: string;
}

export const introspectIoTDB = (
  body: { datasourceCode: string; scopePrefix?: string; limit?: number },
  options: RequestOptions = {},
) => dataApi.post<IoTDBQueryResult>('/timeseries/introspect', body, options);

export const queryIoTDBTimeSeries = (
  body: {
    datasourceCode: string;
    pathOrTable: string;
    measurements?: string[];
    mode?: 'latest' | 'aggregate' | 'downsample' | 'raw_points';
    agg?: string;
    startTime?: string | null;
    endTime?: string | null;
    interval?: string | null;
    tagFilters?: Record<string, unknown>;
    limit?: number;
  },
  options: RequestOptions = {},
) => dataApi.post<IoTDBQueryResult>('/timeseries/query', body, options);

// ---------- Dynamic Index / Path Pointers (`/api/data/v1/dynamic-pointers/*`) ----------

export type DynamicPointerKind = 'es_index' | 'es_index_pattern' | 'iotdb_device' | 'iotdb_series' | 'iotdb_table';

export interface PointerExtraFilterBinding {
  sourceProp: string;
  targetField: string;
}

export interface DynamicPointerSpec {
  targetDatasourceCode: string;
  pointerKind: DynamicPointerKind;
  sourcePointerProp: string;
  sourceMultiValue?: boolean;
  pointerTemplate: string;
  allowedPattern: string;
  extraFilterBindings?: PointerExtraFilterBinding[];
  measurements?: string[];
  timeField?: string;
  defaultTimeWindow?: string;
  maxTargetsPerQuery?: number;
  onTargetMissing?: 'empty_with_warning' | 'error';
}

export interface PointerValidateSample {
  raw: string;
  valid: boolean;
  resolvedTarget?: string;
  reversedValue?: string | null;
  error?: string;
  code?: string;
}

export interface PointerResolveResult {
  pointerKind: DynamicPointerKind;
  resolvedTargets: string[];
  truncated: boolean;
  warnings: string[];
  items: Record<string, unknown>[];
  total: number;
}

export const validateDynamicPointers = (
  body: { spec: DynamicPointerSpec; sampleValues: string[]; datasourceScope?: string },
  options: RequestOptions = {},
) => dataApi.post<{ allValid: boolean; samples: PointerValidateSample[] }>('/dynamic-pointers/validate', body, options);

export const resolveDynamicPointers = (
  body: {
    spec: DynamicPointerSpec;
    sourceRows: Record<string, unknown>[];
    primaryKeyProp?: string;
    startTime?: string | null;
    endTime?: string | null;
    limitPerTarget?: number;
  },
  options: RequestOptions = {},
) => dataApi.post<PointerResolveResult>('/dynamic-pointers/resolve', body, options);

// ---------- Action Pre-Fetch Enrichments ----------

export interface ActionPrefetchCardField {
  label: string;
  path: string;
  unit?: string;
}

export interface ActionPrefetchParamBinding {
  expr: string;
  mode: 'default' | 'options';
}

export interface ActionPrefetchEnrichment {
  alias: string;
  connectorOp: string; // `${sysCode}.${opCode}`
  systemCode?: string;
  operationCode?: string;
  title?: string;
  inputs: Record<string, string>; // key -> `object.<prop>` or literal
  inputMapping?: Record<string, string>;
  timeoutMs?: number;
  uiCard: {
    title: string;
    fields: ActionPrefetchCardField[];
  };
  paramBindings?: Record<string, ActionPrefetchParamBinding>;
}

const PREFETCH_STORAGE_PREFIX = 'rg.action-prefetch.';

function storageKey(actionId: string): string {
  return `${PREFETCH_STORAGE_PREFIX}${actionId}`;
}

export function loadLocalActionPrefetch(actionId: string): ActionPrefetchEnrichment[] {
  try {
    const raw = localStorage.getItem(storageKey(actionId));
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

export function saveLocalActionPrefetch(actionId: string, enrichments: ActionPrefetchEnrichment[]): void {
  try {
    localStorage.setItem(storageKey(actionId), JSON.stringify(enrichments));
  } catch {
    /* ignore storage quota */
  }
}

export async function saveActionPrefetchConfig(
  actionId: string,
  enrichments: ActionPrefetchEnrichment[],
  options: RequestOptions = {},
): Promise<{ persistedToServer: boolean; enrichments: ActionPrefetchEnrichment[] }> {
  saveLocalActionPrefetch(actionId, enrichments);
  if (!actionApi.isReal()) {
    return { persistedToServer: false, enrichments };
  }
  try {
    await actionApi.put<unknown>(
      `/action-types/${enc(actionId)}/prefetch-config`,
      { prefetchEnrichments: enrichments },
      options,
    );
    return { persistedToServer: true, enrichments };
  } catch (err) {
    if (isApiError(err) && [404, 405].includes(err.status)) {
      return { persistedToServer: false, enrichments };
    }
    throw err;
  }
}
