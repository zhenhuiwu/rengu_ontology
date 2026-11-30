import { apiClient, type PageResult } from './http';
import type { CdcState } from './datasources';

const api = apiClient('data');
export interface MirrorOverlayConflictSample {
  field: string;
  name: string;
  runId: string | null;
  editedAt: string | null;
}
export interface MirrorOverlaySummary {
  editable: boolean;
  conflictStrategy: 'latest_source_ts' | 'user_edit_wins';
  editedRows: number;
  createdRows: number;
  deletedRows: number;
  conflictRows: number;
  recentConflicts?: MirrorOverlayConflictSample[];
}
export interface SourceSyncHealth {
  objectId: string; api: string; name: string; objectVersion: number;
  source: { datasourceId: string | null; name: string | null; type: string | null; objectTable: string | null; schema: string | null; table: string | null };
  binding: { version: number | null; primaryColumn: string | null; declaredUniqueKey: string | null;
    conflictStrategy?: 'latest_source_ts' | 'user_edit_wins';
    fields: { api: string; name: string; source: string; type: string; primary: boolean; writable?: boolean }[] };
  readState: 'blocked' | 'ready' | 'partial';
  issues: { code: string; message: string; blocksRead: boolean }[];
  actions: ('open_object' | 'configure_binding' | 'configure_cdc' | 'history' | 'resume_mirror' | 'restart_mirror' | 'cancel_mirror')[];
  mirror: { status: string; complete: boolean; processed: number; runId: number | null;
    dataCheckedAt: string | null; dataUpdatedAt: string | null; dataPublishedAt: string | null };
  cdc: CdcState;
  overlay?: MirrorOverlaySummary;
  factMode: 'committed_row_images' | 'current_row_refresh' | 'snapshot' | 'native';
}
export const listSourceSync = (id: string, query: { page: number; size: number; kw?: string }) =>
  api.get<PageResult<SourceSyncHealth>>(`/datasources/${encodeURIComponent(id)}/sync-status`, { query });
export const getSourceSyncHealth = (id: string) => api.get<SourceSyncHealth>(`/external-read-bindings/${encodeURIComponent(id)}/health`);
export const probeSourceRead = (id: string, version: number) => api.post<{
  ok: boolean; hasVisibleRows: boolean; checkedAt: string; bindingVersion: number; readState: SourceSyncHealth['readState']; message: string;
}>(`/external-read-bindings/${encodeURIComponent(id)}/health/read-probe`, { version });
