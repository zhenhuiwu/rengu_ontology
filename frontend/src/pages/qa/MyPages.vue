<script setup lang="ts">
/**
 * 我的页面与模板库（/use/qa/pages）
 *  页签 我的页面 / 模板库（?tab=templates）；表格 full 分页（我的页面 ?page=，模板库 ?tpage=）
 *  行点击 → 页面抽屉（?page_id=P001&ptab=preview|schedule|share）：卡片预览、数据截至、刷新与订阅、共享
 *  行内动作：重命名（气泡）、共享（抽屉共享页签）、刷新、删除（确认卡）
 *  模板：预览抽屉（?tpl=T001）+ “用此模板新建”气泡
 * 问数工作台“固定到页面”的页面（华东大区销售周报、门店履约看板……）就是这里的前 13 个页面（同一份 QA_PAGE_LIST）。
 * 真接口（开关 qa 且后台可用，qaLive）：列表 P1、详情 P3、新建 P2、重命名 P4、删除 P5、刷新 P6、模板库 P11（src/api/qaPages.ts）；
 * 后台判定未启动后读接口整页回退演示数据；写操作不回退：开关为真时一律调真接口，失败只报错、不改演示数据（qaWriteReal / qaWriteFail，见 qaFallback.ts）。
 */
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message, Modal } from 'ant-design-vue';
import { fitColumns } from '@/tableColumns';
import AppPagination from '@/components/AppPagination.vue';
import { usePagedQuery } from '@/composables/usePagedQuery';
import { useReadonly } from '@/composables/useReadonly';
import { usePreview } from '@/composables/usePreview';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { useConfirmStore } from '@/stores/confirm';
import { paginate } from '@/mock';
import { MY_PAGES, OTHER_PAGES, OWNER_DEPT, PAGE_TEMPLATES, PAGES_CUTOFF, PAGE_SCOPES, freqLabel, type QaPageFull, type QaTemplate, type TplCreate, type RefreshPlan } from '@/mock/qa-pages';
import PageDrawer from './pages/PageDrawer.vue';
import TemplateDrawer from './pages/TemplateDrawer.vue';
import UseTemplatePop from './pages/UseTemplatePop.vue';
import WorkshopWorkspace from './pages/WorkshopWorkspace.vue';
import WorkshopEditor from './pages/WorkshopEditor.vue';
import * as pagesApi from '@/api/qaPages';
import { currentApiContext, isApiError, type PageResult } from '@/api/http';
import { getSessionOptions } from '@/api/qa';
import { qaFallBackIfDown, qaWriteReal, qaWriteFail } from './qaFallback';
import { errText } from './useQaSession';

const route = useRoute();
const router = useRouter();
const q = (k: string) => (typeof route.query[k] === 'string' ? (route.query[k] as string) : '');
const setQuery = (patch: Record<string, string | undefined>) => router.replace({ query: { ...route.query, ...patch } });
const { readonly, reason } = useReadonly();
/* 预览：页面卡片按被预览用户的范围取数 */
const pv = usePreview();
const pvText = computed(() => pv.limited.value.map((o) => `${o.name} ${o.scope}`).join('；') || '全部');
const confirm = useConfirmStore();

const pageContextKey = () => JSON.stringify(currentApiContext());
const pages = reactive<QaPageFull[]>(qaWriteReal.value ? [] : [...MY_PAGES, ...OTHER_PAGES].map((p) => ({ ...p })));
/** 列表可见：平时是我（王敏）的页面；预览时是被预览用户自己的页面 + 共享给他的 */
const ME = '王敏';
const visible = (p: QaPageFull) => {
  const who = pv.active.value ? pv.userName.value : ME;
  const dept = pv.active.value ? (pv.session.value?.user.dept ?? '') : OWNER_DEPT[ME];
  if (p.owner === who) return true;
  if (!pv.active.value) return false;
  return (p.share.mode === '指定成员' && p.share.members.some((m) => m.name === who)) || (p.share.mode === '所在部门' && !!dept && dept.includes(OWNER_DEPT[p.owner] ?? '-'));
};
const tab = computed({ get: () => (q('tab') === 'templates' ? 'templates' : 'pages'), set: (v: string) => setQuery({ tab: v === 'templates' ? 'templates' : undefined }) });

/* ── 我的页面 ── */
const kw = computed({ get: () => q('kw'), set: (v: string) => setQuery({ kw: v || undefined }) });
const srcF = computed({ get: () => q('src') || undefined, set: (v?: string) => setQuery({ src: v || undefined }) });
const shareF = computed({ get: () => q('share') || undefined, set: (v?: string) => setQuery({ share: v || undefined }) });
const statusF = computed({ get: () => q('status') || undefined, set: (v?: string) => setQuery({ status: v || undefined }) });
const rows = computed(() => pages.filter((p) => visible(p) && (!kw.value || p.name.includes(kw.value))
  && (!srcF.value || p.sourceKind === srcF.value)
  && (!shareF.value || (shareF.value === '已共享' ? p.share.mode !== '仅自己' : p.share.mode === '仅自己'))
  && (!statusF.value || p.status === statusF.value)));
const pq = usePagedQuery({ defaultSize: 10, filters: [kw, srcF, shareF, statusF] });
const paged = computed(() => (qaWriteReal.value ? { items: live.list?.items ?? [], total: live.list?.total ?? 0 } : paginate(rows.value, { page: pq.page.value, size: pq.size.value })));

