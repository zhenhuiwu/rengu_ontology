/** Unified Model Hub & Function Evals API client (`/api/ontology/v1`). */
import { apiClient, isApiError, type PageResult, type RequestOptions } from './http';
import type {
  FunctionRow,
  FunctionRuntimeMode,
  FunctionSave,
  FunctionSaved,
  LlmFunctionSpec,
} from './functions';

const api = apiClient('static');
const enc = encodeURIComponent;

export type ModelKind = 'llm' | 'embedding' | 'rerank' | 'ml_sync' | 'compute_async';
export type ModelScope = 'platform' | 'ontology';
export type DataBoundary = 'internal_only' | 'external_cloud';
export type ModelAuthType = 'none' | 'bearer' | 'api_key' | 'basic' | 'hmac';
export type ModelStatus = 'active' | 'disabled';
export type ModelHealthStatus = 'ok' | 'error' | 'unknown';

export type AdapterType =
  | 'openai_chat'
  | 'anthropic_messages'
  | 'ollama_chat'
  | 'openai_embeddings'
  | 'ollama_embeddings'
  | 'cohere_rerank'
  | 'kserve_v2'
  | 'rest_mapped'
  | 'rengu_envelope_v1'
  | 'rengu_job_v1';

export type RouteSlot = 'qa' | 'ontology' | 'fast' | 'reasoning' | 'vision' | 'embedding' | 'rerank';

export interface ModelEndpoint {
  id: number;
  code: string;
  modelKey: string;
  name: string;
  description: string;
  scope: ModelScope;
  ontologyId: number | null;
  modelKind: ModelKind;
  adapterType: AdapterType;
  provider: string;
  baseUrl: string;
  modelName: string;
  capabilities: Record<string, unknown>;
  adapterConfig: Record<string, unknown>;
  authType: ModelAuthType;
  authHeader: string;
  hasSecret: boolean;
  networkAllowlist: string[];
  dataBoundary: DataBoundary;
  fallbackModelKey: string | null;
  healthStatus: ModelHealthStatus;
  lastLatencyMs: number | null;
  lastCheckedAt: string | null;
  lastError: string | null;
  status: ModelStatus;
  lockVersion: number;
  updatedAt: string | null;
}

export interface ModelEndpointIn {
  modelKey: string;
  name: string;
  description?: string;
  scope: ModelScope;
  modelKind: ModelKind;
  adapterType: AdapterType;
  provider?: string;
  baseUrl: string;
  modelName?: string;
  capabilities?: Record<string, unknown>;
  adapterConfig?: Record<string, unknown>;
  authType?: ModelAuthType;
  authHeader?: string;
  authSecret?: string | null;
  networkAllowlist?: string[];
  dataBoundary?: DataBoundary;
  fallbackModelKey?: string | null;
  status?: ModelStatus;
}

export interface ModelTestResult {
  ok: boolean;
  latencyMs?: number;
  output?: unknown;
  redactedFields?: string[];
  errorCode?: string;
  errorMessage?: string;
}

export interface GenerateModelFunctionIn {
  functionName: string;
  title: string;
  description?: string;
  objectType?: string | null;
  featureMapping?: Record<string, string>;
}

export interface GenerateModelFunctionResult {
  function: { id?: string; ver?: string; status?: string; [key: string]: unknown };
  modelKey: string;
}

export interface ModelRoute {
  lockVersion?: number;
  slot: RouteSlot;
  scope?: ModelScope;
  primaryModelKey: string;
  fallbackModelKeys: string[];
  policy: Record<string, unknown>;
}

export interface ModelRouteIn {
  slot: RouteSlot;
  scope?: ModelScope;
  primaryModelKey: string;
  fallbackModelKeys?: string[];
  policy?: Record<string, unknown>;
}

export const isModelsHubReal = () => api.isReal();

export const listModels = (query: { kind?: ModelKind | ''; kw?: string } = {}, options: RequestOptions = {}) =>
  api.get<{ items: ModelEndpoint[]; total: number }>('/models', {
    ...options,
    query: {
      ...(options.query ?? {}),
      kind: query.kind || undefined,
      kw: query.kw?.trim() || undefined,
    },
  });

