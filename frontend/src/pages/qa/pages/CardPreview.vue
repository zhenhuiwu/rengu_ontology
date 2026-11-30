<script setup lang="ts">
/**
 * 页面卡片预览：指标卡 / 折线 / 柱状 / 表格 / 时序图 / 指标树 / 指标网络 / 指标容器图。
 * 无权限：后台返回 {denied:true} 时只显示锁标与提示，保留卡片结构，不泄数值。
 */
import { computed, getCurrentInstance, ref, shallowRef, watch } from 'vue';
import { LockOutlined } from '@ant-design/icons-vue';
import EChart from '@/components/EChart.vue';
import MetricGraphCanvas from '@/components/MetricGraphCanvas.vue';
import { currentApiContext } from '@/api/http';
import type { MetricDrillTarget } from '@/api/metricsQuery';
import type { MetricGraphMode, MetricNodeDto, MetricSystemEvalDto } from '@/api/metricSystems';
import type { PageCard } from '@/mock/qa-pages';
import { formatTableValue } from '@/utils/dateTime';
import MetricDrillDrawer from './MetricDrillDrawer.vue';
import { metricDrillTarget } from './metricDrillTarget';

export type ExtendedCardViz =
  | PageCard['viz']
  | '指标树'
  | '指标网络'
  | '指标容器图'
  | '时序图'
  | 'metric_tree'
  | 'metric_network'
  | 'metric_container_map'
  | 'timeseries';

export type ExtendedPageCard = Omit<PageCard, 'viz'> & {
  viz: ExtendedCardViz;
  denied?: boolean;
  unavailable?: string;
  truncated?: boolean;
  span?: 'full' | 'half' | 'default';
  metricSystem?: MetricSystemEvalDto;
  rootMetricCode?: string | null;
  containerCodes?: string[] | null;
  timeseries?: {
    timestamps: string[];
    series: { name: string; unit?: string; data: (number | null)[] }[];
  };
};

const props = defineProps<{
  card: ExtendedPageCard;
  index?: number;
  structureOnly?: boolean;
  readonly?: boolean;
}>();

const emit = defineEmits<{ 'metric-refresh': [] }>();
const cpInstance = getCurrentInstance();
const hasParentRefresh = computed(() => Boolean(cpInstance?.vnode.props?.onMetricRefresh));
const drill = shallowRef<{ target: MetricDrillTarget; title: string }>();
const chartValues = ref(false);

const graphMode = computed<MetricGraphMode | null>(() => {
  const v = props.card.viz;
  if (v === 'metric_tree' || v === '指标树') return 'tree';
  if (v === 'metric_network' || v === '指标网络') return 'network';
  if (v === 'metric_container_map' || v === '指标容器图') return 'container_map';
  return null;
});

const isTimeseries = computed(() => props.card.viz === 'timeseries' || props.card.viz === '时序图');
const isWideViz = computed(() => Boolean(graphMode.value || isTimeseries.value || props.card.span === 'full'));

const vizDisplayLabel = computed(() => {
  const map: Record<string, string> = {
    metric_tree: '指标树',
    metric_network: '指标网络',
    metric_container_map: '指标容器图',
    timeseries: '时序图',
  };
  return map[props.card.viz] ?? props.card.viz;
});

const enabled = computed(() => !props.structureOnly && !props.card.denied && !props.card.unavailable);
const canDrillSeries = computed(() => enabled.value && !!props.card.metricDrill?.some(Boolean));
const showChartValuesToggle = computed(() => canDrillSeries.value && ['折线图', '柱状图'].includes(props.card.viz));

const metricCells = computed(() => {
  const table = props.card.metricTable;
  if (!enabled.value || !table) return [];
  return table.items.map((row) =>
    table.columns.map((column) => ({
      key: column.key,
      label: column.title,
      text: formatTableValue(row[column.key], column.dataType) ?? '—',
      target: row[column.key] == null ? undefined : metricDrillTarget(table.metricDrill?.[column.key], row),
    })),
  );
});

function openDrill(target?: MetricDrillTarget | null, title = props.card.title) {
  if (enabled.value && target) drill.value = { target, title };
}

function chartPoint({ dataIndex, seriesIndex }: { dataIndex: number; seriesIndex: number }) {
  if (seriesIndex === 0 && props.card.series?.[dataIndex] != null) openDrill(props.card.metricDrill?.[dataIndex]);
}

