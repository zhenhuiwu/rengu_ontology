<script setup lang="ts">
/**
 * 对象类型的实例数据视图，元数据驱动（backend/docs/backend/generic-object-explorer.md）：
 * 关键词只查可搜索属性；左侧分面为可筛选属性（枚举带计数 / 时间和数值给区间）。
 * 结果表 = 标题列 + listed 属性列，只有 sortable 属性能排序。页面里不写任何具体对象类型、字段或筛选项。
 * 查询状态的 URL 参数统一使用 data 前缀；行点击打开全局对象详情抽屉。
 * 取数见 objMeta.ts 和 objRows.ts；真实数据、分面和计数使用同一查询，失败直接提示。
 * 预览（?previewAs=）：行和计数只含被预览用户范围内的数据，导出只读，提问照常。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useRoute, useRouter, type LocationQueryRaw } from 'vue-router';
import { currentApiContext, isApiError } from '@/api/http';
import { fitColumns } from '@/tableColumns';
import { message } from 'ant-design-vue';
import { DownloadOutlined, MessageOutlined, LockOutlined } from '@ant-design/icons-vue';
import AppPagination from '@/components/AppPagination.vue';
import { useDrawer } from '@/composables/useDrawer';
import { usePreview } from '@/composables/usePreview';
import { usePagedQuery } from '@/composables/usePagedQuery';
import { qaReal } from '@/api/qa';
import { fmtInt } from '@/mock/format';
import type { AskScope } from '@/mock/objects-qa';
import ObjAskModal from './parts/ObjAskModal.vue';
import InfoTip from '@/components/InfoTip.vue';
import * as objApi from '@/api/qaObjects';
import { errText } from '../qa/useQaSession';
import { loadMeta, metaContextKey, fmtVal, propLabel, isNumeric, type TypeMeta, type Filters, type FacetMeta, type PropMeta } from './objMeta';
import { searchRows, mockMatched, type RowsResult } from './objRows';

const props = defineProps<{ objectType: string }>();
const route = useRoute();
const router = useRouter();
const drawer = useDrawer();
const pv = usePreview();
const qaLive = computed(qaReal);
const qs = (k: string) => { const v = route.query[`data${k}`]; return String(Array.isArray(v) ? v[0] ?? '' : v ?? ''); };
const patch = (p: Record<string, string | null>) => {
  const q: LocationQueryRaw = { ...route.query };
  Object.entries(p).forEach(([name, v]) => {
    const key = `data${name}`;
    if (v == null || v === '') delete q[key]; else q[key] = v;
  });
  router.replace({ query: q });
};

/* 类型与元数据 */
const metaError = ref(''), searchError = ref('');
const loadError = computed(() => metaError.value || searchError.value);
const contextKey = computed(metaContextKey);
const typeId = computed(() => props.objectType);
const meta = ref<TypeMeta | null>(null);
let metaSeq = 0;
watch([typeId, contextKey], async ([id]) => {
  const my = ++metaSeq;
  meta.value = null; metaError.value = '';
  if (!id) return;
  try { const m = await loadMeta(id, false); if (my === metaSeq) { meta.value = m; if (!m) metaError.value = '当前本体中没有此已发布对象类型'; } }
  catch (e) { if (my === metaSeq) metaError.value = `对象元数据加载失败：${errText(e)}`; }
}, { immediate: true });
const pmap = computed(() => new Map((meta.value?.properties ?? []).map((p) => [p.key, p])));
const prop = (k: string) => pmap.value.get(k);
const hasSearchable = computed(() => !meta.value || meta.value.properties.some((p) => p.searchable && !p.sensitive));
const kwPlaceholder = computed(() =>
  !hasSearchable.value
    ? '当前对象未配置可搜索属性'
    : meta.value?.kwPlaceholder || meta.value?.properties.filter((p) => p.searchable && !p.sensitive).slice(0, 3).map((p) => p.name).join(' / ') || '关键词',
);

