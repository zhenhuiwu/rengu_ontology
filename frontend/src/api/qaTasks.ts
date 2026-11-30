import { apiClient, currentApiContext, type PageResult } from './http';
import type { ActionReview, DeclaredEdit } from '@/pages/ops/actionReview';
import type { Runtime } from './goals';

export type QaTaskType = 'relationship-integrity-v1' | 'goal-agent-v1';
export type ReadTaskState = 'queued' | 'running' | 'waiting_input' | 'blocked' | 'budget_exhausted' | 'completed' | 'failed' | 'cancelled' | 'paused' | 'waiting_confirmation' | 'waiting_action' | 'unknown';
export interface ReadTaskResult {
  summary?: string | { status?: string; [key: string]: unknown };
  findings?: { code: string; severity: string; count: number; sampleIds?: string[]; message: string }[];
  warnings?: { code: string; message: string }[];
  sources?: Record<string, unknown>[];
  sourceRead?: Record<string, unknown>;
  consistency?: Record<string, unknown>;
  [key: string]: unknown;
}
export interface ReadTask {
  officeGoal?: import('./office').OfficeGoal | null;
  goalRuntime?: Runtime | null; olderStepsCursor?: number | null; nextWakeAt?: string | null;
  id: string; version: number; goal: string; relationId: string | null; readMode: 'current'; state: ReadTaskState;
  taskType?: QaTaskType; goalRevision?: number; allowActions?: boolean;
  actionSuggestions?: boolean; readOnlyConstraint?: boolean; conversationId?: string | null;
  qualityGoal?: { relationIds: string[]; requireClean: boolean; requireStreaming: boolean; timeBudgetMinutes?: number } | null;
  origin?: { kind: string; triggerId?: string; eventId?: string } | null;
  acceptance?: { status: string; criteria: { id: string; description: string; status: string; reason: string; evidenceStepIds: string[] }[]; unresolved: string[] } | null;
  acceptedMessageIds?: string[];
  messages?: { id: string; role: 'user' | 'assistant'; mode: string; text: string; at: string; goalRevision: number; replyTo?: string }[];
  revisions?: { revision: number; goal: string; at: string; id?: string }[];
  question: { id: string; field: 'relationId' | 'text'; text: string; options?: (string | { id: string; label: string })[] } | null;
  steps: { id: string; name: string; operation?: string; params?: Record<string, unknown>; goalRevision?: number; state: string; attempts: number; result: ReadTaskResult | null; errorCode: string | null; errorMessage: string | null }[];
  conclusion: ReadTaskResult | null;
  budget: { limit: number; used: number; remaining: number; expiresAt: string | null; windowSeconds?: number;
    totalReads?: number; modelTotal?: number; toolTotal?: number; throttleKind?: 'read' | 'model' | 'tool' | null;
    nextAvailableAt?: string | null; durationMinutes?: number;
    modelLimit?: number; modelUsed?: number; modelRemaining?: number; toolLimit?: number; toolUsed?: number; toolRemaining?: number };
  pendingAction?: TaskActionProposal | null;
  suggestedAction?: TaskActionProposal | null;
  actionRun?: { runId: string; status: string; receipt?: TaskActionReceipt | null } | null;
  verificationOutcome?: { status?: string; outcome?: string; message?: string; sourceRead?: Record<string, unknown>; [key: string]: unknown } | null;
  error: { code: string; message: string } | null;
  evidenceUnavailable: string | null; createdAt: string; updatedAt: string;
}
export interface TaskActionReceipt extends ActionReview {
  extRef?: string | null; reconcile?: string | null; unknownReason?: string | null; failReason?: string | null;
  dispatchPhase?: 'queued' | 'claimed' | null; localEffectsState?: string | null; localEffectsError?: string | null;
}
export interface TaskActionProposal {
  proposalId: string; digest: string; goalRevision: number; operationKey: string;
  action?: ActionReview & { name?: string; desc?: string; conds?: { name?: string; expr?: string }[];
    writeback?: { edits?: DeclaredEdit[]; effects?: DeclaredEdit[] } };
  input: { actionType: string; objKind: string; objId: string; params: Record<string, unknown>; expectedTypeVersion: string };
  verification: { objectType: string; objectId: string; conditions: { field: string; equals: string | number | boolean | null }[] };
  reason: string; evidenceStepIds: string[]; executionBlockedReason?: string | null;
}
export interface TaskConfirmation { expectedVersion: number; proposalId: string; digest: string }
export interface TaskCandidateChoice { taskId: string; expectedTaskVersion: number; questionId: string; label: string }

const api = apiClient('qa');
function options() {
  const context = currentApiContext();
  return { headers: { 'X-Ontology-Id': context.ontologyId ?? '', 'X-Data-Purpose': context.dataPurpose ?? '' },
    readonlyParams: false, query: { ver: context.ver, previewAs: context.previewAs } };
}
export const readTasksReal = () => api.isReal();
export const listReadTasks = (page = 1, requestKey?: string) => {
  const request = options();
  return api.get<PageResult<ReadTask>>('/tasks', { ...request, query: { ...request.query, page, size: 10, requestKey } });
};
export const getReadTask = (id: string) => api.get<ReadTask>(`/tasks/${encodeURIComponent(id)}`, options());
export const createReadTask = (body: { goal: string; relationId?: string; readMode: 'current'; taskType?: QaTaskType; allowActions?: boolean }, requestKey: string) => {
  const request = options();
  return api.post<ReadTask>('/tasks', body, { ...request, headers: { ...request.headers, 'Idempotency-Key': requestKey } });
};
export const inputReadTask = (id: string, body: { expectedVersion: number; questionId: string; relationId?: string; text?: string; clientMessageId?: string }) =>
  api.post<ReadTask>(`/tasks/${encodeURIComponent(id)}:input`, body, options());
export const resumeReadTask = (id: string, expectedVersion: number) =>
  api.post<ReadTask>(`/tasks/${encodeURIComponent(id)}:resume`, { expectedVersion }, options());
export const cancelReadTask = (id: string, expectedVersion: number) =>
  api.post<ReadTask>(`/tasks/${encodeURIComponent(id)}:cancel`, { expectedVersion }, options());
export const pauseReadTask = (id: string, expectedVersion: number) =>
  api.post<ReadTask>(`/tasks/${encodeURIComponent(id)}:pause`, { expectedVersion }, options());
export const messageReadTask = (id: string, body: { expectedVersion: number; clientMessageId: string; text: string; mode: 'followup' | 'supplement' }) =>
  api.post<ReadTask>(`/tasks/${encodeURIComponent(id)}:message`, body, options());
export const reviseReadTask = (id: string, body: { expectedVersion: number; clientMessageId: string; goal: string; allowActions?: boolean }) =>
  api.post<ReadTask>(`/tasks/${encodeURIComponent(id)}:revise`, body, options());
export const confirmTaskAction = (id: string, body: TaskConfirmation) =>
  api.post<ReadTask>(`/tasks/${encodeURIComponent(id)}:confirm-action`, body, options());
export const queryTaskAction = (id: string, expectedVersion: number) =>
  api.post<ReadTask>(`/tasks/${encodeURIComponent(id)}:action-status`, { expectedVersion }, options());