export const createModel = (body: ModelEndpointIn, options: RequestOptions = {}) =>
  api.post<ModelEndpoint>('/models', body, options);

export const updateModel = (modelKey: string, body: ModelEndpointIn, options: RequestOptions = {}) =>
  api.put<ModelEndpoint>(`/models/${enc(modelKey)}`, body, options);

export const deleteModel = (modelKey: string, options: RequestOptions = {}) =>
  api.delete<{ deleted: boolean; modelKey: string }>(`/models/${enc(modelKey)}`, options);

export const testModelEndpoint = (modelKey: string, sampleInput: Record<string, unknown> = {}, options: RequestOptions = {}) =>
  api.post<ModelTestResult>(`/models/${enc(modelKey)}:test`, { sampleInput }, options);

export const generateModelFunction = (modelKey: string, body: GenerateModelFunctionIn, options: RequestOptions = {}) =>
  api.post<GenerateModelFunctionResult>(`/models/${enc(modelKey)}:generate-function`, body, options);

export const listModelRoutes = (options: RequestOptions = {}) =>
  api.get<{ items: ModelRoute[] }>('/models/routes', options);
export const inheritModelRoute = (slot: RouteSlot, lockVersion: number) =>
  api.delete('/models/routes/' + enc(slot), { query: {lockVersion} });

export const saveModelRoute = (body: ModelRouteIn, options: RequestOptions = {}) =>
  api.put<ModelRoute>('/models/routes', body, options);

// ---------- Function Evals (`/api/ontology/v1/functions/{code}/evals/*`) ----------

export type EvalAssertionKind = 'exact' | 'subset' | 'numeric_tolerance' | 'required_keys' | 'non_null' | 'llm_judge';

export interface EvalAssertionRule {
  kind: EvalAssertionKind;
  type?: EvalAssertionKind;
  mode?: EvalAssertionKind;
  tolerance?: number;
  field?: string;
  keys?: string[];
  rubric?: string;
  criteria?: string;
  passThreshold?: number;
  threshold?: number;
  judgeModelKey?: string;
  modelKey?: string;
}

export interface FnEvalCase {
  id: number;
  functionCode: string;
  name: string;
  input: Record<string, unknown>;
  expected: unknown;
  assertionRule: EvalAssertionRule | Record<string, unknown>;
  tags: string[];
  updatedAt: string | null;
}

export interface FnEvalCaseIn {
  name: string;
  input: Record<string, unknown>;
  expected?: unknown;
  assertionRule?: EvalAssertionRule | Record<string, unknown>;
  tags?: string[];
}

export interface FnEvalCaseResult {
  caseId: number;
  caseName: string;
  passed: boolean;
  score: number;
  latencyMs: number;
  tokens?: number;
  reason: string;
  actual: unknown;
}

export interface FnEvalRun {
  id: number;
  code: string;
  functionCode: string;
  functionVersion: string;
  modelKey: string | null;
  totalCases: number;
  passedCases: number;
  passRate: number;
  avgScore: number;
  p95Ms: number;
  totalTokens: number;
  results: FnEvalCaseResult[];
  createdBy: string;
  createdAt: string | null;
}

export const listFnEvalCases = (fnCode: string, options: RequestOptions = {}) =>
  api.get<{ items: FnEvalCase[]; total: number }>(`/functions/${enc(fnCode)}/evals/cases`, options);

export const createFnEvalCase = (fnCode: string, body: FnEvalCaseIn, options: RequestOptions = {}) =>
  api.post<FnEvalCase>(`/functions/${enc(fnCode)}/evals/cases`, body, options);

export interface FnEvalCaseFromInvocationIn {
  name?: string;
  input?: Record<string, unknown>;
  expected?: unknown;
  assertionRule?: EvalAssertionRule | Record<string, unknown>;
  tags?: string[];
}