/* ── 真接口 ── */
const live = reactive<{ list: pagesApi.PageList | null; count: number; tpls: PageResult<QaTemplate> | null; cur: QaPageFull | null }>({ list: null, count: 0, tpls: null, cur: null });
let lseq = 0;
async function loadList() {
  const my = ++lseq;
  live.list = null; live.count = 0;
  if (!qaWriteReal.value) return;
  const query = { kw: kw.value || undefined, src: srcF.value, share: shareF.value, status: statusF.value, page: pq.page.value, size: pq.size.value };
  try {
    const [r, all] = await Promise.all([
      pagesApi.listPages(query),
      pagesApi.listPages({ page: 1, size: 1 }),
    ]);
    if (my !== lseq) return;
    live.count = all.total;
    const lastPage = Math.max(1, Math.ceil(r.total / query.size));
    if (query.page > lastPage) { pq.page.value = lastPage; return; }
    live.list = r;
  } catch (e) { if (my === lseq && !qaFallBackIfDown(e)) message.error(`页面列表加载失败：${errText(e)}`); }
}
watch([qaWriteReal, kw, srcF, shareF, statusF, pq.page, pq.size, pageContextKey], loadList, { immediate: true });
let cseq = 0;
const workshopId = computed(() => q('workshop'));
const detailId = computed(() => workshopId.value || q('page_id'));
const workshopForm = ref(false), workshopBase = ref<pagesApi.PageAccess>();
const detailError = ref('');
let contextOfDetail = '';
async function loadCur() {
  const my = ++cseq;
  const id = detailId.value, key = pageContextKey();
  if (live.cur?.id !== id || contextOfDetail !== key) live.cur = null;
  contextOfDetail = key; detailError.value = '';
  if (!qaWriteReal.value || !id) { live.cur = null; return; }
  try {
    const r = await pagesApi.getPage(id);
    if (my !== cseq) return;
    live.cur = r;
    if (pagesApi.access(r).pageType === 'workshop' && !workshopId.value && (!q('ptab') || q('ptab') === 'preview')) {
      await setQuery({workshop:r.id,page_id:undefined,ptab:undefined});
    } else if (workshopId.value && pagesApi.access(r).pageType !== 'workshop') {
      await setQuery({workshop:undefined,page_id:r.id});
    }
  } catch (e) {
    if (my === cseq) {
      live.cur = null;
      if (isApiError(e) && e.status === 404) {
        detailError.value = '';
        message.info('该页面已被删除或不存在，已返回页面列表');
        await setQuery({ page_id: undefined, workshop: undefined, ptab: undefined });
        return;
      }
      detailError.value = errText(e);
      if (!qaFallBackIfDown(e)) message.error(`页面加载失败：${detailError.value}`);
    }
  }
}
watch([qaWriteReal, detailId, pageContextKey], loadCur, { immediate: true });
watch(pageContextKey,()=>{workshopForm.value=false;workshopBase.value=undefined;},{flush:'sync'});
/** 写操作（开关 qa 为真时，不看后台是否判定未启动）：成功返回结果；失败（含后台未启动）只提示并返回 undefined。
 *  写操作不回退：不改演示数据、不假装成功、不走 qaFallBackIfDown（不把整页切到演示数据） */
async function call<T>(fn: () => Promise<T>, what: string): Promise<T | undefined> {
  const key = pageContextKey();
  try { const result = await fn(); return key === pageContextKey() ? result : undefined; }
  catch (e) { if (key === pageContextKey()) qaWriteFail(what, e); return undefined; }
}
/** 列表行和抽屉里的同一页面一起更新 */
function patchLive(id: string, patch: Partial<QaPageFull>) {
  live.list?.items.filter((x) => x.id === id).forEach((x) => Object.assign(x, patch));
  if (live.cur?.id === id) Object.assign(live.cur, patch);
}
const mockOf = (p: QaPageFull) => pages.find((x) => x.id === p.id);
const cols = fitColumns([
  { title: '页面名称', key: 'name', width: 200, ellipsis: true },
  { title: '卡片 / 组件', key: 'cards', width: 92, align: 'right' },
  { title: '范围', dataIndex: 'scope', key: 'scope', width: 92 },
  { title: '来源', key: 'source', width: 170, ellipsis: true },
  { title: '刷新计划', key: 'refresh', width: 120 },
  { title: '订阅', key: 'sub', width: 100 },
  { title: '共享', key: 'share', width: 88 },
  { title: '数据截至', key: 'asof', width: 112 },
  { title: '状态', key: 'status', width: 84 },
  { title: '操作', key: 'op', width: 224, fixed: 'right' as const },
]);
const shareText = (p: QaPageFull) => (p.share.mode === '仅自己' ? '仅自己' : p.share.mode === '所在部门' ? '所在部门' : `${p.share.members.length} 位成员`);
const stCls = (s: string) => (s === '刷新失败' ? 'tl-failed' : 'c-2');
function pageItemCount(page: QaPageFull) {
  const { pageType, workshopComponentCount } = pagesApi.access(page);
  return pageType === 'workshop' ? workshopComponentCount ?? '—' : page.cards.length;
}
function pageCutoff(page: QaPageFull) {
  if (pagesApi.access(page).workshopReadsOnOpen) return currentApiContext().ver ? '按版本查询' : '打开时查询';
  return page.dataAsOf?.slice(5) ?? '—';
}

