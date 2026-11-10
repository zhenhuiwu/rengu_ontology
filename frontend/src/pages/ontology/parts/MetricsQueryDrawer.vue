<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import dayjs, { type Dayjs } from 'dayjs';
import AppPagination from '@/components/AppPagination.vue';
import QaQuerySources from '@/pages/qa/components/QaQuerySources.vue';
import { currentApiContext } from '@/api/http';
import { queryMetric, captureMetricExecution, metricExecutions, replayMetricExecution, type MetricExecution, type MetricQueryDimension, type MetricQueryInput, type MetricQueryResult } from '@/api/metricsQuery';
const props = defineProps<{ id: string; name: string; dimensions?: MetricQueryDimension[] }>();
const open = defineModel<boolean>('open', { default: false });
const inputMode = ref<'current' | 'history' | 'execution'>('current'), executionId = ref(''), asOf = ref('');
const historyTime = computed<Dayjs | undefined>({ get: () => asOf.value ? dayjs(asOf.value) : undefined, set: value => { asOf.value = value?.isValid() ? value.toISOString() : ''; } });
const executions = ref<MetricExecution[]>([]), executionsError = ref('');
const snapshot = ref(true), days = ref<number | null>(30), period = ref<'none' | 'day' | 'week' | 'month'>('day'), at = ref('');
const scopeMode = computed({ get: () => snapshot.value ? 'snapshot' : 'range', set: (value: string) => { snapshot.value = value === 'snapshot'; } });
const groupBy = ref<string[]>([]), discoveredDimensions = ref<MetricQueryDimension[]>();
interface Filter { dimension: string; type: 'text' | 'number' | 'boolean' | 'null'; value: string | number | null }
const filters = ref<Filter[]>([]);
const result = ref<MetricQueryResult>(), error = ref(''), busy = ref(false), page = ref(1), pageSize = ref(10);
const queried = ref(false), total = ref(0);
const dimensions = computed(() => discoveredDimensions.value ?? props.dimensions ?? []);
const inputProofRows = computed(() => result.value?.proof?.inputs ?? result.value?.execution?.inputProof?.sources ?? []);
const dimensionOptions = computed(() => dimensions.value.map(d => ({ value: d.id, label: `${d.label}（${d.id}）` })));
const contextKey = () => JSON.stringify(currentApiContext());
const signature = () => JSON.stringify([open.value, props.id, contextKey(), inputMode.value, executionId.value, asOf.value, snapshot.value, days.value, period.value, at.value, groupBy.value, filters.value]);
const requestKey = () => JSON.stringify([signature(), page.value, pageSize.value]);
let seq = 0;
watch(signature, () => { ++seq; busy.value = false; queried.value = false; total.value = 0; result.value = undefined; error.value = ''; page.value = 1; }, { flush: 'sync' });
watch(snapshot, value => { if (value) at.value = ''; }, { flush: 'sync' });
watch(() => [open.value, props.id, contextKey()], () => {
  if (!open.value) return;
  inputMode.value = 'current'; executionId.value = ''; asOf.value = ''; executions.value = []; executionsError.value = '';
  snapshot.value = true; days.value = 30; at.value = ''; groupBy.value = []; filters.value = []; discoveredDimensions.value = undefined;
  void loadExecutions();
}, { immediate: true });
onBeforeUnmount(() => { ++seq; });
const validation = computed(() => {
  if (inputMode.value === 'execution') return executionId.value ? '' : '请选择真实捕获的执行输入';
  if (inputMode.value === 'history' && (!asOf.value || !Number.isFinite(new Date(asOf.value).getTime()) || new Date(asOf.value).getTime() > Date.now())) return '请选择已捕获范围内的历史时间';
  if (!snapshot.value && (!Number.isInteger(days.value) || Number(days.value) < 1 || Number(days.value) > 93)) return '时间范围须为1至93天';
  if (!snapshot.value && at.value && Number.isNaN(new Date(at.value).getTime())) return '请选择有效的查询截止时间';
  if (filters.value.some(f => !dimensions.value.some(d => d.id === f.dimension) || (f.type === 'number' && (f.value === '' || f.value == null || !Number.isFinite(Number(f.value)))))) return '请补全筛选字段和有效数值';
  return '';
});
async function loadExecutions() {
  const id = props.id, key = contextKey();
  try {
    const response = await metricExecutions(id);
    if (!open.value || props.id !== id || contextKey() !== key) return;
    executions.value = response.items; executionsError.value = '';
  } catch (e) { if (open.value && props.id === id && contextKey() === key) executionsError.value = e instanceof Error ? e.message : String(e); }
}
function buildInput(): MetricQueryInput {
  const selected: NonNullable<MetricQueryInput['filters']> = {};
  for (const filter of filters.value) {
    const value = filter.type === 'null' ? null : filter.type === 'number' ? Number(filter.value) : filter.type === 'boolean' ? filter.value === 'true' : String(filter.value ?? '');
    (selected[filter.dimension] ??= []).push(value);
  }
  const releaseVersion = currentApiContext().ver;
  return { ...(releaseVersion ? { releaseVersion } : {}), snapshot: snapshot.value, page: page.value, size: pageSize.value,
    ...(inputMode.value === 'history' ? {asOf:new Date(asOf.value).toISOString()} : {}),
    ...(!snapshot.value ? { days: Number(days.value) } : {}), period: snapshot.value ? 'none' : period.value, ...(!snapshot.value && at.value ? { at: new Date(at.value).toISOString() } : {}),
    groupBy: [...groupBy.value], ...(filters.value.length ? { filters: selected } : {}) };
}
async function run(action: 'query' | 'capture' = 'query') {
  if (!open.value || busy.value || validation.value) return;
  const my = ++seq, key = requestKey(); queried.value = true; busy.value = true; error.value = ''; result.value = undefined;
  try {
    const response = action === 'capture' ? await captureMetricExecution(props.id, { ...buildInput(), page: 1 })
      : inputMode.value === 'execution' ? await replayMetricExecution(props.id, executionId.value, page.value, pageSize.value)
      : await queryMetric(props.id, buildInput());
    if (my !== seq || key !== requestKey()) return;
    if (action === 'capture' && response.executionId) {
      inputMode.value = 'execution'; executionId.value = response.executionId;
      queried.value = true; void loadExecutions();
    }
    result.value = response; total.value = response.total;
    if (response.dimensions) discoveredDimensions.value = response.dimensions;
  } catch (e) { if (my === seq && key === requestKey()) error.value = e instanceof Error ? e.message : String(e); }
  finally { if (my === seq) busy.value = false; }
}
const columns = computed(() => [{ title: '期间', dataIndex: 'date', key: 'date' }, ...[...new Set((result.value?.rows ?? []).flatMap(row => Object.keys(row.dimensions ?? {})))].map(id => ({ title: dimensions.value.find(d => d.id === id)?.label ?? id, key: id })), { title: '指标值', dataIndex: 'value', key: 'value' }]);
const rows = computed(() => (result.value?.rows ?? []).map((row, index) => ({ ...row, key: index })));
watch([page, pageSize], ([, size], [, previousSize]) => {
  ++seq; busy.value = false;
  if (size !== previousSize && page.value !== 1) { page.value = 1; return; }
  if (queried.value) void run();
});
</script>

