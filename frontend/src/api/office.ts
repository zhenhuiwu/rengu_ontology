import { apiClient, currentApiContext, type PageResult } from './http';
import type { ReadTask } from './qaTasks';

export interface Asset { id: string; name: string; kind: string; location: string; health: 'unknown' | 'normal' | 'fault'; note: string; archived: boolean; version: number }
export interface Ticket { id: string; assetId: string; assetName: string; title: string; priority: string; status: string; assignee?: string; repairReport: string; rejectionReason?: string | null; reportedBy?: string; acceptedBy?: string; acceptedAt?: string; version: number }
export interface PlanStep { id: string; operation: string; assetId: string; dependsOn: string[]; title?: string; priority?: string; assignee?: string }
export interface OfficeGoal {
  mode: 'plan' | 'auto'; stage: string; outcome: 'assigned' | 'closed'; assetIds: string[]; question?: string;
  plan?: { summary: string; priority: string; steps: PlanStep[] }; planHash?: string; done?: Record<string, string>;
  acceptance?: { status: string; criteria: { assetId: string; ticketId?: string; status: string; requirement: string; actualStatus: string; expectedPriority?: string; actualPriority?: string; expectedAssignee?: string; actualAssignee?: string; assigneeEligible?: boolean }[] };
  memberSearches?: { items: { id: string; name: string }[] }[];
}
export type Run = ReadTask & { officeGoal: OfficeGoal | null };
export interface Runtime { online: boolean; ready: boolean; paused: boolean; lastHeartbeatAt: string | null; heartbeatTimeoutSeconds: number; tasks: Record<string, number> }
export interface GoalInput { goal: string; mode: 'plan' | 'auto'; assetIds: string[]; outcome: 'assigned' | 'closed'; preferredAssignee?: string }
export type AssetInput = Omit<Asset, 'id' | 'version'> & { lockVersion?: number };
export interface Receipt { runId: string; status: string; ticket: Ticket }
const api = apiClient('qa');
const options = () => {
  const c = currentApiContext();
  return { headers: { 'X-Ontology-Id': c.ontologyId ?? '', 'X-Data-Purpose': c.dataPurpose ?? '' },
    readonlyParams: false, query: { ver: c.ver, previewAs: c.previewAs } };
};
function query(values: Record<string, string | number | boolean | undefined>) {
  const request = options(); return { ...request, query: { ...request.query, ...values } };
}
function keyed(key: string) { const request = options(); return { ...request, headers: { ...request.headers, 'Idempotency-Key': key } }; }
export const status = () => api.get<{ installed: boolean; canWrite: boolean; runtime?: Runtime | null }>('/office/status', options());
export const install = (id: number) => api.post('/office/install', {}, { ontologyScope: false, readonlyParams: false, headers: { 'X-Ontology-Id': String(id) } });
export const assets = (q = '', page = 1, archived = false) => api.get<PageResult<Asset>>('/office/assets', query({ q, page, archived }));
export const addAsset = (body: AssetInput, key: string) => api.post<Asset>('/office/assets', body, keyed(key));
export const editAsset = (id: string, body: AssetInput) => api.put<Asset>(`/office/assets/${encodeURIComponent(id)}`, body, options());
export const members = (q = '', page = 1) => api.get<PageResult<{ id: string; name: string }>>('/office/members', query({ q, page }));
export const tickets = (page = 1) => api.get<PageResult<Ticket>>('/office/tickets', query({ page }));
export const goals = (page = 1) => api.get<PageResult<Run>>('/office/goals', query({ page }));
export const goal = (id: string) => api.get<Run>(`/office/goals/${encodeURIComponent(id)}`, options());
export const createGoal = (body: GoalInput, key: string) => api.post<Run>('/office/goals', body, keyed(key));
export const approve = (run: Run) => api.post<Run>(`/office/goals/${encodeURIComponent(run.id)}:approve`, { expectedVersion: run.version, planHash: run.goalRuntime?.planHash || run.officeGoal?.planHash }, options());
export const answer = (run: Run, text: string) => api.post<Run>(`/office/goals/${encodeURIComponent(run.id)}:answer`, { expectedVersion: run.version, text }, options());
export const replan = (run: Run) => api.post<Run>(`/office/goals/${encodeURIComponent(run.id)}:replan`, { expectedVersion: run.version }, options());
export const feedback = (ticket: Ticket, operation: string, report: string, key: string) =>
  api.post<Receipt>(`/office/tickets/${encodeURIComponent(ticket.id)}/feedback`, { expectedVersion: ticket.version, operation, report }, keyed(key));
export const receipt = (id: string) => api.get<Receipt>(`/office/operations/${encodeURIComponent(id)}`, options());
