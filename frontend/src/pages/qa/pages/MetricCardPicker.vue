<script lang="ts">
import { pinTitle } from '@/api/qaPages';

export type ExtendedVizChoice = '指标树' | '指标网络' | '指标容器图' | '时序图';
export type CardVizChoice =
  | '指标卡'
  | '折线图'
  | '柱状图'
  | '表格'
  | ExtendedVizChoice;

export interface ExtendedCardPinPayload {
  viz: CardVizChoice;
  title?: string;
  metricId?: string;
  metricVersion?: string;
  period?: 'none' | 'day' | 'week' | 'month';
  rootMetricCode?: string | null;
  containerCodes?: string[];
  filters?: Record<string, unknown>;
  timeseriesSpec?: {
    datasourceCode: string;
    pathOrTable: string;
    measurements: string[];
    mode: 'downsample' | 'raw_points';
    agg: string;
    window: '1h' | '24h' | '7d' | '30d';
  };
}

export interface PinVizCardPayload {
  title: string;
  viz: ExtendedVizChoice;
  query: Record<string, unknown>;
}

const EXTENDED_VIZ_SET = new Set<CardVizChoice>(['指标树', '指标网络', '指标容器图', '时序图']);
const VIZ_TO_SYSTEM_MODE: Record<Exclude<ExtendedVizChoice, '时序图'>, 'tree' | 'network' | 'container_map'> = {
  指标树: 'tree',
  指标网络: 'network',
  指标容器图: 'container_map',
};

export function isExtendedVizChoice(viz: CardVizChoice): viz is ExtendedVizChoice {
  return EXTENDED_VIZ_SET.has(viz);
}

export function buildVizCardRequest(payload: ExtendedCardPinPayload): PinVizCardPayload {
  if (!isExtendedVizChoice(payload.viz)) {
    throw new Error(`不支持的可视化卡片类型：${payload.viz}`);
  }
  if (payload.viz === '时序图') {
    const spec = payload.timeseriesSpec;
    const title = pinTitle(payload.title || spec?.pathOrTable || '时序图');
    const win = spec?.window ?? '24h';
    const interval =
      spec?.mode === 'downsample'
        ? win === '1h'
          ? '1m'
          : win === '7d'
            ? '1h'
            : win === '30d'
              ? '6h'
              : '10m'
        : undefined;
    return {
      title,
      viz: '时序图',
      query: {
        datasourceCode: spec?.datasourceCode ?? '',
        pathOrTable: spec?.pathOrTable ?? '',
        measurements: spec?.measurements ?? [],
        mode: spec?.mode ?? 'downsample',
        agg: spec?.agg ?? 'AVG',
        window: win,
        ...(interval ? { interval } : {}),
      },
    };
  }
  const title = pinTitle(payload.title || payload.viz);
  return {
    title,
    viz: payload.viz,
    query: {
      mode: VIZ_TO_SYSTEM_MODE[payload.viz],
      ...(payload.rootMetricCode ? { rootMetricCode: payload.rootMetricCode } : {}),
      ...(payload.containerCodes?.length ? { containerCodes: [...payload.containerCodes] } : {}),
      ...(payload.period && payload.period !== 'none' ? { period: payload.period } : {}),
      filters: payload.filters ? { ...payload.filters } : {},
    },
  };
}
</script>

<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue';
import { CloseOutlined } from '@ant-design/icons-vue';
import OverlayShell from '@/components/layout/OverlayShell.vue';
import { apiClient, currentApiContext, type PageResult } from '@/api/http';
import type { DefinitionOption } from '@/api/definitionForms';
import { listDatasources } from '@/api/datasources';
import { isMetricSystemsReal, listMetricContainers, type MetricContainerDto } from '@/api/metricSystems';
import { pinMetricCard, type PageAccess } from '@/api/qaPages';
import { useDebouncedRef } from '@/composables/useDebouncedRef';