/* 抽屉 */
const current = computed(() => (qaWriteReal.value ? live.cur ?? undefined : pages.find((p) => p.id === q('page_id'))));
function openWorkshop(id:string){return setQuery({workshop:id,page_id:undefined,ptab:undefined,tab:undefined,tpl:undefined});}
const openPage = (p: QaPageFull, ptab?: string) => pagesApi.access(p).pageType === 'workshop' && !ptab ? openWorkshop(p.id)
  : setQuery({ page_id: p.id, ptab: ptab && ptab !== 'preview' ? ptab : undefined, tpl: undefined });
const closePage = () => setQuery({ page_id: undefined, ptab: undefined });
function openWorkshopEditor(page?:QaPageFull) { if(!qaWriteReal.value || readonly.value)return;workshopBase.value=page?pagesApi.access(page):undefined;workshopForm.value=true; }
async function workshopSaved(page:pagesApi.PageAccess) {
  workshopForm.value=false; workshopBase.value=undefined; live.cur=page;
  await openWorkshop(page.id); void loadList();
}
const ptab = computed({ get: () => q('ptab') || 'preview', set: (v: string) => setQuery({ ptab: v === 'preview' ? undefined : v }) });

/* 动作 */
const NOW = '2026-10-25 17:10';
async function refresh(p0: QaPageFull) {
  if (qaWriteReal.value) {
    if (readonly.value || !pagesApi.access(p0).canRefresh) return;
    const key = pageContextKey();
    const result = await call(() => pagesApi.refreshPage(p0.id), '刷新页面');
    if (!result || key !== pageContextKey()) return;
    patchLive(p0.id, result);
    if (result.status === '刷新失败') message.error(result.statusNote || '刷新失败，原结果保留');
    else message.success('页面已按当前权限刷新');
    await loadList(); return;
  }
  const p = mockOf(p0); if (!p) return;
  p.lastRefresh = NOW; p.dataAsOf = PAGES_CUTOFF;
  if (p.status === '刷新失败') { p.status = p.cards.some((c) => c.pending) ? '口径待更新' : '正常'; p.statusNote = p.cards.find((c) => c.pending)?.pending; }
  message.success(`已刷新「${p.name}」，数据截至 ${PAGES_CUTOFF}`);
}
function confirmDiscardDraft(): Promise<boolean> {
  return new Promise((resolve) => {
    Modal.confirm({
      title: '有未保存的修改',
      content: '关闭后，本次修改不会保存。',
      okText: '放弃修改',
      cancelText: '继续编辑',
      zIndex: 1100,
      okButtonProps: { danger: true },
      onOk: () => resolve(true),
      onCancel: () => resolve(false),
    });
  });
}
const renameTarget = ref<QaPageFull>();
const renameVal = ref('');
const initialRenameVal = ref('');
const renameBusy = ref(false);
function openRename(p: QaPageFull) { renameTarget.value = p; renameVal.value = p.name; initialRenameVal.value = p.name; }
async function cancelRename() {
  if (renameBusy.value) return;
  if (renameVal.value !== initialRenameVal.value && !(await confirmDiscardDraft())) return;
  renameTarget.value = undefined;
}
async function submitRename() {
  if (!renameTarget.value || !renameVal.value.trim() || renameBusy.value) return;
  await rename(renameTarget.value, renameVal.value.trim());
}
async function rename(p0: QaPageFull, name: string) {
  if (renameBusy.value) return;
  if (qaWriteReal.value) {
    renameBusy.value = true;
    try {
      const r = await call(() => pagesApi.renamePage(p0.id, name), '重命名');
      if (r === undefined) return;
      const old = p0.name; patchLive(p0.id, r); renameTarget.value = undefined; message.success(`已将「${old}」重命名为「${r.name}」`);
    } finally { renameBusy.value = false; }
    return;
  }
  const p = mockOf(p0); if (!p) return;
  if (pages.some((x) => x.id !== p.id && x.name === name)) { message.warning(`已有同名页面「${name}」`); return; }
  const old = p.name; p.name = name; renameTarget.value = undefined; message.success(`已将「${old}」重命名为「${name}」`);
}
async function remove(p: QaPageFull) {
  const shared = p.share.mode !== '仅自己';
  const workshop = pagesApi.access(p).pageType === 'workshop';
  const ok = await confirm.ask({
    title: '删除页面', target: `${p.name}（${p.id}）`, danger: true, okText: '删除', tag: '不可恢复',
    fields: [
      { label: workshop ? '组件' : '卡片', value: workshop ? String(pageItemCount(p)) : `${p.cards.length} 张` },
      { label: '共享', value: shareText(p) },
      { label: '订阅', value: p.sub?.on ? `${p.sub.channel} · ${p.sub.receivers.length} 人` : '未开启' },
    ],
    impact: `${shared ? '被共享人将无法再打开此页面，' : ''}${p.sub?.on ? '订阅推送随之停止，' : ''}定时刷新停止。问数会话里的原始回答不受影响。`,
    irreversible: true,
  });
  if (!ok) return;
  if (qaWriteReal.value) {
    const r = await call(() => pagesApi.deletePage(p.id).then(() => true), '删除');
    if (r === undefined) return;
    if (detailId.value === p.id) await setQuery({page_id:undefined,workshop:undefined,ptab:undefined}); message.success(`已删除「${p.name}」`); await loadList(); return;
  }
  const i = pages.findIndex((x) => x.id === p.id); if (i >= 0) pages.splice(i, 1);
  if (q('page_id') === p.id) closePage();
  message.success(`已删除「${p.name}」`);
}

