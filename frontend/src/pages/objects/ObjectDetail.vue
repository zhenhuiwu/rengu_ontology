<script setup lang="ts">
/**
 * 对象详情（/use/objects/detail?type=&id=&tab=），元数据驱动（backend/docs/backend/generic-object-explorer.md），旧链接 ?kind= 照样认。
 * 标题行 = 标题属性 + 类型名 + 显著属性（visibility=prominent）；概览按属性分组（prop_group）列出其余属性，hidden 不显示、敏感属性只显示“已脱敏”；长文本（long_text）每个属性单独成区、保留换行；
 * 关联对象 = 本类型的已发布关系，按关系两端的属性取对端对象（对端是主键 → 取单个，否则按对端属性筛选）；
 * 相关指标 = 维度里含本类型的已发布指标（只给名称，点开在当前页提问，不编造数值）；
 * 右栏 = 作用对象是本类型的已发布动作 + 对它提问。页面里不写具体对象类型或字段。
 * 取数：objMeta.ts + objRows.ts；真实关联由后端读取已发布关系，失败直接提示。
 * 预览：对象不在被预览用户范围内时整页显示无权查看；动作只读，提问照常。动作执行接口还没有：真接口模式下不假装成功（按钮锁住并说明）。
 */
import { computed, onBeforeUnmount, reactive, ref, shallowRef, watch } from 'vue';
import { useRoute, useRouter, type LocationQueryRaw } from 'vue-router';
import { apiClient, currentApiContext, type PageResult } from '@/api/http';
import { message } from 'ant-design-vue';
import { LeftOutlined, MessageOutlined, ReloadOutlined } from '@ant-design/icons-vue';
import { useConfirmStore } from '@/stores/confirm';
import { useReadonly } from '@/composables/useReadonly';
import { usePreview } from '@/composables/usePreview';
import type { AskScope } from '@/mock/objects-qa';
import ObjAskModal from './parts/ObjAskModal.vue';
import AppPagination from '@/components/AppPagination.vue';
import EChart from '@/components/EChart.vue';
import { exploreGet, exploreRelated, type ExploreDetailRow, type ExploreRow } from '@/api/qaObjects';
import { qaReal } from '@/api/qa';
import { dynamicApi, dynamicContextKey, listLaunchActions, type LaunchAction } from '@/api/dynamic';
import { formatDateTime } from '@/utils/dateTime';
import { errText } from '../qa/useQaSession';
import { listTypes, loadMeta, metaContextKey, linksOf, actionsOf, metricsOf, fmtVal, propLabel, isLongText, type TypeMeta, type LinkMeta, type PropMeta } from './objMeta';
import { getRow, searchRows, type GetResult, type ScopeFn } from './objRows';

const route = useRoute();
const router = useRouter();
const confirm = useConfirmStore();
const { readonly, reason } = useReadonly();
const pv = usePreview();
const qaLive = computed(qaReal), qaWriteReal = computed(qaReal);
const qs = (k: string) => { const v = route.query[k]; return String(Array.isArray(v) ? v[0] ?? '' : v ?? ''); };
const contextQuery = () => Object.fromEntries(['ontology', 'ver', 'previewAs', 'as'].map((key) => [key, route.query[key]]));
const typeId = computed(() => qs('type') || qs('kind'));
const id = computed(() => qs('id'));
const tab = computed({ get: () => qs('tab') || 'overview', set: (v: string) => router.replace({ query: { ...route.query, tab: v === 'overview' ? undefined : v } }) });
const scope: ScopeFn = (n) => pv.scopeOf(n);

const staticApi = apiClient('static');
const dataApi = apiClient('data');

interface DerivedSpec {
  enabled?: boolean;
  functionCode?: string;
  cacheMode?: string;
  ttlSeconds?: number;
}
interface TimeseriesPropSpec {
  key: string;
  name: string;
  datasourceCode: string;
  pathOrTable: string;
  measurement: string;
  defaultAgg: string;
  unit: string;
}
interface RawPropExt {
  api?: string;
  key?: string;
  name?: string;
  derivation?: DerivedSpec | null;
  timeseriesSpec?: {
    enabled?: boolean;
    datasourceId?: string;
    datasourceCode?: string;
    devicePathTemplate?: string;
    pathOrTable?: string;
    pathTemplate?: string;
    path?: string;
    table?: string;
    measurement?: string;
    measurements?: string[];
    defaultAgg?: string;
    agg?: string;
    unit?: string;
  } | null;
}

