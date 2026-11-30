<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue';
import { DownloadOutlined } from '@ant-design/icons-vue';
import EChart from '@/components/EChart.vue';
import { GRAY } from '@/theme';
import type { QaChainTable } from '@/api/qa';
import type { MetricDrillTarget } from '@/api/metricsQuery';
import { currentApiContext } from '@/api/http';
import { useAuthStore } from '@/stores/auth';
import { formatTableValue } from '@/utils/dateTime';
import MetricDrillDrawer from '../pages/MetricDrillDrawer.vue';
import { metricDrillTarget } from '../pages/metricDrillTarget';

const props = defineProps<{ table: QaChainTable; question: string; sessionId: string; turnId: string; readonly?: boolean; request?: { type: 'bar' | 'line' | 'pie' } }>();
const auth = useAuthStore();
type ResultViewMode = 'table' | 'bar' | 'line' | 'pie';
const chartType = (question: string): ResultViewMode =>
  /饼图|占比图|环形图/.test(question) ? 'pie' : /折线图/.test(question) ? 'line' : /柱状图|柱形图|条形图/.test(question) ? 'bar' : 'table';
const view = ref<ResultViewMode>(chartType(props.question));
const storageKey = computed(() => {
  const c = currentApiContext();
  const userId = auth.user?.code;
  return userId && c.ontologyId && props.sessionId && props.turnId
    ? `ontology:qa-view:v1:${JSON.stringify([userId, c.ontologyId, c.ver ?? '', c.previewAs ?? '', props.sessionId, props.turnId])}` : '';
});
watch(storageKey, (key) => {
  let saved: string | null = null;
  try { if (key) saved = localStorage.getItem(key); } catch { /* Storage can be unavailable. */ }
  view.value = saved === 'table' || saved === 'bar' || saved === 'line' || saved === 'pie' ? saved : chartType(props.question);
}, { immediate: true, flush: 'sync' });
function selectView(value: unknown) {
  if (value !== 'table' && value !== 'bar' && value !== 'line' && value !== 'pie') return;
  view.value = value;
  try { if (storageKey.value) localStorage.setItem(storageKey.value, value); } catch { /* The current view still works. */ }
}
watch(() => props.request, (request) => { if (request) selectView(request.type); }, { flush: 'sync' });
const columns = computed(() => props.table.columns.map((c) => ({ key: c.key, dataIndex: c.key, title: c.title, align: (c.align ?? 'left') as 'left' | 'right' })));
const rows = computed(() => props.table.items.map((row, i) => ({ ...row, ...Object.fromEntries(props.table.columns.map(col => [col.key, formatTableValue(row[col.key], col.dataType)])), _k: i })));
const drill = shallowRef<{ title: string; target: MetricDrillTarget }>();
const targets = computed(() => props.table.items.map(row => Object.fromEntries(Object.entries(props.table.metricDrill ?? {})
  .filter(([key]) => row[key] != null)
  .map(([key, descriptor]) => [key, metricDrillTarget(descriptor, row)]))));
