<script setup lang="ts">
/**
 * 指标口径：左侧指标列表，右侧详情。页签：定义 / 允许的维度 / 引用与影响。
 * 选中指标写进 ?metric=，页签写进 ?tab=。
 */
import { computed, reactive, ref, shallowRef, watch, onBeforeUnmount } from 'vue';
import { currentApiContext } from '@/api/http';
import { useRoute, useRouter } from 'vue-router';
import AppPagination from '@/components/AppPagination.vue';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';
import { METRIC_LIST as MOCK_LIST, METRIC_DEF, METRIC_DIMS, METRIC_REFS, type MetricListItem as M } from '@/mock/metricCatalog';
import { isStaticReal, fetchMetricGroups, staticContextKey, fetchStaticDetail } from '@/api/static';
import DraftBanner from './parts/DraftBanner.vue';
import StartChangeModal from './parts/StartChangeModal.vue';
import DefinitionEditor from './parts/DefinitionEditor.vue';
import MetricsQueryDrawer from './parts/MetricsQueryDrawer.vue';
import type { RelationMetricPlan } from '@/api/definitionForms';
import { useAssistantDraft, useAssistantCurrentDefinition } from '@/composables/useAssistantDraft';
import { loadDraftState } from './parts/useDraftView';
import { useDraftView, draftOf } from './parts/useDraftView';
import { useStaticCr, useRealCrRecords, activeTargetCr, draftFields } from './parts/useStaticCr';
import { useStaticPage } from './parts/useStaticPage';
import { CHANGE_REQUESTS } from '@/mock/changes';
import { message } from 'ant-design-vue';
import { useConfirmStore } from '@/stores/confirm';
import { useDefinitionDelete } from '@/composables/useDefinitionDelete';

const LIST: M[] = isStaticReal() ? reactive<M[]>([]) : MOCK_LIST;
const firstId = ref('');
const MOCK_GROUPS = ['全部', '销售', '利润', '履约', '库存', '会员'];
const metricGroups = ref<string[]>([]), groupsError = ref('');
const GROUPS = computed(() => isStaticReal() ? ['全部', ...metricGroups.value.filter(value => value !== '全部')] : MOCK_GROUPS);
/** 审核中的变更单号：按变更单状态判断（只有“审核中”才算，草稿、已驳回不算） */
const workflow = useRealCrRecords();
const reviewCr = (m: M) => isStaticReal() ? workflow.rows.value.find((c) => c.id === m.review?.cr && c.status === '审核中')?.id : (m.review && CHANGE_REQUESTS.find((c) => c.id === m.review!.cr)?.status === '审核中' ? m.review.cr : undefined);
/** 显示状态：从变更单推出来。审核中 → 橙色“审核中”；只有草稿 → 灰色“草稿中”（问数仍用已发布版）；其余按指标自身状态，一律灰色。 */
const shownStatus = (m: M) => {
  if (isStaticReal()) {
    if (currentApiContext().ver || m.status !== '已发布') return m.status;
    const record = activeTargetCr(workflow.rows.value, 'metric', m.id);
    return record ? record.status === '草稿' ? '草稿中' : record.status === '已通过' ? '已通过待发布' : record.status : draftOf('metric', m.id) ? '草稿中' : m.status;
  }
  return (m.status !== '已发布' ? m.status : reviewCr(m) ? '审核中' : draftOf('metric', m.id) ? '草稿中' : '已发布');
};