/* 新建空白页面 */
/* 从问数工作台“把会话整理成页面”进入时带 ?newName=，直接打开新建并填好名称 */
const newOpen = ref(!!q('newName'));
const newName = ref(q('newName'));
const initialNewName = ref(q('newName'));
const newScope = ref(qaWriteReal.value ? '' : '华东大区');
const initialNewScope = ref(qaWriteReal.value ? '' : '华东大区');
const creatingPage = ref(false);
const scopeChoices = ref<string[]>(qaWriteReal.value ? [] : PAGE_SCOPES);
function openNewModal() {
  if (readonly.value) return;
  newName.value = '';
  initialNewName.value = '';
  if (!qaWriteReal.value) newScope.value = scopeChoices.value[0] ?? '华东大区';
  initialNewScope.value = newScope.value;
  newOpen.value = true;
}
async function cancelNew() {
  if (creatingPage.value) return;
  if ((newName.value !== initialNewName.value || (!qaWriteReal.value && newScope.value !== initialNewScope.value)) && !(await confirmDiscardDraft())) return;
  newOpen.value = false;
}
watch([tab, pageContextKey], () => { newOpen.value = false; renameTarget.value = undefined; creatingPage.value = false; renameBusy.value = false; });
let scopeSeq = 0;
async function loadPageOptions() {
  const my = ++scopeSeq;
  if (!qaWriteReal.value) return;
  scopeChoices.value = []; newScope.value = '';
  try {
    const result = await getSessionOptions();
    if (my !== scopeSeq) return;
    scopeChoices.value = result.scopes.map((s) => s.value);
    newScope.value = scopeChoices.value[0] ?? '';
  } catch (e) { if (my === scopeSeq) message.error(`页面范围加载失败：${errText(e)}`); }
}
watch([qaWriteReal, pageContextKey], loadPageOptions, { immediate: true });
async function createBlank() {
  if (creatingPage.value || !newName.value.trim()) return;
  if (qaWriteReal.value) {
    const sourceSessionId = q('source_session') || undefined;
    creatingPage.value = true;
    try {
      const r = await call(() => pagesApi.createPage({ name: newName.value.trim(), scope: '当前数据权限', sourceSessionId }), '新建页面');
      if (r === undefined) return;
      newOpen.value = false; newName.value = ''; initialNewName.value = ''; message.success(sourceSessionId ? '会话已整理为真实页面' : '空白页面已创建');
      setQuery({ newName: undefined, source_session: undefined, page_intent: undefined, page_id: r.id, ptab: sourceSessionId && q('page_intent') === 'share' ? 'share' : 'preview' }); await loadList();
    } finally { creatingPage.value = false; }
    return;
  }
  const id = nextId();
  pages.unshift({ id, name: newName.value.trim(), owner: 'admin', scope: newScope.value, sourceKind: '手动新建', source: '手动新建', cards: [], dataAsOf: PAGES_CUTOFF, lastRefresh: NOW, updatedAt: NOW,
    refresh: { freq: '每天', time: '08:00', onFail: '保留上次结果' }, sub: { on: false, channel: '邮件', receivers: [], when: '每次刷新后', onlyChanged: false },
    share: { mode: '仅自己', members: [], link: false, allowExport: true }, status: '正常', views: 0 });
  newOpen.value = false; newName.value = ''; initialNewName.value = '';
  message.success('已新建空白页面，可在问数工作台把回答卡片固定到这里');
}
const nextId = () => `P${String(Math.max(...pages.map((p) => Number(p.id.slice(1))), 0) + 1).padStart(3, '0')}`;

