<script setup lang="ts">
/**
 * 数据连接：左侧数据源列表（simple 分页），右侧详情（连接参数 / 库表 / 同步计划）。
 * URL：?ds=DS-001&tab=params|tables|sync&form=new|edit，刷新可还原。
 * 新建 / 编辑在抽屉表单里（达梦显示兼容模式，金仓显示 database_mode，ERP 显示系统和应用 ID）；删除走 ConfirmActionModal。
 * 历史版本只读（useReadonly）；表单有未保存修改时，关闭抽屉或离开页面要确认（useUnsavedGuard）。
 * 开关 data 切到真接口时只显示数据库结果；失败保留真实模式并提示，不切演示分支。
 */
import { computed, reactive, ref, watch, onScopeDispose } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import AppPagination from '@/components/AppPagination.vue';
import CatalogPage from '@/components/layout/CatalogPage.vue';
import DetailPage from '@/components/layout/DetailPage.vue';
import EntitySwitcher, { type EntitySwitcherItem } from '@/components/layout/EntitySwitcher.vue';
import FormModal from '@/components/layout/FormModal.vue';
import StatusDot, { type StatusTone } from '@/components/StatusDot.vue';
import TypeBadge from '@/components/TypeBadge.vue';
import Disclosure from '@/components/Disclosure.vue';
import { fitColumns } from '@/tableColumns';
import { formatDateTime } from '@/utils/dateTime';
import ObjectMappingModal from '@/pages/ontology/parts/ObjectMappingModal.vue';
import GovernedBindingModal from './GovernedBindingModal.vue';
import MirrorHistoryDrawer from './MirrorHistoryDrawer.vue';
import ExternalReadBindingModal from './ExternalReadBindingModal.vue';
import CdcEventMappingModal from './CdcEventMappingModal.vue';
import SourceSyncPanel from './SourceSyncPanel.vue';
import { fetchDatasourceMappings, type DatasourceMapping } from '@/api/objectImport';
import { useConfirmStore } from '@/stores/confirm';
import { useAuthStore } from '@/stores/auth';
import { useReadonly } from '@/composables/useReadonly';
import { usePolling } from '@/composables/usePolling';
import { useUnsavedGuard, confirmDiscard } from '@/composables/useUnsavedGuard';
import { DEFAULT_PAGE_SIZE } from '@/composables/useAdaptivePageSize';
import { paginate, fmtInt, EMPTY } from '@/mock';
import {
  DATASOURCES, DS_TYPES, DS_DEFAULT_PORT, DM_COMPAT, dsTables,
  type Datasource, type DsType, type DsStatus, type DsTable,
} from '@/mock/datasources';
import { currentApiContext, isApiError } from '@/api/http';
import { currentWorkspace } from '@/api/workspaces';
import { useAppStore } from '@/stores/app';
import {
  isDataReal, queryDatasources, queryDsTables, queryDsRuns, getDatasource, createDatasource, updateDatasource, deleteDatasource,
  testDatasource, testDatasourceParams, listDatasourceSchemas, refreshDatasourceTables, getObjectMirror, listObjectMirrorRuns, getMirrorScheduler, type MirrorRun, type MirrorState, type DatasourceWrite,
  getObjectCdc, probeObjectCdc, planObjectCdc, installObjectCdc, enableObjectCdc, pauseObjectCdc, resumeObjectCdc, consumeObjectCdcOnce, type CdcState, type CdcProbe, type CdcPlan,
  getDatasourceMeta, type DatasourceMeta,
} from '@/api/datasources';
import {
  introspectIoTDB,
  queryIoTDBTimeSeries,
  type IoTDBTsdbConfig,
  type IoTDBQueryResult,
} from '@/api/connectors';
import { RadarChartOutlined, PlayCircleOutlined } from '@ant-design/icons-vue';

type AnyDsType = DsType | 'Apache IoTDB';
type AnyDatasource = Omit<Datasource, 'type'> & {
  type: AnyDsType;
  tsdbConfig?: IoTDBTsdbConfig | null;
};
const IOTDB_TYPE: AnyDsType = 'Apache IoTDB';
const ALL_DS_TYPES: AnyDsType[] = [...DS_TYPES, IOTDB_TYPE];
const ALL_DEFAULT_PORTS: Record<string, number> = { ...DS_DEFAULT_PORT, [IOTDB_TYPE]: 18080 };
const isIoTDB = (d?: { type?: string } | null) => d?.type === IOTDB_TYPE;

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();
const app = useAppStore();
const workersPaused = computed(() => app.workspace?.workersPaused === true);
const q = (k: string) => (typeof route.query[k] === 'string' ? (route.query[k] as string) : '');
const setQuery = (patch: Record<string, string | undefined>) =>
  router.replace({ query: { ...route.query, ...patch } });

const { readonly, reason } = useReadonly();
const real = ref(isDataReal());
const list = ref<AnyDatasource[]>(real.value ? [] : DATASOURCES.map((d) => ({ ...d })));
const contextKey = () => JSON.stringify(currentApiContext());
const connectorMeta = ref<DatasourceMeta | null>(null), metaError = ref(''), metaLoading = ref(false);
let metaSeq = 0;
const metadataReady = computed(() => !real.value || !!connectorMeta.value);
const supportedTypes = computed<AnyDsType[]>(() => {
  if (!real.value) return ALL_DS_TYPES;
  const fromMeta = (connectorMeta.value?.types ?? []) as AnyDsType[];
  return fromMeta.length && !fromMeta.includes(IOTDB_TYPE) ? [...fromMeta, IOTDB_TYPE] : fromMeta;
});
const defaultPorts = computed<Record<string, number>>(() => ({
  ...ALL_DEFAULT_PORTS,
  ...(real.value ? connectorMeta.value?.defaultPort ?? {} : {}),
}));
const dmModes = computed(() => real.value ? connectorMeta.value?.dmCompat ?? [] : DM_COMPAT);
function supportsType(value: AnyDsType) { return supportedTypes.value.includes(value); }
function unavailableType(value: AnyDsType) { return !ALL_DS_TYPES.includes(value) || metadataReady.value && !supportsType(value); }
async function loadConnectorMeta() {
  const request = ++metaSeq, key = contextKey();
  connectorMeta.value = null; metaError.value = '';
  if (!real.value) return;
  metaLoading.value = true;
  try {
    const value = await getDatasourceMeta();
    if (request === metaSeq && key === contextKey()) connectorMeta.value = value;
  } catch (e) {
    if (request === metaSeq && key === contextKey()) metaError.value = e instanceof Error ? e.message : '连接类型加载失败';
  } finally { if (request === metaSeq) metaLoading.value = false; }
}
watch([contextKey, real], loadConnectorMeta, { immediate: true });
onScopeDispose(() => { metaSeq++; });
let listSeq = 0;
const apiFail = (what: string, e: unknown) => {
  console.error(`[api] 数据连接：${what}失败`, e);
  message.error(`${what}失败：${isApiError(e) ? e.message || e.code : e instanceof Error ? e.message : '未知错误'}`);
};

// ---------- 数据连接列表（full 分页，默认 20，可切换 20 / 50 / 100） ----------
const listSize = ref(DEFAULT_PAGE_SIZE);
const listTotal = ref(0), listContext = ref(''), listLoading = ref(false);
const kw = ref('');
const type = ref<'全部' | AnyDsType>('全部');
const listPage = ref(1);
watch([kw, type, listSize], () => { listPage.value = 1; }, { flush: 'sync' });
const filtered = computed(() => list.value.filter((d) =>
  (type.value === '全部' || d.type === type.value) &&
  (!kw.value || d.name.includes(kw.value) || d.host.includes(kw.value) || d.database.toLowerCase().includes(kw.value.toLowerCase()))));
const listPaged = computed(() => real.value ? { items: listContext.value === contextKey() ? list.value : [], total: listContext.value === contextKey() ? listTotal.value : 0 } : paginate(filtered.value, { page: listPage.value, size: listSize.value }));
async function loadSources() {
  const n = ++listSeq, key = contextKey();
  if (!real.value) return;
  if (listContext.value !== key) { list.value = []; listTotal.value = 0; listContext.value = key; }
  listLoading.value = true;
  try { const result = await queryDatasources({ page: listPage.value, size: listSize.value, kw: kw.value || undefined, type: type.value as '全部' | DsType });
    if (n !== listSeq || key !== contextKey()) return;
    list.value = result.items as AnyDatasource[]; listTotal.value = result.total;
    if (result.page !== listPage.value) listPage.value = result.page;
  } catch (e) { if (n === listSeq && key === contextKey()) apiFail('加载数据连接', e); }
  finally { if (n === listSeq && key === contextKey()) listLoading.value = false; }
}
watch([contextKey, listPage, listSize, kw, type], loadSources, { immediate: true });

const selectedId = computed(() => q('ds') || (listContext.value === contextKey() ? list.value[0]?.id : ''));
const detail = ref<{ key: string; id: string; item: AnyDatasource }>();
const selected = computed(() => real.value ? detail.value?.key === contextKey() && detail.value.id === selectedId.value ? detail.value.item : null : list.value.find((d) => d.id === q('ds')) ?? filtered.value[0] ?? null);
let detailSeq = 0;
watch([contextKey, selectedId], async ([key, id]) => {
  const n = ++detailSeq; detail.value = undefined;
  if (!real.value || !id) return;
  try { const item = await getDatasource(id) as AnyDatasource; if (n === detailSeq && key === contextKey() && id === selectedId.value) detail.value = { key, id, item }; }
  catch (e) { if (n === detailSeq && key === contextKey()) apiFail('加载连接详情', e); }
}, { immediate: true });
// 选中项不在当前页时，翻到它所在的页
watch(() => q('ds'), (id) => {
  if (real.value) return;
  const i = filtered.value.findIndex((d) => d.id === id);
  if (i >= 0) listPage.value = Math.floor(i / listSize.value) + 1;
}, { immediate: true });
const externalMirrorSource = (d?: AnyDatasource | null) =>
  !!d && (['达梦 DM8', 'MySQL'].includes(d.type) || (d.type === 'PostgreSQL' && d.isExternal === true));
const tab = computed<string>({
  get: () => {
    const kind = selected.value?.type;
    if (kind && supportsType(kind) && q('tab') === 'tables') return 'tables';
    return kind && supportsType(kind) && externalMirrorSource(selected.value) && q('tab') === 'sync' ? 'sync' : 'params';
  },
  set: (v: string) => setQuery({ tab: v === 'params' ? undefined : v }),
});
watch([() => selected.value?.id, () => q('tab'), metadataReady], () => {
  if (selected.value && metadataReady.value && q('tab') && tab.value !== q('tab')) void setQuery({ tab: undefined });
});
const select = (id: string) => setQuery({ ds: id, mode: undefined });
const listMode = computed(() => q('mode') === 'list');
const openFromCatalog = (id: string) => guard(() => setQuery({ ds: id, mode: undefined }));
function closeCdcSub() {
  if (cdcEventMappingOpen.value) { cdcEventMappingOpen.value = false; return; }
  cdcDetail.value = '';
  cdcSqlOpen.value = false;
}

const connTone = (d: AnyDatasource): StatusTone => unavailableType(d.type) ? 'draft' : d.status === '异常' ? 'error' : d.status === '正常' ? 'normal' : 'warning';
const tableRowKey = (r: { schema: string; name: string }) => `${r.schema}.${r.name}`;
const switcherItems = computed<EntitySwitcherItem[]>(() =>
  list.value.map((d) => ({
    id: d.id,
    name: d.name,
    group: d.type,
    countText: d.host,
    statusText: unavailableType(d.type) ? '未支持' : d.status,
    statusTone: connTone(d),
  })),
);
const detailTabs = computed(() => {
  if (!selected.value) return [];
  const items = [{ key: 'params', label: '连接参数' }];
  if (supportsType(selected.value.type)) {
    items.push({ key: 'tables', label: isIoTDB(selected.value) ? '时序探查' : nativeSource.value ? '索引' : '库表' });
  }
  if (real.value && supportsType(selected.value.type) && externalMirrorSource(selected.value)) {
    items.push({ key: 'sync', label: '同步计划' });
  }
  return items;
});
const catalogCols = fitColumns([
  { title: '连接编号', dataIndex: 'id', key: 'id', width: 96, ellipsis: true },
  { title: '数据源名称', key: 'name', width: 172, ellipsis: true },
  { title: '类型', key: 'type', width: 158, ellipsis: true },
  { title: '主机与数据库', key: 'addr', width: 204, ellipsis: true },
  { title: '映射对象', key: 'objects', width: 156, ellipsis: true },
  { title: '负责人', dataIndex: 'owner', key: 'owner', width: 84, ellipsis: true },
  { title: '最近测试', key: 'lastTest', width: 186, ellipsis: true },
  { title: '状态', key: 'status', width: 112 },
]);
const catalogRowProps = (d: AnyDatasource) => ({
  onClick: () => { void openFromCatalog(d.id); },
});
const nativeSource = computed(() => selected.value?.type === 'Elasticsearch');
const externalType = computed(() => externalMirrorSource(selected.value) || selected.value?.type === 'Elasticsearch');

// ---------- 详情：连接参数 ----------
const jdbc = (d: AnyDatasource) => {
  if (d.type === IOTDB_TYPE) {
    const cfg = d.tsdbConfig;
    const isTable = cfg?.iotdbModel === 'table';
    return `${d.ssl ? 'https' : 'http'}://${d.host}:${d.port}${isTable ? '/rest/table/v1/query' : '/rest/v2/query'}`;
  }
  return ({
    PostgreSQL: `jdbc:postgresql://${d.host}:${d.port}/${d.database}`,
    '达梦 DM8': `jdbc:dm://${d.host}:${d.port}${d.database ? `?schema=${encodeURIComponent(d.database)}` : ''}`,
    '人大金仓 KingbaseES': `jdbc:kingbase8://${d.host}:${d.port}/${d.database}`,
    MySQL: `jdbc:mysql://${d.host}:${d.port}/${d.database}?useSSL=${d.ssl}`,
    ERP: `https://${d.host}/openapi/${d.database.toLowerCase()}`,
    Elasticsearch: `${d.ssl ? 'https' : 'http'}://${d.host}:${d.port}`,
  } as Record<string, string>)[d.type] ?? '';
};

