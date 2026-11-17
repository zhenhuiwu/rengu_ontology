import { apiClient, currentApiContext } from './http';
export type Scalar = string | number | boolean | null;
export interface ConditionNode {
  kind: 'field' | 'condition' | 'all' | 'any' | 'not' | 'metric' | 'relation';
  field?: string | null;
  op?: string;
  value?: Scalar | Scalar[];
  condition?: string | null;
  version?: number | null;
  metric?: string | null;
  metricVersion?: string | null;
  relation?: string | null;
  resourceVersion?: string | null;
  query?: Record<string, unknown>;
  measure?: 'count' | 'exists';
  match?: Record<string, { op: string; value?: Scalar | Scalar[] }>;
  children?: ConditionNode[];
}
export interface ConditionDefinition {
  name: string;
  description: string;
  objectType: string;
  expression: ConditionNode;
  freshnessSeconds: number;
  expectedVersion?: number;
}
export interface BusinessCondition {
  inlineBinding?: boolean;
  id: string;
  name: string;
  objectType: string;
  version: number;
  publishedVersion: number;
  enabled: boolean;
  retired: boolean;
  draft: ConditionDefinition;
}
export interface Property {
  api: string;
  name: string;
  type: string;
}
export interface ConditionResult {
  truth: 'true' | 'false' | 'unknown' | 'conflict';
  observedAt: string;
  objectId?: string;
  conditionName?: string;
  version?: number;
  observationId?: string;
  reason?: string;
  facts: Record<
    string,
    { status: string; label?: string; value?: unknown; dataType?: string; reason?: string }
  >;
  children?: ConditionResult[];
}
export interface Observation {
  id: string;
  result: ConditionResult;
  observedAt: string;
  validity: string;
  reason?: string;
}
const client = apiClient('static');
const options = (query: Record<string, string | number | boolean | undefined> = {}) => ({
  query,
  headers: { 'X-Ontology-Id': currentApiContext().ontologyId || '' },
});
export const list = (q = '', after = 0, objectType?: string, retired = false) =>
  client.get<{ items: BusinessCondition[]; nextAfter: number | null }>(
    '/business-conditions',
    options({ q, after, objectType, retired }),
  );
export const save = (body: ConditionDefinition, id?: string, key?: string) =>
  id
    ? client.put<BusinessCondition>(`/business-conditions/${encodeURIComponent(id)}`, body, options())
    : client.post<BusinessCondition>('/business-conditions', body, {
        ...options(),
        headers: { ...options().headers, ...(key ? { 'Idempotency-Key': key } : {}) },
      });
export const control = (row: BusinessCondition, operation: 'publish' | 'enable' | 'disable') =>
  client.post<BusinessCondition>(
    `/business-conditions/${encodeURIComponent(row.id)}/${operation}`,
    { expectedVersion: row.version },
    options(),
  );
export const remove = (row: BusinessCondition) =>
  client.delete<BusinessCondition>(
    `/business-conditions/${encodeURIComponent(row.id)}`,
    options({ expectedVersion: row.version }),
  );
export const choices = (id: string, q = '', page = 1) =>
  client.get<{ items: { id: string; name: string }[]; nextPage: number | null }>(
    `/business-conditions/${encodeURIComponent(id)}/objects`,
    options({ q, page }),
  );
export const evaluate = (row: BusinessCondition, objectId: string) =>
  client.post<ConditionResult>(
    `/business-conditions/${encodeURIComponent(row.id)}/evaluate`,
    { version: row.publishedVersion, objectId },
    options(),
  );
export const observations = (id: string) =>
  client.get<{ items: Observation[] }>(
    `/business-conditions/${encodeURIComponent(id)}/observations`,
    options(),
  );

export interface MaintenanceStatus {
  available: boolean;
  enabled: boolean;
  version: number;
  scanComplete?: boolean;
  lastRunAt?: string | null;
  error?: string | null;
  permissionChanged?: boolean;
}
export interface MaintainedFact {
  id: string;
  objectId: string;
  objectName?: string;
  version?: number;
  truth: ConditionResult['truth'];
  state: string;
  observedAt?: string | null;
  observationId?: string | null;
  reason?: string | null;
  result?: ConditionResult | null;
}
export const maintenanceStatus = () => client.get<MaintenanceStatus>('/business-conditions/fact-maintenance', options());
export const configureMaintenance = (enabled: boolean, expectedVersion: number) =>
  client.put<MaintenanceStatus>('/business-conditions/fact-maintenance', { enabled, expectedVersion }, options());
export const maintainedFacts = (id: string, after = 0, size = 20) =>
  client.get<{ items: MaintainedFact[]; nextAfter: number | null; available: boolean }>(
    `/business-conditions/${encodeURIComponent(id)}/facts`, options({ after, size }));
