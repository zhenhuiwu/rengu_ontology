import { apiClient } from './http';
import type { AssistantEdit, AssistantTarget } from './assistant';

export interface BuildStep {
  key: string;
  target: AssistantTarget | 'lifecycle' | 'shared_property' | 'interface' | 'collection' | 'governance' | 'connection' | 'read_binding' | 'automation' | 'condition' | 'source_mapping';
  targetId: string | null;
  dependsOn: string[];
  patch: Record<string, unknown>;
  state: 'pending' | 'reviewed' | 'failed' | 'applied';
  origin?: { version: string; lockVersion: number; baseDigest?: string; base: Record<string, unknown> };
  review?: {
    base: Record<string, unknown>;
    patch: Record<string, unknown>;
    edit: AssistantEdit | null;
    releaseLockVersion: number;
    digest: string;
    changedSincePlanning?: boolean;
    sections: { section: string; rows: { key: string; op?: string; before?: unknown; after?: unknown }[] }[];
  };
  receipt?: { targetId: string; ver?: string; crId?: string };
  error?: { code: string; message: string; issues?: { code?: string; field?: string; reason?: string; message: string }[] };
}
export interface BuildJob {
  id: string;
  state: 'queued' | 'running' | 'recovering' | 'cancel_requested' | 'completed' | 'failed' | 'blocked' | 'cancelled';
  version: number;
  epoch: number;
  submittedPlanVersion: number;
  completedSteps: number;
  totalSteps: number;
  currentStep: string | null;
  error: BuildStep['error'] | null;
  startedAt: string | null;
  finishedAt: string | null;
  matchesPlan?: boolean;
}
export interface BuildJobEvent { id: number; kind: string; stepKey: string | null; message: string; error: BuildStep['error'] | null; at: string }
export interface BuildQuestion { id: string; question: string; steps: string[]; deferred?: string | null; state: 'planned' | 'saved' | 'unresolved' }
export interface BuildEngineering { objectType: string; name?: string; readiness: 'configured' | 'needs_configuration' | 'unverifiable'; dataRead: false; gaps: { code: string; message: string; fields?: string[] }[] }
export interface BuildVerification {
  available: boolean;
  observedAt?: string;
  definitions: { step: string; targetId?: string; state: string; reason?: string }[];
  engineering?: BuildEngineering[];
  capabilities?: { kind: string; id: string; name?: string; state: string; issues: { code?: string; message?: string }[] }[];
  dataReads?: { objectType: string; state: string; dataRead: boolean; sampleRows?: number; reason?: string; observedAt?: string; sourceComplete?: boolean }[];
}
export interface BuildPlan { id: string; title: string; state: string; lockVersion: number; steps: BuildStep[]; job?: BuildJob | null;
  coverage?: { questions: BuildQuestion[]; complete: boolean; meaning: 'definition_coverage'; behaviorVerified: false };
  specification?: { request?: string; previousPlanId?: string; verification?: BuildVerification } }
