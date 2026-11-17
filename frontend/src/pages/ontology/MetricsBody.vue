<script setup lang="ts">
/**
 * 指标口径（三级页面结构）：
 *   第 1 级 目录页（无 ?metric=）：全宽指标表格 + 分类筛选 + 搜索 + 20 条分页。
 *   第 2 级 详情页（?metric=）：名称与状态、核心事实、查询/编辑口径 + 更多菜单、平铺页签（口径定义 / 允许的维度 / 关系聚合 / 口径变体 / 引用与影响）。
 *   第 3 级 子界面：编辑口径（DefinitionEditor）、指标查询（MetricsQueryDrawer）。
 */
import { computed, onMounted, reactive, ref, shallowRef, watch, onBeforeUnmount } from 'vue';
import { currentApiContext } from '@/api/http';
import { useRoute, useRouter, type LocationQueryRaw } from 'vue-router';
import ActionMenu, { type ActionMenuItem } from '@/components/ActionMenu.vue';
import AppPagination from '@/components/AppPagination.vue';
import StatusDot from '@/components/StatusDot.vue';
import CatalogPage from '@/components/layout/CatalogPage.vue';
import DetailPage, { type DetailTab } from '@/components/layout/DetailPage.vue';
import EntitySwitcher, { type EntitySwitcherItem } from '@/components/layout/EntitySwitcher.vue';
import { DEFAULT_PAGE_SIZE, useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';
import { METRIC_LIST as MOCK_LIST, METRIC_DEF, METRIC_DIMS, METRIC_REFS, type MetricListItem as M } from '@/mock/metricCatalog';
import { isStaticReal, fetchMetricGroups, staticContextKey, fetchStaticDetail } from '@/api/static';
import DraftBanner from './parts/DraftBanner.vue';
import StartChangeModal from './parts/StartChangeModal.vue';
import DefinitionEditor from './parts/DefinitionEditor.vue';
import MetricsQueryDrawer from './parts/MetricsQueryDrawer.vue';
import type { RelationMetricPlan } from '@/api/definitionForms';
import { useAssistantDraft, useAssistantCurrentDefinition } from '@/composables/useAssistantDraft';
import { loadDraftState, useDraftView, draftOf } from './parts/useDraftView';
import { useStaticCr, useRealCrRecords, activeTargetCr, draftFields } from './parts/useStaticCr';
import { useStaticPage } from './parts/useStaticPage';
import { CHANGE_REQUESTS } from '@/mock/changes';
import { message } from 'ant-design-vue';
import { useDefinitionDelete } from '@/composables/useDefinitionDelete';

const LIST: M[] = isStaticReal() ? reactive<M[]>([]) : MOCK_LIST;
const firstId = ref('');
const MOCK_GROUPS = ['全部', '销售', '利润', '履约', '库存', '会员'];
const metricGroups = ref<string[]>([]), groupsError = ref('');
const GROUPS = computed(() => isStaticReal() ? ['全部', ...metricGroups.value.filter(value => value !== '全部')] : MOCK_GROUPS);

const workflow = useRealCrRecords();
const reviewCr = (m: M) => isStaticReal()
  ? workflow.rows.value.find((c) => c.id === m.review?.cr && c.status === '审核中')?.id
  : (m.review && CHANGE_REQUESTS.find((c) => c.id === m.review!.cr)?.status === '审核中' ? m.review.cr : undefined);
const shownStatus = (m: M) => {
  if (isStaticReal()) {
    if (currentApiContext().ver || m.status !== '已发布') return m.status;
    const record = activeTargetCr(workflow.rows.value, 'metric', m.id);
    return record ? record.status === '草稿' ? '草稿中' : record.status === '已通过' ? '已通过待发布' : record.status : draftOf('metric', m.id) ? '草稿中' : m.status;
  }
  return (m.status !== '已发布' ? m.status : reviewCr(m) ? '审核中' : draftOf('metric', m.id) ? '草稿中' : '已发布');
};
const statusTone = (s: string) =>
  s === '已发布' ? 'normal' : s.startsWith('草稿') ? 'draft' : s === '已驳回' ? 'error' : 'warning';

const route = useRoute();
const router = useRouter();
const navigate = (query: LocationQueryRaw, push = false) =>
  (push && router.push ? router.push({ query }) : router.replace({ query }));

const extraMounted = ref(false);
onMounted(() => {
  extraMounted.value = typeof document !== 'undefined' && !!document.getElementById('page-extra');
});

const listMode = computed(() => route.query.mode === 'list');
const selected = computed(() => typeof route.query.metric === 'string' ? route.query.metric : '');
const activeId = computed(() =>
  selected.value || (!listMode.value ? (firstId.value || (!isStaticReal() ? LIST[0]?.id : '') || '') : ''),
);
const tab = computed({
  get: () => typeof route.query.tab === 'string' && ['def', 'dims', 'refs', 'aggregation', 'variants'].includes(route.query.tab) ? route.query.tab : 'def',
  set: (v) => navigate({ ...route.query, ...(activeId.value ? { metric: activeId.value } : {}), tab: v === 'def' ? undefined : v }),
});
const pick = (id: string) => navigate({ ...route.query, mode: undefined, metric: id, tab: undefined, view: undefined }, true);
const toCatalog = () => navigate({ ...route.query, mode: 'list', tab: undefined, view: undefined }, true);

const publishedCurrent = computed<M>(() => LIST.find((m) => m.id === activeId.value) ?? { id: activeId.value, name: '', api: '', group: '', unit: '', version: '', owner: '', status: '草稿' });
const dv = useDraftView('metric', () => isStaticReal() ? activeId.value : publishedCurrent.value.id);
const { draft, isDraft: draftIsDraft, readonly, reason } = dv;
const cr = useStaticCr('metric', () => ({ id: isStaticReal() ? activeId.value : publishedCurrent.value.id, name: publishedCurrent.value.name }), dv, workflow.reload);
const newTarget = computed(() => !!cr.head.value?.targets.find((t) => t.kind === 'metric' && t.id === activeId.value)?.isNew);
const isDraft = computed(() => draftIsDraft.value || (isStaticReal() && !readonly.value && !!draft.value && newTarget.value));
const cur = computed<M>(() => isStaticReal() && isDraft.value ? { ...publishedCurrent.value, ...draftFields(cr.items.value, 'def') } as M : publishedCurrent.value);

const definitionOpen = ref(false), newDefinition = ref(false);
const queryOpen = ref(false);
function openQuery() { queryOpen.value = true; }
watch(() => JSON.stringify([activeId.value, staticContextKey()]), () => { queryOpen.value = false; });

function openDefinition(isNew = false) { if (readonly.value) return; newDefinition.value = isNew; definitionOpen.value = true; }
const assistantDraft = ref<Record<string, unknown>>();
watch(definitionOpen, open => { if (!open) assistantDraft.value = undefined; });
useAssistantDraft(['metric'], () => readonly.value || definitionOpen.value, (draft, target) => {
  assistantDraft.value = { ...draft, ...(target === 'dictionary' ? { kind: '码表' } : {}) };
  openDefinition(true);
});

async function definitionSaved(result: { id: string; crId: string; published?: boolean }) {
  if (result.published) {
    await navigate({ ...route.query, mode: undefined, metric: result.id, view: undefined });
    await metricPage.reload();
    return;
  }
  const key = staticContextKey();
  await loadDraftState(true);
  if (key !== staticContextKey()) return;
  await navigate({ ...route.query, mode: undefined, metric: result.id, view: 'draft' });
  if (key === staticContextKey()) { await cr.reload(); if (key === staticContextKey()) await workflow.reload(); }
}

const start = cr.start;
const changeOpen = ref(false);
const changeTarget = ref('');
const openChange = (name: string) => { changeTarget.value = name; changeOpen.value = true; };
watch(() => JSON.stringify([staticContextKey(), activeId.value]), () => { changeOpen.value = false; });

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
  const target = cr.head.value?.targets.find((t) => t.kind === 'metric' && t.id === activeId.value);
  return isStaticReal() && target?.isNew && !LIST.some((m) => m.id === target.id) ? [...LIST, cur.value] : LIST;
});
const filtered = computed(() => visibleMetrics.value.filter((m) => (group.value === '全部' || m.group === group.value) && (!kw.value || m.name.includes(kw.value) || m.api.includes(kw.value))));
const listSize = shallowRef(DEFAULT_PAGE_SIZE);
const lpage = ref(1);
watch([group, kw, listSize], () => { lpage.value = 1; });
const metricPage = useStaticPage<M>(() => '/metrics', () => ({ kw: kw.value, group: group.value === '全部' ? '' : group.value }), lpage, listSize);
watch(metricPage.items, (rows) => {
  if (!isStaticReal()) return;
  for (const row of rows) { const i = LIST.findIndex((x) => x.id === row.id); if (i >= 0) LIST[i] = row; else LIST.push(row); }
  if (!firstId.value && rows.length) firstId.value = rows[0].id;
});
const list = computed(() => isStaticReal() ? metricPage.items.value : filtered.value.slice((lpage.value - 1) * listSize.value, lpage.value * listSize.value));
const listTotal = computed(() => isStaticReal() ? metricPage.total.value : filtered.value.length);

