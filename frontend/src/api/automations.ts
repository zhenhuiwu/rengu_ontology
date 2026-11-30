import { apiClient, type PageResult } from './http';
import type { ActionRunDetailDto } from './dynamic';
import type { FunctionSchema, FunctionRuntimeMode } from './functions';

export type ValueType = 'string' | 'integer' | 'number' | 'boolean' | 'object' | 'array';
export interface AutomationInput { api: string; name: string; type: ValueType; required: boolean }
export interface AutomationBinding { source: 'literal' | 'input' | 'step' | 'context'; value?: unknown; path?: string }
export interface AutomationCondition { left: AutomationBinding; op: 'eq' | 'ne' | 'gt' | 'gte' | 'lt' | 'lte' | 'in' | 'notIn' | 'isNull' | 'notNull'; right?: AutomationBinding | null }
export interface AutomationActionCall { target: string; version: string; objectId: AutomationBinding; params: Record<string, AutomationBinding> }
export interface AutomationWorkflowCall { target: string; version: number; inputs: Record<string, AutomationBinding> }
export interface AutomationApproval { assigneeId: string; timeoutSeconds: number; escalateTo?: string | null }
export interface AutomationApprovalState { assigneeId: string; dueAt: string; escalatedAt?: string | null; canDecide: boolean }
export type AutomationApprovalDecision = 'approve' | 'reject';
export interface AutomationStep {
  id: string; name: string; kind: 'action' | 'function' | 'fetch' | 'emit' | 'branch' | 'approval' | 'parallel' | 'foreach' | 'repeat'; target?: string; version?: string;
  objectId?: AutomationBinding | null; params: Record<string, AutomationBinding>; condition?: AutomationCondition | null;
  next?: string | null; otherwise?: string | null; compensation?: AutomationActionCall | null;
  calls?: AutomationWorkflowCall[]; items?: AutomationBinding | null;
  collection?: { id: string; version: number } | null; repeatCount?: number; concurrency?: number;
  approval?: AutomationApproval | null;
}
export interface AutomationPlan { inputs: AutomationInput[]; steps: AutomationStep[]; failure: 'stop' | 'compensate'; validitySeconds: number }
export interface WorkflowRuleBinding { enabled: boolean; id: string; version: number; inputs: Record<string, AutomationBinding> }
export interface AutomationSummary { id: string; name: string; version: number; lockVersion: number; enabled: boolean; stepCount: number; updatedAt: string }
export interface AutomationDefinition extends AutomationSummary { definition: AutomationPlan }
export interface AutomationRunSummary { id: string; automationId: string; name: string; version: number; state: string; phase: 'forward' | 'compensation'; cursor?: string | null; startedAt: string; finishedAt?: string | null; errorCode?: string | null; errorMessage?: string | null }
export interface AutomationStepRun { id: string; phase: 'forward' | 'compensation'; name: string; kind: string; state: string; attempts: number; inputs?: unknown; result?: unknown; history: unknown[]; jobId?: string | null; action?: ActionRunDetailDto | null; approval?: AutomationApprovalState | null; errorCode?: string | null; errorMessage?: string | null }
export interface AutomationRun extends AutomationRunSummary { origin?: { kind?: string; parentRunId?: string; ruleId?: string; eventId?: string; alertId?: string }; inputs: Record<string, unknown>; definition: AutomationPlan; steps: AutomationStepRun[] }
export interface AutomationParam { api?: string; name: string; type: string; required?: boolean; enum?: unknown[]; objectType?: string }
export interface AutomationAction { id: string; name: string; api?: string; version: string; object?: string; defaultObjectId?: string; status?: string; params: AutomationParam[]; policy?: { mode?: string } }
export interface AutomationFunction { id: string; name: string; title?: string; version: string | null; runtimeMode?: FunctionRuntimeMode; resourceLabels?: string[]; inputs: AutomationParam[]; outputs: AutomationParam[]; inputSchema?: FunctionSchema | null; outputSchema?: FunctionSchema | null }
export interface AutomationMeta { objects: { id: string; name: string; api?: string }[]; actions: AutomationAction[]; functions: AutomationFunction[]; approvers?: { id: string; name: string }[]; contextPaths?: { value: string; label: string }[]; omitted?: string[] }

const api = apiClient('dynamic');
const enc = encodeURIComponent;
export const listAutomations = (query: { page: number; size: number; kw?: string }) => api.get<PageResult<AutomationSummary>>('/automations', { query });
export const getAutomation = (id: string) => api.get<AutomationDefinition>(`/automations/${enc(id)}`);
export const getAutomationMeta = () => api.get<AutomationMeta>('/automations/meta');
export const createAutomation = (body: { code: string; name: string; enabled: boolean; definition: AutomationPlan }) => api.post<AutomationDefinition>('/automations', body);
export const saveAutomation = (id: string, body: { name: string; enabled: boolean; definition: AutomationPlan; lockVersion: number }) => api.put<AutomationDefinition>(`/automations/${enc(id)}`, body);
export const listAutomationRuns = (query: { page: number; size: number; automationId?: string; state?: string; assignedToMe?: boolean }) => api.get<PageResult<AutomationRunSummary>>('/automation-runs', { query });
export const getAutomationRun = (id: string) => api.get<AutomationRun>(`/automation-runs/${enc(id)}`);
export const startAutomation = (id: string, version: number, inputs: Record<string, unknown>, key: string) => api.post<AutomationRun>(`/automations/${enc(id)}:start`, { version, inputs }, { headers: { 'Idempotency-Key': key } });
export const controlAutomationRun = (id: string, operation: 'resume' | 'retry-step' | 'compensate' | 'cancel') => api.post<AutomationRun>(`/automation-runs/${enc(id)}:${operation}`, {});
export const automationActionControl = (id: string, operation: 'confirm-action' | 'query-action' | 'restore-effects', step: string, phase: string) => api.post<AutomationRun>(`/automation-runs/${enc(id)}:${operation}`, { step, phase });
export const decideAutomationApproval = (id: string, stepId: string, decision: AutomationApprovalDecision, comment?: string) =>
  api.post<AutomationRun>(`/automation-runs/${enc(id)}:decide-approval`, { stepId, decision, comment });