/* 元数据 + 行：仅显式 mock 模式使用本地数据。 */
const meta = ref<TypeMeta | null>(null);
const got = ref<GetResult | null>(null);
const loading = ref(false);
const loadError = ref('');
const rawPropExts = ref<RawPropExt[]>([]);
const derivedOverrides = ref<Record<string, unknown>>({});
const derivedErrors = ref<Record<string, string>>({});
let seq = 0;
async function inCurrentMode<T>(f: (live: boolean) => Promise<T>): Promise<T> {
  return f(qaLive.value);
}
function hasTimeseriesPropConfig(m: TypeMeta | null, exts: RawPropExt[]): boolean {
  const activeSpec = (ts: RawPropExt['timeseriesSpec'] | undefined) =>
    Boolean(ts && ts.enabled !== false && (ts.datasourceId || ts.datasourceCode || ts.devicePathTemplate || ts.pathOrTable || ts.pathTemplate || ts.path || ts.table || ts.measurement || ts.measurements?.length));
  if (m?.properties.some((p) => activeSpec((p as PropMeta & { timeseriesSpec?: RawPropExt['timeseriesSpec'] }).timeseriesSpec))) return true;
  return exts.some((p) => activeSpec(p.timeseriesSpec));
}
async function fetchDetailRow(m: TypeMeta, objId: string, live: boolean, includeTimeseries: boolean): Promise<GetResult> {
  if (live && includeTimeseries) {
    try {
      const detailRow = await exploreGet(m.id, objId, { includeTimeseries: true });
      return { row: detailRow, bound: true, denied: false, mirrorCompleteness: detailRow.mirrorCompleteness };
    } catch (e: unknown) {
      const status = (e as { status?: number })?.status;
      if (status === 403) return { row: null, bound: true, denied: true };
      if (status === 404) return { row: null, bound: m.hasData !== false, denied: false };
      throw e;
    }
  }
  return getRow(m, objId, live, scope);
}
watch([typeId, id, qaLive, metaContextKey, () => pv.userName.value], async () => {
  const my = ++seq;
  got.value = null; meta.value = null; rawPropExts.value = []; derivedOverrides.value = {}; derivedErrors.value = {};
  loadError.value = ''; loading.value = false;
  if (!typeId.value || !id.value) return;
  loading.value = true;
  try {
    const [m, extProps] = await Promise.all([
      loadMeta(typeId.value),
      staticApi.isReal()
        ? staticApi.get<PageResult<RawPropExt>>(`/object-types/${encodeURIComponent(typeId.value)}/properties`, { query: { page: 1, size: 200 } })
            .then((r) => r.items ?? [])
            .catch(() => [] as RawPropExt[])
        : Promise.resolve([] as RawPropExt[]),
    ]);
    if (my !== seq) return;
    meta.value = m;
    rawPropExts.value = extProps;
    if (m) {
      const needTs = hasTimeseriesPropConfig(m, extProps);
      let g = await inCurrentMode((live) => fetchDetailRow(m, id.value, live, needTs));
      if (my !== seq) return;
      const detailRow = g.row as ExploreDetailRow | null;
      if (!needTs && qaLive.value && detailRow?.timeseriesSpecs?.length && !detailRow.timeseriesLatest) {
        g = await inCurrentMode((live) => fetchDetailRow(m, id.value, live, true));
      }
      if (my === seq) got.value = g;
    }
  } catch (e) { if (my === seq) loadError.value = `加载对象失败：${errText(e)}`; } finally { if (my === seq) loading.value = false; }
}, { immediate: true });
const row = computed(() => got.value?.row ?? null);
const detailRow = computed(() => (got.value?.row ?? null) as ExploreDetailRow | null);
const props = computed(() => meta.value?.properties ?? []);
const pmap = computed(() => new Map(props.value.map((p) => [p.key, p])));

const derivedMap = computed(() => {
  const map = new Map<string, DerivedSpec>();
  const register = (key: string | undefined, d: DerivedSpec | null | undefined) => {
    if (key && d && d.enabled !== false && d.functionCode) map.set(key, d);
  };
  for (const p of props.value) {
    register(p.key, (p as PropMeta & { derivation?: DerivedSpec | null }).derivation);
  }
  for (const p of rawPropExts.value) {
    register(p.api || p.key, p.derivation);
  }
  return map;
});
const hasDerivedProps = computed(() => derivedMap.value.size > 0);
const derivedTip = (key: string) => {
  const d = derivedMap.value.get(key);
  if (!d) return '';
  const mode = d.cacheMode === 'materialized' ? '物化存储' : '按需缓存';
  return `函数派生：${d.functionCode} · ${mode}${d.ttlSeconds ? ` (${d.ttlSeconds}s)` : ''}`;
};

const refreshingDerived = ref(false);
async function refreshDerivedValues() {
  if (!typeId.value || !row.value || !meta.value || refreshingDerived.value || readonly.value) return;
  const ticket = seq;
  const pk = String(row.value.id ?? (row.value as { pk?: unknown }).pk ?? '');
  refreshingDerived.value = true;
  try {
    const res = await staticApi.post<{
      values?: Record<string, unknown>;
      errors?: Array<{ objectId?: string; property?: string; functionCode?: string; error?: string }>;
    }>(
      `/object-types/${encodeURIComponent(typeId.value)}/derived-properties:refresh`,
      { objectIds: pk ? [pk] : undefined },
    );
    if (ticket !== seq) return;
    const rawValues =
      res?.values && typeof res.values === 'object' && !Array.isArray(res.values)
        ? (res.values as Record<string, unknown>)
        : null;
    const byPk = rawValues && pk ? rawValues[pk] : undefined;
    const rowVals: Record<string, unknown> =
      byPk && typeof byPk === 'object' && !Array.isArray(byPk)
        ? (byPk as Record<string, unknown>)
        : rawValues && !Object.values(rawValues).some((v) => v && typeof v === 'object' && !Array.isArray(v))
          ? rawValues
          : {};
    if (Object.keys(rowVals).length) {
      derivedOverrides.value = { ...derivedOverrides.value, ...rowVals };
    }
    const rawErrors = Array.isArray(res?.errors) ? res.errors : [];
    const nextErrors: Record<string, string> = {};
    for (const item of rawErrors) {
      if (item && typeof item === 'object' && typeof item.property === 'string' && item.property.trim()) {
        nextErrors[item.property.trim()] = String(item.error || '派生属性计算失败');
      }
    }
    derivedErrors.value = nextErrors;
    const needTs = hasTimeseriesPropConfig(meta.value, rawPropExts.value) || Boolean(detailRow.value?.timeseriesSpecs?.length);
    const refreshed = await inCurrentMode((live) => fetchDetailRow(meta.value!, id.value, live, needTs));
    if (ticket === seq) got.value = refreshed;
    if (rawErrors.length) {
      const firstErr = String(rawErrors[0]?.error || '部分计算函数执行异常');
      message.warning(
        Object.keys(rowVals).length
          ? `已刷新部分派生属性，另有 ${rawErrors.length} 项失败：${firstErr}`
          : `派生属性计算失败（${rawErrors.length} 项）：${firstErr}`,
      );
    } else {
      message.success('已刷新派生属性计算值');
    }
  } catch (e) {
    if (ticket === seq) message.error(`刷新计算值失败：${errText(e)}`);
  } finally {
    if (ticket === seq) refreshingDerived.value = false;
  }
}

