import { apiClient } from './http';

export interface Manifest {
  name: string;
  nodes: Record<string, {
    target: string;
    id: string;
    draft: Record<string, unknown>;
    requirements: { kind: string; effectTarget?: string; runtimeMode?: string }[];
  }>;
}
export interface Mapping {
  mode?: string;
  targetId?: string;
  newName?: string;
  effectTargets?: Record<string, string>;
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
  receipts: Record<string, { targetId: string; definitionVersion?: string | null; definitionDigest?: string }>;
  error?: { message: string; details?: unknown };
}
export interface InstallRevision extends Install {
  manifest: Manifest;
  mapping: Record<string, Mapping>;
}

const api = apiClient('static');
const path = (id: string) => `/delivery/packages/installs/${encodeURIComponent(id)}`;
export const getInstallRevision = (id: string) => api.get<InstallRevision>(path(id));
export const preflightInstallRevision = (id: string, lockVersion: number, mapping: Record<string, Mapping>) =>
  api.post<Preflight>(`${path(id)}/preflight`, { lockVersion, mapping });
export const reviseInstallMapping = (id: string, lockVersion: number, mapping: Record<string, Mapping>, reviewDigest: string, reviewedCompletedKeys: string[]) =>
  api.put<Install>(`${path(id)}/mapping`, { lockVersion, mapping, reviewDigest, reviewedCompletedKeys });