const switcherItems = computed<EntitySwitcherItem[]>(() => list.value.map((row) => {
  const st = shownStatus(row);
  return {
    id: row.id,
    name: row.name,
    group: row.group,
    countText: row.unit || undefined,
    statusText: st,
    statusTone: statusTone(st),
  };
}));
const groupFilterOptions = computed(() => GROUPS.value.map((g) => ({ value: g, label: g === '全部' ? '全部分类' : g })));
const switcherGroup = computed({ get: () => group.value === '全部' ? '' : group.value, set: (v: string) => { group.value = v || '全部'; } });
const switcherGroupOptions = computed(() => [{ value: '', label: '全部' }, ...GROUPS.value.filter(g => g !== '全部').map(g => ({ value: g, label: g }))]);
function catalogRowProps(record: { id: string }) {
  return { onClick: () => pick(record.id), class: 'mt-click-row' };
}

const catalogColumns = [
  { title: '指标名称', key: 'name', ellipsis: true },
  { title: '指标分类', key: 'group', width: 160, ellipsis: true },
  { title: '单位', key: 'unit', width: 100 },
  { title: '负责人', key: 'owner', width: 140, ellipsis: true },
  { title: '状态', key: 'status', width: 140 },
];

// —— 指标详情取数（保持并发与上下文隔离契约）——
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
const VARIANTS = computed(() => isStaticReal() && isDraft.value
  ? (draftFields(cr.items.value, 'def').variants ?? rawDefinition.value.variants ?? []) as NonNullable<typeof rawDefinition.value.variants>
  : rawDefinition.value.variants ?? []);