/* 时序测点属性与实时监测曲线 */
const timeseriesSpecs = computed<TimeseriesPropSpec[]>(() => {
  const seen = new Set<string>();
  const out: TimeseriesPropSpec[] = [];
  const collect = (key: string | undefined, name: string | undefined, ts: RawPropExt['timeseriesSpec']) => {
    if (!key || seen.has(key) || !ts || ts.enabled === false) return;
    const ds = (ts.datasourceId || ts.datasourceCode || '').trim();
    const path = (ts.pathOrTable || ts.devicePathTemplate || ts.pathTemplate || ts.path || ts.table || '').trim();
    const meas = (ts.measurement || ts.measurements?.[0] || '').trim();
    if (!ds || !path) return;
    seen.add(key);
    out.push({
      key,
      name: name || pmap.value.get(key)?.name || key,
      datasourceCode: ds,
      pathOrTable: path,
      measurement: meas || key,
      defaultAgg: ts.defaultAgg || ts.agg || 'avg',
      unit: ts.unit || '',
    });
  };
  for (const s of detailRow.value?.timeseriesSpecs ?? []) {
    collect(s.property, s.label, {
      enabled: true,
      datasourceCode: s.datasourceCode,
      pathOrTable: s.pathOrTable,
      measurements: s.measurements,
      agg: s.agg,
      unit: s.unit,
    });
  }
  for (const p of props.value) {
    collect(p.key, p.name, (p as PropMeta & { timeseriesSpec?: RawPropExt['timeseriesSpec'] }).timeseriesSpec);
  }
  for (const p of rawPropExts.value) {
    collect(p.api || p.key, p.name, p.timeseriesSpec);
  }
  return out;
});

type TsWindow = '1h' | '24h' | '7d';
type TsMode = 'downsample' | 'raw_points';
const tsWindow = shallowRef<TsWindow>('24h');
const tsMode = shallowRef<TsMode>('downsample');
const selectedTsKey = shallowRef('');
const tsLoading = shallowRef(false);
const tsError = shallowRef('');
const tsResult = shallowRef<{ columns: string[]; rows: Record<string, unknown>[]; series: Record<string, { ts: number | string; value: number | null }[]>; pointCount?: number } | null>(null);
let tsController: AbortController | undefined;
let tsSeq = 0;

const activeTsSpec = computed(() =>
  timeseriesSpecs.value.find((s) => s.key === selectedTsKey.value) ?? timeseriesSpecs.value[0] ?? null,
);

watch(timeseriesSpecs, (list) => {
  if (!list.length) selectedTsKey.value = '';
  else if (!list.some((s) => s.key === selectedTsKey.value)) selectedTsKey.value = list[0].key;
}, { immediate: true });

function resolveTemplatePath(template: string): string {
  const vals = row.value?.values ?? {};
  const objId = row.value?.id ?? id.value;
  return template.replace(/\{([A-Za-z0-9_.-]+)\}/g, (_, k: string) => {
    const v = vals[k] ?? (k === 'id' ? objId : '');
    return v == null ? '' : String(v);
  });
}

function mapAggOp(raw: string): string {
  const k = (raw || 'avg').trim().toLowerCase();
  if (k === 'last' || k === 'last_value') return 'LAST_VALUE';
  if (k === 'first' || k === 'first_value') return 'FIRST_VALUE';
  if (k === 'max' || k === 'max_value') return 'MAX_VALUE';
  if (k === 'min' || k === 'min_value') return 'MIN_VALUE';
  if (k === 'sum') return 'SUM';
  if (k === 'count') return 'COUNT';
  return 'AVG';
}

async function loadTimeseries() {
  const spec = activeTsSpec.value;
  if (!spec || !row.value || !dataApi.isReal()) {
    tsResult.value = null;
    tsError.value = '';
    return;
  }
  tsController?.abort();
  const controller = new AbortController();
  tsController = controller;
  const my = ++tsSeq;
  tsLoading.value = true;
  tsError.value = '';
  const now = Date.now();
  const spanMs = tsWindow.value === '1h' ? 3_600_000 : tsWindow.value === '7d' ? 7 * 86_400_000 : 86_400_000;
  const interval = tsWindow.value === '1h' ? '1m' : tsWindow.value === '7d' ? '1h' : '10m';
  try {
    const res = await dataApi.post<{
      columns: string[];
      rows: Record<string, unknown>[];
      series: Record<string, { ts: number | string; value: number | null }[]>;
      pointCount?: number;
    }>(
      '/timeseries/query',
      {
        datasourceCode: spec.datasourceCode,
        pathOrTable: resolveTemplatePath(spec.pathOrTable),
        measurements: spec.measurement ? [spec.measurement] : [],
        mode: tsMode.value,
        agg: mapAggOp(spec.defaultAgg),
        startTime: new Date(now - spanMs).toISOString(),
        endTime: new Date(now).toISOString(),
        interval: tsMode.value === 'downsample' ? interval : undefined,
        limit: 500,
      },
      { signal: controller.signal },
    );
    if (my === tsSeq && !controller.signal.aborted) tsResult.value = res;
  } catch (e) {
    if (my === tsSeq && !controller.signal.aborted && (e as Error)?.name !== 'AbortError') {
      tsResult.value = null;
      tsError.value = errText(e);
    }
  } finally {
    if (my === tsSeq) tsLoading.value = false;
  }
}

watch([activeTsSpec, tsWindow, tsMode, () => row.value?.id, tab], () => {
  if (tab.value === 'overview' && activeTsSpec.value && row.value) void loadTimeseries();
}, { immediate: true });

