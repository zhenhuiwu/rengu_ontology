import { apiClient, currentApiContext } from './http';

export interface QueuedMessage {
  id: string; sequence: number; channel: 'qa' | 'build'; conversationId: string; message: string; mode: 'plan' | 'auto';
  state: 'queued' | 'running' | 'waiting' | 'completed' | 'failed' | 'cancelled'; version: number;
  editable: boolean; error?: string | null; result: { taskId?: string; planId?: string; turnId?: string };
  progress?: { id: number; kind: string; label: string }[];
  progressHasMore?: boolean;
}
export interface QueueInput { channel: 'qa' | 'build'; conversationId?: string; message: string; mode: 'plan' | 'auto'; requestId: string }
const api = apiClient('qa');
const options = () => ({ headers: { 'X-Ontology-Id': currentApiContext().ontologyId || '', 'X-Data-Purpose': currentApiContext().dataPurpose || '' }, readonlyParams: false });
export const enqueueAssistant = (body: QueueInput) => api.post<QueuedMessage>('/assistant-queue', body, options());
export const listAssistantQueue = (channel: string, conversationId: string, before = 0) => api.get<{ items: QueuedMessage[]; nextBefore: number | null }>('/assistant-queue', { ...options(), query: { channel, conversationId, before } });
export const recoverAssistantMessage = (nonce: string) => api.get<{ found: boolean; item?: QueuedMessage }>(`/assistant-queue/requests/${encodeURIComponent(nonce)}`, options());
export const changeQueuedMessage = (item: QueuedMessage, operation: 'edit' | 'cancel' | 'retry', message?: string) => api.patch<QueuedMessage>(`/assistant-queue/${encodeURIComponent(item.id)}`, { version: item.version, operation, message }, options());
export const assistantProgress = (id: string, after = 0) => api.get<{ items: { id: number; kind: string; label: string }[]; nextAfter: number | null }>(`/assistant-queue/messages/${encodeURIComponent(id)}/progress`, { ...options(), query: { after } });