export type BuildPlanSummary = Pick<BuildPlan, 'id' | 'title' | 'state' | 'lockVersion'>;
export interface BuildConversationTurn { role: 'user' | 'assistant'; content: string }
export interface BuildConversationRequest {
  prompt: string;
  planId?: string;
  lockVersion?: number;
  history?: BuildConversationTurn[];
  selected?: { target: AssistantTarget; targetId: string };
}
export interface BuildConversationReply { message: string; plan?: BuildPlan }
export interface StoredBuildMessage extends BuildConversationTurn { seq: number; planId?: string | null; source: string; error?: BuildStep['error'] | null; pending?: boolean; requestId?: string }
export interface BuildConversationSummary { id: string; title: string; version: number; messageCount: number }
export interface BuildOrigin {
  kind?: 'qa_answer' | 'qa_goal';
  sessionId?: string;
  turnId?: string;
  taskId?: string;
  question?: string;
  objects?: string[];
  askedAt?: string;
  hasWriteOperation?: boolean;
  lastContinuation?: { key?: string; sessionId?: string; turnId?: string; releaseId?: number | null; at?: string };
}
export interface BuildReturnResult {
  mode: 'answer' | 'restore_task';
  sessionId?: string | null;
  taskId?: string | null;
  turnId?: string | null;
  sourceTurnId?: string | null;
  replayed: boolean;
  turn?: Record<string, unknown> | null;
  task?: Record<string, unknown> | null;
}
export interface StoredBuildConversation extends BuildConversationSummary { messages: StoredBuildMessage[]; nextBefore: number | null; plan: BuildPlan | null; replyError?: BuildStep['error'] | null; origin?: BuildOrigin }
export interface CreateBuildConversation { clientKey: string; title?: string; planId?: string; history?: (BuildConversationTurn & { planId?: string })[] }
export interface SendBuildMessage { prompt: string; requestId: string; version: number; selected?: BuildConversationRequest['selected']; planId?: string; lockVersion?: number }
const api = apiClient('static');
const stepPath = (id: string, key: string) => `/assistant/plans/${encodeURIComponent(id)}/steps/${encodeURIComponent(key)}`;
export const listBuildPlans = () => api.get<{ items: BuildPlanSummary[] }>('/assistant/plans');
export const getBuildPlan = (id: string) => api.get<BuildPlan>(`/assistant/plans/${encodeURIComponent(id)}`);
export const verifyBuildPlan = (id: string, lockVersion: number, readData = false) => api.post<BuildPlan>(`/assistant/plans/${encodeURIComponent(id)}:verify`, { lockVersion, readData });
export const generateBuildPlan = (prompt: string) => api.post<BuildPlan>('/assistant/plans:generate', { prompt });
export const converseBuildPlan = (body: BuildConversationRequest) => api.post<BuildConversationReply>('/assistant:chat', body);
export const createBuildConversation = (body: CreateBuildConversation) => api.post<StoredBuildConversation>('/assistant/conversations', body);
export const buildFromAnswer = (sessionId: string, turnId: string) => api.post<StoredBuildConversation>('/assistant/conversations:from-answer', { sessionId, turnId });
export const buildFromGoal = (taskId: string) => api.post<StoredBuildConversation>('/assistant/conversations:from-goal', { taskId });
export const returnBuildToQuestion = (id: string) => api.post<BuildReturnResult>(`/assistant/conversations/${encodeURIComponent(id)}:return-to-question`, {});
export const listBuildConversations = (after = 0, planId?: string) => api.get<{ items: BuildConversationSummary[]; nextAfter: number | null; recentId?: string | null }>('/assistant/conversations', { query: { after, planId } });
export const getBuildConversation = (id: string, before = 0) => api.get<StoredBuildConversation>(`/assistant/conversations/${encodeURIComponent(id)}`, { query: { before } });
export const sendBuildMessage = (id: string, body: SendBuildMessage) => api.post<StoredBuildConversation>(`/assistant/conversations/${encodeURIComponent(id)}/messages`, body);
export const renameBuildConversation = (id: string, title: string, version: number) => api.patch<BuildConversationSummary>(`/assistant/conversations/${encodeURIComponent(id)}`, { title, version });
export const deleteBuildConversation = (id: string) => api.delete(`/assistant/conversations/${encodeURIComponent(id)}`);
export const applyWholeBuildPlan = (id: string, lockVersion: number) => api.post<BuildPlan>(
  `/assistant/plans/${encodeURIComponent(id)}:submit`, { lockVersion },
  { headers: { 'Idempotency-Key': `build-${id}-${lockVersion}` } },
);
export const cancelBuildJob = (id: string, epoch: number) => api.post<BuildJob>(`/assistant/jobs/${encodeURIComponent(id)}:cancel`, { epoch });
export const resumeBuildJob = (id: string, version: number) => api.post<BuildJob>(`/assistant/jobs/${encodeURIComponent(id)}:resume`, { version });
export const listBuildJobs = (id: string, after = 0) => api.get<{ items: BuildJob[]; nextAfter: number | null }>(`/assistant/plans/${encodeURIComponent(id)}/jobs`, { query: { after } });
export const listBuildJobEvents = (id: string, after = 0) => api.get<{ items: BuildJobEvent[]; nextAfter: number | null }>(`/assistant/jobs/${encodeURIComponent(id)}/events`, { query: { after } });
export const createBuildPlan = (value: unknown) => api.post<BuildPlan>('/assistant/plans', value);
export const reviewBuildStep = (id: string, key: string, lockVersion: number) => api.post<BuildPlan>(`${stepPath(id, key)}:review`, { lockVersion });
export const applyBuildStep = (id: string, key: string, lockVersion: number, reviewDigest: string, fields: string[]) => api.post<BuildPlan>(`${stepPath(id, key)}:apply`, { lockVersion, reviewDigest, fields });
export const reviseBuildStep = (id: string, key: string, lockVersion: number, patch: Record<string, unknown>) => api.put<BuildPlan>(stepPath(id, key), { lockVersion, patch });
