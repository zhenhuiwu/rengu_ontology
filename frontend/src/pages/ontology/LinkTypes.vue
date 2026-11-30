<script setup lang="ts">
import { createDefinitionCode } from '@/utils/definitionCode';

/**
 * 关系类型：支持标准外键/映射及 Wave 4 动态 ES 索引指针 / 动态 IoTDB 路径指针联查。
 * URL：?link= 选中关系，?tab= 页签，?mode=graph 关系图，?q= / ?src= / ?st= 列表筛选，?view=draft 草稿视图。
 */
import InfoTip from '@/components/InfoTip.vue';
import { useDefinitionDelete } from '@/composables/useDefinitionDelete';
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import { DeleteOutlined, PlayCircleOutlined, SafetyCertificateOutlined } from '@ant-design/icons-vue';
import ActionMenu, { type ActionMenuItem } from '@/components/ActionMenu.vue';
import StatusDot from '@/components/StatusDot.vue';
import TypeBadge from '@/components/TypeBadge.vue';
import CatalogPage from '@/components/layout/CatalogPage.vue';
import DetailPage, { type DetailTab } from '@/components/layout/DetailPage.vue';
import EntitySwitcher, { type EntitySwitcherItem } from '@/components/layout/EntitySwitcher.vue';
import FormModal from '@/components/layout/FormModal.vue';
import ObjRef from '@/components/ObjRef.vue';
import AppPagination from '@/components/AppPagination.vue';
import { DEFAULT_PAGE_SIZE, useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { typeLabel } from '@/utils/typeLabels';
import { fitColumns } from '@/tableColumns';
import { useDrawer } from '@/composables/useDrawer';
import { useReadonly } from '@/composables/useReadonly';
import { useAssistantDraft, useAssistantCurrentDefinition } from '@/composables/useAssistantDraft';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { useAppStore } from '@/stores/app';
import { CHANGE_REQUESTS, CURRENT_USER } from '@/mock/changes';
import {
  LINKS, LINK_OBJECTS, CARD_API, PATH_GROUPS, objById as mockObjById, objName as mockObjName,
  type LinkType, type Cardinality, type QaPath,
} from '@/mock/links';
import { DATASOURCES } from '@/mock/datasources';
import StaticGate from './parts/StaticGate.vue';
import DraftBanner from './parts/DraftBanner.vue';
import StartChangeModal from './parts/StartChangeModal.vue';
import { useDraftView } from './parts/useDraftView';
import { useStaticCr, useRealCrRecords, draftFields } from './parts/useStaticCr';
import { useStaticPage } from './parts/useStaticPage';
import {
  isStaticReal, startAllocatedTarget, staticContextKey, fetchStaticDetail,
  fetchCurrentAfterWrite, applyModelChange, recommendLinkFields,
} from '@/api/static';
import { isDataReal, queryDatasources } from '@/api/datasources';
import { isApiError } from '@/api/http';
import {
  validateDynamicPointers,
  resolveDynamicPointers,
  type DynamicPointerKind,
  type DynamicPointerSpec,
  type PointerExtraFilterBinding,
  type PointerValidateSample,
  type PointerResolveResult,
} from '@/api/connectors';

type LinkMode = 'standard' | 'dynamic_es_index' | 'dynamic_iotdb_path';
interface ExtendedLinkType extends LinkType {
  linkMode?: LinkMode | 'value_join';
  pointerSpec?: DynamicPointerSpec | null;
}

const LINK_MODE_OPTIONS: { value: LinkMode; label: string }[] = [
  { value: 'standard', label: '标准外键 / 映射 (standard)' },
  { value: 'dynamic_es_index', label: '动态 ES 索引指针 (dynamic_es_index)' },
  { value: 'dynamic_iotdb_path', label: '动态 IoTDB 路径指针 (dynamic_iotdb_path)' },
];
const ES_POINTER_KINDS: { value: DynamicPointerKind; label: string }[] = [
  { value: 'es_index', label: 'es_index · 精确索引名' },
  { value: 'es_index_pattern', label: 'es_index_pattern · 索引前缀通配' },
];
const IOTDB_POINTER_KINDS: { value: DynamicPointerKind; label: string }[] = [
  { value: 'iotdb_device', label: 'iotdb_device · 树模型设备路径' },
  { value: 'iotdb_series', label: 'iotdb_series · 树模型测点路径' },
  { value: 'iotdb_table', label: 'iotdb_table · 2.0 表名' },
];
const TIME_WINDOW_OPTIONS = [
  { value: '1h', label: '最近 1 小时 (1h)' },
  { value: '6h', label: '最近 6 小时 (6h)' },
  { value: '24h', label: '最近 24 小时 (24h)' },
  { value: '7d', label: '最近 7 天 (7d)' },
  { value: '30d', label: '最近 30 天 (30d)' },
];

const workflow = useRealCrRecords();
const route = useRoute();
const router = useRouter();
const app = useAppStore();
const { open: openDrawer } = useDrawer();
const { readonly, reason } = useReadonly();

const baseline = shallowRef<ExtendedLinkType[]>(isStaticReal() ? [] : LINKS.map((l) => ({ ...l })));
const links = reactive<ExtendedLinkType[]>(baseline.value.map((l) => ({ ...l })));
const firstId = ref('');
const extraMounted = ref(false);
onMounted(() => {
  extraMounted.value = typeof document !== 'undefined' && !!document.getElementById('page-extra');
});
const listMode = computed(() => route.query.mode === 'list');
const selectedId = computed(() => typeof route.query.link === 'string' ? route.query.link : '');
const activeId = computed(() =>
  selectedId.value || (route.query.mode !== 'graph' && !listMode.value ? (firstId.value || (!isStaticReal() ? links[0]?.id : '') || '') : ''),
);
interface LinkProperty { api: string; name: string; type: string }
const catalog = shallowRef<{ objects: typeof LINK_OBJECTS; properties: Record<string, LinkProperty[]>; links: LinkType[]; paths: typeof PATH_GROUPS }>({ objects: [], properties: {}, links: [], paths: [] });
const catalogLoading = ref(false);
const objectRows = computed(() => isStaticReal() ? catalog.value.objects : LINK_OBJECTS);
const pathRows = computed(() => isStaticReal() ? catalog.value.paths : PATH_GROUPS);
const objName = (id: string) => isStaticReal() ? objectRows.value.find((o) => o.id === id)?.name ?? id : mockObjName(id);
const objById = (id: string) => isStaticReal() ? objectRows.value.find((o) => o.id === id) : mockObjById(id);

function effectiveLinkMode(l?: ExtendedLinkType | null): LinkMode {
  if (!l?.linkMode) return 'standard';
  if (l.linkMode === 'dynamic_es_index' || l.linkMode === 'dynamic_iotdb_path') return l.linkMode;
  return 'standard';
}
function effectivePointerSpec(l?: ExtendedLinkType | null): DynamicPointerSpec | null {
  if (!l || effectiveLinkMode(l) === 'standard') return null;
  return l.pointerSpec ?? null;
}
function linkModeLabel(mode: LinkMode): string {
  if (mode === 'dynamic_es_index') return '动态 ES 索引指针';
  if (mode === 'dynamic_iotdb_path') return '动态 IoTDB 路径指针';
  return '标准外键 / 映射';
}

// 目标数据源列表（用于动态指针选择）
interface DsBrief { id: string; name: string; type: string; host: string; database: string }
const datasourcesList = ref<DsBrief[]>([]);
const datasourcesLoading = ref(false);
async function loadDatasourcesList() {
  if (!isDataReal()) {
    datasourcesList.value = DATASOURCES.map((d) => ({ id: d.id, name: d.name, type: d.type, host: d.host, database: d.database }));
    return;
  }
  datasourcesLoading.value = true;
  try {
    const res = await queryDatasources({ page: 1, size: 100 });
    datasourcesList.value = res.items.map((d) => ({ id: d.id, name: d.name, type: d.type, host: d.host, database: d.database }));
  } catch {
    datasourcesList.value = [];
  } finally {
    datasourcesLoading.value = false;
  }
}
watch(staticContextKey, () => void loadDatasourcesList(), { immediate: true });

const filteredDsOptions = computed(() => {
  const wantType = form.linkMode === 'dynamic_es_index' ? 'Elasticsearch' : form.linkMode === 'dynamic_iotdb_path' ? 'Apache IoTDB' : '';
  const sorted = [...datasourcesList.value].sort((a, b) => {
    const am = a.type === wantType ? 0 : 1;
    const bm = b.type === wantType ? 0 : 1;
    return am - bm;
  });
  return sorted.map((d) => ({
    value: d.id,
    label: `${d.name} (${d.id}) · ${d.type}`,
  }));
});

/** 查看历史版本时只列出该版本已发布的关系 */
const visible = computed(() => {
  const ver = app.viewVersion;
  if (!readonly.value || !ver) return links;
  return links.filter((l) => l.status === '已发布' && !!l.since && l.since <= ver);
});
const visibleIds = computed(() => new Set((isStaticReal() ? catalog.value.links : visible.value).map((l) => l.id)));

// —— 列表筛选（写进 URL）——
const q = (k: string) => (route.query[k] as string) || '';
const setQ = (patch: Record<string, string | undefined>, push = false) =>
  (push && router.push ? router.push({ query: { ...route.query, ...patch } }) : router.replace({ query: { ...route.query, ...patch } }));
const kw = computed({ get: () => q('q'), set: (v) => setQ({ q: v || undefined }) });
const src = computed({ get: () => q('src'), set: (v) => setQ({ src: v || undefined }) });
const st = computed({ get: () => q('st'), set: (v) => setQ({ st: v || undefined }) });
const SRC_OPTIONS = computed(() => [
  { value: '', label: '全部源对象' },
  ...objectRows.value.filter((o) => (isStaticReal() ? catalog.value.links : visible.value).some((l) => l.from === o.id)).map((o) => ({ value: o.id, label: o.name })),
]);
const ST_OPTIONS = [{ value: '', label: '全部状态' }, { value: '已发布', label: '已发布' }, { value: '草稿', label: '草稿' }, { value: '已驳回', label: '已驳回' }];
const filtered = computed(() => visible.value.filter((l) =>
  (!src.value || l.from === src.value) && (!st.value || l.status === st.value)
  && (!kw.value || l.name.includes(kw.value) || apiOf(l).includes(kw.value) || objName(l.from).includes(kw.value) || objName(l.to).includes(kw.value))));
const LPAGE = DEFAULT_PAGE_SIZE;
const listSize = shallowRef(LPAGE);
const lpage = ref(1);
watch([kw, src, st, listSize], () => { lpage.value = 1; });
const linkPage = useStaticPage<ExtendedLinkType>(() => '/link-types', () => ({ q: kw.value, src: src.value, st: st.value }), lpage, listSize);
watch(linkPage.items, (rows) => { if (isStaticReal() && !firstId.value && rows.length) firstId.value = rows[0].id; });
const list = computed(() => isStaticReal() ? linkPage.items.value : filtered.value.slice((lpage.value - 1) * listSize.value, lpage.value * listSize.value));
const listTotal = computed(() => isStaticReal() ? linkPage.total.value : filtered.value.length);

const apiOf = (l: LinkType) => l.api ?? l.id;
const cur = computed(() => activeId.value
  ? (isStaticReal() ? links.find((l) => l.id === activeId.value) : visible.value.find((l) => l.id === activeId.value))
  : undefined);
const curLinkMode = computed(() => effectiveLinkMode(cur.value));
const curPointerSpec = computed(() => effectivePointerSpec(cur.value));

const mode = computed({
  get: () => (route.query.mode === 'graph' ? 'graph' : 'list'),
  set: (v) => guard(() => setQ({ mode: v === 'graph' ? 'graph' : undefined })),
});
const tab = computed({
  get: () => ['def', 'checks', 'mapping', 'paths', 'usage'].includes(route.query.tab as string) ? route.query.tab as string : 'def',
  set: (v) => guard(() => { editing.value = false; setQ({ ...(activeId.value ? { link: activeId.value } : {}), mode: undefined, tab: v === 'def' ? undefined : v }); }),
});
const pick = (id: string) => guard(() => {
  editing.value = false;
  void setQ({ link: id, tab: undefined, mode: undefined, view: undefined, drawer: undefined, drawer2: undefined }, true);
});
const toCatalog = () => guard(() => {
  editing.value = false;
  void setQ({ mode: 'list', tab: undefined, view: undefined, drawer: undefined, drawer2: undefined }, true);
});

const switcherItems = computed<EntitySwitcherItem[]>(() => list.value.map((row) => ({
  id: row.id,
  name: row.name,
  group: objName(row.from),
  countText: cardText(row.card),
  statusText: row.status,
  statusTone: statusTone(row.status),
})));
function catalogRowProps(record: { id: string }) {
  return { onClick: () => pick(record.id), class: 'lt-click-row' };
}
function pathRowClassName(record: { current?: boolean }) {
  return record.current ? 'lt-current-path' : '';
}

// —— 草稿（公共 useDraftView，kind = link）——
const targetId = () => isStaticReal() ? activeId.value : cur.value?.id ?? '';
const dv = useDraftView('link', targetId);
const { draft, setView } = dv;
const cr = useStaticCr('link', () => ({ id: targetId(), name: cur.value?.name, isNew: cur.value?.status === '草稿' }), dv, workflow.reload);
const draftOnly = computed(() => cur.value?.status === '草稿');
const isDraft = computed(() => dv.isDraft.value || (!readonly.value && !!draft.value && draftOnly.value));
const canEdit = computed(() => isStaticReal() ? !readonly.value && cur.value?.status === '已发布' && !draft.value : isDraft.value);
const editTip = computed(() => (isDraft.value ? '' : !readonly.value && cur.value?.status === '已驳回' ? '变更单已驳回，请重新发起变更' : dv.editTip.value));
const changeOpen = ref(false);
const changeTarget = ref('');
const creating = ref(false);
const pendingNewCr = ref<string>();
const openChange = (name: string, isNew = false) => { if (readonly.value) return; if (isStaticReal() && isNew) { void openNew(); return; } creating.value = isNew; changeTarget.value = name; changeOpen.value = true; };
async function start(opts: { join?: string; title?: string; desc?: string }) {
  if (readonly.value) return;
  if (!creating.value) { await cr.start(opts); return; }
  let nid: string, id: string | undefined, by: string;
  if (isStaticReal()) {
    const key = staticContextKey();
    try {
      const result = await startAllocatedTarget('link', opts, '未命名关系', pendingNewCr.value);
      if (key !== staticContextKey()) return;
      nid = result.target.id; id = result.crId; by = result.owner;
      dv.start({ join: id, target: nid }); pendingNewCr.value = undefined; await workflow.reload(); if (key !== staticContextKey()) return;
    } catch (e) { if (key !== staticContextKey()) return; pendingNewCr.value = (e as { crId?: string }).crId ?? pendingNewCr.value; message.error(`${e instanceof Error ? e.message : String(e)}${pendingNewCr.value ? `（草稿 ${pendingNewCr.value} 已保留，可重试）` : ''}`); return; }
  } else {
    const n = links.filter((l) => l.id.startsWith('new_link_')).length + 1;
    nid = `new_link_${n}`; id = await cr.start(opts, { id: nid, isNew: true, name: '未命名关系' }); by = CURRENT_USER;
  }
  if (!id) return;
  const from = src.value || cur.value?.from || (isStaticReal() ? '' : 'order');
  const nl: ExtendedLinkType = {
    id: nid, api: '', name: '未命名关系', from, to: '', card: 'N : 1', key: '', fromProp: '', toProp: '', join: '',
    reverse: '', nullable: false, desc: '', status: '草稿', cr: id, owner: by, usage: [], history: [],
    linkMode: 'standard', pointerSpec: null,
  };
  links.unshift(nl);
  router.replace({ query: { ...route.query, link: nl.id, tab: 'def', mode: undefined, view: 'draft', drawer: undefined, drawer2: undefined, src: undefined, st: undefined, q: undefined } })
    .then(async () => { if (isStaticReal()) { await nextTick(); await cr.reload(); } if (canEdit.value) beginEdit(); });
}
const rejectedCR = computed(() => (cur.value?.status === '已驳回' ? (isStaticReal() ? workflow.rows.value : CHANGE_REQUESTS).find((c) => c.id === cur.value?.cr) : undefined));

// —— 定义 + 动态指针表单 ——
interface PointerFormState {
  targetDatasourceCode: string;
  pointerKind: DynamicPointerKind;
  sourcePointerProp: string;
  sourceMultiValue: boolean;
  pointerTemplate: string;
  allowedPattern: string;
  extraFilterBindings: PointerExtraFilterBinding[];
  measurements: string[];
  timeField: string;
  defaultTimeWindow: string;
  maxTargetsPerQuery: number;
  onTargetMissing: 'empty_with_warning' | 'error';
}
interface Form {
  name: string;
  api: string;
  from: string;
  to: string;
  card: Cardinality;
  fromProp: string;
  toProp: string;
  via: string;
  reverse: string;
  nullable: boolean;
  desc: string;
  linkMode: LinkMode;
  pointer: PointerFormState;
}
function blankPointer(mode: LinkMode = 'dynamic_es_index'): PointerFormState {
  if (mode === 'dynamic_iotdb_path') {
    return {
      targetDatasourceCode: '',
      pointerKind: 'iotdb_device',
      sourcePointerProp: '',
      sourceMultiValue: false,
      pointerTemplate: 'root.factory.{value}',
      allowedPattern: 'root.factory.*',
      extraFilterBindings: [],
      measurements: [],
      timeField: 'time',
      defaultTimeWindow: '24h',
      maxTargetsPerQuery: 20,
      onTargetMissing: 'empty_with_warning',
    };
  }
  return {
    targetDatasourceCode: '',
    pointerKind: 'es_index',
    sourcePointerProp: '',
    sourceMultiValue: false,
    pointerTemplate: '{value}',
    allowedPattern: '*',
    extraFilterBindings: [],
    measurements: [],
    timeField: '@timestamp',
    defaultTimeWindow: '24h',
    maxTargetsPerQuery: 20,
    onTargetMissing: 'empty_with_warning',
  };
}
function blankForm(from = ''): Form {
  return {
    name: '', api: '', from, to: '', card: 'N : 1', fromProp: '', toProp: '', via: '', reverse: '', nullable: false, desc: '',
    linkMode: 'standard', pointer: blankPointer('dynamic_es_index'),
  };
}
function specToPointerForm(spec?: DynamicPointerSpec | null, mode: LinkMode = 'dynamic_es_index'): PointerFormState {
  const base = blankPointer(mode);
  if (!spec) return base;
  return {
    targetDatasourceCode: spec.targetDatasourceCode || '',
    pointerKind: spec.pointerKind || base.pointerKind,
    sourcePointerProp: spec.sourcePointerProp || '',
    sourceMultiValue: !!spec.sourceMultiValue,
    pointerTemplate: spec.pointerTemplate || base.pointerTemplate,
    allowedPattern: spec.allowedPattern || base.allowedPattern,
    extraFilterBindings: (spec.extraFilterBindings || []).map((b) => ({ sourceProp: b.sourceProp, targetField: b.targetField })),
    measurements: [...(spec.measurements || [])],
    timeField: spec.timeField || base.timeField,
    defaultTimeWindow: spec.defaultTimeWindow || '24h',
    maxTargetsPerQuery: Number(spec.maxTargetsPerQuery) || 20,
    onTargetMissing: spec.onTargetMissing === 'error' ? 'error' : 'empty_with_warning',
  };
}
function buildPointerSpec(p: PointerFormState): DynamicPointerSpec {
  return {
    targetDatasourceCode: p.targetDatasourceCode.trim(),
    pointerKind: p.pointerKind,
    sourcePointerProp: p.sourcePointerProp.trim(),
    sourceMultiValue: p.sourceMultiValue,
    pointerTemplate: p.pointerTemplate.trim() || '{value}',
    allowedPattern: p.allowedPattern.trim() || '*',
    extraFilterBindings: p.extraFilterBindings.filter((b) => b.sourceProp.trim() && b.targetField.trim()).map((b) => ({
      sourceProp: b.sourceProp.trim(),
      targetField: b.targetField.trim(),
    })),
    measurements: p.measurements.map((m) => m.trim()).filter(Boolean),
    timeField: p.timeField.trim() || undefined,
    defaultTimeWindow: p.defaultTimeWindow || '24h',
    maxTargetsPerQuery: Math.min(50, Math.max(1, Number(p.maxTargetsPerQuery) || 20)),
    onTargetMissing: p.onTargetMissing,
  };
}

const editing = ref(false);
const form = reactive<Form>(blankForm());
const draftExtraSrc = ref('');
const draftExtraTgt = ref('');
const draftMeasurement = ref('');
const snap = ref(''), baseVersion = ref<number>(), newOpen = ref(false);

function addExtraFilterRow() {
  const s = draftExtraSrc.value.trim();
  const t = draftExtraTgt.value.trim();
  if (!s || !t) return;
  form.pointer.extraFilterBindings.push({ sourceProp: s, targetField: t });
  draftExtraSrc.value = '';
  draftExtraTgt.value = '';
}
function addMeasurementChip() {
  const raw = draftMeasurement.value.trim();
  if (!raw) return;
  for (const part of raw.split(/[,，\s]+/).map((x) => x.trim()).filter(Boolean)) {
    if (!form.pointer.measurements.includes(part)) form.pointer.measurements.push(part);
  }
  draftMeasurement.value = '';
}
function commitPointerDraftInputs() {
  addExtraFilterRow();
  addMeasurementChip();
}

watch(() => form.linkMode, (nextMode, oldMode) => {
  if (!oldMode || nextMode === oldMode) return;
  if (nextMode === 'dynamic_es_index') {
    if (!['es_index', 'es_index_pattern'].includes(form.pointer.pointerKind)) {
      form.pointer.pointerKind = 'es_index';
      form.pointer.pointerTemplate = '{value}';
      form.pointer.allowedPattern = '*';
      form.pointer.timeField = '@timestamp';
    }
    if (!form.pointer.sourcePointerProp && form.fromProp) form.pointer.sourcePointerProp = form.fromProp;
  } else if (nextMode === 'dynamic_iotdb_path') {
    if (!['iotdb_device', 'iotdb_series', 'iotdb_table'].includes(form.pointer.pointerKind)) {
      form.pointer.pointerKind = 'iotdb_device';
      form.pointer.pointerTemplate = 'root.factory.{value}';
      form.pointer.allowedPattern = 'root.factory.*';
      form.pointer.timeField = 'time';
    }
    if (!form.pointer.sourcePointerProp && form.fromProp) form.pointer.sourcePointerProp = form.fromProp;
  }
});

async function beginEdit() {
  let l = cur.value;
  if (!l) return;
  if (isStaticReal()) {
    const context = staticContextKey(), id = l.id;
    try {
      const current = await fetchCurrentAfterWrite();
      const fresh = await fetchStaticDetail<ExtendedLinkType>(`/link-types/${encodeURIComponent(id)}`);
      const after = await fetchCurrentAfterWrite();
      if (context !== staticContextKey() || id !== cur.value?.id) return;
      if (current.lockVersion !== after.lockVersion) throw new Error('定义已更新，请重新打开编辑');
      baseVersion.value = current.lockVersion; l = fresh;
      baseline.value = [...baseline.value.filter(item => item.id !== id), fresh];
    } catch (e) { message.error(e instanceof Error ? e.message : String(e)); return; }
  }
  const lMode = effectiveLinkMode(l);
  const pSpec = effectivePointerSpec(l);
  Object.assign(form, {
    name: l.name, api: apiOf(l), from: l.from, to: l.to, card: l.card, fromProp: l.fromProp, toProp: l.toProp,
    via: l.via ?? '', reverse: l.reverse, nullable: l.nullable, desc: l.desc,
    linkMode: lMode,
    pointer: specToPointerForm(pSpec, lMode === 'standard' ? 'dynamic_es_index' : lMode),
  });
  draftExtraSrc.value = '';
  draftExtraTgt.value = '';
  draftMeasurement.value = '';
  snap.value = JSON.stringify(form);
  editing.value = true;
}
async function openNew(expected?: string | MouseEvent, from = '') {
  if (readonly.value || newOpen.value || editing.value || saving.value) return;
  const context = staticContextKey(), page = route.fullPath;
  try {
    const current = await fetchCurrentAfterWrite();
    if (context !== staticContextKey() || page !== route.fullPath || readonly.value || newOpen.value || editing.value || saving.value || (typeof expected === 'string' && expected !== JSON.stringify(form))) return;
    baseVersion.value = current.lockVersion;
    Object.assign(form, blankForm(objectRows.value.some(object => object.id === from) ? from : ''));
    form.api = createDefinitionCode('relation');
    draftExtraSrc.value = '';
    draftExtraTgt.value = '';
    draftMeasurement.value = '';
    newOpen.value = true;
  } catch (e) { message.error(e instanceof Error ? e.message : String(e)); }
}
useAssistantDraft(['relation'], () => readonly.value || newOpen.value || editing.value || saving.value, async (draft) => {
  const context = staticContextKey(), page = route.fullPath;
  await openNew(JSON.stringify(form));
  if (context !== staticContextKey() || page !== route.fullPath || !newOpen.value || editing.value || saving.value) return;
  for (const key of ['name', 'api', 'from', 'to', 'card', 'fromProp', 'toProp', 'via', 'reverse', 'desc'] as const) {
    if (typeof draft[key] === 'string') (form as unknown as Record<string, unknown>)[key] = draft[key];
  }
  if (typeof draft.nullable === 'boolean') form.nullable = draft.nullable;
  message.info('AI 建议已填入表单，请核对后保存');
});

type BaseFieldKey = 'name' | 'api' | 'from' | 'to' | 'card' | 'fromProp' | 'toProp' | 'via' | 'reverse' | 'nullable' | 'desc';
const FIELD_LABEL: Record<BaseFieldKey, string> = {
  name: '名称', api: 'API 名', from: '源对象', to: '目标对象', card: '基数',
  fromProp: '本端属性', toProp: '对端属性', via: '中间表', reverse: '反向名称', nullable: '可为空', desc: '说明',
};

async function saveNew() {
  if (saving.value || baseVersion.value == null) return;
  commitPointerDraftInputs();
  if (form.linkMode !== 'standard') {
    form.fromProp = form.pointer.sourcePointerProp.trim();
    form.toProp = '';
  }
  const error = validateRelation(form, true);
  if (error) { message.error(error); return; }
  const context = staticContextKey();
  saving.value = true;
  try {
    const pointerSpec = form.linkMode === 'standard' ? null : buildPointerSpec(form.pointer);
    const rows: { key: string; op: 'add'; after: unknown }[] = (Object.keys(FIELD_LABEL) as BaseFieldKey[]).map(k => ({ key: k, op: 'add' as const, after: form[k] }));
    rows.push({ key: 'linkMode', op: 'add', after: form.linkMode });
    if (form.linkMode !== 'standard' && pointerSpec) {
      rows.push({ key: 'pointerSpec', op: 'add', after: pointerSpec });
    }
    const result = await applyModelChange({ kind: 'link', name: form.name, isNew: true }, [{ section: 'def', rows }], baseVersion.value);
    if (context !== staticContextKey()) return;
    newOpen.value = false;
    await linkPage.reload();
    await loadCatalog();
    await setQ({ link: result.targetId, tab: 'def', view: undefined });
    message.success('关系已保存并生效');
  } catch (e) { if (context === staticContextKey()) message.error(e instanceof Error ? e.message : String(e)); }
  finally { saving.value = false; }
}

const dirty = computed(() => editing.value && (JSON.stringify(form) !== snap.value || !!draftExtraSrc.value.trim() || !!draftMeasurement.value.trim()));
const guard = useUnsavedGuard(dirty);
const saving = ref(false);
async function save() {
  const l = cur.value;
  if (!l || !canEdit.value || saving.value) return;
  commitPointerDraftInputs();
  if (form.linkMode !== 'standard') {
    form.fromProp = form.pointer.sourcePointerProp.trim();
    form.toProp = '';
  }
  if (formError.value) { message.error(formError.value); return; }
  const key = form.linkMode !== 'standard'
    ? `${form.pointer.sourcePointerProp} -> ${form.pointer.targetDatasourceCode}`
    : form.card === 'N : M' ? `经 ${form.via || '（未选择）'} 中间表` : form.to ? `${form.fromProp} = ${form.to}.${form.toProp}` : '';
  const was = JSON.parse(snap.value) as Form;
  const pointerSpec = form.linkMode === 'standard' ? null : buildPointerSpec(form.pointer);
  const changes: { key: string; before: unknown; after: unknown; type: string; field: string }[] = (Object.keys(FIELD_LABEL) as BaseFieldKey[])
    .filter((k) => l.status === '草稿' || (k !== 'api' && JSON.stringify(form[k]) !== JSON.stringify(was[k])))
    .map((k) => ({ key: k, before: was[k], after: form[k], type: '关系', field: FIELD_LABEL[k] }));
  if (form.linkMode !== was.linkMode) {
    changes.push({ key: 'linkMode', before: was.linkMode, after: form.linkMode, type: '关系', field: '关联模式' });
  }
  if (JSON.stringify(form.pointer) !== JSON.stringify(was.pointer) || form.linkMode !== was.linkMode) {
    changes.push({ key: 'pointerSpec', before: was.linkMode === 'standard' ? null : buildPointerSpec(was.pointer), after: pointerSpec, type: '关系', field: '动态指针配置' });
  }
  const context = staticContextKey();
  saving.value = true;
  let saved = false;
  try {
    if (isStaticReal()) {
      if (baseVersion.value == null) throw new Error('编辑基线尚未加载，请重新打开编辑');
      await applyModelChange({ kind: 'link', id: l.id, name: l.name }, [{ section: 'def', rows: changes.map(c => ({ ...c, op: 'update' as const })) }], baseVersion.value);
      if (context !== staticContextKey()) return;
      const fresh = await fetchStaticDetail<ExtendedLinkType>(`/link-types/${encodeURIComponent(l.id)}`);
      baseline.value = [...baseline.value.filter(item => item.id !== l.id), fresh];
      await linkPage.reload(); await loadCatalog(); saved = true;
    } else {
      saved = await cr.save('def', changes);
    }
  } catch (e) { if (context === staticContextKey()) message.error(e instanceof Error ? e.message : String(e)); }
  finally { saving.value = false; }
  if (!saved || context !== staticContextKey() || l.id !== cur.value?.id) return;
  if (!isStaticReal()) {
    Object.assign(l, {
      name: form.name, from: form.from, to: form.to, card: form.card, fromProp: form.fromProp, toProp: form.toProp,
      via: form.via || undefined, reverse: form.reverse, nullable: form.nullable, desc: form.desc, key,
      linkMode: form.linkMode, pointerSpec,
    });
    if (l.status === '草稿') l.api = form.api;
  }
  editing.value = false;
  message.success(isStaticReal() ? '关系已保存并生效' : `已保存到草稿 ${draft.value?.id ?? ''}`);
}
const cancelEdit = () => guard(() => { editing.value = false; });

const CARDS: Cardinality[] = ['N : 1', '1 : N', '1 : 1', 'N : M'];
const CARD_CN: Record<Cardinality, string> = { 'N : 1': '多对一', '1 : N': '一对多', '1 : 1': '一对一', 'N : M': '多对多' };
const cardText = (card: Cardinality) => CARD_CN[card] ?? CARD_API[card] ?? card;
const CARD_OPTIONS = CARDS.map((k) => ({ value: k, label: cardText(k) }));
const OBJ_OPTIONS = computed(() => objectRows.value.map((o) => ({ value: o.id, label: `${o.name}${o.draft ? ' · 同单草稿' : ''}` })));
const VIA_OPTIONS = computed(() => {
  const options = [...OBJ_OPTIONS.value];
  const previous = cur.value?.via;
  if (previous && !options.some(option => option.value === previous)) options.push({ value: previous, label: `${previous}（原有中间表）` });
  return options;
});
const propertyOptions = (objectId: string) => (catalog.value.properties[objectId] ?? []).map(property => ({ value: property.api, label: `${property.name} · ${typeLabel(property.type)}` }));
const propertyName = (objectId: string, api: string) => catalog.value.properties[objectId]?.find(property => property.api === api)?.name || api;
const bindingText = (link: ExtendedLinkType) => {
  const lm = effectiveLinkMode(link);
  const ps = effectivePointerSpec(link);
  if (lm !== 'standard' && ps) {
    return `[${linkModeLabel(lm)}] ${objName(link.from)}.${propertyName(link.from, ps.sourcePointerProp)} → ${ps.targetDatasourceCode} (${ps.pointerTemplate})`;
  }
  return link.card === 'N : M' ? `通过 ${objName(link.via || '')} 关联` : link.fromProp && link.toProp ? `${objName(link.from)} · ${propertyName(link.from, link.fromProp)} 等于 ${objName(link.to)} · ${propertyName(link.to, link.toProp)}` : '未配置关联属性';
};
const suggestion = ref<{ fromProp: string; toProp: string; reason: string } | null>(null);
const suggesting = ref(false);
let suggestionSeq = 0;
watch(() => [form.from, form.to, form.name, staticContextKey()], () => { suggestion.value = null; suggestionSeq++; });
async function suggestBinding() {
  const seq = ++suggestionSeq;
  suggesting.value = true;
  try {
    const result = await recommendLinkFields({ source: form.from, target: form.to, name: form.name });
    if (seq === suggestionSeq) suggestion.value = result;
  } catch (e) { if (seq === suggestionSeq) message.error(e instanceof Error ? e.message : String(e)); }
  finally { suggesting.value = false; }
}
function applySuggestion() {
  if (!suggestion.value) return;
  form.fromProp = suggestion.value.fromProp; form.toProp = suggestion.value.toProp;
  suggestion.value = null;
}

function validatePointerPart(value: Form): string {
  if (value.linkMode === 'standard') return '';
  if (!value.pointer.targetDatasourceCode.trim()) return '动态指针模式需选择目标数据源';
  if (!value.pointer.sourcePointerProp.trim()) return '动态指针模式需选择源端指针属性';
  if (!value.pointer.pointerTemplate.trim()) return '请填写指针模板（如 {value} 或 root.factory.{value}）';
  if (!value.pointer.allowedPattern.trim()) return '请填写允许匹配的索引/路径白名单模式';
  return '';
}

function validateRelation(value: Form, isNew = false) {
  const ptrErr = validatePointerPart(value);
  if (ptrErr) return ptrErr;
  if (!isStaticReal()) return '';
  if (catalogLoading.value) return '对象与属性目录正在加载';
  if (catalogError.value) return '对象与属性目录加载失败，请重试';
  if (!value.name.trim()) return '请填写关系名称';
  if (isNew && !/^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(value.api)) value.api = createDefinitionCode('link');
  if (!objectRows.value.some(object => object.id === value.from) || !objectRows.value.some(object => object.id === value.to)) return '请选择关系两端的对象类型';
  if (value.linkMode !== 'standard') {
    const srcProps = catalog.value.properties[value.from] ?? [];
    const ptrProp = value.pointer.sourcePointerProp.trim() || value.fromProp.trim();
    if (srcProps.length && ptrProp && !srcProps.some(property => property.api === ptrProp)) {
      return '源端指针属性不存在，请重新选择';
    }
    return '';
  }
  if (value.card === 'N : M') return value.via && VIA_OPTIONS.value.some(option => option.value === value.via) ? '' : '请选择中间对象';
  const source = catalog.value.properties[value.from]?.find(property => property.api === value.fromProp);
  const target = catalog.value.properties[value.to]?.find(property => property.api === value.toProp);
  if (!source || !target) return '请选择关系两端的真实属性';
  const type = (v: string) => v === 'int' ? 'integer' : v;
  return type(source.type) === type(target.type) ? '' : '关系两端属性类型须一致';
}
const formError = computed(() => validateRelation(form, cur.value?.status === '草稿'));

// —— Wave 4 动态指针校验 & 联查测试抽屉 ——
const pointerTestOpen = ref(false);
const pointerTestSpec = ref<DynamicPointerSpec | null>(null);
const pointerTestTitle = ref('');
const pointerValidateInput = ref('');
const pointerValidateScope = ref('');
const pointerValidating = ref(false);
const pointerValidateRes = ref<{ allValid: boolean; samples: PointerValidateSample[] } | null>(null);
const pointerValidateErr = ref('');

const pointerResolveRowsJson = ref('[]');
const pointerResolvePk = ref('id');
const pointerResolveLimit = ref(20);
const pointerResolving = ref(false);
const pointerResolveRes = ref<PointerResolveResult | null>(null);
const pointerResolveErr = ref('');

function openPointerTest(spec: DynamicPointerSpec, title: string) {
  pointerTestSpec.value = JSON.parse(JSON.stringify(spec));
  pointerTestTitle.value = title;
  pointerValidateRes.value = null;
  pointerValidateErr.value = '';
  pointerResolveRes.value = null;
  pointerResolveErr.value = '';
  const sampleVal = spec.pointerKind.startsWith('iotdb_') ? 'line1.plc01' : '2026_11';
  pointerValidateInput.value = sampleVal;
  const sampleRow: Record<string, unknown> = { id: 'sample-1', [spec.sourcePointerProp || 'pointer_col']: sampleVal };
  for (const b of spec.extraFilterBindings || []) {
    if (b.sourceProp) sampleRow[b.sourceProp] = '';
  }
  pointerResolveRowsJson.value = JSON.stringify([sampleRow], null, 2);
  pointerTestOpen.value = true;
}

function openFormPointerTest() {
  commitPointerDraftInputs();
  const err = validatePointerPart(form);
  if (err) { message.warning(err); return; }
  openPointerTest(buildPointerSpec(form.pointer), form.name || '当前草稿关系');
}

async function runPointerValidate() {
  const spec = pointerTestSpec.value;
  if (!spec || pointerValidating.value) return;
  const values = pointerValidateInput.value.split(/[\n,，]+/).map((s) => s.trim()).filter(Boolean);
  if (!values.length) { message.warning('请输入至少一个指针样例值'); return; }
  pointerValidating.value = true;
  pointerValidateErr.value = '';
  try {
    pointerValidateRes.value = await validateDynamicPointers({
      spec,
      sampleValues: values,
      datasourceScope: pointerValidateScope.value.trim() || undefined,
    });
  } catch (e) {
    pointerValidateErr.value = isApiError(e) ? `${e.message}（${e.code}）` : e instanceof Error ? e.message : String(e);
  } finally {
    pointerValidating.value = false;
  }
}

async function runPointerResolve() {
  const spec = pointerTestSpec.value;
  if (!spec || pointerResolving.value) return;
  let rows: Record<string, unknown>[];
  try {
    const parsed = JSON.parse(pointerResolveRowsJson.value || '[]');
    if (!Array.isArray(parsed) || !parsed.length) {
      message.warning('源对象样例行须为非空 JSON 数组');
      return;
    }
    rows = parsed;
  } catch {
    message.warning('源对象样例行 JSON 格式无效');
    return;
  }
  pointerResolving.value = true;
  pointerResolveErr.value = '';
  try {
    pointerResolveRes.value = await resolveDynamicPointers({
      spec,
      sourceRows: rows,
      primaryKeyProp: pointerResolvePk.value.trim() || 'id',
      limitPerTarget: pointerResolveLimit.value,
    });
  } catch (e) {
    pointerResolveErr.value = isApiError(e) ? `${e.message}（${e.code}）` : e instanceof Error ? e.message : String(e);
  } finally {
    pointerResolving.value = false;
  }
}

/** 能解析出抽屉的对象类型 */
const canRef = (id: string) => !!id && !(objById(id) as { draft?: boolean } | undefined)?.draft;
const groupsOf = (id: string) => pathRows.value
  .map((g) => ({ ...g, paths: g.paths.filter((p) => p.links.every((x) => visibleIds.value.has(x))) }))
  .filter((g) => g.paths.length > 1 && g.paths.some((p) => p.links.includes(id)));
const curGroups = computed(() => (cur.value ? groupsOf(cur.value.id) : []));

const CHECKS = computed(() => {
  const l = cur.value;
  if (!l) return;
  const rows: { code: string; name: string; result: '通过' | '警告' | '阻断'; note: string }[] = [];
  const lMode = effectiveLinkMode(l);
  const pSpec = effectivePointerSpec(l);
  const error = isStaticReal() ? validateRelation({
    ...l, api: apiOf(l), via: l.via ?? '', linkMode: lMode,
    pointer: specToPointerForm(pSpec, lMode === 'standard' ? 'dynamic_es_index' : lMode),
  }, l.status === '草稿') : '';
  rows.push(error ? { code: 'V3', name: '两端对象', result: catalogLoading.value ? '警告' : '阻断', note: error } : !l.to
    ? { code: 'V3', name: '两端对象', result: '阻断', note: '还没有选择目标对象' }
    : l.card === 'N : M' && !l.via
      ? { code: 'V3', name: '两端对象', result: '阻断', note: '多对多需要指定中间对象' }
      : { code: 'V3', name: '两端对象', result: '通过', note: `${objName(l.from)} 与 ${objName(l.to)} 都存在，关联键类型一致${l.via ? `；经中间表 ${l.via}` : ''}` });
  if (lMode !== 'standard') {
    rows.push(pSpec?.allowedPattern
      ? { code: 'VP1', name: '动态指针白名单', result: '通过', note: `${linkModeLabel(lMode)} · 白名单 ${pSpec.allowedPattern}，扇出上限 ${pSpec.maxTargetsPerQuery ?? 20}` }
      : { code: 'VP1', name: '动态指针白名单', result: '阻断', note: '未配置动态指针白名单模式' });
  }
  rows.push(l.desc.length >= 8 ? { code: 'V11', name: '自然语言描述', result: '通过', note: '问数用它理解这条关系' } : { code: 'V11', name: '自然语言描述', result: '警告', note: '描述过短，问数可能选错路径' });
  const g = groupsOf(l.id)[0];
  rows.push(g ? { code: 'V13', name: '多路径默认', result: '通过', note: g.check } : l.id === 'store_manager'
    ? { code: 'V13', name: '多路径默认', result: '警告', note: '与“所属门店”反向连接同一对对象，重新提交时需指定默认路径' }
    : { code: 'V13', name: '多路径默认', result: '通过', note: '两端之间只有这一条路径' });
  return rows;
});

const DEF_ITEMS = computed(() => {
  const l = cur.value;
  if (!l) return [];
  return [
    { k: '关联模式', v: linkModeLabel(curLinkMode.value) },
    { k: '对应方式', v: cardText(l.card) },
    { k: '允许为空', v: l.nullable ? '允许为空' : '必填关联' },
    { k: '反向名称', v: l.reverse || '—' },
    ...(l.via ? [{ k: '中间对象', v: objName(l.via) }] : []),
    { k: '负责人', v: l.owner || '—' },
  ];
});

// —— 关联映射 ——
const fmtInt = (n: number) => n.toLocaleString('en-US');
const hitWarn = (h: number) => h < 99.5;
const orphanCols = [{ title: '源端关联键', dataIndex: 'key', width: 200, ellipsis: true }, { title: '记录数', key: 'count', width: 120, align: 'right' as const }, { title: '原因', dataIndex: 'reason', ellipsis: true }];
const mappingSection = ref('source'), orphanPage = ref(1), pathPage = ref(1), pathSection = ref('paths');
const orphanViewport = shallowRef<HTMLElement | null>(null), pathViewport = shallowRef<HTMLElement | null>(null);
const { size: orphanSize } = useAdaptivePageSize({ container: orphanViewport, rowHeight: 40, rowSelector: '.ant-table-row', min: 1, initialSize: 1 });
const { size: pathSize } = useAdaptivePageSize({ container: pathViewport, rowHeight: 40, rowSelector: '.ant-table-row', min: 1, initialSize: 1 });
const orphanRows = computed(() => cur.value?.quality?.orphanSamples ?? []);
const visibleOrphans = computed(() => orphanRows.value.slice((orphanPage.value - 1) * orphanSize.value, orphanPage.value * orphanSize.value));
watch(() => cur.value?.id, () => { orphanPage.value = 1; pathPage.value = 1; mappingSection.value = 'source'; });
watch(pathSection, () => { pathPage.value = 1; });

// —— 问数路径 ——
const linkName = (id: string) => (isStaticReal() ? catalog.value.links : links).find((l) => l.id === id)?.name ?? id;
const chain = (p: QaPath) => {
  const steps: { obj: string; via?: string }[] = [];
  p.links.forEach((id, i) => {
    const l = (isStaticReal() ? catalog.value.links : links).find((x) => x.id === id);
    if (!l) return;
    if (i === 0) steps.push({ obj: l.from });
    steps.push({ obj: l.to, via: l.name });
  });
  return steps;
};
const resolvedPaths = computed(() => curGroups.value.flatMap(group => group.paths.map((path, index) => ({
  key: `${group.from}:${group.to}:${index}`, from: objName(group.from), to: objName(group.to),
  path: chain(path).map(step => objName(step.obj)).join(' → '), mode: path.isDefault ? '默认路径' : '需用户指明',
  hint: path.hint || '问题里没有指明路径时使用', check: group.check, current: path.links.includes(cur.value?.id ?? ''),
}))));
const resolvedExamples = computed(() => curGroups.value.flatMap(group => group.examples.map((example, index) => ({
  ...example, key: `${group.from}:${group.to}:${index}`,
  resolved: example.path < 0 ? '先追问用户选择路径' : group.paths[example.path]?.links.map(linkName).join(' → ') || '未配置路径',
}))));
const pathItems = computed(() => pathSection.value === 'paths' ? resolvedPaths.value : resolvedExamples.value);
const visiblePaths = computed(() => pathItems.value.slice((pathPage.value - 1) * pathSize.value, pathPage.value * pathSize.value));
const pathColumns = [
  { title: '源对象', dataIndex: 'from', width: 100, ellipsis: true }, { title: '目标对象', dataIndex: 'to', width: 100, ellipsis: true },
  { title: '路径', dataIndex: 'path', width: 250, ellipsis: true }, { title: '选择方式', dataIndex: 'mode', width: 100, ellipsis: true },
  { title: '指明方式', dataIndex: 'hint', ellipsis: true }, { title: '检查', dataIndex: 'check', ellipsis: true },
];
const exampleColumns = [{ title: '示例问题', dataIndex: 'q', width: 340, ellipsis: true }, { title: '解析路径', dataIndex: 'resolved', width: 280, ellipsis: true }, { title: '说明', dataIndex: 'how', ellipsis: true }];

// —— 使用情况 ——
const up = ref(1);
watch(() => cur.value?.id, () => { up.value = 1; });
const usageCols = [{ title: '类型', dataIndex: 'type', width: 96, ellipsis: true }, { title: '名称', key: 'name', width: 320 }, { title: '使用方式', dataIndex: 'note', ellipsis: true }];
const usageViewport = shallowRef<HTMLElement | null>(null);
const { size: usageSize } = useAdaptivePageSize({ container: usageViewport, rowHeight: 40, rowSelector: '.ant-table-row', min: 1, initialSize: 1 });
watch(usageSize, () => { up.value = 1; });
const usagePage = useStaticPage<LinkType['usage'][number]>(() => targetId() ? `/link-types/${encodeURIComponent(targetId())}/usage` : '', () => ({}), up, usageSize, () => tab.value === 'usage' && !draftOnly.value);

// —— 关系图 ——
const POS: Record<string, [number, number]> = {
  promotion: [0.25, 0.1], product: [0.5, 0.12], category: [0.69, 0.05], supplier: [0.9, 0.2],
  refund_line: [0.07, 0.33], order_line: [0.27, 0.33], inventory: [0.73, 0.34],
  refund: [0.25, 0.52], order: [0.5, 0.5], warehouse: [0.92, 0.55], shipment: [0.72, 0.64],
  member_level: [0.07, 0.6], member: [0.25, 0.72], stored_card: [0.07, 0.86],
  store: [0.5, 0.8], employee: [0.86, 0.84], province: [0.3, 0.94], region: [0.7, 0.94],
};
const NW = 104;
const NH = 36;
const gbox = ref<HTMLElement | null>(null);
const gw = ref(1200);
const gh = ref(720);
let ro: ResizeObserver | null = null;
onMounted(() => {
  ro = new ResizeObserver(([e]) => { gw.value = e.contentRect.width; gh.value = e.contentRect.height; });
  watch(gbox, (el, old) => { if (old) ro?.unobserve(old); if (el) ro?.observe(el); }, { immediate: true });
});
onBeforeUnmount(() => ro?.disconnect());
const PAD = 40;
const positions = computed<Record<string, [number, number]>>(() => {
  if (!isStaticReal()) return POS;
  const cols = Math.max(1, Math.ceil(Math.sqrt(objectRows.value.length))), rows = Math.max(1, Math.ceil(objectRows.value.length / cols));
  return Object.fromEntries(objectRows.value.map((o, i) => [o.id, [(i % cols + 0.5) / cols, (Math.floor(i / cols) + 0.5) / rows]]));
});
const pt = (id: string) => { const [fx, fy] = positions.value[id] ?? [0.5, 0.5]; return { x: PAD + fx * (gw.value - PAD * 2), y: PAD / 2 + fy * (gh.value - PAD) }; };
const graphLinks = computed(() => (isStaticReal() ? catalog.value.links.filter((l) => (!src.value || l.from === src.value) && (!st.value || l.status === st.value) && (!kw.value || l.name.includes(kw.value) || apiOf(l).includes(kw.value) || objName(l.from).includes(kw.value) || objName(l.to).includes(kw.value))) : filtered.value).filter((l) => l.to && positions.value[l.from] && positions.value[l.to]));
const graphNodes = computed(() => {
  const used = new Set<string>();
  (isStaticReal() ? graphLinks.value : visible.value).forEach((l) => { used.add(l.from); if (l.to) used.add(l.to); });
  return objectRows.value.filter((o) => used.has(o.id) && positions.value[o.id]).map((o) => ({ ...o, ...pt(o.id) }));
});
const trim = (from: { x: number; y: number }, to: { x: number; y: number }) => {
  const dx = to.x - from.x; const dy = to.y - from.y;
  const t = Math.min(dx ? (NW / 2 + 4) / Math.abs(dx) : Infinity, dy ? (NH / 2 + 4) / Math.abs(dy) : Infinity);
  return { x: from.x + dx * t, y: from.y + dy * t };
};
const edges = computed(() => {
  const pairCount = new Map<string, number>();
  const pairIdx = new Map<string, number>();
  const pk = (l: LinkType) => [l.from, l.to].sort().join('|');
  graphLinks.value.forEach((l) => pairCount.set(pk(l), (pairCount.get(pk(l)) ?? 0) + 1));
  return graphLinks.value.map((l) => {
    const k = pk(l);
    const i = pairIdx.get(k) ?? 0; pairIdx.set(k, i + 1);
    const n = pairCount.get(k)!;
    const a = pt(l.from); const b = pt(l.to);
    if (l.from === l.to) {
      const d = `M ${a.x - 20} ${a.y - NH / 2} C ${a.x - 40} ${a.y - 70}, ${a.x + 40} ${a.y - 70}, ${a.x + 20} ${a.y - NH / 2 - 2}`;
      return { l, d, lx: a.x, ly: a.y - 64 };
    }
    const sign = l.from < l.to ? 1 : -1;
    const off = (i - (n - 1) / 2) * 56 * sign;
    const mx = (a.x + b.x) / 2; const my = (a.y + b.y) / 2;
    const len = Math.hypot(b.x - a.x, b.y - a.y) || 1;
    const c = { x: mx - ((b.y - a.y) / len) * off, y: my + ((b.x - a.x) / len) * off };
    const s = trim(a, c); const e = trim(b, c);
    return { l, d: `M ${s.x} ${s.y} Q ${c.x} ${c.y} ${e.x} ${e.y}`, lx: 0.25 * s.x + 0.5 * c.x + 0.25 * e.x, ly: 0.25 * s.y + 0.5 * c.y + 0.25 * e.y };
  });
});
const selEdge = computed(() => edges.value.find((e) => e.l.id === cur.value?.id));
const isEnd = (id: string) => cur.value && (cur.value.from === id || cur.value.to === id);
const hoverEdge = ref('');
const clickNode = (id: string) => { if (canRef(id)) openDrawer('object-type', id); };
const toDetail = () => guard(() => setQ({ mode: undefined }));

watch([baseline, cr.items, cr.head, isDraft, cr.loading], () => {
  if (!isStaticReal()) return;
  const base = structuredClone(baseline.value);
  const target = cr.head.value?.targets.find((t) => t.kind === 'link' && t.id === targetId());
  if (target?.isNew && !base.some((l) => l.id === target.id)) base.push({ id: target.id, api: '', name: target.name ?? '', from: '', to: '', card: 'N : 1', key: '', fromProp: '', toProp: '', join: '', reverse: '', nullable: false, desc: '', status: '草稿', cr: cr.head.value!.id, owner: cr.head.value!.owner, usage: [], history: [] });
  if (isDraft.value) {
    const item = base.find((l) => l.id === targetId());
    if (item) {
      Object.assign(item, draftFields(cr.items.value, 'def'));
      item.key = item.card === 'N : M' ? `经 ${item.via ?? ''} 中间表` : item.to ? `${item.fromProp} = ${item.to}.${item.toProp}` : '';
    }
  }
  links.splice(0, links.length, ...base);
});

let definitionSeq = 0, catalogSeq = 0;
const definitionError = ref(''), catalogError = ref('');
const catalogKey = () => JSON.stringify([staticContextKey(), isDraft.value ? cr.head.value?.id : '', isDraft.value ? cr.head.value?.lockVersion : 0, isDraft.value ? activeId.value : '']);
async function loadCatalog() {
  const n = ++catalogSeq, key = catalogKey(); catalogError.value = '';
  if (!isStaticReal()) return;
  catalogLoading.value = true;
  catalog.value = { objects: [], properties: {}, links: [], paths: [] };
  const crId = isDraft.value && cr.head.value?.targets.some(target => target.kind === 'link' && target.id === activeId.value) ? cr.head.value.id : undefined;
  try {
    const data = await fetchStaticDetail<typeof catalog.value>('/link-types/catalog', crId ? { crId, linkId: activeId.value } : {});
    if (n === catalogSeq && key === catalogKey()) catalog.value = data;
  } catch (e) { if (n === catalogSeq && key === catalogKey()) catalogError.value = e instanceof Error ? e.message : String(e); }
  finally { if (n === catalogSeq && key === catalogKey()) catalogLoading.value = false; }
}
watch(catalogKey, () => void loadCatalog(), { immediate: true });
watch(staticContextKey, () => {
  firstId.value = '';
  editing.value = false;
  newOpen.value = false;
  pointerTestOpen.value = false;
  if (isStaticReal()) baseline.value = [];
});

let openingFromQuery = false;
watch([() => route.query.form, () => route.query.from, catalogLoading, catalogError], async () => {
  if (route.query.form !== 'new' || catalogLoading.value || catalogError.value || openingFromQuery) return;
  openingFromQuery = true;
  const context = staticContextKey(), expected = JSON.stringify(form);
  const from = typeof route.query.from === 'string' ? route.query.from : '';
  const destination = { path: route.path, query: { ...route.query, form: undefined, from: undefined }, hash: route.hash };
  const page = router.resolve(destination).fullPath;
  try {
    await router.replace(destination);
    if (context === staticContextKey() && page === route.fullPath && !readonly.value) await openNew(expected, from);
  } catch (e) { if (context === staticContextKey()) message.error(e instanceof Error ? e.message : String(e)); }
  finally { openingFromQuery = false; }
}, { immediate: true });

const linkDetailKey = () => JSON.stringify([activeId.value, staticContextKey(), route.query.view,
  route.query.view === 'draft' || draftOnly.value ? workflow.loading.value : false,
  draft.value?.id, cr.loading.value, cr.error.value, cr.head.value?.targets]);
watch(linkDetailKey, async () => {
  const n = ++definitionSeq, key = staticContextKey(), id = activeId.value; definitionError.value = '';
  if (!isStaticReal() || !id || (route.query.view === 'draft' && workflow.loading.value)
    || (draft.value && (cr.loading.value || !cr.head.value || cr.error.value))
    || cr.head.value?.targets.some((t) => t.kind === 'link' && t.id === id && t.isNew)) return;
  try {
    const data = await fetchStaticDetail<ExtendedLinkType>(`/link-types/${encodeURIComponent(id)}`);
    if (n === definitionSeq && key === staticContextKey() && id === activeId.value) baseline.value = [...baseline.value.filter((l) => l.id !== id), data];
  } catch (e) {
    if (n === definitionSeq && key === staticContextKey() && id === activeId.value && !cr.head.value?.targets.some((t) => t.kind === 'link' && t.id === id && t.isNew)) definitionError.value = e instanceof Error ? e.message : String(e);
  }
}, { immediate: true });
onBeforeUnmount(() => { ++definitionSeq; ++catalogSeq; });

const deletion = useDefinitionDelete('link', {
  target: () => cur.value ? { id: cur.value.id, name: cur.value.name } : undefined,
  enabled: () => isStaticReal() && !readonly.value && !editing.value && !newOpen.value && !saving.value && !draftOnly.value,
  context: staticContextKey,
  afterDelete: async (id, current) => {
    ++definitionSeq; ++catalogSeq;
    baseline.value = baseline.value.filter(item => item.id !== id);
    const index = links.findIndex(item => item.id === id); if (index >= 0) links.splice(index, 1);
    catalog.value = { ...catalog.value, links: catalog.value.links.filter(item => item.id !== id) };
    firstId.value = ''; definitionError.value = '';
    await router.replace({ query: { ...route.query, link: undefined, view: undefined, drawer: undefined, drawer2: undefined } });
    if (!current()) return;
    await linkPage.reload();
    if (current()) await loadCatalog();
  },
});

const catalogColumns = [
  { title: '关系名称', key: 'name', width: '16%', ellipsis: true },
  { title: '源对象', key: 'from', width: '11%', ellipsis: true },
  { title: '目标对象', key: 'to', width: '11%', ellipsis: true },
  { title: '模式', key: 'linkMode', width: '14%', ellipsis: true },
  { title: '对应方式', key: 'card', width: '9%' },
  { title: '负责人', key: 'owner', width: '9%', ellipsis: true },
  { title: '说明', key: 'desc', width: '20%', ellipsis: true },
  { title: '状态', key: 'status', width: '10%' },
];
const statusTone = (s?: string) =>
  !s || s === '已发布' ? 'normal' : s.startsWith('草稿') ? 'draft' : s === '已驳回' ? 'error' : 'warning';

const detailTabs = computed<DetailTab[]>(() => [
  { key: 'def', label: '关系定义' },
  { key: 'mapping', label: '物理映射与质量' },
  { key: 'paths', label: '问数路径' },
  { key: 'usage', label: '使用情况' },
]);

const moreMenuItems = computed<ActionMenuItem[]>(() => [
  { key: 'graph', label: '查看关系拓扑图' },
  ...(isStaticReal() ? [{ key: 'delete', label: '删除关系类型', danger: true, disabled: !deletion.allowed.value || deletion.busy.value, tip: readonly.value ? reason.value : deletion.error.value }] : []),
]);

function onMoreSelect(key: string) {
  if (key === 'graph') { mode.value = 'graph'; return; }
  if (key === 'delete') deletion.run();
}

const newDirty = computed(() => newOpen.value && Boolean(form.name.trim() || form.to || form.desc.trim() || form.linkMode !== 'standard'));
const newGuard = useUnsavedGuard(newDirty);
const cancelNew = () => newGuard(() => { newOpen.value = false; });

useAssistantCurrentDefinition('relation', () => activeId.value, () => readonly.value || newOpen.value || editing.value || saving.value || isDraft.value);
</script>

<template>
  <StaticGate paged :sets="['objects', 'links']">
    <!-- 宽档居中弹窗：新建或编辑关系类型 -->
    <FormModal :open="Boolean(newOpen || (editing && cur))" size="wide" :title="newOpen ? '新建关系类型' : `编辑关系 · ${cur?.name ?? ''}`"
      :dirty="newOpen ? newDirty : dirty" :saving="saving"
      :can-save="newOpen ? !saving : (!saving && dirty && !formError)" @back="newOpen ? cancelNew() : cancelEdit()"
      @cancel="newOpen ? cancelNew() : cancelEdit()" @save="newOpen ? saveNew() : save()">
      <template v-if="form.linkMode !== 'standard'" #actions>
        <a-button :disabled="saving" @click="openFormPointerTest">
          <template #icon><PlayCircleOutlined /></template>
          指针联查测试
        </a-button>
      </template>
      <div class="lt-sub-wrap">
        <a-alert v-if="catalogError" type="error" :message="catalogError" show-icon class="lt-alert">
          <template #action><a-button size="small" @click="loadCatalog">重试目录</a-button></template>
        </a-alert>
        <a-form layout="vertical" :disabled="saving" class="lt-form">
          <section class="lt-section">
            <h3 class="lt-h3">基本信息与关联模式</h3>
            <a-form-item label="关联模式" required>
              <a-radio-group v-model:value="form.linkMode" button-style="solid" class="lt-mode-radios">
                <a-radio-button v-for="opt in LINK_MODE_OPTIONS" :key="opt.value" :value="opt.value">{{ opt.label }}</a-radio-button>
              </a-radio-group>
            </a-form-item>
            <div class="lt-grid">
              <a-form-item label="关系名称" required><a-input v-model:value="form.name" :maxlength="64" placeholder="例如：所属门店、设备时序遥测" /></a-form-item>
              <a-form-item label="对应方式"><a-select v-model:value="form.card" :options="CARD_OPTIONS" /></a-form-item>
              <a-form-item label="反向名称"><a-input v-model:value="form.reverse" :maxlength="64" placeholder="从对端看本端的称呼" /></a-form-item>
              <a-form-item label="空值约束"><a-checkbox v-model:checked="form.nullable">允许源端记录不关联目标对象</a-checkbox></a-form-item>
            </div>
            <a-form-item label="业务说明"><a-textarea v-model:value="form.desc" :auto-size="{ minRows: 2, maxRows: 4 }" placeholder="简要说明该关系在业务与查询中的语义" /></a-form-item>
          </section>

          <section class="lt-section">
            <div class="lt-section-head">
              <h3 class="lt-h3">两端对象与关联条件</h3>
              <div v-if="isStaticReal() && form.linkMode === 'standard' && form.card !== 'N : M'" class="lt-ai-bar">
                <a-button size="small" :loading="suggesting" :disabled="!form.from || !form.to || saving" @click="suggestBinding">推荐关联属性</a-button>
                <InfoTip text="仅将两端对象与属性的名称、类型发送给已配置的模型，不包含业务数据；推荐结果需手动确认采用。" />
              </div>
            </div>
            <div class="lt-grid">
              <a-form-item label="源对象" required>
                <a-select v-if="newOpen || isStaticReal()" v-model:value="form.from" :options="OBJ_OPTIONS" :loading="catalogLoading"
                  :disabled="catalogLoading || !!catalogError || saving" show-search option-filter-prop="label" placeholder="选择源对象类型" @change="form.fromProp = ''; form.pointer.sourcePointerProp = ''" />
                <a-input v-else :value="objName(cur!.from)" disabled />
              </a-form-item>
              <a-form-item label="目标对象" required>
                <a-select v-model:value="form.to" :options="OBJ_OPTIONS" :loading="catalogLoading"
                  :disabled="isStaticReal() && (catalogLoading || !!catalogError || saving)" show-search option-filter-prop="label" placeholder="选择目标对象类型" @change="form.toProp = ''" />
              </a-form-item>
              <a-form-item v-if="form.linkMode === 'standard' && form.card === 'N : M'" label="中间对象" required class="lt-grid-wide">
                <a-select v-if="isStaticReal()" v-model:value="form.via" :options="VIA_OPTIONS" show-search option-filter-prop="label" placeholder="选择承载多对多关联的中间对象" :disabled="catalogLoading || !!catalogError || saving" />
                <a-input v-else v-model:value="form.via" placeholder="中间表或中间对象" />
              </a-form-item>
              <template v-else-if="form.linkMode === 'standard'">
                <a-form-item label="源端关联属性" required>
                  <a-select v-if="newOpen || isStaticReal()" v-model:value="form.fromProp" :options="propertyOptions(form.from)"
                    :disabled="!form.from || catalogLoading || !!catalogError || saving" show-search option-filter-prop="label" placeholder="选择源对象属性" />
                  <a-input v-else v-model:value="form.fromProp" />
                </a-form-item>
                <a-form-item label="目标端关联属性" required>
                  <a-select v-if="newOpen || isStaticReal()" v-model:value="form.toProp" :options="propertyOptions(form.to)"
                    :disabled="!form.to || catalogLoading || !!catalogError || saving" show-search option-filter-prop="label" placeholder="选择目标对象属性" />
                  <a-input v-else v-model:value="form.toProp" />
                </a-form-item>
              </template>
            </div>
            <div v-if="form.linkMode === 'standard' && suggestion" class="lt-suggestion-bar">
              <span>建议关联：<b>{{ propertyName(form.from, suggestion.fromProp) }}</b> ↔ <b>{{ propertyName(form.to, suggestion.toProp) }}</b><span v-if="suggestion.reason" class="c-3">（{{ suggestion.reason }}）</span></span>
              <a-button type="link" size="small" @click="applySuggestion">采用建议</a-button>
            </div>
          </section>

          <!-- 动态指针配置区（dynamic_es_index / dynamic_iotdb_path） -->
          <section v-if="form.linkMode !== 'standard'" class="lt-section lt-ptr-box">
            <div class="lt-section-head">
              <h3 class="lt-h3">{{ linkModeLabel(form.linkMode) }}配置 (pointerSpec)</h3>
              <a-button size="small" @click="openFormPointerTest">
                <template #icon><PlayCircleOutlined /></template>
                白名单校验 / 指针联查测试
              </a-button>
            </div>
            <div class="lt-grid">
              <a-form-item label="目标数据源" required>
                <a-select
                  v-model:value="form.pointer.targetDatasourceCode"
                  :options="filteredDsOptions"
                  :loading="datasourcesLoading"
                  show-search
                  option-filter-prop="label"
                  placeholder="选择目标 Elasticsearch / Apache IoTDB 数据源"
                />
              </a-form-item>
              <a-form-item label="指针类型 (pointerKind)" required>
                <a-select
                  v-model:value="form.pointer.pointerKind"
                  :options="form.linkMode === 'dynamic_es_index' ? ES_POINTER_KINDS : IOTDB_POINTER_KINDS"
                />
              </a-form-item>
              <a-form-item label="源对象指针字段 (sourcePointerProp)" required>
                <a-select
                  v-if="propertyOptions(form.from).length"
                  v-model:value="form.pointer.sourcePointerProp"
                  :options="propertyOptions(form.from)"
                  show-search
                  option-filter-prop="label"
                  placeholder="选择承载目标索引或设备路径的属性"
                />
                <a-input v-else v-model:value="form.pointer.sourcePointerProp" class="num" placeholder="如 es_index_name / iotdb_device_path" />
              </a-form-item>
              <a-form-item label="多值指针数组 (sourceMultiValue)">
                <span class="switch-field">
                  <a-switch v-model:checked="form.pointer.sourceMultiValue" />
                  <span class="t-13">{{ form.pointer.sourceMultiValue ? '按数组/逗号拆分多目标' : '单值指针' }}</span>
                </span>
              </a-form-item>
              <a-form-item label="指针模板 (pointerTemplate)" required>
                <a-input v-model:value="form.pointer.pointerTemplate" class="num" :placeholder="form.linkMode === 'dynamic_es_index' ? 'logs_{value} 或 {value}' : 'root.factory.{value}'" />
              </a-form-item>
              <a-form-item label="白名单前缀 / Glob (allowedPattern)" required>
                <a-input v-model:value="form.pointer.allowedPattern" class="num" :placeholder="form.linkMode === 'dynamic_es_index' ? 'logs_*' : 'root.factory.*'" />
              </a-form-item>
              <a-form-item label="时间字段 (timeField)">
                <a-input v-model:value="form.pointer.timeField" class="num" :placeholder="form.linkMode === 'dynamic_es_index' ? '@timestamp' : 'time'" />
              </a-form-item>
              <a-form-item label="默认时间窗口 (defaultTimeWindow)">
                <a-select v-model:value="form.pointer.defaultTimeWindow" :options="TIME_WINDOW_OPTIONS" />
              </a-form-item>
              <a-form-item label="单次联查扇出上限 (maxTargetsPerQuery)">
                <a-input-number v-model:value="form.pointer.maxTargetsPerQuery" :min="1" :max="50" class="lt-full" />
              </a-form-item>
              <a-form-item label="目标缺失策略 (onTargetMissing)">
                <a-select
                  v-model:value="form.pointer.onTargetMissing"
                  :options="[
                    { value: 'empty_with_warning', label: '返回空结果并附带告警 (empty_with_warning)' },
                    { value: 'error', label: '直接报错中断 (error)' },
                  ]"
                />
              </a-form-item>
            </div>

            <!-- IoTDB 测点列表 (Zero-drop) -->
            <a-form-item v-if="form.linkMode === 'dynamic_iotdb_path'" label="目标测点 / 列白名单 (measurements，留空查全部)">
              <div v-if="form.pointer.measurements.length" class="lt-chip-list">
                <a-tag v-for="(m, idx) in form.pointer.measurements" :key="m" closable @close="form.pointer.measurements.splice(idx, 1)">{{ m }}</a-tag>
              </div>
              <div class="lt-inline-row">
                <a-input v-model:value="draftMeasurement" size="small" class="num lt-flex" placeholder="如 temperature, pressure, vibration" @press-enter="addMeasurementChip" />
                <a-button size="small" @click="addMeasurementChip">添加测点</a-button>
              </div>
            </a-form-item>

            <!-- 附加过滤字段绑定 (Zero-drop) -->
            <a-form-item label="附加目标过滤绑定 (extraFilterBindings)">
              <div v-if="form.pointer.extraFilterBindings.length" class="lt-kv-list">
                <div v-for="(b, idx) in form.pointer.extraFilterBindings" :key="idx" class="lt-inline-row">
                  <a-input v-model:value="b.sourceProp" size="small" class="num lt-flex" placeholder="源对象属性" />
                  <span class="c-3">→</span>
                  <a-input v-model:value="b.targetField" size="small" class="num lt-flex" placeholder="目标 ES 字段 / IoTDB Tag" />
                  <a-button size="small" type="text" danger @click="form.pointer.extraFilterBindings.splice(idx, 1)">
                    <template #icon><DeleteOutlined /></template>
                  </a-button>
                </div>
              </div>
              <div class="lt-inline-row">
                <a-select
                  v-if="propertyOptions(form.from).length"
                  v-model:value="draftExtraSrc"
                  size="small"
                  class="lt-flex"
                  allow-clear
                  show-search
                  option-filter-prop="label"
                  placeholder="源对象属性"
                  :options="propertyOptions(form.from)"
                />
                <a-input v-else v-model:value="draftExtraSrc" size="small" class="num lt-flex" placeholder="源对象属性" />
                <span class="c-3">→</span>
                <a-input v-model:value="draftExtraTgt" size="small" class="num lt-flex" placeholder="目标匹配字段" @press-enter="addExtraFilterRow" />
                <a-button size="small" @click="addExtraFilterRow">添加</a-button>
              </div>
            </a-form-item>
          </section>

          <p v-if="!newOpen && formError" class="lt-form-err">{{ formError }}</p>
        </a-form>
      </div>
    </FormModal>

    <!-- 动态指针白名单校验与两阶段联查测试抽屉 -->
    <a-drawer
      :open="pointerTestOpen"
      :width="'min(740px, 96vw)'"
      :title="`指针联查测试 · ${pointerTestTitle}`"
      @close="pointerTestOpen = false"
    >
      <template v-if="pointerTestSpec">
        <div class="lt-ptr-summary">
          <TypeBadge :text="pointerTestSpec.pointerKind" />
          <span class="num t-12">数据源：{{ pointerTestSpec.targetDatasourceCode }}</span>
          <span class="num t-12">模板：{{ pointerTestSpec.pointerTemplate }}</span>
          <span class="num t-12">白名单：{{ pointerTestSpec.allowedPattern }}</span>
        </div>

        <section class="lt-ptr-test-sec">
          <div class="lt-ptr-test-title">1. 静态白名单校验（validate）</div>
          <div class="lt-inline-row ui-mb-8">
            <a-input v-model:value="pointerValidateInput" size="small" class="num lt-flex" placeholder="输入样例指针值（逗号或换行分隔），如 line1.plc01, line2.plc02" />
            <a-input v-model:value="pointerValidateScope" size="small" class="num lt-w180" placeholder="可选数据源范围前缀" />
            <a-button type="primary" size="small" :loading="pointerValidating" @click="runPointerValidate">
              <template #icon><SafetyCertificateOutlined /></template>
              校验白名单
            </a-button>
          </div>
          <a-alert v-if="pointerValidateErr" type="error" :message="pointerValidateErr" show-icon class="ui-mb-8" />
          <div v-if="pointerValidateRes" class="lt-val-list">
            <div class="ui-mb-8">
              <StatusDot :tone="pointerValidateRes.allValid ? 'normal' : 'error'" :text="pointerValidateRes.allValid ? '全部样例通过白名单与防注入校验' : '存在未通过校验的样例'" />
            </div>
            <div v-for="(s, idx) in pointerValidateRes.samples" :key="idx" class="lt-val-row">
              <span class="num fw-600">{{ s.raw }}</span>
              <span class="c-3">→</span>
              <span class="num lt-flex">{{ s.resolvedTarget || s.error }}</span>
              <a-tag :color="s.valid ? 'green' : 'red'">{{ s.valid ? '通过' : (s.code || '拒绝') }}</a-tag>
            </div>
          </div>
        </section>

        <section class="lt-ptr-test-sec">
          <div class="lt-ptr-test-title">2. 两阶段动态指针联查（resolve）</div>
          <a-form layout="vertical" class="lt-form">
            <a-form-item label="源对象样例行 JSON（须包含 sourcePointerProp）">
              <a-textarea v-model:value="pointerResolveRowsJson" :rows="4" class="num" />
            </a-form-item>
            <div class="lt-inline-row">
              <a-input v-model:value="pointerResolvePk" size="small" class="num lt-w140" addon-before="PK" />
              <a-input-number v-model:value="pointerResolveLimit" size="small" :min="1" :max="200" class="lt-w120" />
              <span class="lt-sp" />
              <a-button type="primary" size="small" :loading="pointerResolving" @click="runPointerResolve">
                <template #icon><PlayCircleOutlined /></template>
                执行指针联查
              </a-button>
            </div>
          </a-form>
          <a-alert v-if="pointerResolveErr" type="error" :message="pointerResolveErr" show-icon class="ui-mt-12" />
          <div v-if="pointerResolveRes" class="lt-resolve-box">
            <div class="lt-ptr-summary">
              <StatusDot tone="normal" :text="`解析 ${pointerResolveRes.resolvedTargets.length} 个目标 · 命中 ${pointerResolveRes.total} 条`" />
              <a-tag v-if="pointerResolveRes.truncated" color="warning">已触发扇出截断</a-tag>
            </div>
            <div v-if="pointerResolveRes.resolvedTargets.length" class="lt-chip-list">
              <a-tag v-for="t in pointerResolveRes.resolvedTargets" :key="t" color="blue" class="num">{{ t }}</a-tag>
            </div>
            <a-alert v-for="(w, idx) in pointerResolveRes.warnings" :key="idx" type="warning" :message="w" show-icon class="ui-mb-8" />
            <pre class="lt-pre num">{{ JSON.stringify(pointerResolveRes.items, null, 2) }}</pre>
          </div>
        </section>
      </template>
    </a-drawer>

    <!-- 第 1 级 / 关系图：仅在 ?mode=graph、?mode=list 或空库时展示 -->
    <Teleport v-if="extraMounted" to="#page-extra">
      <a-button @click="mode = mode === 'graph' ? 'list' : 'graph'">{{ mode === 'graph' ? '返回关系详情' : '关系拓扑图' }}</a-button>
      <a-tooltip :title="readonly ? reason : ''">
        <a-button :disabled="readonly" @click="openChange('新建关系类型', true)">新建关系类型</a-button>
      </a-tooltip>
    </Teleport>

    <CatalogPage v-if="mode === 'graph' || listMode || !activeId" title="关系类型">
      <template #filters>
        <a-select v-model:value="src" :options="SRC_OPTIONS" class="lt-src-sel" />
        <a-select v-model:value="st" :options="ST_OPTIONS" class="lt-st-sel" />
        <a-input-search v-model:value="kw" placeholder="搜索关系或对象..." allow-clear class="lt-search-input" />
      </template>
      <template #actions>
        <a-button v-if="activeId && mode !== 'graph'" @click="pick(activeId)">返回关系详情</a-button>
        <a-button @click="mode = mode === 'graph' ? 'list' : 'graph'">{{ mode === 'graph' ? '返回列表' : '关系拓扑图' }}</a-button>
        <a-tooltip :title="readonly ? reason : ''">
          <a-button type="primary" :disabled="readonly" @click="openChange('新建关系类型', true)">新建关系类型</a-button>
        </a-tooltip>
      </template>

      <a-alert v-if="linkPage.error.value || catalogError" type="error" :message="linkPage.error.value || catalogError" show-icon class="lt-inline-alert">
        <template v-if="catalogError" #action><a-button size="small" @click="loadCatalog">重试目录</a-button></template>
      </a-alert>

      <template v-if="mode === 'graph'">
        <div class="lt-graph-wrap">
          <div ref="gbox" class="lt-graph">
            <svg :width="gw" :height="gh" class="lt-svg" aria-label="对象关系拓扑图">
              <defs>
                <marker id="lt-arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                  <path d="M0 0 L10 5 L0 10 z" fill="var(--g8)" />
                </marker>
                <marker id="lt-arr-sel" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                  <path d="M0 0 L10 5 L0 10 z" fill="var(--brand)" />
                </marker>
              </defs>
              <g v-for="e in edges" :key="e.l.id" class="lt-edge" role="button" tabindex="0"
                :aria-label="`${e.l.name}：${objName(e.l.from)} 到 ${e.l.to ? objName(e.l.to) : '未选择'}`"
                @click="pick(e.l.id)" @keydown.enter.prevent="pick(e.l.id)" @mouseenter="hoverEdge = e.l.id" @mouseleave="hoverEdge = ''">
                <path :d="e.d" class="lt-hit" />
                <path :d="e.d" class="lt-line" :class="{ sel: e.l.id === cur?.id, hov: hoverEdge === e.l.id, dash: e.l.status !== '已发布' }"
                  :marker-end="e.l.id === cur?.id ? 'url(#lt-arr-sel)' : 'url(#lt-arr)'" />
                <text v-if="hoverEdge === e.l.id && e.l.id !== cur?.id" :x="e.lx" :y="e.ly - 6" text-anchor="middle" class="lt-elabel t-12">{{ e.l.name }}</text>
              </g>
              <g v-for="n in graphNodes" :key="n.id" class="lt-node" :class="{ end: isEnd(n.id), draft: n.draft, link: canRef(n.id) }"
                :role="canRef(n.id) ? 'button' : undefined" :tabindex="canRef(n.id) ? 0 : undefined"
                @click="clickNode(n.id)" @keydown.enter.prevent="clickNode(n.id)">
                <rect :x="n.x - NW / 2" :y="n.y - NH / 2" :width="NW" :height="NH" rx="4" />
                <text :x="n.x" :y="n.y + 5" text-anchor="middle" class="t-14">{{ n.name }}</text>
              </g>
              <g v-if="selEdge" class="lt-sel-label">
                <rect :x="selEdge.lx - 64" :y="selEdge.ly - 12" width="128" height="24" rx="4" />
                <text :x="selEdge.lx" :y="selEdge.ly + 5" text-anchor="middle" class="t-12">{{ selEdge.l.name }}</text>
              </g>
            </svg>
          </div>
          <div v-if="cur" class="lt-gfoot">
            <span class="lt-row-title">{{ cur.name }}</span>
            <span class="c-2">{{ objName(cur.from) }} → {{ cur.to ? objName(cur.to) : '未选择' }} · {{ cardText(cur.card) }}</span>
            <span class="lt-sp" />
            <button type="button" class="ui-text-btn" @click="toDetail">查看关系详情</button>
          </div>
        </div>
      </template>

      <a-table v-else :columns="catalogColumns" :data-source="list" :loading="linkPage.loading.value" :pagination="false" row-key="id" size="middle"
        :custom-row="catalogRowProps">
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'name'"><span class="lt-row-title">{{ record.name }}</span></template>
          <template v-else-if="column.key === 'from'"><span class="c-2">{{ objName(record.from) }}</span></template>
          <template v-else-if="column.key === 'to'"><span class="c-2">{{ record.to ? objName(record.to) : '—' }}</span></template>
          <template v-else-if="column.key === 'linkMode'">
            <TypeBadge :text="linkModeLabel(effectiveLinkMode(record))" />
          </template>
          <template v-else-if="column.key === 'card'"><span class="c-2">{{ cardText(record.card) }}</span></template>
          <template v-else-if="column.key === 'owner'"><span class="c-2">{{ record.owner || '—' }}</span></template>
          <template v-else-if="column.key === 'desc'"><span class="c-2" :title="record.desc">{{ record.desc || '—' }}</span></template>
          <template v-else-if="column.key === 'status'"><StatusDot :tone="statusTone(record.status)" :text="record.status" /></template>
        </template>
      </a-table>

      <template v-if="mode !== 'graph'" #footer>
        <AppPagination v-model:page="lpage" v-model:size="listSize" :total="listTotal" unit="条" :empty="false" />
      </template>
    </CatalogPage>

    <!-- 第 2 级：关系详情 -->
    <DetailPage v-else v-model:tab="tab" :title="cur?.name || activeId" :tabs="detailTabs" :seed="cur?.from || activeId">
      <template v-if="!isStaticReal() && isDraft && draft" #banner>
        <DraftBanner :draft="draft" @submit="cr.submit" @discard="draftOnly ? message.info('这条关系只在草稿里，放弃请到变更单处理') : cr.discard()" />
      </template>

      <template #switcher>
        <EntitySwitcher
          :current-name="cur?.name || activeId"
          :active-id="activeId"
          :current-group="cur ? objName(cur.from) : ''"
          :items="switcherItems"
          :loading="linkPage.loading.value"
          :total="listTotal"
          :page="lpage"
          :size="listSize"
          :kw="kw"
          search-placeholder="搜索关系或对象..."
          empty-text="没有匹配的关系类型"
          aria-label="切换关系类型"
          unit="条"
          list-label="查看目录"
          @pick="pick"
          @update:kw="kw = $event"
          @update:page="lpage = $event"
          @update:size="listSize = $event"
          @back-to-list="toCatalog"
        >
          <template #footer>
            <a-button type="primary" size="small" :disabled="readonly" @click="openChange('新建关系类型', true)">新建关系</a-button>
          </template>
        </EntitySwitcher>
      </template>

      <template #status>
        <StatusDot v-if="cur" :tone="statusTone(cur.status)" :text="cur.status" />
      </template>

      <template #actions>
        <a-button v-if="cur && curLinkMode !== 'standard' && curPointerSpec" @click="openPointerTest(curPointerSpec, cur.name)">
          <template #icon><PlayCircleOutlined /></template>
          指针联查测试
        </a-button>
        <a-tooltip v-if="readonly" :title="reason"><a-button disabled>编辑关系</a-button></a-tooltip>
        <a-button v-else-if="!isStaticReal() && !draft && cur" type="primary" @click="openChange(cur.name)">{{ cur.status === '已驳回' ? '重新发起变更' : '发起变更' }}</a-button>
        <a-button v-else-if="!isStaticReal() && draft && !isDraft" type="primary" @click="setView('draft')">继续编辑草稿</a-button>
        <a-tooltip v-else :title="editTip"><a-button type="primary" :disabled="!canEdit" @click="beginEdit">编辑关系</a-button></a-tooltip>
        <ActionMenu :items="moreMenuItems" @select="onMoreSelect" />
      </template>

      <template v-if="cur?.desc" #description>
        <p class="lt-hero-desc">{{ cur.desc }}</p>
      </template>

      <template v-if="rejectedCR || cur" #meta>
        <div v-if="rejectedCR" class="lt-reject">
          <span class="c-error fw-600">{{ rejectedCR.id }} 已驳回：</span>
          <span class="c-2">{{ rejectedCR.reviewer }} · {{ rejectedCR.rejectReason }}</span>
        </div>
        <div v-if="cur" class="lt-fact-bar">
          <span>
            <span class="lt-fact-label">连接方向：</span>
            <ObjRef v-if="canRef(cur.from)" kind="object-type" :id="cur.from">{{ objName(cur.from) }}</ObjRef><template v-else>{{ objName(cur.from) }}</template>
            →
            <ObjRef v-if="canRef(cur.to)" kind="object-type" :id="cur.to">{{ objName(cur.to) }}</ObjRef><template v-else>{{ cur.to ? objName(cur.to) : '未选择' }}</template>
          </span>
          <span><span class="lt-fact-label">关联模式：</span><TypeBadge :text="linkModeLabel(curLinkMode)" /></span>
          <span><span class="lt-fact-label">对应方式：</span><span class="lt-fact-val">{{ cardText(cur.card) }}</span></span>
          <span v-if="cur.owner"><span class="lt-fact-label">负责人：</span><span class="lt-fact-val">{{ cur.owner }}</span></span>
        </div>
      </template>

      <a-alert v-if="deletion.error.value || definitionError" type="error" :message="deletion.error.value || definitionError" show-icon class="lt-inline-alert" />

      <div v-if="!cur" class="lt-empty-pad c-3">正在读取关系定义…</div>

      <!-- 关系定义 -->
      <div v-else-if="tab === 'def' || tab === 'checks'" class="lt-def-pane">
        <section class="lt-section">
          <h3 class="lt-h3">语义与关联定义</h3>
          <dl class="lt-kv-grid">
            <div class="lt-kv-row"><dt>源对象</dt><dd><ObjRef v-if="canRef(cur.from)" kind="object-type" :id="cur.from">{{ objName(cur.from) }}</ObjRef><template v-else>{{ objName(cur.from) }}</template></dd></div>
            <div class="lt-kv-row"><dt>目标对象</dt><dd><template v-if="cur.to"><ObjRef v-if="canRef(cur.to)" kind="object-type" :id="cur.to">{{ objName(cur.to) }}</ObjRef><template v-else>{{ objName(cur.to) }}</template></template><span v-else class="c-error">未选择</span></dd></div>
            <div class="lt-kv-row lt-kv-wide"><dt>关联条件</dt><dd :title="bindingText(cur)">{{ bindingText(cur) }}</dd></div>
            <div v-for="d in DEF_ITEMS" :key="d.k" class="lt-kv-row"><dt>{{ d.k }}</dt><dd :title="d.v">{{ d.v }}</dd></div>
            <div class="lt-kv-row lt-kv-wide"><dt>业务说明</dt><dd :title="cur.desc">{{ cur.desc || '—' }}</dd></div>
          </dl>
        </section>

        <section v-if="curLinkMode !== 'standard' && curPointerSpec" class="lt-section">
          <div class="lt-section-head">
            <h3 class="lt-h3">{{ linkModeLabel(curLinkMode) }}配置</h3>
            <a-button size="small" @click="openPointerTest(curPointerSpec, cur.name)">
              <template #icon><PlayCircleOutlined /></template>
              指针联查测试
            </a-button>
          </div>
          <dl class="lt-kv-grid">
            <div class="lt-kv-row"><dt>目标数据源</dt><dd class="num">{{ curPointerSpec.targetDatasourceCode }}</dd></div>
            <div class="lt-kv-row"><dt>指针类型</dt><dd class="num">{{ curPointerSpec.pointerKind }}</dd></div>
            <div class="lt-kv-row"><dt>源指针字段</dt><dd class="num">{{ curPointerSpec.sourcePointerProp }}{{ curPointerSpec.sourceMultiValue ? ' (多值)' : '' }}</dd></div>
            <div class="lt-kv-row"><dt>指针模板</dt><dd class="num">{{ curPointerSpec.pointerTemplate }}</dd></div>
            <div class="lt-kv-row"><dt>白名单模式</dt><dd class="num">{{ curPointerSpec.allowedPattern }}</dd></div>
            <div class="lt-kv-row"><dt>扇出上限</dt><dd class="num">{{ curPointerSpec.maxTargetsPerQuery ?? 20 }} 目标 / 窗口 {{ curPointerSpec.defaultTimeWindow || '24h' }}</dd></div>
            <div v-if="curPointerSpec.measurements?.length" class="lt-kv-row lt-kv-wide"><dt>测点列表</dt><dd class="num">{{ curPointerSpec.measurements.join('、') }}</dd></div>
            <div v-if="curPointerSpec.extraFilterBindings?.length" class="lt-kv-row lt-kv-wide">
              <dt>附加过滤</dt>
              <dd class="num">{{ curPointerSpec.extraFilterBindings.map(b => `${b.sourceProp} → ${b.targetField}`).join('；') }}</dd>
            </div>
          </dl>
        </section>

        <section v-if="CHECKS?.length" class="lt-section">
          <h3 class="lt-h3">完整性核对</h3>
          <div v-for="c in CHECKS" :key="c.code" class="lt-check-row">
            <span class="lt-row-title">{{ c.name }}</span>
            <StatusDot :tone="c.result === '阻断' ? 'error' : c.result === '警告' ? 'warning' : 'normal'" :text="c.result" />
            <span class="c-2 lt-check-note" :title="c.note">{{ c.note }}</span>
          </div>
        </section>
      </div>

      <!-- 物理映射与质量 -->
      <div v-else-if="tab === 'mapping'" class="lt-def-pane">
        <section class="lt-section">
          <h3 class="lt-h3">物理表关联配置</h3>
          <dl class="lt-kv-grid">
            <div class="lt-kv-row"><dt>关联模式</dt><dd>{{ linkModeLabel(curLinkMode) }}</dd></div>
            <div class="lt-kv-row"><dt>源物理表</dt><dd class="num">{{ objById(cur.from)?.table || '—' }}</dd></div>
            <div class="lt-kv-row"><dt>目标物理表</dt><dd class="num">{{ curLinkMode !== 'standard' && curPointerSpec ? `${curPointerSpec.targetDatasourceCode} · ${curPointerSpec.pointerTemplate}` : (objById(cur.to)?.table || '—') }}</dd></div>
            <div class="lt-kv-row"><dt>连接方式</dt><dd>{{ curLinkMode !== 'standard' ? '两阶段运行时动态指针解析（禁止全量镜像）' : cur.via ? `经中间表 ${cur.via}` : cur.nullable ? '左连接（允许源端不关联目标）' : '内连接（必填关联）' }}</dd></div>
            <div class="lt-kv-row lt-kv-wide"><dt>连接表达式</dt><dd class="num" :title="cur.join">{{ cur.join || '—' }}</dd></div>
          </dl>
        </section>

        <section v-if="cur.quality" class="lt-section">
          <div class="lt-section-head">
            <h3 class="lt-h3">关联质量观察</h3>
            <span class="c-3 t-13">最近检查：{{ cur.quality.checkedAt }}</span>
          </div>
          <dl class="lt-kv-grid">
            <div class="lt-kv-row"><dt>关联命中率</dt><dd class="num" :class="{ 'c-warning': hitWarn(cur.quality.hit) }">{{ cur.quality.hit }}%</dd></div>
            <div class="lt-kv-row"><dt>未命中源记录</dt><dd class="num" :class="{ 'c-warning': cur.quality.orphans && hitWarn(cur.quality.hit) }">{{ fmtInt(cur.quality.orphans) }}</dd></div>
            <div class="lt-kv-row"><dt>关联键为空</dt><dd class="num">{{ fmtInt(cur.quality.nulls) }}</dd></div>
            <div class="lt-kv-row"><dt>重复匹配</dt><dd class="num" :class="{ 'c-error': cur.quality.dup }">{{ fmtInt(cur.quality.dup) }}</dd></div>
            <div v-if="cur.quality.note" class="lt-kv-row lt-kv-wide"><dt>备注</dt><dd>{{ cur.quality.note }}</dd></div>
          </dl>
          <template v-if="orphanRows.length">
            <h4 class="lt-h4">未命中记录抽样</h4>
            <div ref="orphanViewport" class="lt-table-viewport">
              <a-table :columns="fitColumns(orphanCols)" :data-source="visibleOrphans" :pagination="false" size="small" table-layout="fixed" row-key="key">
                <template #bodyCell="{ column, record }"><span v-if="column.key === 'count'" class="num">{{ fmtInt(record.count) }}</span></template>
              </a-table>
            </div>
            <AppPagination v-model:page="orphanPage" v-model:size="orphanSize" :total="orphanRows.length" unit="条" :empty="false" />
          </template>
        </section>
      </div>

      <!-- 问数路径 -->
      <div v-else-if="tab === 'paths'" class="lt-def-pane">
        <template v-if="curGroups.length">
          <section class="lt-section">
            <h3 class="lt-h3">多路径选择规则</h3>
            <div ref="pathViewport" class="lt-table-viewport">
              <a-table :columns="fitColumns(pathColumns)" :data-source="visiblePaths" :pagination="false" table-layout="fixed" size="middle" row-key="key" :row-class-name="pathRowClassName" />
            </div>
            <AppPagination v-model:page="pathPage" v-model:size="pathSize" :total="resolvedPaths.length" unit="条" :empty="false" />
          </section>
          <section v-if="resolvedExamples.length" class="lt-section">
            <h3 class="lt-h3">解析示例</h3>
            <a-table :columns="fitColumns(exampleColumns)" :data-source="resolvedExamples" :pagination="false" table-layout="fixed" size="small" row-key="key" />
          </section>
        </template>
        <section v-else class="lt-section">
          <h3 class="lt-h3">单路径遍历语义</h3>
          <dl class="lt-kv-grid">
            <div class="lt-kv-row lt-kv-wide"><dt>正向遍历</dt><dd>{{ objName(cur.from) }} — {{ cur.name }} → {{ objName(cur.to) }}（{{ cardText(cur.card) }}）</dd></div>
            <div class="lt-kv-row lt-kv-wide"><dt>反向遍历</dt><dd>{{ objName(cur.to) }} — {{ cur.reverse || '未命名反向' }} → {{ objName(cur.from) }}</dd></div>
            <div class="lt-kv-row lt-kv-wide"><dt>查询说明</dt><dd>{{ cur.desc || '—' }}</dd></div>
          </dl>
        </section>
      </div>

      <!-- 使用情况 -->
      <div v-else-if="tab === 'usage'" class="lt-tab-pane">
        <a-alert v-if="usagePage.error.value" type="error" :message="usagePage.error.value" show-icon class="lt-inline-alert" />
        <div ref="usageViewport" class="paged-scroll">
          <a-table :columns="fitColumns(usageCols)" :data-source="isStaticReal() ? usagePage.items.value : cur.usage.slice((up - 1) * usageSize, up * usageSize)" :loading="usagePage.loading.value" :pagination="false" size="middle" table-layout="fixed" row-key="name">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'name'">
                <ObjRef v-if="record.hover" :kind="record.hover.kind" :id="record.hover.id">{{ record.name }}</ObjRef>
                <span v-else class="c-1">{{ record.name }}</span>
              </template>
            </template>
          </a-table>
        </div>
      </div>

      <template v-if="cur && tab === 'usage'" #footer>
        <AppPagination v-model:page="up" v-model:size="usageSize" :total="isStaticReal() ? usagePage.total.value : cur.usage.length" unit="条" :empty="false" />
      </template>
    </DetailPage>

    <StartChangeModal v-model:open="changeOpen" :target-name="pendingNewCr && creating ? `${changeTarget}（重试保留草稿 ${pendingNewCr}）` : changeTarget" :title-placeholder="creating ? '例如：会员持有储值卡' : undefined" @ok="start" />
  </StaticGate>