/* ── 模板库 ── */
const tkw = computed({ get: () => q('tkw'), set: (v: string) => setQuery({ tkw: v || undefined }) });
const sceneF = computed({ get: () => q('scene') || undefined, set: (v?: string) => setQuery({ scene: v || undefined }) });
const SCENES = computed(() => [...new Set((qaWriteReal.value ? live.tpls?.items ?? [] : PAGE_TEMPLATES).map((t) => t.scene))]);
const trows = computed(() => PAGE_TEMPLATES.filter((t) => (!tkw.value || t.name.includes(tkw.value)) && (!sceneF.value || t.scene === sceneF.value)));
const tq = usePagedQuery({ defaultSize: 10, filters: [tkw, sceneF], prefix: 't' });
const tpaged = computed(() => (qaWriteReal.value ? { items: live.tpls?.items ?? [], total: live.tpls?.total ?? 0 } : paginate(trows.value, { page: tq.page.value, size: tq.size.value })));
let tseq = 0;
async function loadTpls() {
  const my = ++tseq;
  live.tpls = null;
  if (!qaWriteReal.value || tab.value !== 'templates') return;
  try {
    const result = await pagesApi.listTemplates({ kw: tkw.value || undefined, scene: sceneF.value, page: tq.page.value, size: tq.size.value });
    if (my !== tseq) return;
    const lastPage = Math.max(1, Math.ceil(result.total / tq.size.value));
    if (tq.page.value > lastPage) { tq.page.value = lastPage; return; }
    live.tpls = result;
  } catch (e) { if (my === tseq && !qaFallBackIfDown(e)) message.error(`模板库加载失败：${errText(e)}`); }
}
watch([qaWriteReal, tab, tkw, sceneF, tq.page, tq.size, pageContextKey], loadTpls, { immediate: true });
const tcols = fitColumns([
  { title: '模板名称', key: 'name', width: 200 },
  { title: '场景', dataIndex: 'scene', key: 'scene', width: 96 },
  { title: '卡片', key: 'cards', width: 64, align: 'right' },
  { title: '包含指标', key: 'caliber', ellipsis: true },
  { title: '提供方', key: 'provider', width: 150 },
  { title: '使用次数', key: 'uses', width: 96, align: 'right' },
  { title: '更新时间', key: 'updatedAt', width: 110 },
  { title: '操作', key: 'op', width: 260 },
]);
const tplCur = computed(() => qaWriteReal.value ? live.tpls?.items.find((t) => t.id === q('tpl')) : PAGE_TEMPLATES.find((t) => t.id === q('tpl')));
const templateEditing = ref<QaTemplate | null>(null), templateBusy = ref(false), templateError = ref('');
const templateForm = reactive({ name: '', scene: '', desc: '', cards: [] as { key: string; title: string }[] });
const templateDirty = computed(() => {
  const item = templateEditing.value;
  return !!item && JSON.stringify(templateForm) !== JSON.stringify({ name: item.name, scene: item.scene, desc: item.desc,
    cards: item.cards.map(card => ({ key: card.key, title: card.title })) });
});
useUnsavedGuard(templateDirty);
let templateContext = '';
let templateRevision = 0;
function editTemplate(item: QaTemplate) {
  if (readonly.value || templateBusy.value || !pagesApi.templateAccess(item).canManage) return;
  templateRevision++;
  templateEditing.value = item; templateContext = pageContextKey(); templateError.value = '';
  Object.assign(templateForm, { name: item.name, scene: item.scene, desc: item.desc,
    cards: item.cards.map(card => ({ key: card.key, title: card.title })) });
}
function moveTemplateCard(index: number, direction: number) {
  const next = index + direction;
  if (readonly.value || templateBusy.value || next < 0 || next >= templateForm.cards.length) return;
  [templateForm.cards[index], templateForm.cards[next]] = [templateForm.cards[next], templateForm.cards[index]];
}
async function cancelTemplate() {
  const item = templateEditing.value, key = templateContext, revision = templateRevision;
  if (!item || templateBusy.value) return;
  if (templateDirty.value && !await confirmDiscardDraft()) return;
  if (key === pageContextKey() && revision === templateRevision) templateEditing.value = null;
}
async function saveTemplate() {
  const item = templateEditing.value, key = templateContext, revision = templateRevision;
  const current = () => key === pageContextKey() && revision === templateRevision;
  if (!item || readonly.value || templateBusy.value || key !== pageContextKey()) return;
  const version = pagesApi.templateAccess(item).lockVersion;
  if (!version) { templateError.value = '请刷新模板后重新编辑'; return; }
  templateBusy.value = true; templateError.value = '';
  try {
    const cardsChanged = JSON.stringify(templateForm.cards) !== JSON.stringify(item.cards.map(card => ({ key: card.key, title: card.title })));
    await pagesApi.updateTemplate(item.id, { name: templateForm.name.trim(), scene: templateForm.scene.trim(), desc: templateForm.desc,
      lockVersion: version, ...(cardsChanged ? { cards: templateForm.cards.map(card => ({ ...card })) } : {}) });
    if (!current()) return;
    templateEditing.value = null; message.success('模板已保存'); await loadTpls();
  } catch (cause) { if (current()) templateError.value = errText(cause); }
  finally { if (current()) templateBusy.value = false; }
}
async function removeTemplate(item: QaTemplate) {
  const key = pageContextKey(), revision = templateRevision, access = pagesApi.templateAccess(item);
  const current = () => key === pageContextKey() && revision === templateRevision;
  if (readonly.value || templateBusy.value || !access.canManage || !access.lockVersion) return;
  const ok = await confirm.ask({ title: '删除模板', target: item.name, danger: true, okText: '删除', impact: '删除后无法恢复。已生成的页面继续保留自己的卡片。' });
  if (!ok || !current() || readonly.value || templateBusy.value) return;
  templateBusy.value = true;
  try {
    await pagesApi.deleteTemplate(item.id, access.lockVersion);
    if (!current()) return;
    if (q('tpl') === item.id) await setQuery({ tpl: undefined });
    if (!current()) return;
    const lastPage = Math.max(1, Math.ceil((tpaged.value.total - 1) / tq.size.value));
    if (tq.page.value > lastPage) tq.page.value = lastPage;
    else await loadTpls();
    if (current()) message.success('模板已删除');
  } catch (cause) { if (current()) message.error(`删除失败：${errText(cause)}`); }
  finally { if (current()) templateBusy.value = false; }
}
watch(pageContextKey, () => { templateRevision++; templateEditing.value = null; templateBusy.value = false; templateError.value = ''; }, { flush: 'sync' });
onBeforeUnmount(() => { templateRevision++; tseq++; lseq++; cseq++; });
const openTpl = (t: QaTemplate) => setQuery({ tpl: t.id, page_id: undefined, ptab: undefined });
async function templateCreated(id: string) { setQuery({ tab: undefined, tpl: undefined, page_id: id, ptab: 'preview' }); await loadList(); await loadTpls(); }
async function fromTemplate(e: TplCreate) {
  if (qaWriteReal.value) {
    const r = await call(() => pagesApi.createPage({ name: e.name, scope: e.scope, template: { id: e.tpl.id, caliber: e.caliber, refresh: pagesApi.planOf(e.refresh) } }), '用模板新建');
    if (r === undefined) return;
    setQuery({ tab: undefined, tpl: undefined, page_id: r.id }); message.success(`已用模板「${e.tpl.name}」新建「${r.name}」`); await loadList(); return;
  }
  const id = nextId();
  const refresh: RefreshPlan = e.refresh.startsWith('每小时') ? { freq: '每小时', time: '整点', onFail: '保留上次结果' } : e.refresh.startsWith('每周') ? { freq: '每周', weekday: '周一', time: '08:00', onFail: '保留上次结果' } : e.refresh.startsWith('手动') ? { freq: '手动', time: '--', onFail: '保留上次结果' } : { freq: '每天', time: '08:00', onFail: '保留上次结果' };
  const cards = e.tpl.cards.map((c, i) => ({ ...c, key: `${id}-C${i + 1}` }));
  pages.unshift({ id, name: e.name, owner: 'admin', scope: e.scope, sourceKind: '模板', source: `模板「${e.tpl.name}」· ${e.caliber}`, cards, dataAsOf: PAGES_CUTOFF, lastRefresh: NOW, updatedAt: NOW,
    refresh, sub: { on: false, channel: '邮件', receivers: [], when: '每次刷新后', onlyChanged: false }, share: { mode: '仅自己', members: [], link: false, allowExport: true },
    status: cards.some((c) => c.pending) ? '口径待更新' : '正常', statusNote: cards.find((c) => c.pending)?.pending, views: 0 });
  router.replace({ query: { tab: undefined, page_id: id } });
  message.success(`已用模板「${e.tpl.name}」新建「${e.name}」`);
}
const rowProps = (p: QaPageFull) => ({ class: p.id === q('page_id') ? 'mp-row-on' : '', onClick: () => openPage(p) });
const trowProps = (t: QaTemplate) => ({ class: t.id === q('tpl') ? 'mp-row-on' : '', onClick: () => openTpl(t) });
const pageCount = computed(() => (qaWriteReal.value ? live.count : pages.filter(visible).length));
const tplCount = computed(() => (qaWriteReal.value ? live.tpls?.total ?? 0 : PAGE_TEMPLATES.length));
const cutoff = computed(() => {
  if (!qaWriteReal.value) return PAGES_CUTOFF;
  const pagesWithSnapshots = (live.list?.items ?? []).filter(p => pagesApi.access(p).pageType !== 'workshop' || p.cards.length);
  const dates = pagesWithSnapshots.map(p => p.dataAsOf).filter(Boolean).sort();
  return dates.length && dates.length === pagesWithSnapshots.length ? dates[0] : '—';
});
</script>

