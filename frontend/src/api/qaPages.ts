/**
 * 问数「我的页面 / 模板库」接口（qa-api.md 第 5 节 P1–P12）。开关键同 qa（apiClient('qa')）。
 * 单独成文件，不动工作台 / 调优共用的 qa.ts。形状同 src/mock/qa-pages.ts（QaPageFull / QaTemplate）。
 */
import type { PageCard, QaPageFull, QaTemplate, RefreshPlan, ShareSetting, Subscription } from '@/mock/qa-pages';
import { apiClient, workspaceFetch, currentApiContext, type PageResult } from './http';
import type { ObjectSetExprPayload } from './overview';
import type { WorkshopAction } from './workshopActions';

const api = apiClient('qa');

export type WorkshopOrigin = { turnId: string; taskId?: never } | { taskId: string; turnId?: never };
export const createFromWorkbench = (origin: WorkshopOrigin) =>
  api.post<QaPageFull>('/pages:from-workbench', origin);

export type WorkshopWidget = 'object_table' | 'linked_detail' | 'action_bar' | 'report_cards';
export interface WorkshopConfig {
  objectType: string; collectionId?: string | null; filters: Record<string, unknown>; widgets: WorkshopWidget[];
  relationIds: string[]; actionIds: string[]; kw?: string; objectIds?: string[]; expression?: ObjectSetExprPayload | null;
}
export interface WorkshopProperty { api: string; name: string; type: string; enumName?: string | null; pk?: boolean; title?: boolean; filterable?: boolean; sortable?: boolean; governanceMask?: string }
export interface WorkshopObject { id: string; name: string; api: string; properties: WorkshopProperty[] }
export interface WorkshopRelation { id: string; name: string; from: string; to: string }
export interface WorkshopCatalog {
  objects: WorkshopObject[]; collections: { id: string; objectType: string; name: string }[];
  relations: WorkshopRelation[]; actions: (WorkshopAction & { object?: string; objectApi?: string; canExecute: boolean })[];
}
export interface WorkshopRows {
  rows: Record<string, unknown>[]; columns: { key: string; title: string; type?: string }[];
  rowPendingFields?: string[][];
  primaryKey: string; total: number; page: number; size: number;
  historyAsOf?: string; historyCoverage?: 'snapshot' | 'recorded'; historyProperties?: WorkshopProperty[];
  unavailable?: string;
}
export const workshopCatalog = () => api.get<WorkshopCatalog>('/workshop/catalog');
export const saveWorkshop = (id: string, lockVersion: number, changes: { workshop: WorkshopConfig } | { widgets: WorkshopWidget[] }) =>
  api.put<PageAccess>(`/pages/${encodeURIComponent(id)}/workshop`, { lockVersion, ...changes });
export const queryWorkshop = (id: string, query: {
  kw?: string; filters?: Record<string, unknown>; sort?: string; page: number; size: number; objectId?: string; includePendingOverlay?: boolean;
}, signal?: AbortSignal) => api.post<WorkshopRows>(`/pages/${encodeURIComponent(id)}/objects:query`, query, { signal });
export const queryWorkshopCards = (id: string) => api.post<{ cards: PageCard[] }>(`/pages/${encodeURIComponent(id)}/cards:query`, {});
export const queryWorkshopRelation = (id: string, relation: string, query: { objectId: string; page: number; size: number }) =>
  api.post<WorkshopRows>(`/pages/${encodeURIComponent(id)}/relations/${encodeURIComponent(relation)}:query`, query);

