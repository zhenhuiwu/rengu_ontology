import { apiClient } from './http';
import type { MetricDrillTarget } from './metricsQuery';
import type { WorkshopObject } from './qaPages';

const api = apiClient('qa');
const enc = encodeURIComponent;

export interface WorkshopActionParam {
  api: string; name: string; type: string; required: boolean; enum?: string[];
}
export interface WorkshopAction {
  id: string; name: string; version: string;
  object?: string; objectApi?: string;
  params?: WorkshopActionParam[]; policy?: { mode: 'auto' | 'confirm' | 'suggest'; callers?: string[] | null };
  canExecute?: boolean; reason?: string | null;
}
export interface WorkshopBatchInput {
  batchRequestId: string; objectType: string; expectedTypeVersion: string;
  objectIds: string[]; params: Record<string, unknown>; targetParams: string[];
}
export interface WorkshopReceipt {
  objectId: string | null; runId?: string; status: string; reason?: string | null;
  dispatchPhase?: 'queued' | 'claimed' | null; localEffectsState?: string | null; reconcile?: string | null;
}
export interface WorkshopBatch {
  batchRequestId: string; complete: boolean; items: WorkshopReceipt[];
}
export interface BatchTransport {
  execute: (actionId: string, body: WorkshopBatchInput) => Promise<WorkshopBatch>;
  receipt: (requestId: string) => Promise<WorkshopBatch>;
}
export const executeWorkshopBatch = (page: string, action: string, body: WorkshopBatchInput) =>
  api.post<WorkshopBatch>(`/pages/${enc(page)}/actions/${enc(action)}:execute`, body,
    { headers: { 'Idempotency-Key': body.batchRequestId } });
export const getWorkshopBatch = (page: string, id: string) =>
  api.get<WorkshopBatch>(`/pages/${enc(page)}/action-batches/${enc(id)}`);

const metricPath = (metricId: string) => `/metrics/${enc(metricId)}/drilldown`;
export const getMetricDrillActions = (metricId: string, objectType: string, signal?: AbortSignal) =>
  api.get<{ object: (WorkshopObject & { primaryKey?: string }) | null; objects: WorkshopObject[]; actions: WorkshopAction[] }>(
    `${metricPath(metricId)}/actions`, { query: { objectType }, signal });
export const metricBatchTransport = (metricId: string, drill: Omit<MetricDrillTarget, 'metricId'>): BatchTransport => ({
  execute: (actionId, body) => api.post<WorkshopBatch>(`${metricPath(metricId)}/actions/${enc(actionId)}:execute`,
    { ...body, drill }, { headers: { 'Idempotency-Key': body.batchRequestId } }),
  receipt: requestId => api.get<WorkshopBatch>(`${metricPath(metricId)}/action-batches/${enc(requestId)}`),
});
