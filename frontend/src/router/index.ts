import { createRouter, createWebHistory, type RouteRecordRaw, type RouteComponent } from 'vue-router';
import AppLayout from '@/layouts/AppLayout.vue';
import { PAGES } from '@/nav';
import { PDE_PAGES } from './pdePages';
import { previewGuard, usePreviewStore } from '@/stores/preview';
import { invalidateWorkspaceRequests, isApiError } from '@/api/http';
import { currentWorkspace, workspaceCatalog } from '@/api/workspaces';
import { anyReal } from '@/api/config';
import { loadReleases, RELEASES } from '@/api/releases';
import { resetDraftEdits } from '@/pages/ontology/useDraftEdits';
import { resetDraftState } from '@/pages/ontology/parts/useDraftView';
import { useConfirmStore } from '@/stores/confirm';
import { useAppStore, type AreaKey } from '@/stores/app';
import { useAuthStore } from '@/stores/auth';
import { safeReturnUrl } from '@/api/auth';

const Placeholder = () => import('@/pages/PlaceholderPage.vue');

/** 二级页面路由全部由 src/nav.ts 生成：name = 页面 key，meta.navKey 用于菜单高亮和面包屑；页面组件取 nav.ts 的 component，其次 ./pdePages */
const pageRoutes: RouteRecordRaw[] = PAGES.map((p) => ({
  path: p.path,
  name: p.key,
  component: (p.component ?? PDE_PAGES[p.key] ?? Placeholder) as () => Promise<RouteComponent>,
  meta: { navKey: p.key },
}));

/** Retired UI bookmarks retain workspace/history, never an old question or pending action. */
const retiredPageRoutes: RouteRecordRaw[] = [
  { name: 'object-search', path: '/use/objects/search' },
  { name: 'object-detail', path: '/use/objects/detail' },
  { name: 'scenarios', path: '/use/ops/scenarios' },
].map((page) => ({
  ...page,
  redirect: (to) => ({
    name: 'qa-workbench',
    query: {
      ...(typeof to.query.ontology === 'string' ? { ontology: to.query.ontology } : {}),
      ...(typeof to.query.ver === 'string' ? { ver: to.query.ver } : {}),
    },
  }),
}));

const routes: RouteRecordRaw[] = [
  { path: '/use/qa/templates', redirect: to => ({ name: 'qa-pages', query: { ...to.query, tab: 'templates' } }) },
  { path: '/login', name: 'login', component: () => import('@/pages/Login.vue'), meta: { title: '登录' } },
  {
    path: '/',
    component: AppLayout,
    children: [
      { path: '', name: 'home', component: () => import('@/pages/Workspaces.vue'), meta: { title: '首页', crumbs: [], area: 'use' } },
      { path: 'workspaces', name: 'workspaces', component: () => import('@/pages/Workspaces.vue'), meta: { title: '本体工作空间', crumbs: [{ title: '平台' }, { title: '本体工作空间' }] } },
      ...pageRoutes,
      { path: 'build/ontology/conditions', name: 'business-conditions', component: () => import('@/pages/ontology/BusinessConditions.vue'), meta: { navKey: 'rules', title: '业务条件', area: 'build' } },
      { path: 'use/office-maintenance', name: 'office-maintenance', component: () => import('@/pages/office/OfficeMaintenance.vue'), meta: { navKey: 'qa-workbench', title: '办公维修', area: 'use', crumbs: [{ title: '使用' }, { title: '操作中心' }, { title: '办公维修' }] } },
      { path: 'use/business-goals', name: 'business-goals', component: () => import('@/pages/qa/BusinessGoals.vue'), meta: { navKey: 'qa-workbench', title: '目标工作台', area: 'use', crumbs: [{ title: '使用' }, { title: '操作中心' }, { title: '目标工作台' }] } },
      ...retiredPageRoutes,
      { path: ':pathMatch(.*)*', name: 'not-found', component: () => import('@/pages/NotFound.vue'), meta: { title: '页面不存在' } },
    ],
  },
];

export const router = createRouter({ history: createWebHistory(), routes });

const areaOf = (navKey: unknown, metaArea: unknown): AreaKey | undefined =>
  PAGES.find((p) => p.key === navKey)?.area.key ?? (metaArea as AreaKey | undefined);