const props = withDefaults(
  defineProps<{
    pageId?: string;
    initialViz?: CardVizChoice;
    draftMode?: boolean;
    inline?: boolean;
  }>(),
  {
    pageId: '',
    initialViz: '指标卡',
    draftMode: false,
    inline: false,
  },
);
const emit = defineEmits<{
  saved: [page: PageAccess];
  draft: [card: ExtendedCardPinPayload];
  close: [];
}>();

const staticApi = apiClient('static');
const qaApi = apiClient('qa');

const viz = shallowRef<CardVizChoice>(props.initialViz);
const customTitle = shallowRef('');
const input = ref('');
const keyword = useDebouncedRef(input);
const rows = ref<DefinitionOption[]>([]);
const selected = ref<DefinitionOption>();
const loading = ref(false);
const saving = ref(false);
const issue = ref('');
const period = ref<'none' | 'day' | 'week' | 'month'>('none');

// 指标体系容器选择（指标树 / 指标网络 / 指标容器图）
const containers = ref<MetricContainerDto[]>([]);
const containerCodes = ref<string[]>([]);
const extLoading = ref(false);

// 时序图参数（IoTDB）
const iotdbOptions = ref<{ value: string; label: string }[]>([]);
const tsDatasource = shallowRef('');
const tsPathOrTable = shallowRef('');
const tsMeasurements = ref<string[]>([]);
const tsMeasurementDraft = shallowRef('');
const tsMode = shallowRef<'downsample' | 'raw_points'>('downsample');
const tsAgg = shallowRef('AVG');
const tsWindow = shallowRef<'1h' | '24h' | '7d' | '30d'>('24h');

const VIZ_OPTIONS: { value: CardVizChoice; label: string }[] = [
  { value: '指标卡', label: '指标卡' },
  { value: '折线图', label: '折线图' },
  { value: '柱状图', label: '柱状图' },
  { value: '表格', label: '表格' },
  { value: '指标树', label: '指标树' },
  { value: '指标网络', label: '指标网络' },
  { value: '指标容器图', label: '指标容器图' },
  { value: '时序图', label: '时序图' },
];

const periods = [
  { value: 'none', label: '当前快照' },
  { value: 'day', label: '最近 90 天 · 按日' },
  { value: 'week', label: '最近 90 天 · 按周' },
  { value: 'month', label: '最近 90 天 · 按月' },
];

const tsAggOptions = [
  { value: 'AVG', label: '均值 (AVG)' },
  { value: 'LAST_VALUE', label: '最新值 (LAST)' },
  { value: 'MAX_VALUE', label: '最大值 (MAX)' },
  { value: 'MIN_VALUE', label: '最小值 (MIN)' },
];

const tsWindowOptions = [
  { value: '1h', label: '近 1 小时' },
  { value: '24h', label: '近 24 小时' },
  { value: '7d', label: '近 7 天' },
  { value: '30d', label: '近 30 天' },
];

const isMetricGraphViz = computed(() =>
  (['指标树', '指标网络', '指标容器图'] as CardVizChoice[]).includes(viz.value),
);
const isTimeseriesViz = computed(() => viz.value === '时序图');
const isStandardMetricViz = computed(() => !isMetricGraphViz.value && !isTimeseriesViz.value);

watch(
  () => props.initialViz,
  (next) => {
    if (next) viz.value = next;
  },
);

watch(viz, (next) => {
  if ((next === '折线图' || next === '柱状图') && period.value === 'none') {
    period.value = 'day';
  }
});

const access = computed(() => JSON.stringify([currentApiContext(), props.pageId]));
const options = computed(() => [
  ...new Map(
    [...rows.value, ...(selected.value ? [selected.value] : [])].map((row) => [
      row.id,
      { value: row.id, label: `${row.name} · ${row.version}` },
    ]),
  ).values(),
]);
const containerOptions = computed(() =>
  containers.value.map((c) => ({ value: c.code, label: `${c.name}（${c.code}）` })),
);

