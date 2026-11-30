import { apiClient } from './http';

export interface Requirement {
  kind: string;
  key?: string;
  label?: string;
  input?: 'text' | 'json' | 'objectIds' | 'objectId' | 'iotdbSeries';
  requiresTags?: boolean;
  requiresMeasurements?: boolean;
  source?: string;
  choicesFrom?: string;
  actionId?: string;
  objectType?: string;
  mode?: string;
  schema?: string;
  table?: string;
  readProperties?: string[];
  writeProperties?: string[];
  reuseOnly?: boolean;
  effectTarget?: string;
  effectKind?: string;
  runtimeMode?: string;
}
export interface BindingChoice {
  value: string; label: string;
  kind?: string; objectType?: string; needsObject?: boolean; model?: string;
  measurements?: string[]; paths?: string[];
}
export interface DeliveryTargets {
  systems: { id: string; name: string; category: string; endpoints: {id: string; name: string; path: string; method: string}[];
    effectChannels: {key: string; actions: string[]}[] }[];
  functions: {key: string; label: string; revision: string; mode: string}[];
  sourceTables?: BindingChoice[];
  [key: string]: unknown;
}
export interface Manifest {
  format: string;
  name: string;
  nodes: Record<string, {
    target: string;
    id: string;
    draft: Record<string, unknown>;
    requirements: Requirement[];
  }>;
}
export interface Mapping {
  mode?: string;
  targetId?: string;
  newName?: string;
  effectTargets?: Record<string, string>;
  assetBindings?: Record<string, unknown>;
  objectBinding?: {mode: 'managed' | 'external'; tableId?: string; columns?: Record<string,string>;
    readProperties?: string[]; writeProperties?: string[]; declaredUniqueKey?: string};
  binding?: {
    config?: { sysId: string; httpEndpointId: string };
    remote?: { targetKey: string; revision: string };
  };
}
export interface Preflight {
  blocked: boolean;
  reviewDigest: string;
  rows: { key: string; problem?: string; completed?: boolean }[];
  unverifiedReceipts?: { key: string; targetId: string; receipt: unknown; current: Record<string, unknown>; currentVersion?: string | null; currentDigest: string }[];
}
export interface Install {
  id: string;
  name: string;
  state: string;
  lockVersion: number;
  waitingFor?: {key:string; targetId:string; label:string; runId:number | null;
    status:'queued' | 'running' | 'validating' | 'paused'; processed:number};
  receipts: Record<string, { targetId: string; name?: string; definitionVersion?: string | null; definitionDigest?: string;
    dataBinding?: {mode:string; status:string; table?:string; processed?:number; complete?:boolean; runId?:number | string | null};
    mirrorReady?: {runId:number | null; status:string; processed:number; complete:boolean} }>;
  error?: { message: string; details?: unknown };
}
export interface InstallRevision extends Install {
  manifest: Manifest;
  mapping: Record<string, Mapping>;
}

const api = apiClient('static');
const path = (id: string) => `/delivery/packages/installs/${encodeURIComponent(id)}`;
export const getInstallRevision = (id: string) => api.get<InstallRevision>(path(id));
export const deliveryTargets = () => api.get<DeliveryTargets>('/delivery/targets', {query: {application: true}});
export const deliveryTable = (tableId: string) => api.get<{columns: {name: string; type: string}[]; primaryKey: string[]; mode:string; kind:string}>(
  '/delivery/targets/tables/' + encodeURIComponent(tableId));
export const preflightInstallRevision = (id: string, lockVersion: number, mapping: Record<string, Mapping>) =>
  api.post<Preflight>(`${path(id)}/preflight`, { lockVersion, mapping });
export const reviseInstallMapping = (id: string, lockVersion: number, mapping: Record<string, Mapping>, reviewDigest: string, reviewedCompletedKeys: string[]) =>
  api.put<Install>(`${path(id)}/mapping`, { lockVersion, mapping, reviewDigest, reviewedCompletedKeys });
