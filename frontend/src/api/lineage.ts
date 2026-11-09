import { apiClient, type PageResult } from './http';

export interface LineageNode { id: string; kind: string; code: string; name: string; version?: string | null; status?: string; at?: string | null; detail?: Record<string, unknown> }
export interface LineageEdge { id: string; source: string; target: string; kind: string; evidence: string }
export interface LineageGraph {
  nodes: LineageNode[];
  edges: LineageEdge[];
  unresolved: { node: string; location: string; reason: string }[];
  scope: 'current' | 'runtime';
  root?: string;
  notes: string[];
}

const api = apiClient('static');
export const fetchLineage = (signal: AbortSignal) => api.get<LineageGraph>('/ontology/lineage', { signal });
export type RuntimeKind = 'query' | 'function' | 'function_job' | 'action' | 'event' | 'rule' | 'automation';
export interface RuntimeRoot { kind: RuntimeKind; runId: string }
export interface RuntimeRecord extends RuntimeRoot { name: string; status: string; at: string | null }
export const fetchRuntimeRecords = (kind: RuntimeKind, kw: string, page: number, signal: AbortSignal) =>
  api.get<PageResult<RuntimeRecord>>('/ontology/runtime-lineage/records', { signal, query: { kind, kw: kw || undefined, page, size: 10 } });
export const fetchRuntimeLineage = (root: RuntimeRoot, signal: AbortSignal) => api.get<LineageGraph>('/ontology/runtime-lineage', { signal, query: { kind: root.kind, runId: root.runId } });