const showTable = computed(() => rows.value.length > 1 || columns.value.length > 1 || targets.value.some(row => Object.values(row).some(Boolean)));
watch(storageKey, () => { drill.value = undefined; });
function openDrill(row: number, key: string, title: string) {
  const target = targets.value[row]?.[key];
  if (target) drill.value = { title, target };
}
function chartNumber(value: unknown, type?: string) {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value !== 'string' || !/^(number|integer|int|long|float|double|decimal|numeric|money|percent|整数|数值|小数|金额|百分比)$/i.test(type ?? '')) return null;
  if (!/^[+-]?\d+(?:\.\d+)?(?:e[+-]?\d+)?$/i.test(value)) return null;
  const num = Number(value);
  return Number.isFinite(num) && Math.abs(num) <= Number.MAX_SAFE_INTEGER ? num : null;
}
const chartData = computed(() => {
  const items = props.table.items;
  if (!items.length) return null;
  const numeric = props.table.columns.filter(col => items.some(row => row[col.key] != null)
    && items.every(row => row[col.key] == null || chartNumber(row[col.key], col.dataType) !== null));
  const labels = props.table.columns.filter(col => !numeric.includes(col) && items.every(row => typeof row[col.key] === 'string' && String(row[col.key]).trim()));
  if (labels.length !== 1 || !numeric.length || numeric.length + labels.length !== props.table.columns.length) return null;
  const names = items.map((row) => String(row[labels[0].key]));
  if (new Set(names).size !== names.length) return null;
  return { names, numeric, labelType: labels[0].dataType };
});
const canPie = computed(() => {
  const data = chartData.value;
  if (!data || data.numeric.length !== 1 || data.names.length < 2 || data.names.length > 12) return false;
  const col = data.numeric[0];
  const values = props.table.items.map(row => chartNumber(row[col.key], col.dataType));
  return values.every(v => v !== null && v >= 0) && values.some(v => (v ?? 0) > 0);
});
const viewOptions = computed(() => [
  { label: '表格', value: 'table' },
  { label: '柱状图', value: 'bar' },
  { label: '折线图', value: 'line' },
  ...(canPie.value ? [{ label: '占比', value: 'pie' }] : []),
]);
const categoryLabel = (value: unknown) => String(formatTableValue(value, chartData.value?.labelType));
function chartPoint({ dataIndex, seriesIndex }: { dataIndex: number; seriesIndex: number }) {
  const column = chartData.value?.numeric[view.value === 'pie' ? 0 : seriesIndex];
  if (column) openDrill(dataIndex, column.key, column.title);
}
const option = computed(() => {
  const data = chartData.value;
  if (view.value === 'pie' && data && canPie.value) {
    const col = data.numeric[0];
    return {
      tooltip: { trigger: 'item', formatter: '{b}：{c} ({d}%)' },
      legend: {
        bottom: 6,
        type: 'scroll',
        textStyle: { color: GRAY.g9 },
        pageTextStyle: { color: GRAY.g8 },
        pageIconColor: GRAY.g9,
        pageIconInactiveColor: GRAY.g6,
      },
      series: [
        {
          name: col.title,
          type: 'pie',
          radius: ['42%', '66%'],
          center: ['50%', '44%'],
          itemStyle: { borderRadius: 4, borderColor: GRAY.g1, borderWidth: 2 },
          label: { formatter: '{b} {d}%', color: GRAY.g9 },
          labelLine: { lineStyle: { color: GRAY.g6 } },
          data: data.names.map((name, idx) => ({
            name: categoryLabel(name),
            value: chartNumber(props.table.items[idx]?.[col.key], col.dataType) ?? 0,
          })),
        },
      ],
    };
  }
  return {
    tooltip: { trigger: 'axis' },
    legend: { show: (data?.numeric.length ?? 0) > 1, textStyle: { color: GRAY.g9 } },
    grid: { left: 60, right: 30, top: 45, bottom: 70, containLabel: true },
    xAxis: {
      type: 'category',
      data: data?.names ?? [],
      axisLine: { lineStyle: { color: GRAY.g5 } },
      axisLabel: { color: GRAY.g8, formatter: categoryLabel, rotate: (data?.names.length ?? 0) > 6 ? 30 : 0, hideOverlap: true },
      axisPointer: { label: { formatter: (params: { value: unknown }) => categoryLabel(params.value) } },
    },
    yAxis: {
      type: 'value',
      name: data?.numeric.length === 1 ? data.numeric[0].title : '',
      nameTextStyle: { color: GRAY.g8 },
      axisLabel: { color: GRAY.g8 },
      splitLine: { lineStyle: { color: GRAY.g4 } },
    },
    series: data?.numeric.map((col) => ({ name: col.title, type: view.value === 'line' ? 'line' : 'bar', data: props.table.items.map(row => chartNumber(row[col.key], col.dataType)), barMaxWidth: 48 })) ?? [],
  };
});
function exportCsv() {
  if (!rows.value.length || !columns.value.length) return;
  const escape = (v: unknown) => {
    let s = v == null ? '' : String(v);
    if (/^[=+@\t\r]/.test(s) || (/^-/.test(s) && !/^-\d+(?:\.\d+)?%?$/.test(s.trim()))) {
      s = `'${s}`;
    }
    return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const header = columns.value.map(c => escape(c.title)).join(',');
  const body = rows.value.map(row => columns.value.map(c => escape((row as Record<string, unknown>)[c.key])).join(',')).join('\r\n');
  const blob = new Blob([`\uFEFF${header}\r\n${body}`], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = `${(props.table.title || '查询结果').replace(/[\\/:*?"<>|]/g, '_').slice(0, 40)}.csv`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
</script>

<template>
  <div v-if="showTable || view !== 'table'" class="qa-result">
    <div v-if="chartData || rows.length > 1" class="qa-result-toolbar">
      <a-segmented v-if="chartData" :value="view === 'pie' && !canPie ? 'table' : view" size="small" :options="viewOptions" @update:value="selectView" />
      <span v-else class="t-12 c-3">{{ table.summary }}</span>
      <div class="qa-result-toolbar-right">
        <span v-if="chartData && table.summary" class="t-12 c-3">{{ table.summary }}</span>
        <a-tooltip title="导出 CSV">
          <a-button type="text" size="small" class="qa-export-btn" aria-label="导出 CSV" @click="exportCsv"><DownloadOutlined /></a-button>
        </a-tooltip>
      </div>
    </div>
    <div v-if="view !== 'table' && chartData && (view !== 'pie' || canPie)" class="qa-result-chart" role="img" :aria-label="`${view === 'pie' ? '占比图' : view === 'bar' ? '柱状图' : '折线图'}：${table.title}`">
      <EChart :option="option" @point-click="chartPoint" />
    </div>
    <template v-else>
      <div v-if="view !== 'table' && (!chartData || (view === 'pie' && !canPie))" class="qa-result-hint">当前结果暂不适合该图表类型，已展示数据表。</div>
      <a-table v-if="showTable" size="small" row-key="_k" :columns="columns" :data-source="rows" :pagination="table.paged ? { pageSize: 10, size: 'small', showSizeChanger: false } : false" :scroll="{ x: 'max-content' }">
        <template #bodyCell="{ column, record, text }">
          <button v-if="targets[record._k]?.[column.key]" type="button" class="ui-text-btn num"
            :aria-label="`下钻 ${column.title} ${text}`" @click="openDrill(record._k, column.key, column.title)">{{ text }}</button>
          <template v-else>{{ text }}</template>
        </template>
      </a-table>
    </template>
    <MetricDrillDrawer v-if="drill" :target="drill.target" :title="drill.title" :readonly="readonly" @close="drill = undefined" />
  </div>
</template>

<style scoped>
.qa-result { min-width: 0; margin: 0 40px 12px 0; background: var(--g1); }
.qa-result-toolbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; padding: 8px 12px; border: var(--border); border-bottom: 0; }
.qa-result-toolbar-right { display: inline-flex; align-items: center; gap: 8px; margin-left: auto; }
.qa-export-btn { width: 26px; height: 26px; padding: 0; color: var(--text-3); border-radius: 6px; }
.qa-export-btn:hover { color: var(--text-1); background: var(--soft-chip-bg); }
.qa-result :deep(.ant-table-content > table) { width: max-content !important; min-width: 100% !important; table-layout: auto !important; }
.qa-result-chart { height: 320px; border: var(--border); }
.qa-result-hint { padding: 12px; color: var(--g8); }
</style>