// ---------- 详情：库表（full 分页，默认 20，可切换 20 / 50 / 100） ----------
const tableSize = ref(DEFAULT_PAGE_SIZE);
const tablePage = ref(1);
const tableKw = ref('');
watch([() => selected.value?.id, tableKw, tableSize], () => { tablePage.value = 1; }, { flush: 'sync' });
const realTables = ref<{ id: string; key: string; items: DsTable[]; total: number } | null>(null);
const tableLoading = ref(false);
const mappings = ref<DatasourceMapping[]>([]);
const mappingError = ref(''), mappingOpen = ref(false), mappingTable = ref<DsTable>();
const governedOpen = ref(false), governedObject = ref('');
watch([() => selected.value?.id, contextKey], () => { governedOpen.value = false; governedObject.value = ''; });
function mappedObjects(table: DsTable) { return mappings.value.filter((m) => m.schema === table.schema && m.table === table.name); }
function editMapping(table: DsTable) { if (!real.value || readonly.value) return; mappingTable.value = table; mappingOpen.value = true; }
let tableSeq = 0;
async function loadTables() {
  const n = ++tableSeq, id = selected.value?.id, key = contextKey();
  if (!real.value || !id || tab.value !== 'tables' || !selected.value || !supportsType(selected.value.type) || isIoTDB(selected.value)) return;
  if (realTables.value?.key !== key || realTables.value.id !== id) realTables.value = { id, key, items: [], total: 0 };
  tableLoading.value = true;
  try { const result = await queryDsTables(id, { page: tablePage.value, size: tableSize.value, kw: tableKw.value || undefined });
    if (n !== tableSeq || key !== contextKey() || selected.value?.id !== id) return;
    realTables.value = { id, key, items: result.items, total: result.total };
    if (result.page !== tablePage.value) tablePage.value = result.page;
  } catch (e) { if (n === tableSeq && key === contextKey()) apiFail('加载库表', e); }
  finally { if (n === tableSeq && key === contextKey()) tableLoading.value = false; }
}
watch([() => selected.value?.id, contextKey, tab, tablePage, tableSize, tableKw], loadTables, { immediate: true });
let mappingSeq = 0;
async function loadMappings() {
  const n = ++mappingSeq, key = contextKey(), id = selected.value?.id; mappings.value = []; mappingError.value = '';
  if (!real.value || !id || tab.value !== 'tables' || !selected.value || !supportsType(selected.value.type)) return;
  try { const rows = await fetchDatasourceMappings(id); if (n === mappingSeq && key === contextKey()) mappings.value = rows; }
  catch (e) { if (n === mappingSeq && key === contextKey()) mappingError.value = `映射加载失败：${e instanceof Error ? e.message : String(e)}`; }
}
watch([() => selected.value?.id, contextKey, tab], () => { mappingOpen.value = false; void loadMappings(); }, { immediate: true });
const tableSource = (d: AnyDatasource): DsTable[] => !real.value ? (isIoTDB(d) ? [] : dsTables(d as Datasource)) : realTables.value?.id === d.id && realTables.value.key === contextKey() ? realTables.value.items : [];
const tables = computed(() => (selected.value ? tableSource(selected.value) : []).filter((t) => real.value || !tableKw.value || t.name.toLowerCase().includes(tableKw.value.toLowerCase()) || t.comment.includes(tableKw.value)));
const tableTotal = computed(() => real.value ? realTables.value?.key === contextKey() && realTables.value.id === selected.value?.id ? realTables.value.total : 0 : tables.value.length);
const tablesPaged = computed(() => real.value ? { items: tables.value, total: tableTotal.value } : paginate(tables.value, { page: tablePage.value, size: tableSize.value }));
const runPage = ref(1), runTotal = ref(0), realRuns = ref<Datasource['runs']>([]);
const runsKey = () => JSON.stringify([contextKey(), selected.value?.id]);
const loadedRunsKey = ref(''); let runSeq = 0;
watch([runsKey, runPage, tab], async () => {
  const n = ++runSeq, key = runsKey(), id = selected.value?.id;
  if (loadedRunsKey.value !== key) { runTotal.value = 0; realRuns.value = []; loadedRunsKey.value = key; }
  if (!real.value || !id || tab.value !== 'sync' || externalMirrorSource(selected.value)) return;
  try { const result = await queryDsRuns(id, runPage.value, 10); if (n !== runSeq || key !== runsKey()) return;
    realRuns.value = result.items; runTotal.value = result.total; if (runPage.value !== result.page) runPage.value = result.page;
  } catch (e) { if (n === runSeq && key === runsKey()) apiFail('加载同步记录', e); }
});
watch(runsKey, () => { runPage.value = 1; });
const syncRuns = computed(() => real.value ? loadedRunsKey.value === runsKey() ? realRuns.value : [] : selected.value?.runs ?? []);

const tableCols = computed(() => fitColumns([
  { title: 'Schema', dataIndex: 'schema', key: 'schema', width: 110 },
  { title: nativeSource.value ? '索引名' : '表名', dataIndex: 'name', key: 'name', width: 200, ellipsis: true },
  { title: '说明', dataIndex: 'comment', key: 'comment', width: 140, ellipsis: true },
  { title: nativeSource.value ? '文档数' : '行数', key: 'rows', width: 120, align: 'right' as const },
  { title: '字段数', dataIndex: 'cols', key: 'cols', width: 80, align: 'right' as const },
  { title: '映射对象类型', key: 'objectType', width: 220, ellipsis: true },
  { title: '配置', key: 'mappingActions', width: 90 },
  { title: '最近更新', key: 'updatedAt', width: 150 },
].filter(column => !nativeSource.value || column.key !== 'schema')).map(column => ({ ...column, ellipsis: true })));

const schemaOpen = ref(false), schemaBusy = ref(false), schemas = ref<string[]>([]), chosenSchemas = ref<string[]>([]), schemaTarget = ref('');
async function openSchemas() {
  const id = selected.value?.id, ctx = contextKey();
  if (!id || schemaBusy.value) return;
  schemaBusy.value = true; schemas.value = []; chosenSchemas.value = []; schemaTarget.value = id;
  try { const result = await listDatasourceSchemas(id); if (ctx !== contextKey() || id !== selected.value?.id) return; schemas.value = result.items; schemaOpen.value = true; }
  catch (e) { if (ctx === contextKey()) apiFail('加载 Schema', e); } finally { schemaBusy.value = false; }
}
async function refreshSchemas() {
  const id = schemaTarget.value, ctx = contextKey();
  if (!id || !chosenSchemas.value.length || schemaBusy.value) return;
  schemaBusy.value = true;
  try { await refreshDatasourceTables(id, chosenSchemas.value); if (ctx !== contextKey() || id !== selected.value?.id) return; schemaOpen.value = false; message.success('所选 Schema 的库表目录已更新；字段在导入时读取'); await loadTables(); }
  catch (e) { if (ctx === contextKey()) apiFail('更新库表目录', e); } finally { schemaBusy.value = false; }
}
watch(contextKey, () => { schemaOpen.value = false; });
async function refreshIndices() {
  const id = selected.value?.id, key = contextKey();
  if (!real.value || !nativeSource.value || !id || readonly.value || schemaBusy.value) return;
  schemaBusy.value = true;
  try { await refreshDatasourceTables(id); if (key !== contextKey() || id !== selected.value?.id) return; message.success('索引目录已更新'); await loadTables(); }
  catch (e) { if (key === contextKey()) apiFail('更新索引目录', e); }
  finally { schemaBusy.value = false; }
}