const retry = ref(0);
let extLoadSeq = 0;
watch(access, () => {
  extLoadSeq++;
  selected.value = undefined;
  input.value = '';
  containerCodes.value = [];
  containers.value = [];
  iotdbOptions.value = [];
  tsDatasource.value = '';
});

watch(
  [access, keyword, retry],
  async (_, __, onCleanup) => {
    const request = new AbortController();
    onCleanup(() => request.abort());
    rows.value = [];
    loading.value = true;
    issue.value = '';
    try {
      const result = await staticApi.get<PageResult<DefinitionOption>>('/metrics', {
        query: { kw: keyword.value.trim(), size: 50, page: 1 },
        signal: request.signal,
      });
      if (!request.signal.aborted) {
        rows.value = result.items.filter((item) => item.status === '已发布' && /^v[1-9]\d*$/.test(item.version ?? ''));
      }
    } catch (cause) {
      if (!request.signal.aborted) {
        rows.value = [];
        issue.value = cause instanceof Error ? cause.message : String(cause);
      }
    } finally {
      if (!request.signal.aborted) loading.value = false;
    }
  },
  { immediate: true },
);

watch(
  [access, isMetricGraphViz, isTimeseriesViz],
  async ([ctx, needContainers, needIotdb]) => {
    if (!needContainers && !needIotdb) return;
    const seq = ++extLoadSeq;
    extLoading.value = true;
    try {
      if (needContainers && isMetricSystemsReal() && !containers.value.length) {
        const res = await listMetricContainers().catch(() => ({ containers: [] as MetricContainerDto[] }));
        if (seq !== extLoadSeq || ctx !== access.value) return;
        containers.value = res.containers ?? [];
      }
      if (needIotdb && !iotdbOptions.value.length) {
        const list = await listDatasources().catch(() => []);
        if (seq !== extLoadSeq || ctx !== access.value) return;
        iotdbOptions.value = list
          .filter((d) => String(d.type ?? '').toLowerCase().includes('iotdb'))
          .map((d) => ({ value: d.id, label: `${d.name}（${d.id}）` }));
      }
    } finally {
      if (seq === extLoadSeq) extLoading.value = false;
    }
  },
  { immediate: true },
);

function choose(value: unknown) {
  if (typeof value !== 'string' || !value) {
    selected.value = undefined;
    return;
  }
  selected.value = rows.value.find((item) => item.id === value) ?? selected.value;
}

function commitMeasurementDraft(): string[] {
  const extra = tsMeasurementDraft.value
    .split(/[,，\s]+/)
    .map((s) => s.trim())
    .filter(Boolean);
  if (extra.length) {
    tsMeasurements.value = Array.from(new Set([...tsMeasurements.value, ...extra]));
    tsMeasurementDraft.value = '';
  }
  return [...tsMeasurements.value];
}

const canSave = computed(() => {
  if (isStandardMetricViz.value) return Boolean(selected.value?.version);
  if (isTimeseriesViz.value) {
    return Boolean(tsDatasource.value.trim() && tsPathOrTable.value.trim());
  }
  // 指标树 / 指标网络 / 指标容器图：容器或指标皆可为空（默认按当前本体全量渲染）
  return true;
});