function onGraphNodeClick(node: MetricNodeDto) {
  if (!enabled.value || node.denied || node.access === 'denied' || node.recommended) return;
  openDrill(
    {
      metricId: node.code,
      query: { snapshot: false, page: 1, size: 20, period: 'none' },
      row: { date: '' },
    },
    `${node.name} · 贡献对象`,
  );
}

watch([() => props.card.key, () => currentApiContext().ontologyId, enabled], () => {
  chartValues.value = false;
  drill.value = undefined;
});

const option = computed(() => {
  if (isTimeseries.value) {
    const ts = props.card.timeseries;
    const labels = props.structureOnly ? [] : ts?.timestamps ?? props.card.labels ?? [];
    const series = props.structureOnly
      ? []
      : ts?.series?.length
        ? ts.series.map((s) => ({
            name: s.unit ? `${s.name} (${s.unit})` : s.name,
            type: 'line',
            smooth: true,
            showSymbol: s.data.length <= 24,
            symbolSize: 5,
            areaStyle: ts.series.length === 1 ? { opacity: 0.12 } : undefined,
            data: s.data,
          }))
        : [
            {
              name: props.card.metric || props.card.title,
              type: 'line',
              smooth: true,
              showSymbol: (props.card.series?.length ?? 0) <= 24,
              symbolSize: 5,
              areaStyle: { opacity: 0.12 },
              data: props.card.series ?? [],
            },
          ];
    return {
      grid: { left: 44, right: 16, top: series.length > 1 ? 30 : 12, bottom: 26 },
      tooltip: { trigger: 'axis' },
      ...(series.length > 1 ? { legend: { top: 0, right: 8 } } : {}),
      xAxis: { type: 'category', boundaryGap: false, data: labels, axisTick: { show: false } },
      yAxis: { type: 'value', splitNumber: 4 },
      series,
    };
  }

  return {
    grid: { left: 36, right: 8, top: 8, bottom: 20 },
    tooltip: { trigger: 'axis' },
    xAxis: { type: 'category', data: props.structureOnly ? [] : props.card.labels ?? [], axisTick: { show: false } },
    yAxis: { type: 'value', splitNumber: 2 },
    series: [
      {
        type: props.card.viz === '柱状图' ? 'bar' : 'line',
        data: props.structureOnly ? [] : props.card.series ?? [],
        barMaxWidth: 16,
        symbol: canDrillSeries.value ? 'circle' : 'none',
        symbolSize: 6,
      },
    ],
  };
});
</script>