/* 条件：关键词 + 筛选（JSON 放 URL 的 f）+ 排序 */
const kwInput = ref(qs('kw'));
watch(() => route.query.datakw, () => { kwInput.value = qs('kw'); });
const kw = computed(() => qs('kw').trim());
const canShowPendingWrites = computed(() => qaLive.value && !currentApiContext().ver);
const includePendingOverlay = computed({
  get: () => canShowPendingWrites.value && qs('pendingWritebacks') === '1',
  set: (checked: boolean) => patch({ pendingWritebacks: checked ? '1' : null, page: null }),
});
const filters = computed<Filters>(() => { try { const f = JSON.parse(qs('f') || '{}'); return f && typeof f === 'object' ? f : {}; } catch { return {}; } });
const setFilter = (k: string, v: Filters[string] | null) => {
  const f = { ...filters.value };
  const empty = v == null || (Array.isArray(v) ? !v.length : v.min == null && v.max == null);
  if (empty) delete f[k]; else f[k] = v;
  patch({ f: Object.keys(f).length ? JSON.stringify(f) : null, page: null });
};
const sort = computed(() => qs('sort'));
const filterSig = computed(() => JSON.stringify([typeId.value, kw.value, filters.value, sort.value, includePendingOverlay.value]));
const pq = usePagedQuery({ defaultSize: qaReal() ? 10 : 16, filters: filterSig, prefix: 'data' });

/* 结果 */
const res = ref<RowsResult | null>(null);
const loading = ref(false);
let seq = 0;
let searchRequest: AbortController | undefined;
let facetsKey = '';
let lastFacets: FacetMeta[] = [];
async function load(background = false) {
  const my = ++seq;
  searchRequest?.abort();
  searchRequest = undefined;
  const ctx = contextKey.value;
  const m = meta.value;
  if (!background) searchError.value = '';
  if (!m) { res.value = null; loading.value = false; return; }
  if (!background) loading.value = true;
  searchRequest = new AbortController();
  const key = JSON.stringify([ctx, m.id, kw.value, filters.value, includePendingOverlay.value]);
  const q = {
    kw: kw.value, filters: filters.value, sort: sort.value, page: pq.page.value, size: pq.size.value,
    withFacets: background || key !== facetsKey, includePendingOverlay: includePendingOverlay.value,
  };
  try {
    const r = await searchRows(m, q, qaLive.value, pv.scopeOf, searchRequest.signal);
    if (my === seq && ctx === contextKey.value && m === meta.value) {
      if (q.withFacets) { lastFacets = r.facets; facetsKey = key; }
      searchError.value = '';
      res.value = { ...r, facets: lastFacets };
      if (r.page && r.page !== pq.page.value) pq.page.value = r.page;
    }
  } catch (e) {
    if (my !== seq || ctx !== contextKey.value || m !== meta.value || (e as Error)?.name === 'AbortError') return;
    if (!background || (isApiError(e) && [401, 403, 404].includes(e.status))) {
      res.value = null;
      searchError.value = `对象搜索失败：${errText(e)}`;
    }
  } finally {
    if (my === seq) { searchRequest = undefined; loading.value = false; }
  }
}
watch([meta, qaLive, filterSig, pq.page, pq.size, () => pv.userName.value], () => { void load(); }, { immediate: true });
watch(includePendingOverlay, (enabled, _, onCleanup) => {
  if (!enabled) return;
  const timer = window.setInterval(() => {
    if (!document.hidden && !searchRequest && meta.value) void load(true);
  }, 10_000);
  onCleanup(() => window.clearInterval(timer));
}, { immediate: true });
onBeforeUnmount(() => { ++seq; ++metaSeq; searchRequest?.abort(); });
const total = computed(() => res.value?.total ?? 0);
const bound = computed(() => res.value?.bound ?? true);
const facets = computed(() => (res.value?.facets ?? []).filter((f) => prop(f.key)));
const enumSel = (k: string) => { const f = filters.value[k]; return Array.isArray(f) ? f : []; };
const rangeSel = (k: string) => { const f = filters.value[k]; return f && !Array.isArray(f) ? f : {}; };
function toggle(k: string, v: string, on: boolean) {
  const cur = new Set(enumSel(k));
  if (on) cur.add(v); else cur.delete(v);
  setFilter(k, [...cur]);
}
const showAll = ref<Record<string, boolean>>({});
const FACET_TOP = 8;
const facetVals = (f: FacetMeta) => (f.kind === 'enum' ? (showAll.value[f.key] ? f.values : f.values.slice(0, FACET_TOP)) : []);
const rangeHint = (f: FacetMeta) => (f.kind === 'range' && f.min != null ? `${fmtVal(prop(f.key), f.min)} ~ ${fmtVal(prop(f.key), f.max)}` : '');
const dateRange = (k: string) => { const r = rangeSel(k); return r.min || r.max ? [r.min ?? null, r.max ?? null] : null; };
const onDate = (k: string, v: [string, string] | null) => setFilter(k, v ? { min: v[0] || null, max: v[1] || null } : null);
const onNum = (k: string, side: 'min' | 'max', v: number | null) => setFilter(k, { ...rangeSel(k), [side]: v ?? null });