const syncPanel = ref<InstanceType<typeof SourceSyncPanel>>();
const cdcName = ref('');
async function onBindingSaved() { await loadMappings(); await syncPanel.value?.refresh(); }
const cdcStates = ref<Record<string, CdcState>>({});
const cdcErrors = ref<Record<string, string>>({});
const cdcBusy = ref(''), cdcDetail = ref(''), cdcSqlOpen = ref(false);
const cdcProbes = ref<Record<string, CdcProbe>>({});
const cdcPlan = ref<CdcPlan>(), cdcPlanVersion = ref(0);
const cdcPhase: Record<string, string> = { not_installed: '未安装捕获', installed: '已安装，待启用', snapshot: '初始同步中', catching_up: '追赶增量', streaming: '持续同步中', paused: '已暂停消费', reconnecting: '正在重连', failed: '同步失败' };
const cdcCurrent = computed(() => cdcStates.value[cdcDetail.value]);
const cdcBinlog = computed(() => selected.value?.type === 'MySQL');
const mysqlServerId = ref(160081);
const cdcEventMappingOpen = ref(false);
const cdcObject = computed(() => cdcDetail.value ? { objectId: cdcDetail.value, name: cdcName.value || cdcDetail.value } : undefined);
let cdcSeq = 0, cdcPending = false, pollingDisposed = false;
async function loadCdc(poll = false) {
  if ((poll && cdcPending) || pollingDisposed) return;
  const n = ++cdcSeq;
  const key = contextKey(), ds = selected.value?.id;
  if (!real.value || !['达梦 DM8', 'MySQL'].includes(selected.value?.type ?? '') || tab.value !== 'sync' || !cdcDetail.value) { cdcPending = false; return; }
  cdcPending = true;
  try {
    const objects = [{ objectId: cdcDetail.value }];
    const results = await Promise.allSettled(objects.map(o => getObjectCdc(o.objectId)));
    if (pollingDisposed || n !== cdcSeq || key !== contextKey() || ds !== selected.value?.id || tab.value !== 'sync') return;
    const states: Record<string, CdcState> = {}, errors: Record<string, string> = {};
    results.forEach((r, i) => { const id = objects[i]!.objectId; if (r.status === 'fulfilled') states[id] = r.value; else errors[id] = isApiError(r.reason) ? r.reason.message : 'CDC 状态暂不可用'; });
    cdcStates.value = states; cdcErrors.value = errors;
  } finally { if (n === cdcSeq) cdcPending = false; }
}
watch([contextKey, () => selected.value?.id, tab], () => { ++cdcSeq; cdcPending = false; cdcBusy.value = ''; cdcStates.value = {}; cdcErrors.value = {}; cdcProbes.value = {}; cdcDetail.value = ''; cdcSqlOpen.value = false; cdcPlan.value = undefined; }, { immediate: true });
const cdcPollingEnabled = computed(
  () => real.value && ['达梦 DM8', 'MySQL'].includes(selected.value?.type ?? '') && tab.value === 'sync' && !!cdcDetail.value,
);
usePolling(() => loadCdc(true), {
  intervalMs: 3000,
  enabled: cdcPollingEnabled,
  immediate: false,
  pauseWhenHidden: true,
  resumeOnVisible: true,
  resetKey: () => `${contextKey()}|${selected.value?.id ?? ''}|${cdcDetail.value}`,
});
async function openCdc(id: string, name = id) {
  const key = contextKey(); cdcName.value = name; cdcDetail.value = id; cdcSqlOpen.value = false; cdcPlan.value = undefined;
  const [, mirror] = await Promise.allSettled([loadCdc(), getObjectMirror(id)]);
  if (key !== contextKey() || cdcDetail.value !== id) return;
  mysqlServerId.value = cdcStates.value[id]?.serverId ?? 160081;
  if (mirror.status === 'fulfilled') mirrorStates.value[id] = mirror.value;
  else { cdcErrors.value[id] = '镜像状态暂不可用，请重新打开 CDC 配置'; cdcDetail.value = ''; apiFail('加载镜像状态', mirror.reason); }
}
async function cdcAction(action: 'probe' | 'plan' | 'install' | 'enable' | 'pause' | 'resume' | 'reinitialize' | 'consume') {
  const id = cdcDetail.value, state = cdcStates.value[id], key = contextKey();
  if (!id || !state || state.supported !== true || cdcBusy.value || (readonly.value && action !== 'probe')) return;
  if (workersPaused.value && ['enable', 'resume', 'reinitialize', 'consume'].includes(action)) { message.warning('当前本体后台任务已暂停，请先启用本体自动化'); return; }
  if (['plan', 'enable', 'resume', 'reinitialize', 'consume'].includes(action) && state.version == null) { message.warning('请先配置读取授权'); return; }
  if (action === 'install' && !cdcPlan.value) return;
  if (['install', 'enable', 'pause', 'reinitialize'].includes(action)) {
    const impact = action === 'install' ? cdcBinlog.value ? '确认复制server-id与授权表；只验证现有binlog，不在源库创建触发器或表。' : '将在源表安装新代次事务触发器及专用日志，记录每次变更的授权字段前后值，增加源事务写入量。历史从安装后开始，旧日志和待确认记录保留。请核对下方 SQL 后安装。' : action === 'pause' ? cdcBinlog.value ? '暂停消费并保留提交游标；日志保留不足时须重建基线。' : '暂停读取和应用增量，源端触发器继续捕获变更，待处理记录将保留。' : action === 'reinitialize' ? '重新执行初始同步，再应用捕获的增量；同步期间读取结果可能尚未完整。' : '先执行初始同步，再持续应用已捕获的增量。';
    if (!await useConfirmStore().ask({ title: action === 'install' ? cdcBinlog.value ? '确认 MySQL binlog 订阅' : '安装事务触发器 CDC' : action === 'pause' ? '暂停 CDC 消费' : action === 'reinitialize' ? '重新初始化 CDC' : '启用 CDC', target: cdcObject.value?.name || id, fields: action === 'install' ? [{ label: '源表', value: `${cdcPlan.value?.capture.schema || ''}.${cdcPlan.value?.capture.table || ''}` }] : undefined, impact, okText: '确认执行' })) return;
    if (key !== contextKey() || id !== cdcDetail.value || readonly.value || cdcStates.value[id]?.supported !== true || (workersPaused.value && action !== 'install' && action !== 'pause')) return;
  }
  cdcBusy.value = action;
  try {
    if (action === 'probe') { const result = await probeObjectCdc(id); if (key === contextKey() && id === cdcDetail.value) cdcProbes.value[id] = result; }
    else if (action === 'plan') { const result = await planObjectCdc(id, state.version!, cdcBinlog.value ? mysqlServerId.value : undefined, !cdcBinlog.value && state.enabled); if (key === contextKey() && id === cdcDetail.value) { cdcPlan.value = result; cdcPlanVersion.value = state.version!; } }
    else if (action === 'install') { await installObjectCdc(id, cdcPlanVersion.value, cdcPlan.value!.planDigest); if (key === contextKey() && id === cdcDetail.value) { cdcPlan.value = undefined; cdcSqlOpen.value = false; } }
    else if (action === 'pause') await pauseObjectCdc(id);
    else if (action === 'resume') await resumeObjectCdc(id, state.version!);
    else if (action === 'consume') await consumeObjectCdcOnce(id, state.version!);
    else await enableObjectCdc(id, state.version!, action === 'reinitialize', mirrorBatch.value);
    if (key === contextKey()) { await loadCdc(); await syncPanel.value?.refresh(); }
  } catch (e) { if (key === contextKey()) apiFail('CDC 操作', e); } finally { if (key === contextKey()) cdcBusy.value = ''; }
}
const cdcRecovery: Record<string, string> = { install: '请检测能力并预览安装 SQL，再确认安装捕获。', enable: '请确认源捕获已安装后启用。', resume: '源连接恢复后，可恢复消费。', reinitialize: '请先核对源表和读取授权，重新预览并安装捕获，再重新初始化。' };
const cdcSql = computed(() => !cdcPlan.value ? '' : Array.isArray(cdcPlan.value.sql) ? cdcPlan.value.sql.join(';\n\n') : cdcPlan.value.sql);
async function prepareCaptureInstall() {
  await cdcAction('pause');
  if (cdcCurrent.value && !cdcCurrent.value.enabled) await cdcAction('plan');
}
const cdcFenceSql = computed(() => cdcPlan.value?.bootstrapFenceSql ? `${cdcPlan.value.bootstrapFenceSql.replace(/;\s*$/, '')};\nCOMMIT;` : '');
function downloadCdcSql() {
  const plan = cdcPlan.value;
  if (!plan) return;
  const statements = Array.isArray(plan.sql) ? plan.sql : [plan.sql];
  const ddl = statements.map(sql => /^\s*CREATE\s+(?:OR\s+REPLACE\s+)?TRIGGER\b/i.test(sql) ? `${sql.trim()}\n/` : `${sql.trim().replace(/;\s*$/, '')};`).join('\n\n');
  const content = `-- DM disql 安装参考脚本：请先核对源表及专用捕获资源。\n-- DDL 可隐式提交，触发器体为完整语句，不可按分号拆分。\n-- DBA 执行后仍需在界面确认安装，由 API 校验资源并记录事务栅栏。\n${ddl}\n\nCOMMIT;\n\n${plan.bootstrapFenceSql ? `-- 以下是独立事务栅栏，不属于 DDL。请在关闭自动提交的事务会话中执行。\n-- NOWAIT 请求源表排他锁；存在未结束事务或缺少 LOCK 权限时失败。\n-- 如取锁失败，请停止执行并处理后重试同一安装计划，不可跳过栅栏启用基线。\n-- 成功取锁后 COMMIT 立即释放锁，不在持锁期间进行初始扫描。\n${cdcFenceSql.value}\n` : ''}`;
  const url = URL.createObjectURL(new Blob([content], { type: 'text/plain;charset=utf-8' }));
  const link = document.createElement('a'); link.href = url; link.download = `cdc-${cdcDetail.value.replace(/[^a-zA-Z0-9_-]/g, '_')}.sql`; link.click(); URL.revokeObjectURL(url);
}
const mirrorStates = ref<Record<string, MirrorState>>({});
const schedulerState = ref<{ active: boolean; lastHeartbeat: string | null; error: string | null } | null>(null);
const mirrorBatch = ref(100);
let schedulerSeq = 0, schedulerPending = false;
async function loadScheduler(poll = false) {
  if ((poll && schedulerPending) || pollingDisposed) return;
  const n = ++schedulerSeq, key = contextKey();
  if (!real.value || tab.value !== 'sync') { schedulerPending = false; return; }
  schedulerPending = true;
  const current = () => !pollingDisposed && n === schedulerSeq && key === contextKey() && tab.value === 'sync';
  try { const state = await getMirrorScheduler(); if (current()) schedulerState.value = state; }
  catch { if (current()) schedulerState.value = { active: false, lastHeartbeat: null, error: '无法获取调度状态' }; }
  finally { if (n === schedulerSeq) schedulerPending = false; }
}
watch([contextKey, tab], () => { schedulerState.value = null; void loadScheduler(); }, { immediate: true });
const schedulerPollingEnabled = computed(() => real.value && tab.value === 'sync');
usePolling(() => loadScheduler(true), {
  intervalMs: 10000,
  enabled: schedulerPollingEnabled,
  immediate: false,
  pauseWhenHidden: true,
  resumeOnVisible: true,
  resetKey: () => `${contextKey()}|${tab.value}`,
});
onScopeDispose(() => { pollingDisposed = true; ++cdcSeq; ++schedulerSeq; });
const mirrorHistory = ref(''), mirrorHistoryPage = ref(1), mirrorHistoryTotal = ref(0), mirrorHistoryRows = ref<MirrorRun[]>([]), mirrorHistoryBusy = ref(false);
const dataHistoryOpen = ref(false);
const mirrorHistoryState = computed(() => mirrorStates.value[mirrorHistory.value]);
watch([contextKey, () => selected.value?.id], () => { mirrorHistory.value = ''; dataHistoryOpen.value = false; });
let mirrorHistorySeq = 0;
watch([mirrorHistory, mirrorHistoryPage, contextKey], async ([id]) => {
  const n = ++mirrorHistorySeq, key = contextKey(); mirrorHistoryRows.value = []; mirrorHistoryTotal.value = 0;
  if (!id) return;
  mirrorHistoryBusy.value = true;
  try { const result = await listObjectMirrorRuns(id, mirrorHistoryPage.value, 10); if (n === mirrorHistorySeq && key === contextKey()) { mirrorHistoryRows.value = result.items; mirrorHistoryTotal.value = result.total; } }
  catch (e) { if (n === mirrorHistorySeq && key === contextKey()) apiFail('加载同步记录', e); }
  finally { if (n === mirrorHistorySeq) mirrorHistoryBusy.value = false; }
});
async function showMirrorHistory(id: string) { const key = contextKey(); mirrorHistoryPage.value = 1; mirrorHistory.value = id; try { const state = await getObjectMirror(id); if (key === contextKey() && mirrorHistory.value === id) mirrorStates.value[id] = state; } catch (e) { if (key === contextKey()) apiFail('加载镜像详情', e); } }
const runLabels: Record<string, string> = { queued: '排队中', running: '同步中', succeeded: '已完成', failed: '失败', cancelled: '已取消' };
const mirrorActive = (state?: MirrorState) => state?.status === 'queued' || state?.status === 'running';
const mirrorNeedsReview = (state?: MirrorState) => !!state && !state.migrationRequired && (state.stale || (state.restartRequired && !state.complete));
const mirrorText = (state?: MirrorState) => !state ? '状态加载中' : state.migrationRequired ? '需升级数据库' : mirrorNeedsReview(state) ? '需核对读取配置' : state.status === 'not_started' ? '未同步' : state.status === 'succeeded' ? state.complete ? state.deletionsAligned === true ? '本轮已完成' : '扫描完成 · 删除待核对' : '尚未完整同步' : `${runLabels[state.status]}${state.complete ? '' : ' · 尚未完整同步'}`;
const mirrorUpgradeMessage = '数据库尚未完成 0048 增量升级，请联系管理员应用该迁移，完成后刷新状态；无需重建或解除源绑定。';
function mirrorTime(value?: string | null) { return value ? formatDateTime(value) : EMPTY; }

// ---------- 测试连接 ----------
const testing = ref(false);
function connectionFailure(detail: string) {
  return /^连接失败[：:]/.test(detail) ? detail : `连接失败：${detail}`;
}
async function testConn(d: AnyDatasource) {
  if (readonly.value || testing.value || !supportsType(d.type)) return;
  const context = contextKey();
  const n = listSeq;
  const current = () => context === contextKey() && n === listSeq;
  testing.value = true;
  if (real.value) {
    try {
      const t = await testDatasource(d.id);
      if (!current()) return;
      const stored = await getDatasource(d.id) as AnyDatasource;
      if (!current()) return;
      Object.assign(d, stored);
      const listed = list.value.find((item) => item.id === d.id);
      if (listed) Object.assign(listed, stored);
      if (t.ok) {
        if (t.msg.includes('库表清单刷新失败')) message.warning(`${t.msg}（连接耗时 ${t.ms} ms）`);
        else message.success(`连接成功，耗时 ${t.ms} ms${t.msg && t.msg !== '连接成功' ? `；${t.msg}` : ''}`);
        // 后台真连成功后重新读取持久库表清单。
        if (selected.value?.id === d.id) await loadTables();
      } else message.error(connectionFailure(t.msg));
    } catch (e) { if (current()) apiFail('测试连接', e); } finally { testing.value = false; }
    return;
  }
  testing.value = false;
  message.warning('真实连接测试未启用');
}

// ---------- 删除 ----------
const confirm = useConfirmStore();
async function remove(d: AnyDatasource) {
  if (readonly.value) return;
  const context = contextKey();
  const n = listSeq;
  const current = () => context === contextKey() && n === listSeq && !readonly.value;
  const ok = await confirm.ask({
    title: '删除数据连接', target: d.name, danger: true, okText: '删除',
    fields: [
      { label: '类型', value: d.type },
      { label: '地址', value: `${d.host}:${d.port} / ${d.database}` },
      { label: '映射的对象类型', value: d.objectTypes.length ? d.objectTypes.join('、') : '无' },
    ],
    impact: d.objectTypes.length
      ? `删除后同步计划停止，${d.objectTypes.join('、')} 的数据不再更新（已同步的数据保留）。`
      : '没有对象类型使用这个连接，删除后同步计划一起删除。',
  });
  if (!ok || !current()) return;
  if (real.value) {
    try { await deleteDatasource(d.id); } catch (e) { if (current()) apiFail('删除', e); return; }
    if (!current()) return;
  }
  list.value = list.value.filter((x) => x.id !== d.id);
  if (real.value) void loadSources();
  setQuery({ ds: undefined, tab: undefined });
  message.success(`已删除：${d.name}`);
}

// ---------- 新建 / 编辑（抽屉表单） ----------
interface Form {
  name: string;
  type: AnyDsType;
  host: string;
  port: number;
  database: string;
  user: string;
  password: string;
  compatMode: string;
  databaseMode: string;
  erpSystem: string;
  appId: string;
  ssl: boolean;
  owner: string;
  mode: Datasource['sync']['mode'];
  cron: string;
  iotdbModel: 'tree' | 'table';
  iotdbTransport: 'rest_v2';
  iotdbTimeColumn: string;
  iotdbMaxPoints: number;
}
const blank = (): Form => ({
  name: '', type: 'PostgreSQL', host: '', port: 5432, database: '', user: '', password: '',
  compatMode: 'Oracle', databaseMode: '', erpSystem: '', appId: '', ssl: true,
  owner: auth.user?.name || auth.user?.account || '', mode: '手动', cron: '-',
  iotdbModel: 'tree', iotdbTransport: 'rest_v2', iotdbTimeColumn: 'time', iotdbMaxPoints: 1000,
});
const form = reactive<Form>(blank());
const formInit = ref('');
const formMode = computed(() => (q('form') === 'new' || q('form') === 'edit' ? q('form') : ''));
const connectionLocked = computed(() => !supportsType(form.type));
const connectionFieldsDisabled = computed(() => connectionLocked.value || readonly.value || saving.value || formTesting.value);
const metadataMaintenance = computed(() => formMode.value === 'edit' && !!selected.value && form.type === selected.value.type
  && (!ALL_DS_TYPES.includes(form.type) || metadataReady.value && connectionLocked.value));