const route = useRoute();
const router = useRouter();
const selected = computed(() => (route.query.metric as string) || (isStaticReal() ? firstId.value : 'gmv'));
const tab = computed({
  get: () => typeof route.query.tab === 'string' && ['def', 'dims', 'refs', 'aggregation', 'variants'].includes(route.query.tab) ? route.query.tab : 'def',
  set: (v) => router.replace({ query: { ...route.query, tab: v } }),
});
const pick = (id: string) => router.replace({ query: { ...route.query, metric: id, view: undefined } });
const publishedCurrent = computed<M>(() => LIST.find((m) => m.id === selected.value) ?? (isStaticReal() ? { id: selected.value, name: '', api: '', group: '', unit: '', version: '', owner: '', status: '草稿' } : LIST[0]));
const dv = useDraftView('metric', () => isStaticReal() ? selected.value : publishedCurrent.value.id);
const { draft, isDraft: draftIsDraft, editTip, readonly, reason, setView } = dv;
// real 模式先写库（发起 / 加入、提交、放弃），见 parts/useStaticCr.ts
const cr = useStaticCr('metric', () => ({ id: isStaticReal() ? selected.value : publishedCurrent.value.id, name: publishedCurrent.value.name }), dv, workflow.reload);
const newTarget = computed(() => !!cr.head.value?.targets.find((t) => t.kind === 'metric' && t.id === selected.value)?.isNew);
const isDraft = computed(() => draftIsDraft.value || (isStaticReal() && !readonly.value && !!draft.value && newTarget.value));
const canEdit = computed(() => isDraft.value && (!isStaticReal() || cr.head.value?.status === '草稿' && !cr.loading.value && !cr.error.value));
const cur = computed<M>(() => isStaticReal() && isDraft.value ? { ...publishedCurrent.value, ...draftFields(cr.items.value, 'def') } as M : publishedCurrent.value);
const definitionOpen = ref(false), newDefinition = ref(false);
const queryOpen = ref(false);
function openQuery() { queryOpen.value = true; }
watch(() => JSON.stringify([selected.value, staticContextKey()]), () => { queryOpen.value = false; });
function openDefinition(isNew = false) { if (readonly.value) return; newDefinition.value = isNew; definitionOpen.value = true; }
const assistantDraft = ref<Record<string, unknown>>();
watch(definitionOpen, open => { if (!open) assistantDraft.value = undefined; });
useAssistantDraft(['metric'], () => readonly.value || definitionOpen.value, (draft, target) => { assistantDraft.value = { ...draft, ...(target === 'dictionary' ? { kind: '码表' } : {}) }; openDefinition(true); });
async function definitionSaved(result: { id: string; crId: string; published?: boolean }) { if (result.published) { await router.replace({ query: { ...route.query, metric: result.id, view: undefined } }); await metricPage.reload(); return; } const key = staticContextKey(); await loadDraftState(true); if (key !== staticContextKey()) return; await router.replace({ query: { ...route.query, metric: result.id, view: 'draft' } }); if (key === staticContextKey()) { await cr.reload(); if (key === staticContextKey()) await workflow.reload(); } }
const start = cr.start;
const changeOpen = ref(false);
const changeTarget = ref('');
const openChange = (name: string) => { changeTarget.value = name; changeOpen.value = true; };
watch(() => JSON.stringify([staticContextKey(), selected.value]), () => { changeOpen.value = false; });
const group = ref('全部');
let groupsSeq = 0;
async function loadGroups() {
  if (!isStaticReal()) return;
  const my = ++groupsSeq, key = staticContextKey();
  metricGroups.value = []; groupsError.value = '';
  try {
    const groups = await fetchMetricGroups();
    if (my !== groupsSeq || key !== staticContextKey()) return;
    metricGroups.value = groups;
    if (!GROUPS.value.includes(group.value)) group.value = '全部';
  } catch (e) { if (my === groupsSeq && key === staticContextKey()) groupsError.value = e instanceof Error ? e.message : '指标分类加载失败'; }
}
watch(staticContextKey, () => { group.value = '全部'; void loadGroups(); }, { immediate: true });
onBeforeUnmount(() => { groupsSeq++; });
const kw = ref('');
const visibleMetrics = computed(() => {
  const target = cr.head.value?.targets.find((t) => t.kind === 'metric' && t.id === selected.value);
  return isStaticReal() && target?.isNew && !LIST.some((m) => m.id === target.id) ? [...LIST, cur.value] : LIST;
});
const filtered = computed(() => visibleMetrics.value.filter((m) => (group.value === '全部' || m.group === group.value) && (!kw.value || m.name.includes(kw.value) || m.api.includes(kw.value))));
const LPAGE = 18;
const listEl = shallowRef<HTMLElement | null>(null);
const listSize = shallowRef(LPAGE);
const fitListSize = () => {
  const h = listEl.value?.clientHeight ?? 0;
  if (h > 0) {
    const next = Math.max(1, Math.min(28, Math.floor((h - 16) / 36)));
    if (next !== listSize.value) listSize.value = next;
  }
};
watch(listEl, (el, _prev, onCleanup) => {
  if (!el) return;
  fitListSize();
  if (typeof ResizeObserver === 'undefined') return;
  const ro = new ResizeObserver(fitListSize);
  ro.observe(el);
  onCleanup(() => ro.disconnect());
}, { flush: 'post', immediate: true });
const lpage = ref(1);
watch([group, kw], () => { lpage.value = 1; });
const metricPage = useStaticPage<M>(() => '/metrics', () => ({ kw: kw.value, group: group.value === '全部' ? '' : group.value }), lpage, listSize);
watch(metricPage.items, (rows) => {
  if (!isStaticReal()) return;
  for (const row of rows) { const i = LIST.findIndex((x) => x.id === row.id); if (i >= 0) LIST[i] = row; else LIST.push(row); }
  if (!firstId.value && rows.length) firstId.value = rows[0].id;
});
const list = computed(() => isStaticReal() ? metricPage.items.value : filtered.value.slice((lpage.value - 1) * listSize.value, lpage.value * listSize.value));
const listTotal = computed(() => isStaticReal() ? metricPage.total.value : filtered.value.length);
// 定义 / 允许的维度 / 口径版本 / 引用：mock 只有一份（所有指标共用）；真接口按选中指标取（GET /metrics/{id}、/versions、/refs）
const metricDetailError = ref('');
const rawDefinition = shallowRef<{ formula?: string; execDef?: { defaultRange?: { kind: string; days: number } | null; relationPlan?: RelationMetricPlan | null }; variants?: { code: string; label: string; default: boolean; api?: string; version?: string }[] }>({});
const DEF = shallowRef([...METRIC_DEF]);
const DIMS = shallowRef([...METRIC_DIMS]);
const REFS = shallowRef([...METRIC_REFS]);
if (isStaticReal()) {
  let detailSeq = 0;
  onBeforeUnmount(() => { ++detailSeq; });
  const metricDetailKey = () => JSON.stringify([publishedCurrent.value?.id, staticContextKey(), route.query.view,
    route.query.view === 'draft' || newTarget.value ? workflow.loading.value : false,
    draft.value?.id, cr.loading.value, cr.error.value, newTarget.value]);
  watch(metricDetailKey, async () => {
    const seq = ++detailSeq, key = staticContextKey(), id = publishedCurrent.value?.id;
    metricDetailError.value = '';
    DEF.value = []; DIMS.value = []; REFS.value = []; rawDefinition.value = {};
    if (!id || newTarget.value || (route.query.view === 'draft' && workflow.loading.value)
      || (draft.value && (cr.loading.value || !cr.head.value || cr.error.value))) return;
    try {
      const detail = await fetchStaticDetail<M & { formula?: string; variants?: typeof rawDefinition.value.variants; def: typeof METRIC_DEF; dims: typeof METRIC_DIMS }>(`/metrics/${encodeURIComponent(id)}`);
      if (seq !== detailSeq || key !== staticContextKey() || cur.value?.id !== id || !detail) return;
      const at = LIST.findIndex((m) => m.id === id); if (at >= 0) LIST[at] = detail; else LIST.push(detail);
      rawDefinition.value = detail;
      DEF.value = detail.def ?? []; DIMS.value = detail.dims ?? [];
    } catch (e) {
      if (seq === detailSeq && key === staticContextKey() && !newTarget.value) metricDetailError.value = e instanceof Error ? e.message : String(e);
    }
  }, { immediate: true });
}

