/** Function data is always explicit real API data; mock mode never calls these methods. */
import { apiClient, type PageResult, type RequestOptions } from './http';

export interface FnParam { name: string; type: string; objType?: string; desc: string }
export interface FunctionSchema { type: 'object' | 'array' | 'string' | 'integer' | 'number' | 'boolean' | 'null'; description?: string; properties?: Record<string, FunctionSchema>; required?: string[]; additionalProperties?: false; items?: FunctionSchema; enum?: unknown[] }
export type FunctionRuntimeMode = 'local' | 'llm' | 'remote_http' | 'remote_job';
export interface RemoteFunctionSpec { targetKey: string; revision: string; inputSchema?: FunctionSchema; outputSchema?: FunctionSchema; bindingDigest?: string; jobTimeoutS?: number; resourceLabels?: string[] }
export interface LlmContextBinding {
  key: string; kind: 'object' | 'links' | 'query'; objectType: string;
  idParam?: string; linkType?: string; direction?: 'both' | 'forward' | 'reverse';
  kwParam?: string; filters?: Record<string, unknown>; properties?: string[]; limit?: number;
}
export interface LlmFunctionSpec {
  modelUsage: 'qa' | 'ontology'; temperature: number; systemPrompt: string;
  inputSchema: FunctionSchema; outputSchema: FunctionSchema; contextBindings: LlmContextBinding[];
}
export interface RemoteFunctionTarget { key: string; label: string; revision: string; timeoutS: number; mode?: 'remote_http' | 'remote_job'; resourceLabels?: string[]; jobTimeoutS?: number; inputSchema: FunctionSchema; outputSchema: FunctionSchema }
export interface FnVersion { ver: string; time: string; author: string; note: string; status: '当前' | '历史' | '变更中'; cr?: string }
export interface FunctionRow {
  id: string; name: string; title: string; runtime: string; version: string; status: '已发布' | '草稿' | '已停用';
  owner: string; updatedAt: string; timeoutS: number; desc: string; code: string;
  runtimeMode?: FunctionRuntimeMode; remote?: RemoteFunctionSpec | null; llm?: LlmFunctionSpec | null;
  inputs: FnParam[]; output: FnParam; usedBy: { kind: string; name: string }[];
  sampleIn: Record<string, unknown>; sampleOut: unknown; avgMs: number; calls7d: number; lockVersion: number;
  calls7dIncomplete?: boolean;
  pending?: { cr: string; crLockVersion: number; status: string; isNew: boolean; at: string; author: string; note: string; definition: Partial<FunctionRow> };
}
export interface FunctionSave {
  title: string; desc: string; timeoutS: number; code: string; lockVersion?: number;
  runtimeMode?: FunctionRuntimeMode; remote?: RemoteFunctionSpec | null; llm?: LlmFunctionSpec | null; jobTimeoutS?: number;
  inputDescriptions?: { name: string; desc: string }[]; outputDescription?: string;
  sampleIn?: Record<string, unknown>; sampleOut?: unknown;
  crId?: string; crLockVersion?: number; changeTitle?: string; reason?: string;
}
export interface FunctionSaved { id: string; crId: string; crLockVersion: number; status: '已发布'; ver: string }
export interface FunctionInvocation {
  id: string; invocationId: string; functionId: string; version: string; runtimeMode: string;
  kind: string; origin: Record<string, string>; actor: string | null;
  status: 'running' | 'succeeded' | 'failed' | 'unknown'; startedAt: string; finishedAt: string | null;
  elapsedMs: number | null; callCount: number; successCount: number; failureCount: number; countFinal: boolean;
  inputSummary: Record<string, unknown>; resultSummary: Record<string, unknown> | null; errorCode: string | null;
}
const api = apiClient('static');
const path = (id: string, suffix = '') => `/functions/${encodeURIComponent(id)}${suffix}`;
export const listFunctions = (query: { kw: string; status: string; page: number; size: number }, options: RequestOptions) => api.get<PageResult<FunctionRow>>('/functions', { ...options, query: { ...options.query, ...query } });
export const getFunction = (id: string, options: RequestOptions) => api.get<FunctionRow>(path(id), options);
export const functionVersions = (id: string, options: RequestOptions) => api.get<PageResult<FnVersion>>(path(id, '/versions'), options);
export const functionInvocations = (id: string, query: { page: number; size: number; kind?: string; status?: string }, options: RequestOptions) => api.get<PageResult<FunctionInvocation>>(path(id, '/invocations'), { ...options, query: { ...options.query, ...query } });
export const createFunction = (body: FunctionSave & { name: string }, options: RequestOptions) => api.post<FunctionSaved>('/functions', body, options);
export const saveFunction = (id: string, body: FunctionSave, options: RequestOptions) => api.put<FunctionSaved>(path(id), body, options);
export const rollbackFunction = (id: string, body: Pick<FunctionSave, 'lockVersion' | 'crId' | 'crLockVersion' | 'changeTitle' | 'reason'> & { toVersion: string }, options: RequestOptions) => api.post<FunctionSaved>(path(id, ':rollback'), body, options);
export const testFunction = (id: string, input: Record<string, unknown>, options: RequestOptions, version?: string) => api.post<{ output: unknown; ms: number; at: string }>(path(id, ':test'), { input, version }, options);
export const functionTargets = (options: RequestOptions) => api.get<{ items: RemoteFunctionTarget[] }>('/function-targets', options);