</template>

<style scoped>
.lt-src-sel { width: 150px; }
.lt-st-sel { width: 120px; }
.lt-search-input { width: 220px; }
.lt-row-title { color: var(--text-1); font-weight: 500; }
.lt-hero-desc { margin: 0 0 0 48px; color: var(--text-2); font-size: var(--font-body); line-height: 1.6; }
:deep(.lt-click-row) { cursor: pointer; }
.lt-inline-alert { margin: 12px 24px 0; }
.lt-alert { margin-bottom: 8px; }
.lt-empty-pad { padding: 20px 24px; }
.lt-reject { display: flex; flex-wrap: wrap; gap: 6px; padding: 6px 0; font-size: var(--font-secondary); }
.lt-fact-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 24px; padding: 2px 0; }
.lt-fact-label { color: var(--text-3); }
.lt-fact-val { color: var(--text-2); }
.lt-def-pane { max-width: 1040px; padding: 16px 24px 36px; display: flex; flex-direction: column; gap: 16px; }
.lt-sub-wrap { padding: 4px 2px 12px; display: flex; flex-direction: column; gap: 16px; }
.lt-section { padding: 10px 0 20px; border-bottom: 1px solid var(--line-subtle, var(--g4)); display: flex; flex-direction: column; gap: 12px; }
.lt-section:last-child { border-bottom: 0; }
.lt-section-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.lt-h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); }
.lt-h4 { margin: 8px 0 0; font-size: var(--font-body); font-weight: 600; color: var(--text-1); }
.lt-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 24px; }
.lt-grid-wide { grid-column: 1 / -1; }
.lt-form :deep(.ant-form-item) { margin-bottom: 14px; }
.lt-ai-bar { display: inline-flex; align-items: center; gap: 6px; }
.lt-suggestion-bar { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 8px 12px; border: var(--border); border-radius: var(--radius-panel); background: var(--surface-subtle, var(--g2)); font-size: var(--font-secondary); }
.lt-form-err { margin: 0; color: var(--error); font-size: var(--font-secondary); }
.lt-kv-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 36px; margin: 0; }
.lt-kv-row { display: grid; grid-template-columns: 104px minmax(0, 1fr); align-items: baseline; column-gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.lt-kv-wide { grid-column: 1 / -1; }
.lt-kv-row dt { margin: 0; color: var(--text-3); }
.lt-kv-row dd { margin: 0; min-width: 0; color: var(--text-1); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.lt-check-row { display: grid; grid-template-columns: 112px 76px minmax(0, 1fr); align-items: baseline; gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.lt-check-note { font-size: var(--font-secondary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.lt-tab-pane { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.lt-tab-pane :deep(.ant-table-wrapper) { padding: 0 12px; }
.lt-table-viewport :deep(.ant-table-cell), .lt-tab-pane :deep(.ant-table-cell) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.lt-table-viewport :deep(.lt-current-path > td) { background: var(--brand-bg); }
.lt-graph-wrap { flex: 1; min-height: 480px; display: flex; flex-direction: column; }
.lt-graph { flex: 1; min-height: 420px; position: relative; overflow: hidden; }
.lt-svg { position: absolute; inset: 0; display: block; }
.lt-sp { flex: 1; }
.lt-hit { fill: none; stroke: transparent; stroke-width: 14; cursor: pointer; }
.lt-line { fill: none; stroke: var(--g8); stroke-width: 1.5; pointer-events: none; }
.lt-line.hov { stroke: var(--g10); }
.lt-line.dash { stroke-dasharray: 5 4; }
.lt-line.sel { stroke: var(--brand); stroke-width: 2; }
.lt-elabel { fill: var(--g9); paint-order: stroke; stroke: var(--g1); stroke-width: 4px; pointer-events: none; }
.lt-node rect { fill: var(--g1); stroke: var(--g7); }
.lt-node text { fill: var(--g10); pointer-events: none; }
.lt-node.link { cursor: pointer; }
.lt-node.link:hover rect { stroke: var(--g9); }
.lt-edge:focus-visible, .lt-node:focus-visible { outline: none; }
.lt-edge:focus-visible .lt-line { stroke: var(--brand); stroke-width: 2.5; }
.lt-node:focus-visible rect { stroke: var(--brand); stroke-width: 2; }
.lt-node.draft rect { stroke-dasharray: 4 3; }
.lt-node.end rect { stroke: var(--brand); fill: var(--brand-bg); }
.lt-node.end text { fill: var(--brand); }
.lt-sel-label rect { fill: var(--g1); stroke: var(--brand); }
.lt-sel-label text { fill: var(--brand); }
.lt-gfoot { display: flex; align-items: center; gap: 12px; height: 48px; padding: 0 24px; border-top: var(--border); flex: none; }
.lt-mode-radios { display: flex; flex-wrap: wrap; }
.lt-ptr-box { padding: 14px 16px; border: 1px solid var(--divider-subtle); border-radius: var(--radius); background: var(--surface-subtle); }
.lt-full { width: 100%; }
.lt-chip-list { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
.lt-kv-list { display: flex; flex-direction: column; gap: 6px; margin-bottom: 6px; }
.lt-inline-row { display: flex; align-items: center; gap: 8px; }
.lt-flex { flex: 1; min-width: 0; }
.lt-w180 { width: 180px; }
.lt-w140 { width: 140px; }
.lt-w120 { width: 120px; }
.lt-ptr-summary { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 14px; margin-bottom: 12px; color: var(--text-2); }
.lt-ptr-test-sec { padding: 14px; border: 1px solid var(--divider-subtle); border-radius: var(--radius); background: var(--surface-subtle); margin-bottom: 14px; }
.lt-ptr-test-title { font-size: var(--font-body); font-weight: 600; color: var(--text-1); margin-bottom: 10px; }
.lt-val-list { display: flex; flex-direction: column; gap: 6px; margin-top: 8px; }
.lt-val-row { display: flex; align-items: center; gap: 8px; padding: 6px 10px; border-radius: var(--radius); background: var(--surface-panel); border: var(--border); font-size: var(--fs-12); }
.lt-resolve-box { margin-top: 12px; }
.lt-pre { margin: 0; padding: 10px 12px; max-height: 280px; overflow: auto; background: var(--surface-panel); border: var(--border); border-radius: var(--radius); font-size: var(--fs-12); color: var(--text-1); white-space: pre-wrap; overflow-wrap: anywhere; }
.ui-mb-8 { margin-bottom: 8px; }
.ui-mt-12 { margin-top: 12px; }
@media (max-width: 900px) {
  .lt-def-pane, .lt-sub-wrap { padding: 12px 16px 28px; }
  .lt-grid, .lt-kv-grid { grid-template-columns: minmax(0, 1fr); }
}
</style>