const FORMULA = computed(() => {
  if (!isStaticReal()) return 'SUM(订单行.不含税金额) − SUM(退款行.不含税退款金额)';
  const fields = isDraft.value ? draftFields(cr.items.value, 'def') : {};
  const formula = 'formula' in fields ? fields.formula : rawDefinition.value.formula;
  return formula == null || formula === '' ? '尚未配置公式' : String(formula);
});
const DISPLAY_DEF = computed(() => {
  const rows = DEF.value.filter(row => !['生效版本', '口径版本', '版本'].includes(row.k)
    && (!isStaticReal() || row.k !== '关系聚合')).map(row => ({ ...row }));
  if (!isStaticReal()) return rows;
  const rangeText = (value: unknown) => {
    if (value == null) return '未设置';
    const range = value as { kind?: string; days?: number };
    return range.kind === 'rolling_days' && Number.isInteger(range.days) && Number(range.days) >= 1 && Number(range.days) <= 93 ? `最近${range.days}天（含今天）` : '默认时间范围不可用';
  };
  if (rawDefinition.value.execDef && 'defaultRange' in rawDefinition.value.execDef && !rows.some(row => row.k === '默认时间范围')) rows.push({ k: '默认时间范围', v: rangeText(rawDefinition.value.execDef.defaultRange) });
  if (!isDraft.value) return rows;
  const labels: Record<string, string> = { timeField: '时间字段', defaultFilter: '默认过滤', defaultRange: '默认时间范围' };
  for (const item of cr.items.value) {
    const label = labels[item.key];
    if (item.section !== 'def' || !label) continue;
    const index = rows.findIndex(row => row.k === label);
    if (item.op === 'delete') { if (index >= 0) rows.splice(index, 1); }
    else if (typeof item.after === 'string' || item.key === 'defaultRange') {
      const value = item.key === 'defaultRange' ? rangeText(item.after) : String(item.after);
      if (index >= 0) rows[index] = { ...rows[index], v: value };
      else rows.push({ k: label, v: value });
    }
  }
  return rows;
});

