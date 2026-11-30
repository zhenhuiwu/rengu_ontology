<script setup lang="ts">
/**
 * 对象类型（Stripe / Attio 层次卡片工作台）：
 *   第 1 级：?mode=list 或空库时展示全宽 CatalogPage（含筛选与底部分页）
 *   第 2 级：默认直接进入宽敞双层 DetailPage，标题旁 EntitySwitcher 弹出搜索/分组/分页切换，纯中文 5 列属性表
 *   第 3 级（&sub=）：编辑定义（DefinitionEditor）、从数据源导入（ObjectImportDrawer）、数据源与同步（source）、生命周期（lifecycle）、关联指标与视图（usage）
 */
import ActionMenu, { type ActionMenuItem } from '@/components/ActionMenu.vue';
import AppPagination from '@/components/AppPagination.vue';
import SourceColumn from '@/components/SourceColumn.vue';
import StatusDot from '@/components/StatusDot.vue';
import TypeBadge from '@/components/TypeBadge.vue';
import CatalogPage from '@/components/layout/CatalogPage.vue';
import DetailPage from '@/components/layout/DetailPage.vue';
import EntitySwitcher, { type EntitySwitcherItem } from '@/components/layout/EntitySwitcher.vue';
import { createDefinitionCode } from '@/utils/definitionCode';
import { PROPERTY_TYPE_OPTIONS, typeLabel } from '@/utils/typeLabels';
import { useAppStore } from '@/stores/app';
import { apiClient, currentApiContext, isApiError } from '@/api/http';
import { getObjectMirror, listDatasources, startObjectMirror } from '@/api/datasources';
import { listFunctions, type FunctionRow } from '@/api/functions';
import Disclosure from '@/components/Disclosure.vue';
import ExternalReadBindingModal from '@/pages/data/ExternalReadBindingModal.vue';
import GovernedBindingModal from '@/pages/data/GovernedBindingModal.vue';
import ObjectSearch from '@/pages/objects/ObjectSearch.vue';
import { qaReal } from '@/api/qa';
import { computed, reactive, ref, shallowRef, watch, onMounted, onBeforeUnmount } from 'vue';
import { useRoute, useRouter, type LocationQueryRaw } from 'vue-router';
import StartChangeModal from './parts/StartChangeModal.vue';
import DraftBanner from './parts/DraftBanner.vue';
import DefinitionEditor from './parts/DefinitionEditor.vue';
import { useAssistantDraft, useAssistantCurrentDefinition } from '@/composables/useAssistantDraft';
import ObjectImportDrawer from './parts/ObjectImportDrawer.vue';
import { provisionManagedStorage, recollectObjectMetadata, type MetadataDiff } from '@/api/objectImport';
import { loadDraftState, useDraftView, draftOf } from './parts/useDraftView';
import { useStaticCr, useRealCrRecords, draftRows, draftFields } from './parts/useStaticCr';
import { message } from 'ant-design-vue';
import { useConfirmStore } from '@/stores/confirm';
import { LINKS as ALL_LINKS, LINK_OBJECTS, defaultLabel, objName } from '@/mock/links';
import { OBJECT_PROPS, objectMeta, dbOf, ORDER_MAP_ROWS as MAP_ROWS, type ObjProp } from '@/mock/objectProps';
import { qObjType, QUALITY_CHECKS } from '@/mock/quality';
import { legacyRevs } from '@/mock/objectHistory';
import { definitionDetail, type DefinitionValues } from '@/api/definitionForms';
import { applyModelChange, fetchCurrentAfterWrite, staticContextKey, isStaticReal, fetchStaticDetail, deleteObjectType, objectDeleteVersions } from '@/api/static';
import { useStaticPage } from './parts/useStaticPage';
import { DEFAULT_PAGE_SIZE, useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';
import MetricsTab from './parts/object/MetricsTab.vue';
import ViewsTab from './parts/object/ViewsTab.vue';
import PermissionsTab from './parts/object/PermissionsTab.vue';
import { crsOf } from './parts/object/objectGov';
import ObjBehaviorLifecycle from './parts/object/ObjBehaviorLifecycle.vue';
import ObjBehaviorActions from './parts/object/ObjBehaviorActions.vue';
import ObjBehaviorAutomation from './parts/object/ObjBehaviorAutomation.vue';

const DETAIL_TABS = ['properties', 'links', 'actions', 'automation', 'permissions', 'data'] as const;
const LEGACY_SUB_MAP: Record<string, string> = { mapping: 'source', lifecycle: 'lifecycle', metrics: 'usage', views: 'usage' };

const MOCK_TYPES = [
  { id: 'order', name: '订单', api: 'SalesOrder', group: '交易', props: 32, count: '1,286,402', status: '已发布' },
  { id: 'order_line', name: '订单行', api: 'SalesOrderLine', group: '交易', props: 14, count: '4,917,355', status: '已发布' },
  { id: 'refund', name: '退款单', api: 'Refund', group: '交易', props: 16, count: '38,914', status: '已发布' },
  { id: 'refund_line', name: '退款行', api: 'RefundLine', group: '交易', props: 11, count: '52,307', status: '已发布' },
  { id: 'member', name: '会员', api: 'Member', group: '客户', props: 22, count: '863,027', status: '已发布' },
  { id: 'member_level', name: '会员等级', api: 'MemberLevel', group: '客户', props: 6, count: '5', status: '已发布' },
  { id: 'store', name: '门店', api: 'Store', group: '组织', props: 18, count: '486', status: '已发布' },
  { id: 'region', name: '大区', api: 'Region', group: '组织', props: 9, count: '6', status: '已发布' },
  { id: 'province', name: '省份', api: 'Province', group: '组织', props: 5, count: '31', status: '已发布' },
  { id: 'product', name: '商品', api: 'Product', group: '商品', props: 26, count: '48,213', status: '已发布' },
  { id: 'category', name: '品类', api: 'Category', group: '商品', props: 7, count: '1,204', status: '已发布' },
  { id: 'promotion', name: '促销活动', api: 'Promotion', group: '商品', props: 19, count: '2,671', status: '已发布' },
  { id: 'warehouse', name: '仓库', api: 'Warehouse', group: '供应链', props: 12, count: '4', status: '已发布' },
  { id: 'inventory', name: '库存快照', api: 'InventorySnapshot', group: '供应链', props: 10, count: '9,412,880', status: '已发布' },
  { id: 'supplier', name: '供应商', api: 'Supplier', group: '供应链', props: 17, count: '1,148', status: '已发布' },
  { id: 'purchase', name: '采购单', api: 'PurchaseOrder', group: '供应链', props: 21, count: '76,530', status: '草稿' },
  { id: 'shipment', name: '出库单', api: 'Shipment', group: '供应链', props: 15, count: '1,197,226', status: '已发布' },
  { id: 'employee', name: '员工', api: 'Employee', group: '组织', props: 13, count: '7,382', status: '已发布' },
];
/** 真接口：GET /object-types 的已访问页及所选详情缓存；mock：页内常量 */
const TYPES: typeof MOCK_TYPES = isStaticReal() ? reactive([]) : MOCK_TYPES;
const firstId = ref('');
const realProps = ref<Record<string, ObjProp[]>>({});

const app = useAppStore();
const route = useRoute();
const router = useRouter();
const navigate = (query: LocationQueryRaw, push = false) =>
  (push && router.push ? router.push({ query }) : router.replace({ query }));

const extraMounted = ref(false);
onMounted(() => {
  extraMounted.value = typeof document !== 'undefined' && !!document.getElementById('page-extra');
});

const listMode = computed(() => route.query.mode === 'list');
const selected = computed(() => typeof route.query.type === 'string' ? route.query.type : '');
const rawTab = computed(() => typeof route.query.tab === 'string' ? route.query.tab : '');
const sub = computed(() => {
  if (typeof route.query.sub === 'string' && route.query.sub) return route.query.sub;
  if (selected.value && rawTab.value in LEGACY_SUB_MAP) return LEGACY_SUB_MAP[rawTab.value];
  return '';
});
// 仅在非目录模式且已有真实首项时落到默认详情，空库保持 ''
const activeId = computed(() =>
  selected.value || (!listMode.value ? (firstId.value || (!isStaticReal() ? TYPES[0]?.id : '') || '') : ''),
);
const tab = computed({
  get: () => (DETAIL_TABS as readonly string[]).includes(rawTab.value) ? rawTab.value : 'properties',
  set: (v) => navigate({
    ...route.query,
    ...(activeId.value ? { type: activeId.value } : {}),
    sub: undefined,
    tab: v === 'properties' ? undefined : v,
    p: undefined,
  }),
});

const publishedCurrent = computed(() => TYPES.find((t) => t.id === activeId.value) ?? { id: activeId.value, name: '', api: '', group: '', props: 0, count: '—', status: '草稿' });
const definitionOpen = ref(false), newDefinition = ref(false), importOpen = ref(false);
const usageSection = ref<'metrics' | 'views'>('metrics');
watch(rawTab, (t) => { if (t === 'views') usageSection.value = 'views'; else if (t === 'metrics') usageSection.value = 'metrics'; }, { immediate: true });

const metadataDiff = ref<MetadataDiff>(), metadataOpen = ref(false), metadataLoading = ref(false), provisioningManaged = ref(false);
const canProvisionManaged = computed(() => {
  if (!isStaticReal() || readonly.value || isDraft.value) return false;
  const tbl = srcTable.value.trim();
  return !tbl || tbl === '--' || tbl === '—' || tbl.startsWith('ont_m_') || tbl.startsWith('public.ont_m_');
});
const isManagedTable = computed(() => {
  const tbl = srcTable.value.trim();
  return tbl.startsWith('ont_m_') || tbl.startsWith('public.ont_m_');
});

async function initManagedStorage() {
  if (!canProvisionManaged.value || provisioningManaged.value || !activeId.value) return;
  const id = activeId.value, key = staticContextKey();
  provisioningManaged.value = true;
  try {
    const res = await provisionManagedStorage(id);
    if (id !== activeId.value || key !== staticContextKey()) return;
    const detail = await definitionDetail('object', id);
    if (id !== activeId.value || key !== staticContextKey()) return;
    realDetail.value = detail.fields;
    realProps.value = { ...realProps.value, [id]: detail.properties };
    OBJECT_PROPS[id] = detail.properties;
    await Promise.all([propPage.reload(), mappingPage.reload()]);
    message.success(`已就绪平台托管表 ${res.table} 并开通受控读写绑定`);
  } catch (e) {
    if (id === activeId.value && key === staticContextKey()) message.error(e instanceof Error ? e.message : String(e));
  } finally {
    provisioningManaged.value = false;
  }
}

async function recollectMetadata() {
  if (readonly.value || metadataLoading.value) return;
  const id = activeId.value, key = staticContextKey();
  metadataLoading.value = true;
  try {
    const result = await recollectObjectMetadata(id);
    if (id !== activeId.value || key !== staticContextKey()) return;
    metadataDiff.value = result; metadataOpen.value = true;
  } catch (e) { if (id === activeId.value && key === staticContextKey()) message.error(e instanceof Error ? e.message : String(e)); }
  finally { metadataLoading.value = false; }
}
watch(() => `${activeId.value}:${staticContextKey()}`, () => { metadataOpen.value = false; metadataDiff.value = undefined; });

function openDefinition(isNew = false) {
  if (readonly.value || !isStaticReal()) return;
  newDefinition.value = isNew;
  definitionOpen.value = true;
}
function openImport() {
  if (readonly.value || !isStaticReal()) return;
  importOpen.value = true;
}
const assistantDraft = ref<Record<string, unknown>>();
watch(definitionOpen, open => { if (!open) assistantDraft.value = undefined; });
useAssistantDraft(['object'], () => readonly.value || definitionOpen.value, (draft, target) => {
  assistantDraft.value = { ...draft, ...(target === 'dictionary' ? { kind: '码表' } : {}) };
  openDefinition(true);
});

async function definitionSaved(result: { id: string; crId: string; published?: boolean }) {
  if (result.published) {
    await navigate({ ...route.query, mode: undefined, type: result.id, sub: undefined, view: undefined });
    await Promise.all([objectPage.reload(), propPage.reload(), mappingPage.reload()]);
    return;
  }
  const key = staticContextKey();
  await loadDraftState(true);
  if (key !== staticContextKey()) return;
  await navigate({ ...route.query, mode: undefined, type: result.id, sub: undefined, view: 'draft' });
  if (key === staticContextKey()) { await cr.reload(); if (key === staticContextKey()) await workflow.reload(); }
}

const workflow = useRealCrRecords();
const shownStatus = (t: (typeof TYPES)[number]) => {
  if (t.status !== '已发布') return t.status;
  if (isStaticReal()) {
    if (currentApiContext().ver) return t.status;
    const record = crsOf(t.id, workflow.rows.value).find((u) => ['草稿', '审核中', '已通过', '已驳回'].includes(u.cr.status))?.cr;
    return record ? record.status === '草稿' ? '草稿中' : record.status === '已通过' ? '已通过待发布' : record.status : draftOf('object', t.id) ? '草稿中' : t.status;
  }
  if (crsOf(t.id).some((u) => u.cr.status === '审核中')) return '审核中';
  return draftOf('object', t.id) ? '草稿中' : '已发布';
};
const statusTone = (s: string) =>
  s === '已发布' ? 'normal' : s.startsWith('草稿') ? 'draft' : s === '已驳回' ? 'error' : 'warning';
const statusOf = (row: (typeof TYPES)[number]) => {
  const text = shownStatus(row);
  return { text, tone: statusTone(text) as 'normal' | 'draft' | 'warning' | 'error' | 'running' };
};

const pick = (id: string) => navigate({
  ...route.query, mode: undefined, type: id, sub: undefined, tab: undefined, view: undefined, p: undefined, lcpage: undefined, acpage: undefined, aupage: undefined,
  datakw: undefined, dataf: undefined, datasort: undefined, datapage: undefined, datasize: undefined, dataask: undefined, datapendingWritebacks: undefined,
}, true);
const openList = () => navigate({
  ...route.query, mode: 'list', sub: undefined, tab: undefined,
}, true);
const openSub = (name?: string) => navigate({
  ...route.query,
  mode: undefined,
  type: name ? (activeId.value || undefined) : (selected.value || activeId.value || undefined),
  sub: name || undefined,
  ...(LEGACY_SUB_MAP[rawTab.value] ? { tab: undefined } : {}),
}, true);
const addLink = () => {
  void router.push({ path: '/build/ontology/link-types', query: { ontology: route.query.ontology, form: 'new', from: current.value.id } });
};

const dv = useDraftView('object', () => isStaticReal() ? activeId.value : publishedCurrent.value.id);
const { draft, isDraft: draftIsDraft, editTip, readonly, reason } = dv;
const cr = useStaticCr('object', () => ({ id: isStaticReal() ? activeId.value : publishedCurrent.value.id, name: publishedCurrent.value.name }), dv, workflow.reload);
const newTarget = computed(() => !!cr.head.value?.targets.find((t) => t.kind === 'object' && t.id === activeId.value)?.isNew);
const isDraft = computed(() => draftIsDraft.value || (isStaticReal() && !readonly.value && !!draft.value && newTarget.value));
const current = computed(() => isStaticReal() && isDraft.value ? { ...publishedCurrent.value, id: activeId.value, ...draftFields(cr.items.value, 'def') } as (typeof TYPES)[number] : publishedCurrent.value);
const canEdit = computed(() => isDraft.value && (!isStaticReal() || cr.head.value?.status === '草稿' && !cr.loading.value && !cr.error.value));
const start = (opts: { join?: string; title?: string }) => cr.start(opts);
const changeOpen = ref(false);
const changeTarget = ref('');

// 第 1 级：目录筛选与固定 20 条分页
const kw = ref('');
const groupFilter = ref('');
const LPAGE = DEFAULT_PAGE_SIZE;
const listSize = shallowRef(LPAGE);
const lpage = ref(1);
watch([kw, groupFilter, listSize], () => { lpage.value = 1; });
const visibleTypes = computed(() => {
  const added = isStaticReal() ? cr.head.value?.targets.filter((t) => t.kind === 'object' && t.isNew && !TYPES.some((o) => o.id === t.id)) ?? [] : [];
  return [...TYPES, ...added.map((t) => ({ id: t.id, name: t.id === activeId.value ? current.value.name || t.name || '' : t.name || t.id, api: t.id === activeId.value ? current.value.api || t.id : t.id, group: t.id === activeId.value ? current.value.group : '', props: t.id === activeId.value ? PROPS.value.length : 0, count: '—', status: '草稿' }))];
});
const groupOptions = computed(() => {
  const groups = [...new Set(visibleTypes.value.map(t => t.group).filter(Boolean))];
  return [{ value: '', label: '全部业务分组' }, ...groups.map(g => ({ value: g, label: g }))];
});
const filtered = computed(() => visibleTypes.value.filter((t) =>
  (!groupFilter.value || t.group === groupFilter.value)
  && (!kw.value || t.name.includes(kw.value) || t.api.toLowerCase().includes(kw.value.toLowerCase()))));
const objectPage = useStaticPage<(typeof MOCK_TYPES)[number]>(() => '/object-types', () => ({ kw: kw.value }), lpage, listSize);
watch(objectPage.items, (rows) => {
  if (!isStaticReal()) return;
  for (const row of rows) { const i = TYPES.findIndex((t) => t.id === row.id); if (i >= 0) TYPES[i] = row; else TYPES.push(row); }
  if (!firstId.value && rows.length) firstId.value = rows[0].id;
});
const list = computed(() => isStaticReal()
  ? (groupFilter.value ? objectPage.items.value.filter(t => t.group === groupFilter.value) : objectPage.items.value)
  : filtered.value.slice((lpage.value - 1) * listSize.value, lpage.value * listSize.value));
const listTotal = computed(() => isStaticReal() ? objectPage.total.value : filtered.value.length);

const switcherItems = computed<EntitySwitcherItem[]>(() => list.value.map((row) => {
  const st = statusOf(row);
  return {
    id: row.id,
    name: row.name,
    group: row.group,
    countText: `${row.props} 属性`,
    statusText: st.text,
    statusTone: st.tone,
  };
}));

const CATALOG_COLS = [
  { title: '对象名称', key: 'name', width: 155, ellipsis: true },
  { title: '业务分组', dataIndex: 'group', width: 96, ellipsis: true },
  { title: '属性数', dataIndex: 'props', width: 76 },
  { title: '创建人', key: 'owner', width: 96, ellipsis: true },
  { title: '更新时间', key: 'time', width: 186, ellipsis: true },
  { title: '备注', key: 'desc', width: 260, ellipsis: true },
  { title: '状态', key: 'status', width: 108 },
];

const catalogExtras = ref<Record<string, { owner?: string; time?: string; desc?: string }>>({});
let catalogExtrasSeq = 0;
watch([listMode, staticContextKey], async () => {
  if (!listMode.value || !isStaticReal()) return;
  const my = ++catalogExtrasSeq, key = staticContextKey();
  try {
    const [brief, caps] = await Promise.all([
      fetchStaticDetail<Array<{ key: string; owner?: string; cutoff?: string }>>('/object-types/brief').catch(() => []),
      fetchStaticDetail<{ objects?: Array<{ id: string; description?: string }> }>('/meta/capabilities').catch(() => ({ objects: [] })),
    ]);
    if (my !== catalogExtrasSeq || key !== staticContextKey()) return;
    const next: Record<string, { owner?: string; time?: string; desc?: string }> = {};
    for (const b of brief ?? []) next[b.key] = { ...next[b.key], owner: b.owner, time: b.cutoff };
    for (const o of caps?.objects ?? []) next[o.id] = { ...next[o.id], desc: o.description };
    catalogExtras.value = next;
  } catch { /* 非阻断辅助字段 */ }
}, { immediate: true });

function catalogMeta(record: (typeof TYPES)[number]) {
  if (!isStaticReal()) {
    const qItem = qObjType(record.id);
    const mItem = objectMeta(record.id, record.name, record.group);
    const rev = crsOf(record.id)[0]?.cr;
    return {
      owner: rev?.owner || qItem?.owner || '—',
      time: rev?.updatedAt || qItem?.cutoff || '—',
      desc: mItem.desc || '—',
    };
  }
  const ex = catalogExtras.value[record.id];
  const crMatch = crsOf(record.id, workflow.rows.value)[0]?.cr;
  return {
    owner: crMatch?.owner || ex?.owner || '—',
    time: crMatch?.updatedAt || ex?.time || '—',
    desc: ex?.desc || '—',
  };
}

// —— 属性 ——
interface PropertyDerivationConfig {
  enabled: boolean;
  functionCode: string;
  cacheMode: 'on_demand_cached' | 'materialized';
  ttlSeconds: number;
  inputMapping: Record<string, string>;
}
interface PropertyTimeseriesConfig {
  enabled: boolean;
  datasourceId: string;
  datasourceCode?: string;
  devicePathTemplate: string;
  table?: string;
  measurement: string;
  defaultAgg: 'last' | 'avg' | 'max' | 'min';
  unit: string;
}
type P = ObjProp & {
  required?: boolean;
  filterable?: boolean;
  searchable?: boolean;
  sortable?: boolean;
  derivation?: Partial<PropertyDerivationConfig> | null;
  timeseriesSpec?: Partial<PropertyTimeseriesConfig> | null;
};
const ADDED = reactive<Record<string, P[]>>({});
const confirm = useConfirmStore();
const deletingObject = ref(false);
async function deleteCurrentObject() {
  if (readonly.value || deletingObject.value || !current.value.id) return;
  const id = current.value.id, key = staticContextKey();
  deletingObject.value = true;
  try {
    const versions = await objectDeleteVersions(id);
    if (key !== staticContextKey() || id !== current.value.id) return;
    const ok = await confirm.ask({
      title: '删除对象类型', target: current.value.name || id, okText: '删除', danger: true,
      impact: '删除立即生效，历史修改记录保留；源数据库中的表和数据不会删除。存在引用时无法删除。',
    });
    if (!ok || key !== staticContextKey() || id !== current.value.id) return;
    await deleteObjectType(id, versions);
    const i = TYPES.findIndex(t => t.id === id); if (i >= 0) TYPES.splice(i, 1);
    firstId.value = '';
    await navigate({ ...route.query, type: undefined, sub: undefined, view: undefined });
    await objectPage.reload();
    message.success('对象类型已删除');
  } catch (e) { message.error(e instanceof Error ? e.message : String(e)); }
  finally { deletingObject.value = false; }
}

async function discardDraft() {
  const d = draft.value;
  if (!d) return;
  const id = current.value.id;
  const ok = await confirm.ask({
    title: '放弃草稿', target: `${d.id} · ${current.value.name}`, okText: '放弃', danger: true,
    impact: '丢弃本对象在草稿里的全部改动（含已保存的），当前已生效内容保留。',
  });
  if (ok && current.value.id === id && await cr.discard()) delete ADDED[id];
}

const PROPS = computed<P[]>(() => {
  const base = (isStaticReal() ? realProps.value[current.value.id] : OBJECT_PROPS[current.value.id]) ?? [];
  if (isStaticReal()) return isDraft.value ? draftRows(base, cr.items.value, 'properties', (p) => p.api, (r, p) => ({ ...p, ...(r.after as P) })) : base;
  return [...(isDraft.value ? ADDED[current.value.id] ?? [] : []), ...base];
});

const addOpen = ref(false);
const editingProp = ref<P | null>(null);
const addLock = ref<number>(), addSaving = ref(false);
const addContext = ref('');
const directPropertyEdit = computed(() => isStaticReal() && !readonly.value && !isDraft.value);
const publishedFunctions = ref<FunctionRow[]>([]);
const iotdbDatasources = ref<{ value: string; label: string }[]>([]);
const extCatalogLoading = ref(false);

interface DerivationMapRow { param: string; propApi: string }

const addForm = reactive({
  name: '',
  api: '',
  type: 'string',
  group: '其他',
  required: false,
  desc: '',
  derivation: {
    enabled: false,
    functionCode: '',
    cacheMode: 'on_demand_cached' as 'on_demand_cached' | 'materialized',
    ttlSeconds: 300,
    mappings: [] as DerivationMapRow[],
    draftParam: '',
    draftPropApi: undefined as string | undefined,
  },
  timeseriesSpec: {
    enabled: false,
    datasourceId: '',
    devicePathTemplate: '',
    measurement: '',
    defaultAgg: 'last' as 'last' | 'avg' | 'max' | 'min',
    unit: '',
  },
});

const CACHE_MODE_OPTIONS = [
  { value: 'on_demand_cached', label: '按需缓存 (on_demand_cached)' },
  { value: 'materialized', label: '物化存储 (materialized)' },
];
const TIMESERIES_AGG_OPTIONS = [
  { value: 'last', label: '最新值 (last)' },
  { value: 'avg', label: '均值 (avg)' },
  { value: 'max', label: '最大值 (max)' },
  { value: 'min', label: '最小值 (min)' },
];

const functionOptions = computed(() =>
  publishedFunctions.value.map((fn) => ({
    value: fn.id || fn.name,
    label: `${fn.title || fn.name}（${fn.id || fn.name}）`,
  })),
);

const propChoiceOptions = computed(() =>
  PROPS.value
    .filter((p) => !editingProp.value || p.api !== editingProp.value.api)
    .map((p) => ({ value: p.api, label: `${p.name}（${p.api}）` })),
);

const addErr = computed(() => {
  if (!addForm.name.trim()) return '请填写属性名称';
  if (addForm.derivation.enabled && !addForm.derivation.functionCode.trim()) return '请选择派生计算函数';
  if (addForm.timeseriesSpec.enabled) {
    if (!addForm.timeseriesSpec.datasourceId.trim()) return '请选择 IoTDB 数据源';
    if (!addForm.timeseriesSpec.devicePathTemplate.trim()) return '请填写设备路径模板或表名';
    if (!addForm.timeseriesSpec.measurement.trim()) return '请填写测点名称';
  }
  return '';
});

const derivPanelOpen = ref(false);
const tsPanelOpen = ref(false);
watch(() => addForm.derivation.enabled, (on) => { derivPanelOpen.value = on; });
watch(() => addForm.timeseriesSpec.enabled, (on) => { tsPanelOpen.value = on; });

function onDerivPanelToggle(next: boolean | undefined) {
  const wantOpen = Boolean(next);
  if (!addForm.derivation.enabled) {
    if (wantOpen) {
      addForm.derivation.enabled = true;
      derivPanelOpen.value = true;
    } else {
      derivPanelOpen.value = false;
    }
  } else {
    derivPanelOpen.value = wantOpen;
  }
}

function onTsPanelToggle(next: boolean | undefined) {
  const wantOpen = Boolean(next);
  if (!addForm.timeseriesSpec.enabled) {
    if (wantOpen) {
      addForm.timeseriesSpec.enabled = true;
      tsPanelOpen.value = true;
    } else {
      tsPanelOpen.value = false;
    }
  } else {
    tsPanelOpen.value = wantOpen;
  }
}

function nextUniquePropApi() {
  let code = createDefinitionCode('field');
  while (PROPS.value.some(p => p.api === code)) code = createDefinitionCode('field');
  return code;
}

async function loadPropertyExtCatalogs() {
  if (!isStaticReal()) return;
  extCatalogLoading.value = true;
  const ctx = currentApiContext();
  const opts = {
    readonlyParams: false,
    query: { ver: ctx.ver, previewAs: ctx.previewAs },
    headers: { 'X-Ontology-Id': ctx.ontologyId ?? '' },
  };
  try {
    const [fnRes, dsRes] = await Promise.all([
      listFunctions({ kw: '', status: '已发布', page: 1, size: 100 }, opts).catch(() => ({ items: [] as FunctionRow[] })),
      listDatasources().catch(() => []),
    ]);
    publishedFunctions.value = fnRes.items.filter((fn) => fn.status === '已发布');
    iotdbDatasources.value = dsRes
      .filter((d) => String(d.type ?? '').toLowerCase().includes('iotdb'))
      .map((d) => ({ value: d.id, label: `${d.name}（${d.id}）` }));
  } finally {
    extCatalogLoading.value = false;
  }
}

function onSelectDerivationFunction(code: unknown) {
  const fnCode = typeof code === 'string' ? code : '';
  addForm.derivation.functionCode = fnCode;
  const matched = publishedFunctions.value.find((fn) => fn.id === fnCode || fn.name === fnCode);
  if (!matched?.inputs?.length) return;
  const existing = new Map(addForm.derivation.mappings.map((m) => [m.param, m.propApi]));
  addForm.derivation.mappings = matched.inputs.map((inp) => ({
    param: inp.name,
    propApi: existing.get(inp.name) ?? PROPS.value.find((p) => p.api === inp.name)?.api ?? '',
  }));
}

function addDerivationMappingRow() {
  const param = addForm.derivation.draftParam.trim();
  const propApi = (addForm.derivation.draftPropApi ?? '').trim();
  if (!param || !propApi) return;
  const idx = addForm.derivation.mappings.findIndex((m) => m.param === param);
  if (idx >= 0) addForm.derivation.mappings[idx].propApi = propApi;
  else addForm.derivation.mappings.push({ param, propApi });
  addForm.derivation.draftParam = '';
  addForm.derivation.draftPropApi = undefined;
}

function removeDerivationMappingRow(index: number) {
  addForm.derivation.mappings.splice(index, 1);
}

function resetExtForm(source?: P | null) {
  const d = source?.derivation;
  const ts = source?.timeseriesSpec;
  const dEnabled = Boolean(d && d.enabled !== false && d.functionCode);
  const tsEnabled = Boolean(ts && ts.enabled !== false && (ts.datasourceId || ts.datasourceCode || ts.measurement || ts.devicePathTemplate || ts.table));
  const rawMapping = (d?.inputMapping && typeof d.inputMapping === 'object') ? d.inputMapping : {};
  addForm.derivation.enabled = dEnabled;
  addForm.derivation.functionCode = d?.functionCode ?? '';
  addForm.derivation.cacheMode = d?.cacheMode === 'materialized' ? 'materialized' : 'on_demand_cached';
  addForm.derivation.ttlSeconds = typeof d?.ttlSeconds === 'number' && Number.isFinite(d.ttlSeconds) ? d.ttlSeconds : 300;
  addForm.derivation.mappings = Object.entries(rawMapping).map(([param, propApi]) => ({ param, propApi: String(propApi ?? '') }));
  addForm.derivation.draftParam = '';
  addForm.derivation.draftPropApi = undefined;

  addForm.timeseriesSpec.enabled = tsEnabled;
  addForm.timeseriesSpec.datasourceId = ts?.datasourceId || ts?.datasourceCode || '';
  addForm.timeseriesSpec.devicePathTemplate = ts?.devicePathTemplate || ts?.table || '';
  addForm.timeseriesSpec.measurement = ts?.measurement || '';
  addForm.timeseriesSpec.defaultAgg = (['last', 'avg', 'max', 'min'] as const).includes(ts?.defaultAgg as 'last')
    ? (ts?.defaultAgg as 'last' | 'avg' | 'max' | 'min')
    : 'last';
  addForm.timeseriesSpec.unit = ts?.unit || '';
  derivPanelOpen.value = dEnabled;
  tsPanelOpen.value = tsEnabled;
}

async function openPropertyModal(existing?: P | null) {
  if (directPropertyEdit.value) {
    const key = staticContextKey(), id = current.value.id;
    try { const version = await fetchCurrentAfterWrite(); if (key !== staticContextKey() || id !== current.value.id) return; addLock.value = version.lockVersion; }
    catch (e) { message.error(e instanceof Error ? e.message : String(e)); return; }
  }
  editingProp.value = existing ? { ...existing } : null;
  Object.assign(addForm, {
    name: existing?.name ?? '',
    api: existing?.api ?? nextUniquePropApi(),
    type: existing?.type ?? 'string',
    group: existing?.group ?? '其他',
    required: Boolean(existing?.required || existing?.pk),
    desc: existing?.desc ?? '',
  });
  resetExtForm(existing);
  addContext.value = JSON.stringify([staticContextKey(), current.value.id]);
  addOpen.value = true;
  void loadPropertyExtCatalogs();
}

function openAdd() {
  return openPropertyModal(null);
}

function openEditProp(record: P) {
  return openPropertyModal(record);
}

async function saveAdd() {
  // 零断层归并：自动提交未点击“添加”的参数映射草稿
  if (addForm.derivation.enabled && addForm.derivation.draftParam.trim() && addForm.derivation.draftPropApi) {
    addDerivationMappingRow();
  }
  const isEditing = Boolean(editingProp.value);
  if (!isEditing && (!addForm.api.trim() || PROPS.value.some(p => p.api === addForm.api.trim()))) addForm.api = nextUniquePropApi();
  if (addErr.value || addSaving.value) return;
  if (addContext.value !== JSON.stringify([staticContextKey(), current.value.id]) || (isStaticReal() && !directPropertyEdit.value && !canEdit.value)) {
    message.error('对象或身份已切换，请重新打开编辑');
    return;
  }
  const descText = addForm.desc.trim() || (addForm.required ? '必填' : '');
  const inputMapping: Record<string, string> = {};
  for (const row of addForm.derivation.mappings) {
    if (row.param.trim() && row.propApi.trim()) inputMapping[row.param.trim()] = row.propApi.trim();
  }
  const derivationPayload: PropertyDerivationConfig | null | undefined = addForm.derivation.enabled
    ? {
        enabled: true,
        functionCode: addForm.derivation.functionCode.trim(),
        cacheMode: addForm.derivation.cacheMode,
        ttlSeconds: Math.max(0, Number(addForm.derivation.ttlSeconds) || 0),
        inputMapping,
      }
    : (isEditing && editingProp.value?.derivation ? null : undefined);

  const pathOrTable = addForm.timeseriesSpec.devicePathTemplate.trim();
  const isTreePath = pathOrTable.startsWith('root.');
  const timeseriesPayload: PropertyTimeseriesConfig | null | undefined = addForm.timeseriesSpec.enabled
    ? {
        enabled: true,
        datasourceId: addForm.timeseriesSpec.datasourceId.trim(),
        datasourceCode: addForm.timeseriesSpec.datasourceId.trim(),
        devicePathTemplate: pathOrTable,
        ...(isTreePath ? {} : { table: pathOrTable }),
        measurement: addForm.timeseriesSpec.measurement.trim(),
        defaultAgg: addForm.timeseriesSpec.defaultAgg,
        unit: addForm.timeseriesSpec.unit.trim(),
      }
    : (isEditing && editingProp.value?.timeseriesSpec ? null : undefined);

  const p: P = {
    ...(editingProp.value ?? {}),
    api: addForm.api.trim(),
    name: addForm.name.trim(),
    type: addForm.type,
    group: addForm.group || '其他',
    source: editingProp.value?.source ?? '--',
    desc: descText,
    ...(derivationPayload !== undefined ? { derivation: derivationPayload } : {}),
    ...(timeseriesPayload !== undefined ? { timeseriesSpec: timeseriesPayload } : {}),
  };
  const extraBadges = [
    addForm.derivation.enabled ? '函数派生' : '',
    addForm.timeseriesSpec.enabled ? '时序测点' : '',
  ].filter(Boolean);
  const afterSummary = `${p.name}（${typeLabel(p.type)}${extraBadges.length ? ` · ${extraBadges.join(' / ')}` : ''}）`;
  const rows = [
    isEditing
      ? { key: p.api, op: 'update' as const, before: editingProp.value, after: { ...p, required: addForm.required }, type: '属性', field: `${p.name} ${p.api}`, afterText: afterSummary }
      : { key: p.api, op: 'add' as const, after: { ...p, required: addForm.required }, type: '属性', field: `${p.name} ${p.api}`, afterText: afterSummary },
  ];
  let ok = false;
  if (directPropertyEdit.value) {
    if (addLock.value === undefined) { message.error('编辑基线尚未加载，请重新打开编辑'); return; }
    const key = staticContextKey(), id = current.value.id; addSaving.value = true;
    try {
      await applyModelChange({ kind: 'object', id, isNew: false }, [{ section: 'properties', rows }], addLock.value);
      if (key === staticContextKey() && id === current.value.id) {
        await propPage.reload();
        if (realProps.value[id]) {
          const list = [...realProps.value[id]];
          const idx = list.findIndex((item) => item.api === p.api);
          if (idx >= 0) list[idx] = p; else list.unshift(p);
          realProps.value = { ...realProps.value, [id]: list };
        }
        ok = true;
      }
    }
    catch (e) { message.error(e instanceof Error ? e.message : String(e)); }
    finally { addSaving.value = false; }
  } else ok = await cr.save('properties', rows);
  if (!ok) return;
  if (!isStaticReal()) {
    const arr = (ADDED[current.value.id] ??= []);
    const idx = arr.findIndex((item) => item.api === p.api);
    if (idx >= 0) arr[idx] = p;
    else if (!isEditing) arr.unshift(p);
    else {
      const baseList = OBJECT_PROPS[current.value.id];
      const baseIdx = baseList?.findIndex((item) => item.api === p.api) ?? -1;
      if (baseIdx >= 0 && baseList) baseList[baseIdx] = p;
    }
  }
  addOpen.value = false;
  if (!isEditing) ppage.value = 1;
  const verb = isEditing ? '已更新' : '已新增';
  message.success(directPropertyEdit.value ? `${verb}属性“${addForm.name.trim()}”` : `${verb}属性“${addForm.name.trim()}”，保存到草稿 ${draft.value?.id ?? ''}`);
}

const pkw = ref('');
const ppage = ref(1);
const propertyViewport = ref<HTMLElement | null>(null);
const { size: PPAGE } = useAdaptivePageSize({ container: propertyViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 100, onSizeChange: () => { ppage.value = 1; } });
watch(pkw, () => { ppage.value = 1; });
watch(() => [current.value.id, isDraft.value], () => { ppage.value = 1; mpage.value = 1; });
const srcProps = computed(() => PROPS.value);
const pfiltered = computed(() => srcProps.value.filter((p) => !pkw.value || p.name.includes(pkw.value) || p.api.includes(pkw.value) || (p.desc ?? '').includes(pkw.value)));
const propPage = useStaticPage<P>(() => activeId.value ? `/object-types/${encodeURIComponent(activeId.value)}/properties` : '', () => ({ kw: pkw.value, ...(isDraft.value && draft.value ? { crId: draft.value.id } : {}) }), ppage, PPAGE, () => !!activeId.value && !listMode.value && tab.value === 'properties');
const prows = computed(() => isStaticReal() ? propPage.items.value : pfiltered.value.slice((ppage.value - 1) * PPAGE.value, ppage.value * PPAGE.value));
const propTotal = computed(() => isStaticReal() ? propPage.total.value : pfiltered.value.length);

// 批量编辑属性
const bulkOn = computed(() => isStaticReal() && canEdit.value);
const bulkKeys = ref<string[]>([]);
const bulkOpen = ref(false), bulkSaving = ref(false);
type Tri = '' | 'yes' | 'no';
const BULK_FLAGS = [['searchable', '可搜索'], ['filterable', '可筛选'], ['sortable', '可排序'], ['listed', '列表显示'], ['sensitive', '敏感']] as const;
const bulkForm = reactive<{ visibility: string } & Record<(typeof BULK_FLAGS)[number][0], Tri>>({ visibility: '', searchable: '', filterable: '', sortable: '', listed: '', sensitive: '' });
const bulkDirty = computed(() => !!bulkForm.visibility || BULK_FLAGS.some(([k]) => !!bulkForm[k]));
watch(() => [current.value.id, isDraft.value, ppage.value, pkw.value, bulkOn.value], () => { bulkKeys.value = []; });
function openBulk() { Object.assign(bulkForm, { visibility: '', searchable: '', filterable: '', sortable: '', listed: '', sensitive: '' }); bulkOpen.value = true; }
async function saveBulk() {
  if (!bulkDirty.value || !bulkKeys.value.length || bulkSaving.value) return;
  const picked = (prows.value as (P & Record<string, unknown>)[]).filter((p) => bulkKeys.value.includes(p.api));
  const changes: Record<string, unknown> = bulkForm.visibility ? { visibility: bulkForm.visibility } : {};
  for (const [k] of BULK_FLAGS) if (bulkForm[k]) changes[k] = bulkForm[k] === 'yes';
  const rows = picked.map((p) => {
    const after: Record<string, unknown> = { ...p, ...changes };
    if (after.visibility === 'hidden') Object.assign(after, { filterable: false, sortable: false, listed: false });
    if (after.sensitive) after.filterable = false;
    if (after.type === 'long_text') Object.assign(after, { filterable: false, sortable: false });
    return { key: p.api, before: p, after, type: '属性', field: `${p.name} ${p.api}`, afterText: `批量编辑：${Object.keys(changes).join('、')}` };
  });
  bulkSaving.value = true;
  try {
    if (!await cr.save('properties', rows)) return;
  } finally { bulkSaving.value = false; }
  bulkOpen.value = false; bulkKeys.value = [];
  message.success(`已批量修改 ${rows.length} 个属性，保存到草稿 ${draft.value?.id ?? ''}`);
}

const PROP_COLS = computed(() => [
  { title: '属性名称', key: 'name', width: 220, ellipsis: true },
  { title: '数据类型', key: 'type', width: 150, ellipsis: true },
  { title: '属性分组', key: 'group', width: 112, ellipsis: true },
  { title: '约束与能力', key: 'caps', width: 260, ellipsis: true },
  { title: '业务说明', key: 'desc', dataIndex: 'desc', ellipsis: true },
  ...(canAddProp.value || canEdit.value ? [{ title: '操作', key: 'op', width: 72 }] : []),
]);
const propSelection = computed(() => bulkOn.value
  ? { selectedRowKeys: bulkKeys.value, onChange: (keys: (string | number)[]) => { bulkKeys.value = keys.map(String); } }
  : undefined);

function capabilityTags(p: P) {
  const tags: { text: string; tone: 'neutral' | 'warn' | 'brand' | 'info' }[] = [];
  if (p.derivation && p.derivation.enabled !== false && p.derivation.functionCode) tags.push({ text: '派生', tone: 'brand' });
  if (p.timeseriesSpec && p.timeseriesSpec.enabled !== false && (p.timeseriesSpec.datasourceId || p.timeseriesSpec.datasourceCode || p.timeseriesSpec.measurement)) {
    tags.push({ text: '时序', tone: 'info' });
  }
  if (p.pk || p.required) tags.push({ text: '必填', tone: 'neutral' });
  if (p.searchable) tags.push({ text: '可搜索', tone: 'neutral' });
  if (p.filterable) tags.push({ text: '可筛选', tone: 'neutral' });
  if (p.sortable) tags.push({ text: '可排序', tone: 'neutral' });
  if (p.dim) tags.push({ text: '可分组', tone: 'neutral' });
  if (p.sensitive) tags.push({ text: '敏感', tone: 'warn' });
  return tags;
}

// —— 关联关系 ——
const CARD_LABELS: Record<string, string> = { '1:1': '一对一', '1:N': '一对多', 'N:1': '多对一', 'N:M': '多对多' };
const cardText = (card?: string) => card ? (CARD_LABELS[card.replace(/\s+/g, '').toUpperCase()] ?? card) : '—';
const realLinks = ref<(typeof ALL_LINKS[number] & { toName?: string })[]>([]);
const relationProperties = ref<Record<string, { api: string; name: string }[]>>({});
let linksSeq = 0;
watch(() => JSON.stringify([activeId.value, tab.value, sub.value, listMode.value, staticContextKey()]), async () => {
  const n = ++linksSeq, key = staticContextKey(), id = activeId.value;
  if (!isStaticReal() || !id || listMode.value || tab.value !== 'links') return;
  realLinks.value = []; relationProperties.value = {};
  try {
    const [rows, catalog] = await Promise.all([
      fetchStaticDetail<typeof realLinks.value>(`/object-types/${encodeURIComponent(id)}/links`),
      fetchStaticDetail<{ properties: typeof relationProperties.value }>('/link-types/catalog').catch(() => null),
    ]);
    if (n === linksSeq && key === staticContextKey() && id === activeId.value) { realLinks.value = rows; relationProperties.value = catalog?.properties ?? {}; }
  }
  catch (e) { if (n === linksSeq && key === staticContextKey() && id === activeId.value) message.error(e instanceof Error ? e.message : String(e)); }
}, { immediate: true });

const LINKS = computed(() => (isStaticReal() ? realLinks.value : ALL_LINKS).filter((l) => l.from === current.value.id && l.status === '已发布').map((l) => ({
  name: l.name, target: isStaticReal() ? (l as { toName?: string }).toName || l.to : objName(l.to), card: l.card,
  key: l.card === 'N : M' ? `通过 ${l.via || '中间对象'} 关联` : l.fromProp && l.toProp ? `${current.value.name} · ${relationProperties.value[l.from]?.find(p => p.api === l.fromProp)?.name || l.fromProp} = ${(l as { toName?: string }).toName || objName(l.to)} · ${relationProperties.value[l.to]?.find(p => p.api === l.toProp)?.name || l.toProp}` : '未配置关联属性',
  reverse: l.reverse, isDefault: defaultLabel(l.id) !== '需用户指明',
})));

const LINK_COLS = [
  { title: '关系名称', key: 'name', dataIndex: 'name', width: 170, ellipsis: true },
  { title: '目标对象', key: 'target', dataIndex: 'target', width: 150, ellipsis: true },
  { title: '对应方式', key: 'card', width: 110 },
  { title: '关联条件', dataIndex: 'key', ellipsis: true },
  { title: '反向名称', dataIndex: 'reverse', width: 150, ellipsis: true },
  { title: '问数默认路径', key: 'def', width: 130 },
];
function isMultiLinkTarget(target: string) {
  return LINKS.value.filter((l) => l.target === target).length > 1;
}

// —— 数据源与同步（第 3 级子界面）——
const MAP_COLS = [
  { title: '属性名称', dataIndex: 'prop', width: 200, ellipsis: true },
  { title: '来源字段', key: 'col', width: 200, ellipsis: true },
  { title: '物理类型', dataIndex: 'srcType', width: 150, ellipsis: true },
  { title: '读取转换', dataIndex: 'transform', ellipsis: true },
];
const SRC_TYPE: Record<string, string> = { string: 'VARCHAR2(64)', enum: 'NUMBER(2)', timestamp: 'DATE', decimal: 'NUMBER(14,2)', integer: 'NUMBER(6)', boolean: 'CHAR(1)', json: 'CLOB' };
const OVERRIDE = Object.fromEntries(MAP_ROWS.map((r) => [r.prop, r]));
const srcTable = computed(() => isStaticReal() ? String((isDraft.value ? draftFields(cr.items.value, 'def').table : undefined) ?? realDetail.value.table ?? '--') : LINK_OBJECTS.find((o) => o.id === current.value.id)?.table ?? '--');
const pkProp = computed(() => PROPS.value.find((p) => p.pk));
const MAP_ALL = computed(() => PROPS.value.map((p) => (!isStaticReal() && current.value.id === 'order' && OVERRIDE[p.name]) || { prop: p.name, col: p.source, srcType: SRC_TYPE[p.type] ?? 'VARCHAR2(64)', transform: p.sensitive ? '敏感字段：脱敏显示' : '' }));

// —— 所选详情取数（保持并发与上下文隔离契约）——
const realDetail = ref<Partial<DefinitionValues>>({});
const detailError = ref('');
let detailSeq = 0;
const objectDetailKey = () => JSON.stringify([activeId.value, staticContextKey(), app.ontologyVersion, route.query.view,
  route.query.view === 'draft' || newTarget.value ? workflow.loading.value : false,
  draft.value?.id, cr.loading.value, cr.error.value, newTarget.value]);
watch(objectDetailKey, async () => {
  const my = ++detailSeq, id = activeId.value, key = staticContextKey(); realDetail.value = {}; detailError.value = '';
  if (!isStaticReal() || !activeId.value || newTarget.value || (route.query.view === 'draft' && workflow.loading.value)
    || (draft.value && (cr.loading.value || !cr.head.value || cr.error.value))) return;
  try {
    const result = await definitionDetail('object', id);
    if (my !== detailSeq || id !== activeId.value || key !== staticContextKey()) return;
    realDetail.value = result.fields;
    realProps.value = { ...realProps.value, [id]: result.properties };
    OBJECT_PROPS[id] = result.properties;
    const i = TYPES.findIndex((t) => t.id === id);
    const head = { id, name: result.fields.name, api: result.fields.api, group: result.fields.group, props: result.properties.length, count: i >= 0 ? TYPES[i].count : '—', status: String(result.fields.status ?? '已发布') };
    if (i >= 0) TYPES[i] = head; else TYPES.push(head);
  }
  catch (e) { if (my === detailSeq && id === activeId.value && key === staticContextKey() && !newTarget.value) detailError.value = e instanceof Error ? e.message : String(e); }
}, { immediate: true });

const meta = computed(() => isStaticReal()
  ? { domain: '', desc: '', conflict: '', lifecycle: '', sync: '', qs: [], cards: 0, qa30: 0, unused: 0, ...realDetail.value, ...(isDraft.value ? draftFields(cr.items.value, 'def') : {}) } as ReturnType<typeof objectMeta>
  : objectMeta(current.value.id, current.value.name, current.value.group));
const qo = computed(() => {
  if (!isStaticReal()) return qObjType(current.value.id);
  const fields = { ...realDetail.value, ...(isDraft.value ? draftFields(cr.items.value, 'def') : {}) };
  return { owner: String(fields.owner ?? '—'), source: String(fields.sourceName ?? fields.source ?? '—'), cutoff: String(fields.cutoff ?? '—') };
});
const sourceDb = computed(() => isStaticReal() ? String(realDetail.value.db ?? '—') : dbOf(qo.value?.source));
const cleanSourceLabel = computed(() => {
  const source = qo.value?.source;
  if (source && source !== '—' && source !== '--') return source;
  const tbl = srcTable.value.trim();
  if (!tbl || tbl === '--' || tbl === '—') return '未绑定';
  if (tbl.startsWith('ont_m_') || tbl.startsWith('public.ont_m_')) return '平台托管存储';
  return '已绑定数据表';
});
const syncAndOwner = computed(() => {
  const parts = [
    meta.value.sync && meta.value.sync !== '未设置' ? meta.value.sync : '',
    qo.value?.owner && qo.value.owner !== '—' ? qo.value.owner : '',
  ].filter(Boolean);
  return parts.length ? parts.join(' · ') : '未配置';
});
const titleProp = computed(() => PROPS.value.find((p) => p.title));
const currentStatus = computed(() => statusOf(current.value));
const showDraftBanner = computed(() => !!(isDraft.value && draft.value && (!isStaticReal() || cr.head.value?.status === '草稿')));
const canAddProp = computed(() => directPropertyEdit.value || (!isStaticReal() && canEdit.value));

const governanceFields = computed(() => [
  ['业务域', meta.value.domain || current.value.group || '未设置'],
  ['负责人', qo.value?.owner || '—'],
  ['冲突策略', meta.value.conflict || '未设置'],
  ['同步方式', meta.value.sync || '未设置'],
  ...(!isStaticReal() ? [['最近修订', `${lastRev.value.by} · ${lastRev.value.time}`]] : []),
]);

const sourceFields = computed(() => [
  ['数据源', !qo.value?.source || ['—', '--'].includes(qo.value.source) ? '未设置' : qo.value.source],
  ['数据库类型', !sourceDb.value || ['—', '--'].includes(sourceDb.value) ? '未设置' : sourceDb.value],
  ['物理源表', srcTable.value === '--' ? '未设置' : srcTable.value],
  ['主键映射', pkProp.value ? `${pkProp.value.source && pkProp.value.source !== '--' ? pkProp.value.source : '—'} → ${pkProp.value.name}` : '—'],
  ['同步方式', meta.value.sync || '未设置'],
  ['增量字段', isStaticReal() ? '—' : fullSync.value ? '—' : 'update_time'],
  ['最近同步', freshFail.value ? `${lastSync.value} · 延迟（${freshFail.value.actual}）` : isStaticReal() ? '暂无记录' : `${lastSync.value} · 成功`],
  ['数据截至', qo.value?.cutoff || '—'],
]);

const lastRev = computed(() => {
  const item = crsOf(current.value.id).find((u) => u.cr.release)?.cr;
  if (item) return { ver: item.release!, by: item.owner, time: item.updatedAt };
  const h = legacyRevs(current.value.id, current.value.name)[0];
  return { ver: h.version, by: h.author, time: h.time };
});
const fullSync = computed(() => meta.value.sync.includes('全量'));
const freshFail = computed(() => isStaticReal() ? undefined : QUALITY_CHECKS.find((c) => c.typeKey === current.value.id && c.kind === '新鲜度' && c.result === '失败'));
const lastSync = computed(() => (fullSync.value ? '2026-10-25 02:00' : '2026-10-25 15:00'));

const mpage = ref(1);
const mappingViewport = ref<HTMLElement | null>(null);
const { size: MPAGE } = useAdaptivePageSize({ container: mappingViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 100, onSizeChange: () => { mpage.value = 1; } });
const linkViewport = ref<HTMLElement | null>(null);
const linkPage = ref(1);
const { size: linkSize } = useAdaptivePageSize({ container: linkViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 100, onSizeChange: () => { linkPage.value = 1; } });
watch(() => current.value.id, () => { linkPage.value = 1; });

const mappingPage = useStaticPage<(typeof MAP_ALL.value)[number]>(() => activeId.value ? `/object-types/${encodeURIComponent(activeId.value)}/mappings` : '', () => isDraft.value && draft.value ? { crId: draft.value.id } : {}, mpage, MPAGE, () => !!activeId.value && sub.value === 'source');
const mrows = computed(() => isStaticReal() ? mappingPage.items.value : MAP_ALL.value.slice((mpage.value - 1) * MPAGE.value, mpage.value * MPAGE.value));

const dataBindingApi = apiClient('data');
const readBindingOpen = ref(false);
const readBindingKind = ref<'external' | 'governed' | 'composition'>('external');
const readBindingChecking = ref(false);
const isExternalMirrorObject = ref(false);
const canComposeMirror = ref(false);
const syncingMirror = ref(false);

watch(() => [sub.value, activeId.value, srcTable.value, sourceDb.value, staticContextKey()] as const, async ([s, id, tbl, db, scope], _, onCleanup) => {
  let current = true;
  onCleanup(() => { current = false; });
  isExternalMirrorObject.value = false;
  canComposeMirror.value = false;
  if (!isStaticReal() || s !== 'source' || !id || !tbl || tbl === '--' || isManagedTable.value || db === 'Elasticsearch') return;
  try {
    const status = await getObjectMirror(id);
    if (!current || scope !== staticContextKey()) return;
    isExternalMirrorObject.value = !!status.sourceFingerprint;
    canComposeMirror.value = isExternalMirrorObject.value && !status.migrationRequired && !status.stale
      && (status.complete || status.currentStored > 0);
  } catch {
    // The source drawer can still open the normal binding form.
  }
}, { immediate: true });

async function openReadBinding() {
  if (!isStaticReal() || readonly.value || !activeId.value || readBindingChecking.value) return;
  if (isManagedTable.value) {
    readBindingKind.value = 'governed';
    readBindingOpen.value = true;
    return;
  }
  if (isExternalMirrorObject.value || sourceDb.value === 'Elasticsearch') {
    readBindingKind.value = 'external';
    readBindingOpen.value = true;
    return;
  }
  const id = activeId.value;
  readBindingChecking.value = true;
  try {
    await dataBindingApi.get(`/external-read-bindings/${encodeURIComponent(id)}`);
    if (activeId.value !== id) return;
    readBindingKind.value = 'external';
    readBindingOpen.value = true;
  } catch (error) {
    if (activeId.value !== id) return;
    readBindingKind.value = isApiError(error) && error.status >= 500 ? 'external' : 'governed';
    readBindingOpen.value = true;
  } finally {
    readBindingChecking.value = false;
  }
}

function openMirrorComposition() {
  readBindingKind.value = 'composition';
  readBindingOpen.value = true;
}

async function triggerMirrorSync() {
  if (!isStaticReal() || readonly.value || !activeId.value || syncingMirror.value || app.workspace?.workersPaused === true) return;
  const id = activeId.value;
  syncingMirror.value = true;
  try {
    await startObjectMirror(id, { maxRows: 5000, restart: true });
    message.success('已启动对象数据同步');
    void mappingPage.reload();
  } catch (e) {
    message.error(e instanceof Error ? e.message : String(e));
  } finally {
    syncingMirror.value = false;
  }
}
const pagedLinks = computed(() => LINKS.value.slice((linkPage.value - 1) * linkSize.value, linkPage.value * linkSize.value));

const detailTabs = computed(() => [
  { key: 'properties', label: '属性', count: PROPS.value.length || undefined },
  ...(qaReal() && publishedCurrent.value.status === '已发布' ? [{ key: 'data', label: '对象数据' }] : []),
  { key: 'links', label: '关联关系', count: LINKS.value.length || undefined },
  { key: 'actions', label: '可执行动作' },
  { key: 'automation', label: '自动化规则' },
  { key: 'permissions', label: '权限与设置' },
]);

const moreMenuItems = computed<ActionMenuItem[]>(() => [
  { key: 'lifecycle', label: '生命周期与状态流转' },
  { key: 'usage', label: '关联指标与视图' },
  ...(isStaticReal() ? [{ key: 'import', label: '从数据源导入对象', disabled: readonly.value, tip: reason.value }] : []),
  ...(isStaticReal() && !newTarget.value ? [{ key: 'delete', label: '删除对象类型', danger: true, disabled: readonly.value || deletingObject.value, tip: reason.value }] : []),
]);

function onMoreSelect(key: string) {
  if (key === 'lifecycle' || key === 'usage') { void openSub(key); return; }
  if (key === 'import') { openImport(); return; }
  if (key === 'delete') { void deleteCurrentObject(); }
}

function catalogRowProps(record: { id: string }) {
  return { tabindex: 0, class: 'ot-row-click', onClick: () => pick(record.id), onKeydown: (e: KeyboardEvent) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(record.id); } } };
}

