import { apiClient, type RequestOptions } from './http';
import type { QaEvalQ, QaEvalQList } from './qa';

export interface EvalPredicate { field: string; op: '=' | '!=' | '>' | '>=' | '<' | '<=' | 'in' | 'not in' | 'is null' | 'is not null'; value: unknown }
export interface EvalResult { rows: Record<string, unknown>[]; mode?: 'ordered' | 'set'; absoluteTolerance?: number; relativeTolerance?: number; order?: { field: string; direction: 'asc' | 'desc' }[] }
export interface EvalScenarioTurn { question: string; expectedPlan: ExpectedPlan | string }
export interface ExpectedPlan { schemaVersion: 2; metric?: string | null; dims: string[]; timeRange: { field?: string | null; start?: string | null; end?: string | null } | null; filters: EvalPredicate[]; filterMode: 'exact' | 'contains'; action?: string | null; target?: { objKind: string; objId: string } | null; params?: Record<string, unknown> | null; scenario: (string | EvalScenarioTurn)[]; result?: EvalResult | string | null; expectedSql?: string | null; allowClarify?: { term: string; options: string[] }; refuse?: { code: string; reason: string } }
export interface EvalExpectation { id: string; question: string; group?: string | null; expectedPlan: Record<string, unknown> | null; resultJson?: string | null; scenarioExpectedJson?: (string | null)[]; baseDigest: string }
export interface EvalMeta { metrics: { key: string; code: string; name: string }[]; dims: string[]; groups: string[]; actions: { id: string; name: string; targetKind?: string; params: { api: string; name: string; type: string; required: boolean }[] }[] }
const api = apiClient('qa');
const enc = encodeURIComponent;
type Options = Omit<RequestOptions, 'method' | 'body'>;
export const listEvalExpectations = (query: { group?: string; last?: string; kw?: string; page: number; size: number }, options: Options = {}) => api.get<QaEvalQList>('/tuning/eval/expectations', { ...options, query: { ...options.query, ...query } });
export const getEvalExpectationMeta = (options: Options = {}) => api.get<EvalMeta>('/tuning/eval/expectations/meta', options);
export const getEvalExpectation = (id: string, options: Options = {}) => api.get<EvalExpectation>(`/tuning/eval/questions/${enc(id)}/expectation`, options);
export const saveEvalExpectation = (id: string, expectedPlan: ExpectedPlan, baseDigest: string, options: Options = {}) => api.put<QaEvalQ>(`/tuning/eval/questions/${enc(id)}/expectation`, { expectedPlan, baseDigest }, options);
export const createEvalQuestion = (question: string, group: string | undefined, expectedPlan: ExpectedPlan, options: Options = {}) => api.post<QaEvalQ>('/tuning/eval/questions', { question, group: group || null, expectedPlan }, options);
export interface EvalGateConfig { enabled: boolean; questionIds: string[]; minPassRate: number; maxAgeHours: number; userId?: string }
export interface EvalGate { config: EvalGateConfig; baseDigest: string; quality: { enabled: boolean; passed: boolean; code: string; message: string; runId?: string } }
export interface EvalTurns { id: string; cases: { questionId: string; sessionId: string; turns: { turnId: string | null; index: number; status: string; code: string; message: string; answer: Record<string, unknown> | null }[] }[]; snapshot: Record<string, string | null>; control: { selectedOnly: boolean; queueJobId: number | null; cliCommand: string } }
export const getEvalGate = (options: Options = {}) => api.get<EvalGate>('/tuning/eval/gate', options);
export const saveEvalGate = (config: EvalGateConfig, baseDigest: string, options: Options = {}) => api.put<EvalGate>('/tuning/eval/gate', { enabled: config.enabled, questionIds: config.questionIds, minPassRate: config.minPassRate, maxAgeHours: config.maxAgeHours, baseDigest }, options);
export const startEvalGate = (options: Options = {}, selectedOnly = false) => api.post<{id: string; queueJobId: number; selectedOnly: boolean}>('/tuning/eval/gate/run', { selectedOnly }, options);
export const cancelEvalRun = (id: string, options: Options = {}) => api.post(`/tuning/eval/runs/${enc(id)}/cancel`, {}, options);
export const resumeEvalRun = (id: string, options: Options = {}) => api.post(`/tuning/eval/runs/${enc(id)}/resume`, {}, options);
export const getEvalTurns = (id: string, options: Options = {}) => api.get<EvalTurns>(`/tuning/eval/runs/${enc(id)}/turns`, options);