const typeOptions = computed(() => {
  const options: { value: AnyDsType; label: string; disabled?: boolean }[] = supportedTypes.value.map(value => ({ value, label: value }));
  if (formMode.value === 'edit' && selected.value && !supportsType(selected.value.type)) options.unshift({ value: selected.value.type, label: `${selected.value.type}（历史配置）`, disabled: true });
  return options;
});
const formDirty = computed(() => !!formMode.value && JSON.stringify(form) !== formInit.value);
const guard = useUnsavedGuard(formDirty);
const workspaceRole = ref('');
const roleError = ref('');
let roleSeq = 0, roleKey = '', rolePending = false;
function mirrorType(type: AnyDsType = form.type) { return type === '达梦 DM8' || type === 'MySQL'; }
function validCron(value: string) { return value.trim().split(/\s+/).length === 5; }
function effectiveRole() {
  const id = String(currentApiContext().ontologyId ?? '');
  const cached = app.workspace;
  if (cached && String(cached.id) === id) return cached.role;
  if (roleError.value || roleKey !== contextKey()) return '';
  return workspaceRole.value;
}
async function loadWorkspaceRole() {
  const key = contextKey();
  const id = String(currentApiContext().ontologyId ?? '');
  const cached = app.workspace;
  if (cached && String(cached.id) === id) {
    roleSeq++; rolePending = false; roleKey = key; roleError.value = ''; workspaceRole.value = '';
    return;
  }
  if (rolePending && roleKey === key) return;
  const request = ++roleSeq;
  roleKey = key; rolePending = true; roleError.value = ''; workspaceRole.value = '';
  if (!real.value || !id) { if (request === roleSeq) rolePending = false; return; }
  try {
    const value = await currentWorkspace(id);
    if (request !== roleSeq || key !== contextKey() || String(value.id) !== id) return;
    workspaceRole.value = value.role;
  } catch (e) {
    if (request !== roleSeq || key !== contextKey()) return;
    workspaceRole.value = '';
    roleError.value = isApiError(e) ? e.message || e.code : e instanceof Error ? e.message : '无法确认工作空间权限';
  } finally { if (request === roleSeq) rolePending = false; }
}
const mirrorLocked = computed(() => !!roleError.value || effectiveRole() !== 'owner');
const mirrorModeOptions = computed(() => {
  const options: { value: Form['mode']; label: string; disabled?: boolean }[] = [
    { value: '手动', label: '手动' },
    { value: '定时全量', label: '定时全量', disabled: mirrorLocked.value },
    { value: '实时（CDC）', label: '实时（CDC）', disabled: mirrorLocked.value },
  ];
  if (form.mode === '定时增量') options.unshift({ value: '定时增量', label: '定时增量（请改选）', disabled: true });
  return options;
});
const syncModeHelp = computed(() => {
  const parts = [];
  if (form.mode === '定时增量') parts.push('该方式已停用，请改选手动、定时全量或实时（CDC）后再保存');
  if (roleError.value) parts.push(roleError.value);
  return parts.join('；');
});
let hydratingForm = false;
watch([formMode, () => formMode.value === 'edit' ? selected.value?.id : '', contextKey], ([m]) => {
  const d = selected.value;
  const ts = d?.tsdbConfig;
  hydratingForm = true;
  Object.assign(form, m === 'edit' && d ? {
    name: d.name, type: d.type, host: d.host, port: d.port, database: d.database, user: d.user, password: '',
    compatMode: d.compatMode ?? 'Oracle', databaseMode: d.databaseMode ?? '', erpSystem: d.erpSystem ?? '', appId: d.appId ?? '',
    ssl: d.ssl, owner: d.owner, mode: d.sync.mode, cron: d.sync.cron,
    iotdbModel: ts?.iotdbModel === 'table' ? 'table' : 'tree',
    iotdbTransport: 'rest_v2' as const,
    iotdbTimeColumn: ts?.timeColumn || 'time',
    iotdbMaxPoints: Number(ts?.maxPoints) || 1000,
  } : blank());
  formInit.value = JSON.stringify(form);
  hydratingForm = false;
  if (m) void loadWorkspaceRole();
  else { roleSeq++; roleKey = ''; rolePending = false; roleError.value = ''; }
}, { immediate: true });
watch(() => form.iotdbModel, (model, old) => {
  if (hydratingForm || !old || model === old || form.type !== IOTDB_TYPE) return;
  const db = form.database.trim();
  if (model === 'table') {
    if (db.startsWith('root.')) {
      const cleaned = db.slice(5).split('.')[0]?.trim() || '';
      form.database = cleaned && cleaned !== '*' && cleaned !== '**' ? cleaned : 'factory';
    }
  } else if (model === 'tree') {
    if (!db.startsWith('root.')) {
      form.database = db && db !== '*' ? `root.${db}` : 'root.factory';
    }
  }
}, { flush: 'sync' });
watch(() => form.type, (t, old) => {
  const port = defaultPorts.value[t];
  if (old && port && form.port === ALL_DEFAULT_PORTS[old]) form.port = port;
  if (old && formMode.value === 'new' && mirrorType(t)) { if (t === '达梦 DM8') form.ssl = false; form.mode = '手动'; form.cron = '-'; }
  if (old && old !== t) form.password = '';
  if (supportsType(t) && !mirrorType(t)) { form.mode = '手动'; form.cron = '-'; }
  if (t === 'Elasticsearch') { if (formMode.value === 'new') { form.database = '*'; form.ssl = false; } form.mode = '手动'; form.cron = '-'; }
  else if (old === 'Elasticsearch' && formMode.value === 'new' && form.database === '*') form.database = '';
  if (t === IOTDB_TYPE) {
    if (formMode.value === 'new') {
      form.port = 18080;
      form.ssl = false;
      if (!form.database || form.database === '*') form.database = form.iotdbModel === 'table' ? 'factory' : 'root.factory';
    }
    form.mode = '手动';
    form.cron = '-';
  } else if (old === IOTDB_TYPE && formMode.value === 'new' && (form.database === 'root.factory' || form.database === 'root.**')) {
    form.database = '';
  }
});
watch(() => form.mode, (mode) => { if (mirrorType() && mode === '定时全量' && (!form.cron || form.cron === '-')) form.cron = '0 * * * *'; });
const openForm = (m: 'new' | 'edit') => setQuery({ form: m });
const closeForm = async () => { if (saving.value || (formDirty.value && !(await confirmDiscard()))) return; setQuery({ form: undefined }); };
const formTesting = ref(false);
async function formTest() {
  if (readonly.value || saving.value || formTesting.value || connectionLocked.value) return;
  const context = contextKey();
  const n = listSeq;
  const input = JSON.stringify([formMode.value, selected.value?.id, form]);
  const current = () => context === contextKey() && n === listSeq
    && input === JSON.stringify([formMode.value, selected.value?.id, form]);
  if (!form.host) { message.warning('请先填写主机'); return; }
  const saved = formMode.value === 'edit' ? selected.value : undefined;
  const unchanged = !!saved && form.type === saved.type && form.host === saved.host && form.port === saved.port
    && form.database === saved.database && form.user === saved.user && form.ssl === saved.ssl
    && (form.type !== '达梦 DM8' || form.compatMode === (saved.compatMode ?? 'Oracle'))
    && (form.type !== '人大金仓 KingbaseES' || form.databaseMode === (saved.databaseMode ?? 'oracle'))
    && (form.type !== 'ERP' || (form.erpSystem === (saved.erpSystem ?? '') && form.appId === (saved.appId ?? '')))
    && (form.type !== IOTDB_TYPE || (form.iotdbModel === (saved.tsdbConfig?.iotdbModel ?? 'tree') && form.iotdbTransport === (saved.tsdbConfig?.transport ?? 'rest_v2')));
  if (!form.password && !unchanged) { message.warning('请填写密码以测试当前连接参数'); return; }
  formTesting.value = true;
  if (real.value) {
    try {
      const t = !form.password && saved && unchanged ? await testDatasource(saved.id) : await testDatasourceParams(writeBody());
      if (!current()) return;
      if (t.ok) message.success(`连接成功：${form.host}:${form.port}，耗时 ${t.ms} ms`); else message.error(connectionFailure(t.msg));
    } catch (e) { if (current()) apiFail('测试连接', e); } finally { formTesting.value = false; }
    return;
  }
  formTesting.value = false;
  message.warning('真实连接测试未启用');
}
const writeBody = (): DatasourceWrite => {
  const saved = selected.value;
  if (metadataMaintenance.value && saved) return {
    name: form.name, owner: form.owner, type: saved.type as DsType, host: saved.host, port: saved.port, database: saved.database, user: saved.user, password: '',
    compatMode: saved.compatMode, databaseMode: saved.databaseMode, erpSystem: saved.erpSystem, appId: saved.appId, ssl: saved.ssl, mode: saved.sync.mode, cron: saved.sync.cron,
  };
  const payload: DatasourceWrite & { tsdbConfig?: IoTDBTsdbConfig } = {
    name: form.name, type: form.type as DsType, host: form.host, port: form.port, database: form.database, user: form.user, password: form.password,
    compatMode: form.type === '达梦 DM8' ? form.compatMode : undefined,
    ssl: form.ssl, owner: form.owner, mode: mirrorType() ? form.mode : '手动', cron: mirrorType() ? form.cron : '-',
  };
  if (form.type === IOTDB_TYPE) {
    payload.tsdbConfig = {
      iotdbModel: form.iotdbModel,
      transport: form.iotdbTransport,
      rootPrefix: form.database.trim() || (form.iotdbModel === 'table' ? 'factory' : 'root.factory'),
      timeColumn: form.iotdbTimeColumn.trim() || 'time',
      maxPoints: Math.min(2000, Math.max(100, Number(form.iotdbMaxPoints) || 1000)),
      readOnly: true,
    };
  }
  return payload;
};
const saving = ref(false);
async function saveReal() {
  const context = contextKey();
  const n = listSeq;
  const current = () => context === contextKey() && n === listSeq;
  saving.value = true;
  try {
    if (formMode.value === 'edit' && selected.value) {
      const d = await updateDatasource(selected.value.id, writeBody()) as AnyDatasource;
      if (!current()) return;
      list.value = list.value.map((x) => (x.id === d.id ? d : x));
      detail.value = { key: context, id: d.id, item: d };
      void loadSources();
      formInit.value = JSON.stringify(form);
      setQuery({ form: undefined });
      message.success(`已保存：${d.name}`);
    } else {
      const d = await createDatasource(writeBody()) as AnyDatasource;
      if (!current()) return;
      list.value.unshift(d);
      void loadSources();
      formInit.value = JSON.stringify(form);
      setQuery({ form: undefined, ds: d.id });
      message.success(`已创建：${d.name}`);
    }
  } catch (e) { if (current()) apiFail('保存', e); } finally { saving.value = false; }
}
function save() {
  if (readonly.value || saving.value || formTesting.value) return;
  if (metadataMaintenance.value && selected.value) {
    if (!form.name.trim()) { message.warning('请填写名称'); return; }
    if (real.value) { void saveReal(); return; }
    Object.assign(selected.value, { name: form.name, owner: form.owner }); formInit.value = JSON.stringify(form); void setQuery({ form: undefined }); return;
  }
  if (!metadataReady.value || !supportsType(form.type)) { message.warning('请先加载并选择已支持的连接类型'); return; }
  if (!form.name || !form.host || !form.user || (form.type !== '达梦 DM8' && !form.database)) { message.warning('请填写名称、主机、用户名及所需的数据库或根路径'); return; }
  if (mirrorType()) {
    if (form.mode === '定时增量') { message.warning('该同步方式已停用，请改选手动、定时全量或实时（CDC）'); return; }
    if (form.mode !== '手动' && form.mode !== '定时全量' && form.mode !== '实时（CDC）') { message.warning('请选择手动、定时全量或实时（CDC）同步'); return; }
    if (form.mode !== '手动' && (roleError.value || effectiveRole() !== 'owner')) { message.warning(roleError.value || '只有工作空间所有者可以保存定时全量或实时（CDC）'); return; }
    if (form.mode === '定时全量' && !validCron(form.cron)) { message.warning('定时全量需要有效的五段 Cron，例如 0 * * * *'); return; }
  }
  if ((formMode.value === 'new' || selected.value?.type !== form.type) && !form.password) { message.warning('新建或转换连接类型需要填写密码'); return; }
  if (real.value) { void saveReal(); return; }
  const tsdbConfig: IoTDBTsdbConfig | undefined = form.type === IOTDB_TYPE ? {
    iotdbModel: form.iotdbModel,
    transport: form.iotdbTransport,
    rootPrefix: form.database.trim() || 'root.factory',
    timeColumn: form.iotdbTimeColumn.trim() || 'time',
    maxPoints: form.iotdbMaxPoints,
    readOnly: true,
  } : undefined;
  const extra = { compatMode: form.type === '达梦 DM8' ? form.compatMode : undefined, databaseMode: form.type === '人大金仓 KingbaseES' ? form.databaseMode : undefined, erpSystem: form.type === 'ERP' ? form.erpSystem : undefined, appId: form.type === 'ERP' ? form.appId : undefined, tsdbConfig };
  if (formMode.value === 'edit' && selected.value) {
    const d = selected.value;
    Object.assign(d, { name: form.name, type: form.type, host: form.host, port: form.port, database: form.database, user: form.user, ssl: form.ssl, owner: form.owner, ...extra });
    d.sync = { ...d.sync, mode: form.mode, cron: form.cron };
    formInit.value = JSON.stringify(form);
    setQuery({ form: undefined });
    message.success(`已保存：${d.name}`);
    return;
  }
  const id = `DS-${String(Math.max(0, ...list.value.map((d) => Number(d.id.slice(3)) || 0)) + 1).padStart(3, '0')}`;
  list.value.unshift({
    id, name: form.name, type: form.type, host: form.host, port: form.port, database: form.database, user: form.user, ssl: form.ssl, owner: form.owner, ...extra,
    status: '未测试', lastTest: null, objectTypes: [], runs: [], tableCount: 0, createdAt: '2026-11-24',
    sync: { mode: form.mode, cron: form.cron, cronText: form.cron, window: '全天', cursorField: 'updated_at', nextRun: null },
  });
  formInit.value = JSON.stringify(form);
  setQuery({ form: undefined, ds: id });
  message.success(`已创建：${form.name}`);
}

// ---------- Wave 4: Apache IoTDB 时序内省与试查 ----------
const iotdbDrawerOpen = ref(false);
const iotdbScopePrefix = ref('root.**');
const iotdbIntrospectLimit = ref(50);
const iotdbIntrospectLoading = ref(false);
const iotdbIntrospectError = ref('');
const iotdbIntrospectRes = ref<IoTDBQueryResult | null>(null);

const iotdbQueryPath = ref('');
const iotdbQueryMeasurements = ref('');
const iotdbQueryMode = ref<'latest' | 'downsample' | 'aggregate' | 'raw_points'>('latest');
const iotdbQueryAgg = ref('AVG');
const iotdbQueryInterval = ref('5m');
const iotdbQueryLimit = ref(100);
const iotdbQueryLoading = ref(false);
const iotdbQueryError = ref('');
const iotdbQueryRes = ref<IoTDBQueryResult | null>(null);

const iotdbModelLabel = (cfg?: IoTDBTsdbConfig | null) =>
  cfg?.iotdbModel === 'table' ? '2.0 表模型 (Table)' : '树模型 (Tree)';

function defaultIoTDBScope(d?: AnyDatasource | null): string {
  const base = (d?.tsdbConfig?.rootPrefix || d?.database || 'root.**').trim();
  if (!base.startsWith('root.')) return 'root.**';
  return base.endsWith('.*') || base.endsWith('.**') ? base : `${base}.**`;
}

watch([() => selected.value?.id, contextKey], () => {
  iotdbDrawerOpen.value = false;
  iotdbIntrospectRes.value = null;
  iotdbIntrospectError.value = '';
  iotdbQueryRes.value = null;
  iotdbQueryError.value = '';
  if (selected.value && isIoTDB(selected.value)) {
    iotdbScopePrefix.value = defaultIoTDBScope(selected.value);
    iotdbQueryPath.value = selected.value.database || 'root.factory';
  }
}, { immediate: true });