watch(cr.items, () => { if (isStaticReal()) { void propPage.reload(); void mappingPage.reload(); } });
onBeforeUnmount(() => { ++detailSeq; ++linksSeq; });
useAssistantCurrentDefinition('object', () => activeId.value, () => readonly.value || definitionOpen.value || importOpen.value || addOpen.value || bulkOpen.value || isDraft.value);
</script>

<template>
  <!-- 宽档居中弹窗：新建 / 编辑对象定义 -->
  <DefinitionEditor :assistant-draft="newDefinition ? assistantDraft : undefined" v-model:open="definitionOpen" kind="object"
    :target-id="newDefinition ? undefined : current.id" :cr-id="newDefinition || !isDraft ? undefined : draft?.id"
    :new-target="!!cr.head.value?.targets.find((t) => t.kind === 'object' && t.id === current.id)?.isNew"
    :back-label="newDefinition || !activeId ? '返回对象类型' : '返回对象详情'" @saved="definitionSaved" />

  <!-- 宽档居中弹窗：从数据源导入对象类型 -->
  <ObjectImportDrawer v-model:open="importOpen" @saved="definitionSaved" />

  <!-- 右侧只读详情抽屉：数据源与同步、生命周期、关联指标与视图 -->
  <a-drawer :open="sub === 'source'" :width="'min(880px, 100vw)'" :title="`数据源与同步 · ${current.name || activeId}`" @close="openSub()">
    <template #extra>
      <a-space>
        <a-button v-if="isStaticReal() && canProvisionManaged" size="small" type="primary" :loading="provisioningManaged" @click="initManagedStorage">{{ isManagedTable ? '同步托管表结构' : '初始化托管表' }}</a-button>
        <template v-if="isStaticReal() && (!canProvisionManaged || isManagedTable) && srcTable !== '--'">
          <a-button size="small" :disabled="readonly" :loading="readBindingChecking" @click="openReadBinding">配置读取授权</a-button>
          <a-button v-if="canComposeMirror" size="small" :disabled="readonly" @click="openMirrorComposition">配置补充来源</a-button>
          <a-button v-if="isExternalMirrorObject" size="small" type="primary" :disabled="readonly || app.workspace?.workersPaused === true" :loading="syncingMirror" @click="triggerMirrorSync">立即同步数据</a-button>
        </template>
        <a-tooltip v-if="isStaticReal()" :title="readonly ? reason : '读取源表结构并对比当前映射'">
          <a-button size="small" :disabled="readonly" :loading="metadataLoading" @click="recollectMetadata">重新采集源表结构</a-button>
        </a-tooltip>
        <a-button v-else size="small" @click="message.success(`已提交重新采集 ${current.name} 源表元数据`)">重新采集源表结构</a-button>
      </a-space>
    </template>
    <div class="ot-sub-wrap">
      <a-alert v-if="mappingPage.error.value" type="error" :message="mappingPage.error.value" show-icon />
      <section class="ot-sub-section">
        <h3 class="ot-h3">连接与同步状态</h3>
        <dl class="ot-kv-grid">
          <div v-for="[label, value] in sourceFields" :key="label" class="ot-kv-row">
            <dt>{{ label }}</dt>
            <dd :title="value" :class="{ 'c-error': label === '最近同步' && freshFail }">{{ value }}</dd>
          </div>
        </dl>
      </section>

      <section class="ot-sub-section">
        <div class="ot-sub-head">
          <h3 class="ot-h3">字段映射</h3>
          <span v-if="meta.unused" class="ot-muted">源表另有 {{ meta.unused }} 个字段未映射</span>
        </div>
        <div ref="mappingViewport" class="paged-scroll">
          <a-table :columns="fitColumns(MAP_COLS)" :data-source="mrows" :loading="mappingPage.loading.value" size="middle" row-key="prop" :pagination="false">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'col'"><SourceColumn :name="record.col === '--' ? '' : record.col" /></template>
            </template>
          </a-table>
        </div>
        <AppPagination v-model:page="mpage" v-model:size="MPAGE" :total="isStaticReal() ? mappingPage.total.value : MAP_ALL.length" unit="条" :empty="false" />
      </section>
    </div>
  </a-drawer>

  <a-drawer :open="sub === 'lifecycle'" :width="'min(880px, 100vw)'" :title="`生命周期 · ${current.name || activeId}`" @close="openSub()">
    <ObjBehaviorLifecycle :key="`lc:${current.id}`" :object-id="current.id" :readonly="isStaticReal() ? readonly : !canEdit" />
  </a-drawer>

  <a-drawer :open="sub === 'usage'" :width="'min(880px, 100vw)'" :title="`关联指标与视图 · ${current.name || activeId}`" @close="openSub()">
    <template #extra>
      <a-space>
        <a-button size="small" :type="usageSection === 'metrics' ? 'primary' : 'default'" @click="usageSection = 'metrics'">关联指标</a-button>
        <a-button size="small" :type="usageSection === 'views' ? 'primary' : 'default'" @click="usageSection = 'views'">关联视图</a-button>
      </a-space>
    </template>
    <MetricsTab v-if="usageSection === 'metrics'" :key="`m:${current.id}`" :object-id="current.id" :readonly="!canEdit" />
    <ViewsTab v-else :key="`v:${current.id}`" :object-id="current.id" :readonly="!canEdit" />
  </a-drawer>

  <Teleport v-if="extraMounted" to="#page-extra">
    <a-tooltip :title="readonly ? reason : ''">
      <a-button :disabled="readonly || !isStaticReal()" @click="openImport">从数据源导入</a-button>
    </a-tooltip>
    <a-tooltip :title="readonly ? reason : ''">
      <a-button :disabled="readonly || !isStaticReal()" @click="openDefinition(true)">新建对象类型</a-button>
    </a-tooltip>
  </Teleport>

  <!-- 第 1 级：目录视图（仅在 ?mode=list 或工作空间暂无对象时展示） -->
  <CatalogPage v-if="listMode || !activeId" title="对象类型">
        <template #filters>
          <a-select v-model:value="groupFilter" :options="groupOptions" aria-label="按业务分组筛选" class="ot-group-select" />
          <a-input-search v-model:value="kw" placeholder="搜索对象名称..." allow-clear aria-label="搜索对象名称" class="ot-search" />
        </template>
        <template #actions>
          <a-button v-if="activeId" @click="pick(activeId)">返回对象详情</a-button>
          <a-tooltip :title="readonly ? reason : ''">
            <a-button :disabled="readonly || !isStaticReal()" @click="openImport">从数据源导入</a-button>
          </a-tooltip>
          <a-tooltip :title="readonly ? reason : ''">
            <a-button type="primary" :disabled="readonly || !isStaticReal()" @click="openDefinition(true)">新建对象类型</a-button>
          </a-tooltip>
        </template>
        <a-alert v-if="objectPage.error.value" type="error" :message="objectPage.error.value" show-icon class="ot-alert" />
        <a-table :columns="fitColumns(CATALOG_COLS)" :data-source="list" :loading="objectPage.loading.value" :pagination="false" row-key="id" :custom-row="catalogRowProps">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'name'">
              <span class="ot-cat-name">{{ record.name }}</span>
            </template>
            <template v-else-if="column.key === 'owner'">
              <span class="c-2">{{ catalogMeta(record).owner }}</span>
            </template>
            <template v-else-if="column.key === 'time'">
              <span class="num c-2">{{ catalogMeta(record).time }}</span>
            </template>
            <template v-else-if="column.key === 'desc'">
              <span class="ot-desc-cell" :title="catalogMeta(record).desc">{{ catalogMeta(record).desc }}</span>
            </template>
            <template v-else-if="column.key === 'status'">
              <StatusDot :tone="statusOf(record).tone" :text="statusOf(record).text" />
            </template>
          </template>
        </a-table>
        <template #footer>
          <AppPagination v-model:page="lpage" v-model:size="listSize" :total="listTotal" unit="个对象" :empty="false" />
        </template>
      </CatalogPage>

      <!-- 第 2 级：默认直达宽敞双层层次卡片详情页 + 弹出切换 -->
      <DetailPage v-else v-model:tab="tab" :title="current.name || activeId" :tabs="detailTabs" :seed="current.group || activeId">
        <template v-if="showDraftBanner && draft" #banner>
          <DraftBanner :draft="draft" @submit="cr.submit" @discard="discardDraft" />
        </template>

        <template #switcher>
          <EntitySwitcher
            :current-name="current.name || activeId"
            :active-id="activeId"
            :current-group="current.group"
            :items="switcherItems"
            :loading="objectPage.loading.value"
            :total="listTotal"
            :page="lpage"
            :size="listSize"
            :kw="kw"
            :group-filter="groupFilter"
            :group-options="groupOptions"
            search-placeholder="搜索对象名称..."
            empty-text="没有匹配的对象类型"
            aria-label="切换对象类型"
            unit="个"
            list-label="查看目录"
            @pick="pick"
            @update:kw="kw = $event"
            @update:group-filter="groupFilter = $event"
            @update:page="lpage = $event"
            @update:size="listSize = $event"
            @back-to-list="openList"
          >
            <template #footer>
              <a-button size="small" :disabled="readonly || !isStaticReal()" @click="openImport">导入</a-button>
              <a-button type="primary" size="small" :disabled="readonly || !isStaticReal()" @click="openDefinition(true)">新建对象</a-button>
            </template>
          </EntitySwitcher>
        </template>

        <template #status>
          <StatusDot :tone="currentStatus.tone" :text="currentStatus.text" />
        </template>

        <template #actions>
          <a-button @click="openSub('source')">数据源与同步</a-button>
          <a-tooltip v-if="isStaticReal()" :title="readonly ? reason : ''">
            <a-button type="primary" :disabled="readonly" @click="openDefinition()">编辑对象</a-button>
          </a-tooltip>
          <ActionMenu :items="moreMenuItems" @select="onMoreSelect" />
        </template>

        <template v-if="meta.desc" #description>
          <span class="ot-desc-inline" :title="meta.desc">{{ meta.desc }}</span>
        </template>

        <template #meta>
          <div class="ot-inline-meta">
            <template v-if="current.group">
              <span class="ot-meta-item">分组：<strong>{{ current.group }}</strong></span>
              <span class="ot-meta-sep" aria-hidden="true">·</span>
            </template>
            <span class="ot-meta-item">主键：<strong :title="pkProp?.name">{{ pkProp?.name || '未设置' }}</strong></span>
            <span class="ot-meta-sep" aria-hidden="true">·</span>
            <span class="ot-meta-item">标题字段：<strong :title="titleProp?.name">{{ titleProp?.name || '未设置' }}</strong></span>
            <span class="ot-meta-sep" aria-hidden="true">·</span>
            <span class="ot-meta-item">数据来源：<strong :title="cleanSourceLabel">{{ cleanSourceLabel }}</strong></span>
            <span class="ot-meta-sep" aria-hidden="true">·</span>
            <span class="ot-meta-item">同步与负责人：<strong :title="syncAndOwner">{{ syncAndOwner }}</strong></span>
          </div>
        </template>

        <template #toolbar>
          <template v-if="tab === 'properties'">
            <a-input-search v-model:value="pkw" placeholder="筛选属性名称或说明..." allow-clear aria-label="筛选属性" class="ot-sub-search" />
            <a-button v-if="bulkOn && bulkKeys.length" @click="openBulk">批量编辑（{{ bulkKeys.length }}）</a-button>
            <a-tooltip :title="canAddProp ? '' : editTip">
              <a-button :disabled="!canAddProp" @click="openAdd">新增属性</a-button>
            </a-tooltip>
          </template>
          <a-tooltip v-else-if="tab === 'links'" :title="readonly ? reason : ''">
            <a-button :disabled="readonly" @click="addLink">新增关系</a-button>
          </a-tooltip>
        </template>

        <a-alert v-if="detailError" type="error" :message="detailError" show-icon class="ot-alert" />
        <a-alert v-if="objectPage.error.value" type="error" :message="objectPage.error.value" show-icon class="ot-alert" />
        <a-alert v-if="tab === 'properties' && propPage.error.value" type="error" :message="propPage.error.value" show-icon class="ot-alert" />

        <div v-if="tab === 'properties'" ref="propertyViewport" class="paged-scroll">
          <a-table :columns="fitColumns(PROP_COLS)" :data-source="prows" :loading="propPage.loading.value" :pagination="false" row-key="api" :row-selection="propSelection">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'name'">
                <span class="ot-name-cell">
                  <span class="ot-name-text" :title="record.name">{{ record.name }}</span>
                  <span v-if="record.pk" class="ot-badge pk" title="对象唯一主键">
                    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                      <circle cx="5.5" cy="8.5" r="2.8" />
                      <path d="M8.3 8.5H14M12 8.5v2" />
                    </svg>
                    主键
                  </span>
                  <span v-else-if="record.title" class="ot-badge title" title="对象展示标题">标题</span>
                </span>
              </template>
              <template v-else-if="column.key === 'type'">
                <TypeBadge :type="record.type" :extra="record.enumName" />
              </template>
              <template v-else-if="column.key === 'group'">
                <span class="ot-group-text">{{ record.group || '基础' }}</span>
              </template>
              <template v-else-if="column.key === 'caps'">
                <div v-if="capabilityTags(record).length" class="ot-caps">
                  <span v-for="tag in capabilityTags(record)" :key="tag.text" class="ot-cap-chip" :class="tag.tone">{{ tag.text }}</span>
                </div>
                <span v-else class="ot-muted">—</span>
              </template>
              <template v-else-if="column.key === 'desc'">
                <span class="ot-desc-cell" :title="record.desc">{{ record.desc || '—' }}</span>
              </template>
              <template v-else-if="column.key === 'op'">
                <button type="button" class="ui-text-btn t-12" @click="openEditProp(record)">编辑</button>
              </template>
            </template>
          </a-table>
        </div>

        <div v-else-if="tab === 'links'" ref="linkViewport" class="paged-scroll">
          <a-table :columns="fitColumns(LINK_COLS)" :data-source="pagedLinks" :pagination="false" row-key="name">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'name'"><span class="ot-name-text" :title="record.name">{{ record.name }}</span></template>
              <template v-else-if="column.key === 'target'"><span class="c-1">{{ record.target }}</span></template>
              <template v-else-if="column.key === 'card'"><span class="c-2">{{ cardText(record.card) }}</span></template>
              <template v-else-if="column.key === 'def'">
                <span v-if="isMultiLinkTarget(record.target)" :class="record.isDefault ? 'c-1' : 'c-3'">{{ record.isDefault ? '默认路径' : '需用户指明' }}</span>
                <span v-else class="ot-muted">—</span>
              </template>
            </template>
          </a-table>
        </div>

        <div v-else-if="tab === 'actions'" class="ot-full-pane">
          <ObjBehaviorActions :key="`act:${current.id}`" :object-id="current.id" :readonly="!canEdit" />
        </div>

        <div v-else-if="tab === 'automation'" class="ot-full-pane">
          <ObjBehaviorAutomation :key="`auto:${current.id}`" :object-id="current.id" :readonly="!canEdit" />
        </div>

        <div v-else-if="tab === 'permissions'" class="ot-full-pane">
          <PermissionsTab :key="`perm:${current.id}`" :object-id="current.id" :readonly="!canEdit"
            :governance-fields="governanceFields" />
        </div>

        <div v-else-if="tab === 'data' && qaReal() && publishedCurrent.status === '已发布'" class="ot-full-pane">
          <ObjectSearch :key="activeId" :object-type="activeId" />
        </div>

        <template v-if="tab === 'properties' || tab === 'links'" #footer>
          <AppPagination v-if="tab === 'properties'" v-model:page="ppage" v-model:size="PPAGE" :total="propTotal" unit="条" :empty="false" />
          <AppPagination v-else v-model:page="linkPage" v-model:size="linkSize" :total="LINKS.length" unit="条" :empty="false" />
        </template>
      </DetailPage>

  <StartChangeModal v-model:open="changeOpen" :target-name="changeTarget" @ok="start" />

  <!-- 标准档居中弹窗 -->
  <a-modal v-model:open="metadataOpen" centered title="源表结构差异" :footer="null" :width="'min(640px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }">
    <template v-if="metadataDiff">
      <p class="t-14 ot-desc-cell" :title="`${metadataDiff.schema}.${metadataDiff.table}`">{{ metadataDiff.schema }}.{{ metadataDiff.table }}</p>
      <a-table size="small" :pagination="{ pageSize: 10, hideOnSinglePage: true }" row-key="name"
        :columns="[{ title: '变化', dataIndex: 'change', width: 100 }, { title: '源列', dataIndex: 'name' }, { title: '物理类型', dataIndex: 'type', width: 150 }]"
        :data-source="[...metadataDiff.added.map(c => ({ ...c, change: '新增列' })), ...metadataDiff.deleted.map(name => ({ name, type: '—', change: '删除列' }))]" />
    </template>
  </a-modal>

  <a-modal v-model:open="addOpen" centered :title="`${editingProp ? '编辑属性' : '新增属性'} · ${current.name}`" ok-text="保存" :width="'min(680px, 94vw)'" :body-style="{ maxHeight: '76vh', overflowY: 'auto' }"
    :confirm-loading="addSaving" :closable="!addSaving" :mask-closable="false" :keyboard="!addSaving"
    :cancel-button-props="{ disabled: addSaving }" :ok-button-props="{ disabled: !!addErr }" @ok="saveAdd">
    <a-form layout="vertical" :disabled="addSaving">
      <div class="ot-form-row">
        <a-form-item label="属性名称" required class="ot-form-col"><a-input v-model:value="addForm.name" placeholder="例如：配送方式" /></a-form-item>
        <a-form-item label="数据类型" class="ot-form-col"><a-select v-model:value="addForm.type" :options="PROPERTY_TYPE_OPTIONS" /></a-form-item>
      </div>
      <a-form-item label="业务说明"><a-input v-model:value="addForm.desc" placeholder="简要说明属性含义" /></a-form-item>
      <a-checkbox v-model:checked="addForm.required" class="ot-form-check">必填</a-checkbox>

      <!-- 函数派生属性（derivation） -->
      <Disclosure
        :key="`deriv:${editingProp?.api ?? 'new'}:${addOpen}`"
        class="ot-ext-panel"
        :open="addForm.derivation.enabled && derivPanelOpen"
        @update:open="onDerivPanelToggle"
      >
        <template #title><span class="fw-600">函数派生属性</span></template>
        <template #extra>
          <span @click.stop><a-switch v-model:checked="addForm.derivation.enabled" size="small" /></span>
        </template>
        <div v-if="addForm.derivation.enabled" class="ot-ext-body">
          <a-form-item label="已发布计算函数" required>
            <a-select
              :value="addForm.derivation.functionCode || undefined"
              :options="functionOptions"
              :loading="extCatalogLoading"
              show-search
              option-filter-prop="label"
              placeholder="选择已发布函数"
              @change="onSelectDerivationFunction"
            />
          </a-form-item>
          <div class="ot-form-row">
            <a-form-item label="缓存模式" class="ot-form-col">
              <a-select v-model:value="addForm.derivation.cacheMode" :options="CACHE_MODE_OPTIONS" />
            </a-form-item>
            <a-form-item label="缓存有效期（秒）" class="ot-form-col">
              <a-input-number v-model:value="addForm.derivation.ttlSeconds" :min="0" :max="86400" class="ui-full" />
            </a-form-item>
          </div>
          <a-form-item label="函数输入参数映射">
            <div class="ot-map-list">
              <div v-for="(row, idx) in addForm.derivation.mappings" :key="`${row.param}-${idx}`" class="ot-map-row">
                <a-input v-model:value="row.param" placeholder="函数入参名" class="ot-map-param" />
                <span class="ot-muted">←</span>
                <a-select
                  v-model:value="row.propApi"
                  :options="propChoiceOptions"
                  show-search
                  option-filter-prop="label"
                  placeholder="绑定对象属性"
                  class="ot-map-prop"
                />
                <a-button size="small" type="text" danger @click="removeDerivationMappingRow(idx)">移除</a-button>
              </div>
              <div class="ot-map-row">
                <a-input v-model:value="addForm.derivation.draftParam" placeholder="新增入参名" class="ot-map-param" />
                <span class="ot-muted">←</span>
                <a-select
                  v-model:value="addForm.derivation.draftPropApi"
                  :options="propChoiceOptions"
                  show-search
                  allow-clear
                  option-filter-prop="label"
                  placeholder="选择对象属性"
                  class="ot-map-prop"
                />
                <a-button size="small" :disabled="!addForm.derivation.draftParam.trim() || !addForm.derivation.draftPropApi" @click="addDerivationMappingRow">添加</a-button>
              </div>
            </div>
          </a-form-item>
        </div>
      </Disclosure>

      <!-- 时序属性（timeseriesSpec） -->
      <Disclosure
        :key="`ts:${editingProp?.api ?? 'new'}:${addOpen}`"
        class="ot-ext-panel"
        :open="addForm.timeseriesSpec.enabled && tsPanelOpen"
        @update:open="onTsPanelToggle"
      >
        <template #title><span class="fw-600">时序测点属性</span></template>
        <template #extra>
          <span @click.stop><a-switch v-model:checked="addForm.timeseriesSpec.enabled" size="small" /></span>
        </template>
        <div v-if="addForm.timeseriesSpec.enabled" class="ot-ext-body">
          <div class="ot-form-row">
            <a-form-item label="IoTDB 数据源" required class="ot-form-col">
              <a-select
                v-if="iotdbDatasources.length"
                v-model:value="addForm.timeseriesSpec.datasourceId"
                :options="iotdbDatasources"
                :loading="extCatalogLoading"
                show-search
                option-filter-prop="label"
                placeholder="选择 Apache IoTDB 数据源"
              />
              <a-input v-else v-model:value="addForm.timeseriesSpec.datasourceId" placeholder="输入 IoTDB 数据源编码" />
            </a-form-item>
            <a-form-item label="默认聚合方式" class="ot-form-col">
              <a-select v-model:value="addForm.timeseriesSpec.defaultAgg" :options="TIMESERIES_AGG_OPTIONS" />
            </a-form-item>
          </div>
          <a-form-item label="设备路径模板 / 表名" required>
            <a-input v-model:value="addForm.timeseriesSpec.devicePathTemplate" placeholder="例如：root.plant.{device_id} 或 telemetry_table" />
          </a-form-item>
          <div class="ot-form-row">
            <a-form-item label="测点名 (measurement)" required class="ot-form-col">
              <a-input v-model:value="addForm.timeseriesSpec.measurement" placeholder="例如：temperature" />
            </a-form-item>
            <a-form-item label="计量单位" class="ot-form-col">
              <a-input v-model:value="addForm.timeseriesSpec.unit" placeholder="例如：℃、kW、MPa" />
            </a-form-item>
          </div>
        </div>
      </Disclosure>
    </a-form>
    <a-alert v-if="addErr" type="error" :message="addErr" show-icon class="ot-add-err" />
  </a-modal>

  <a-modal v-model:open="bulkOpen" centered :title="`批量编辑属性 · ${current.name}（${bulkKeys.length} 个）`" ok-text="保存到草稿" :width="'min(640px, 94vw)'"
    :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" :confirm-loading="bulkSaving" :closable="!bulkSaving" :mask-closable="false"
    :keyboard="!bulkSaving" :cancel-button-props="{ disabled: bulkSaving }" :ok-button-props="{ disabled: !bulkDirty }" @ok="saveBulk">
    <a-form layout="vertical" :disabled="bulkSaving">
      <a-form-item label="展示层级"><a-select v-model:value="bulkForm.visibility" :options="[{ value: '', label: '不修改' }, { value: 'prominent', label: '突出' }, { value: 'normal', label: '普通' }, { value: 'hidden', label: '隐藏' }]" /></a-form-item>
      <a-form-item v-for="[k, label] in BULK_FLAGS" :key="k" :label="label"><a-radio-group v-model:value="bulkForm[k]" :options="[{ value: '', label: '不修改' }, { value: 'yes', label: '是' }, { value: 'no', label: '否' }]" /></a-form-item>
    </a-form>
  </a-modal>

  <ExternalReadBindingModal v-if="activeId && readBindingKind === 'external'" v-model:open="readBindingOpen" :object-id="activeId" :datasource-type="sourceDb" @saved="mappingPage.reload()" />
  <GovernedBindingModal v-else-if="activeId" v-model:open="readBindingOpen" :object-id="activeId"
    :external="readBindingKind === 'composition'" @saved="mappingPage.reload()" />