export interface PageListQ { kw?: string; src?: string; share?: string; status?: string; page: number; size: number }
export type PageList = PageResult<QaPageFull> & { fromWorkbenchCount: number };
/** P1 我的页面（完整形状） */
export const listPages = (q: PageListQ) => api.get<PageList>('/pages', { query: { ...q, view: 'full' } });
/** P3 页面详情 */
export const getPage = (id: string) => api.get<QaPageFull>(`/pages/${id}`);
/** P2 新建（空白 / 用模板）；template.refresh 是模板气泡里选的计划 */
export interface PageCreate { name: string; scope?: string; sourceSessionId?: string; pageType?: 'report' | 'workshop'; workshop?: WorkshopConfig; template?: { id: string; caliber?: string; refresh?: Omit<RefreshPlan, 'onFail'> & { onFail?: RefreshPlan['onFail'] } } }
export const createPage = (b: PageCreate) => api.post<QaPageFull>('/pages', b);
/** P4 重命名 */
export const renamePage = (id: string, name: string) => api.patch<QaPageFull>(`/pages/${id}`, { name });
/** P5 删除 */
export const deletePage = (id: string) => api.delete<void>(`/pages/${id}`);
/** P6 立即刷新 */
export type PageAccess = QaPageFull & {
  pageType?: 'report' | 'workshop'; workshop?: WorkshopConfig | null; workshopScopeHidden?: boolean;
  workshopWidgets?: WorkshopWidget[];
  workshopComponentCount?: number; workshopReadsOnOpen?: boolean;
  ownerId?: string; ownerDept?: string | null; lockVersion?: number;
  canEdit?: boolean; canShare?: boolean; canRefresh?: boolean; refreshUnavailableReason?: string;
  scheduleActive?: boolean; subscriptionActive?: boolean; canSchedule?: boolean;
  nextRun?: string | null; scheduleTimezone?: string;
};
export const access = (page: QaPageFull) => page as PageAccess;
export type RefreshResult = PageAccess;
export const refreshPage = (id: string) => api.post<RefreshResult>(`/pages/${id}:refresh`);
/** P7 固定到页面（工作台） */
export const pinToPage = (id: string, b: { turnId: string; title: string; tableId?: string; chartId?: string }) => api.post<QaPageFull>(`/pages/${id}/cards`, b);
export const pinMetricCard = (
  id: string,
  body: {
    metricId: string;
    metricVersion: string;
    period: 'none' | 'day' | 'week' | 'month';
    viz?: string;
    title?: string;
  },
) => api.post<PageAccess>(`/pages/${encodeURIComponent(id)}/metric-cards`, body);
/** P7 卡片标题上限（PinIn.title max_length=60，按字符计）：超长截断，末位换成省略号 */
export const PIN_TITLE_MAX = 60;
export const pinTitle = (s: string) => { const c = [...s.trim()]; return c.length <= PIN_TITLE_MAX ? c.join('') : `${c.slice(0, PIN_TITLE_MAX - 1).join('')}…`; };
/** P8 调整卡片（顺序 + 移除） */
export const saveCardOrder = (id: string, order: string[]) => api.put<{ cards: PageCard[]; removed: string[] }>(`/pages/${id}/cards`, { order });
/** P9 刷新与订阅 */
export const saveSchedule = (id: string, refresh: RefreshPlan, sub: Subscription) =>
  api.put<{ refresh: RefreshPlan; sub: Subscription; nextRun: string; scheduleTimezone: string }>(`/pages/${id}/schedule`, { refresh, sub });
/** P10 共享 */
export const saveShare = (id: string, s: ShareSetting, lockVersion?: number) =>
  api.put<ShareSetting & { linkUrl?: string; newViewers: string[]; newGrants: string[]; lockVersion: number }>(`/pages/${id}/share`, { ...s, lockVersion });
export interface ShareCandidate { userId: string; name: string; dept: string | null; canEdit: boolean }
export const shareOptions = (id: string, page: number, kw: string) => api.get<PageResult<ShareCandidate>>(`/pages/${id}/share-options`, { query: { page, size: 10, kw } });
export const saveAsTemplate = (id: string, name: string) => api.post<{ id: string; name: string }>(`/pages/${id}:template`, { name });
export const templateAccess = (template: QaTemplate) => template as QaTemplate & { pageType?: 'report'|'workshop'; canCreate?: boolean; unavailableReason?: string; canManage?: boolean; lockVersion?: number };
export interface TemplateEdit { name: string; scene: string; desc: string; lockVersion: number; cards?: { key: string; title: string }[] }
export const updateTemplate = (id: string, body: TemplateEdit) => api.put<QaTemplate>(`/templates/${encodeURIComponent(id)}`, body);
export const deleteTemplate = (id: string, lockVersion: number) => api.delete<void>(`/templates/${encodeURIComponent(id)}`, { query: { lockVersion } });
export async function exportPage(id: string) {
  const ctx = currentApiContext();
  const response = await workspaceFetch(`/api/qa/v1/pages/${encodeURIComponent(id)}/export`, { headers: { 'X-Demo-As': ctx.demoAs ?? '', 'X-Ontology-Id': ctx.ontologyId ?? '' } });
  if (!response.ok) { const body = await response.json().catch(() => ({})); throw new Error(body.message || '导出失败'); }
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement('a'); link.href = url; link.download = `${id}.csv`; link.click(); URL.revokeObjectURL(url);
}
/** P11 模板库 / P12 模板详情 */
export const listTemplates = (q: { kw?: string; scene?: string; page: number; size: number }) => api.get<PageResult<QaTemplate>>('/templates', { query: q });

/** 模板气泡里的刷新文案（“每周一 08:00”等）→ 刷新计划，同 MyPages.fromTemplate 的 mock 逻辑 */
export function planOf(text: string): RefreshPlan {
  if (text.startsWith('每小时')) return { freq: '每小时', time: '整点', onFail: '保留上次结果' };
  if (text.startsWith('每周')) return { freq: '每周', weekday: '周一', time: '08:00', onFail: '保留上次结果' };
  if (text.startsWith('手动')) return { freq: '手动', time: '--', onFail: '保留上次结果' };
  return { freq: '每天', time: '08:00', onFail: '保留上次结果' };
}