export const createFnEvalCaseFromInvocation = (
  fnCode: string,
  invId: string,
  body: FnEvalCaseFromInvocationIn = {},
  options: RequestOptions = {},
) => api.post<FnEvalCase>(`/functions/${enc(fnCode)}/evals/cases/from-invocation/${enc(invId)}`, body, options);

export const deleteFnEvalCase = (fnCode: string, caseId: number, options: RequestOptions = {}) =>
  api.delete<{ deleted: boolean; id: number }>(`/functions/${enc(fnCode)}/evals/cases/${caseId}`, options);

export const listFnEvalRuns = (fnCode: string, limit = 20, options: RequestOptions = {}) =>
  api.get<{ items: FnEvalRun[]; total: number }>(`/functions/${enc(fnCode)}/evals/runs`, {
    ...options,
    query: { ...(options.query ?? {}), limit },
  });

export const runFnEval = (
  fnCode: string,
  body: { caseIds?: number[]; modelKeys?: string[]; overrideModelKey?: string },
  options: RequestOptions = {},
) => {
  const modelKeys = body.modelKeys?.length
    ? body.modelKeys
    : body.overrideModelKey
      ? [body.overrideModelKey]
      : [];
  return api.post<{ functionCode: string; runs: FnEvalRun[] }>(
    `/functions/${enc(fnCode)}/evals:run`,
    { caseIds: body.caseIds, modelKeys },
    options,
  );
};

// ---------- Extended Function / Logic Flow / Semantic Metadata Contracts ----------

export type ExtendedRuntimeMode = FunctionRuntimeMode | 'logic_flow';
export type FnCapabilityKind = 'compute' | 'predict' | 'optimize' | 'extract' | 'classify' | 'action_logic';
export type FnExecutionProfile = 'fast_sync' | 'llm_sync' | 'heavy_async';
export type LogicFlowStepKind =
  | 'query_object'
  | 'query_objects'
  | 'query_metric'
  | 'semantic_search'
  | 'fetch_connector'
  | 'call_model'
  | 'call_function'
  | 'use_llm'
  | 'branch'
  | 'return';

export interface LogicFlowCondition {
  left: unknown;
  op: 'eq' | 'ne' | 'gt' | 'gte' | 'lt' | 'lte' | 'in' | 'is_null' | 'not_null';
  right?: unknown;
}

export interface LogicFlowStepPayload {
  id: string;
  name?: string;
  kind: LogicFlowStepKind;
  objectType?: string;
  objectId?: string;
  filters?: Record<string, unknown>;
  limit?: number;
  metricCode?: string;
  namespace?: string;
  query?: string;
  topK?: number;
  embeddingModelKey?: string;
  systemCode?: string;
  operationCode?: string;
  inputs?: Record<string, unknown>;
  modelKey?: string;
  payload?: Record<string, unknown>;
  functionCode?: string;
  prompt?: string;
  systemPrompt?: string;
  jsonMode?: boolean;
  temperature?: number;
  condition?: LogicFlowCondition;
  thenStep?: string;
  elseStep?: string;
  output?: unknown;
  nextStep?: string;
  onFailure?: 'fail' | 'continue';
}

export interface LogicFlowSpec {
  steps: LogicFlowStepPayload[];
  modelKey?: string;
}

export interface ExtendedLlmFunctionSpec extends LlmFunctionSpec {
  modelKey?: string;
}

export interface ExtendedFunctionRow extends Omit<FunctionRow, 'runtimeMode' | 'llm' | 'pending'> {
  runtimeMode?: ExtendedRuntimeMode;
  llm?: ExtendedLlmFunctionSpec | null;
  capabilityKind?: FnCapabilityKind | null;
  executionProfile?: FnExecutionProfile | null;
  boundObjectTypes?: string[];
  aiUsageHint?: string;
  modelKey?: string | null;
  logicSteps?: LogicFlowStepPayload[] | null;
  logicFlow?: LogicFlowSpec | null;
  pending?: {
    cr: string;
    crLockVersion: number;
    status: string;
    isNew: boolean;
    at: string;
    author: string;
    note: string;
    definition: Partial<ExtendedFunctionRow>;
  };
}