const iotdbIntrospectCols = computed(() =>
  (iotdbIntrospectRes.value?.columns || []).map((c) => ({ title: c, dataIndex: c, key: c, ellipsis: true })),
);
const iotdbQueryCols = computed(() =>
  (iotdbQueryRes.value?.columns || []).map((c) => ({ title: c, dataIndex: c, key: c, ellipsis: true })),
);

function openIoTDBIntrospect() {
  if (!selected.value || !isIoTDB(selected.value)) return;
  iotdbScopePrefix.value = defaultIoTDBScope(selected.value);
  iotdbDrawerOpen.value = true;
  if (real.value && !iotdbIntrospectRes.value && !iotdbIntrospectLoading.value) {
    void runIoTDBIntrospect();
  }
}

async function runIoTDBIntrospect() {
  const d = selected.value;
  if (!d || !isIoTDB(d) || iotdbIntrospectLoading.value) return;
  if (!real.value) {
    message.warning('演示模式暂不支持连接真实 IoTDB 实例');
    return;
  }
  const key = contextKey();
  iotdbIntrospectLoading.value = true;
  iotdbIntrospectError.value = '';
  try {
    const res = await introspectIoTDB({
      datasourceCode: d.id,
      scopePrefix: d.tsdbConfig?.iotdbModel === 'table' ? undefined : (iotdbScopePrefix.value.trim() || 'root.**'),
      limit: iotdbIntrospectLimit.value,
    });
    if (key !== contextKey() || selected.value?.id !== d.id) return;
    iotdbIntrospectRes.value = res;
    if (res.rows.length && !iotdbQueryPath.value) {
      const firstRow = res.rows[0];
      const candidate = firstRow?.Device ?? firstRow?.device ?? firstRow?.TableName ?? firstRow?.table ?? Object.values(firstRow || {})[0];
      if (typeof candidate === 'string' && candidate) iotdbQueryPath.value = candidate;
    }
  } catch (e) {
    if (key === contextKey()) {
      iotdbIntrospectError.value = isApiError(e) ? `${e.message}（${e.code}）` : e instanceof Error ? e.message : String(e);
    }
  } finally {
    iotdbIntrospectLoading.value = false;
  }
}

function pickIntrospectRow(row: Record<string, unknown>) {
  const candidate = row.Device ?? row.device ?? row.TableName ?? row.table ?? Object.values(row)[0];
  if (typeof candidate === 'string' && candidate) {
    iotdbQueryPath.value = candidate;
  }
}

async function runIoTDBSampleQuery() {
  const d = selected.value;
  if (!d || !isIoTDB(d) || iotdbQueryLoading.value) return;
  if (!iotdbQueryPath.value.trim()) {
    message.warning('请填写设备路径或表名');
    return;
  }
  const measurements = iotdbQueryMeasurements.value
    .split(/[,，\s]+/)
    .map((s) => s.trim())
    .filter(Boolean);
  iotdbQueryLoading.value = true;
  iotdbQueryError.value = '';
  try {
    const res = await queryIoTDBTimeSeries({
      datasourceCode: d.id,
      pathOrTable: iotdbQueryPath.value.trim(),
      measurements,
      mode: iotdbQueryMode.value,
      agg: iotdbQueryAgg.value,
      interval: iotdbQueryMode.value === 'downsample' ? (iotdbQueryInterval.value.trim() || '5m') : null,
      limit: iotdbQueryLimit.value,
    });
    iotdbQueryRes.value = res;
  } catch (e) {
    iotdbQueryError.value = isApiError(e) ? `${e.message}（${e.code}）` : e instanceof Error ? e.message : String(e);
  } finally {
    iotdbQueryLoading.value = false;
  }
}

const onSelect = (id: string) => guard(() => select(id));
const runColor = (r: string) => (r === '成功' ? 'tl-normal' : r === '延迟' ? 'c-1' : 'tl-failed');
</script>