const RELATION_PLAN = computed(() => {
  const fields = isDraft.value ? draftFields(cr.items.value, 'def') : {};
  return ('relationPlan' in fields ? fields.relationPlan : rawDefinition.value.execDef?.relationPlan) as RelationMetricPlan | null | undefined;
});
const VARIANTS = computed(() => isStaticReal() && isDraft.value ? (draftFields(cr.items.value, 'def').variants ?? rawDefinition.value.variants ?? []) as NonNullable<typeof rawDefinition.value.variants> : rawDefinition.value.variants ?? []);
const DISPLAY_DIMS = computed(() => isStaticReal() && isDraft.value && Array.isArray(draftFields(cr.items.value, 'def').dims) ? (draftFields(cr.items.value, 'def').dims as string[]).map((name) => DIMS.value.find((d) => d.dim === name) ?? { dim: name, hier: '', obj: '', def: '', note: '' }) : DIMS.value);
const DENY = [
  { dim: '供应商', reason: '一个订单行对应多个供应商批次，按供应商拆分会重复计算，请用“采购金额”。' },
  { dim: '促销活动', reason: '一单可参加多个活动，金额不可加，请用“活动让利额”。' },
];


const refPage = ref(1);
watch(selected, () => { refPage.value = 1; });
const referenceViewport = ref<HTMLElement | null>(null);
const { size: refSize } = useAdaptivePageSize({ container: referenceViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 50 });
const dimensionViewport = ref<HTMLElement | null>(null);
const dimensionPage = ref(1);
const { size: dimensionSize } = useAdaptivePageSize({ container: dimensionViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 50, onSizeChange: () => { dimensionPage.value = 1; } });
const extraViewport = ref<HTMLElement | null>(null);
const extraPage = ref(1);
const { size: extraSize } = useAdaptivePageSize({ container: extraViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 50, onSizeChange: () => { extraPage.value = 1; } });
const aggregationColumns = fitColumns([
  { title: '度量', dataIndex: 'id', ellipsis: true },
  { title: '聚合', dataIndex: 'aggregation' },
  { title: '表达式', dataIndex: 'expression', ellipsis: true },
  { title: '贡献粒度', key: 'grain', ellipsis: true },
  { title: '分组方式', key: 'allocation' },
]);
const variantColumns = fitColumns([
  { title: '名称', dataIndex: 'label', ellipsis: true },
  { title: '编码', dataIndex: 'code', ellipsis: true },
  { title: '接口', dataIndex: 'api', ellipsis: true },
  { title: '默认', key: 'default' },
]);
watch([selected, tab], () => { dimensionPage.value = 1; extraPage.value = 1; });
watch(refSize, () => { refPage.value = 1; });
const referenceRows = useStaticPage<(typeof METRIC_REFS)[number]>(() => selected.value ? `/metrics/${encodeURIComponent(selected.value)}/refs` : '', () => ({}), refPage, refSize, () => tab.value === 'refs' && !newTarget.value);
const dimCols = [
  { title: '维度', dataIndex: 'dim', width: 88 },
  { title: '层级', dataIndex: 'hier' },
  { title: '取自', dataIndex: 'obj', width: 160 },
  { title: '默认粒度', dataIndex: 'def', width: 88 },
  { title: '说明', dataIndex: 'note', ellipsis: { showTitle: true } },
];
const verCols = [
  { title: '状态', key: 'status', width: 96 },
  { title: '变更说明', dataIndex: 'change' },
  { title: isStaticReal() ? '记录人' : '发布人', dataIndex: 'by', width: 96 },
  { title: isStaticReal() ? '记录时间' : '发布时间', dataIndex: 'at', width: 168 },
  { title: '操作', key: 'op', width: 180 },
];
const refCols = [
  { title: '类型', dataIndex: 'type', width: 96 },
  { title: '名称', key: 'name' },
  { title: '引用方式', dataIndex: 'note' },
];
const deletion = useDefinitionDelete('metric', {
  target: () => cur.value.name ? { id: cur.value.id, name: `${cur.value.name}（${cur.value.api}）` } : undefined,
  enabled: () => isStaticReal() && !readonly.value && !definitionOpen.value && !newTarget.value,
  context: staticContextKey,
  afterDelete: async (id, current) => {
    const index = LIST.findIndex(item => item.id === id); if (index >= 0) LIST.splice(index, 1);
    firstId.value = '';
    await router.replace({ query: { ...route.query, metric: undefined, view: undefined } });
    if (!current()) return;
    await metricPage.reload();
    if (current()) await loadGroups();
  },
});
useAssistantCurrentDefinition('metric', () => selected.value, () => readonly.value || definitionOpen.value || isDraft.value);
</script>