</template>

<style scoped>
.ot-muted { color: var(--text-3); }
.ot-alert { margin: 12px 24px 0; }
.ot-group-select { width: 148px; }
.ot-search { width: 220px; }
.ot-sub-search { width: 230px; }
.ot-cat-name { font-weight: 500; color: var(--text-1); }
:deep(.ot-row-click) { cursor: pointer; }
.ot-group-chip {
  display: inline-flex;
  align-items: center;
  height: 22px;
  padding: 0 9px;
  border-radius: 999px;
  background: var(--soft-chip-bg);
  color: var(--text-2);
  font-size: 12px;
  font-weight: 500;
}
.ot-desc-inline { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ot-inline-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 10px; }
.ot-meta-item { display: inline-flex; align-items: baseline; gap: 2px; font-size: 12px; color: var(--text-3); max-width: 320px; }
.ot-meta-item strong { font-weight: 500; color: var(--text-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ot-meta-sep { color: var(--divider-subtle); opacity: 0.9; }
.ot-full-pane { flex: 1; min-height: 0; min-width: 0; display: flex; flex-direction: column; overflow: hidden; }

.ot-name-cell { display: inline-flex; align-items: center; gap: 8px; min-width: 0; max-width: 100%; }
.ot-name-text { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 500; color: var(--text-1); }
.ot-badge { flex: none; display: inline-flex; align-items: center; gap: 3px; height: 20px; padding: 0 6px; border-radius: 5px; font-size: 12px; font-weight: 500; line-height: 1; }
.ot-badge svg { width: 12px; height: 12px; }
.ot-badge.pk { background: var(--brand-chip-bg); color: var(--brand-chip-text); }
.ot-badge.title { background: var(--soft-chip-bg); color: var(--text-2); }
.ot-group-text { font-size: 13px; color: var(--text-2); }
.ot-caps { display: flex; align-items: center; flex-wrap: nowrap; gap: 4px; overflow: hidden; }
.ot-cap-chip,
.ot-card-chip {
  flex: none;
  display: inline-flex;
  align-items: center;
  height: 21px;
  padding: 0 7px;
  border-radius: 5px;
  background: var(--soft-chip-bg);
  color: var(--text-2);
  font-size: 12px;
  line-height: 1;
}
.ot-cap-chip.warn { background: var(--warning-chip-bg); color: var(--warning); }
.ot-cap-chip.brand { background: var(--brand-chip-bg); color: var(--brand-chip-text); }
.ot-cap-chip.info { background: var(--info-bg, var(--brand-bg)); color: var(--info, var(--brand-text)); }
.ot-form-row { display: flex; gap: 12px; }
.ot-form-col { flex: 1; min-width: 0; }
.ot-form-check { margin-bottom: 12px; }
.ot-add-err { margin-top: 12px; }
.ot-ext-panel { margin-top: 10px; padding: 0 12px; border: var(--border); border-radius: var(--radius); background: var(--surface-subtle); }
.ot-ext-body { padding: 8px 0 4px; }
.ot-map-list { display: flex; flex-direction: column; gap: 8px; }
.ot-map-row { display: flex; align-items: center; gap: 8px; }
.ot-map-param { width: 160px; flex: none; }
.ot-map-prop { flex: 1; min-width: 0; }
.ot-target-chip { display: inline-flex; align-items: center; padding: 2px 8px; border-radius: 6px; background: var(--soft-chip-bg); color: var(--text-1); font-size: 13px; font-weight: 500; }
.ot-desc-cell { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text-2); font-size: 13px; }

.ot-sub-wrap { padding: 18px 24px 36px; display: flex; flex-direction: column; gap: 16px; }
.ot-sub-section { padding: 12px 0 20px; border-bottom: 1px solid var(--divider-subtle); display: flex; flex-direction: column; gap: 12px; }
.ot-sub-section:last-child { border-bottom: 0; }
.ot-sub-head { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; }
.ot-h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); }
.ot-kv-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 36px; margin: 0; }
.ot-kv-row { display: grid; grid-template-columns: 96px minmax(0, 1fr); align-items: baseline; column-gap: 12px; padding: 9px 0; border-bottom: 1px solid var(--divider-subtle); }
.ot-kv-row dt { margin: 0; color: var(--text-3); font-size: 13px; }
.ot-kv-row dd { margin: 0; min-width: 0; color: var(--text-1); font-size: 13px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ot-code-cell { display: inline-flex; align-items: center; gap: 10px; }
.ot-code-item { margin-bottom: 0 !important; }
@media (max-width: 980px) {
  .ot-kv-grid { grid-template-columns: minmax(0, 1fr); }
}
</style>
