<script setup lang="ts">
/**
 * 事件类型（三级页面结构）：
 *   第 1 级 目录页（无 ?event=）：全宽事件目录 + 来源/关键词筛选 + 固定 20 条分页。
 *   第 2 级 详情页（?event=）：名称与状态、一行关键事实、≤2 个常驻按钮 + 更多菜单、平铺页签（载荷 / 订阅方 / 投递设置）。
 *   第 3 级 子界面（&sub=edit | &sub=runs）：编辑事件（基本信息、去重设置、载荷字段、订阅方一页编辑一次保存）；模拟触发与运行记录（近期事件 / 模拟触发 / 运行统计 / 投递异常）。
 */
import PayloadSchemaEditor from './PayloadSchemaEditor.vue';
import PayloadValueEditor from './PayloadValueEditor.vue';
import { computed, onMounted, reactive, ref, watch, onScopeDispose } from 'vue';
import { useRoute, useRouter, type LocationQueryRaw } from 'vue-router';
import { message } from 'ant-design-vue';
import AppPagination from '@/components/AppPagination.vue';
import InfoTip from '@/components/InfoTip.vue';
import ActionMenu, { type ActionMenuItem } from '@/components/ActionMenu.vue';
import Disclosure from '@/components/Disclosure.vue';
import EditableTable, { type EditableColumn } from '@/components/EditableTable.vue';
import StatusDot from '@/components/StatusDot.vue';
import TypeBadge from '@/components/TypeBadge.vue';
import CatalogPage from '@/components/layout/CatalogPage.vue';
import DetailPage, { type DetailTab } from '@/components/layout/DetailPage.vue';
import EntitySwitcher, { type EntitySwitcherItem } from '@/components/layout/EntitySwitcher.vue';
import SubPage from '@/components/layout/SubPage.vue';
import { createDefinitionCode } from '@/utils/definitionCode';
import { useDefinitionDelete } from '@/composables/useDefinitionDelete';
import ObjRef from '@/components/ObjRef.vue';
import EChart from '@/components/EChart.vue';
import EventDeliveries from '@/components/EventDeliveries.vue';
import DeliveryExceptions from '@/components/DeliveryExceptions.vue';
import { useDrawer } from '@/composables/useDrawer';
import { usePagedQuery } from '@/composables/usePagedQuery';
import { DEFAULT_PAGE_SIZE, useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';
import { useDebouncedRef } from '@/composables/useDebouncedRef';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { useConfirmStore } from '@/stores/confirm';
import { useAppStore } from '@/stores/app';
import { eventOutcomeText } from '@/utils/eventOutcome';
import { GRAY } from '@/theme';
import { paginate } from '@/mock/paginate';
import { fmtInt } from '@/mock/format';
import { RULES } from '@/mock/dynamic';
import {
  EVENT_TYPES, EVENT_SOURCES, eventsOf, eventDaily,
  type EventType, type EventOutcome, type PayloadField, type Subscriber,
} from '@/mock/actionEvent';
import DraftBanner from './parts/DraftBanner.vue';
import StartChangeModal from './parts/StartChangeModal.vue';
import NewActionEventForm from './parts/NewActionEventForm.vue';
import { useAssistantDraft, useAssistantCurrentDefinition } from '@/composables/useAssistantDraft';
import { useDraftView, draftOf, forgetTarget } from './parts/useDraftView';
import { draftFields, useStaticCr } from './parts/useStaticCr';
import { useDraftEdits, type DiffRow, type SectionChange } from './useDraftEdits';
import { isApiError } from '@/api/http';
import {
  actionApi, actionContextKey, snapshotReady, loadSnapshot, invalidateActionSnapshot, eventDetailReady, loadEventDetail, listEventPayload, listEventTypes, eventTypes, payloadOf, subscribersOf, type EventTypeRow,
  listEvents, getEventStats, settleInertEvents, simulateEvent, type EventSimulation, type EventStats, crWriter, crStart, crErrText, crWriteOn, crRestore, crChanges,
} from '@/api/action';
import type { EventRecord } from '@/api/action';

const route = useRoute();
const router = useRouter();
const drawer = useDrawer();
const confirm = useConfirmStore();
const app = useAppStore();
const navigate = (query: LocationQueryRaw, push = false) =>
  (push && router.push ? router.push({ query }) : router.replace?.({ query }));

const TYPE_DISPLAY: Record<string, string> = {
  字符串: '文本', string: '文本', text: '文本',
  文本: '长文本', long_text: '长文本',
  整数: '整数', int: '整数', integer: '整数',
  小数: '小数', decimal: '小数', number: '小数',
  布尔: '是/否', boolean: '是/否', bool: '是/否',
  枚举: '枚举选项', enum: '枚举选项',
  数组: '列表', array: '列表',
  日期: '日期', date: '日期',
  日期时间: '日期时间', timestamp: '日期时间', datetime: '日期时间',
};
const formatFieldType = (raw?: string) => (raw ? (TYPE_DISPLAY[raw] ?? raw) : '—');

/* 第 1 级目录列表与固定 20 条分页 */
const source = ref('全部');
const kw = ref('');
const searchKw = useDebouncedRef(kw);
const filtered = computed(() => EVENT_TYPES.filter((e) => (source.value === '全部' || e.source === source.value)
  && (!searchKw.value || e.name.includes(searchKw.value) || e.object.includes(searchKw.value))));
const LPAGE = DEFAULT_PAGE_SIZE ?? 20;
const listSize = ref(LPAGE);
const lpage = ref(1);
const deleteTick = ref(0);
watch([source, searchKw, listSize], () => { lpage.value = 1; });

/* 真接口：列表分页 / 筛选走后台，目录只读轻头，选中类型才读详情 */
const real = actionApi.isReal();
let mounted = true;
onScopeDispose(() => { mounted = false; });
const loadErr = ref('');
const listLoading = ref(false);
let listRequest: AbortController | undefined;
let listSeq = 0;
const realList = reactive<{ key: string; items: EventTypeRow[]; total: number; sources: string[] }>({ key: '', items: [], total: 0, sources: [] });
const apiMsg = (e: unknown) => (isApiError(e) ? e.message : String(e));
if (real) {
  watch(actionContextKey, () => { const key = actionContextKey(); loadErr.value = ''; loadSnapshot().catch((e) => { if (mounted && key === actionContextKey()) loadErr.value = apiMsg(e); }); }, { immediate: true });
  watch([source, searchKw, lpage, listSize, actionContextKey, deleteTick], async () => {
    const n = ++listSeq; const key = actionContextKey();
    listRequest?.abort(); listRequest = new AbortController();
    listLoading.value = true;
    if (realList.key !== key) Object.assign(realList, { key, items: [], total: 0, sources: [] });
    try {
      const r = await listEventTypes({ source: source.value, kw: searchKw.value, page: lpage.value, size: listSize.value }, listRequest.signal);
      if (mounted && n === listSeq && key === actionContextKey()) { Object.assign(realList, { items: r.items, total: r.total, sources: r.sources }); if (r.page && r.page !== lpage.value) lpage.value = r.page; }
    } catch (e) { if (mounted && n === listSeq && key === actionContextKey() && (e as Error)?.name !== 'AbortError') { Object.assign(realList, { items: [], total: 0 }); message.error(`事件类型列表加载失败：${apiMsg(e)}`); } }
    finally { if (n === listSeq) listLoading.value = false; }
  }, { immediate: true });
}
onScopeDispose(() => { ++listSeq; listRequest?.abort(); });

const live = computed(() => real);
const extraMounted = ref(false);
onMounted(() => {
  extraMounted.value = typeof document !== 'undefined' && !!document.getElementById('page-extra');
});
const listMode = computed(() => route.query.mode === 'list');
const selected = computed(() => (typeof route.query.event === 'string' ? route.query.event : ''));
const emptyEvent: EventType = { id: '', name: '', api: '', source: '数据同步', sourceRef: '', object: '', objectApi: '', status: '已发布', version: '', owner: '', desc: '', dedupKey: '', dedupWindow: '', retention: '', delivery: '', ordering: '', weekly: 0, specific: [] };
const sources = computed(() => (live.value ? realList.key === actionContextKey() ? realList.sources : ['全部'] : EVENT_SOURCES));
const list = computed<EventTypeRow[]>(() => (live.value ? realList.key === actionContextKey() ? realList.items : [] : paginate(filtered.value, { page: lpage.value, size: listSize.value }).items));
const listTotal = computed(() => (live.value ? realList.key === actionContextKey() ? realList.total : 0 : filtered.value.length));
const activeId = computed(() => selected.value || (!listMode.value ? (list.value[0]?.id || '') : ''));
const cur = computed<EventType>(() => {
  if (!activeId.value) return emptyEvent;
  const all = eventTypes();
  return all.find((e) => e.id === activeId.value) ?? emptyEvent;
});
const ready = computed(() => !real || snapshotReady() && (!cur.value.id || eventDetailReady(cur.value.id, isDraft.value)));
const RESET = { view: undefined, fpage: undefined, fsize: undefined, spage: undefined, ssize: undefined, epage: undefined, esize: undefined };

/* 第 2 级与第 3 级路由 */
const DETAIL_TABS = ['payload', 'subs', 'delivery'] as const;
const rawTab = computed(() => (typeof route.query.tab === 'string' ? route.query.tab : ''));
const sub = computed(() => {
  if (!activeId.value) return '';
  const s = typeof route.query.sub === 'string' ? route.query.sub : '';
  if (s) return s;
  if (['stats', 'recent', 'exceptions'].includes(rawTab.value)) return 'runs';
  return '';
});
const tab = computed({
  get: () => {
    if (sub.value === 'runs') return ['stats', 'recent', 'exceptions'].includes(rawTab.value) ? rawTab.value : 'recent';
    if (rawTab.value === 'overview') return 'delivery';
    return (DETAIL_TABS as readonly string[]).includes(rawTab.value) ? rawTab.value : 'payload';
  },
  set: (v) => navigate({
    ...route.query,
    ...RESET,
    ...(activeId.value ? { event: activeId.value } : {}),
    mode: undefined,
    view: route.query.view,
    sub: ['stats', 'recent', 'exceptions'].includes(v) ? 'runs' : undefined,
    tab: v === 'payload' ? undefined : v,
  }),
});
const simulationOpen = ref(false);
const runsView = computed<'recent' | 'simulate' | 'stats' | 'exceptions'>({
  get: () => {
    if (rawTab.value === 'stats' || route.query.rview === 'stats') return 'stats';
    if (rawTab.value === 'exceptions' || route.query.rview === 'exceptions') return 'exceptions';
    if (route.query.rview === 'simulate' || simulationOpen.value) return 'simulate';
    return 'recent';
  },
  set: (v) => {
    simulationOpen.value = v === 'simulate';
    void navigate({
      ...route.query,
      sub: 'runs',
      rview: v === 'recent' ? undefined : v,
      tab: ['stats', 'recent', 'exceptions'].includes(rawTab.value) ? undefined : route.query.tab,
    });
  },
});

/* 保存即生效 */
const view = useDraftView('event', () => cur.value.id);
const { readonly, reason } = view;
const isDraft = computed(() => (real ? !readonly.value : view.isDraft.value));
const draft = computed(() => (real ? undefined : view.draft.value));
const viewTip = view.editTip;
const { setView, start, cancel } = view;
if (real) watch([actionContextKey, () => cur.value.id, isDraft], async () => {
  const key = actionContextKey(), id = cur.value.id;
  loadErr.value = '';
  if (!id) return;
  try { await loadEventDetail(id, isDraft.value); }
  catch (e) { if (mounted && key === actionContextKey() && id === cur.value.id) loadErr.value = apiMsg(e); }
}, { immediate: true, flush: 'sync' });

const crTarget = () => ({ id: cur.value.id, name: `${cur.value.name}（${cur.value.api}）` });
const dedupCr = useStaticCr('event', crTarget, { draft, start, setView, cancel });
const dedupValues = computed(() => ({ dedupKey: cur.value.dedupKey, dedupWindow: cur.value.dedupWindow,
  ...(isDraft.value ? draftFields(dedupCr.items.value, 'def') : {}) }));
const dedupOpen = ref(false), dedupSaving = ref(false);
const dedupForm = reactive({ dedupKey: '', dedupWindow: '' });
const dedupKeyHelp = '同一事件类型中，去重键相同的事件在配置窗口内不重复向订阅方投递；历史可在“近期事件”的“已去重”筛选查看。';
const dedupWindowHelp = '从最近一次未被去重的接收时间起计算，重复事件不延长窗口。支持正整数秒、分钟、小时、天或“永久”。';
const dedupSnapshot = ref('');
const dedupDirty = computed(() => dedupOpen.value && JSON.stringify(dedupForm) !== dedupSnapshot.value);
const dedupGuard = useUnsavedGuard(dedupDirty);
const canEditDedup = computed(() => real && isDraft.value && !readonly.value && ready.value && !dedupSaving.value);
async function saveDedup() {
  if (!canEditDedup.value || dedupSaving.value || !dedupDirty.value) return;
  const key = actionContextKey(), id = cur.value.id;
  dedupSaving.value = true;
  try {
    if (await dedupCr.save('def', (['dedupKey', 'dedupWindow'] as const)
      .filter(field => dedupForm[field] !== String(dedupValues.value[field] ?? ''))
      .map(field => ({ key: field, op: 'update', before: cur.value[field], after: dedupForm[field] })))) {
      if (key === actionContextKey() && id === cur.value.id) {
        if (dedupCr.head.value) crChanges[dedupCr.head.value.id] = dedupCr.head.value.changes;
        dedupOpen.value = false; message.success('去重设置已保存');
        invalidateActionSnapshot();
        try { await loadEventDetail(id, true); }
        catch (cause) {
          if (key === actionContextKey() && id === cur.value.id)
            message.warning(`去重设置已保存，刷新失败：${apiMsg(cause)}`);
        }
      }
    }
  } finally { dedupSaving.value = false; }
}
watch([actionContextKey, () => cur.value.id], () => { dedupOpen.value = false; });

const extraDefSections = ref<{ section: string; rows: SectionChange[] }[]>([]);
const de = useDraftEdits({
  draft, isDraft, editTip: viewTip, targetId: () => cur.value.id, targetName: () => `${cur.value.name}（${cur.value.api}）`,
  writer: crWriter('event', crTarget), ready: () => ready.value, direct: real, readonly,
  extraSections: () => extraDefSections.value,
  onSaved: async () => {
    const key = actionContextKey(), id = cur.value.id;
    invalidateActionSnapshot();
    try { await loadEventDetail(id, true); }
    finally { if (mounted && key === actionContextKey()) deleteTick.value++; }
  },
});

const onDiscard = () => de.discard(() => { const d = draft.value; if (crWriteOn() && d) cancel(d.id); else setView('published'); });
if (crWriteOn() && !real) {
  const key = actionContextKey();
  crRestore('event').then(({ pairs, inDb }) => {
    if (!mounted || key !== actionContextKey()) return;
    for (const t of EVENT_TYPES) { const d = draftOf('event', t.id); if (d && !inDb(d.id, t.id)) forgetTarget(d.id, 'event', t.id); }
    for (const [cr, id] of pairs) start({ join: cr, target: id });
  }).catch((e) => message.error(`读取变更单草稿失败：${crErrText(e)}`));
}
async function onStart(opts: { join?: string; title?: string; desc?: string }) {
  if (creating.value) { createOptions.value = opts; createOpen.value = true; creating.value = false; return; }
  try { start(await crStart({ kind: 'event', ...crTarget() }, opts)); } catch (e) { message.error(`发起变更失败：${crErrText(e)}`); }
}
const creating = ref(false);
async function onCreated(id: string) {
  const key = actionContextKey();
  try {
    invalidateActionSnapshot();
    await loadSnapshot();
    const result = await listEventTypes({ source: source.value, kw: searchKw.value, page: lpage.value, size: listSize.value });
    if (key !== actionContextKey()) return;
    Object.assign(realList, { items: result.items, total: result.total, sources: result.sources });
    await navigate({ ...route.query, event: id, sub: undefined, view: undefined });
  } catch (e) { message.error(`刷新事件类型失败：${apiMsg(e)}`); }
}
const createOpen = ref(false);
const assistantDraft = ref<Record<string, unknown>>();
watch(createOpen, open => { if (!open) assistantDraft.value = undefined; });
useAssistantDraft(['event'], () => readonly.value || createOpen.value || dirty.value, draft => { assistantDraft.value = draft; createOpen.value = true; });
const createOptions = ref<{ join?: string; title?: string; desc?: string }>({});
watch(() => route.query.createType, value => { if (real && value) createOpen.value = true; }, { immediate: true });
const { canEdit: draftCanEdit, editTip, dirty, bannerDraft } = de;
const canEdit = computed(() => draftCanEdit.value && ready.value);
const changeOpen = ref(false);
const changeTarget = ref('');
const openChange = (name: string, isNew = false) => {
  if (isNew && real) { createOptions.value = {}; createOpen.value = true; return; }
  creating.value = isNew; changeTarget.value = name; changeOpen.value = true;
};

const pick = (id: string) => de.guard(() => navigate({
  ...route.query, ...RESET, mode: undefined, sub: undefined, tab: undefined, rview: undefined, drawer: undefined, drawer2: undefined, event: id,
}, true));
const toCatalog = () => de.guard(() => navigate({
  ...route.query, ...RESET, mode: 'list', sub: undefined, tab: undefined, rview: undefined,
}, true));
const openSub = (name?: 'edit' | 'runs', extra: Record<string, string | undefined> = {}) => {
  if (!name) simulationOpen.value = false;
  return navigate({
    ...route.query,
    ...(activeId.value ? { event: activeId.value } : {}),
    mode: undefined,
    sub: name || undefined,
    tab: name ? undefined : (['stats', 'recent', 'exceptions'].includes(rawTab.value) ? undefined : route.query.tab),
    rview: name === 'runs' ? extra.rview : undefined,
    ...extra,
  }, true);
};

const fieldSec = de.section<PayloadField>('payload', () => cur.value.specific, (f) => f.api);
const subSec = de.section<Subscriber>('subs', () => subscribersOf(cur.value), (x) => x.name);
const SECS = { payload: fieldSec, subs: subSec } as const;
type SecName = keyof typeof SECS;
const flat = <T extends object>(rows: DiffRow<T>[]) => rows.filter(row => row.mark !== '删除').map((r) => ({ ...r.data, _key: r.key, _mark: r.mark }));
const delRow = (r: { _mark: string; _env?: boolean }) => (r._mark === '删除' ? 'et-del' : '');

interface FieldDef { k: string; label: string; kind?: 'input' | 'select' | 'switch'; options?: { value: any; label: string }[]; required?: boolean }
const FIELD_TYPES = ['字符串', '整数', '金额', '日期', '日期时间', '枚举', '文本', '布尔', '对象', '数组'];
const opt = (xs: string[]) => xs.map((x) => ({ value: x, label: x }));
const FORMS: Record<SecName, { title: string; fields: () => FieldDef[]; blank: () => any }> = {
  payload: { title: '事件属性', blank: () => ({ name: '', api: createDefinitionCode('field'), type: '字符串', required: false, desc: '', sample: '' }), fields: () => [
    { k: 'name', label: '字段名', required: true }, { k: 'api', label: '系统编码', required: true },
    { k: 'type', label: '类型', kind: 'select', options: opt(FIELD_TYPES) }, { k: 'required', label: '必填', kind: 'switch' },
    { k: 'desc', label: '说明' }, { k: 'sample', label: '示例' }] },
  subs: { title: '订阅方', blank: () => ({ kind: '自动化', name: '', filter: '全部', then: '', status: '启用', weekly: 0 }), fields: () => [
    { k: 'kind', label: '类型', kind: 'select', options: opt(['规则', '自动化', '通知', '外部订阅']) },
    { k: 'name', label: '订阅方', required: true }, { k: 'filter', label: '过滤条件' }, { k: 'then', label: '收到后', required: true },
    { k: 'status', label: '状态', kind: 'select', options: opt(['启用', '停用']) }] },
};
const createForms = FORMS;

function validSchema(node: any, depth = 0): boolean {
  if (depth > 4) return false;
  if (node.type === '对象') {
    const fields = node.schema?.fields;
    return Array.isArray(fields) && fields.length > 0 && fields.length <= 100 && new Set(fields.map((f: any) => f.api)).size === fields.length && fields.every((f: any) => f.name?.trim() && /^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(f.api) && validSchema(f, depth + 1));
  }
  if (node.type === '数组') return !!node.schema?.item && validSchema(node.schema.item, depth + 1);
  return true;
}

/* 第 3 级：编辑事件子界面（基本信息、去重设置、载荷字段、订阅方一页编辑一次保存） */
const editBasic = reactive({ name: '', desc: '', dedupKey: '', dedupWindow: '' });
const editBasicBaseline = ref({ name: '', desc: '', dedupKey: '', dedupWindow: '' });
const editPayload = ref<PayloadField[]>([]);
const editSubs = ref<Subscriber[]>([]);
const editSnapshot = ref('');
const editInitScope = ref('');
const editSaving = ref(false);
const editRowKeys = new WeakMap<object, number>();
let nextEditRowKey = 1;
const editRowKey = <T extends object>(row: T) => {
  if (!editRowKeys.has(row)) editRowKeys.set(row, nextEditRowKey++);
  return editRowKeys.get(row)!;
};
const editPayloadColumns: EditableColumn[] = [
  { key: 'name', title: '字段名称', width: '18%' },
  { key: 'type', title: '数据类型', width: '140px' },
  { key: 'required', title: '必填', width: '68px', align: 'center' },
  { key: 'desc', title: '说明与嵌套结构' },
  { key: 'sample', title: '示例值', width: '20%' },
];
const editSubColumns: EditableColumn[] = [
  { key: 'kind', title: '类型', width: '124px' },
  { key: 'name', title: '订阅方', width: '24%' },
  { key: 'filter', title: '过滤条件', width: '20%' },
  { key: 'then', title: '收到后动作' },
  { key: 'status', title: '状态', width: '110px' },
];
const editFieldTypeOptions = FIELD_TYPES.map(v => ({ value: v, label: TYPE_DISPLAY[v] ?? v }));
const editSignature = () => JSON.stringify([editBasic, editPayload.value, editSubs.value]);
const editSubDirty = computed(() => sub.value === 'edit' && !!editSnapshot.value && editSignature() !== editSnapshot.value);
const editGuard = useUnsavedGuard(editSubDirty);

function initEditSub() {
  editBasicBaseline.value = {
    name: cur.value.name,
    desc: cur.value.desc ?? '',
    dedupKey: String(dedupValues.value.dedupKey ?? ''),
    dedupWindow: String(dedupValues.value.dedupWindow ?? ''),
  };
  Object.assign(editBasic, editBasicBaseline.value);
  editPayload.value = JSON.parse(JSON.stringify(flat(fieldSec.rows.value)));
  editSubs.value = JSON.parse(JSON.stringify(flat(subSec.rows.value)));
  editSnapshot.value = editSignature();
}
function openEditSub() {
  if (!canEdit.value) return;
  initEditSub();
  editInitScope.value = JSON.stringify([actionContextKey(), cur.value.id, isDraft.value]);
  void navigate({ ...route.query, sub: 'edit', tab: undefined }, true);
}
watch(() => [sub.value, ready.value, cur.value.id, actionContextKey(), isDraft.value] as const, ([s, isReady, id, key, d]) => {
  if (s !== 'edit') { editInitScope.value = ''; return; }
  const scope = JSON.stringify([key, id, d]);
  if (isReady && id && editInitScope.value !== scope) {
    editInitScope.value = scope;
    initEditSub();
  }
}, { immediate: true });
function closeEditSub() {
  if (editSaving.value) return;
  void editGuard(() => {
    de.revert();
    editInitScope.value = '';
    void openSub();
  });
}

function syncSectionDiff<T extends object>(
  sec: { rows: { value: DiffRow<T>[] }; add: (d: T) => boolean; update: (k: string, d: T) => void; remove: (k: string) => void },
  nextRows: T[],
  keyOf: (item: T) => string,
) {
  const existingKeys = new Set(sec.rows.value.filter(r => r.mark !== '删除').map(r => r.key));
  const nextKeys = new Set(nextRows.map(keyOf));
  for (const key of existingKeys) {
    if (!nextKeys.has(key)) sec.remove(key);
  }
  for (const item of nextRows) {
    const row = JSON.parse(JSON.stringify(item)) as T;
    const key = keyOf(row);
    if (existingKeys.has(key)) sec.update(key, row);
    else sec.add(row);
  }
}

async function saveEditSub() {
  if (!canEdit.value || editSaving.value) return;
  if (real && !editBasic.name.trim()) { message.warning('请填写事件名称'); return; }
  if (real && editBasicBaseline.value.dedupWindow && !editBasic.dedupWindow.trim()) { message.warning('请填写去重窗口'); return; }
  if (editPayload.value.some(f => !f.name.trim())) { message.warning('请填写全部载荷字段名称'); return; }
  const envApis = new Set(envelope.value.map(f => f.api));
  if (new Set(editPayload.value.map(f => f.api)).size !== editPayload.value.length || editPayload.value.some(f => envApis.has(f.api))) {
    message.warning('字段标识不能重复或与平台信封字段冲突'); return;
  }
  if (editPayload.value.some(f => !validSchema(f))) { message.warning('请完整填写嵌套字段，且同级 API 名不能重复'); return; }
  if (editSubs.value.some(s => !s.name.trim() || !s.then.trim() || (s.kind === '规则' && !String(s.ruleId ?? '').trim()))) {
    message.warning('请完整填写订阅方名称、触发处理及关联规则编号'); return;
  }
  if (new Set(editSubs.value.map(s => s.name.trim())).size !== editSubs.value.length) { message.warning('订阅方名称不能重复'); return; }

  const normalizedSubs = editSubs.value.map(s => ({
    ...s,
    filter: String(s.filter ?? '').trim() || '全部',
    ruleId: s.kind === '规则' ? s.ruleId : undefined,
  }));

  editSaving.value = true;
  try {
    syncSectionDiff(fieldSec, editPayload.value, f => f.api);
    syncSectionDiff(subSec, normalizedSubs, x => x.name);

    const defRows: SectionChange[] = [];
    if (real) {
      const nextName = editBasic.name.trim();
      if (nextName !== editBasicBaseline.value.name) defRows.push({ key: 'name', op: 'update', before: editBasicBaseline.value.name, after: nextName });
      if (editBasic.desc !== editBasicBaseline.value.desc) defRows.push({ key: 'desc', op: 'update', before: editBasicBaseline.value.desc, after: editBasic.desc });
      if (editBasic.dedupKey !== editBasicBaseline.value.dedupKey) defRows.push({ key: 'dedupKey', op: 'update', before: cur.value.dedupKey, after: editBasic.dedupKey });
      if (editBasic.dedupWindow !== editBasicBaseline.value.dedupWindow) defRows.push({ key: 'dedupWindow', op: 'update', before: cur.value.dedupWindow, after: editBasic.dedupWindow });
    }
    extraDefSections.value = defRows.length ? [{ section: 'def', rows: defRows }] : [];

    const savedOk = await de.save();
    if (!savedOk) {
      extraDefSections.value = [];
      de.revert();
      return;
    }
    extraDefSections.value = [];
    editInitScope.value = '';
    void openSub();
  } finally {
    editSaving.value = false;
  }
}

/* 模拟触发 */
const simulation = ref<EventSimulation | null>(null);
const simulating = ref(false);
const simulationPayload = ref<Record<string, any>>({});
watch([() => cur.value.id, actionContextKey, isDraft], () => { simulation.value = null; simulationOpen.value = false; });
async function simulate() {
  if (real && (readonly.value || dirty.value || editSubDirty.value || simulating.value)) return;
  simulationPayload.value = {};
  simulationOpen.value = true;
  if (sub.value !== 'runs') void navigate({ ...route.query, sub: 'runs', rview: 'simulate', tab: undefined }, true);
  else if (runsView.value !== 'simulate') runsView.value = 'simulate';
}
async function submitSimulation() {
  const e = cur.value;
  const missing = e.specific.find(f => f.required && simulationPayload.value[f.api] == null);
  if (missing) { message.warning(`请填写必填字段：${missing.name}`); return; }
  if (!real) { message.success(`测试事件已投递 ${liveSubs.value.filter((s) => s.status !== '停用').length} 个订阅方的测试通道`); return; }
  const key = actionContextKey(); const id = e.id;
  simulating.value = true;
  try {
    const result = await simulateEvent(id, 'published', undefined, simulationPayload.value);
    if (key === actionContextKey() && id === cur.value.id) simulation.value = result;
    message.info(result.message);
  } catch (e) { message.error(`模拟校验失败：${crErrText(e)}`); }
  finally { simulating.value = false; }
}

/* 统计与订阅 */
const subs = computed(() => flat(subSec.rows.value));
const liveSubs = computed(() => subs.value.filter((x) => x._mark !== '删除'));
const rt = reactive<{ key: string; typeId: string; stats: EventStats | null; err: string }>({ key: '', typeId: '', stats: null, err: '' });
let rtSeq = 0;
async function loadRt(id: string) {
  const k = ++rtSeq; const key = actionContextKey();
  Object.assign(rt, { key, typeId: id, stats: null, err: '' });
  if (!mounted || !real || !ready.value || !id) return;
  try {
    const stats = await getEventStats(id);
    if (mounted && k === rtSeq && key === actionContextKey() && id === cur.value.id) Object.assign(rt, { typeId: id, stats, err: '' });
  } catch (e) {
    if (!mounted || k !== rtSeq || key !== actionContextKey() || id !== cur.value.id) return;
    const err = apiMsg(e);
    Object.assign(rt, { typeId: id, stats: null, err });
  }
}
if (real) watch([() => cur.value.id, actionContextKey, ready, tab, sub, runsView], () => {
  if (['stats', 'recent', 'exceptions'].includes(tab.value) || sub.value === 'runs') void loadRt(cur.value.id);
}, { immediate: true });
const rtOn = computed(() => live.value && rt.key === actionContextKey() && rt.typeId === cur.value.id);
const daily = computed(() => (live.value ? (rtOn.value ? rt.stats?.daily ?? [] : []) : eventDaily(cur.value.id, cur.value.weekly)));
const weekly = computed(() => real ? rtOn.value ? rt.stats?.weekly ?? 0 : 0 : cur.value.weekly);
const asOf = computed(() => (live.value ? (rtOn.value ? rt.stats?.asOf ?? '—' : '—') : '2026-10-25 15:42'));
const chartOption = computed(() => ({
  grid: { left: 48, right: 8, top: 12, bottom: 24 },
  tooltip: { trigger: 'axis' },
  xAxis: { type: 'category', data: daily.value.map((d) => d.date), axisLine: { lineStyle: { color: GRAY.g6 } }, axisTick: { show: false }, axisLabel: { color: GRAY.g8, fontSize: 12, interval: 3 } },
  yAxis: { type: 'value', minInterval: 1, axisLabel: { color: GRAY.g8, fontSize: 12 }, splitLine: { lineStyle: { color: GRAY.g4 } } },
  series: [{ name: '事件数', type: 'bar', barWidth: 10, data: daily.value.map((d) => d.value), itemStyle: { color: GRAY.g7 } }],
}));
const recentAll = computed(() => eventsOf(cur.value.id));
const health = computed(() => {
  if (live.value) { const s = rtOn.value ? rt.stats : null; return { total: s?.total ?? 0, dedup: s?.dedup ?? 0, failed: s?.failed ?? 0, partial: s?.partial ?? 0, pending: s?.pending ?? 0, p95: s?.p95 ?? null }; }
  const rows = recentAll.value;
  const c = (o: EventOutcome) => rows.filter((r) => r.outcome === o).length;
  return { total: rows.length, dedup: c('已去重'), failed: c('投递失败'), partial: c('部分投递'), pending: 0,
    p95: rows.length ? [...rows].sort((a, b) => a.latencyMs - b.latencyMs)[Math.floor(rows.length * 0.95)]?.latencyMs ?? 0 : 0 };
});

/* 无订阅历史状态核对 */
const inertBusy = ref(false);
const canSettleInert = computed(() => real && !readonly.value && ready.value && !!cur.value.id
  && app.workspace?.role === 'owner' && !dirty.value && !inertBusy.value);
async function settleInert() {
  if (!canSettleInert.value) return;
  const id = cur.value.id, key = actionContextKey();
  const current = () => mounted && key === actionContextKey() && id === cur.value.id;
  if (!await confirm.ask({ title: '核对无订阅事件', target: cur.value.name,
    impact: '核对本事件类型的全部历史，不受当前筛选影响；仅整理接收时无任何订阅、且从未创建投递记录的待投递事件。不发送或重放事件，不执行规则和动作，每次最多200条。' })
    || !current() || !canSettleInert.value) return;
  inertBusy.value = true;
  try {
    const result = await settleInertEvents(id);
    if (!current()) return;
    message.success(`已核对 ${result.settled} 条无订阅事件${result.hasMore ? '，仍有记录，可再次核对' : ''}`);
    await Promise.all([loadRt(id), loadRecent(true)]);
  } catch (e) { if (current()) message.error(`核对失败：${apiMsg(e)}`); }
  finally { inertBusy.value = false; }
}

/* 载荷字段 */
const payloadViewport = ref<HTMLElement | null>(null);
const recentViewport = ref<HTMLElement | null>(null);
const subscriberViewport = ref<HTMLElement | null>(null);
const fq = usePagedQuery({ defaultSize: 10, prefix: 'f', adaptive: { container: payloadViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 50 } });
const sq = usePagedQuery({ defaultSize: 10, prefix: 's', adaptive: { container: subscriberViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 50 } });
const subscriberPage = computed(() => paginate(subs.value, { page: sq.page.value, size: sq.size.value }));
const envelope = computed(() => payloadOf(cur.value).filter((f) => !cur.value.specific.some((x) => x.api === f.api)).map((f) => ({ ...f, _key: `env:${f.api}`, _mark: '', _env: true })));
const fieldRows = computed(() => [...flat(fieldSec.rows.value), ...envelope.value]);
const payloadPage = reactive({ items: [] as (PayloadField & { _key: string; _mark: string; _env: boolean })[], total: 0 });
if (real) {
  let seq = 0, scope = '';
  watch([actionContextKey, () => cur.value.id, ready, isDraft, tab, sub, fq.page, fq.size], async () => {
    const n = ++seq, key = actionContextKey(), id = cur.value.id;
    const nextScope = JSON.stringify([key, id]);
    if (scope !== nextScope) { scope = nextScope; payloadPage.items = []; payloadPage.total = 0; }
    if (!ready.value || !id || isDraft.value || sub.value || tab.value !== 'payload') return;
    try {
      const r = await listEventPayload(id, fq.page.value, fq.size.value);
      if (!mounted || n !== seq || key !== actionContextKey()) return;
      payloadPage.items = r.items.map(p => ({ ...p, _key: p.envelope ? `env:${p.api}` : p.api, _mark: '', _env: p.envelope })); payloadPage.total = r.total;
      if (r.page && r.page !== fq.page.value) fq.page.value = r.page;
    } catch (e) { if (mounted && n === seq && key === actionContextKey()) { payloadPage.items = []; message.error(`载荷字段加载失败：${apiMsg(e)}`); } }
  }, { immediate: true, flush: 'sync' });
}
const fields = computed(() => real && !isDraft.value ? payloadPage : paginate(fieldRows.value, { page: fq.page.value, size: fq.size.value }));
const fieldCols = fitColumns([
  { title: '字段名称', key: 'name', width: 180 },
  { title: '类型', key: 'type', width: 120 },
  { title: '必填', key: 'required', width: 72 },
  { title: '说明', dataIndex: 'desc', ellipsis: { showTitle: true } },
  { title: '示例', dataIndex: 'sample', width: 240, ellipsis: { showTitle: true } },
]);

/* 订阅方 */
const subCols = fitColumns([
  { title: '类型', dataIndex: 'kind', width: 96 },
  { title: '订阅方', key: 'name', width: 280 },
  { title: '过滤条件', dataIndex: 'filter', width: 220, ellipsis: { showTitle: true } },
  { title: '收到后', dataIndex: 'then', ellipsis: { showTitle: true } },
  { title: '近 7 天投递', key: 'weekly', width: 120, align: 'right' as const },
  { title: '状态', key: 'status', width: 96 },
]);

/* 近期事件 */
const RANGES = [{ label: '近 24 小时', value: '24h' }, { label: '近 7 天', value: '7d' }];
const range = computed({
  get: () => (route.query.range === '24h' ? '24h' : '7d'),
  set: (v) => navigate({ ...route.query, range: v === '7d' ? undefined : v, epage: undefined }),
});
const OUTCOMES = ['全部', '已投递', '已生成告警', '已去重', '部分投递', '投递失败', ...(real ? ['待投递'] : [])];
const outcome = computed({
  get: () => (OUTCOMES.includes(route.query.oc as string) ? (route.query.oc as string) : '全部'),
  set: (v) => navigate({ ...route.query, oc: v === '全部' ? undefined : v, epage: undefined }),
});
const eq = usePagedQuery({ defaultSize: 10, prefix: 'e', adaptive: { container: recentViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 50 } });
const CUTOFF_24H = '2026-10-24 15:42:18';
const recentRows = computed(() => recentAll.value.filter((r) => (range.value === '7d' || r.at >= CUTOFF_24H) && (outcome.value === '全部' || r.outcome === outcome.value)));
const realRecent = reactive<{ key: string; items: EventRecord[]; total: number; err: string }>({ key: '', items: [], total: 0, err: '' });
const recentKey = computed(() => JSON.stringify([actionContextKey(), cur.value.id, range.value, outcome.value, eq.page.value, eq.size.value]));
let recentSeq = 0, recentScope = '';
let recentRequest: AbortController | undefined;
const recentLoading = ref(false);
const recentScopeKey = () => JSON.stringify([actionContextKey(), cur.value.id, range.value, outcome.value, eq.size.value]);
async function loadRecent(force = false) {
  const key = recentKey.value;
  if (!mounted || !real || !ready.value || !cur.value.id || !(tab.value === 'recent' || (sub.value === 'runs' && runsView.value === 'recent'))) {
    if (recentLoading.value) { ++recentSeq; recentRequest?.abort(); realRecent.key = ''; recentLoading.value = false; }
    return;
  }
  if (!force && realRecent.key === key) return;
  const k = ++recentSeq;
  recentRequest?.abort(); recentRequest = new AbortController(); recentLoading.value = true;
  const scope = recentScopeKey();
  if (scope !== recentScope) { recentScope = scope; Object.assign(realRecent, { items: [], total: 0 }); }
  Object.assign(realRecent, { key, err: '' });
  try {
    const r = await listEvents(cur.value.id, { range: range.value as '24h' | '7d', outcome: outcome.value, page: eq.page.value, size: eq.size.value }, recentRequest.signal);
    if (mounted && k === recentSeq && key === recentKey.value) { Object.assign(realRecent, { key, items: r.items, total: r.total, err: '' }); if (r.page && r.page !== eq.page.value) eq.page.value = r.page; }
  } catch (e) {
    if (!mounted || k !== recentSeq || key !== recentKey.value || (e as Error)?.name === 'AbortError') return;
    const err = apiMsg(e);
    Object.assign(realRecent, { key, items: [], total: 0, err });
  } finally { if (k === recentSeq) recentLoading.value = false; }
}
if (real) watch([recentKey, () => tab.value, sub, runsView, ready], () => loadRecent(), { immediate: true });
onScopeDispose(() => { ++recentSeq; recentRequest?.abort(); });
const rtErr = computed(() => (rtOn.value ? rt.err : ''));
const recentErr = computed(() => (live.value && realRecent.key === recentKey.value ? realRecent.err : ''));
const recent = computed(() => live.value ? realRecent.key === recentKey.value ? { items: realRecent.items, total: realRecent.total } : { items: [], total: 0 } : paginate(recentRows.value, { page: eq.page.value, size: eq.size.value }));
const recentCols = fitColumns([
  { title: '时间', dataIndex: 'at', width: 172 },
  { title: '事件编号', key: 'id', width: 190 },
  { title: '对象', key: 'obj', width: 220, ellipsis: true },
  { title: '载荷摘要', dataIndex: 'summary', ellipsis: { showTitle: true } },
  { title: '订阅方', key: 'subs', width: 88, align: 'right' as const },
  { title: '延迟', key: 'lat', width: 96, align: 'right' as const },
  { title: '结果', key: 'outcome', width: 120 },
]);
const outcomeTone = (o: EventRecord['outcome']) => (o === '投递失败' ? 'error' : o === '待投递' || o === '部分投递' ? 'warning' : 'normal');
const statusTone = (s: string) => (s === '已发布' ? 'normal' : s === '草稿' || s.startsWith('草稿') ? 'draft' : 'warning');

const headerFacts = computed(() => [
  ['来源', cur.value.source || '—'],
  ['触发对象', cur.value.object || '—'],
  ['去重窗口', String(dedupValues.value.dedupWindow || '未设置')],
  ['保留期', cur.value.retention || '—'],
  ['负责人', cur.value.owner || '—'],
]);

const detailTabs = computed<DetailTab[]>(() => [
  { key: 'payload', label: '载荷', count: fields.value.total || undefined },
  { key: 'subs', label: '订阅方', count: liveSubs.value.length || undefined },
  { key: 'delivery', label: '投递设置' },
]);

const deletion = useDefinitionDelete('event', {
  target: () => cur.value.id ? { id: cur.value.id, name: `${cur.value.name}（${cur.value.api}）` } : undefined,
  enabled: () => real && !readonly.value && ready.value && !dirty.value && !editSubDirty.value && !createOpen.value && !dedupOpen.value,
  context: actionContextKey,
  afterDelete: async (id, current) => {
    invalidateActionSnapshot();
    realList.items = realList.items.filter(item => item.id !== id);
    await navigate({ ...route.query, event: undefined, sub: undefined, view: undefined });
    if (!current()) return;
    await loadSnapshot();
    if (current()) deleteTick.value++;
  },
});

const moreMenuItems = computed<ActionMenuItem[]>(() => [
  { key: 'simulate', label: '模拟触发', disabled: cur.value.status === '草稿' || (real && (readonly.value || dirty.value)) },
  { key: 'stats', label: '运行概况统计' },
  { key: 'copy', label: '复制调用标识', disabled: !cur.value.api },
  ...(real ? [{ key: 'delete', label: '删除事件类型', danger: true, disabled: !deletion.allowed.value || deletion.busy.value, tip: readonly.value ? reason.value : deletion.error.value }] : []),
]);

async function copyIdentifier() {
  if (!cur.value.api) return;
  try {
    await navigator.clipboard?.writeText(cur.value.api);
    message.success('已复制调用标识');
  } catch {
    message.info(`调用标识：${cur.value.api}`);
  }
}

function onMoreSelect(key: string) {
  if (key === 'simulate') { void simulate(); return; }
  if (key === 'stats') { void openSub('runs', { rview: 'stats' }); return; }
  if (key === 'copy') { void copyIdentifier(); return; }
  if (key === 'delete') deletion.run();
}

const catalogColumns = [
  { title: '事件名称', key: 'name', ellipsis: true },
  { title: '来源', key: 'source', width: 140 },
  { title: '触发对象', key: 'object', width: 180, ellipsis: true },
  { title: '状态', key: 'status', width: 130 },
];
const customCatalogRow = (record: EventTypeRow) => ({ onClick: () => pick(record.id), class: 'et-click-row' });
const switcherItems = computed<EntitySwitcherItem[]>(() => list.value.map((row) => ({
  id: row.id,
  name: row.name,
  group: row.source || '事件',
  countText: row.object || undefined,
  statusText: row.status || '已发布',
  statusTone: statusTone(row.status || '已发布'),
})));
const switcherSource = computed({ get: () => source.value === '全部' ? '' : source.value, set: (v: string) => { source.value = v || '全部'; } });
const switcherSourceOptions = computed(() => [{ value: '', label: '全部' }, ...sources.value.filter(s => s !== '全部').map(s => ({ value: s, label: s }))]);

useAssistantCurrentDefinition('event', () => cur.value.id, () => readonly.value || createOpen.value || dirty.value || editSubDirty.value || isDraft.value);
</script>

<template>
  <!-- 第 3 级：新建事件子界面 -->
  <NewActionEventForm v-if="real" :assistant-draft="assistantDraft" v-model:open="createOpen" kind="event" :options="createOptions" :row-forms="createForms" @saved="onCreated" />

  <template v-if="!createOpen">
    <Teleport v-if="extraMounted && sub !== 'edit' && sub !== 'runs'" to="#page-extra">
      <a-tooltip :title="!real ? '需要真实接口' : readonly ? reason : ''">
        <a-button :disabled="readonly || !real" @click="openChange('新建事件类型', true)">新建事件类型</a-button>
      </a-tooltip>
    </Teleport>

    <!-- 第 1 级：事件目录（仅 ?mode=list 或空库时展示） -->
    <CatalogPage v-if="listMode || !activeId" title="事件类型">
      <template #filters>
        <a-select v-if="sources.length > 1" v-model:value="source" :options="sources.map((g) => ({ value: g, label: g === '全部' ? '全部来源' : g }))" class="et-src-sel" />
        <a-input-search v-model:value="kw" placeholder="搜索事件名称..." allow-clear class="et-search-input" />
      </template>
      <template #actions>
        <a-button v-if="activeId" @click="pick(activeId)">返回事件详情</a-button>
        <a-tooltip :title="!real ? '需要真实接口' : readonly ? reason : ''">
          <a-button type="primary" :disabled="readonly || !real" @click="openChange('新建事件类型', true)">新建事件类型</a-button>
        </a-tooltip>
      </template>

      <a-alert v-if="loadErr" type="error" :message="`事件类型加载失败：${loadErr}`" show-icon class="et-inline-alert" />
      <a-table :columns="catalogColumns" :data-source="list" :loading="listLoading || (real && !snapshotReady())" :pagination="false" row-key="id" size="middle"
        :custom-row="customCatalogRow">
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'name'"><span class="et-row-title">{{ record.name }}</span></template>
          <template v-else-if="column.key === 'source'"><span class="c-2">{{ record.source || '—' }}</span></template>
          <template v-else-if="column.key === 'object'"><span class="c-2">{{ record.object || '—' }}</span></template>
          <template v-else-if="column.key === 'status'"><StatusDot :tone="statusTone(record.status)" :text="record.status || '已发布'" /></template>
        </template>
      </a-table>

      <template #footer>
        <AppPagination v-model:page="lpage" v-model:size="listSize" :total="listTotal" unit="个" :empty="false" />
      </template>
    </CatalogPage>

    <!-- 第 3 级：编辑事件子界面 -->
    <SubPage v-else-if="sub === 'edit'" :title="`编辑事件 · ${cur.name || selected}`" back-label="返回事件详情"
      :dirty="editSubDirty" :saving="editSaving" :can-save="canEdit && ready && !editSaving" :readonly="!canEdit"
      @back="closeEditSub" @cancel="closeEditSub" @save="saveEditSub">
      <div class="et-sub-wrap">
        <a-alert v-if="readonly" type="warning" :message="reason" show-icon />
        <a-alert v-else-if="loadErr" type="error" :message="`事件详情加载失败：${loadErr}`" show-icon />

        <a-spin :spinning="!ready">
          <div class="et-edit-sections">
            <!-- 基本信息与去重设置 -->
            <section class="et-sub-section">
              <h3 class="et-h3">基本信息与去重设置</h3>
              <a-form layout="vertical" :disabled="!canEdit || !real" class="et-edit-grid">
                <a-form-item label="事件名称" required><a-input v-model:value="editBasic.name" :maxlength="120" /></a-form-item>
                <a-form-item label="触发对象"><a-input :value="cur.object || '—'" disabled /></a-form-item>
                <a-form-item>
                  <template #label>去重键<InfoTip :text="dedupKeyHelp" /></template>
                  <a-input v-model:value="editBasic.dedupKey" placeholder="留空时按事件 ID 去重" />
                </a-form-item>
                <a-form-item :required="!!editBasicBaseline.dedupWindow">
                  <template #label>去重窗口<InfoTip :text="dedupWindowHelp" /></template>
                  <a-input v-model:value="editBasic.dedupWindow" placeholder="例如 24 小时" />
                </a-form-item>
                <a-form-item label="说明" class="et-wide"><a-textarea v-model:value="editBasic.desc" :rows="3" /></a-form-item>
              </a-form>
            </section>

            <!-- 载荷字段 -->
            <section class="et-sub-section">
              <div class="et-sub-head">
                <h3 class="et-h3">事件载荷字段<InfoTip text="可选择对象或数组定义嵌套结构；平台通用信封字段自动附带，不可修改" /></h3>
              </div>
              <EditableTable v-model:rows="editPayload" :columns="editPayloadColumns" :row-key="editRowKey"
                :create-row="() => FORMS.payload.blank()" add-text="添加字段" empty-text="暂无自定义载荷字段" :disabled="!canEdit">
                <template #cell-name="{ row }"><a-input v-model:value="row.name" :disabled="!canEdit" placeholder="字段名称" /></template>
                <template #cell-type="{ row }"><a-select v-model:value="row.type" :disabled="!canEdit" :options="editFieldTypeOptions" /></template>
                <template #cell-required="{ row }"><a-switch v-model:checked="row.required" :disabled="!canEdit" /></template>
                <template #cell-desc="{ row }">
                  <div class="et-cell-stack">
                    <a-input v-model:value="row.desc" :disabled="!canEdit" placeholder="字段说明" />
                    <PayloadSchemaEditor v-if="row.type === '对象' || row.type === '数组'" :node="row" :disabled="!canEdit" />
                  </div>
                </template>
                <template #cell-sample="{ row }"><a-input v-model:value="row.sample" :disabled="!canEdit" placeholder="示例值" /></template>
              </EditableTable>

              <Disclosure v-if="envelope.length" title="平台通用信封字段（只读）">
                <dl class="et-kv-grid">
                  <div v-for="env in envelope" :key="env.api" class="et-kv-row">
                    <dt>{{ env.name }}</dt>
                    <dd>{{ formatFieldType(env.type) }}<template v-if="env.desc"> · {{ env.desc }}</template></dd>
                  </div>
                </dl>
              </Disclosure>
            </section>

            <!-- 订阅方 -->
            <section class="et-sub-section">
              <h3 class="et-h3">订阅方</h3>
              <EditableTable v-model:rows="editSubs" :columns="editSubColumns" :row-key="editRowKey"
                :create-row="() => FORMS.subs.blank()" add-text="添加订阅方" empty-text="暂无订阅方" :disabled="!canEdit">
                <template #cell-kind="{ row }"><a-select v-model:value="row.kind" :disabled="!canEdit" :options="['规则', '自动化', '通知', '外部订阅'].map(v => ({ value: v, label: v }))" /></template>
                <template #cell-name="{ row }">
                  <div class="et-cell-stack">
                    <a-input v-model:value="row.name" :disabled="!canEdit" placeholder="订阅方名称" />
                    <a-input v-if="row.kind === '规则'" v-model:value="row.ruleId" :disabled="!canEdit" placeholder="关联规则编号" />
                  </div>
                </template>
                <template #cell-filter="{ row }"><a-input v-model:value="row.filter" :disabled="!canEdit" placeholder="留空匹配全部事件" /></template>
                <template #cell-then="{ row }"><a-input v-model:value="row.then" :disabled="!canEdit" placeholder="收到后处理" /></template>
                <template #cell-status="{ row }"><a-select v-model:value="row.status" :disabled="!canEdit" :options="['启用', '停用'].map(v => ({ value: v, label: v }))" /></template>
              </EditableTable>
            </section>
          </div>
        </a-spin>
      </div>
    </SubPage>

    <!-- 第 3 级：模拟触发与运行记录子界面 -->
    <SubPage v-else-if="sub === 'runs'" :title="`模拟触发与运行记录 · ${cur.name || selected}`" back-label="返回事件详情" readonly @back="openSub()">
      <template #actions>
        <div class="et-sub-switch" role="tablist" aria-label="事件运行与模拟视图">
          <a-button :type="runsView === 'recent' ? 'primary' : 'default'" @click="runsView = 'recent'">近期事件</a-button>
          <a-button :type="runsView === 'simulate' ? 'primary' : 'default'" :disabled="cur.status === '草稿' || (real && (readonly || dirty))" @click="simulate">模拟触发</a-button>
          <a-button :type="runsView === 'stats' ? 'primary' : 'default'" @click="runsView = 'stats'">运行概况</a-button>
          <a-button v-if="real" :type="runsView === 'exceptions' ? 'primary' : 'default'" @click="runsView = 'exceptions'">投递异常</a-button>
        </div>
      </template>

      <div class="et-runs-page">
        <!-- 近期事件 -->
        <template v-if="runsView === 'recent'">
          <div class="et-runs-tools">
            <a-segmented v-model:value="range" :options="RANGES" size="small" />
            <a-segmented v-model:value="outcome" :options="OUTCOMES" size="small" />
            <InfoTip text="事件流按时间倒序，点事件编号查看投递过程" />
            <span class="et-sp" />
            <a-button v-if="real && app.workspace?.role === 'owner'" :disabled="!canSettleInert" :loading="inertBusy" @click="settleInert">核对无订阅事件</a-button>
          </div>
          <div v-if="recentErr" class="et-err"><span class="c-error et-err-m" :title="recentErr">近期事件加载失败：{{ recentErr }}</span><a-button size="small" @click="loadRecent(true)">重试</a-button></div>
          <div ref="recentViewport" class="paged-scroll et-table-viewport">
            <a-table :columns="recentCols" :data-source="recent.items" :loading="recentLoading" :pagination="false" table-layout="fixed" size="middle" row-key="id"
              :locale="{ emptyText: cur.status === '草稿' ? '草稿未发布，暂无事件' : '该时间范围内没有事件' }">
              <template #bodyCell="{ column, record }">
                <template v-if="column.key === 'id'"><button type="button" class="ui-text-btn num et-event-id" :title="record.id" @click="drawer.open('event', record.id)">{{ record.id }}</button></template>
                <template v-else-if="column.key === 'obj'">
                  <span :title="record.objLabel"><ObjRef v-if="record.objKind" :kind="record.objKind" :id="record.objId">{{ record.objLabel }}</ObjRef>
                  <span v-else class="num">{{ record.objLabel }}</span></span>
                </template>
                <template v-else-if="column.key === 'subs'"><span class="num">{{ record.subscribers }}</span></template>
                <template v-else-if="column.key === 'lat'"><span class="num">{{ record.latencyMs == null ? '未知' : `${record.latencyMs} 毫秒` }}</span></template>
                <template v-else-if="column.key === 'outcome'"><StatusDot :tone="outcomeTone(record.outcome)" :text="eventOutcomeText(record)" /></template>
              </template>
            </a-table>
          </div>
          <AppPagination v-model:page="eq.page.value" v-model:size="eq.size.value" :total="recent.total" :default-size="eq.defaultSize" unit="条" :empty="false">
            <template #extra><span class="et-muted">保留期 {{ cur.retention }}</span></template>
          </AppPagination>
        </template>

        <!-- 模拟触发与校验结果（同屏完成，无连续弹窗） -->
        <div v-else-if="runsView === 'simulate'" class="et-sim-split">
          <section class="et-sim-col">
            <div class="et-sub-head">
              <h3 class="et-h3">测试载荷输入</h3>
              <a-button type="primary" :loading="simulating" :disabled="cur.status === '草稿' || (real && (readonly || dirty))" @click="submitSimulation">触发测试</a-button>
            </div>
            <div v-if="!cur.specific.length" class="et-muted">该事件无自定义载荷字段，可直接点击触发测试。</div>
            <div v-for="field in cur.specific" :key="field.api" class="et-sim-field">
              <label class="et-sim-label">{{ field.name }} <span v-if="field.required" class="c-error">*</span></label>
              <PayloadValueEditor :node="field" v-model="simulationPayload[field.api]" />
            </div>
          </section>

          <section class="et-sim-col et-sim-result" aria-live="polite">
            <h3 class="et-h3">模拟结果与投递链路</h3>
            <a-empty v-if="!simulation" description="填写测试载荷后点击“触发测试”查看校验与订阅投递效果" />
            <template v-else>
              <a-alert type="info" :message="simulation.message" show-icon />
              <ul v-if="simulation.checks.length" class="et-sim-checks">
                <li v-for="(item, idx) in simulation.checks" :key="idx"><strong>{{ item.name }}</strong>：{{ item.message }}</li>
              </ul>
              <template v-if="simulation.testEventId">
                <div class="et-muted">测试事件编号：<span class="num">{{ simulation.testEventId }}</span></div>
                <EventDeliveries :event-id="simulation.testEventId" />
              </template>
            </template>
          </section>
        </div>

        <!-- 运行概况 -->
        <div v-else-if="runsView === 'stats'" class="et-monitor">
          <template v-if="cur.status !== '草稿'">
            <div class="et-sub-head">
              <h3 class="et-h3">近 14 天事件趋势</h3>
              <span class="et-muted">截至 {{ asOf }}</span>
            </div>
            <div v-if="rtErr" class="et-err"><span class="c-error et-err-m" :title="rtErr">运行统计加载失败：{{ rtErr }}</span><a-button size="small" @click="loadRt(cur.id)">重试</a-button></div>
            <dl class="et-kv-grid">
              <div class="et-kv-row"><dt>近 7 天事件数</dt><dd class="num">{{ fmtInt(weekly) }}</dd></div>
              <div class="et-kv-row"><dt>处理延迟 P95</dt><dd class="num">{{ health.p95 == null ? '未知' : `${health.p95} 毫秒` }}</dd></div>
              <div v-if="live" class="et-kv-row"><dt>待投递</dt><dd class="num">{{ health.pending }}</dd></div>
              <div class="et-kv-row"><dt>去重丢弃</dt><dd class="num">{{ health.dedup }}</dd></div>
              <div class="et-kv-row"><dt>投递异常</dt><dd class="num"><span :class="{ 'c-error': health.failed }">{{ health.failed }}</span> 失败 / {{ health.partial }} 部分</dd></div>
            </dl>
            <div class="et-chart"><EChart :option="chartOption" /></div>
          </template>
          <a-empty v-else class="et-empty" description="草稿未发布，暂无事件统计" />
        </div>

        <!-- 投递异常 -->
        <template v-else-if="runsView === 'exceptions' && real">
          <DeliveryExceptions :key="cur.id" :type-id="cur.id" />
        </template>
      </div>
    </SubPage>

    <!-- 第 2 级：事件详情页（直达双层层次卡片 + 弹出切换） -->
    <DetailPage v-else v-model:tab="tab" :title="cur.name || activeId" :tabs="detailTabs" :seed="cur.source || activeId">
      <template v-if="isDraft && bannerDraft" #banner>
        <DraftBanner :draft="bannerDraft" @submit="de.submit()" @discard="onDiscard()" />
      </template>

      <template #switcher>
        <EntitySwitcher
          :current-name="cur.name || activeId"
          :active-id="activeId"
          :current-group="cur.source"
          :items="switcherItems"
          :loading="listLoading || (real && !snapshotReady())"
          :total="listTotal"
          :page="lpage"
          :size="listSize"
          :kw="kw"
          :group-filter="switcherSource"
          :group-options="switcherSourceOptions"
          search-placeholder="搜索事件名称..."
          empty-text="没有匹配的事件类型"
          aria-label="切换事件类型"
          unit="个"
          list-label="查看目录"
          @pick="pick"
          @update:kw="kw = $event"
          @update:group-filter="switcherSource = $event"
          @update:page="lpage = $event"
          @update:size="listSize = $event"
          @back-to-list="toCatalog"
        >
          <template #footer>
            <a-button type="primary" size="small" :disabled="readonly || !real" @click="openChange('新建事件类型', true)">新建事件</a-button>
          </template>
        </EntitySwitcher>
      </template>

      <template #status>
        <span v-if="cur.source" class="et-src-chip">{{ cur.source }}</span>
        <StatusDot :tone="statusTone(cur.status || '已发布')" :text="cur.status || '已发布'" />
      </template>

      <template #actions>
        <a-button @click="openSub('runs')">模拟触发与运行记录</a-button>
        <template v-if="real">
          <a-tooltip :title="readonly ? reason : ''">
            <a-button type="primary" :disabled="!canEdit" @click="openEditSub()">编辑事件</a-button>
          </a-tooltip>
        </template>
        <template v-else>
          <a-tooltip v-if="readonly" :title="reason"><a-button disabled>发起变更</a-button></a-tooltip>
          <a-button v-else-if="!draft" type="primary" @click="openChange(`${cur.name}（${cur.api}）`)">发起变更</a-button>
          <a-button v-else-if="!isDraft" type="primary" @click="setView('draft')">继续编辑草稿</a-button>
          <a-button v-else type="primary" :disabled="!canEdit" @click="openEditSub()">编辑事件</a-button>
        </template>
        <ActionMenu :items="moreMenuItems" @select="onMoreSelect" />
      </template>

      <template v-if="cur.desc" #description>
        <p class="et-hero-desc">{{ cur.desc }}</p>
      </template>

      <template #meta>
        <div class="et-fact-bar">
          <span v-for="[label, value] in headerFacts" :key="label" class="et-fact-item">
            <span class="et-fact-label">{{ label }}：</span><span class="et-fact-val" :title="value">{{ value }}</span>
          </span>
        </div>
      </template>

      <a-alert v-if="deletion.error.value" type="error" :message="deletion.error.value" show-icon class="et-inline-alert" />
      <a-alert v-if="loadErr" type="error" :message="`事件类型加载失败：${loadErr}`" show-icon class="et-inline-alert" />
      <a-empty v-else-if="live && ready && !cur.id" description="所选事件类型不存在" class="et-empty" />
      <div v-else-if="!ready" class="et-wait"><a-spin /></div>
      <template v-else>
        <!-- 页签 1：载荷字段（无 API 名列） -->
        <div v-if="tab === 'payload'" class="et-tab-pane">
          <div ref="payloadViewport" class="paged-scroll">
            <a-table :columns="fieldCols" :data-source="fields.items" :pagination="false" size="middle" row-key="_key" :row-class-name="delRow"
              :locale="{ emptyText: '暂无载荷字段' }">
              <template #bodyCell="{ column, record }">
                <template v-if="column.key === 'name'">
                  <span class="et-row-title">{{ record.name }}</span><span v-if="record._env" class="et-muted"> · 信封</span>
                </template>
                <template v-else-if="column.key === 'type'"><TypeBadge :type="record.type" :text="formatFieldType(record.type)" /></template>
                <template v-else-if="column.key === 'required'">{{ record.required ? '是' : '否' }}</template>
              </template>
            </a-table>
          </div>
        </div>

        <!-- 页签 2：订阅方 -->
        <div v-else-if="tab === 'subs'" class="et-tab-pane">
          <div ref="subscriberViewport" class="paged-scroll">
            <a-table :columns="subCols" :data-source="subscriberPage.items" :pagination="false" size="middle" row-key="_key" :row-class-name="delRow"
              :locale="{ emptyText: '暂无订阅方' }">
              <template #bodyCell="{ column, record }">
                <template v-if="column.key === 'name'">
                  <template v-if="record.ruleId"><ObjRef kind="rule" :id="record.ruleId">{{ record.ruleId }}</ObjRef></template><span :class="{ 'et-gap': record.ruleId }">{{ record.name }}</span>
                </template>
                <template v-else-if="column.key === 'weekly'"><span class="num">{{ fmtInt(record.weekly) }}</span></template>
                <template v-else-if="column.key === 'status'">
                  <StatusDot :tone="record.status === '异常' ? 'warning' : record.status === '停用' ? 'draft' : 'normal'" :text="record.status" />
                </template>
              </template>
            </a-table>
          </div>
        </div>

        <!-- 页签 3：投递设置与开发者信息 -->
        <div v-else-if="tab === 'delivery'" class="et-delivery-pane">
          <section class="et-sub-section">
            <h3 class="et-h3">事件来源与投递策略</h3>
            <dl class="et-kv-grid">
              <div class="et-kv-row"><dt>来源</dt><dd>{{ cur.source || '—' }}</dd></div>
              <div class="et-kv-row">
                <dt>来源说明</dt>
                <dd>
                  <template v-if="cur.ruleId"><ObjRef kind="rule" :id="cur.ruleId">{{ cur.ruleId }}</ObjRef><span class="et-gap">{{ RULES[cur.ruleId]?.name || cur.sourceRef }}</span></template>
                  <span v-else :title="cur.sourceRef">{{ cur.sourceRef || '—' }}</span>
                </dd>
              </div>
              <div class="et-kv-row"><dt>触发对象</dt><dd>{{ cur.object || '—' }}</dd></div>
              <div class="et-kv-row"><dt>负责人</dt><dd>{{ cur.owner || '—' }}</dd></div>
              <div class="et-kv-row"><dt>去重键<InfoTip :text="dedupKeyHelp" /></dt><dd class="num" :title="String(dedupValues.dedupKey || '')">{{ dedupValues.dedupKey || '事件 ID' }}</dd></div>
              <div class="et-kv-row"><dt>去重窗口<InfoTip :text="dedupWindowHelp" /></dt><dd>{{ dedupValues.dedupWindow || '—' }}</dd></div>
              <div class="et-kv-row"><dt>投递保证</dt><dd :title="cur.delivery">{{ cur.delivery || '—' }}</dd></div>
              <div class="et-kv-row"><dt>顺序保证</dt><dd :title="cur.ordering">{{ cur.ordering || '—' }}</dd></div>
              <div class="et-kv-row"><dt>保留期</dt><dd>{{ cur.retention || '—' }}</dd></div>
              <div class="et-kv-row"><dt>说明</dt><dd :title="cur.desc">{{ cur.desc || '—' }}</dd></div>
            </dl>
          </section>

          <Disclosure title="开发者信息">
            <dl class="et-kv-grid">
              <div class="et-kv-row">
                <dt>调用标识</dt>
                <dd class="et-code-cell"><code class="num">{{ cur.api || '—' }}</code><button v-if="cur.api" type="button" class="ui-text-btn" @click="copyIdentifier">复制</button></dd>
              </div>
              <div v-if="cur.objectApi" class="et-kv-row"><dt>触发对象标识</dt><dd class="num">{{ cur.objectApi }}</dd></div>
            </dl>
          </Disclosure>
        </div>
      </template>

      <template v-if="!loadErr && ready && cur.id && (tab === 'payload' || tab === 'subs')" #footer>
        <AppPagination v-if="tab === 'payload'" v-model:page="fq.page.value" v-model:size="fq.size.value" :total="fields.total" :default-size="fq.defaultSize" unit="个" :empty="false" />
        <AppPagination v-else v-model:page="sq.page.value" v-model:size="sq.size.value" :total="subscriberPage.total" :default-size="sq.defaultSize" unit="个" :empty="false" />
      </template>
    </DetailPage>
  </template>

  <StartChangeModal v-model:open="changeOpen" :target-name="changeTarget" @ok="onStart" />
</template>

<style scoped>
.et-src-sel { width: 150px; }
.et-search-input { width: 220px; }
.et-row-title { color: var(--text-1); font-weight: 500; }
.et-src-chip {
  display: inline-flex; align-items: center; height: 22px; padding: 0 9px; border-radius: 999px;
  background: var(--soft-chip-bg); color: var(--text-2); font-size: 12px; font-weight: 500;
}
.et-hero-desc { margin: 0 0 0 48px; color: var(--text-2); font-size: var(--font-body); line-height: 1.6; }
:deep(.et-click-row) { cursor: pointer; }
.et-inline-alert { margin: 12px 24px 0; }
.et-title-desc { min-width: 0; max-width: 440px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text-3); font-size: var(--font-body); font-weight: 400; }
.et-draft-banner { margin-bottom: 8px; }
.et-fact-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 24px; padding: 2px 0; }
.et-fact-item { display: inline-flex; align-items: baseline; min-width: 0; max-width: 360px; }
.et-fact-label { flex: none; color: var(--text-3); }
.et-fact-val { color: var(--text-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.et-tab-pane { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.et-tab-pane :deep(.ant-table-wrapper) { padding: 0 12px; }
.et-tab-pane :deep(.ant-table-cell) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.et-delivery-pane { max-width: 1120px; padding: 12px 24px 36px; display: flex; flex-direction: column; gap: 16px; }
.et-sub-wrap { max-width: 1120px; padding: 16px 24px 40px; display: flex; flex-direction: column; gap: 12px; }
.et-edit-sections { display: flex; flex-direction: column; }
.et-sub-section { padding: 16px 0 20px; border-bottom: 1px solid var(--line-subtle, var(--g4)); display: flex; flex-direction: column; gap: 12px; }
.et-sub-section:first-child { padding-top: 4px; }
.et-sub-section:last-child { border-bottom: 0; }
.et-sub-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.et-h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); display: inline-flex; align-items: center; gap: 6px; }
.et-edit-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 24px; }
.et-wide { grid-column: 1 / -1; }
.et-cell-stack { display: flex; flex-direction: column; gap: 6px; }
.et-muted { color: var(--text-3); }
.et-kv-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 36px; margin: 0; }
.et-kv-row { display: grid; grid-template-columns: 108px minmax(0, 1fr); align-items: baseline; column-gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.et-kv-row dt { margin: 0; color: var(--text-3); display: inline-flex; align-items: center; gap: 4px; }
.et-kv-row dd { margin: 0; min-width: 0; color: var(--text-1); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.et-code-cell { display: inline-flex; align-items: center; gap: 10px; }
.et-gap { margin-left: 4px; }
.et-wait { display: flex; align-items: center; justify-content: center; min-height: 240px; }
.et-empty { margin: 48px 0; }
.et-sub-switch { display: inline-flex; align-items: center; gap: 6px; }
.et-runs-page { flex: 1; min-height: 0; display: flex; flex-direction: column; padding: 16px 24px 20px; gap: 12px; }
.et-runs-tools { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.et-sp { flex: 1; }
.et-table-viewport { flex: 1; min-width: 0; min-height: 0; }
.et-event-id { display: block; width: 100%; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.et-err { display: flex; align-items: center; gap: 8px; white-space: nowrap; }
.et-err-m { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.et-monitor { display: flex; flex-direction: column; gap: 16px; max-width: 1120px; }
.et-chart { height: 240px; }
.et-sim-split { display: grid; grid-template-columns: minmax(280px, 1fr) minmax(320px, 1.2fr); gap: 28px; align-items: start; }
.et-sim-col { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
.et-sim-result { padding-left: 24px; border-left: 1px solid var(--line-subtle, var(--g4)); }
.et-sim-field { display: flex; flex-direction: column; gap: 6px; }
.et-sim-label { font-weight: 500; color: var(--text-1); }
.et-sim-checks { margin: 0; padding-left: 18px; color: var(--text-2); }
:deep(.et-del td) { text-decoration: line-through; color: var(--text-3); }
@media (max-width: 900px) {
  .et-title-desc { display: none; }
  .et-edit-grid, .et-kv-grid, .et-sim-split { grid-template-columns: minmax(0, 1fr); }
  .et-sim-result { padding-left: 0; padding-top: 16px; border-left: 0; border-top: 1px solid var(--line-subtle, var(--g4)); }
  .et-sub-wrap, .et-delivery-pane, .et-runs-page { padding: 12px 16px 24px; }
}
</style>