export interface ExtendedFunctionSave extends Omit<FunctionSave, 'runtimeMode' | 'llm'> {
  runtimeMode?: ExtendedRuntimeMode;
  llm?: ExtendedLlmFunctionSpec | null;
  capabilityKind?: FnCapabilityKind | null;
  executionProfile?: FnExecutionProfile | null;
  boundObjectTypes?: string[];
  aiUsageHint?: string;
  modelKey?: string | null;
  logicSteps?: LogicFlowStepPayload[] | null;
  logicFlow?: LogicFlowSpec | null;
}

export interface FunctionAgentTraceStep {
  id?: string;
  stepId?: string;
  title?: string;
  name?: string;
  kind?: string;
  status?: string;
  summary?: string;
  reasoning?: string;
  observation?: unknown;
  output?: unknown;
  durationMs?: number;
}

export interface FunctionAgentTrace {
  status?: string;
  steps?: FunctionAgentTraceStep[];
  [key: string]: unknown;
}

export interface ExtendedFunctionTestResponse {
  output: unknown;
  ms: number;
  at: string;
  invocationId?: string;
  agentTrace?: FunctionAgentTrace | null;
  stepResults?: Record<string, unknown> | null;
  stepOutputs?: Record<string, unknown> | null;
}

export const listExtendedFunctions = (
  query: { kw: string; status: string; page: number; size: number },
  options: RequestOptions = {},
) => api.get<PageResult<ExtendedFunctionRow>>('/functions', { ...options, query: { ...options.query, ...query } });

export const getExtendedFunction = (id: string, options: RequestOptions = {}) =>
  api.get<ExtendedFunctionRow>(`/functions/${enc(id)}`, options);

export const createExtendedFunction = (body: ExtendedFunctionSave & { name: string }, options: RequestOptions = {}) =>
  api.post<FunctionSaved>('/functions', body, options);

export const saveExtendedFunction = (id: string, body: ExtendedFunctionSave, options: RequestOptions = {}) =>
  api.put<FunctionSaved>(`/functions/${enc(id)}`, body, options);

export const testExtendedFunction = (
  id: string,
  input: Record<string, unknown>,
  options: RequestOptions = {},
  version?: string,
  overrideModelKey?: string,
) =>
  api.post<ExtendedFunctionTestResponse>(
    `/functions/${enc(id)}:test`,
    { input, version, ...(overrideModelKey ? { modelKey: overrideModelKey } : {}) },
    options,
  );

// ---------- Dry-Run Edits Preview ----------

export interface DryRunEditDiffItem {
  op: string;
  operation: string;
  obj: string;
  objectType: string;
  target?: string;
  objectId?: string;
  before?: Record<string, unknown> | null;
  after?: Record<string, unknown> | null;
  values?: Record<string, unknown>;
  from?: string;
  to?: string;
  lockVersion?: number;
}

export interface DryRunEditsResult {
  edits: DryRunEditDiffItem[];
  proposedEdits: DryRunEditDiffItem[];
  rawOutput: unknown;
  invocationId?: string;
  agentTrace?: FunctionAgentTrace | null;
  ms?: number;
  simulatedOnly: boolean;
}

function normalizeDryRunEdit(raw: Record<string, unknown>): DryRunEditDiffItem {
  const op = String(raw.operation ?? raw.op ?? 'modify');
  const obj = String(raw.objectType ?? raw.obj ?? raw.object_type ?? '');
  const target =
    raw.objectId != null
      ? String(raw.objectId)
      : raw.target != null
        ? String(raw.target)
        : raw.object_id != null
          ? String(raw.object_id)
          : undefined;
  const before =
    raw.before && typeof raw.before === 'object' && !Array.isArray(raw.before)
      ? (raw.before as Record<string, unknown>)
      : null;
  const afterObj =
    raw.after && typeof raw.after === 'object' && !Array.isArray(raw.after)
      ? (raw.after as Record<string, unknown>)
      : null;
  const valuesObj =
    raw.values && typeof raw.values === 'object' && !Array.isArray(raw.values)
      ? (raw.values as Record<string, unknown>)
      : undefined;
  return {
    op,
    operation: op,
    obj,
    objectType: obj,
    target,
    objectId: target,
    before,
    after: afterObj ?? valuesObj ?? null,
    values: valuesObj,
    from: typeof raw.from === 'string' ? raw.from : undefined,
    to: typeof raw.to === 'string' ? raw.to : undefined,
    lockVersion: typeof raw.lockVersion === 'number' ? raw.lockVersion : undefined,
  };
}