<template>
  <a-drawer :open="open" :title="`${name} · 查询`" :width="'min(900px, 100vw)'" :closable="!busy" :mask-closable="!busy" :keyboard="!busy" @close="!busy && (open = false)">
    <div class="metric-query">
      <div class="mq-grid"><a-form-item label="执行数据"><a-select v-model:value="inputMode" aria-label="执行数据" :options="[{ value: 'current', label: '当前授权数据' }, { value: 'history', label: '历史平台快照' }, { value: 'execution', label: '固定执行输入重放' }]" /></a-form-item><a-form-item v-if="inputMode === 'execution'" label="已捕获执行"><a-select v-model:value="executionId" show-search option-filter-prop="label" placeholder="选择真实执行快照" :options="executions.map(e => ({ value: e.executionId, label: `${e.capturedAt} · ${e.executionId.slice(0, 8)}` }))" /></a-form-item><a-form-item v-if="inputMode === 'history'" label="历史数据时点"><a-date-picker v-model:value="historyTime" aria-label="历史数据时点" show-time format="YYYY-MM-DD HH:mm:ss" placeholder="选择历史时点" /></a-form-item></div>
      <a-alert v-if="inputMode === 'execution'" type="info" message="按原始参数从持久输入重新计算。旧执行没有捕获输入时无法重建历史业务状态。" show-icon />
      <a-alert v-if="executionsError" type="warning" :message="executionsError" show-icon />
      <a-form v-if="inputMode !== 'execution'" layout="vertical">
        <div class="mq-grid"><a-form-item label="数据范围"><a-select v-model:value="scopeMode" :options="[{ value: 'snapshot', label: '全部数据' }, { value: 'range', label: '最近若干天' }]" /></a-form-item><a-form-item label="查询截止时间（可选）"><a-date-picker :value="at || undefined" aria-label="查询截止时间" value-format="YYYY-MM-DDTHH:mm" show-time format="YYYY-MM-DD HH:mm" :disabled="snapshot" placeholder="默认当前" @update:value="(v: any) => (at = typeof v === 'string' ? v : '')" /></a-form-item></div>
        <div v-if="!snapshot" class="mq-grid"><a-form-item label="天数"><a-input-number v-model:value="days" :min="1" :max="93" :precision="0" /></a-form-item><a-form-item label="时间粒度"><a-select v-model:value="period" :options="[{ value: 'none', label: '期间合计' }, { value: 'day', label: '按天' }, { value: 'week', label: '按周' }, { value: 'month', label: '按月' }]" /></a-form-item></div>
        <a-form-item label="分组"><a-select v-model:value="groupBy" mode="multiple" :options="dimensionOptions" :disabled="!dimensions.length" placeholder="选择口径允许的分组字段" /></a-form-item>
        <div class="mq-heading"><span class="t-14 fw-600">筛选条件</span><a-button size="small" :disabled="!dimensions.length" @click="filters.push({ dimension: '', type: 'text', value: '' })">添加筛选</a-button></div>
        <div v-for="(filter, i) in filters" :key="i" class="mq-filter">
          <a-select v-model:value="filter.dimension" aria-label="筛选字段" :options="dimensionOptions" placeholder="筛选字段" />
          <a-select v-model:value="filter.type" aria-label="筛选值类型" :options="[{ value: 'text', label: '文本' }, { value: 'number', label: '数值' }, { value: 'boolean', label: '是否' }, { value: 'null', label: '空值' }]" @change="filter.value = filter.type === 'boolean' ? 'true' : ''" />
          <a-input-number v-if="filter.type === 'number'" :value="typeof filter.value === 'number' ? filter.value : undefined" aria-label="数值筛选值" @change="(value: number | null) => filter.value = value" />
          <a-select v-else-if="filter.type === 'boolean'" v-model:value="filter.value" aria-label="是否筛选值" :options="[{ value: 'true', label: '是' }, { value: 'false', label: '否' }]" />
          <a-input v-else-if="filter.type === 'text'" :value="String(filter.value ?? '')" aria-label="文本筛选值" @update:value="(value: string) => filter.value = value" />
          <span v-else class="c-3">空值</span>
          <a-button size="small" @click="filters.splice(i, 1)">移除</a-button>
        </div>
      </a-form>
      <a-alert v-if="validation || error" :type="error ? 'error' : 'warning'" :message="error || validation" show-icon />
      <div class="mq-actions"><a-button type="primary" :loading="busy" :disabled="!!validation" @click="run()">{{ inputMode === 'execution' ? '重放固定执行' : inputMode === 'history' ? '查询历史数据' : '查询当前数据' }}</a-button><a-button v-if="inputMode !== 'execution'" :disabled="busy || !!validation || !!currentApiContext().previewAs" @click="run('capture')">捕获本次执行输入</a-button></div>
      <template v-if="result">
        <a-descriptions size="small" :column="2"><a-descriptions-item label="数据模式"><a-tag>{{ result.dataMode === 'execution_snapshot' ? '固定执行输入' : result.dataMode === 'history' ? '历史平台快照' : result.dataMode === 'current' ? '当前数据' : result.dataMode || '未提供' }}</a-tag></a-descriptions-item><a-descriptions-item label="数据截至">{{ result.dataCutoff || '未提供' }}</a-descriptions-item><a-descriptions-item v-if="result.scope" label="查询范围">{{ result.scope }}</a-descriptions-item><a-descriptions-item v-if="result.executionId" label="执行编号" :span="2">{{ result.executionId }}</a-descriptions-item><a-descriptions-item v-if="result.capturedAt" label="输入捕获于">{{ result.capturedAt }}</a-descriptions-item><a-descriptions-item v-if="result.proof" label="输入完整性">{{ result.proof.complete ? '完整捕获' : '不完整' }}</a-descriptions-item></a-descriptions>
        <a-collapse v-if="inputProofRows.length"><a-collapse-panel key="proof" header="执行输入与来源证明"><p class="mq-digest">输入摘要 {{ result.inputDigest || result.execution?.inputProof?.digest }}</p><div v-for="(item, index) in inputProofRows" :key="index"><p>{{ item.alias }} · {{ item.objectType }} · {{ item.rowCount }} 行 · {{ item.columns.join('、') }}</p><p v-if="item.bound?.relation" class="t-12 c-3">沿 {{ item.bound.relation }} 从 {{ item.bound.parent }} 的 {{ item.bound.keyCount }} 个真实键读取，上限 {{ item.bound.maxRows }} 行。</p></div><p class="t-12 c-3">授权按当前调用者、用途、行范围和字段重新核验。独立来源保留各自读取观察。</p></a-collapse-panel></a-collapse>
        <a-table :columns="columns" :data-source="rows" :pagination="false" :scroll="{ x: 600 }" size="small" row-key="key"><template #bodyCell="{ column, record }"><template v-if="!['date', 'value'].includes(column.key)">{{ record.dimensions?.[column.key] ?? '空值' }}</template><template v-else>{{ record[column.key] ?? '空值' }}</template></template></a-table>
        <QaQuerySources :sources="result.dataSources" :execution="result.queryExecution" />
      </template>
      <AppPagination v-if="queried" v-model:page="page" v-model:size="pageSize" :total="total" variant="full" unit="条" />
    </div>
  </a-drawer>
</template>

<style scoped>
.metric-query { display: grid; gap: 16px; }
.mq-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.mq-actions { display: flex; gap: 8px; flex-wrap: wrap; }
.mq-digest { overflow-wrap: anywhere; }
.mq-heading { display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; }
.mq-filter { display: grid; grid-template-columns: minmax(120px, 1fr) 100px minmax(100px, 1fr) auto; gap: 8px; margin-bottom: 8px; }
.mq-filter > * { min-width: 0; width: 100%; }
@media (max-width: 760px) { .mq-grid, .mq-filter { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
</style>