const DISPLAY_DIMS = computed(() => isStaticReal() && isDraft.value && Array.isArray(draftFields(cr.items.value, 'def').dims)
  ? (draftFields(cr.items.value, 'def').dims as string[]).map((name) => DIMS.value.find((d) => d.dim === name) ?? { dim: name, hier: '', obj: '', def: '', note: '' })
  : DIMS.value);
const DENY = [
  { dim: '供应商', reason: '一个订单行对应多个供应商批次，按供应商拆分会重复计算，请用“采购金额”。' },
  { dim: '促销活动', reason: '一单可参加多个活动，金额不可加，请用“活动让利额”。' },
];

const refPage = ref(1);
watch(activeId, () => { refPage.value = 1; });
const referenceViewport = ref<HTMLElement | null>(null);
const { size: refSize } = useAdaptivePageSize({ container: referenceViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 100 });
const dimensionViewport = ref<HTMLElement | null>(null);
const dimensionPage = ref(1);
const { size: dimensionSize } = useAdaptivePageSize({ container: dimensionViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 100, onSizeChange: () => { dimensionPage.value = 1; } });
const extraViewport = ref<HTMLElement | null>(null);
const extraPage = ref(1);
const { size: extraSize } = useAdaptivePageSize({ container: extraViewport, rowHeight: 37, rowSelector: '.ant-table-tbody > tr.ant-table-row', min: 1, max: 100, onSizeChange: () => { extraPage.value = 1; } });

const aggregationColumns = fitColumns([
  { title: '度量名称', dataIndex: 'id', ellipsis: true },
  { title: '聚合方式', dataIndex: 'aggregation' },
  { title: '计算表达式', dataIndex: 'expression', ellipsis: true },
  { title: '贡献粒度', key: 'grain', ellipsis: true },
  { title: '分组规则', key: 'allocation' },
]);
const variantColumns = fitColumns([
  { title: '口径标签', dataIndex: 'label', ellipsis: true },
  { title: '默认口径', key: 'default', width: 120 },
]);
watch([activeId, tab], () => { dimensionPage.value = 1; extraPage.value = 1; });
watch(refSize, () => { refPage.value = 1; });
const referenceRows = useStaticPage<(typeof METRIC_REFS)[number]>(() => activeId.value ? `/metrics/${encodeURIComponent(activeId.value)}/refs` : '', () => ({}), refPage, refSize, () => !!activeId.value && !listMode.value && tab.value === 'refs' && !newTarget.value);