<template>
  <div class="cp" :class="{ 'cp-wide': isWideViz, 'cp-graph': !!graphMode, 'cp-ts': isTimeseries }">
    <div class="cp-head">
      <span v-if="index != null" class="num c-3 t-12">{{ index }}</span>
      <span
        class="fw-600 cp-ell"
        :title="`${card.title}${card.metric ? ` · ${card.metric}` : ''}${card.pending ? ` · ${card.pending}` : ''}`"
      >{{ card.title }}</span>
      <a-tag v-if="card.pending" class="cp-tag">口径待更新</a-tag>
      <span class="t-12 c-3 cp-viz">{{ vizDisplayLabel }}</span>
      <button
        v-if="showChartValuesToggle"
        type="button"
        class="ui-text-btn t-12 cp-switch"
        :aria-pressed="chartValues"
        @click="chartValues = !chartValues"
      >{{ chartValues ? '图表' : '数据' }}</button>
    </div>

    <div class="cp-body">
      <div v-if="card.denied" class="cp-deny t-12 c-3"><LockOutlined /> {{ card.unavailable || '当前身份无权查看结果' }}</div>
      <div v-else-if="structureOnly" class="cp-deny t-12 c-3">仅卡片结构 · 尚无计算结果</div>

      <template v-else-if="graphMode">
        <div class="cp-graph-wrap">
          <MetricGraphCanvas
            :mode="graphMode"
            :data="card.metricSystem"
            :auto-fetch="!card.metricSystem"
            :root-metric-code="card.rootMetricCode"
            :container-codes="card.containerCodes"
            compact
            height="100%"
            @node-click="onGraphNodeClick"
            v-on="hasParentRefresh ? { refresh: () => emit('metric-refresh') } : {}"
          />
        </div>
      </template>

      <template v-else-if="card.viz === '指标卡'">
        <div class="cp-ell" :title="card.sub">
          <button
            v-if="enabled && card.metricDrill?.[0] && card.value != null"
            type="button"
            class="ui-text-btn t-20 fw-600 num"
            :aria-label="`下钻 ${card.title} ${card.value}`"
            @click="openDrill(card.metricDrill?.[0])"
          >{{ card.value }}</button>
          <span v-else class="t-20 fw-600 num c-1">{{ card.value }}</span>
          <span class="t-12 c-3"> {{ card.unit }}</span> <span class="t-12 c-2 num">{{ card.sub }}</span>
        </div>
      </template>

      <div v-else-if="card.viz === '表格'" class="cp-tbl" role="region" :aria-label="`${card.title}表格预览`" tabindex="0">
        <template v-if="metricCells.length">
          <div v-for="(cells, idx) in metricCells" :key="idx" class="cp-cells t-12">
            <span v-for="cell in cells" :key="cell.key" class="cp-ell" :title="`${cell.label}：${cell.text}`">
              <span class="c-3">{{ cell.label }}：</span>
              <button
                v-if="cell.target"
                type="button"
                class="ui-text-btn num"
                :aria-label="`下钻 ${cell.label} ${cell.text}`"
                @click="openDrill(cell.target, cell.label)"
              >{{ cell.text }}</button>
              <span v-else>{{ cell.text }}</span>
            </span>
          </div>
        </template>
        <template v-else>
          <div v-for="(r, rowIndex) in card.rows" :key="rowIndex" class="cp-tr t-12">
            <span class="cp-ell c-2" :title="r[0]">{{ r[0] }}</span>
            <button
              v-if="enabled && card.metricDrill?.[rowIndex] && r[1]"
              type="button"
              class="ui-text-btn num cp-ell"
              :aria-label="`下钻 ${card.title} ${r[0]} ${r[1]}`"
              @click="openDrill(card.metricDrill?.[rowIndex])"
            >{{ r[1] }}</button>
            <span v-else class="num c-1 cp-ell" :title="r[1]">{{ r[1] }}</span>
          </div>
          <span v-if="!card.rows?.length" class="t-12 c-3">查询结果为空</span>
        </template>
        <span v-if="card.truncated" class="t-12 c-3">仅显示前 200 行中的预览</span>
      </div>

      <div v-else-if="chartValues" class="cp-tbl" role="region" :aria-label="`${card.title}图表数据`" tabindex="0">
        <div v-for="(value, idx) in card.series" :key="idx" class="cp-tr t-12">
          <span class="cp-ell c-2">{{ card.labels?.[idx] }}</span>
          <button
            v-if="card.metricDrill?.[idx] && value != null"
            type="button"
            class="ui-text-btn num"
            :aria-label="`下钻 ${card.title} ${card.labels?.[idx] || ''} ${value}`"
            @click="openDrill(card.metricDrill?.[idx])"
          >{{ value }}</button>
          <span v-else class="num">{{ value ?? '—' }}</span>
        </div>
      </div>

      <div v-else class="cp-chart" :class="{ 'cp-chart-ts': isTimeseries }">
        <EChart :option="option" @point-click="chartPoint" />
      </div>
    </div>

    <MetricDrillDrawer
      v-if="drill"
      :target="drill.target"
      :title="drill.title"
      :readonly="readonly"
      @close="drill = undefined"
      @refresh="emit('metric-refresh')"
    />
  </div>
</template>

<style scoped>
.cp {
  border: var(--border);
  border-radius: var(--radius);
  padding: 8px 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  height: 168px;
}
.cp-wide {
  grid-column: 1 / -1;
}
.cp-graph {
  height: 400px;
  padding: 10px 12px;
}
.cp-ts {
  height: 260px;
}
.cp-head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.cp-viz {
  margin-left: auto;
  flex: none;
}
.cp-tag {
  margin-inline-end: 0;
  flex: none;
}
.cp-body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  justify-content: center;
}
.cp-graph-wrap {
  flex: 1;
  min-height: 0;
  width: 100%;
  height: 100%;
}
.cp-chart {
  height: 88px;
}
.cp-chart-ts {
  flex: 1;
  min-height: 180px;
  height: 100%;
}
.cp-tbl {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-height: 0;
  overflow: auto;
}
.cp-tbl:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 2px;
}
.cp-tr {
  display: flex;
  justify-content: space-between;
  gap: 8px;
}
.cp-cells {
  display: flex;
  flex-wrap: wrap;
  gap: 0 10px;
}
.cp-switch {
  flex: none;
}
.cp-deny {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
}
.cp-ell {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}
</style>