router.beforeEach(async (to) => {
  const auth = useAuthStore();
  await auth.restore();
  if (!auth.authenticated) return to.name === 'login' ? true : { name: 'login', query: { returnUrl: safeReturnUrl(to.fullPath) } };
  if (auth.user?.mustChangePassword) return to.name === 'login' ? true : { name: 'login', query: { returnUrl: safeReturnUrl(to.fullPath) } };
  if (to.name === 'login') return safeReturnUrl(to.query.returnUrl);
  // Retired impersonation links cannot change the authenticated identity.
  if ('as' in to.query || 'previewAs' in to.query) {
    const query = { ...to.query }; delete query.as; delete query.previewAs;
    return { path: to.path, hash: to.hash, query, replace: true };
  }
  // Legacy multi-concept URL redirects (Phase 2C / 2D)
  if (to.path === '/build/ontology/delivery') {
    const query = { ...to.query };
    if (to.query.tab === 'collections') {
      delete query.tab;
      return { path: '/build/ontology/collections', hash: to.hash, query, replace: true };
    }
    if (to.query.tab === 'branches') {
      return { path: '/build/ontology/releases', hash: to.hash, query: { ...query, tab: 'branches' }, replace: true };
    }
    if (to.query.tab === 'sdk') {
      return { path: '/admin/system/api-keys', hash: to.hash, query: { ...query, tab: 'sdk' }, replace: true };
    }
  }
  if (to.path === '/admin/system/settings' && to.query.tab === 'operations') {
    const query = { ...to.query };
    delete query.tab;
    return { path: '/admin/system/operations', hash: to.hash, query, replace: true };
  }
});

const VALID_ONTOLOGY_RE = /^[1-9]\d*$/;

async function resolveFallbackOntologyId(app: ReturnType<typeof useAppStore>): Promise<string> {
  if (VALID_ONTOLOGY_RE.test(app.ontologyId)) return app.ontologyId;
  if (!anyReal() || typeof workspaceCatalog !== 'function') return app.ontologyId;
  try {
    const catalog = await workspaceCatalog();
    if (catalog.currentOntologyId && VALID_ONTOLOGY_RE.test(String(catalog.currentOntologyId))) {
      return String(catalog.currentOntologyId);
    }
    const preferred = catalog.items?.find((w) => w.isDefault) ?? catalog.items?.[0];
    return preferred && VALID_ONTOLOGY_RE.test(String(preferred.id)) ? String(preferred.id) : '';
  } catch {
    return '';
  }
}

/** 本体与区权限：身份只来自已恢复的真实会话。 */
router.beforeEach(async (to) => {
  if (to.name === 'login') return;
  const app = useAppStore();
  const hasOntology = Object.prototype.hasOwnProperty.call(to.query, 'ontology');
  const rawOntology = typeof to.query.ontology === 'string' ? to.query.ontology.trim() : '';
  if (anyReal() && to.name === 'home' && !rawOntology && (app.workspaceError || (!app.workspace && !app.workspaceSelectionSaved))) {
    return { name: 'workspaces', query: to.query };
  }
  if (to.name !== 'workspaces' && (!hasOntology || !rawOntology)) {
    const fallbackId = await resolveFallbackOntologyId(app);
    if (VALID_ONTOLOGY_RE.test(fallbackId)) {
      return { path: to.path, hash: to.hash, query: { ...to.query, ontology: fallbackId }, replace: true };
    }
    if (anyReal()) return { name: 'workspaces', replace: true };
    return { path: to.path, hash: to.hash, query: { ...to.query, ontology: app.ontologyId || '1' }, replace: true };
  }
});