onBeforeUnmount(() => {
  tsController?.abort();
});

const tsChartOption = computed(() => {
  const res = tsResult.value;
  const spec = activeTsSpec.value;
  if (!res || !spec) return null;
  const seriesEntries = Object.entries(res.series ?? {}).filter(([, pts]) => Array.isArray(pts) && pts.length > 0);
  if (seriesEntries.length) {
    const allTs = Array.from(new Set(seriesEntries.flatMap(([, pts]) => pts.map((p) => p.ts)))).sort((a, b) => Number(a) - Number(b));
    const labels = allTs.map((t) => {
      const formatted = formatDateTime(typeof t === 'number' ? new Date(t).toISOString() : String(t));
      return tsWindow.value === '1h' ? formatted.slice(11, 19) : formatted.slice(5, 16);
    });
    const series = seriesEntries.map(([col, pts]) => {
      const byTs = new Map(pts.map((p) => [p.ts, p.value]));
      const shortName = col.includes('.') ? col.split('.').pop() || col : col;
      return {
        name: spec.unit ? `${shortName} (${spec.unit})` : shortName,
        type: 'line',
        smooth: true,
        showSymbol: allTs.length <= 24,
        symbolSize: 5,
        areaStyle: seriesEntries.length === 1 ? { opacity: 0.14 } : undefined,
        data: allTs.map((t) => byTs.get(t) ?? null),
      };
    });
    return {
      grid: { left: 48, right: 16, top: series.length > 1 ? 30 : 14, bottom: 26 },
      tooltip: { trigger: 'axis' },
      ...(series.length > 1 ? { legend: { top: 0, right: 8 } } : {}),
      xAxis: { type: 'category', boundaryGap: false, data: labels, axisTick: { show: false } },
      yAxis: { type: 'value', name: spec.unit || undefined, splitNumber: 4 },
      series,
    };
  }
  if (res.rows?.length) {
    const valueCols = (res.columns ?? []).filter((c) => !['time', 'timestamp', 'bucket'].includes(c.toLowerCase()));
    const labels = res.rows.map((r) => {
      const raw = r.timestamp ?? r.time ?? r.bucket ?? '';
      return formatDateTime(typeof raw === 'number' ? new Date(raw).toISOString() : String(raw)).slice(5, 16);
    });
    const series = valueCols.map((col) => ({
      name: spec.unit ? `${col} (${spec.unit})` : col,
      type: 'line',
      smooth: true,
      showSymbol: labels.length <= 24,
      symbolSize: 5,
      areaStyle: valueCols.length === 1 ? { opacity: 0.14 } : undefined,
      data: res.rows.map((r) => (typeof r[col] === 'number' ? r[col] : r[col] == null ? null : Number(r[col]))),
    }));
    if (!series.length) return null;
    return {
      grid: { left: 48, right: 16, top: series.length > 1 ? 30 : 14, bottom: 26 },
      tooltip: { trigger: 'axis' },
      ...(series.length > 1 ? { legend: { top: 0, right: 8 } } : {}),
      xAxis: { type: 'category', boundaryGap: false, data: labels, axisTick: { show: false } },
      yAxis: { type: 'value', name: spec.unit || undefined, splitNumber: 4 },
      series,
    };
  }
  return null;
});

const shown = (p: PropMeta) => p.visibility !== 'hidden' && p.key !== meta.value?.titleProp;
const val = (p: PropMeta) => {
  if (p.sensitive) return '已脱敏';
  let rawVal = p.key in derivedOverrides.value ? derivedOverrides.value[p.key] : row.value?.values[p.key];
  if (rawVal == null) {
    const latestRow = detailRow.value?.timeseriesLatest?.[p.key]?.latest;
    if (latestRow && typeof latestRow === 'object') {
      const rec = latestRow as Record<string, unknown>;
      if (rec.Value !== undefined && rec.Value !== null) {
        rawVal = rec.Value;
      } else if (rec.value !== undefined && rec.value !== null) {
        rawVal = rec.value;
      } else {
        const metaCols = new Set(['time', 'timestamp', 'bucket', 'timeseries', 'datatype', 'data_type']);
        const valueKey = Object.keys(rec).find((k) => !metaCols.has(k.toLowerCase()));
        if (valueKey) rawVal = rec[valueKey];
      }
    }
  }
  return fmtVal(p, rawVal);
};
const prominent = computed(() => props.value.filter((p) => shown(p) && !isLongText(p) && p.visibility === 'prominent'));
/** 长文本单独成区（每个属性一区，按属性顺序），不进标题行和分组表格 */
const longTexts = computed(() => props.value.filter((p) => shown(p) && isLongText(p)));
const groups = computed(() => {
  const g = new Map<string, PropMeta[]>();
  props.value.filter((p) => shown(p) && !isLongText(p) && p.visibility !== 'prominent').forEach((p) => g.set(p.group, [...(g.get(p.group) ?? []), p]));
  return [...g].map(([title, fields]) => ({ title, fields }));
});

/* 面包屑：回到搜索结果，保留筛选（上次搜的是别的类型就回到本类型） */
const back = computed<LocationQueryRaw>(() => {
  let q: LocationQueryRaw = {};
  try { q = JSON.parse(sessionStorage.getItem(`obj-search:last:${currentApiContext().ontologyId}`) || '{}'); } catch { q = {}; }
  return { ...(q.type === typeId.value ? q : { type: typeId.value }), ...contextQuery() };
});
const backLabel = computed(() => {
  const f = back.value.f || back.value.kw ? '（带筛选）' : '';
  return `对象搜索${meta.value ? ` · ${meta.value.name}` : ''}${f}`;
});
const goBack = () => router.push({ path: '/use/objects/search', query: typeId.value ? back.value : {} });

