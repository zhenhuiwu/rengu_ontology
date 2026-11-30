<script setup lang="ts">
/** ECharts 双主题封装：随浅色 / 海军蓝实时切换调色板、坐标轴、网格线、图例与 Tooltip。 */
import { computed, onBeforeUnmount, onMounted, shallowRef, useTemplateRef } from 'vue';
import { use } from 'echarts/core';
import { SVGRenderer } from 'echarts/renderers';
import { BarChart, LineChart, PieChart } from 'echarts/charts';
import {
  DataZoomComponent,
  GridComponent,
  LegendComponent,
  MarkLineComponent,
  TooltipComponent,
} from 'echarts/components';
import VChart from 'vue-echarts';
import { buildChartTheme, chrome, type ChartThemeTokens } from '@/theme';

use([
  SVGRenderer,
  LineChart,
  BarChart,
  PieChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  MarkLineComponent,
  DataZoomComponent,
]);

const props = defineProps<{ option: Record<string, unknown> }>();
const emit = defineEmits<{ 'point-click': [point: { dataIndex: number; seriesIndex: number }] }>();

const root = useTemplateRef<HTMLDivElement>('root');
const chart = useTemplateRef<InstanceType<typeof VChart>>('chart');
const ready = shallowRef(false);
let observer: ResizeObserver | undefined;

onMounted(() => {
  observer = new ResizeObserver(([entry]) => {
    const { width, height } = entry.contentRect;
    if (width <= 0 || height <= 0) return;
    ready.value = true;
    chart.value?.resize({ width, height });
  });
  if (root.value) observer.observe(root.value);
});
onBeforeUnmount(() => observer?.disconnect());

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return !!v && typeof v === 'object' && !Array.isArray(v);
}

function mergeAxis(axis: unknown, tokens: ChartThemeTokens['axis']): unknown {
  if (!axis) return axis;
  const applyOne = (item: unknown) => {
    if (!isPlainObject(item)) return item;
    const axisLine = isPlainObject(item.axisLine) ? item.axisLine : {};
    const axisLineStyle = isPlainObject(axisLine.lineStyle) ? axisLine.lineStyle : {};
    const splitLine = isPlainObject(item.splitLine) ? item.splitLine : {};
    const splitLineStyle = isPlainObject(splitLine.lineStyle) ? splitLine.lineStyle : {};
    const axisLabel = isPlainObject(item.axisLabel) ? item.axisLabel : {};
    const nameTextStyle = isPlainObject(item.nameTextStyle) ? item.nameTextStyle : {};
    return {
      ...item,
      axisLine: {
        ...axisLine,
        lineStyle: { color: tokens.axisLineColor, ...axisLineStyle },
      },
      splitLine: {
        ...splitLine,
        lineStyle: { color: tokens.splitLineColor, type: 'dashed', ...splitLineStyle },
      },
      axisLabel: {
        color: tokens.axisLabelColor,
        fontSize: 12,
        ...axisLabel,
      },
      nameTextStyle: {
        color: tokens.axisLabelColor,
        fontSize: 12,
        ...nameTextStyle,
      },
    };
  };
  return Array.isArray(axis) ? axis.map(applyOne) : applyOne(axis);
}

function mergeTooltip(tooltip: unknown, themeTooltip: ChartThemeTokens['tooltip'], pointerColor: string): unknown {
  if (tooltip === false) return false;
  const base = isPlainObject(tooltip) ? tooltip : {};
  const textStyle = isPlainObject(base.textStyle) ? base.textStyle : {};
  const axisPointer = isPlainObject(base.axisPointer) ? base.axisPointer : undefined;
  const lineStyle = axisPointer && isPlainObject(axisPointer.lineStyle) ? axisPointer.lineStyle : undefined;
  return {
    ...themeTooltip,
    ...base,
    textStyle: { ...themeTooltip.textStyle, ...textStyle },
    ...(axisPointer
      ? {
          axisPointer: {
            ...axisPointer,
            lineStyle: { color: pointerColor, ...lineStyle },
          },
        }
      : {}),
  };
}

function mergeLegend(legend: unknown, themeLegend: ChartThemeTokens['legend']): unknown {
  if (!legend) return undefined;
  const applyOne = (item: unknown) => {
    if (!isPlainObject(item)) return item;
    const textStyle = isPlainObject(item.textStyle) ? item.textStyle : {};
    return {
      ...themeLegend,
      ...item,
      textStyle: { ...themeLegend.textStyle, ...textStyle },
    };
  };
  return Array.isArray(legend) ? legend.map(applyOne) : applyOne(legend);
}

const merged = computed(() => {
  const isDark = chrome.value === 'navy';
  const themeTokens = buildChartTheme(isDark);
  const opt = props.option ?? {};
  const baseTextStyle = isPlainObject(opt.textStyle) ? opt.textStyle : {};
  const next: Record<string, unknown> = {
    color: [...themeTokens.color],
    animationDuration: 280,
    ...opt,
    textStyle: { ...themeTokens.textStyle, ...baseTextStyle },
    tooltip: mergeTooltip(opt.tooltip, themeTokens.tooltip, themeTokens.axis.axisPointerColor),
  };
  if ('xAxis' in opt) next.xAxis = mergeAxis(opt.xAxis, themeTokens.axis);
  if ('yAxis' in opt) next.yAxis = mergeAxis(opt.yAxis, themeTokens.axis);
  if ('legend' in opt) next.legend = mergeLegend(opt.legend, themeTokens.legend);
  return next;
});

function pointClick(event: unknown) {
  if (!event || typeof event !== 'object') return;
  const { componentType, dataIndex, seriesIndex } = event as Record<string, unknown>;
  if (
    componentType === 'series' &&
    typeof dataIndex === 'number' &&
    typeof seriesIndex === 'number' &&
    Number.isSafeInteger(dataIndex) &&
    dataIndex >= 0 &&
    Number.isSafeInteger(seriesIndex) &&
    seriesIndex >= 0
  ) {
    emit('point-click', { dataIndex, seriesIndex });
  }
}
</script>

<template>
  <div ref="root" class="echart">
    <VChart v-if="ready" ref="chart" class="echart-canvas" :option="merged" @click="pointClick" />
  </div>
</template>

<style scoped>
.echart,
.echart-canvas {
  width: 100%;
  height: 100%;
}
</style>
