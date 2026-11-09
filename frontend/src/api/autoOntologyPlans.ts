import { apiClient } from './http';
import type { AssistantEdit, AssistantTarget } from './assistant';

export interface BuildStep {
  key: string;
  target: AssistantTarget | 'lifecycle' | 'shared_property' | 'interface' | 'collection' | 'governance' | 'connection' | 'read_binding';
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
export interface BuildPlan { id: string; title: string; state: string; lockVersion: number; steps: BuildStep[] }
export type BuildPlanSummary = Pick<BuildPlan, 'id' | 'title' | 'state' | 'lockVersion'>;
const api = apiClient('static');
const stepPath = (id: string, key: string) => `/assistant/plans/${encodeURIComponent(id)}/steps/${encodeURIComponent(key)}`;
export const listBuildPlans = () => api.get<{ items: BuildPlanSummary[] }>('/assistant/plans');
export const getBuildPlan = (id: string) => api.get<BuildPlan>(`/assistant/plans/${encodeURIComponent(id)}`);
export const generateBuildPlan = (prompt: string) => api.post<BuildPlan>('/assistant/plans:generate', { prompt });
export const createBuildPlan = (value: unknown) => api.post<BuildPlan>('/assistant/plans', value);
export const reviewBuildStep = (id: string, key: string, lockVersion: number) => api.post<BuildPlan>(`${stepPath(id, key)}:review`, { lockVersion });
export const applyBuildStep = (id: string, key: string, lockVersion: number, reviewDigest: string, fields: string[]) => api.post<BuildPlan>(`${stepPath(id, key)}:apply`, { lockVersion, reviewDigest, fields });
export const reviseBuildStep = (id: string, key: string, lockVersion: number, patch: Record<string, unknown>) => api.put<BuildPlan>(stepPath(id, key), { lockVersion, patch });