/* 关联对象：每条关系取前 REL_SIZE 个 */
const REL_SIZE = qaReal() ? 10 : 5;
interface RelGroup { link: LinkMeta; meta: TypeMeta | null; items: ExploreRow[]; total: number; page?: number; otherFilterable?: boolean; state: 'ok' | 'unbound' | 'unsupported' | 'nokey' | 'denied' | 'error' }
const rels = ref<RelGroup[]>([]);
const relatedLoading = ref(false), relatedError = ref('');
let relatedSeq = 0;
const typeNames = ref<Record<string, string>>({});
let namesSeq = 0;
watch(metaContextKey, async () => {
  const my = ++namesSeq;
  typeNames.value = {};
  try { const ts = await listTypes(); if (my === namesSeq) typeNames.value = Object.fromEntries(ts.map((t) => [t.id, t.name])); }
  catch (e) { if (my === namesSeq) message.error(`对象类型加载失败：${errText(e)}`); }
}, { immediate: true });
watch([row, tab, metaContextKey], async () => {
  const ticket = ++relatedSeq;
  rels.value = [];
  relatedError.value = ''; relatedLoading.value = false;
  if (tab.value !== 'related' || !row.value || !meta.value) return;
  const my = seq; const r = row.value;
  if (qaLive.value) {
    relatedLoading.value = true;
    try {
      const groups = await exploreRelated(meta.value.id, r.id, { size: REL_SIZE });
      if (ticket === relatedSeq) rels.value = groups.map((g) => ({ link: { id: g.linkId, label: g.label, other: g.other, thisProp: g.thisProp ?? '', otherProp: g.otherProp ?? '', many: true }, meta: null, items: g.items, total: g.total, page: g.page, otherFilterable: g.otherFilterable, state: g.state }));
    } catch (e) { if (ticket === relatedSeq) relatedError.value = `关联对象加载失败：${errText(e)}`; }
    finally { if (ticket === relatedSeq) relatedLoading.value = false; }
    return;
  }
  const out = await Promise.all(linksOf(meta.value.id).map(async (link): Promise<RelGroup> => {
    const g: RelGroup = { link, meta: null, items: [], total: 0, state: 'ok' };
    const v = r.values[link.thisProp];
    if (v == null) return { ...g, state: 'nokey' };
    try {
      const om = await loadMeta(link.other);
      g.meta = om;
      if (!om) return { ...g, state: 'unbound' };
      if (link.otherProp === om.pkProp) {
        const one = await inCurrentMode((live) => getRow(om, String(v), live, scope));
        return { ...g, items: one.row ? [one.row] : [], total: one.row ? 1 : 0, state: !one.bound ? 'unbound' : one.denied ? 'denied' : 'ok' };
      }
      if (!om.properties.find((p) => p.key === link.otherProp)?.filterable) return { ...g, state: 'nokey' };
      const res = await inCurrentMode((live) => searchRows(om, { kw: '', filters: { [link.otherProp]: [String(v)] }, sort: '', page: 1, size: REL_SIZE }, live, scope));
      return { ...g, items: res.items, total: res.total, state: res.bound ? 'ok' : 'unbound' };
    } catch { return { ...g, state: 'error' }; }
  }));
  if (my === seq && ticket === relatedSeq) rels.value = out;
}, { immediate: true });
const relNote: Record<RelGroup['state'], string> = { ok: '暂无', unbound: '对端类型未接入数据', unsupported: '此关系暂不可查询', nokey: '没有关联键值，或对端属性不支持按值查找', denied: '范围外，无权查看', error: '加载失败' };
async function relatedPage(group: RelGroup, page: number) {
  const ticket = relatedSeq;
  if (!qaLive.value || !meta.value || !row.value || relatedLoading.value) return;
  relatedLoading.value = true; relatedError.value = '';
  try {
    const result = await exploreRelated(meta.value.id, row.value.id, { link: group.link.id, page, size: REL_SIZE });
    if (ticket === relatedSeq && result[0]) { const g = result[0]; Object.assign(group, { items: g.items, total: g.total, page: g.page, state: g.state }); }
  } catch (e) { if (ticket === relatedSeq) relatedError.value = `关联对象加载失败：${errText(e)}`; }
  finally { if (ticket === relatedSeq) relatedLoading.value = false; }
}
const openRel = (g: RelGroup, r: ExploreRow) => router.push({ path: '/use/objects/detail', query: { ...contextQuery(), type: g.link.other, id: r.id } });
const canJumpRel = (g: RelGroup) =>
  !qaLive.value
    ? g.total > g.items.length
    : Boolean(g.otherFilterable && g.link.thisProp && g.link.otherProp && row.value?.values[g.link.thisProp] != null);
const moreRel = (g: RelGroup) => {
  const v = g.link.thisProp ? row.value?.values[g.link.thisProp] : undefined;
  const query: LocationQueryRaw = { ...contextQuery(), type: g.link.other };
  if (g.link.otherProp && v != null && (!qaLive.value || g.otherFilterable)) {
    query.f = JSON.stringify({ [g.link.otherProp]: [String(v)] });
  }
  router.push({ path: '/use/objects/search', query });
};

/* 动作：公共确认卡。演示模式提示“已提交”；真接口模式动作执行接口还没有，不假装成功 */
const realActions = ref<LaunchAction[]>([]), actionError = ref('');
let actionSeq = 0;
watch([typeId, dynamicContextKey], async () => {
  const n = ++actionSeq; realActions.value = []; actionError.value = '';
  if (!dynamicApi.isReal() || !typeId.value) return;
  try { const rows = await listLaunchActions(); if (n === actionSeq) realActions.value = rows.filter(a => a.kind === typeId.value); }
  catch (e) { if (n === actionSeq) actionError.value = errText(e); }
}, { immediate: true });
const actions = computed(() => dynamicApi.isReal()
  ? realActions.value.map(a => ({ id: a.id, name: a.name, desc: a.reason ?? '', approval: a.approval, available: a.available }))
  : (meta.value ? actionsOf(meta.value).map(a => ({ ...a, available: true })) : []));
