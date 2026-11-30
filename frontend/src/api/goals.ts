import { apiClient, currentApiContext, type PageResult } from './http';
import type { ReadTask } from './qaTasks';

export interface Criterion { conditionId?:string; conditionVersion?:number }

export interface Criterion { kind: string; objectType?: string; objectId?: string; field?: string; metric?: string; version?: string; sysCode?: string; opCode?: string; inputs?: Record<string, unknown>; extractPath?: unknown[]; op?: string; expected?: unknown; measure?: string; query?: Record<string, unknown>; match?: Record<string, unknown>; children?: Criterion[]; durationSeconds?: number; intervalSeconds?: number; maxGapSeconds?:number; assetIds?: string[]; outcome?: string; assignee?: string | null }
export interface Scope { objectType: string; objectIds?: string[]; collection?: { id: string; version: number } | null; dynamic?: boolean }
export interface OfficeRequirement { outcome: 'assigned'|'closed'; assignee?:string|null }
export interface GoalInput { officeRequirement?:OfficeRequirement|null; goal: string; mode: 'plan' | 'auto'; deliverable: 'business' | 'report'; scope: Scope[]; acceptance?: Criterion | null; deadline?: string | null }
export interface Runtime { waitReason?:string; officeRequirement?:OfficeRequirement|null; domain: string; mode: 'plan' | 'auto'; deliverable: string; phase: string; scope: Scope[]; suggestedScope?: Scope[]; suggestedScopeLabels?: Record<string, Record<string, string>>; pendingScope?: Scope[]; pendingScopeLabels?: Record<string, Record<string, string>>; acceptance?: Criterion; acceptanceLabels?: Record<string,string>; question?: string; questionKind?: string; planHash?: string; deadline: string; plan?: { summary: string; steps: { id: string; name: string; tool: string; arguments: Record<string, unknown>; dependsOn: string[] }[] }; done?: Record<string, string>; lastAcceptance?: AcceptanceResult; planVerification?: Criterion[]; resourceStatus?: Record<string, unknown>; waiting?: { planStepId?:string; resources: { kind: string; id: string }[] }; cancelRequested?: boolean }
export interface AcceptanceResult { kind: string; status: string; actual?: unknown; expected?: unknown; reason?: string; children?: AcceptanceResult[]; evidence?: Record<string, unknown>; nextCheckAt?: string; elapsedSeconds?: number; requiredSeconds?: number; completedAt?:string|null }
export interface WorldState { status:string; invalidated?:boolean; eventRevision?:number; observedAt?:string; facts:{path:string;kind?:string;truth:'true'|'false'|'unknown';actual?:unknown;expected?:unknown;reason?:string}[]; gaps:{path:string;need:string;reason?:string}[]; changes:{path:string;before:unknown;after:unknown}[]; meaning:string; verification?:AcceptanceResult }
export interface Runtime { dataPollIntervalSeconds?: number | null; worldVersion?:number; world?:WorldState; eventRevision?:number; authorization?:string }
export interface Runtime { engineeringNeeds?: import('./qa').QaEngineeringNeed[]; adaptationAttempts?: number }
export interface PlanValidationChange {
  objectType: string;
  objectId: string;
  field: string;
  before: unknown;
  after: unknown;
}
export interface PlanValidation {
  status: 'valid' | 'conditional' | 'invalid' | 'unverifiable' | 'unsupported' | 'timeout';
  engine: string;
  observedAt: string;
  planHash?: string;
  issues: { stepId?: string; code: string; message: string }[];
  steps: { id: string; status: string; changes?: PlanValidationChange[] }[];
  predictedGoal?: boolean;
  hypothetical: boolean;
  assumptions?: string[];
  goalGuaranteedWithinModel?: boolean;
  scenarios?: { outcomes: { stepId: string; name: string; result: string; reachable?: boolean }[]; blockedSteps?: string[]; status: string; predictedGoal?: boolean; issues?: { message: string }[] }[];
  timeline?: { temporal?: boolean; schedule?: { id: string; earliestStartSeconds: number; latestFinishSeconds: number | null }[]; holdSeconds?: number; deadlineRisks?: { stepId?: string; message: string }[] };
}
export interface Runtime { waitReason?:string; planValidation?: PlanValidation }
export interface RequiredWork { id:string; requestText:string; kind:'metrics'|'functions'|'automations'; resourceId:string; version:string|number; inputConstraints?:Record<string,unknown>; name?:string }
export interface Runtime { waitReason?:string; requirementContractVersion?:number; requirementsLocked?:boolean; requiredWork?:RequiredWork[]; requiredWorkState?:{id:string;name:string;status:string;evidenceStepId?:string|null;resource?:{kind:string;id:string}|null}[] }
export interface GoalInput { requiredWork?:RequiredWork[]|null }
export interface OperationInspection { applicable:boolean; alreadySatisfied?:boolean; checks:{failed:{name:string;fail:string}[]}; expectedChanges:{field?:string;criterion?:Criterion;before:unknown;after:unknown}[]; unmodelledEffects?:{reason:string}[]; observedAt:string; hypothetical:boolean; coverage:string }
export interface Profile { domain: string; enabled: boolean; version: number; definition: { actions?: string[]; automations?: string[]; rules?: string[]; writableObjects?: string[]; explicitlyConfigured?: boolean; autoWriteAllowed?: boolean } }
export interface Status { ready: boolean; enabled: boolean; canConfigure: boolean; profile: Profile | null; runtime: { ready: boolean; online: boolean; paused: boolean } | null }
export interface TriggerInput {
  kind?: 'event' | 'schedule';
  name: string;
  enabled: boolean;
  eventType?: string | null;
  cron?: string | null;
  timezone?: string;
  catchupMinutes?: number;
  overlap?: 'skip' | 'allow';
  deadlineMinutes?: number | null;
  filters?: Record<string, unknown>;
  watchFields?: string[];
  businessKey?: string;
  template: GoalInput;
  expectedVersion?: number;
}
export interface Trigger {
  id: string;
  name: string;
  kind?: 'event' | 'schedule';
  enabled: boolean;
  version: number;
  eventType: string;
  nextRunAt?: string | null;
  definition: TriggerInput;
  lastError?: string;
  retired: boolean;
}
export interface Candidate { kind: string; id: string; name: string; version?: string | number }
export interface Candidates { items: Candidate[]; nextCursor?: string | null; complete: boolean }
const api = apiClient('qa'), ontology = apiClient('static');
const options = () => { const c = currentApiContext(); return { headers: { 'X-Ontology-Id': c.ontologyId ?? '', 'X-Data-Purpose': c.dataPurpose ?? '' }, readonlyParams: false, query: { ver: c.ver, previewAs: c.previewAs } }; };
const keyed = (key: string) => { const o = options(); return { ...o, headers: { ...o.headers, 'Idempotency-Key': key } }; };
const query = (values: Record<string, unknown>) => { const o = options(); return { ...o, query: { ...o.query, ...values } }; };
export const status = () => api.get<Status>('/goals/status', options());
export const configure = (body: Record<string, unknown>) => api.put<Profile>('/goals/profile', body, options());
export const list = (page = 1, requestKey?:string) => api.get<PageResult<ReadTask>>('/goals', query({ page,requestKey }));
export const detail = (id: string) => api.get<ReadTask>(`/goals/${encodeURIComponent(id)}`, options());
export const world = (id:string) => api.get<WorldState>(`/goals/${encodeURIComponent(id)}/world`, options());
export const inspectStep = (id:string,step:string) => api.get<OperationInspection>(`/goals/${encodeURIComponent(id)}/plan-steps/${encodeURIComponent(step)}/inspection`,options());
export const validatePlan = (id: string) => api.get<PlanValidation>(`/goals/${encodeURIComponent(id)}/plan-validation`, options());
export const submitted = (key:string) => api.get<{found:boolean;task:ReadTask|null}>(`/goals/requests/${encodeURIComponent(key)}`,options());
export const create = (body: GoalInput, key: string) => api.post<ReadTask>('/goals', body, keyed(key));
export const approve = (run: ReadTask) => api.post<ReadTask>(`/goals/${encodeURIComponent(run.id)}:approve`, { expectedVersion: run.version, planHash: run.goalRuntime?.planHash }, options());
export const answer = (run: ReadTask, text: string) => api.post<ReadTask>(`/goals/${encodeURIComponent(run.id)}:answer`, { expectedVersion: run.version, text }, options());
export const replan = (run: ReadTask) => api.post<ReadTask>(`/goals/${encodeURIComponent(run.id)}:replan`, { expectedVersion: run.version }, options());
export const revise = (run: ReadTask, body: GoalInput) => {
  const keepScope = JSON.stringify(body.scope) === JSON.stringify(run.goalRuntime?.scope);
  const scope = keepScope ? [] : body.scope.map(item => item.collection && !item.dynamic && item.objectIds?.length
    ? { objectType: item.objectType, objectIds: item.objectIds }
    : item);
  return api.post<ReadTask>(`/goals/${encodeURIComponent(run.id)}:revise`, {
    ...body, scope, ...(keepScope ? { keepScope: true } : {}),
    acceptance: body.goal === run.goal ? body.acceptance : null, expectedVersion: run.version,
  }, options());
};
export const steps = (id: string, before?: number) => api.get<{ items: ReadTask['steps']; nextCursor: number | null }>(`/goals/${encodeURIComponent(id)}/steps`, query({ before }));
export const resources = (kind?: string, search = '', cursor?: string) => ontology.get<Candidates>('/meta/resources', query({ kind, q: search, cursor }));
export const definition = (kind: string, id: string, path?: string, offset = 0) => ontology.get<Record<string, unknown>>(`/meta/resources/${kind}/${encodeURIComponent(id)}`, query({ path, offset }));
export const triggers = (page = 1, retired=false) => api.get<PageResult<Trigger>>('/goals/triggers', query({ page, retired }));
export const saveTrigger = (body: TriggerInput, key: string, id?: string) => id ? api.put<Trigger>(`/goals/triggers/${encodeURIComponent(id)}`, body, options()) : api.post<Trigger>('/goals/triggers', body, keyed(key));
export const deleteTrigger = (row: Trigger) => api.delete(`/goals/triggers/${encodeURIComponent(row.id)}`, query({ expectedVersion: row.version }));
export const scopeOptions = (objectType: string, q = '', page = 1) => api.get<{ items: { id: string; name: string }[]; nextPage: number | null }>('/goals/scope-options', query({ objectType, q, page }));
export const eventSchema = (id: string) => api.get<{ object: string; fields: Record<string, string>; native: boolean; fieldLabels?:Record<string,string>; fieldOptions?:Record<string,{value:string;label:string}[]> }>(`/goals/event-schema/${encodeURIComponent(id)}`, options());
export const triggerReceipts = (id: string, page = 1) => api.get<{ items: Record<string, unknown>[]; total: number; page: number; size: number }>(`/goals/triggers/${encodeURIComponent(id)}/receipts`, query({ page }));

export const retryTriggerReceipt = (id:string, receipt:number) => api.post(`/goals/triggers/${encodeURIComponent(id)}/receipts/${receipt}:retry`, {}, options());
export const runTriggerNow = (id: string, key: string) => api.post<{ id: number; state: string; error?: string | null; taskId?: string | null }>(`/goals/triggers/${encodeURIComponent(id)}:run-now`, {}, keyed(key));
