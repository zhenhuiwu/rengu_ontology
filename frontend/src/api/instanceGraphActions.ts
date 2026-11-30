import type { ActionRunDetailDto } from './dynamic';
import { apiClient } from './http';
import type { ActionWhatIfFormSchema } from './overview';
import type { ScenarioResult } from './scenarios';

export interface InstanceActionTarget { objectType: string; objectId: string }
export interface InstanceActionOption {
  id: string; name: string; version: string;
  policyMode: 'auto' | 'confirm' | 'suggest'; canExecute: boolean;
}
export interface InstanceActionInput extends InstanceActionTarget {
  actionVersion: string;
  params: Record<string, unknown>;
}

const api = apiClient('qa');
const path = (id: string) => `/instance-graph/actions/${encodeURIComponent(id)}`;
export const instanceActions = ({ objectType, objectId }: InstanceActionTarget, signal?: AbortSignal) =>
  api.get<{ actions: InstanceActionOption[] }>('/instance-graph/actions', { query: { objectType, objectId }, signal });
export const instanceActionForm = (id: string, { objectType, objectId }: InstanceActionTarget, signal?: AbortSignal) =>
  api.get<ActionWhatIfFormSchema>(`${path(id)}/form`, { query: { objectType, objectId }, signal });
export const simulateInstanceAction = (id: string, body: InstanceActionInput & { outcome?: string }) =>
  api.post<ScenarioResult>(`${path(id)}:simulate`, body);
export const executeInstanceAction = (id: string, body: InstanceActionInput, key: string) =>
  api.post<{ runId: string; detail: ActionRunDetailDto }>(`${path(id)}:execute`, body, { headers: { 'Idempotency-Key': key } });