<template>
  <Teleport defer to="#page-extra">
    <a-tooltip v-if="isStaticReal()" :title="readonly ? reason : deletion.error.value || '删除当前指标'"><a-button danger :disabled="!deletion.allowed.value" :loading="deletion.busy.value" @click="deletion.run">删除</a-button></a-tooltip>
    <a-tooltip :title="isStaticReal() ? '暂不可用' : readonly ? reason : ''"><a-button :disabled="readonly || isStaticReal()" @click="!readonly && openChange('导入指标')">导入</a-button></a-tooltip>
    <a-tooltip :title="readonly ? reason : ''"><a-button :disabled="readonly" @click="!readonly && (isStaticReal() ? openDefinition(true) : openChange('新建指标'))">新建指标</a-button></a-tooltip>
  </Teleport>

  <div class="mt">
    <div class="panel mt-list side-list">
      <div class="mt-filter">
        <a-input-search v-model:value="kw" placeholder="搜索名称或 API 名" />
        <a-select v-model:value="group" :options="GROUPS.map((g) => ({ value: g, label: g === '全部' ? '全部分类' : g }))" class="mt-sel" />
      </div>
      <a-alert v-if="groupsError" type="error" :message="groupsError" show-icon><template #action><a-button size="small" @click="loadGroups">重试分类</a-button></template></a-alert>
      <a-alert v-if="deletion.error.value || metricPage.error.value || metricDetailError" type="error" :message="deletion.error.value || metricPage.error.value || metricDetailError" show-icon />
      <ul ref="listEl" class="mt-items side-list-items" :aria-busy="metricPage.loading.value">
        <li v-for="m in list" :key="m.id" class="side-list-li">
          <button type="button" class="side-list-item" :class="{ active: m.id === cur.id }" :title="`${m.name} · ${m.api} · ${m.group}`" @click="pick(m.id)">
            <span class="mt-row side-list-row">
              <span class="t-14 mt-name mt-ell side-list-name">{{ m.name }}</span>
            </span>
          </button>
        </li>
      </ul>
      <div class="mt-foot side-list-foot">
        <AppPagination v-model:page="lpage" variant="simple" :total="listTotal" :size="listSize" class="mt-pager" :empty="!metricPage.loading.value" empty-text="没有匹配的指标" />
      </div>
    </div>

    <div v-if="selected" class="panel mt-detail">
      <DraftBanner v-if="isDraft && draft && (!isStaticReal() || cr.head.value?.status === '草稿')" :draft="draft"
        @submit="cr.submit" @discard="cr.discard" />
      <div class="mt-head">
        <span class="t-20 fw-600 c-1" :title="cur.name">{{ cur.name }}</span>

        <span class="mt-sp" />
        <a-button v-if="isStaticReal() && !isDraft && !newTarget && cur.name" @click="openQuery()">查询</a-button>
      </div>
      <a-tabs v-model:activeKey="tab" class="mt-tabs">
        <a-tab-pane key="def" tab="定义" />
        <a-tab-pane key="dims" tab="允许的维度" />
        <a-tab-pane v-if="RELATION_PLAN" key="aggregation" tab="关系聚合" />
        <a-tab-pane v-if="isStaticReal()" key="variants" tab="口径变体" />
        <a-tab-pane key="refs" tab="引用与影响" />
      </a-tabs>

      <div v-if="tab === 'def'" class="mt-body mt-def">
        <div class="mt-def-left">
          <div class="mt-sec t-14 fw-600 mt-sec-row">
            <span>计算公式</span>
            <a-tooltip :title="readonly ? reason : ''"><a-button size="small" :disabled="readonly" @click="isStaticReal() && openDefinition()">编辑定义</a-button></a-tooltip>
          </div>
          <div class="mt-formula t-14 num" :title="FORMULA">{{ FORMULA }}</div>
          <a-descriptions v-if="isStaticReal()" :column="{ xs: 1, sm: 1, md: 2, lg: 2, xl: 2, xxl: 2 }" bordered size="small" class="mt-desc"><a-descriptions-item label="分组">{{ cur.group }}</a-descriptions-item><a-descriptions-item label="负责人">{{ cur.owner }}</a-descriptions-item></a-descriptions>
          <a-descriptions :column="{ xs: 1, sm: 1, md: 2, lg: 2, xl: 2, xxl: 2 }" bordered size="small" class="mt-desc" :label-style="{ width: '96px', whiteSpace: 'nowrap' }">
            <a-descriptions-item v-for="d in DISPLAY_DEF" :key="d.k" :label="d.k"><span class="mt-ell" :title="d.v">{{ d.v }}</span></a-descriptions-item>
          </a-descriptions>
          <div class="mt-sec t-14 fw-600 mt-sec-row">
            <span>允许的维度（{{ DISPLAY_DIMS.length }}）</span>
            <button type="button" class="ui-text-btn t-14 fw-400" @click="tab = 'dims'">查看全部维度</button>
          </div>
          <div v-if="DISPLAY_DIMS.length" class="mt-dims-preview t-12 c-2" :title="DISPLAY_DIMS.map(d => d.dim).join('、')">
            {{ DISPLAY_DIMS.slice(0, 6).map((d) => d.dim).join('、') }}{{ DISPLAY_DIMS.length > 6 ? ` 等 ${DISPLAY_DIMS.length} 个` : '' }}
          </div>
          <div v-else class="t-12 c-3">暂未配置允许的维度</div>
        </div>

      </div>

      <div v-else-if="tab === 'dims'" class="mt-body">
        <div ref="dimensionViewport" class="paged-scroll"><a-table class="mt-dim-table" :columns="fitColumns(dimCols)" :data-source="DISPLAY_DIMS.slice((dimensionPage - 1) * dimensionSize, dimensionPage * dimensionSize)" :pagination="false" table-layout="fixed" size="small" row-key="dim" /></div>
        <AppPagination v-model:page="dimensionPage" :size="dimensionSize" :total="DISPLAY_DIMS.length" variant="simple" :empty="false" />
        <div v-if="!isStaticReal()" class="mt-sec t-14 fw-600">不允许的维度</div>
        <a-table v-if="!isStaticReal()" :columns="[{ title: '维度', dataIndex: 'dim', width: 120 }, { title: '原因', dataIndex: 'reason' }]" :data-source="DENY" :pagination="false" size="small" row-key="dim" />
      </div>

      <div v-else-if="tab === 'aggregation'" class="mt-body">
        <div class="mt-sec-row"><span class="t-14">{{ RELATION_PLAN?.root.objectType }} · {{ RELATION_PLAN?.joins.length || 0 }} 条关联</span><a-button :disabled="readonly" @click="openDefinition()">编辑定义</a-button></div>
        <div ref="extraViewport" class="paged-scroll">
          <a-table size="small" table-layout="fixed" :pagination="false" row-key="id" :columns="aggregationColumns"
            :data-source="RELATION_PLAN?.measures.slice((extraPage - 1) * extraSize, extraPage * extraSize) || []">
            <template #bodyCell="{ column, record }">
              <span v-if="column.key === 'grain'" :title="record.grain.join(' × ')">{{ record.grain.join(' × ') }}</span>
              <span v-else-if="column.key === 'allocation'">{{ record.allocation === 'per_group' ? '每组独立' : '禁止跨组' }}</span>
            </template>
          </a-table>
        </div>
        <AppPagination v-model:page="extraPage" :size="extraSize" :total="RELATION_PLAN?.measures.length || 0" variant="simple" :empty="false" />
      </div>
      <div v-else-if="tab === 'variants'" class="mt-body">
        <div ref="extraViewport" class="paged-scroll">
          <a-table size="small" table-layout="fixed" :pagination="false" row-key="code" :columns="variantColumns"
            :data-source="VARIANTS.slice((extraPage - 1) * extraSize, extraPage * extraSize)">
            <template #bodyCell="{ column, record }"><span v-if="column.key === 'default'">{{ record.default ? '是' : '否' }}</span></template>
          </a-table>
        </div>
        <AppPagination v-model:page="extraPage" :size="extraSize" :total="VARIANTS.length" variant="simple" :empty="false" />
      </div>
      <div v-else class="mt-body">
        <a-alert v-if="referenceRows.error.value" type="error" :message="referenceRows.error.value" show-icon />
        <div ref="referenceViewport" class="paged-scroll"><a-table :columns="fitColumns(refCols)" :data-source="isStaticReal() ? referenceRows.items.value : REFS.slice((refPage - 1) * refSize, refPage * refSize)" :loading="referenceRows.loading.value" :pagination="false" size="small" row-key="name">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'name'"><router-link v-if="record.to" :to="record.to">{{ record.name }}</router-link><span v-else class="c-1">{{ record.name }}</span></template>
          </template>
        </a-table></div>
        <AppPagination v-model:page="refPage" variant="full" :total="isStaticReal() ? referenceRows.total.value : REFS.length" v-model:size="refSize" unit="条" :empty="false" />
        <div class="t-12 c-3 mt-note">修改本指标时，以上对象会出现在变更单的影响分析里。</div>
      </div>
    </div>
  </div>
  <MetricsQueryDrawer v-if="queryOpen" v-model:open="queryOpen" :id="cur.id" :name="cur.name" :dimensions="RELATION_PLAN?.dimensions" />
  <DefinitionEditor :assistant-draft="newDefinition ? assistantDraft : undefined" v-model:open="definitionOpen" kind="metric" :target-id="newDefinition ? undefined : cur.id" :cr-id="newDefinition || !isDraft ? undefined : draft?.id" :new-target="!!cr.head.value?.targets.find((t) => t.kind === 'metric' && t.id === cur.id)?.isNew" @saved="definitionSaved" />
  <StartChangeModal v-model:open="changeOpen" :target-name="changeTarget" @ok="start" />