<template>
  <Teleport defer to="#page-extra">
    <a-space>
      <a-button @click="setQuery({ mode: listMode ? undefined : 'list' })">
        {{ listMode ? (selected ? '返回详情' : '数据连接') : `全部连接（${real ? listTotal : filtered.length}）` }}
      </a-button>
      <a-tooltip :title="reason">
        <a-button type="primary" :disabled="readonly || !metadataReady || !supportedTypes.length" @click="openForm('new')">新建连接</a-button>
      </a-tooltip>
    </a-space>
  </Teleport>
  <a-alert v-if="metaError" type="warning" message="连接类型暂时无法加载" :description="metaError" show-icon class="cn-top-alert"><template #action><a-button size="small" :loading="metaLoading" @click="loadConnectorMeta">重新加载</a-button></template></a-alert>

  <CatalogPage v-if="listMode" title="数据连接">
    <template #filters>
      <a-select v-model:value="type" class="cn-w160" :options="['全部', ...supportedTypes].map((v) => ({ value: v, label: v === '全部' ? '全部类型' : v }))" />
      <a-input-search v-model:value="kw" placeholder="名称 / 主机 / 库名或索引" allow-clear class="cn-w240" />
    </template>
    <a-table
      size="small"
      row-key="id"
      :columns="catalogCols"
      :data-source="listPaged.items"
      :loading="listLoading"
      :pagination="false"
      :custom-row="catalogRowProps"
      table-layout="fixed"
      class="cn-catalog-table"
    >
      <template #bodyCell="{ column, record }">
        <span v-if="column.key === 'id'" class="num c-3 cn-ellip" :title="record.id">{{ record.id }}</span>
        <strong v-else-if="column.key === 'name'" class="cn-ellip cn-cat-name" :title="record.name">{{ record.name }}</strong>
        <TypeBadge v-else-if="column.key === 'type'" :text="record.type" />
        <span v-else-if="column.key === 'addr'" class="num cn-ellip" :title="`${record.host}:${record.port} / ${record.database}`">{{ record.host }}:{{ record.port }} / {{ record.database }}</span>
        <span v-else-if="column.key === 'objects'" class="cn-ellip" :title="record.objectTypes.join('、')">{{ record.objectTypes.length ? `${record.objectTypes.length} 个（${record.objectTypes.slice(0, 2).join('、')}${record.objectTypes.length > 2 ? '…' : ''}）` : '暂未映射' }}</span>
        <span v-else-if="column.key === 'lastTest'" class="num cn-ellip" :class="record.lastTest && !record.lastTest.ok ? 'tl-failed' : ''">
          {{ record.lastTest ? `${record.lastTest.time} · ${record.lastTest.ok ? `${record.lastTest.ms} ms` : '失败'}` : '尚未测试' }}
        </span>
        <StatusDot v-else-if="column.key === 'status'" :tone="connTone(record)" :text="unavailableType(record.type) ? '未支持' : record.status" />
      </template>
    </a-table>
    <template #footer>
      <AppPagination v-model:page="listPage" v-model:size="listSize" variant="full" :total="real ? listTotal : filtered.length" unit="个" :empty="false" />
    </template>
  </CatalogPage>

  <DetailPage v-else-if="selected" v-model:tab="tab" :title="selected.name" :tabs="detailTabs" :seed="selected.id">
    <template #switcher>
      <EntitySwitcher
        :active-id="selected.id"
        :current-name="selected.name"
        :current-group="selected.type"
        :items="switcherItems"
        search-placeholder="搜索数据源名称、类型..."
        @pick="onSelect"
        @back-to-list="setQuery({ mode: 'list' })"
      >
        <template #footer>
          <a-button type="primary" size="small" :disabled="readonly || !metadataReady || !supportedTypes.length" @click="openForm('new')">新建连接</a-button>
        </template>
      </EntitySwitcher>
    </template>
    <template #status>
      <StatusDot :tone="connTone(selected)" :text="unavailableType(selected.type) ? '当前未支持' : selected.status" />
    </template>
    <template #actions>
      <a-button v-if="isIoTDB(selected)" :disabled="!real" @click="openIoTDBIntrospect">
        <template #icon><RadarChartOutlined /></template>
        时序内省 / 探查
      </a-button>
      <a-tooltip :title="readonly ? reason : !real ? '真实连接测试未启用' : !metadataReady ? '请先加载连接类型' : !supportsType(selected.type) ? '当前类型不提供连接测试' : ''"><a-button :disabled="readonly || !real || !supportsType(selected.type)" :loading="testing" @click="testConn(selected)">测试连接</a-button></a-tooltip>
      <a-tooltip :title="reason"><a-button :disabled="readonly" @click="openForm('edit')">编辑</a-button></a-tooltip>
      <a-tooltip :title="reason"><a-button danger :disabled="readonly" @click="remove(selected)">删除</a-button></a-tooltip>
    </template>
    <template #description>
      <span class="num">{{ selected.host }}:{{ selected.port }} / {{ selected.database }}</span>
      <template v-if="!unavailableType(selected.type)">
        ·
        <span v-if="selected.lastTest" :class="selected.lastTest.ok ? '' : 'tl-failed'" :title="selected.lastTest.ok ? '' : selected.lastTest.msg">
          最近测试 <span class="num">{{ selected.lastTest.time }}</span>（{{ selected.lastTest.ok ? `成功 ${selected.lastTest.ms} ms` : selected.lastTest.msg }}）
        </span>
        <span v-else>尚未测试连接</span>
      </template>
    </template>
    <template #meta>
      <span>类型 <strong>{{ selected.type }}</strong></span>
      <span>编号 <strong class="num">{{ selected.id }}</strong></span>
      <span>负责人 <strong>{{ selected.owner || EMPTY }}</strong></span>
      <span>创建 <strong>{{ selected.createdAt }}</strong></span>
      <span>映射对象 <strong>{{ selected.objectTypes.length ? selected.objectTypes.join('、') : EMPTY }}</strong></span>
    </template>

    <div class="cn-detail-body">
      <a-alert v-if="unavailableType(selected.type)" type="warning" message="此连接类型当前未支持" description="历史配置可查询、修改名称与负责人或删除。转换为已支持类型后，可重新配置和测试连接。" show-icon class="cn-refresh-alert" />
      <a-alert v-if="selected.lastTest?.msg.includes('库表清单刷新失败')" type="warning" :message="selected.lastTest.msg" show-icon class="cn-refresh-alert" />

      <div v-if="tab === 'params'" class="cn-body">
        <a-descriptions :column="2" bordered size="small" class="cn-desc">
          <a-descriptions-item label="类型">{{ selected.type }}</a-descriptions-item>
          <a-descriptions-item :label="selected.type === 'ERP' ? '接口地址' : '主机 : 端口'"><span class="num">{{ selected.host }}:{{ selected.port }}</span></a-descriptions-item>
          <a-descriptions-item :label="isIoTDB(selected) ? (selected.tsdbConfig?.iotdbModel === 'table' ? '目标数据库' : '根路径前缀') : nativeSource ? '索引范围' : selected.type === 'ERP' ? '账套 / 应用' : '数据库'"><span class="num">{{ selected.database }}</span></a-descriptions-item>
          <a-descriptions-item label="用户名"><span class="num">{{ selected.user }}</span></a-descriptions-item>
          <a-descriptions-item label="密码"><span class="num">••••••••</span><span class="t-12 c-3 cn-gap">已加密保存，不回显</span></a-descriptions-item>
          <a-descriptions-item :label="nativeSource || isIoTDB(selected) ? 'TLS' : 'SSL'">{{ selected.ssl ? '启用' : '未启用' }}</a-descriptions-item>
          <template v-if="isIoTDB(selected)">
            <a-descriptions-item label="数据模型">{{ iotdbModelLabel(selected.tsdbConfig) }}</a-descriptions-item>
            <a-descriptions-item label="通信协议">REST API v2 (HTTP/HTTPS · 18080)</a-descriptions-item>
            <a-descriptions-item label="默认时间列"><span class="num">{{ selected.tsdbConfig?.timeColumn || 'time' }}</span></a-descriptions-item>
            <a-descriptions-item label="单次点数上限"><span class="num">{{ selected.tsdbConfig?.maxPoints ?? 1000 }}</span></a-descriptions-item>
          </template>
          <a-descriptions-item v-if="selected.type === '达梦 DM8'" label="DM兼容模式" :span="2">{{ selected.compatMode }}</a-descriptions-item>
          <a-descriptions-item v-if="selected.type === '人大金仓 KingbaseES'" label="database_mode" :span="2">{{ selected.databaseMode }}</a-descriptions-item>
          <a-descriptions-item v-if="selected.type === 'ERP'" label="ERP 系统">{{ selected.erpSystem }}</a-descriptions-item>
          <a-descriptions-item v-if="selected.type === 'ERP'" label="应用 ID"><span class="num">{{ selected.appId }}</span></a-descriptions-item>
          <a-descriptions-item :label="nativeSource || isIoTDB(selected) ? '服务地址' : '连接串'" :span="2"><span class="num">{{ jdbc(selected) }}</span></a-descriptions-item>
          <a-descriptions-item label="连接池">{{ real ? '—' : '最小 2 · 最大 16 · 空闲 10 分钟回收' }}</a-descriptions-item>
          <a-descriptions-item label="超时">{{ real ? '—' : '连接 10 秒 · 查询 300 秒' }}</a-descriptions-item>
          <a-descriptions-item label="读写">
            <a-tag v-if="isIoTDB(selected)" color="blue">只读下推 · 禁止写回与全量镜像</a-tag>
            <template v-else>只读（数据接入只查询，不写回源库）</template>
          </a-descriptions-item>
          <a-descriptions-item label="接入能力">{{ unavailableType(selected.type) ? '当前版本未提供连接与读取适配' : isIoTDB(selected) ? '原生只读下推（最新值 / 聚合 / 降采样 / 有界明细）及动态路径指针联查' : nativeSource ? '按读取授权直接查询 Elasticsearch' : ['达梦 DM8','MySQL'].includes(selected.type) ? '支持元数据、授权镜像及按对象配置 CDC' : externalMirrorSource(selected) ? '支持元数据与授权对象镜像同步' : '支持连接测试和元数据；本应用同库表可配置受控读取授权' }}</a-descriptions-item>
        </a-descriptions>
      </div>

      <div v-else-if="tab === 'tables'" class="cn-body cn-col">
        <template v-if="isIoTDB(selected)">
          <div class="cn-iotdb-bar">
            <a-tag color="blue">{{ iotdbModelLabel(selected.tsdbConfig) }}</a-tag>
            <a-input
              v-if="selected.tsdbConfig?.iotdbModel !== 'table'"
              v-model:value="iotdbScopePrefix"
              size="small"
              class="cn-w240 num"
              placeholder="路径前缀，如 root.factory.**"
            />
            <a-input-number v-model:value="iotdbIntrospectLimit" size="small" :min="1" :max="200" class="cn-w96" />
            <a-button type="primary" size="small" :loading="iotdbIntrospectLoading" :disabled="!real" @click="runIoTDBIntrospect">
              <template #icon><RadarChartOutlined /></template>
              探查设备 / 表结构
            </a-button>
            <a-button size="small" :disabled="!real" @click="openIoTDBIntrospect">打开试查面板</a-button>
          </div>
          <a-alert v-if="iotdbIntrospectError" type="error" :message="iotdbIntrospectError" show-icon class="ui-mb-12" />
          <div v-if="iotdbIntrospectRes" class="cn-iotdb-sql num">{{ iotdbIntrospectRes.sql }}</div>
          <div class="paged-scroll cn-tscroll">
            <a-table
              size="small"
              :columns="iotdbIntrospectCols"
              :data-source="iotdbIntrospectRes?.rows ?? []"
              :loading="iotdbIntrospectLoading"
              :pagination="false"
              :row-key="(_r: Record<string, unknown>, i?: number) => String(i ?? 0)"
              table-layout="fixed"
              :locale="{ emptyText: '点击上方“探查设备 / 表结构”获取实时 IoTDB 设备路径、测点或表清单' }"
            />
          </div>
        </template>
        <template v-else>
        <a-alert v-if="mappingError" type="warning" :message="mappingError" show-icon />
        <div class="cn-tbar">
          <a-button v-if="real && selected.type === '达梦 DM8'" size="small" :disabled="readonly" :loading="schemaBusy" @click="openSchemas">选择 Schema 并更新目录</a-button>
          <a-button v-if="real && nativeSource" size="small" :disabled="readonly" :loading="schemaBusy" @click="refreshIndices">刷新索引目录</a-button>
          <a-input-search v-model:value="tableKw" size="small" :placeholder="nativeSource ? '索引名 / 说明' : '表名 / 说明'" class="cn-w200" />
        </div>
        <div class="paged-scroll cn-tscroll">
          <a-table size="small" :row-key="tableRowKey" :columns="tableCols" :data-source="tablesPaged.items" :loading="tableLoading" :pagination="false" table-layout="fixed">
            <template #bodyCell="{ column, record }">
              <span v-if="column.key === 'name'" class="num c-1">{{ record.name }}</span>
              <span v-else-if="column.key === 'rows'" class="num">{{ record.rows < 0 ? '—' : fmtInt(record.rows) }}</span>
              <span v-else-if="column.key === 'cols'" class="num">{{ record.cols < 0 ? '—' : record.cols }}</span>
              <span v-else-if="column.key === 'objectType'" class="cn-map-name" :title="real && mappedObjects(record).length ? mappedObjects(record).map(o => o.name).join('、') : record.objectType || ''">
                <template v-if="real && mappedObjects(record).length">{{ mappedObjects(record).map(o => o.name).join('、') }}</template>
                <template v-else-if="record.objectType">{{ record.objectType }}</template>
                <a-tooltip v-else-if="record.ref" :title="`只作参考，未映射；以 ${record.ref} 为准`"><span class="c-2">参考 · 未映射</span></a-tooltip>
                <span v-else class="c-3">未映射</span>
              </span>
              <span v-else-if="column.key === 'mappingActions' && real">
                <a-tooltip :title="readonly ? reason : ''"><a-button v-if="!mappedObjects(record).length" type="link" size="small" :disabled="readonly" @click="editMapping(record)">映射对象</a-button><a-dropdown v-else :disabled="readonly" :trigger="['click']"><a-button type="link" size="small" :disabled="readonly">配置 ▾</a-button><template #overlay><a-menu><a-menu-item key="mapping" @click="editMapping(record)">编辑映射</a-menu-item><a-menu-item v-for="object in mappedObjects(record)" :key="`object:${object.objectId}`" @click="governedObject = object.objectId; governedOpen = true"><span class="cn-menu-name" :title="object.name">读取授权 · {{ object.name }}</span></a-menu-item></a-menu></template></a-dropdown></a-tooltip>
              </span>
              <span v-else-if="column.key === 'updatedAt'" class="num">{{ record.updatedAt }}</span>
            </template>
          </a-table>
        </div>
        <AppPagination v-model:page="tablePage" v-model:size="tableSize" variant="full" :total="tableTotal" :unit="nativeSource ? '个索引' : '张表'" :empty="false" class="cn-tpager" />
        </template>
      </div>

      <div v-else class="cn-body cn-sync" :class="{ 'cn-sync-fixed': real && externalMirrorSource(selected) }">
        <SourceSyncPanel v-if="real && externalMirrorSource(selected)" ref="syncPanel" :datasource-id="selected.id" :scheduler-active="schedulerState?.active" @configure-cdc="openCdc" @configure-binding="id => { governedObject = id; governedOpen = true; }" @history="showMirrorHistory" />
        <template v-else>
        <a-descriptions :column="2" bordered size="small" class="cn-desc">
          <a-descriptions-item label="同步方式">{{ selected.sync.mode }}</a-descriptions-item>
          <a-descriptions-item v-if="real && ['达梦 DM8', 'MySQL'].includes(selected.type)" label="定时计划">{{ selected.sync.mirrorScheduleEnabled ? (schedulerState?.active ? '已启用' : '已配置，调度服务不可用') : selected.sync.mode === '实时（CDC）' ? (['达梦 DM8', 'MySQL'].includes(selected.type) ? 'CDC 按对象单独启用；视图仅支持镜像' : '该源 CDC 通道尚未实现，无法启用') : selected.sync.mode === '手动' ? '未启用' : '未启用，请重新保存配置' }}</a-descriptions-item>
          <a-descriptions-item label="频率">{{ selected.sync.cronText }}<span v-if="selected.sync.cron !== '-'" class="num c-3 cn-gap">{{ selected.sync.cron }}</span></a-descriptions-item>
          <a-descriptions-item label="运行时间窗">{{ selected.sync.window }}</a-descriptions-item>
          <a-descriptions-item label="增量字段"><span class="num">{{ selected.sync.cursorField }}</span></a-descriptions-item>
          <a-descriptions-item label="下次计划"><span class="num">{{ selected.sync.nextRun ?? EMPTY }}</span></a-descriptions-item>
          <a-descriptions-item label="失败重试" :span="real && ['达梦 DM8', 'MySQL'].includes(selected.type) ? 2 : 1">{{ real ? '—' : '3 次，间隔 5 分钟；仍失败通知负责人' }}</a-descriptions-item>
        </a-descriptions>
        <div class="t-14 fw-600 c-1 cn-runs-title">最近同步</div>
        <div v-if="!syncRuns.length" class="c-3 t-12">还没有同步记录</div>
        <div v-for="(r, k) in syncRuns" :key="k" class="cn-run">
          <span class="cn-dot" :class="runColor(r.result)" aria-hidden="true" />
          <span class="num c-2 cn-run-time">{{ r.time }}</span>
          <span class="cn-run-res" :class="runColor(r.result)">{{ r.result }} <span class="c-3">{{ r.origin === 'demo' ? '· 演示记录' : r.origin === 'unverified' ? '· 来源未验证' : '' }}</span></span>
          <span class="num c-2 cn-run-n">{{ r.result === '失败' ? EMPTY : `${fmtInt(r.rows)} 行` }}</span>
          <span class="num c-3 cn-run-n">{{ r.secs }} 秒</span>
          <span class="c-3">{{ r.msg }}</span>
        </div>
        <AppPagination v-if="real" v-model:page="runPage" variant="simple" :total="runTotal" :size="10" unit="次" />
        </template>
      </div>
    </div>
  </DetailPage>

  <div v-else class="cn-empty-card panel">
    <a-empty :description="kw.trim() || type !== '全部' ? '没有符合条件的数据源' : '暂无数据源'">
      <a-button v-if="!readonly && metadataReady && supportedTypes.length" type="primary" @click="openForm('new')">新建连接</a-button>
    </a-empty>
  </div>

  <!-- 读取授权：居中弹窗 -->
  <ExternalReadBindingModal v-if="governedObject && externalType" v-model:open="governedOpen" :object-id="governedObject" :datasource-type="(selected?.type as DsType)" @saved="onBindingSaved" />
  <GovernedBindingModal v-else-if="governedObject" v-model:open="governedOpen" :object-id="governedObject" @saved="loadTables()" />

  <!-- 数据同步运行记录（只读详情）：右侧抽屉 -->
  <a-drawer :open="!!mirrorHistory" :width="'min(840px, 100vw)'" title="数据同步运行记录" @close="mirrorHistory = ''">
    <template #extra>
      <a-button size="small" @click="dataHistoryOpen = true">历史数据</a-button>
    </template>
    <div class="cn-modal-wrap">
      <a-descriptions v-if="mirrorHistoryState" :column="2" size="small" class="cn-mirror-details">
        <a-descriptions-item label="当前状态">{{ mirrorText(mirrorHistoryState) }}</a-descriptions-item><a-descriptions-item label="已处理 / 当前镜像">{{ fmtInt(mirrorHistoryState.processed) }} / {{ fmtInt(mirrorHistoryState.currentStored) }} 行</a-descriptions-item>
        <a-descriptions-item label="源数据核验">{{ mirrorTime(mirrorHistoryState.dataCheckedAt) }}</a-descriptions-item><a-descriptions-item label="镜像数据写入">{{ mirrorTime(mirrorHistoryState.dataUpdatedAt) }}</a-descriptions-item>
        <a-descriptions-item label="状态更新时间">{{ mirrorTime(mirrorHistoryState.updatedAt) }}</a-descriptions-item><a-descriptions-item label="最近任务结束">{{ mirrorTime(mirrorHistoryState.lastFinishedAt) }}</a-descriptions-item>
        <a-descriptions-item label="删除核对">{{ mirrorHistoryState.complete && mirrorHistoryState.deletionsAligned === true ? '已完成' : '待完整同步' }}</a-descriptions-item><a-descriptions-item label="完整扫描发布">{{ mirrorTime(mirrorHistoryState.dataPublishedAt) }}</a-descriptions-item>
        <a-descriptions-item label="任务 / 每批行数">{{ mirrorHistoryState.runId ?? EMPTY }} / {{ mirrorHistoryState.batchSize ?? EMPTY }}</a-descriptions-item><a-descriptions-item label="含旧配置保留行">{{ fmtInt(mirrorHistoryState.totalStored) }} 行</a-descriptions-item>
        <a-descriptions-item label="源配置版本" :span="2"><span class="num">{{ mirrorHistoryState.sourceFingerprint ?? EMPTY }}</span></a-descriptions-item><a-descriptions-item label="源结构版本" :span="2"><span class="num">{{ mirrorHistoryState.structureFingerprint ?? EMPTY }}</span></a-descriptions-item>
      </a-descriptions>
      <a-table size="small" :loading="mirrorHistoryBusy" row-key="id" :data-source="mirrorHistoryRows" :pagination="false" table-layout="fixed" :columns="[{title:'来源',key:'trigger',width:110},{title:'状态',dataIndex:'status',key:'status',width:110},{title:'开始',dataIndex:'startedAt',key:'startedAt',width:170,ellipsis:true},{title:'读取 / 写入',key:'counts',width:120},{title:'结果',key:'result'}]">
        <template #bodyCell="{column,record}"><span v-if="column.key === 'trigger'">{{ record.trigger === 'cdc_snapshot' ? 'CDC 初始同步' : record.trigger === 'scheduled' ? '定时' : '手动' }}</span><span v-else-if="column.key === 'status'">{{ record.status === 'succeeded' && !record.complete ? '未完成' : runLabels[record.status] || record.status }}</span><span v-else-if="column.key === 'startedAt'" class="num" :title="record.startedAt || undefined">{{ mirrorTime(record.startedAt) }}</span><span v-else-if="column.key === 'counts'">{{ record.readCount }} / {{ record.writeCount }}</span><span v-else-if="column.key === 'result'">{{ record.error || (record.complete ? '本轮扫描完成' : '尚未完整同步') }}</span></template>
      </a-table>
      <AppPagination v-model:page="mirrorHistoryPage" variant="simple" :total="mirrorHistoryTotal" :size="10" unit="次" />
    </div>
  </a-drawer>
  <MirrorHistoryDrawer
    v-if="mirrorHistory"
    :open="dataHistoryOpen"
    :object-code="mirrorHistory"
    :readonly="readonly || effectiveRole() !== 'owner'"
    @update:open="dataHistoryOpen = $event"
  />

  <!-- CDC 配置与操作：居中宽弹窗 -->
  <FormModal :open="!!cdcDetail" size="wide" readonly :title="cdcCurrent?.supported ? (cdcBinlog ? 'MySQL binlog CDC 配置' : '事务触发器 CDC 配置') : 'CDC 能力状态'" @cancel="closeCdcSub">
    <div class="cn-modal-wrap">
      <p class="cn-cdc-source"><strong>{{ cdcObject?.name }}</strong></p>
      <a-alert v-if="cdcErrors[cdcDetail]" type="error" :message="cdcErrors[cdcDetail]" show-icon />
      <template v-if="cdcCurrent">
        <p v-if="cdcBinlog" class="t-12">只消费已COMMIT的ROW/FULL行镜像；首次一致快照交叠回放到栅栏后发布。日志断档或DDL变化将停止并要求重建基线。</p>
        <a-form-item v-if="cdcBinlog && cdcCurrent.supported" label="此订阅独有的复制 server-id" extra="须不同于源服务器及其他复制客户端，不能复用其他订阅的server-id"><a-input-number v-model:value="mysqlServerId" :min="1" :max="4294967295" :precision="0" :disabled="!!cdcBusy || cdcCurrent.enabled" /></a-form-item>
        <p v-if="cdcCurrent.supported && selected?.sync.mode !== '实时（CDC）'" class="t-12">启用前，请先编辑数据源，将同步方式保存为“实时（CDC）”；保存不会自动安装或启用任何对象。</p>
        <a-alert v-if="cdcCurrent.supported && cdcCurrent.migrationRequired" type="warning" message="CDC 数据库尚未完成 0049 升级，请联系管理员应用迁移后刷新；无需清库或解除绑定。" show-icon />
        <a-alert v-else-if="cdcCurrent.error" type="error" :message="cdcCurrent.error" show-icon />
        <p v-if="cdcCurrent.recoveryAction" class="t-12">{{ cdcRecovery[cdcCurrent.recoveryAction] }}</p>
        <a-descriptions :column="2" size="small" class="cn-mirror-details">
          <a-descriptions-item label="状态">{{ cdcPhase[cdcCurrent.phase] || cdcCurrent.phase }}</a-descriptions-item><a-descriptions-item label="采集服务">{{ cdcCurrent.workerActive ? '运行中' : '未运行' }}</a-descriptions-item>
          <a-descriptions-item label="待处理变更">{{ cdcCurrent.pendingCount ?? '未测得' }}</a-descriptions-item><a-descriptions-item label="最近应用">{{ mirrorTime(cdcCurrent.lastAppliedAt) }}</a-descriptions-item>
          <a-descriptions-item label="最早待处理时长">{{ cdcCurrent.sourcePendingAgeSeconds == null ? '未测得' : `${Math.ceil(cdcCurrent.sourcePendingAgeSeconds)} 秒` }}</a-descriptions-item><a-descriptions-item label="最近源触发时间">{{ mirrorTime(cdcCurrent.lastSourceEventAt) }}</a-descriptions-item>
          <a-descriptions-item label="采集心跳">{{ mirrorTime(cdcCurrent.heartbeatAt) }}</a-descriptions-item><a-descriptions-item label="最近观测">{{ mirrorTime(cdcCurrent.lastObservedAt) }}</a-descriptions-item>
          <a-descriptions-item label="捕获代次">{{ cdcCurrent.sourceGeneration || EMPTY }}</a-descriptions-item><a-descriptions-item label="待确认应用">{{ cdcCurrent.pendingAckCount ?? EMPTY }}</a-descriptions-item>
          <a-descriptions-item label="变更历史">{{ cdcCurrent.rowImagesAvailable ? '逐次授权字段前后值' : '当前状态观测' }}</a-descriptions-item><a-descriptions-item v-if="!cdcBinlog" label="捕获协议">{{ cdcCurrent.captureSchemaVersion ? `v${cdcCurrent.captureSchemaVersion}` : '尚未安装' }}</a-descriptions-item>
        </a-descriptions>
        <p v-if="cdcCurrent.phase === 'paused'" class="t-12 c-3">{{ cdcBinlog ? '已暂停消费并保留binlog提交位置；若日志已清理，恢复时会要求重新建立基线。' : '已暂停增量消费，源端触发器仍捕获变更；恢复后继续处理积压。' }}</p>
        <p v-if="cdcCurrent.restartRequired" class="t-12">绑定或源结构已变化，请核对读取授权与源表，重新预览并确认安装后，再重新初始化。</p>
        <div v-if="cdcCurrent.supported" class="cn-cdc-actions">
          <a-button :loading="cdcBusy === 'probe'" :disabled="!!cdcBusy || cdcCurrent.migrationRequired" @click="cdcAction('probe')">检测 CDC 能力</a-button>
          <a-button v-if="cdcCurrent.rowImagesAvailable && cdcCurrent.installed" :disabled="!!cdcBusy || !cdcCurrent.version" @click="cdcEventMappingOpen = true">行事实事件映射</a-button>
          <a-button :loading="cdcBusy === 'plan'" :disabled="readonly || !!cdcBusy || cdcCurrent.migrationRequired || cdcProbes[cdcDetail]?.supported !== true || (cdcBinlog && cdcCurrent.enabled)" @click="cdcAction('plan')">{{ cdcBinlog ? '预览订阅配置' : cdcCurrent.captureUpgradeRequired ? '预览完整变更捕获升级' : '预览安装 SQL' }}</a-button>
          <a-button v-if="cdcCurrent.installed && !cdcCurrent.enabled && cdcCurrent.phase !== 'paused' && !cdcCurrent.restartRequired" type="primary" :disabled="workersPaused || readonly || !!cdcBusy || cdcCurrent.migrationRequired || selected?.sync.mode !== '实时（CDC）' || mirrorActive(mirrorStates[cdcDetail])" :loading="cdcBusy === 'enable'" @click="cdcAction('enable')">启用 CDC</a-button>
          <a-button v-if="cdcCurrent.enabled" :disabled="readonly || !!cdcBusy" :loading="cdcBusy === 'pause'" @click="cdcAction('pause')">暂停消费</a-button>
          <a-button v-if="cdcCurrent.enabled" :disabled="workersPaused || readonly || !!cdcBusy" :loading="cdcBusy === 'consume'" @click="cdcAction('consume')">推进当前对象</a-button>
          <a-button v-if="cdcCurrent.phase === 'paused' && !cdcCurrent.restartRequired && cdcCurrent.recoveryAction !== 'reinitialize'" type="primary" :disabled="workersPaused || readonly || !!cdcBusy || selected?.sync.mode !== '实时（CDC）' || mirrorActive(mirrorStates[cdcDetail])" :loading="cdcBusy === 'resume'" @click="cdcAction('resume')">恢复消费</a-button>
          <a-button v-if="cdcCurrent.installed && (cdcCurrent.restartRequired || cdcCurrent.recoveryAction === 'reinitialize') && !cdcCurrent.enabled" :disabled="workersPaused || readonly || !!cdcBusy || selected?.sync.mode !== '实时（CDC）' || mirrorActive(mirrorStates[cdcDetail])" :loading="cdcBusy === 'reinitialize'" @click="cdcAction('reinitialize')">重新初始化</a-button>
        </div>
        <p v-if="cdcProbes[cdcDetail]" class="cn-cdc-source">{{ cdcProbes[cdcDetail].message || cdcProbes[cdcDetail].error || cdcProbes[cdcDetail].details?.error || cdcProbes[cdcDetail].details?.message || (cdcProbes[cdcDetail].supported ? '当前对象支持事务触发器 CDC' : '当前对象不支持 CDC') }}<template v-if="cdcProbes[cdcDetail].requiredPrivileges?.length"> · 所需权限：{{ cdcProbes[cdcDetail].requiredPrivileges?.join('、') }}</template></p>
        <template v-if="cdcCurrent.supported && cdcPlan">
          <p class="cn-cdc-source">源表：{{ cdcPlan.capture.schema }}.{{ cdcPlan.capture.table }}。将创建捕获资源，请核对后安装。</p>
          <p v-if="cdcBinlog" class="t-12">不执行源DDL；确认后可启用此授权表的binlog订阅。</p>
          <p v-else class="t-12 c-3">源捕捉安装与事务栅栏 SQL 已整理，请核对并交由 DBA 执行后再确认安装。</p>
          <div class="cn-cdc-actions"><a-button v-if="!cdcBinlog" @click="cdcSqlOpen = !cdcSqlOpen">{{ cdcSqlOpen ? '收起安装 SQL' : '查看安装 SQL' }}</a-button><a-button v-if="!cdcBinlog" @click="downloadCdcSql">下载 SQL</a-button><a-button v-if="cdcPlan.previewOnly" :disabled="readonly || !!cdcBusy" @click="prepareCaptureInstall">暂停消费并准备安装</a-button><a-button v-else type="primary" :disabled="readonly || !!cdcBusy || cdcCurrent.enabled || cdcCurrent.version !== cdcPlanVersion" :loading="cdcBusy === 'install'" @click="cdcAction('install')">{{ cdcBinlog ? '确认订阅配置' : '确认安装源捕获' }}</a-button></div>
          <Disclosure v-if="!cdcBinlog" v-model:open="cdcSqlOpen" title="DBA CDC 安装与授权 SQL">
            <pre class="cn-cdc-sql">{{ cdcSql }}</pre>
            <template v-if="cdcPlan.bootstrapFenceSql">
              <a-alert type="info" show-icon message="安装后事务栅栏" description="请求源表排他锁并 COMMIT 释放；若存在未结束事务或缺少 LOCK 权限，处理后重试同一安装计划。" class="cn-cdc-fence-note" />
              <pre class="cn-cdc-sql">{{ cdcFenceSql }}</pre>
            </template>
          </Disclosure>
        </template>
      </template>
    </div>
  </FormModal>
  <CdcEventMappingModal v-if="cdcDetail && cdcCurrent?.version" v-model:open="cdcEventMappingOpen" :object-id="cdcDetail" :version="cdcCurrent.version" :paused="!cdcCurrent.enabled" />

  <ObjectMappingModal v-if="selected && mappingTable" v-model:open="mappingOpen" :datasource-id="selected.id" :datasource-name="selected.name" :datasource-type="(selected.type as DsType)" :schema="mappingTable.schema" :table="mappingTable.name" :current-object-id="mappedObjects(mappingTable)[0]?.objectId" @saved="onBindingSaved" />
  <a-modal v-model:open="schemaOpen" centered title="选择要更新的 Schema" :width="'min(520px, 94vw)'" ok-text="更新目录" :confirm-loading="schemaBusy" :closable="!schemaBusy" :mask-closable="!schemaBusy" :keyboard="!schemaBusy" :cancel-button-props="{ disabled: schemaBusy }" :ok-button-props="{disabled:!chosenSchemas.length || chosenSchemas.length > 32}" @ok="refreshSchemas">
    <p class="t-12 c-3">只读取所选 Schema 的表目录；字段和主键在选择表导入时按需读取，不复制源数据。</p>
    <a-select v-model:value="chosenSchemas" mode="multiple" show-search :options="schemas.map(s => ({value:s,label:s}))" class="ui-full" placeholder="选择 1 至 32 个 Schema" />
    <p v-if="!schemas.length" class="t-12 c-3">此连接没有可访问的 Schema。</p>
  </a-modal>

  <!-- Apache IoTDB 时序内省与试查抽屉 -->
  <a-drawer
    :open="iotdbDrawerOpen"
    :width="'min(780px, 96vw)'"
    :title="selected ? `时序内省 / 探查 · ${selected.name}` : '时序内省 / 探查'"
    @close="iotdbDrawerOpen = false"
  >
    <template v-if="selected && isIoTDB(selected)">
      <div class="cn-iotdb-head">
        <a-tag color="blue">{{ iotdbModelLabel(selected.tsdbConfig) }}</a-tag>
        <a-tag>只读下推</a-tag>
        <span class="num t-12 c-2">{{ jdbc(selected) }}</span>
      </div>

      <section class="cn-iotdb-panel">
        <div class="cn-iotdb-panel-title">1. 设备路径 / 表结构内省</div>
        <div class="cn-iotdb-bar">
          <a-input
            v-if="selected.tsdbConfig?.iotdbModel !== 'table'"
            v-model:value="iotdbScopePrefix"
            size="small"
            class="cn-iotdb-flex num"
            placeholder="路径前缀，如 root.factory.**"
          />
          <a-input-number v-model:value="iotdbIntrospectLimit" size="small" :min="1" :max="200" class="cn-w96" />
          <a-button type="primary" size="small" :loading="iotdbIntrospectLoading" :disabled="!real" @click="runIoTDBIntrospect">
            <template #icon><RadarChartOutlined /></template>
            执行内省
          </a-button>
        </div>
        <a-alert v-if="iotdbIntrospectError" type="error" :message="iotdbIntrospectError" show-icon class="ui-mb-12" />
        <div v-if="iotdbIntrospectRes" class="cn-iotdb-sql num">{{ iotdbIntrospectRes.sql }}</div>
        <a-table
          size="small"
          :columns="iotdbIntrospectCols"
          :data-source="iotdbIntrospectRes?.rows ?? []"
          :loading="iotdbIntrospectLoading"
          :pagination="false"
          :scroll="{ y: 200 }"
          :row-key="(_r: Record<string, unknown>, i?: number) => String(i ?? 0)"
          :custom-row="(row: Record<string, unknown>) => ({ onClick: () => pickIntrospectRow(row), style: { cursor: 'pointer' } })"
          :locale="{ emptyText: '暂无结果，点击执行内省' }"
        />
      </section>

      <section class="cn-iotdb-panel">
        <div class="cn-iotdb-panel-title">2. 有界只读下推试查</div>
        <a-form layout="vertical" class="cn-iotdb-qform">
          <div class="cn-form-row">
            <a-form-item :label="selected.tsdbConfig?.iotdbModel === 'table' ? '表名' : '设备路径'" required>
              <a-input v-model:value="iotdbQueryPath" size="small" class="num" placeholder="如 root.factory.line1.plc01" />
            </a-form-item>
            <a-form-item label="测点 / 列（逗号分隔，留空查 *）">
              <a-input v-model:value="iotdbQueryMeasurements" size="small" class="num" placeholder="temp, pressure, rpm" />
            </a-form-item>
          </div>
          <div class="cn-iotdb-qrow">
            <a-form-item label="查询模式" class="cn-iotdb-flex">
              <a-select
                v-model:value="iotdbQueryMode"
                size="small"
                :options="[
                  { value: 'latest', label: '最新值 (latest)' },
                  { value: 'downsample', label: '降采样 (downsample)' },
                  { value: 'aggregate', label: '聚合 (aggregate)' },
                  { value: 'raw_points', label: '有界明细 (raw_points)' },
                ]"
              />
            </a-form-item>
            <a-form-item v-if="iotdbQueryMode === 'downsample' || iotdbQueryMode === 'aggregate'" label="聚合函数" class="cn-w120">
              <a-select
                v-model:value="iotdbQueryAgg"
                size="small"
                :options="['AVG', 'MAX', 'MIN', 'SUM', 'COUNT', 'LAST_VALUE'].map(v => ({ value: v, label: v }))"
              />
            </a-form-item>
            <a-form-item v-if="iotdbQueryMode === 'downsample'" label="降采样步长" class="cn-w96">
              <a-input v-model:value="iotdbQueryInterval" size="small" class="num" placeholder="5m" />
            </a-form-item>
            <a-form-item label="条数上限" class="cn-w96">
              <a-input-number v-model:value="iotdbQueryLimit" size="small" :min="1" :max="2000" class="cn-full" />
            </a-form-item>
            <a-form-item label=" ">
              <a-button type="primary" size="small" :loading="iotdbQueryLoading" :disabled="!real" @click="runIoTDBSampleQuery">
                <template #icon><PlayCircleOutlined /></template>
                执行试查
              </a-button>
            </a-form-item>
          </div>
        </a-form>
        <a-alert v-if="iotdbQueryError" type="error" :message="iotdbQueryError" show-icon class="ui-mb-12" />
        <template v-if="iotdbQueryRes">
          <div class="cn-iotdb-sql num">{{ iotdbQueryRes.sql }} · 返回 {{ iotdbQueryRes.pointCount ?? iotdbQueryRes.rows.length }} 行</div>
          <a-table
            size="small"
            :columns="iotdbQueryCols"
            :data-source="iotdbQueryRes.rows"
            :pagination="false"
            :scroll="{ y: 220, x: 'max-content' }"
            :row-key="(_r: Record<string, unknown>, i?: number) => String(i ?? 0)"
          />
        </template>
      </section>
    </template>
  </a-drawer>

  <!-- 新建 / 编辑数据连接：居中标准弹窗 -->
  <FormModal
    :open="!!formMode"
    size="standard"
    :title="formMode === 'edit' ? `编辑连接 · ${selected?.name ?? ''}` : '新建数据连接'"
    :dirty="formDirty"
    :saving="saving"
    :can-save="!readonly && !formTesting && (supportsType(form.type) || metadataMaintenance)"
    :readonly="readonly"
    @cancel="closeForm"
    @save="save"
  >
    <template #actions>
      <a-tooltip :title="!real ? '真实连接测试未启用' : !metadataReady ? '请先加载连接类型' : connectionLocked ? '当前类型不提供连接测试' : ''">
        <a-button :disabled="!real || readonly || saving || connectionLocked" :loading="formTesting" @click="formTest">测试连接</a-button>
      </a-tooltip>
    </template>
    <a-alert v-if="metaError" type="warning" :message="metaError" show-icon class="ui-mb-12"><template #action><a-button size="small" :loading="metaLoading" @click="loadConnectorMeta">重新加载</a-button></template></a-alert>
    <a-form layout="vertical" :model="form" class="cn-form" :disabled="readonly || saving || formTesting">
      <a-form-item label="名称" required><a-input v-model:value="form.name" placeholder="例如：POS 交易库（华东）" /></a-form-item>
      <a-form-item label="负责人"><a-input v-model:value="form.owner" /></a-form-item>
      <div class="cn-form-row">
        <a-form-item label="类型" required><a-select v-model:value="form.type" :options="typeOptions" :loading="metaLoading" :disabled="!metadataReady || readonly || saving || formTesting" /></a-form-item>
        <a-form-item v-if="form.type === '达梦 DM8'" label="DM兼容模式（COMPATIBLE_MODE）">
          <a-select v-model:value="form.compatMode" :disabled="connectionFieldsDisabled" :options="dmModes.map((v) => ({ value: v, label: v }))" />
          <div class="t-12 c-3">仅记录数据库已有的兼容模式，不会修改数据库配置。</div>
        </a-form-item>
        <a-form-item v-else-if="form.type === '人大金仓 KingbaseES'" label="database_mode">
          <span>{{ form.databaseMode || '未记录' }}</span>
        </a-form-item>
        <a-form-item v-else-if="form.type === 'ERP'" label="ERP 系统">
          <span>{{ form.erpSystem || '未记录' }}</span>
        </a-form-item>
        <a-form-item v-else :label="form.type === 'Elasticsearch' || form.type === IOTDB_TYPE ? 'TLS' : 'SSL'"><a-switch v-model:checked="form.ssl" :disabled="connectionFieldsDisabled" /></a-form-item>
      </div>
      <a-alert v-if="metadataMaintenance" type="info" message="连接参数暂不可修改" description="可维护名称和负责人，或选择已支持的类型后重新配置连接。" show-icon />
      <a-form-item v-if="form.type === '达梦 DM8'" label="SSL" extra="当前尚不支持验证达梦 TLS；开启时连接测试将被阻止。"><a-switch v-model:checked="form.ssl" :disabled="connectionFieldsDisabled" /></a-form-item>

      <!-- Apache IoTDB 专用 tsdbConfig 配置区 -->
      <div v-if="form.type === IOTDB_TYPE" class="cn-tsdb-box">
        <div class="cn-tsdb-head">
          <strong class="t-13">Apache IoTDB 时序配置</strong>
          <a-tag color="blue">只读下推 · 不全量镜像</a-tag>
        </div>
        <div class="cn-form-row">
          <a-form-item label="数据模型" required>
            <a-radio-group v-model:value="form.iotdbModel" button-style="solid" size="small" :disabled="connectionFieldsDisabled">
              <a-radio-button value="tree">树模型 (Tree)</a-radio-button>
              <a-radio-button value="table">2.0 表模型 (Table)</a-radio-button>
            </a-radio-group>
          </a-form-item>
          <a-form-item label="接入协议">
            <a-tag color="blue">REST API v2 (HTTP/HTTPS · 默认端口 18080)</a-tag>
          </a-form-item>
        </div>
        <div class="cn-form-row">
          <a-form-item label="默认时间列">
            <a-input v-model:value="form.iotdbTimeColumn" :disabled="connectionFieldsDisabled" class="num" placeholder="time" />
          </a-form-item>
          <a-form-item label="单次最大点数上限">
            <a-input-number v-model:value="form.iotdbMaxPoints" :disabled="connectionFieldsDisabled" :min="100" :max="2000" :step="100" class="cn-full" />
          </a-form-item>
        </div>
      </div>

      <div class="cn-form-row">
        <a-form-item :label="form.type === 'ERP' ? '接口域名' : '主机'" required><a-input v-model:value="form.host" :disabled="connectionFieldsDisabled" placeholder="10.12.8.21" /></a-form-item>
        <a-form-item label="端口" required><a-input-number v-model:value="form.port" :disabled="connectionFieldsDisabled" :min="1" :max="65535" class="cn-full" /></a-form-item>
      </div>
      <div class="cn-form-row">
        <a-form-item :label="form.type === IOTDB_TYPE ? (form.iotdbModel === 'table' ? '目标数据库' : '根路径前缀') : form.type === 'Elasticsearch' ? '索引范围' : form.type === 'ERP' ? '账套 / 应用' : form.type === '达梦 DM8' ? '限定 Schema（可选）' : '数据库'" :required="form.type !== '达梦 DM8'" :extra="form.type === '达梦 DM8' ? '填写后只使用该 Schema，名称大小写须与源端一致；留空时在库表页面选择。' : undefined"><a-input v-model:value="form.database" :disabled="connectionFieldsDisabled" :placeholder="form.type === IOTDB_TYPE ? (form.iotdbModel === 'table' ? 'factory' : 'root.factory') : form.type === 'Elasticsearch' ? '*' : undefined" /></a-form-item>
        <a-form-item v-if="form.type === 'ERP'" label="应用 ID"><a-input v-model:value="form.appId" disabled /></a-form-item>
      </div>
      <div class="cn-form-row">
        <a-form-item label="用户名" required><a-input v-model:value="form.user" :disabled="connectionFieldsDisabled" /></a-form-item>
        <a-form-item label="密码" :required="formMode === 'new' || selected?.type !== form.type">
          <a-input-password v-model:value="form.password" :disabled="connectionFieldsDisabled" :placeholder="formMode === 'new' ? '输入连接密码' : '连接类型、地址或账号变更时请重新填写'" autocomplete="new-password" />
        </a-form-item>
      </div>
      <div v-if="form.type === '达梦 DM8' || form.type === 'MySQL'" class="cn-form-row">
        <a-form-item label="同步方式" :help="syncModeHelp || undefined" :validate-status="form.mode === '定时增量' || roleError ? 'warning' : undefined">
          <a-select v-model:value="form.mode" :disabled="connectionFieldsDisabled" :options="mirrorModeOptions" />
        </a-form-item>
        <a-form-item v-if="form.mode === '定时全量'" label="Cron" required><a-input v-model:value="form.cron" placeholder="0 * * * *" /></a-form-item>
      </div>
    </a-form>
  </FormModal>
