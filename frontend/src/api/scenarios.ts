import { apiClient, type PageResult } from './http';

export type ScenarioEvidence = 'state_verified' | 'contract_predicted';
export interface ScenarioStep {
  id: string;
  actionId: string;
  actionVersion?: string | null;
  objectId?: string | null;
  params: Record<string, unknown>;
  enabled?: boolean;
  dependsOn?: string[] | null;
  outcome?: string | null;
}
export interface ScenarioChange {
  objectType: string;
  objectName?: string;
  objectId: string;
  operation: string;
  fields: { field: string; name?: string; before?: unknown; after?: unknown }[];
  evidenceKind: ScenarioEvidence;
}
export interface ScenarioRelationChange {
  relationId: string;
  name?: string;
  fromType?: string;
  toType?: string;
  fromObjectId: string;
  toObjectId: string;
  operation: string;
  evidenceKind: ScenarioEvidence;
}
export interface ScenarioImpact {
  id: string;
  name: string;
  objectType?: string;
  objectId?: string;
  before?: unknown;
  after?: unknown;
  beforeStatus?: 'available' | 'unknown';
  afterStatus?: 'available' | 'unknown';
  delta?: number | string | null;
  unit?: string;
  output?: string;
  impactKind?: string;
  evidenceKind?: ScenarioEvidence;
  message?: string;
}
export interface ScenarioResult {
  baseline: { fingerprint: string; releaseVersion?: string | null; observedAt?: string };
  steps: {
    id: string; actionId: string; actionName?: string; actionVersion?: string; objectType?: string; objectId?: string;
    status: 'simulated' | 'rejected' | 'disabled'; evidenceKind?: ScenarioEvidence; message?: string;
    changes?: ScenarioChange[];
    outcome?: { name: string; result: string; unknownFields?: string[]; unchanged?: boolean } | null;
    effectCoverage?: 'modeled' | 'partial' | 'undeclared';
    humanChecks?: { name?: string; rule?: string; reason?: string }[];
    declaredEffects?: { kind?: string; note?: string; obj?: string; field?: string; target?: string }[];
    preconditionChecks?: { passed: boolean; checkedCount: number; failedItems: { name: string; reason: string }[];
      humanChecks: { name?: string; rule?: string; reason?: string }[] };
  }[];
  changes: ScenarioChange[];
  relations?: ScenarioRelationChange[];
  rules: ScenarioImpact[];
  conditions: ScenarioImpact[];
  metrics: ScenarioImpact[];
  coverageIssues?: string[];
  comparisonEvidence?: {
    objects: { objectType: string; objectId: string; exists: boolean; values: Record<string, unknown>; evidenceKind: ScenarioEvidence }[];
    relations: { relationId: string; fromType: string; toType: string; fromObjectId: string; toObjectId: string;
      exists: boolean; evidenceKind: ScenarioEvidence }[];
  };
}
export interface ScenarioBatch {
  id: string;
  scenarioId: string;
  scenarioVersion: number;
  state: 'queued' | 'running' | 'waiting_confirmation' | 'unknown' | 'blocked' | 'failed' | 'completed';
  steps: { id: string; actionId: string; objectId?: string | null; resolvedObjectId?: string; state: string; runId?: string; message?: string }[];
  createdAt: string;
}
export interface ScenarioSummary {
  id: string;
  name: string;
  version: number;
  stepCount?: number;
  updatedAt?: string;
}
export interface Scenario extends ScenarioSummary {
  steps: ScenarioStep[];
  result?: ScenarioResult | null;
  lastBatch?: ScenarioBatch | null;
  canEdit?: boolean;
  canExecute?: boolean;
  importIssues?: { stepId: string; reason: string }[];
}
export type ScenarioSource = { name: string } & ({ step: ScenarioStep } | { taskId: string } | { turnId: string; evidenceIndex?: number });
export interface ScenarioComparison {
  leftResult: ScenarioResult;
  rightResult?: ScenarioResult | null;
  leftVersion?: number;
  rightVersion?: number | null;
  leftCanExecute?: boolean;
  rightCanExecute?: boolean;
  baselineChanged: boolean;
  leftBaselineChanged: boolean;
  rightBaselineChanged?: boolean;
}

const api = apiClient('qa');
const path = (id: string) => `/scenarios/${encodeURIComponent(id)}`;
const batchPath = (id: string, batchId: string) => `${path(id)}/batches/${encodeURIComponent(batchId)}`;
export const isScenarioReal = api.isReal;
export const previewScenario = (steps: ScenarioStep[], rightId?: string, source?: { turnId: string; evidenceIndex?: number } | { taskId: string }) =>
  api.post<{ steps: ScenarioStep[]; leftResult: ScenarioResult; rightResult?: ScenarioResult | null; rightName?: string; importIssues: Scenario['importIssues'] }>(
    '/scenarios:preview', { steps, rightId, source });
export const listScenarios = (page = 1, signal?: AbortSignal) =>
  api.get<PageResult<ScenarioSummary>>('/scenarios', { query: { page, size: 30 }, signal });
export const getScenario = (id: string, signal?: AbortSignal) =>
  api.get<Scenario>(path(id), { signal });
export const createScenario = (body: { name: string; steps: ScenarioStep[] }) => api.post<Scenario>('/scenarios', body);
export const updateScenario = (id: string, body: { expectedVersion: number; name: string; steps: ScenarioStep[] }) =>
  api.patch<Scenario>(path(id), body);
export const cloneScenario = (id: string, name: string, expectedVersion: number) =>
  api.post<Scenario>(`${path(id)}:clone`, { name, expectedVersion });
export const recalculateScenario = (id: string, expectedVersion: number) =>
  api.post<Scenario>(`${path(id)}:recalculate`, { expectedVersion });
export const compareScenarios = (leftId: string, rightId?: string) =>
  api.post<ScenarioComparison>('/scenarios:compare', { leftId, rightId });
export const submitScenario = (id: string, expectedVersion: number, key: string, baselineFingerprint?: string) =>
  api.post<ScenarioBatch>(`${path(id)}:submit`, { expectedVersion, baselineFingerprint }, { headers: { 'Idempotency-Key': key } });
export const getScenarioBatch = (id: string, batchId: string, signal?: AbortSignal) =>
  api.get<ScenarioBatch>(batchPath(id, batchId), { signal });
export const continueScenarioBatch = (id: string, batchId: string) =>
  api.post<ScenarioBatch>(`${batchPath(id, batchId)}:continue`, {});
export const importScenario = (body: { name?: string; scenarioId?: string; expectedVersion?: number } & ({ taskId: string } | { turnId: string; evidenceIndex?: number })) =>
  api.post<Scenario>('taskId' in body ? '/scenarios:from-goal' : '/scenarios:from-turn', body);