</template>

<style scoped>
.mt-plan-measure { display: flex; flex-wrap: wrap; gap: 8px; padding: 8px 0; overflow-wrap: anywhere; }
.mt { flex: 1; min-height: 0; display: flex; gap: var(--gap); }
.mt-list { flex: none; }
.mt-filter { padding: 12px 12px 8px; display: flex; flex-direction: column; gap: 8px; flex: none; }
.mt-sel { width: 100%; }
.mt-items { flex: 1; min-height: 0; }
.mt-row { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.mt-pager { flex: 1; min-height: 0; }
.mt-detail { flex: 1; min-width: 0; }
.mt-diff { margin-inline: 8px 0; font-weight: var(--fw-regular); }
.mt-head > .t-20 { min-width: 0; max-width: 65%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mt-head { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-3); padding: var(--detail-header-padding); flex: none; }
.mt-sp { flex: 1; }
.mt-tabs { padding: 0 var(--detail-inline-padding); flex: none; }
.mt-tabs :deep(.ant-tabs-nav) { margin-bottom: 0; }
.mt-body :deep(.ant-table-cell) { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.mt-body { flex: 1; min-height: 0; min-width: 0; padding: var(--detail-body-padding); display: flex; flex-direction: column; gap: var(--space-3); }
.mt-def { display: block; }
.mt-def-left { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 8px; }
.mt-sec { margin-top: 4px; }
.mt-variant { overflow-wrap: anywhere; }
.mt-sec-row { display: flex; flex-wrap: wrap; gap: 8px; justify-content: space-between; align-items: baseline; }
.mt-formula { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; padding: 8px 12px; background: var(--g2); border: var(--border); border-radius: var(--radius); font-family: Menlo, Consolas, "Noto Sans Mono CJK SC", monospace; overflow-wrap: anywhere; }
.mt-desc { min-width: 0; max-width: 100%; }
.mt-desc.ant-descriptions :deep(.ant-descriptions-view > table) { width: 100%; table-layout: fixed; }
.mt-desc :deep(.ant-descriptions-item-content) { min-width: 0; overflow-wrap: anywhere; }
.mt-desc .mt-ell { display: block; white-space: normal; overflow-wrap: anywhere; }
.mt-dims-preview { line-height: 22px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mt-note { margin-top: 4px; }

.mt-name { flex: 1; min-width: 0; }
.mt-ell { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mt-ft { flex-shrink: 0; }
button.side-list-item { box-sizing: border-box; width: 100%; min-width: 0; max-width: 100%; margin: 0; border: 0; font: inherit; text-align: left; -webkit-appearance: none; appearance: none; }
button.side-list-item:not(.active):not(:hover) { background: transparent; color: var(--g9); }
</style>
