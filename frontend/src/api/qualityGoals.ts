import { apiClient, currentApiContext, type PageResult } from './http';
import type { ReadTask } from './qaTasks';

export interface QualityScope { relationIds: string[]; requireClean: boolean; requireStreaming: boolean; timeBudgetMinutes?: number }
export interface QualityTrigger extends QualityScope {
  id: string; name: string; eventType: string; enabled: boolean; lockVersion: number; error?: string;
}
export type TriggerInput = QualityScope & { name: string; eventType: string; enabled: boolean; lockVersion?: number };
export interface QualityRun { eventId: string; taskId: string | null; state: string; error?: string }
export interface ResourcePage { items: { id: string; name: string }[]; nextOffset: number | null; total: number }
const api = apiClient('qa');
const options = () => {
  const context = currentApiContext();
  return { headers: { 'X-Ontology-Id': context.ontologyId ?? '', 'X-Data-Purpose': context.dataPurpose ?? '' },
    readonlyParams: false, query: { ver: context.ver, previewAs: context.previewAs } };
};
export const resources = (section: 'relations' | 'events', q: string, offset = 0, relationIds: string[] = []) => {
  const request = options();
  return api.get<ResourcePage>('/quality-goals/resources', { ...request, query: { ...request.query, section, q, offset, relationId: relationIds } });
};
export const startQualityGoal = (body: QualityScope, key: string) => {
  const request = options();
  return api.post<ReadTask>('/quality-goals', body, { ...request, headers: { ...request.headers, 'Idempotency-Key': key } });
};
export const listTriggers = () => api.get<{ items: QualityTrigger[] }>('/quality-goals/triggers', options());
export const createTrigger = (body: TriggerInput, key: string) => {
  const request = options();
  return api.post<QualityTrigger>('/quality-goals/triggers', body, { ...request, headers: { ...request.headers, 'Idempotency-Key': key } });
};
export const updateTrigger = (id: string, body: TriggerInput) => api.put<QualityTrigger>(`/quality-goals/triggers/${encodeURIComponent(id)}`, body, options());
export const pauseTrigger = (row: QualityTrigger) => api.post<QualityTrigger>(`/quality-goals/triggers/${encodeURIComponent(row.id)}:pause`, { expectedVersion: row.lockVersion }, options());
export const deleteTrigger = (row: QualityTrigger) => {
  const request = options();
  return api.delete(`/quality-goals/triggers/${encodeURIComponent(row.id)}`, { ...request, query: { ...request.query, lockVersion: row.lockVersion } });
};
export const triggerRuns = (id: string, page = 1) => {
  const request = options();
  return api.get<PageResult<QualityRun>>(`/quality-goals/triggers/${encodeURIComponent(id)}/runs`, { ...request, query: { ...request.query, page, size: 10 } });
};