export type FunctionJobStatus = 'queued' | 'submitting' | 'running' | 'cancel_requested' | 'succeeded' | 'failed' | 'cancelled' | 'unknown';
export type FunctionJobOperation = 'query' | 'cancel' | 'resume';
export interface FunctionJob {
  lockVersion?:number; controlEvidence?:{lastQuery?:{at:string;status:string;requestId:string;revision:string;jobId:string|null};review?:{outcome:string;by:string;at:string;note:string}};
  id: string; functionId: string; version: string; runtimeMode: 'remote_job'; targetKey: string; revision: string; resourceLabels: string[];
  status: FunctionJobStatus; remoteJobId: string | null; invocationId: string; progress: number | null; result?: unknown; resultUnavailable?: string | null;
  errorCode: string | null; errorMessage: string | null; startedAt: string; finishedAt: string | null; deadlineAt: string;
  allowedOperations: FunctionJobOperation[];
}
export const submitFunctionJob = (id: string, body: { input: Record<string, unknown>; version: string; kind: 'test' | 'api' }, key: string, options: RequestOptions) => api.post<FunctionJob>(path(id, '/jobs'), body, { ...options, headers: { ...options.headers, 'Idempotency-Key': key } });
export const listFunctionJobs = (id: string, query: { page: number; size: number; status?: string }, options: RequestOptions) => api.get<PageResult<FunctionJob>>(path(id, '/jobs'), { ...options, query: { ...options.query, ...query } });
export const getFunctionJob = (id: string, options: RequestOptions) => api.get<FunctionJob>(`/function-jobs/${encodeURIComponent(id)}`, options);
export const lookupFunctionJob = (id: string, requestKey: string, options: RequestOptions) => api.post<{ job: FunctionJob | null }>(path(id, '/jobs:lookup'), { requestKey }, options);
export const controlFunctionJob = (id: string, operation: FunctionJobOperation, options: RequestOptions) => api.post<FunctionJob>(`/function-jobs/${encodeURIComponent(id)}:${operation}`, {}, options);
export const reviewFunctionJobNotAccepted=(job:FunctionJob,note:string,options:RequestOptions)=>api.post<FunctionJob>(`/function-jobs/${encodeURIComponent(job.id)}:confirm-not-accepted`,{expectedVersion:job.lockVersion,confirmedNotAccepted:true,note},options);