const conds = computed(() => Object.entries(filters.value).filter(([k]) => prop(k)).map(([k, f]) => {
  const p = prop(k)!;
  return Array.isArray(f) ? `${p.name} = ${f.join(' / ')}` : `${p.name} ${f.min != null ? fmtVal(p, f.min) : '…'} ~ ${f.max != null ? fmtVal(p, f.max) : '…'}`;
}).concat(kw.value ? [`关键词“${kw.value}”`] : []));
function clearAll() {
  patch({ kw: null, f: null, sort: null, page: null, size: null, ask: null });
}
function doSearch() {
  const next = kwInput.value.trim();
  if (includePendingOverlay.value && next === kw.value && pq.page.value === 1) {
    facetsKey = '';
    void load();
    return;
  }
  patch({ kw: next || null, page: null });
}
const scopeText = computed(() => (pv.active.value
  ? `${pv.userName.value} 的${pv.scopeLabel(meta.value?.name ?? '')}。范围外的对象结果和计数都不含。`
  : '结果和分面计数只含你有权限看到的数据。'));

/* 表格：标题列 + listed 属性；只有 sortable 能排序 */
const listed = computed<PropMeta[]>(() => (meta.value?.properties ?? []).filter((p) => p.listed && p.key !== meta.value?.titleProp && !p.sensitive));
const sortOrder = (k: string) => (sort.value === k ? 'ascend' : sort.value === `-${k}` ? 'descend' : null);
const columns = computed(() => fitColumns([
  { title: prop(meta.value?.titleProp ?? '')?.name ?? '名称', key: '__title', width: 240, ellipsis: true },
  ...listed.value.map((p) => ({
    title: propLabel(p), key: p.key, ellipsis: true,
    width: ['date', 'timestamp'].includes(p.dataType) ? 184 : isNumeric(p) ? 140 : 160,
    align: isNumeric(p) ? ('right' as const) : undefined,
    sorter: p.sortable, sortOrder: p.sortable ? sortOrder(p.key) : undefined,
  })),
]));
function onTable(_p: unknown, _f: unknown, s: any) {
  const one = Array.isArray(s) ? s[0] : s;
  patch({ sort: one?.order ? `${one.order === 'descend' ? '-' : ''}${one.columnKey}` : null, page: null });
}
const isUnbound = (k: string) => !!res.value && !res.value.boundProps.includes(k);

/* 多选、导出、提问 */
const selKeys = ref<string[]>([]);
watch([typeId, contextKey, kw, includePendingOverlay, () => JSON.stringify(filters.value)], () => { selKeys.value = []; }, { flush: 'sync' });
const query = computed(() => ({ kw: kw.value, filters: filters.value }));
async function exportCsv() {
  const m = meta.value; if (!m) return;
  const done = () => message.success('已下载导出文件');
  // 只走后台导出（带行级范围、去敏感 / 隐藏属性）；后台不通时报错，不导出演示数据
  if (!qaLive.value) { message.error('导出失败：后台未连接，暂不能导出'); return; }
  try {
    await objApi.exploreExport(m.id, { ...query.value, ids: selKeys.value.length ? selKeys.value : undefined });
    done();
  } catch (e) {
    message.error(`导出失败：${errText(e)}`);
  }
}
const askOpen = computed({ get: () => qs('ask') === '1', set: (v: boolean) => patch({ ask: v ? '1' : null }) });
const askConds = computed(() => (selKeys.value.length ? [`已选 ${selKeys.value.length} 个`] : conds.value));
const askScope = computed<AskScope>(() => {
  const m = meta.value;
  const ids = selKeys.value.length || !m || !askOpen.value ? selKeys.value : mockMatched(m, query.value, pv.scopeOf).map((r) => r.id);
  return { kind: m?.id ?? '', label: m?.name ?? '', conds: askConds.value, ids };
});
/** 真接口：没勾选时把筛选交给后台重算范围（O4 query），不传全部 id */
const liveAsk = computed<objApi.ScopedAskIn | undefined>(() => (qaLive.value && meta.value
  ? { kind: meta.value.id, label: meta.value.name, conds: askConds.value, ...(selKeys.value.length ? { ids: selKeys.value } : { query: query.value }) }
  : undefined));