const metrics = computed(() => (meta.value ? metricsOf(meta.value) : []));
const done = reactive<Record<string, string>>({});
watch(() => `${typeId.value}:${id.value}`, () => { Object.keys(done).forEach((k) => delete done[k]); });
const actOff = computed(() => (readonly.value ? reason.value : ''));
async function run(a: { id: string; name: string; desc: string; approval: string }) {
  if (actOff.value || !meta.value || !row.value) return;
  if (qaWriteReal.value) {
    await router.push({ path: '/use/ops/actions', query: { ...contextQuery(), launch: a.id, launchObj: row.value.id } });
    return;
  }
  const ok = await confirm.ask({ title: a.name, target: `${meta.value.name} ${row.value.title}（${row.value.id}）`, impact: a.desc, tag: '待确认', okText: '确认并执行' });
  if (!ok) return;
  done[a.id] = '已提交（演示）';
  message.success('演示数据：已提交，不会真的执行');
}

/* 对它提问：当前页浮层 */
const askOpen = ref(false);
const askInitial = ref('');
const askSugs = computed(() => {
  if (!meta.value || !row.value) return [];
  if (qaLive.value) {
    const specific = (meta.value.scopeQuestions ?? []).filter((s) => s !== '对象数量');
    return [
      '概括当前对象的关键属性与业务状态',
      '查看关联上下游对象与单据情况',
      ...specific.slice(0, 2),
    ];
  }
  return [
    ...metrics.value.slice(0, 3).map((m) => `${row.value!.title}的${m.name}是多少？`),
    ...meta.value.sampleQuestions.slice(0, 2),
  ];
});
const askScope = computed<AskScope>(() => ({
  kind: typeId.value, label: `${meta.value?.name ?? ''} ${row.value?.title ?? ''}`, conds: [], ids: [id.value],
  single: { kind: typeId.value, id: id.value, title: row.value?.title ?? '' },
}));
const askOff = computed(() => readonly.value && !pv.active.value);
function ask(q = '') { askInitial.value = q; askOpen.value = true; }
</script>

