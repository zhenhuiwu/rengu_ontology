import { apiClient, type PageResult } from './http';

const api = apiClient('admin');
export interface OperationsTiming {
  name: string; count: number; errors: number; meanMs: number; maxMs: number; p95UpperMs: number | null;
  dbQueries?: number; dbMs?: number; meanFirstByteMs?: number;
}
export interface OperationsMetrics {
  uptimeSeconds?: number; windowSeconds?: number; inFlight?: number;
  http?: OperationsTiming[]; db?: OperationsTiming[];
  queueSnapshot?: {
    observedAt: string; available: boolean; countWindowHours: number;
    queues: Omit<OperationsQueue, 'liveWorkers' | 'workersObserved' | 'health'>[] | null;
    code?: string;
  };
}
export interface OperationsPool {
  initialized: boolean; capacity: number; poolSize: number; maxOverflow: number;
  timeoutSeconds: number; checkedOut: number | null;
}
export interface OperationsPools {
  main?: OperationsPool; qa_readonly?: OperationsPool; queue?: { maxSize: number | null };
}
export interface OperationsProcess {
  id: string; kind: string; queues: string[]; concurrency: number;
  startedAt: string; heartbeatAt: string | null; stoppedAt: string | null; live: boolean;
  metrics: OperationsMetrics; pools: OperationsPools;
}
export interface OperationsQueue {
  queue: string; pending: number; running: number; failed: number; succeeded: number; due: number;
  stalled: number; countWindowHours: number;
  oldestPendingAt: string | null; oldestPendingSeconds: number | null; lastCompletedAt: string | null;
  liveWorkers: number | null; workersObserved: boolean;
  health: 'idle' | 'ok' | 'backlog' | 'no_worker' | 'stalled' | 'unobserved';
}
export interface OperationsSummary {
  observedAt: string; schemaReady: boolean; degraded: { code: string; message: string }[];
  canRecover: boolean; scope: 'platform'; countWindowHours: number; processes: OperationsProcess[]; queues: OperationsQueue[];
  currentWorkspace: { id: number; name: string; workersPaused: boolean };
  recovery: { staleSeconds: number; intervalSeconds: number; automatic: boolean; tasks: { queue: string; task: string }[] };
}
export interface OperationsTask {
  id: number; queue: string; task: string; state: string; scheduledAt: string | null;
  startedAt: string | null; finishedAt: string | null; attempts: number; workerId: number | null;
}
export interface OperationsSample {
  id: number; observedAt: string; processId: string; kind: string;
  metrics: OperationsMetrics; pools: OperationsPools; queues: string[];
}
export interface OperationsChange {
  id: number; objectType: string; objectId: string | null; eventKey: string; eventId: string | null;
  operation: string; sourceAt: string | null; appliedAt: string | null;
  currentSource?: { id: string; name: string; canViewSync: boolean } | null;
  position: { file?: string; position?: string | number; generation?: string | number; eventId?: string } | null;
  reads: { taskId: string; observedAt: string; status: string }[];
  sourceToApplyMs: number | null; applyToReadMs: number | null; sourceToReadMs: number | null;
}
export const getOperationsChanges = (query: { page: number; size: number; objectType?: string }, signal?: AbortSignal) =>
  api.get<PageResult<OperationsChange> & {objectTypes: string[]}>('/operations/cdc-timeline', { query, signal });
export const getOperationsSummary = (signal?: AbortSignal) => api.get<OperationsSummary>('/operations/summary', { signal });
export const getOperationsTasks = (query: { page: number; size: number; queue?: string; state?: string }, signal?: AbortSignal) =>
  api.get<PageResult<OperationsTask>>('/operations/tasks', { query, signal });
export const getOperationsHistory = (query: { page: number; size: number; processId?: string }, signal?: AbortSignal) =>
  api.get<PageResult<OperationsSample>>('/operations/history', { query, signal });
export const recoverPeriodicTasks = (signal?: AbortSignal) =>
  api.post<{ retired: number; observedAt: string }>('/operations/recover-periodic', undefined, { signal });