const askSuggestions = computed(() => meta.value ? qaLive.value ? meta.value.scopeQuestions ?? [] : meta.value.sampleQuestions : []);

const openDetail = (r: objApi.ExploreRow) => drawer.open(typeId.value, r.id);
</script>

<template>
  <div class="os">
    <div class="panel os-side">
      <div class="panel-head"><span class="os-side-title"><span class="t-16 fw-600">筛选</span><LockOutlined class="c-3" /><InfoTip :title="scopeText" /></span>
        <button v-if="conds.length" type="button" class="ui-text-btn t-12" @click="clearAll">清除全部</button></div>
      <div class="os-side-body">
        <div v-for="f in facets" :key="f.key" class="os-facet">
          <div class="os-facet-head"><span class="fw-600">{{ prop(f.key)!.name }}</span>
            <button v-if="filters[f.key]" type="button" class="ui-text-btn t-12" @click="setFilter(f.key, null)">清除</button></div>
          <template v-if="f.kind === 'enum'">
            <label v-for="x in facetVals(f)" :key="x.value" class="os-opt" :class="{ off: !x.count && !enumSel(f.key).includes(x.value) }">
              <a-checkbox :checked="enumSel(f.key).includes(x.value)" :disabled="!x.count && !enumSel(f.key).includes(x.value)"
                @change="(e: any) => toggle(f.key, x.value, e.target.checked)">{{ x.value }}</a-checkbox>
              <span class="num c-3">{{ fmtInt(x.count) }}</span>
            </label>
            <button v-if="f.values.length > FACET_TOP" type="button" class="ui-text-btn t-12" @click="showAll[f.key] = !showAll[f.key]">{{ showAll[f.key] ? '收起' : `更多（${f.values.length}）` }}</button>
            <div v-if="!f.values.length" class="c-3 t-12">没有可选值</div>
          </template>
          <template v-else>
            <a-range-picker v-if="!isNumeric(prop(f.key)!)" size="small" value-format="YYYY-MM-DD" :value="dateRange(f.key) as any"
              :placeholder="['开始', '结束']" @change="(v: any) => onDate(f.key, v)" />
            <div v-else class="os-num">
              <a-input-number size="small" :value="rangeSel(f.key).min as any" placeholder="最小" @change="(v: any) => onNum(f.key, 'min', v)" />
              <span class="c-3">~</span>
              <a-input-number size="small" :value="rangeSel(f.key).max as any" placeholder="最大" @change="(v: any) => onNum(f.key, 'max', v)" />
            </div>
            <div v-if="rangeHint(f)" class="c-3 t-12 num">{{ rangeHint(f) }}</div>
          </template>
        </div>
        <div v-if="meta && bound && !facets.length" class="c-3 t-12">这个类型没有可筛选的属性</div>
      </div>
    </div>

    <div class="panel os-main">
      <div class="panel-head">
        <div class="os-q">
          <a-input-search v-model:value="kwInput" allow-clear :disabled="!hasSearchable" :placeholder="kwPlaceholder" class="os-kw-input" @search="doSearch" />
          <a-checkbox v-if="canShowPendingWrites" v-model:checked="includePendingOverlay" class="os-overlay-option">包含在途写回</a-checkbox>
          <span v-if="currentApiContext().ver" class="c-3 t-12" title="按该版本定义查询当前数据">当前实例</span>
          <span v-if="selKeys.length" class="c-2">已选 {{ selKeys.length }} 条 <button type="button" class="ui-text-btn os-unsel" @click="selKeys = []">取消选择</button></span>
          <span v-else-if="conds.length" class="c-3 os-conds">{{ conds.join('、') }}</span>
        </div>
        <a-space :size="8">
          <a-tooltip :title="pv.reason.value || (qaLive && res?.canExport !== true ? '没有此对象类型的导出权限' : includePendingOverlay ? '按权威数据导出' : undefined)"><a-button :disabled="pv.active.value || !total || (qaLive && res?.canExport !== true)" @click="exportCsv"><template #icon><DownloadOutlined /></template>{{ selKeys.length ? '导出所选' : '导出' }}</a-button></a-tooltip>
          <a-tooltip :title="includePendingOverlay && !selKeys.length ? '按权威数据重算提问范围' : undefined"><a-button type="primary" :disabled="!total" @click="askOpen = true"><template #icon><MessageOutlined /></template>用这批对象提问</a-button></a-tooltip>
        </a-space>
      </div>
      <div class="os-body">
        <a-alert v-if="loadError" type="error" :message="loadError" show-icon />
        <a-alert v-if="res?.mirrorCompleteness === 'partial'" type="info" message="已同步部分数据，当前数量尚不完整。" show-icon />
        <template v-if="!loadError && total">
          <div class="paged-scroll os-tbl">
            <a-table :columns="columns" :data-source="res!.items" row-key="id" size="middle" table-layout="fixed" :pagination="false" :loading="loading"
              :show-sorter-tooltip="false"
              :row-selection="{ selectedRowKeys: selKeys, preserveSelectedRowKeys: true, onChange: (k: (string | number)[]) => (selKeys = k as string[]) }"
              :custom-row="(r: any) => ({ onClick: () => openDetail(r), class: 'os-row' })" @change="onTable">
              <template #bodyCell="{ column, record }">
                <template v-if="column.key === '__title'"><span class="c-1">{{ record.title }}</span></template>
                <template v-else-if="isUnbound(String(column.key))"><a-tooltip title="这个属性还没接入数据"><span class="c-3">--</span></a-tooltip></template>
                <template v-else><span :class="{ num: column.align === 'right' }">{{ fmtVal(prop(String(column.key)), record.values[column.key]) }}</span></template>
                <a-tag v-if="record.pendingFields?.includes(column.key === '__title' ? meta?.titleProp : column.key)" color="blue" class="os-pending-tag">在途</a-tag>
              </template>
            </a-table>
          </div>
          <AppPagination v-model:page="pq.page.value" v-model:size="pq.size.value" variant="full" :total="total" :default-size="pq.defaultSize" :unit="'条'" />
        </template>
        <a-spin v-else-if="loading || !meta" class="os-empty" />
        <a-empty v-else-if="!bound" class="os-empty" :description="`未接入数据：「${meta.name}」还没有绑定数据表，暂时搜不到对象`" />
        <a-empty v-else-if="pv.active.value && pv.scopeOf(meta.name) === '无权限'" class="os-empty" :description="`${pv.userName.value} ${pv.scopeLabel(meta.name)}，预览中不显示任何${meta.name}`" />
        <a-empty v-else class="os-empty" description="没有符合条件的对象">
          <a-button v-if="conds.length" @click="clearAll">清除筛选</a-button>
        </a-empty>
      </div>
    </div>

    <ObjAskModal v-if="meta" v-model:open="askOpen" :scope="askScope" :live-scope="liveAsk" :count="selKeys.length || total" :suggestions="askSuggestions" />
  </div>