function buildPayload(): ExtendedCardPinPayload {
  const metric = selected.value;
  if (isTimeseriesViz.value) {
    const measurements = commitMeasurementDraft();
    const fallbackTitle =
      customTitle.value.trim() ||
      (measurements.length ? `${measurements.slice(0, 2).join(' / ')} 时序监测` : `${tsPathOrTable.value.trim()} 时序图`);
    return {
      viz: '时序图',
      title: fallbackTitle.slice(0, 60),
      timeseriesSpec: {
        datasourceCode: tsDatasource.value.trim(),
        pathOrTable: tsPathOrTable.value.trim(),
        measurements,
        mode: tsMode.value,
        agg: tsAgg.value,
        window: tsWindow.value,
      },
    };
  }

  if (isMetricGraphViz.value) {
    const containerNames = containerCodes.value
      .map((code) => containers.value.find((c) => c.code === code)?.name ?? code)
      .slice(0, 2);
    const defaultTitle =
      customTitle.value.trim() ||
      (containerNames.length
        ? `${containerNames.join(' · ')} · ${viz.value}`
        : metric
          ? `${metric.name} · ${viz.value}`
          : viz.value);
    return {
      viz: viz.value,
      title: defaultTitle.slice(0, 60),
      ...(metric?.version
        ? { metricId: metric.id, metricVersion: metric.version, rootMetricCode: metric.id }
        : {}),
      ...(containerCodes.value.length ? { containerCodes: [...containerCodes.value] } : {}),
      period: period.value,
    };
  }

  return {
    viz: viz.value,
    ...(customTitle.value.trim() ? { title: customTitle.value.trim().slice(0, 60) } : {}),
    metricId: metric!.id,
    metricVersion: metric!.version!,
    period: period.value,
  };
}

async function save() {
  if (!canSave.value || saving.value) return;
  const payload = buildPayload();
  if (props.draftMode || !props.pageId) {
    emit('draft', payload);
    return;
  }
  const current = access.value;
  saving.value = true;
  issue.value = '';
  try {
    let page: PageAccess;
    if (isExtendedVizChoice(payload.viz)) {
      page = await qaApi.post<PageAccess>(
        `/pages/${encodeURIComponent(props.pageId)}/viz-cards`,
        buildVizCardRequest(payload),
      );
    } else {
      page = await pinMetricCard(props.pageId, {
        metricId: payload.metricId!,
        metricVersion: payload.metricVersion!,
        period: payload.period ?? 'none',
        viz: payload.viz,
        ...(payload.title ? { title: payload.title } : {}),
      });
    }
    if (current === access.value) emit('saved', page);
  } catch (cause) {
    if (current === access.value) issue.value = cause instanceof Error ? cause.message : String(cause);
  } finally {
    saving.value = false;
  }
}
function commitDraft(): ExtendedCardPinPayload | null {
  commitMeasurementDraft();
  if (!canSave.value) return null;
  return buildPayload();
}

watch(
  () => props.initialViz,
  (next) => {
    if (next && next !== viz.value) viz.value = next;
  },
);

defineExpose({ commitDraft });
</script>

