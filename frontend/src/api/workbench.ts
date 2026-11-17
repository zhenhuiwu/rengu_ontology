import { apiClient, type PageResult } from './http';
import { deleteSession, patchSession, qaRequestOptions, type QaRealTurn, type QaSessionDetail } from './qa';
import type { ReadTask, ReadTaskState } from './qaTasks';

export interface TaskAvailability { ready: boolean; message?: string }
export interface WorkbenchHistoryItem { kind: 'session' | 'tasklegacy'; id: string; title: string; updatedAt: string; taskId: string | null; state?: ReadTaskState | null }
export const deleteWorkbenchHistory = (item: WorkbenchHistoryItem) => item.kind === 'session'
  ? deleteSession(item.id, qaRequestOptions())
  : apiClient('qa').delete<void>(`/workbench/history/tasks/${encodeURIComponent(item.taskId || item.id)}`, qaRequestOptions());
export const renameWorkbenchSession = (id: string, title: string) => patchSession(id, { title }, qaRequestOptions());
export interface WorkbenchSession extends QaSessionDetail {
  linkedTasks: Pick<ReadTask, 'id' | 'goal' | 'state' | 'version' | 'updatedAt' | 'taskType'>[];
  activeTask: ReadTask | null; acceptedMessageIds: string[]; head: string | null; taskAvailability: TaskAvailability;
  conversationReadOnly?: boolean; operationBlockedReason?: string | null;
}
export interface WorkbenchDispatch {
  goalMode?: 'plan' | 'auto';
  revisionMode?: 'plan' | 'auto';
  sessionId?: string; message: string; clientMessageId: string; expectedHead?: string | null;
  taskId?: string; expectedTaskVersion?: number; questionId?: string;
}
export interface WorkbenchReply {
  sessionId: string; route: 'answer' | 'task' | 'clarify';
  operation: 'answer' | 'start_task' | 'followup' | 'supplement' | 'revise' | 'pause' | 'resume' | 'cancel' | 'clarify';
  clientMessageId: string; acceptedMessageId: string; head: string; turn: QaRealTurn;
  answerTurn: QaRealTurn | null; task: ReadTask | null; clarification: { question: string } | null; replayed: boolean;
}
export type WorkbenchRequest = ({ state: 'accepted'; accepted: true } & WorkbenchReply)
  | { state: 'notaccepted'; accepted: false; clientMessageId: string };
const api = apiClient('qa');
export const dispatchWorkbench = (body: WorkbenchDispatch) => api.post<WorkbenchReply>('/workbench/dispatch', body, qaRequestOptions());
export const getWorkbenchRequest = (id: string) => api.get<WorkbenchRequest>(`/workbench/requests/${encodeURIComponent(id)}`, qaRequestOptions());
export const getWorkbenchSession = (id: string) => api.get<WorkbenchSession>(`/workbench/sessions/${encodeURIComponent(id)}`, qaRequestOptions());
export const getWorkbenchHistory = (page = 1) => api.get<PageResult<WorkbenchHistoryItem> & { taskAvailability: TaskAvailability }>('/workbench/history', {
  ...qaRequestOptions(), query: { ...qaRequestOptions().query, page, size: 10 },
});