<template>
  <Teleport v-if="!qaWriteReal || (!workshopId && !workshopForm)" defer to="#page-extra">
    <a-space>
      <span class="t-12 c-3">本页卡片数据截至 <span class="num">{{ cutoff }}</span></span>
      <a-button @click="router.push('/use/qa/workbench')">去问数工作台</a-button>
      <a-tooltip :title="reason"><a-button type="primary" :disabled="readonly" @click="openNewModal">新建页面</a-button></a-tooltip>
      <a-button v-if="qaWriteReal" :disabled="readonly" @click="openWorkshopEditor()">新建操作页</a-button>
    </a-space>
  </Teleport>

  <template v-if="qaWriteReal && workshopForm">
    <WorkshopEditor
      :key="pageContextKey() + (workshopBase?.id || 'new')"
      :page="workshopBase"
      :readonly="readonly"
      @close="workshopForm = false; workshopBase = undefined"
      @saved="workshopSaved"
    />
  </template>
  <template v-else-if="qaWriteReal && workshopId">
    <WorkshopWorkspace v-if="live.cur" :key="pageContextKey()+workshopId" :page="pagesApi.access(live.cur)" :readonly="readonly" @close="setQuery({workshop:undefined,page_id:undefined,ptab:undefined})" @settings="setQuery({page_id:workshopId,ptab:'preview'})" @changed="workshopSaved" />
    <div v-else class="panel ws-loading"><a-alert v-if="detailError" type="warning" :message="detailError" show-icon /><a-spin v-else />
      <a-button type="link" @click="setQuery({workshop:undefined,page_id:undefined,ptab:undefined})">返回我的页面</a-button>
      <a-button v-if="detailError" @click="loadCur">重新读取</a-button>
    </div>
  </template>
  <div v-else class="panel mp">
    <a-tabs v-model:active-key="tab" class="mp-tabs">
      <a-tab-pane key="pages" :tab="pv.active.value ? `${pv.userName.value} 的页面` : '我的页面'" />
      <a-tab-pane key="templates" tab="模板库" />
    </a-tabs>

    <template v-if="tab === 'pages'">
      <div class="mp-filters">
        <a-input-search v-model:value="kw" allow-clear placeholder="搜索页面名称" class="mp-kw" />
        <a-select v-model:value="srcF" allow-clear placeholder="来源" class="mp-sel" :options="['问数工作台', '模板', '手动新建'].map((s) => ({ value: s, label: s }))" />
        <a-select v-model:value="shareF" allow-clear placeholder="共享" class="mp-sel" :options="['已共享', '仅自己'].map((s) => ({ value: s, label: s }))" />
        <a-select v-model:value="statusF" allow-clear placeholder="状态" class="mp-sel" :options="['正常', '口径待更新', '刷新失败'].map((s) => ({ value: s, label: s }))" />
        <span v-if="pv.active.value" class="t-12 c-2 mp-hint">{{ pv.userName.value }} 的数据范围：{{ pvText }}，卡片只显示范围内数据</span>
      </div>
      <div class="mp-table" :class="{ 'paged-scroll': pq.overflow.value }">
        <a-table size="small" row-key="id" :columns="cols" :data-source="paged.items" :pagination="false" :custom-row="rowProps" :scroll="{ x: 1180 }" :locale="{ emptyText: '没有符合条件的页面' }">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'name'">
              <span class="c-1">{{ record.name }}</span>
              <span v-if="pagesApi.access(record).pageType==='workshop'" class="mp-tag t-12 c-3">操作页</span>
              <a-tag v-if="pv.active.value && record.owner !== pv.userName.value" class="mp-tag">{{ record.owner }} 共享</a-tag>
            </template>
            <span v-else-if="column.key === 'cards'" class="num">{{ pageItemCount(record) }}</span>
            <span v-else-if="column.key === 'source'" class="c-2" :title="record.source">{{ record.source }}</span>
            <span v-else-if="column.key === 'refresh'" class="c-2">{{ freqLabel(record.refresh) }}{{ qaWriteReal && record.refresh.freq !== '手动' && !pagesApi.access(record).scheduleActive ? '（未排定）' : '' }}</span>
            <span v-else-if="column.key === 'sub'" class="c-2">{{ !record.sub?.on ? '未开启' : qaWriteReal && (record.sub.channel !== '站内信' || !pagesApi.access(record).subscriptionActive) ? `${record.sub.channel}（未启用）` : `${record.sub.channel} · ${record.sub.receivers.length ? `${record.sub.receivers.length} 人` : '页面拥有者'}` }}</span>
            <span v-else-if="column.key === 'share'" class="c-2">{{ shareText(record) }}</span>
            <span v-else-if="column.key === 'asof'" class="num c-2">{{ pageCutoff(record) }}</span>
            <span v-else-if="column.key === 'status'" :class="stCls(record.status)" :title="record.statusNote">{{ record.status }}</span>
            <span v-else-if="column.key === 'op'" class="mp-ops" @click.stop>
              <a-tooltip :title="reason || (qaWriteReal ? pagesApi.access(record).refreshUnavailableReason : '')"><a-button type="link" size="small" :disabled="readonly || (qaWriteReal && !pagesApi.access(record).canRefresh)" @click="refresh(record)">刷新</a-button></a-tooltip>
              <a-tooltip :title="reason"><a-button type="link" size="small" :disabled="readonly || (qaWriteReal && !pagesApi.access(record).canEdit)" @click="openRename(record)">重命名</a-button></a-tooltip>
              <a-button type="link" size="small" @click="openPage(record, 'share')">共享</a-button>
              <a-tooltip :title="reason"><a-button type="link" size="small" class="mp-del" :disabled="readonly || (qaWriteReal && !pagesApi.access(record).canShare)" @click="remove(record)">删除</a-button></a-tooltip>
            </span>
          </template>
        </a-table>
      </div>
      <AppPagination v-model:page="pq.page.value" v-model:size="pq.size.value" variant="full" :total="paged.total" :default-size="pq.defaultSize" unit="个页面" :empty="false" class="mp-pager" />
    </template>

    <template v-else>
      <div class="mp-filters">
        <a-input-search v-model:value="tkw" allow-clear placeholder="搜索模板名称" class="mp-kw" />
        <a-select v-model:value="sceneF" allow-clear placeholder="场景" class="mp-sel" :options="SCENES.map((s) => ({ value: s, label: s }))" />
      </div>
      <div class="mp-table" :class="{ 'paged-scroll': tq.overflow.value }">
        <a-table size="small" row-key="id" :columns="tcols" :data-source="tpaged.items" :pagination="false" :custom-row="trowProps" :locale="{ emptyText: '没有符合条件的模板' }">
          <template #bodyCell="{ column, record }">
            <span v-if="column.key === 'name'" class="c-1">{{ record.name }}</span>
            <span v-else-if="column.key === 'cards'" class="num">{{ record.cards.length }}</span>
            <span v-else-if="column.key === 'caliber'" class="c-2" :title="[...new Set(record.cards.map((c: any) => c.metric).filter(Boolean))].join('、')">{{ [...new Set(record.cards.map((c: any) => c.metric).filter(Boolean))].join('、') }}</span>
            <span v-else-if="column.key === 'provider'" class="c-2">{{ record.provider }}</span>
            <span v-else-if="column.key === 'uses'" class="num">{{ record.uses }}</span>
            <span v-else-if="column.key === 'updatedAt'" class="num c-2">{{ record.updatedAt }}</span>
            <span v-else-if="column.key === 'op'" class="mp-ops" @click.stop>
              <a-button type="link" size="small" @click="openTpl(record)">预览</a-button>
              <UseTemplatePop :tpl="record" :disabled="readonly" :reason="reason" @create="fromTemplate" @created="templateCreated" />
              <a-button v-if="qaWriteReal && pagesApi.templateAccess(record).canManage" type="link" size="small" :disabled="readonly || templateBusy" @click="editTemplate(record)">编辑</a-button>
              <a-button v-if="qaWriteReal && pagesApi.templateAccess(record).canManage" type="link" danger size="small" :disabled="readonly || templateBusy" @click="removeTemplate(record)">删除</a-button>
            </span>
          </template>
        </a-table>
      </div>
      <AppPagination v-model:page="tq.page.value" v-model:size="tq.size.value" variant="full" :total="tpaged.total" :default-size="tq.defaultSize" unit="个模板" :empty="false" class="mp-pager" />
    </template>
  </div>

  <PageDrawer :page="q('page_id') && !workshopForm ? current : undefined" v-model:tab="ptab" :readonly="readonly" :reason="reason" @close="closePage" @refresh="refresh" @rename="rename" @remove="remove" @open-workshop="openWorkshop" @edit-workshop="openWorkshopEditor" @changed="() => { loadList(); loadCur(); loadTpls(); }" />
  <TemplateDrawer :tpl="tplCur" :readonly="readonly" :reason="reason" @close="setQuery({ tpl: undefined })" @create="fromTemplate" @created="templateCreated" />
  <a-modal :open="!!templateEditing" title="编辑模板" ok-text="保存" cancel-text="取消" :width="'min(640px, 94vw)'" :confirm-loading="templateBusy" :closable="!templateBusy" :mask-closable="false" :keyboard="!templateBusy" :cancel-button-props="{ disabled: templateBusy }" :ok-button-props="{ disabled: readonly || templateBusy || !templateForm.name.trim() || !templateForm.scene.trim() || templateForm.cards.some(card => !card.title.trim()) }" @ok="saveTemplate" @cancel="cancelTemplate">
    <a-alert v-if="templateError" type="error" :message="templateError" show-icon />
    <a-form layout="vertical">
      <a-form-item label="模板名称" required><a-input v-model:value="templateForm.name" :disabled="readonly || templateBusy" :maxlength="60" /></a-form-item>
      <a-form-item label="场景" required><a-input v-model:value="templateForm.scene" :disabled="readonly || templateBusy" :maxlength="32" /></a-form-item>
      <a-form-item label="说明"><a-textarea v-model:value="templateForm.desc" :disabled="readonly || templateBusy" :maxlength="5000" /></a-form-item>
      <a-form-item label="卡片标题和顺序">
        <div v-for="(card, index) in templateForm.cards" :key="card.key" class="template-card-edit">
          <a-input v-model:value="card.title" :aria-label="`卡片${index + 1}标题`" :maxlength="60" :disabled="readonly || templateBusy" />
          <a-button :disabled="readonly || templateBusy || index === 0" @click="moveTemplateCard(index, -1)">上移</a-button>
          <a-button :disabled="readonly || templateBusy || index === templateForm.cards.length - 1" @click="moveTemplateCard(index, 1)">下移</a-button>
          <a-button danger :disabled="readonly || templateBusy" @click="templateForm.cards.splice(index, 1)">移除</a-button>
        </div>
      </a-form-item>
    </a-form>
  </a-modal>
  <a-modal
    :open="newOpen"
    :title="q('source_session') ? '把会话整理成页面' : '新建空白页面'"
    ok-text="新建"
    cancel-text="取消"
    :width="'min(480px, 94vw)'"
    :confirm-loading="creatingPage"
    :closable="!creatingPage"
    :mask-closable="false"
    :keyboard="!creatingPage"
    :cancel-button-props="{ disabled: creatingPage }"
    :ok-button-props="{ disabled: readonly || !newName.trim() }"
    @ok="createBlank"
    @cancel="cancelNew"
  >
    <a-form layout="vertical" :disabled="creatingPage || readonly">
      <a-form-item label="页面名称" required><a-input v-model:value="newName" :maxlength="30" placeholder="例如：华东复购分析" @press-enter="createBlank" /></a-form-item>
      <a-form-item label="范围">
        <span v-if="qaWriteReal" class="c-2">保留原卡片条件，按当前数据权限读取</span>
        <a-select v-else v-model:value="newScope" :options="scopeChoices.map((s) => ({ value: s, label: s }))" />
      </a-form-item>
    </a-form>
  </a-modal>
  <a-modal
    :open="!!renameTarget"
    title="重命名页面"
    ok-text="确定"
    cancel-text="取消"
    :width="'min(480px, 94vw)'"
    :confirm-loading="renameBusy"
    :closable="!renameBusy"
    :mask-closable="false"
    :keyboard="!renameBusy"
    :cancel-button-props="{ disabled: renameBusy }"
    :ok-button-props="{ disabled: readonly || !renameVal.trim() }"
    @ok="submitRename"
    @cancel="cancelRename"
  >
    <a-form layout="vertical" :disabled="renameBusy || readonly">
      <a-form-item label="页面名称" required><a-input v-model:value="renameVal" :maxlength="30" show-count @press-enter="submitRename" /></a-form-item>
    </a-form>
  </a-modal>
</template>

<style scoped>
.mp-del:not(:disabled) { color: var(--g8); }
.ws-loading { padding: 24px; }
.mp-del:not(:disabled):hover { color: var(--g10); }
.mp { flex: 1; min-height: 0; }
.mp-tabs { flex: none; padding: 0 16px; }
.mp-tabs :deep(.ant-tabs-nav) { margin-bottom: 0; }
.mp-filters { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; padding: 12px 16px; flex: none; }
.mp-kw { width: 240px; }
.mp-sel { width: 130px; }
.mp-hint { margin-left: auto; }
.mp-tag { margin-inline-start: 8px; margin-inline-end: 0; }
.mp-table { flex: 1; min-height: 0; min-width: 0; overflow: auto; padding: 0 16px; }
.mp-table :deep(.ant-table-row) { cursor: pointer; }
.mp-table :deep(.mp-row-on > td) { background: var(--brand-bg) !important; }
.mp-pager { padding: 6px 16px 8px; }
.mp-ops { display: inline-flex; }
.template-card-edit { display: flex; gap: 8px; margin-bottom: 8px; }
.template-card-edit :deep(.ant-input) { flex: 1; min-width: 0; }
.mp-ops :deep(.ant-btn-link) { padding: 0 4px; }

</style>
