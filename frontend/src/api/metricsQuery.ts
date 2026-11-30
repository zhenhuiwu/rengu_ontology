import { apiClient } from './http';
import { qaRequestOptions, type QaQuerySource, type QaQueryExecution } from './qa';
export interface MetricQueryDimension { id: string; label: string; field?: string }
export interface MetricQueryInput {
  metricVersion?: string; releaseVersion?: string; snapshot: boolean; days?: number; page: number; size: number;
  period: 'none' | 'day' | 'week' | 'month'; at?: string; asOf?: string; groupBy?: string[];
  filters?: Record<string, (string | number | boolean | null)[]>;
}
type MetricDimensionValue = string | number | boolean | null;
export interface MetricDrillQuery extends MetricQueryInput {
  semantic?: { name: string; groupBy?: string[]; where?: string[] };
}
export interface MetricRowKey {
  date: string;
  objectCode?: string | null;
  dimensions?: Record<string, MetricDimensionValue>;
}
export interface MetricDrillTarget {
  metricId: string;
  query: MetricDrillQuery;
  row: MetricRowKey;
  executionId?: string;
  component?: string;
}
export interface MetricDrillColumn {
  metricId: string;
  query: MetricDrillQuery;
  dimensions: Record<string, string>;
  dateKey?: string;
  date?: string;
  objectKey?: string;
  objectCode?: string;
  executionId?: string;
}
export interface MetricDrillResult {
  metricId: string;
  metricVersion: string;
  components: { id: string; label: string; role: 'value' | 'numerator' | 'denominator'; objectType: string }[];
  component?: string;
  objectType?: string;
  items: { id: string; title: string; values: Record<string, unknown> }[];
  columns: { key: string; title: string; type?: string }[];
  total: number;
  page: number;
  size: number;
  historical: boolean;
}
export interface MetricQueryResult {
  id: string; version: string; total: number; page: number; size: number; definitionVersion?: string; releaseVersion?: string; dataMode?: string;
  rows: (MetricRowKey & { value: string | number | null })[];
  dimensions?: MetricQueryDimension[]; dataCutoff?: string | null; scope?: string;
  dataSources?: QaQuerySource[]; queryExecution?: QaQueryExecution;
  executionId?: string; capturedAt?: string; inputDigest?: string; proof?: MetricInputProof;
  execution?: { inputProof?: { complete: boolean; digest: string; sources: MetricInputProof['inputs'] } };
}
export interface MetricInputProof {
  schema: number; complete: boolean; definitionDigest: string;
  inputs: { alias: string; objectType: string; rowCount: number; columns: string[];
    bound?: { mode: string; parent?: string; relation?: string; keyCount?: number; keyDigest?: string; maxRows: number } | null }[];
  sourceRead?: { dataSources?: QaQuerySource[]; consistency?: { mode?: string; crossSourceSnapshot?: boolean } };
}
export interface MetricExecution {
  executionId: string; metricId: string; metricVersion: string; capturedAt: string; inputDigest: string;
}
const api = apiClient('qa');
export const queryMetric = (id: string, body: MetricQueryInput) => api.post<MetricQueryResult>(`/metrics/${encodeURIComponent(id)}/query`, body, qaRequestOptions());
export const captureMetricExecution = (id: string, body: MetricQueryInput) => api.post<MetricQueryResult>(`/metrics/${encodeURIComponent(id)}/executions`, body, qaRequestOptions());
export const metricExecutions = (id: string) => api.get<{ items: MetricExecution[]; scope: string }>(`/metrics/${encodeURIComponent(id)}/executions`, qaRequestOptions());
export const replayMetricExecution = (id: string, executionId: string, page: number, size: number) => api.post<MetricQueryResult>(`/metrics/${encodeURIComponent(id)}/executions/${encodeURIComponent(executionId)}/replay`, { page, size }, qaRequestOptions());
export const drillMetric = ({ metricId, ...target }: MetricDrillTarget, page: number, size: number, signal?: AbortSignal) =>
  api.post<MetricDrillResult>(`/metrics/${encodeURIComponent(metricId)}/drilldown`, { ...target, page, size }, { signal });
