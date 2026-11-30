import { apiClient } from './http';

export interface GraphInstanceRef { objectType: string; objectId: string }
export interface GraphInstanceNode extends GraphInstanceRef { label: string; objectName: string }
export interface GraphEdge {
  id: string; relationId: string; label: string; source: GraphInstanceRef; target: GraphInstanceRef;
}
export interface GraphIssue { code: string; message: string; relationId?: string }
export interface GraphExpansion { nodes: GraphInstanceNode[]; edges: GraphEdge[]; complete: boolean; issues: GraphIssue[] }
export interface GraphPath extends GraphExpansion {
  found: boolean;
  shortestProven: boolean;
  path: { nodes: GraphInstanceRef[]; edges: string[] } | null;
}
export interface GraphAlert { id: string; title: string; status: string; level: string }
export interface GraphAlertGroup extends GraphInstanceRef { count: number; alerts: GraphAlert[] }

const api = apiClient('qa');
export const isInstanceGraphReal = api.isReal;
export const expandInstanceGraph = (seeds: GraphInstanceRef[], hops: number, signal?: AbortSignal) =>
  api.post<GraphExpansion>('/instance-graph:expand', { seeds, hops }, { signal });
export const findInstancePath = (source: GraphInstanceRef, target: GraphInstanceRef, hops: number, signal?: AbortSignal) =>
  api.post<GraphPath>('/instance-graph:path', { source, target, hops }, { signal });
export const readInstanceAlerts = (nodes: GraphInstanceRef[], signal?: AbortSignal) =>
  api.post<{ alerts: GraphAlertGroup[]; available: boolean; complete: boolean }>('/instance-graph:alerts', { nodes }, { signal });