</template>

<style scoped>
.cn-cdc-summary { flex: 1 0 100%; min-width: 0; overflow-wrap: anywhere; color: var(--g8); }
.cn-cdc-actions { display: flex; flex-wrap: wrap; gap: 8px; margin: 12px 0; }
.cn-cdc-source { overflow-wrap: anywhere; }
.cn-refresh-alert { margin: 12px 16px; }
.cn-cdc-fence-note { margin: 16px 0 8px; }
.cn-cdc-sql { max-height: 420px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; padding: 12px; background: var(--g2); border: var(--border); border-radius: var(--radius); font-size: var(--fs-12); }
.cn-map-name { display: block; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.cn-menu-name { display: block; max-width: 260px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.cn-top-alert { margin-bottom: 12px; }
.cn-w160 { width: 160px; }
.cn-w240 { width: 240px; }
.cn-w200 { width: 200px; }
.cn-cat-name { display: block; min-width: 0; }
.cn-cat-type { display: inline-flex; align-items: center; gap: 6px; min-width: 0; max-width: 100%; }
.cn-catalog-table :deep(.ant-table-row) { cursor: pointer; }
.cn-modal-wrap { display: flex; flex-direction: column; gap: 16px; }
.cn-detail-body { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.cn-empty-card { flex: 1; min-height: 0; display: flex; align-items: center; justify-content: center; padding: 32px; }
.cn-ellip { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.cn-body { flex: 1; min-height: 0; padding: 16px 20px; overflow-y: auto; }
.cn-sync { overflow-y: auto; }
.cn-sync-fixed { display: flex; overflow: hidden; }
.cn-mirror-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; margin-bottom: 8px; }
.cn-mirror-head > strong { margin-right: auto; }
.cn-mirror-row { display: flex; flex-wrap: wrap; align-items: center; gap: 12px 24px; padding: 12px 0; border-bottom: var(--border); }
.cn-mirror-summary { flex: 1 1 320px; min-width: 0; overflow-wrap: anywhere; }
.cn-mirror-actions { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 8px; max-width: 100%; }
.cn-mirror-actions :deep(.ant-input-number) { width: 80px; }
.cn-mirror-details :deep(.ant-descriptions-view > table) { width: 100%; table-layout: fixed; }
.cn-mirror-details :deep(.ant-descriptions-item-content) { overflow-wrap: anywhere; }
.cn-col { display: flex; flex-direction: column; padding-bottom: 6px; overflow: hidden; }
.cn-tbar { display: flex; flex-wrap: wrap; justify-content: flex-end; align-items: center; gap: 8px; margin-bottom: 8px; flex: none; }
.cn-tscroll { flex: 1; min-height: 0; min-width: 0; }
.cn-tpager { flex: none; padding: 8px 0 2px; border-top: 1px solid var(--divider-subtle); }
.cn-desc :deep(.ant-descriptions-item-label) { width: 140px; }
.cn-desc :deep(.ant-descriptions-view > table) { width: 100%; table-layout: fixed; }
.cn-desc :deep(.ant-descriptions-item-content) { overflow-wrap: anywhere; }
.cn-gap { margin-left: 8px; }
.cn-runs-title { margin: 16px 0 6px; }
.cn-run { display: flex; align-items: center; gap: 16px; height: 30px; border-bottom: 1px dashed var(--g4); }
.cn-dot { width: 8px; height: 8px; border-radius: 50%; background: currentColor; flex: none; }
.cn-run-time { width: 130px; }
.cn-run-res { width: 40px; }
.cn-run-n { width: 90px; text-align: right; }
.cn-empty { margin-top: 120px; }
.cn-form-row { display: grid; grid-template-columns: 1fr 1fr; gap: 0 16px; }
.cn-full { width: 100%; }
.cn-foot { display: flex; justify-content: space-between; align-items: center; }
button.side-list-item { box-sizing: border-box; width: 100%; min-width: 0; max-width: 100%; margin: 0; border: 0; font: inherit; text-align: left; -webkit-appearance: none; appearance: none; }
button.side-list-item:not(.active):not(:hover) { background: transparent; color: var(--g9); }
.cn-tsdb-box { padding: 12px 14px 2px; margin-bottom: 14px; border: 1px solid var(--divider-subtle); border-radius: var(--radius); background: var(--surface-subtle); }
.cn-tsdb-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
.cn-iotdb-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 14px; }
.cn-iotdb-panel { padding: 14px; border: 1px solid var(--divider-subtle); border-radius: var(--radius); background: var(--surface-subtle); margin-bottom: 14px; }
.cn-iotdb-panel-title { font-size: var(--font-body); font-weight: 600; color: var(--text-1); margin-bottom: 10px; }
.cn-iotdb-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 10px; }
.cn-iotdb-flex { flex: 1; min-width: 160px; }
.cn-w96 { width: 96px; }
.cn-w120 { width: 120px; }
.cn-iotdb-sql { padding: 6px 10px; margin-bottom: 10px; background: var(--surface-panel); border: var(--border); border-radius: var(--radius); font-size: var(--fs-12); color: var(--text-2); overflow-wrap: anywhere; }
.cn-iotdb-qform :deep(.ant-form-item) { margin-bottom: 10px; }
.cn-iotdb-qrow { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 10px; }
</style>