<template>
  <div :class="{ 'mcp-inline-panel': inline }">
    <div v-if="inline" class="mcp-inline-head">
      <span class="mcp-inline-title">添加可视化卡片</span>
      <a-tag color="blue" class="mcp-inline-tag">{{ viz }}</a-tag>
      <a-button type="text" size="small" aria-label="收起卡片配置" :disabled="saving" @click="emit('close')">
        <CloseOutlined />
      </a-button>
    </div>
    <OverlayShell
      :inline="inline"
      kind="modal"
      :open="true"
      title="添加可视化卡片"
      width="min(560px, 94vw)"
      :ok-text="draftMode ? '加入卡片' : '添加'"
      cancel-text="取消"
      :confirm-loading="saving"
      :closable="!saving"
      :keyboard="!saving"
      :mask-closable="!saving"
      :ok-disabled="!canSave"
      :cancel-disabled="saving"
      @cancel="!saving && emit('close')"
      @ok="save"
    >
      <a-alert v-if="issue" :message="issue" type="warning" show-icon class="mcp-alert">
        <template #action><a-button size="small" :disabled="saving" @click="retry++">重试</a-button></template>
      </a-alert>
      <a-form layout="vertical" :disabled="saving">
        <a-form-item label="可视化形态" required>
          <a-select v-model:value="viz" :options="VIZ_OPTIONS" aria-label="选择可视化形态" />
        </a-form-item>

        <a-form-item v-if="!isStandardMetricViz" label="卡片标题">
          <a-input v-model:value="customTitle" :maxlength="60" placeholder="留空按所选指标或容器自动命名" />
        </a-form-item>

        <!-- 标准指标卡 / 折线图 / 柱状图 / 表格 -->
        <template v-if="isStandardMetricViz">
          <a-form-item label="已发布指标" required>
            <a-select
              :value="selected?.id"
              :options="options"
              show-search
              :filter-option="false"
              :loading="loading"
              placeholder="搜索已发布指标"
              @search="input = $event"
              @change="choose"
            />
          </a-form-item>
          <a-form-item label="查询方式">
            <a-select v-model:value="period" :options="periods" />
          </a-form-item>
        </template>

        <!-- 指标树 / 指标网络 / 指标容器图 -->
        <template v-else-if="isMetricGraphViz">
          <a-form-item label="关联指标容器（可选）">
            <a-select
              v-model:value="containerCodes"
              mode="multiple"
              allow-clear
              show-search
              option-filter-prop="label"
              :loading="extLoading"
              :options="containerOptions"
              placeholder="留空展示当前本体全部指标容器"
            />
          </a-form-item>
          <a-form-item v-if="viz !== '指标容器图'" label="根指标（可选）">
            <a-select
              :value="selected?.id"
              :options="options"
              allow-clear
              show-search
              :filter-option="false"
              :loading="loading"
              placeholder="留空自动识别全部根指标"
              @search="input = $event"
              @change="choose"
            />
          </a-form-item>
        </template>

        <!-- 时序图 (Apache IoTDB) -->
        <template v-else>
          <a-form-item label="IoTDB 数据源" required>
            <a-select
              v-if="iotdbOptions.length"
              v-model:value="tsDatasource"
              :options="iotdbOptions"
              :loading="extLoading"
              show-search
              option-filter-prop="label"
              placeholder="选择 Apache IoTDB 数据源"
            />
            <a-input v-else v-model:value="tsDatasource" placeholder="输入 IoTDB 数据源编码" />
          </a-form-item>
          <a-form-item label="设备路径 / 表名" required>
            <a-input v-model:value="tsPathOrTable" placeholder="如：root.plant.line1.dev01 或 telemetry_table" />
          </a-form-item>
          <a-form-item label="测点列表 (measurements)">
            <a-select
              v-model:value="tsMeasurements"
              mode="tags"
              :token-separators="[',', '，', ' ']"
              placeholder="输入测点名后回车（留空读取全部测点）"
              @search="tsMeasurementDraft = $event"
              @blur="commitMeasurementDraft"
            />
          </a-form-item>
          <div class="mcp-row">
            <a-form-item label="默认时间窗" class="mcp-col">
              <a-select v-model:value="tsWindow" :options="tsWindowOptions" />
            </a-form-item>
            <a-form-item label="聚合方式" class="mcp-col">
              <a-select v-model:value="tsAgg" :options="tsAggOptions" />
            </a-form-item>
          </div>
          <a-form-item label="查询粒度">
            <a-radio-group v-model:value="tsMode" button-style="solid" size="small">
              <a-radio-button value="downsample">降采样</a-radio-button>
              <a-radio-button value="raw_points">原始明细</a-radio-button>
            </a-radio-group>
          </a-form-item>
        </template>
      </a-form>
    </OverlayShell>
  </div>
</template>

<style scoped>
.mcp-inline-panel {
  margin-top: 10px;
  padding: 14px;
  border: 1px solid var(--brand-border-soft);
  border-radius: var(--radius-panel);
  background: var(--surface-subtle);
}
.mcp-inline-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--divider-subtle);
}
.mcp-inline-title {
  font-size: var(--font-body);
  font-weight: 600;
  color: var(--text-1);
}
.mcp-inline-tag {
  margin-inline-end: auto;
}
.mcp-alert { margin-bottom: 12px; }
.mcp-row { display: flex; gap: 12px; }
.mcp-col { flex: 1; min-width: 0; }
</style>