let workspaceGuardSeq = 0;
let validatedIdentity = '';
router.beforeResolve(async (to, from) => {
  if (to.name === 'login' || !useAuthStore().authenticated) { validatedIdentity = ''; return; }
  const app = useAppStore();
  const seq = ++workspaceGuardSeq;
  if (to.name === 'workspaces') { app.workspaceLoading = false; return; }
  const id = typeof to.query.ontology === 'string' ? to.query.ontology : '';
  const identity = `${useAuthStore().user?.code}:${id}`;
  if (anyReal() && (identity !== validatedIdentity || app.workspaceError)) {
    app.workspaceLoading = true;
    let workspace;
    let error = '';
    let notFound = false;
    try {
      if (!/^[1-9]\d*$/.test(id)) throw new Error('本体工作空间编号无效');
      workspace = await currentWorkspace(id);
    } catch (e) {
      notFound = isApiError(e) && e.status === 404;
      error = isApiError(e) ? e.message : e instanceof Error ? e.message : '无法加载本体工作空间';
    }
    if (seq !== workspaceGuardSeq) return false;
    if (notFound) {
      if (app.ontologyId === id) app.clearWorkspace();
      if (!from.name || to.name === 'home') {
        const nextId = await resolveFallbackOntologyId(app);
        if (seq !== workspaceGuardSeq) return false;
        app.workspaceLoading = false;
        if (VALID_ONTOLOGY_RE.test(nextId) && nextId !== id) {
          return { path: to.path, hash: to.hash, query: { ...to.query, ontology: nextId }, replace: true };
        }
        return { name: 'workspaces', replace: true };
      }
    }
    invalidateWorkspaceRequests();
    useConfirmStore().settle(false);
    const preview = usePreviewStore();
    if (validatedIdentity || preview.session?.ontologyId !== id) preview.exit();
    resetDraftEdits(); resetDraftState();
    RELEASES.splice(0);
    app.enterWorkspace(id, workspace ?? null, error);
    validatedIdentity = workspace ? identity : '';
    if (workspace) {
      try {
        const release = await loadReleases();
        if (seq !== workspaceGuardSeq) return false;
        if (release.kind === 'empty') app.ontologyNextVersion = release.next ?? '';
        if (release.kind === 'ok') {
          app.ontologyVersion = release.current; app.ontologyPublishedAt = release.publishedAt; app.ontologyNextVersion = release.next;
        }
      } catch (e) { if ((e as Error)?.name !== 'AbortError') console.error('[workspace] 发布版本加载失败', e); }
    }
    if (seq !== workspaceGuardSeq) return false;
    app.workspaceLoading = false;
  }
  const switched = !!from.name && from.name !== 'login' && typeof from.query.ontology === 'string' && from.query.ontology !== id;
  if (switched && Object.keys(to.query).some(key => !['ontology', 'as'].includes(key))) {
    return { path: to.path, query: { ontology: id, ...(to.query.as ? { as: to.query.as } : {}) } };
  }
  if (anyReal() && to.name === 'home' && !app.workspaceError) return { name: app.can('use') ? 'qa-workbench' : app.can('build') ? 'ontology-overview' : 'workspaces', query: to.query };
  if (!app.workspaceError) {
    const pvTo = previewGuard(to);
    if (pvTo) return pvTo;
    const area = areaOf(to.meta.navKey, to.meta.area);
    if (area && !usePreviewStore().active && !app.can(area) && to.name !== 'home') return { name: 'home', query: { ontology: id, ...(to.query.as ? { as: to.query.as } : {}) } };
  }
  const ver = typeof to.query.ver === 'string' ? to.query.ver : null;
  if (ver) app.setViewVersion(ver);
  else if (app.viewVersion && !switched) return { path: to.path, hash: to.hash, query: { ...to.query, ver: app.viewVersion } };
});

/** 记住每个区上次访问的路由（去掉抽屉、确认卡、演示身份参数），切换区时回到这里 */
const TRANSIENT_QUERY = ['drawer', 'drawer2', 'confirm', 'as', 'ver', 'previewAs', 'ontology'];
router.afterEach((to, _from, failure) => {
  if (failure) return;
  const area = areaOf(to.meta.navKey, to.meta.area);
  if (area && to.name !== 'not-found') {
    const query = { ...to.query };
    TRANSIENT_QUERY.forEach((k) => delete query[k]);
    useAppStore().rememberRoute(area, router.resolve({ path: to.path, query }).fullPath);
  }
  const t = (to.meta.title as string) ?? PAGES.find((p) => p.key === to.meta.navKey)?.title;
  document.title = t ? `${t} - 本体智能平台` : '本体智能平台';
});