function normalizeDryRunList(items: unknown[]): DryRunEditDiffItem[] {
  return items
    .filter((item): item is Record<string, unknown> => !!item && typeof item === 'object' && !Array.isArray(item))
    .map(normalizeDryRunEdit);
}

function extractEditsFromOutput(output: unknown): DryRunEditDiffItem[] {
  if (!output || typeof output !== 'object') return [];
  const obj = output as Record<string, unknown>;
  if (Array.isArray(obj.proposedEdits)) {
    return normalizeDryRunList(obj.proposedEdits);
  }
  if (Array.isArray(obj.edits)) {
    return normalizeDryRunList(obj.edits);
  }
  if (typeof obj.op === 'string' || typeof obj.operation === 'string') {
    if (typeof obj.obj === 'string' || typeof obj.objectType === 'string') {
      return [normalizeDryRunEdit(obj)];
    }
  }
  return [];
}

export async function dryRunFunctionEdits(
  fnCode: string,
  input: Record<string, unknown>,
  options: RequestOptions = {},
  version?: string,
  overrideModelKey?: string,
): Promise<DryRunEditsResult> {
  const payload = { input, version, ...(overrideModelKey ? { modelKey: overrideModelKey } : {}) };
  try {
    const res = await api.post<{
      proposedEdits?: unknown[];
      edits?: unknown[];
      output?: unknown;
      invocationId?: string;
      agentTrace?: FunctionAgentTrace | null;
      ms?: number;
    }>(
      `/functions/${enc(fnCode)}:dry-run-edits`,
      payload,
      options,
    );
    const edits = Array.isArray(res.proposedEdits)
      ? normalizeDryRunList(res.proposedEdits)
      : Array.isArray(res.edits)
        ? normalizeDryRunList(res.edits)
        : extractEditsFromOutput(res.output ?? res);
    return {
      edits,
      proposedEdits: edits,
      rawOutput: res.output ?? res,
      invocationId: res.invocationId,
      agentTrace: res.agentTrace ?? null,
      ms: res.ms,
      simulatedOnly: true,
    };
  } catch (err) {
    if (!isApiError(err) || ![404, 405].includes(err.status)) throw err;
    const tested = await api.post<ExtendedFunctionTestResponse>(
      `/functions/${enc(fnCode)}:test`,
      payload,
      options,
    );
    const edits = extractEditsFromOutput(tested.output);
    return {
      edits,
      proposedEdits: edits,
      rawOutput: tested.output,
      invocationId: tested.invocationId,
      agentTrace: tested.agentTrace ?? null,
      ms: tested.ms,
      simulatedOnly: true,
    };
  }
}

export interface ObjectTypePropertyBrief {
  api: string;
  name: string;
  type?: string;
}

export const listOntologyObjectTypesBrief = (options: RequestOptions = {}) =>
  api.get<{ items?: { id: string; name: string; api?: string; properties?: ObjectTypePropertyBrief[] }[] }>(
    '/object-types',
    { ...options, query: { ...(options.query ?? {}), page: 1, size: 100 } },
  );

export const listOntologyObjectTypeProperties = (objectTypeCode: string, options: RequestOptions = {}) =>
  api.get<{ items?: ObjectTypePropertyBrief[]; total?: number }>(
    `/object-types/${enc(objectTypeCode)}/properties`,
    { ...options, query: { ...(options.query ?? {}), page: 1, size: 200 } },
  );