</template>

<style scoped>
.os { display: flex; flex: 1; gap: var(--gap); min-height: 0; }
.os-side { width: 264px; flex: none; }
.os-side-body { padding: 12px 16px; display: flex; flex-direction: column; gap: 12px; min-height: 0; overflow: auto; }
.os-side-title { display: inline-flex; align-items: center; gap: 6px; }
.os-facet { display: flex; flex-direction: column; gap: 4px; }
.os-facet-head { display: flex; justify-content: space-between; align-items: center; }
.os-opt { display: flex; justify-content: space-between; align-items: center; height: 28px; cursor: pointer; }
.os-opt.off { cursor: default; }
.os-num { display: flex; align-items: center; gap: 6px; }
.os-num :deep(.ant-input-number) { flex: 1; min-width: 0; }
.os-main { flex: 1; min-width: 0; }
.os-q { display: flex; align-items: center; gap: 8px; min-width: 0; }
.os-kw-input { width: 280px; }
.os-overlay-option { white-space: nowrap; }
.os-pending-tag { margin-inline: 6px 0; }
.os-conds { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 560px; }
.os-unsel { margin-left: 8px; }
.os-body { flex: 1; min-height: 0; display: flex; flex-direction: column; padding: 0 0 12px; }
.os-tbl { min-height: 0; }
.os-body :deep(.pg) { padding: 12px 16px 0; }
.os-body :deep(.os-row) { cursor: pointer; }
.os-empty { margin: auto; }
@media (max-width: 1100px) {
  .os-main > .panel-head, .os-q { flex-wrap: wrap; }
  .os-kw-input { max-width: 100%; }
}
</style>