<template>
  <div v-if="!typeId || !id" class="panel od-missing">
    <a-empty description="没有指定对象，请从对象搜索里选择一个对象"><a-button type="primary" @click="goBack">去对象搜索</a-button></a-empty>
  </div>
  <div v-else-if="loading" class="panel od-missing"><a-spin /></div>
  <div v-else-if="loadError" class="panel od-missing"><a-alert type="error" :message="loadError" show-icon /><a-button @click="goBack">返回对象搜索</a-button></div>
  <div v-else-if="!meta" class="panel od-missing"><a-empty :description="`没有这个对象类型：${typeId}`"><a-button @click="goBack">返回对象搜索</a-button></a-empty></div>
  <div v-else-if="got && !got.bound" class="panel od-missing"><a-empty :description="`未接入数据：「${meta.name}」还没有绑定数据表`"><a-button @click="goBack">返回对象搜索</a-button></a-empty></div>
  <div v-else-if="got?.denied" class="panel od-missing">
    <a-empty :description="pv.active.value ? `${pv.userName.value} 无权查看这个${meta.name}（${pv.scopeLabel(meta.name)}）` : `这个${meta.name}不在你的数据范围内`"><a-button @click="goBack">返回对象搜索</a-button></a-empty>
  </div>
  <div v-else-if="!row" class="panel od-missing"><a-empty :description="`没有找到${meta.name} ${id}`"><a-button @click="goBack">返回对象搜索</a-button></a-empty></div>
  <div v-else class="od">
    <div class="panel od-head">
      <button type="button" class="ui-text-btn od-back t-12" @click="goBack"><LeftOutlined /> {{ backLabel }}</button>
      <div class="od-title">
        <span class="t-20 fw-600 od-name" :title="row.title">{{ row.title }}</span>
        <a-tag class="od-kind">{{ meta.name }}</a-tag><a-tag v-if="got?.mirrorCompleteness === 'partial'">部分同步</a-tag>
        <span v-if="currentApiContext().ver" class="c-3 t-12" title="按该版本定义查询当前数据">当前实例</span>
        <span class="od-brief od-ell" :title="prominent.map((p) => `${p.name} ${val(p)}`).join('　')">
          <span v-for="p in prominent" :key="p.key">
            <span class="c-2">{{ p.name }}</span>
            <a-tooltip v-if="derivedMap.has(p.key)" :title="derivedTip(p.key)"><span class="od-derived-pill">派生</span></a-tooltip>
            <a-tooltip v-if="derivedErrors[p.key]" :title="derivedErrors[p.key]"><span class="od-derived-err">计算失败</span></a-tooltip>
            <span class="num"> {{ val(p) }}</span>
          </span>
        </span>
        <a-tooltip v-if="hasDerivedProps && staticApi.isReal()" :title="readonly ? reason : '重新计算当前对象的函数派生属性'">
          <a-button size="small" class="od-refresh-btn" :loading="refreshingDerived" :disabled="readonly" @click="refreshDerivedValues">
            <ReloadOutlined />刷新计算值
          </a-button>
        </a-tooltip>
        <span v-if="pv.active.value" class="od-cut t-12 c-2">{{ pv.userName.value }} 的{{ pv.scopeLabel(meta.name) }}</span>
      </div>
    </div>

    <div class="od-row">
      <div class="panel od-main">
        <a-tabs v-model:active-key="tab" class="od-tabs">
          <a-tab-pane key="overview" tab="概览" />
          <a-tab-pane key="related" tab="关联对象" />
        </a-tabs>
        <div class="od-body">
          <template v-if="tab === 'overview'">
            <!-- 实时时序监测曲线（当对象类型含 timeseriesSpec 属性时展示） -->
            <div v-if="timeseriesSpecs.length" class="od-sec od-ts-card">
              <div class="od-ts-head">
                <div class="od-ts-title-group">
                  <span class="t-16 fw-600">实时时序监测曲线</span>
                  <a-select
                    v-if="timeseriesSpecs.length > 1"
                    v-model:value="selectedTsKey"
                    size="small"
                    class="od-ts-select"
                    :options="timeseriesSpecs.map((s) => ({ value: s.key, label: s.unit ? `${s.name} (${s.unit})` : s.name }))"
                  />
                  <span v-else-if="activeTsSpec" class="od-ts-meas t-12 c-2">
                    {{ activeTsSpec.name }}<template v-if="activeTsSpec.unit">（{{ activeTsSpec.unit }}）</template>
                  </span>
                </div>
                <div class="od-ts-controls">
                  <a-segmented
                    v-model:value="tsWindow"
                    size="small"
                    :options="[
                      { label: '1h', value: '1h' },
                      { label: '24h', value: '24h' },
                      { label: '7d', value: '7d' },
                    ]"
                  />
                  <a-segmented
                    v-model:value="tsMode"
                    size="small"
                    :options="[
                      { label: '降采样', value: 'downsample' },
                      { label: '明细', value: 'raw_points' },
                    ]"
                  />
                  <a-button size="small" :loading="tsLoading" aria-label="刷新时序曲线" @click="loadTimeseries">
                    <ReloadOutlined />
                  </a-button>
                </div>
              </div>
              <a-alert v-if="tsError" type="warning" show-icon :message="tsError" class="od-ts-alert">
                <template #action><a-button size="small" @click="loadTimeseries">重试</a-button></template>
              </a-alert>
              <a-spin v-else :spinning="tsLoading">
                <div v-if="tsChartOption" class="od-ts-chart">
                  <EChart :option="tsChartOption" />
                </div>
                <div v-else class="od-ts-empty">
                  <a-empty description="当前时间窗口暂无时序监测数据" />
                </div>
              </a-spin>
            </div>

            <div v-if="metrics.length" class="od-sec">
              <div class="t-16 fw-600 od-sec-title">相关指标</div>
              <div class="od-mets">
                <template v-for="m in metrics" :key="m.id">
                  <a-tooltip :title="askOff ? reason : '对当前对象提问'">
                    <a-button size="small" :disabled="askOff" @click="ask(`${row.title}的${m.name}是多少？`)">{{ m.name }}<span v-if="m.unit" class="c-3">（{{ m.unit }}）</span></a-button>
                  </a-tooltip>
                </template>
              </div>
            </div>
            <div v-for="g in groups" :key="g.title" class="od-sec">
              <div class="t-16 fw-600 od-sec-title">{{ g.title }}</div>
              <a-descriptions bordered size="small" :column="3" :label-style="{ width: '132px' }">
                <a-descriptions-item v-for="p in g.fields" :key="p.key">
                  <template #label>
                    <span class="od-prop-lbl">
                      <span>{{ propLabel(p) }}</span>
                      <a-tooltip v-if="derivedMap.has(p.key)" :title="derivedTip(p.key)"><span class="od-derived-pill">派生</span></a-tooltip>
                      <a-tooltip v-if="derivedErrors[p.key]" :title="derivedErrors[p.key]"><span class="od-derived-err">计算失败</span></a-tooltip>
                    </span>
                  </template>
                  <a-tooltip v-if="p.desc" :title="p.desc"><span :class="{ 'c-3': p.sensitive }">{{ val(p) }}</span></a-tooltip>
                  <span v-else :class="{ 'c-3': p.sensitive }">{{ val(p) }}</span>
                </a-descriptions-item>
              </a-descriptions>
            </div>
            <div v-for="p in longTexts" :key="p.key" class="od-sec">
              <div class="t-16 fw-600 od-sec-title">
                <a-tooltip v-if="p.desc" :title="p.desc"><span>{{ propLabel(p) }}</span></a-tooltip>
                <template v-else>{{ propLabel(p) }}</template>
                <a-tooltip v-if="derivedMap.has(p.key)" :title="derivedTip(p.key)"><span class="od-derived-pill">派生</span></a-tooltip>
                <a-tooltip v-if="derivedErrors[p.key]" :title="derivedErrors[p.key]"><span class="od-derived-err">计算失败</span></a-tooltip>
              </div>
              <div class="od-lt t-14" :class="{ 'c-3': p.sensitive }">{{ val(p) }}</div>
            </div>
          </template>
          <div v-else class="od-rels">
            <a-alert v-if="relatedError" type="error" :message="relatedError" show-icon />
            <a-spin v-if="relatedLoading" />
            <a-empty v-else-if="!relatedError && !rels.length" description="这个类型没有已发布的关系" />
            <div v-for="g in rels" :key="g.link.id" class="od-rel">
              <div class="od-rel-head"><span class="fw-600">{{ g.link.label }} <span class="c-3 t-12">{{ typeNames[g.link.other] ?? g.link.other }}</span></span>
                <button v-if="g.state === 'ok' && g.total > 0 && canJumpRel(g)" type="button" class="ui-text-btn t-12" @click="moreRel(g)">{{ qaLive ? `筛选查看（${g.total}）` : `全部 ${g.total} 个` }}</button></div>
              <div v-for="r in g.items" :key="r.id" class="od-rel-row"><button type="button" class="ui-text-btn od-ell od-rel-link" @click="openRel(g, r)">{{ r.title }}</button><span class="c-3 num t-12">{{ r.id }}</span></div>
              <div v-if="!g.items.length" class="od-rel-deny t-12 c-3">{{ relNote[g.state] }}</div>
              <AppPagination v-if="qaLive && g.state === 'ok' && g.total" :page="g.page || 1" :size="REL_SIZE" :total="g.total" variant="simple" :empty="false" :inert="relatedLoading || undefined" @update:page="(p: number) => relatedPage(g, p)" />
            </div>
          </div>
        </div>
      </div>

      <div class="od-side">
        <div class="panel">
          <div class="panel-head"><span class="t-16 fw-600">可执行动作</span></div>
          <div class="od-acts">
            <a-alert v-if="actionError" type="error" :message="`动作加载失败：${actionError}`" show-icon />
            <div v-else-if="!actions.length" class="c-3 t-12 od-act">这个类型没有可发起的动作</div>
            <div v-for="a in actions" :key="a.id" class="od-act">
              <a-tooltip :title="a.desc" placement="left"><span class="od-act-main od-ell">{{ a.name }}</span></a-tooltip>
              <span v-if="done[a.id]" class="c-3 od-act-state">{{ done[a.id] }}</span>
              <a-tooltip v-else :title="actOff || a.desc || undefined"><a-button size="small" :disabled="!!actOff || !a.available" @click="run(a)">发起</a-button></a-tooltip>
            </div>
          </div>
        </div>
        <div class="panel">
          <div class="panel-head"><span class="t-16 fw-600">对它提问</span></div>
          <div class="od-asks">
            <a-tooltip v-for="q in askSugs" :key="q" :title="askOff ? reason : undefined">
              <a-button class="od-ask" :disabled="askOff" @click="ask(q)">{{ q }}</a-button>
            </a-tooltip>
            <a-tooltip :title="askOff ? reason : undefined">
              <a-button type="link" class="od-ask-free" :disabled="askOff" @click="ask()"><MessageOutlined /> 自己输入问题</a-button>
            </a-tooltip>
          </div>
        </div>
      </div>
    </div>

    <ObjAskModal v-model:open="askOpen" :scope="askScope" :suggestions="askSugs" :initial="askInitial" />
  </div>