const dimCols = [
  { title: '维度名称', dataIndex: 'dim', width: 140 },
  { title: '层级', dataIndex: 'hier' },
  { title: '取自对象', dataIndex: 'obj', width: 180 },
  { title: '默认粒度', dataIndex: 'def', width: 110 },
  { title: '业务说明', dataIndex: 'note', ellipsis: { showTitle: true } },
];
const refCols = [
  { title: '资源类型', dataIndex: 'type', width: 120 },
  { title: '名称', key: 'name' },
  { title: '引用方式', dataIndex: 'note' },
];

const detailTabs = computed<DetailTab[]>(() => [
  { key: 'def', label: '口径定义' },
  { key: 'dims', label: '允许的维度', count: DISPLAY_DIMS.value.length || undefined },
  ...(RELATION_PLAN.value ? [{ key: 'aggregation', label: '关系聚合' }] : []),
  ...(isStaticReal() && VARIANTS.value.length ? [{ key: 'variants', label: '口径变体', count: VARIANTS.value.length }] : []),
  { key: 'refs', label: '引用与影响' },
]);

const deletion = useDefinitionDelete('metric', {
  target: () => cur.value.name ? { id: cur.value.id, name: cur.value.name } : undefined,
  enabled: () => isStaticReal() && !readonly.value && !definitionOpen.value && !newTarget.value,
  context: staticContextKey,
  afterDelete: async (id, current) => {
    const index = LIST.findIndex(item => item.id === id); if (index >= 0) LIST.splice(index, 1);
    firstId.value = '';
    await navigate({ ...route.query, metric: undefined, view: undefined });
    if (!current()) return;
    await metricPage.reload();
    if (current()) await loadGroups();
  },
});

const moreMenuItems = computed<ActionMenuItem[]>(() => [
  { key: 'copy', label: '复制调用标识', disabled: !cur.value.api },
  ...(isStaticReal() ? [{ key: 'delete', label: '删除指标', danger: true, disabled: !deletion.allowed.value || deletion.busy.value, tip: readonly.value ? reason.value : deletion.error.value }] : []),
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
  if (key === 'copy') { void copyIdentifier(); return; }
  if (key === 'delete') deletion.run();
}

const headerFacts = computed(() => [
  ...(cur.value.group ? [['分类', cur.value.group]] : []),
  ...(cur.value.unit ? [['单位', cur.value.unit]] : []),
  ...(cur.value.owner ? [['负责人', cur.value.owner]] : []),
]);

useAssistantCurrentDefinition('metric', () => activeId.value, () => readonly.value || definitionOpen.value || queryOpen.value || isDraft.value);
</script>

<template>
  <!-- 第 3 级：编辑 / 新建指标子界面 -->
  <DefinitionEditor :assistant-draft="newDefinition ? assistantDraft : undefined" v-model:open="definitionOpen" kind="metric"
    :target-id="newDefinition ? undefined : cur.id" :cr-id="newDefinition || !isDraft ? undefined : draft?.id"
    :new-target="!!cr.head.value?.targets.find((t) => t.kind === 'metric' && t.id === cur.id)?.isNew"
    :back-label="newDefinition || !activeId ? '返回指标口径' : '返回指标详情'" @saved="definitionSaved" />

  <!-- 第 3 级：指标查询子界面 -->
  <MetricsQueryDrawer v-if="queryOpen" v-model:open="queryOpen" :id="cur.id" :name="cur.name" :dimensions="RELATION_PLAN?.dimensions" />

  <template v-if="!definitionOpen && !queryOpen">
    <Teleport v-if="extraMounted" to="#page-extra">
      <a-tooltip :title="readonly ? reason : ''">
        <a-button :disabled="readonly" @click="!readonly && (isStaticReal() ? openDefinition(true) : openChange('新建指标'))">新建指标</a-button>
      </a-tooltip>
    </Teleport>

    <!-- 第 1 级：指标目录（仅 ?mode=list 或空库时呈现） -->
    <CatalogPage v-if="listMode || !activeId" title="指标口径">
      <template #filters>
        <a-select v-model:value="group" :options="groupFilterOptions" class="mt-group-sel" />
        <a-input-search v-model:value="kw" placeholder="搜索指标名称..." allow-clear class="mt-search-input" />
      </template>
      <template #actions>
        <a-button v-if="activeId" @click="pick(activeId)">返回指标详情</a-button>
        <a-tooltip :title="readonly ? reason : ''">
          <a-button type="primary" :disabled="readonly" @click="!readonly && (isStaticReal() ? openDefinition(true) : openChange('新建指标'))">新建指标</a-button>
        </a-tooltip>
      </template>

      <a-alert v-if="groupsError" type="error" :message="groupsError" show-icon class="mt-inline-alert">
        <template #action><a-button size="small" @click="loadGroups">重试分类</a-button></template>
      </a-alert>
      <a-alert v-if="metricPage.error.value" type="error" :message="metricPage.error.value" show-icon class="mt-inline-alert" />

      <a-table :columns="catalogColumns" :data-source="list" :loading="metricPage.loading.value" :pagination="false" row-key="id" size="middle"
        :custom-row="catalogRowProps">
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'name'"><span class="mt-row-title">{{ record.name }}</span></template>
          <template v-else-if="column.key === 'group'"><span class="c-2">{{ record.group || '—' }}</span></template>
          <template v-else-if="column.key === 'unit'"><span class="c-2">{{ record.unit || '—' }}</span></template>
          <template v-else-if="column.key === 'owner'"><span class="c-2">{{ record.owner || '—' }}</span></template>
          <template v-else-if="column.key === 'status'"><StatusDot :tone="statusTone(shownStatus(record))" :text="shownStatus(record)" /></template>
        </template>
      </a-table>

      <template #footer>
        <AppPagination v-model:page="lpage" v-model:size="listSize" :total="listTotal" unit="个" :empty="false" />
      </template>
    </CatalogPage>

    <!-- 第 2 级：指标详情（直达双层层次卡片 + 弹出切换） -->
    <DetailPage v-else v-model:tab="tab" :title="cur.name || activeId" :tabs="detailTabs" :seed="cur.group || activeId">
      <template v-if="isDraft && draft && (!isStaticReal() || cr.head.value?.status === '草稿')" #banner>
        <DraftBanner :draft="draft" @submit="cr.submit" @discard="cr.discard" />
      </template>

      <template #switcher>
        <EntitySwitcher
          :current-name="cur.name || activeId"
          :active-id="activeId"
          :current-group="cur.group"
          :items="switcherItems"
          :loading="metricPage.loading.value"
          :total="listTotal"
          :page="lpage"
          :size="listSize"
          :kw="kw"
          :group-filter="switcherGroup"
          :group-options="switcherGroupOptions"
          search-placeholder="搜索指标名称..."
          empty-text="没有匹配的指标"
          aria-label="切换指标口径"
          unit="个"
          list-label="查看目录"
          @pick="pick"
          @update:kw="kw = $event"
          @update:group-filter="switcherGroup = $event"
          @update:page="lpage = $event"
          @update:size="listSize = $event"
          @back-to-list="toCatalog"
        >
          <template #footer>
            <a-button type="primary" size="small" :disabled="readonly" @click="!readonly && (isStaticReal() ? openDefinition(true) : openChange('新建指标'))">新建指标</a-button>
          </template>
        </EntitySwitcher>
      </template>

      <template #status>
        <span v-if="cur.group" class="mt-group-chip">{{ cur.group }}</span>
        <StatusDot :tone="statusTone(shownStatus(cur))" :text="shownStatus(cur)" />
      </template>

      <template #actions>
        <a-button v-if="isStaticReal() && !isDraft && !newTarget && cur.name" @click="openQuery()">查询</a-button>
        <a-tooltip v-if="isStaticReal()" :title="readonly ? reason : ''">
          <a-button type="primary" :disabled="readonly" @click="openDefinition()">编辑口径</a-button>
        </a-tooltip>
        <ActionMenu :items="moreMenuItems" @select="onMoreSelect" />
      </template>

      <template v-if="headerFacts.length" #meta>
        <div class="mt-fact-bar">
          <span v-for="[label, value] in headerFacts" :key="label">
            <span class="mt-fact-label">{{ label }}：</span><span class="mt-fact-val">{{ value }}</span>
          </span>
        </div>
      </template>

      <a-alert v-if="deletion.error.value || metricDetailError" type="error" :message="deletion.error.value || metricDetailError" show-icon class="mt-inline-alert" />

      <!-- 口径定义 -->
      <div v-if="tab === 'def'" class="mt-def-pane">
        <section class="mt-section">
          <h3 class="mt-h3">计算公式</h3>
          <div class="mt-formula num" :title="FORMULA">{{ FORMULA }}</div>
        </section>

        <section class="mt-section">
          <h3 class="mt-h3">口径约束与设置</h3>
          <dl class="mt-kv-grid">
            <div v-for="d in DISPLAY_DEF" :key="d.k" class="mt-kv-row">
              <dt>{{ d.k }}</dt><dd :title="d.v">{{ d.v }}</dd>
            </div>
            <div class="mt-kv-row">
              <dt>允许的维度</dt>
              <dd>
                <template v-if="DISPLAY_DIMS.length">
                  {{ DISPLAY_DIMS.slice(0, 6).map((d) => d.dim).join('、') }}{{ DISPLAY_DIMS.length > 6 ? ` 等 ${DISPLAY_DIMS.length} 个` : '' }}
                  <button type="button" class="ui-text-btn mt-link-gap" @click="tab = 'dims'">查看明细</button>
                </template>
                <span v-else class="mt-muted">暂未配置</span>
              </dd>
            </div>
            <div class="mt-kv-row">
              <dt>调用标识</dt>
              <dd class="mt-code-cell">
                <code class="num">{{ cur.api || '—' }}</code>
                <button v-if="cur.api" type="button" class="ui-text-btn" @click="copyIdentifier">复制</button>
              </dd>
            </div>
          </dl>
        </section>
      </div>

      <!-- 允许的维度 -->
      <div v-else-if="tab === 'dims'" class="mt-tab-pane">
        <div ref="dimensionViewport" class="paged-scroll">
          <a-table :columns="fitColumns(dimCols)" :data-source="DISPLAY_DIMS.slice((dimensionPage - 1) * dimensionSize, dimensionPage * dimensionSize)" :pagination="false" table-layout="fixed" size="middle" row-key="dim" />
        </div>
        <div v-if="!isStaticReal() && DENY.length" class="mt-deny-wrap">
          <h3 class="mt-h3">不可拆分维度</h3>
          <a-table :columns="[{ title: '维度', dataIndex: 'dim', width: 140 }, { title: '原因', dataIndex: 'reason' }]" :data-source="DENY" :pagination="false" size="small" row-key="dim" />
        </div>
      </div>

      <!-- 关系聚合 -->
      <div v-else-if="tab === 'aggregation'" class="mt-tab-pane">
        <div class="mt-sub-bar">
          <span class="c-2">根对象：{{ RELATION_PLAN?.root.objectType }} · {{ RELATION_PLAN?.joins.length || 0 }} 条关联路径</span>
        </div>
        <div ref="extraViewport" class="paged-scroll">
          <a-table size="middle" table-layout="fixed" :pagination="false" row-key="id" :columns="aggregationColumns"
            :data-source="RELATION_PLAN?.measures.slice((extraPage - 1) * extraSize, extraPage * extraSize) || []">
            <template #bodyCell="{ column, record }">
              <span v-if="column.key === 'grain'" :title="record.grain.join(' × ')">{{ record.grain.join(' × ') }}</span>
              <span v-else-if="column.key === 'allocation'">{{ record.allocation === 'per_group' ? '每组独立' : '禁止跨组' }}</span>
            </template>
          </a-table>
        </div>
      </div>

      <!-- 口径变体 -->
      <div v-else-if="tab === 'variants'" class="mt-tab-pane">
        <div ref="extraViewport" class="paged-scroll">
          <a-table size="middle" table-layout="fixed" :pagination="false" row-key="code" :columns="variantColumns"
            :data-source="VARIANTS.slice((extraPage - 1) * extraSize, extraPage * extraSize)">
            <template #bodyCell="{ column, record }">
              <span v-if="column.key === 'default'">{{ record.default ? '默认' : '—' }}</span>
            </template>
          </a-table>
        </div>
      </div>

      <!-- 引用与影响 -->
      <div v-else class="mt-tab-pane">
        <a-alert v-if="referenceRows.error.value" type="error" :message="referenceRows.error.value" show-icon class="mt-inline-alert" />
        <div ref="referenceViewport" class="paged-scroll">
          <a-table :columns="fitColumns(refCols)" :data-source="isStaticReal() ? referenceRows.items.value : REFS.slice((refPage - 1) * refSize, refPage * refSize)" :loading="referenceRows.loading.value" :pagination="false" size="middle" row-key="name">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'name'">
                <router-link v-if="record.to" :to="record.to">{{ record.name }}</router-link>
                <span v-else class="c-1">{{ record.name }}</span>
              </template>
            </template>
          </a-table>
        </div>
      </div>

      <template v-if="tab !== 'def'" #footer>
        <AppPagination v-if="tab === 'dims'" v-model:page="dimensionPage" v-model:size="dimensionSize" :total="DISPLAY_DIMS.length" unit="条" :empty="false" />
        <AppPagination v-else-if="tab === 'aggregation'" v-model:page="extraPage" v-model:size="extraSize" :total="RELATION_PLAN?.measures.length || 0" unit="条" :empty="false" />
        <AppPagination v-else-if="tab === 'variants'" v-model:page="extraPage" v-model:size="extraSize" :total="VARIANTS.length" unit="条" :empty="false" />
        <AppPagination v-else v-model:page="refPage" v-model:size="refSize" :total="isStaticReal() ? referenceRows.total.value : REFS.length" unit="条" :empty="false" />
      </template>
    </DetailPage>
  </template>

  <StartChangeModal v-model:open="changeOpen" :target-name="changeTarget" @ok="start" />
</template>

<style scoped>
.mt-group-sel { width: 150px; }
.mt-search-input { width: 220px; }
.mt-row-title { color: var(--text-1); font-weight: 500; }
:deep(.mt-click-row) { cursor: pointer; }
.mt-inline-alert { margin: 12px 24px 0; }
.mt-draft-banner { margin-bottom: 8px; }
.mt-group-chip {
  display: inline-flex; align-items: center; height: 22px; padding: 0 9px; border-radius: 999px;
  background: var(--soft-chip-bg); color: var(--text-2); font-size: 12px; font-weight: 500;
}
.mt-fact-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 24px; padding: 2px 0; }
.mt-fact-label { color: var(--text-3); }
.mt-fact-val { color: var(--text-2); }
.mt-def-pane { max-width: 1040px; padding: 16px 24px 36px; display: flex; flex-direction: column; gap: 16px; }
.mt-section { padding: 10px 0 20px; border-bottom: 1px solid var(--line-subtle, var(--g4)); display: flex; flex-direction: column; gap: 12px; }
.mt-section:last-child { border-bottom: 0; }
.mt-h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); }
.mt-formula { padding: 10px 14px; background: var(--surface-subtle, var(--g2)); border: var(--border); border-radius: var(--radius-panel); font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; color: var(--text-1); overflow-wrap: anywhere; }
.mt-kv-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 36px; margin: 0; }
.mt-kv-row { display: grid; grid-template-columns: 104px minmax(0, 1fr); align-items: baseline; column-gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.mt-kv-row dt { margin: 0; color: var(--text-3); }
.mt-kv-row dd { margin: 0; min-width: 0; color: var(--text-1); overflow-wrap: anywhere; }
.mt-link-gap { margin-left: 8px; }
.mt-code-cell { display: inline-flex; align-items: center; gap: 10px; }
.mt-muted { color: var(--text-3); }
.mt-tab-pane { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.mt-tab-pane :deep(.ant-table-wrapper) { padding: 0 12px; }
.mt-tab-pane :deep(.ant-table-cell) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mt-sub-bar { padding: 12px 24px 4px; font-size: var(--font-secondary); }
.mt-deny-wrap { padding: 16px 24px 20px; border-top: 1px solid var(--line-subtle, var(--g4)); display: flex; flex-direction: column; gap: 10px; }
@media (max-width: 900px) {
  .mt-def-pane { padding: 12px 16px 28px; }
  .mt-kv-grid { grid-template-columns: minmax(0, 1fr); }
}
</style>