</template>

<style scoped>
.od { display: flex; flex-direction: column; gap: var(--gap); height: 100%; min-height: 0; }
.od-missing { height: 100%; justify-content: center; }
.od-head { padding: 12px 16px; gap: 4px; flex: none; }
.od-back { align-self: flex-start; }
.od-title { display: flex; align-items: center; gap: 12px; min-width: 0; }
.od-name { flex: 0 1 auto; min-width: 0; max-width: 50%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.od-kind { margin: 0; }
.od-cut { margin-left: auto; }
.od-brief { flex: 0 1 auto; min-width: 0; white-space: nowrap; }
.od-brief > span + span { margin-left: 16px; }
.od-row { flex: 1; min-height: 0; display: flex; gap: var(--gap); }
.od-main { flex: 1; min-width: 0; }
.od-tabs { flex: none; padding: 0 16px; }
.od-tabs :deep(.ant-tabs-nav) { margin: 0; }
.od-body { flex: 1; min-height: 0; overflow: auto; display: flex; flex-direction: column; padding: 12px 16px; }
.od-sec + .od-sec { margin-top: 16px; }
.od-sec-title { margin-bottom: 8px; }
.od-lt { padding: 8px 12px; border: var(--border); border-radius: var(--radius); white-space: pre-wrap; word-break: break-word; max-height: 320px; overflow: auto; }
.od-lt-desc { margin-left: 8px; font-weight: var(--fw-regular); cursor: help; }
.od-mets { display: flex; flex-wrap: wrap; gap: 8px; }
.od-rels { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; align-content: start; }
.od-rel { border: var(--border); border-radius: var(--radius); padding: 4px 12px 8px; }
.od-rel-head { display: flex; justify-content: space-between; align-items: center; height: 36px; border-bottom: var(--border); }
.od-rel-deny { padding: 8px 0; }
.od-rel-row { display: flex; align-items: center; gap: 12px; height: 32px; }
.od-ell { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.od-rel-link { display: block; }
.od-side { width: 340px; flex: none; display: flex; flex-direction: column; gap: var(--gap); }
.od-acts { padding: 4px 0; }
.od-act { display: flex; align-items: center; gap: 12px; padding: 8px 16px; }
.od-act-main { flex: 1; min-width: 0; }
.od-act-state { flex: none; }
.od-asks { padding: 12px 16px; display: flex; flex-direction: column; gap: 8px; align-items: stretch; }
.od-ask { text-align: left; white-space: normal; height: auto; padding: 4px 12px; }
.od-ask-free { align-self: flex-start; padding: 0; }
.od-refresh-btn { flex: none; margin-left: auto; }
.od-prop-lbl { display: inline-flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.od-derived-pill { display: inline-flex; align-items: center; height: 20px; padding: 0 6px; margin-left: 4px; border-radius: 5px; background: var(--brand-chip-bg); color: var(--brand-chip-text, var(--brand)); font-size: 12px; font-weight: 500; line-height: 1; }
.od-derived-err { display: inline-flex; align-items: center; height: 20px; padding: 0 6px; margin-left: 4px; border-radius: 5px; background: var(--error-chip-bg); color: var(--error); font-size: 12px; font-weight: 500; line-height: 1; }
.od-ts-card { padding: 14px 16px; border: var(--border); border-radius: var(--radius-panel); background: var(--surface-subtle); }
.od-ts-head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; margin-bottom: 12px; }
.od-ts-title-group, .od-ts-controls { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.od-ts-select { min-width: 160px; }
.od-ts-meas { padding: 2px 8px; border-radius: 6px; background: var(--soft-chip-bg); }
.od-ts-alert { margin-bottom: 8px; }
.od-ts-chart { width: 100%; height: 240px; }
.od-ts-empty { padding: 20px 0; }
</style>
