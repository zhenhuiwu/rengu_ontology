<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, shallowRef, useTemplateRef, watch, type Component } from 'vue';
import {
  ApiOutlined,
  BulbOutlined,
  CheckCircleFilled,
  CloseCircleFilled,
  DatabaseOutlined,
  DownOutlined,
  EditOutlined,
  ExclamationCircleFilled,
  FileTextOutlined,
  LoadingOutlined,
  NodeIndexOutlined,
  PushpinFilled,
  PushpinOutlined,
  RightOutlined,
  SafetyCertificateOutlined,
  SearchOutlined,
  SyncOutlined,
  UpOutlined,
} from '@ant-design/icons-vue';
import type { AgentTracePayload, AgentTraceStep, AgentTraceStepInput } from '@/api/assistantQueue';

export interface StepCorrectionPayload {
  stepId: string;
  stepTitle: string;
  originalSummary: string;
  turnId?: string;
  originalInputs?: string;
}

const props = withDefaults(defineProps<{
  running: boolean;
  liveReasoning?: string;
  liveSteps?: AgentTraceStep[];
  trace?: AgentTracePayload | null;
  turnId?: string;
  allowCorrect?: boolean;
  activeLabel?: string;
  startedAt?: string | null;
  pendingStart?: boolean;
  taskProgress?: boolean;
}>(), {
  liveReasoning: '',
  liveSteps: () => [],
  trace: null,
  turnId: undefined,
  allowCorrect: true,
  activeLabel: '',
});

const emit = defineEmits<{
  correct: [payload: StepCorrectionPayload];
}>();

const TRACE_PREF_KEY = 'ui-vue:trace-default-open';
function readTraceDefaultOpen(): boolean {
  try {
    const saved = typeof localStorage !== 'undefined' ? localStorage.getItem(TRACE_PREF_KEY) : null;
    return saved === null ? props.trace?.channel === 'qa' : saved === 'true';
  } catch {
    return props.trace?.channel === 'qa';
  }
}

const defaultOpen = shallowRef(readTraceDefaultOpen());
const expanded = shallowRef(defaultOpen.value);
const liveCollapsed = shallowRef(false);
const showCurrentOperation = shallowRef(false);
const drawerOpen = shallowRef(false);
const elapsedMs = shallowRef(0);
const nowMs = shallowRef(Date.now());
const streamPinned = shallowRef(true);
const streamBox = useTemplateRef<HTMLElement>('streamBox');
const rawExpanded = shallowRef<Record<string, boolean>>({});

function toggleDefaultOpen() {
  const next = !defaultOpen.value;
  defaultOpen.value = next;
  expanded.value = next;
  try {
    localStorage.setItem(TRACE_PREF_KEY, String(next));
  } catch {
    /* private mode */
  }
}

let runStartAt = 0;
let tickTimer: ReturnType<typeof setInterval> | undefined;

function stopTimer() {
  if (tickTimer !== undefined) {
    clearInterval(tickTimer);
    tickTimer = undefined;
  }
}

const traceStart = computed(() => props.taskProgress ? props.startedAt : props.liveSteps.find(s => s.traceStartedAt)?.traceStartedAt || props.startedAt);
watch([() => props.running, () => props.pendingStart, traceStart], ([running, pending, start], prior) => {
  stopTimer();
  if (!running) {
    if (prior?.[0]) expanded.value = defaultOpen.value;
    return;
  }
  if (!prior?.[0]) liveCollapsed.value = !!props.taskProgress;
  if (pending) { elapsedMs.value = 0; return; }
  const parsed = start ? Date.parse(start) : NaN;
  runStartAt = Number.isFinite(parsed) ? parsed : Date.now();
  const tick = () => {
    nowMs.value = Date.now();
    elapsedMs.value = Math.max(0, nowMs.value - runStartAt);
  };
  tick();
  tickTimer = setInterval(tick, 200);
}, { immediate: true });

onBeforeUnmount(stopTimer);

const steps = computed<AgentTraceStep[]>(() => {
  if (props.taskProgress && props.trace?.steps?.length) return props.trace.steps;
  if (props.running) {
    return props.liveSteps.length ? props.liveSteps : (props.trace?.steps ?? []);
  }
  return props.trace?.steps?.length ? props.trace.steps : props.liveSteps;
});
const hasBothViews = computed(() => props.taskProgress && !!props.trace?.steps?.length && !!props.liveSteps.length);
const operationVisible = computed(() => !hasBothViews.value || showCurrentOperation.value);
const visibleSteps = computed(() => hasBothViews.value && showCurrentOperation.value ? props.liveSteps : steps.value);

const hasReasoning = computed(() => Boolean(props.liveReasoning?.trim()));

const hasContent = computed(() => {
  if (props.running) return true;
  return steps.value.length > 0 || hasReasoning.value || Boolean(props.trace?.summary);
});

const currentActiveStep = computed(() => {
  const list = steps.value;
  for (let i = list.length - 1; i >= 0; i--) {
    if (list[i].status === 'running') return list[i];
  }
  return list[list.length - 1] ?? null;
});

const runningTitle = computed(() => {
  if (currentActiveStep.value?.title) return currentActiveStep.value.title;
  if (props.activeLabel?.trim()) return props.activeLabel.trim();
  if (hasReasoning.value) return '正在深度思考';
  return props.pendingStart ? '等待处理' : '正在处理';
});

const totalDurationMs = computed(() => {
  if (props.running) return elapsedMs.value;
  if (typeof props.trace?.totalDurationMs === 'number' && props.trace.totalDurationMs >= 0) {
    return props.trace.totalDurationMs;
  }
  return null;
});

const modelDurationMs = computed(() => {
  if (!props.running && props.trace?.modelDurationMs != null) return props.trace.modelDurationMs;
  let sum = 0, measured = false;
  for (const step of steps.value) {
    if (step.modelDurationMs != null) {
      sum += step.modelDurationMs;
    } else if (!props.running && props.trace?.channel === 'qa' && !step.traceStartedAt
            && step.kind === 'thinking' && /^step-\d+$/.test(step.id) && step.durationMs != null) {
      // Older QA traces measured the whole model step, including local response processing.
      sum += step.durationMs;
    } else if (props.running && step.modelCall && step.status === 'running' && step.startedAt) {
      const start = Date.parse(step.startedAt);
      if (!Number.isFinite(start)) continue;
      sum += Math.max(0, nowMs.value - start);
    } else { continue; }
    measured = true;
  }
  return measured ? sum : null;
});
const legacyModelTime = computed(() => !props.running && props.trace?.modelDurationMs == null
  && modelDurationMs.value != null && !steps.value.some(s => s.modelDurationMs != null));
const modelTimeHint = computed(() => legacyModelTime.value
  ? '历史记录中已保存的模型步骤耗时，含该步骤内的响应处理。'
  : '本轮语言模型调用的累计耗时，包含等待响应和生成输出。');
const modelTimeLabel = computed(() => legacyModelTime.value ? '模型步骤用时' : '模型用时');

const toolCallCount = computed(() =>
  steps.value.filter(s => ['tool_call', 'source_read', 'search'].includes(s.kind)).length,
);

const repairedCount = computed(() =>
  steps.value.filter(s => s.kind === 'reflection' || s.status === 'repaired').length,
);

function formatDuration(ms?: number): string {
  if (ms == null || !Number.isFinite(ms) || ms < 0) return '';
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(1)}s`;
}

function formatSeconds(ms: number): string {
  if (ms < 100) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(1)}s`;
}

const capsuleLabel = computed(() => {
  const count = props.trace?.stepCount ?? steps.value.length;
  const dur = totalDurationMs.value;
  if (count > 0) {
    const parts = [count > steps.value.length ? `${count} 个处理步骤（显示最近 ${steps.value.length} 步）` : `${count} 个处理步骤`];
    if (dur != null) parts.push(`处理用时 ${formatSeconds(dur)}`);
    if (modelDurationMs.value != null) parts.push(`${modelTimeLabel.value} ${formatSeconds(modelDurationMs.value)}`);
    if (repairedCount.value > 0) parts.push(`自愈 ${repairedCount.value} 次`);
    return parts.join(' · ');
  }
  if (props.trace?.summary) return props.trace.summary;
  return '已完成处理';
});

const KIND_ICONS: Record<string, Component> = {
  thinking: BulbOutlined,
  grounding: SearchOutlined,
  search: SearchOutlined,
  tool_call: ApiOutlined,
  source_read: DatabaseOutlined,
  plan_draft: FileTextOutlined,
  reflection: SyncOutlined,
  verification: SafetyCertificateOutlined,
};

const KIND_LABELS: Record<string, string> = {
  thinking: '推理',
  grounding: '语义召回',
  search: '检索',
  tool_call: '能力调用',
  source_read: '来源读取',
  plan_draft: '方案起草',
  reflection: '反思自愈',
  verification: '核验',
  progress: '处理进度',
};

function kindIcon(kind: string): Component {
  return KIND_ICONS[kind] ?? NodeIndexOutlined;
}

function kindLabel(kind: string): string {
  return KIND_LABELS[kind] ?? kind;
}

function statusTone(status: string): 'running' | 'ok' | 'warning' | 'error' {
  if (status === 'running') return 'running';
  if (status === 'error' || status === 'failed') return 'error';
  if (status === 'warning' || status === 'repaired') return 'warning';
  return 'ok';
}

interface EvidenceTierBadge {
  label: string;
  tone: 'external' | 'kg' | 'degraded' | 'verified' | 'neutral';
}

function evidenceTierBadge(step: AgentTraceStep): EvidenceTierBadge | null {
  const s = step as AgentTraceStep & {
    evidenceTier?: string;
    metadata?: { evidenceTier?: string };
    observation?: AgentTraceStep['observation'] & { evidenceTier?: string };
  };
  const raw = (s.evidenceTier || s.observation?.evidenceTier || s.metadata?.evidenceTier || '').trim();
  if (!raw) return null;
  const k = raw.toLowerCase();
  if (raw === '外部降级' || k.includes('degrad') || k.includes('fallback')) {
    return { label: '外部降级', tone: 'degraded' };
  }
  if (raw === '知识图谱' || k.includes('knowledge_graph') || k === 'external_kg' || k === 'kg' || k === 'ontology_semantic') {
    return { label: '知识图谱', tone: 'kg' };
  }
  if (
    raw === '实时外部' ||
    k === 'external_live' ||
    k === 'realtime_external' ||
    k === 'timeseries_iotdb' ||
    k.startsWith('external_') ||
    k.startsWith('dynamic_pointer_')
  ) {
    return { label: '实时外部', tone: 'external' };
  }
  if (raw === '本体实证' || k === 'ontology_verified' || k === 'local_verified' || k === 'function_computed' || k === 'model_inference') {
    return { label: '本体实证', tone: 'verified' };
  }
  return { label: raw, tone: 'neutral' };
}

function stepInputs(step: AgentTraceStep): AgentTraceStepInput[] {
  if (step.tool?.inputs?.length) return step.tool.inputs;
  if (Array.isArray(step.inputs)) return step.inputs;
  if (step.inputs && typeof step.inputs === 'object') {
    return Object.entries(step.inputs)
      .filter(([, val]) => val !== undefined && val !== null && val !== '')
      .slice(0, 8)
      .map(([k, v]) => ({
        label: k,
        value: typeof v === 'object' ? JSON.stringify(v) : String(v),
      }));
  }
  return [];
}

function isStepCorrectable(step: AgentTraceStep): boolean {
  if (!props.allowCorrect || props.running) return false;
  if (step.correctable === false) return false;
  return step.status !== 'running';
}

function emitCorrect(step: AgentTraceStep, closeDrawer = false) {
  const inputs = stepInputs(step);
  const originalInputs = inputs.length ? inputs.map(i => `${i.label}=${i.value}`).join('；') : undefined;
  emit('correct', {
    stepId: step.id,
    stepTitle: step.title,
    originalSummary: step.summary || step.detail || step.title,
    turnId: props.turnId,
    ...(originalInputs ? { originalInputs } : {}),
  });
  if (closeDrawer) drawerOpen.value = false;
}

function toggleRaw(stepId: string) {
  rawExpanded.value = { ...rawExpanded.value, [stepId]: !rawExpanded.value[stepId] };
}

function formatJson(value: unknown): string {
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function sampleColumns(rows?: Record<string, unknown>[]): string[] {
  if (!rows?.length) return [];
  const keys: string[] = [];
  for (const row of rows) {
    for (const k of Object.keys(row)) {
      if (!keys.includes(k) && keys.length < 6) keys.push(k);
    }
  }
  return keys;
}

function onStreamScroll() {
  const el = streamBox.value;
  if (!el) return;
  streamPinned.value = el.scrollHeight - el.scrollTop - el.clientHeight <= 24;
}

watch(
  () => props.liveReasoning,
  async () => {
    if (!props.running || !streamPinned.value) return;
    await nextTick();
    const el = streamBox.value;
    if (el) el.scrollTop = el.scrollHeight;
  },
);
</script>

<template>
  <div v-if="hasContent" class="atp-root" :class="{ 'atp-running': running }">
    <!-- Running State: Live Transparent Reasoning & Steps -->
    <div v-if="running" class="atp-live-card" role="status" aria-live="polite">
      <div class="atp-live-head">
        <button
          type="button"
          class="atp-live-trigger"
          :aria-expanded="!liveCollapsed"
          @click="liveCollapsed = !liveCollapsed"
        >
          <span class="atp-pulse-dot" aria-hidden="true" />
          <span class="atp-live-title">{{ runningTitle }}</span>
          <span v-if="steps.length" class="atp-meta-pill num">{{ steps.length }} 步</span>
          <span v-if="!pendingStart" class="atp-meta-time num">{{ taskProgress ? '任务历时' : '处理用时' }} {{ formatSeconds(elapsedMs) }}</span>
          <span v-if="modelDurationMs != null" class="atp-meta-time num" :title="modelTimeHint">{{ modelTimeLabel }} {{ formatSeconds(modelDurationMs) }}</span>
          <UpOutlined v-if="!liveCollapsed" class="atp-chevron" />
          <DownOutlined v-else class="atp-chevron" />
        </button>
      </div>

      <div v-if="!liveCollapsed" class="atp-live-body">
        <a-radio-group v-if="hasBothViews" v-model:value="showCurrentOperation" size="small" aria-label="任务进度视图">
          <a-radio-button :value="false">任务步骤</a-radio-button>
          <a-radio-button :value="true">当前操作</a-radio-button>
        </a-radio-group>
        <div
          v-if="hasReasoning && operationVisible"
          ref="streamBox"
          class="atp-reasoning-stream"
          @scroll.passive="onStreamScroll"
        >
          <pre class="atp-reasoning-pre">{{ liveReasoning }}</pre>
        </div>

        <ol v-if="visibleSteps.length" class="atp-step-list">
          <li v-for="step in visibleSteps" :key="step.id" class="atp-step-row" :class="`tone-${statusTone(step.status)}`">
            <span class="atp-step-status" aria-hidden="true">
              <LoadingOutlined v-if="statusTone(step.status) === 'running'" spin />
              <CheckCircleFilled v-else-if="statusTone(step.status) === 'ok'" />
              <ExclamationCircleFilled v-else-if="statusTone(step.status) === 'warning'" />
              <CloseCircleFilled v-else />
            </span>
            <component :is="kindIcon(step.kind)" class="atp-kind-icon" aria-hidden="true" />
            <div class="atp-step-main">
              <div class="atp-step-line">
                <span class="atp-step-title">{{ step.title }}</span>
                <span
                  v-if="evidenceTierBadge(step)"
                  class="atp-tier-badge"
                  :class="`tier-${evidenceTierBadge(step)!.tone}`"
                >{{ evidenceTierBadge(step)!.label }}</span>
                <span v-if="step.observation?.rowCount != null" class="atp-chip num">{{ step.observation.rowCount }} 条</span>
                <span v-if="step.durationMs != null && (step.status !== 'running' || step.durationMs > 0)" class="atp-step-dur num">{{ formatDuration(step.durationMs) }}</span>
              </div>
              <div v-if="stepInputs(step).length" class="atp-input-chips">
                <span v-for="(inp, idx) in stepInputs(step).slice(0, 3)" :key="idx" class="atp-chip">
                  {{ inp.label }}={{ inp.value }}
                </span>
              </div>
              <p v-if="step.summary" class="atp-step-summary">{{ step.summary }}</p>
            </div>
          </li>
        </ol>
      </div>
    </div>

    <!-- Completed State: Sleek 1-Line Auto-Collapsed Capsule -->
    <div v-else class="atp-done-wrap">
      <div class="atp-capsule-bar">
        <button
          type="button"
          class="atp-capsule-toggle"
          :aria-expanded="expanded"
          @click="expanded = !expanded"
        >
          <CheckCircleFilled class="atp-done-icon" aria-hidden="true" />
          <span class="atp-capsule-text num" :title="modelDurationMs != null ? modelTimeHint : undefined">{{ capsuleLabel }}</span>
          <UpOutlined v-if="expanded" class="atp-chevron" />
          <DownOutlined v-else class="atp-chevron" />
        </button>
        <a-tooltip :title="defaultOpen ? '已固定默认展开（点击取消）' : '默认展开思考过程'">
          <button
            type="button"
            class="atp-pin-btn"
            :class="{ pinned: defaultOpen }"
            :aria-pressed="defaultOpen"
            :aria-label="defaultOpen ? '取消默认展开过程' : '固定默认展开过程'"
            @click.stop="toggleDefaultOpen"
          >
            <PushpinFilled v-if="defaultOpen" aria-hidden="true" />
            <PushpinOutlined v-else aria-hidden="true" />
          </button>
        </a-tooltip>
        <button
          type="button"
          class="atp-drawer-btn"
          @click.stop="drawerOpen = true"
        >
          <span>查看完整过程</span>
          <RightOutlined class="atp-drawer-arrow" aria-hidden="true" />
        </button>
      </div>

      <!-- Expanded Inline Timeline -->
      <ol v-if="expanded && steps.length" class="atp-timeline">
        <li v-for="step in steps" :key="step.id" class="atp-tl-item" :class="`tone-${statusTone(step.status)}`">
          <div class="atp-tl-head">
            <span class="atp-step-status" aria-hidden="true">
              <CheckCircleFilled v-if="statusTone(step.status) === 'ok'" />
              <ExclamationCircleFilled v-else-if="statusTone(step.status) === 'warning'" />
              <CloseCircleFilled v-else-if="statusTone(step.status) === 'error'" />
              <LoadingOutlined v-else spin />
            </span>
            <component :is="kindIcon(step.kind)" class="atp-kind-icon" aria-hidden="true" />
            <span class="atp-step-title">{{ step.title }}</span>
            <span
              v-if="evidenceTierBadge(step)"
              class="atp-tier-badge"
              :class="`tier-${evidenceTierBadge(step)!.tone}`"
            >{{ evidenceTierBadge(step)!.label }}</span>
            <span v-if="step.observation?.rowCount != null" class="atp-chip num">{{ step.observation.rowCount }} 条</span>
            <span v-if="step.durationMs != null" class="atp-step-dur num">{{ formatDuration(step.durationMs) }}</span>
            <button
              v-if="isStepCorrectable(step)"
              type="button"
              class="atp-correct-btn"
              @click="emitCorrect(step)"
            >
              <EditOutlined aria-hidden="true" />
              <span>纠正这一步</span>
            </button>
          </div>
          <div v-if="stepInputs(step).length" class="atp-input-chips atp-tl-indent">
            <span v-for="(inp, idx) in stepInputs(step).slice(0, 4)" :key="idx" class="atp-chip">
              {{ inp.label }}={{ inp.value }}
            </span>
          </div>
          <p v-if="step.summary" class="atp-step-summary atp-tl-indent">{{ step.summary }}</p>
          <p v-if="step.observation?.error" class="atp-step-error atp-tl-indent">{{ step.observation.error }}</p>
          <p v-else-if="step.observation?.warnings?.length" class="atp-step-warn atp-tl-indent">
            {{ step.observation.warnings.join('；') }}
          </p>
          <pre v-if="step.reasoning && trace?.channel !== 'qa'" class="atp-inline-reasoning atp-tl-indent">{{ step.reasoning }}</pre>
        </li>
      </ol>
      <div v-else-if="expanded && hasReasoning" class="atp-timeline">
        <pre class="atp-inline-reasoning">{{ liveReasoning }}</pre>
      </div>
    </div>

    <!-- Full Detail Drawer -->
    <a-drawer
      v-model:open="drawerOpen"
      title="思考与排查过程"
      width="min(620px, 94vw)"
      destroy-on-close
    >
      <div class="atp-drawer-summary">
        <div class="atp-stat">
          <span class="atp-stat-label">执行步骤</span>
          <strong class="atp-stat-val num">{{ trace?.stepCount ?? steps.length }}</strong>
        </div>
        <div class="atp-stat">
          <span class="atp-stat-label">查证调用</span>
          <strong class="atp-stat-val num">{{ toolCallCount }}</strong>
        </div>
        <div class="atp-stat">
          <span class="atp-stat-label">反思自愈</span>
          <strong class="atp-stat-val num">{{ repairedCount }}</strong>
        </div>
        <div class="atp-stat">
          <span class="atp-stat-label">总耗时</span>
          <strong class="atp-stat-val num">{{ totalDurationMs != null ? formatSeconds(totalDurationMs) : '—' }}</strong>
        </div>
        <div v-if="modelDurationMs != null" class="atp-stat" :title="modelTimeHint">
          <span class="atp-stat-label">{{ modelTimeLabel }}</span>
          <strong class="atp-stat-val num">{{ formatSeconds(modelDurationMs) }}</strong>
        </div>
      </div>

      <div v-if="steps.length" class="atp-drawer-steps">
        <article
          v-for="(step, idx) in steps"
          :key="step.id"
          class="atp-drawer-card"
          :class="`tone-${statusTone(step.status)}`"
        >
          <header class="atp-dc-head">
            <span class="atp-dc-index num">{{ step.index ?? idx + 1 }}</span>
            <component :is="kindIcon(step.kind)" class="atp-kind-icon" aria-hidden="true" />
            <span class="atp-dc-kind">{{ kindLabel(step.kind) }}</span>
            <strong class="atp-dc-title">{{ step.title }}</strong>
            <span
              v-if="evidenceTierBadge(step)"
              class="atp-tier-badge"
              :class="`tier-${evidenceTierBadge(step)!.tone}`"
            >{{ evidenceTierBadge(step)!.label }}</span>
            <span v-if="step.durationMs != null" class="atp-step-dur num">{{ formatDuration(step.durationMs) }}</span>
            <button
              v-if="isStepCorrectable(step)"
              type="button"
              class="atp-correct-btn"
              @click="emitCorrect(step, true)"
            >
              <EditOutlined aria-hidden="true" />
              <span>纠正这一步</span>
            </button>
          </header>

          <p v-if="step.summary" class="atp-dc-summary">{{ step.summary }}</p>

          <div v-if="stepInputs(step).length" class="atp-dc-block">
            <div class="atp-dc-label">输入条件</div>
            <dl class="atp-kv-grid">
              <template v-for="(inp, i) in stepInputs(step)" :key="i">
                <dt>{{ inp.label }}</dt>
                <dd>{{ inp.value }}</dd>
              </template>
            </dl>
          </div>

          <div v-if="step.reasoning" class="atp-dc-block">
            <div class="atp-dc-label">推理过程</div>
            <pre class="atp-dc-pre">{{ step.reasoning }}</pre>
          </div>

          <div v-if="step.observation" class="atp-dc-block">
            <div class="atp-dc-label">
              <span>观测结果</span>
              <span v-if="step.observation.rowCount != null" class="atp-chip num">命中 {{ step.observation.rowCount }} 条</span>
            </div>
            <div v-if="step.observation.matchedItems?.length" class="atp-input-chips">
              <span v-for="(m, i) in step.observation.matchedItems" :key="i" class="atp-chip">{{ m }}</span>
            </div>
            <p v-if="step.observation.error" class="atp-step-error">{{ step.observation.error }}</p>
            <p v-if="step.observation.warnings?.length" class="atp-step-warn">{{ step.observation.warnings.join('；') }}</p>
            <div v-if="step.observation.samplePreview?.length" class="atp-sample-wrap">
              <table class="atp-sample-table">
                <thead>
                  <tr>
                    <th v-for="col in sampleColumns(step.observation.samplePreview)" :key="col">{{ col }}</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(row, rIdx) in step.observation.samplePreview.slice(0, 3)" :key="rIdx">
                    <td v-for="col in sampleColumns(step.observation.samplePreview)" :key="col">
                      {{ row[col] == null ? '—' : typeof row[col] === 'object' ? JSON.stringify(row[col]) : String(row[col]) }}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <div v-if="step.detail || step.tool?.rawArguments" class="atp-dc-block">
            <button type="button" class="atp-raw-toggle" @click="toggleRaw(step.id)">
              <span>{{ rawExpanded[step.id] ? '收起原始参数' : '原始参数与明细' }}</span>
              <UpOutlined v-if="rawExpanded[step.id]" />
              <DownOutlined v-else />
            </button>
            <pre v-if="rawExpanded[step.id]" class="atp-dc-pre">{{ formatJson(step.tool?.rawArguments ?? step.detail) }}</pre>
          </div>
        </article>
      </div>
      <div v-else-if="hasReasoning" class="atp-dc-block">
        <div class="atp-dc-label">推理原文</div>
        <pre class="atp-dc-pre">{{ liveReasoning }}</pre>
      </div>
      <a-empty v-else description="暂无详细轨迹记录" />
    </a-drawer>
  </div>
</template>

<style scoped>
.atp-root {
  margin-bottom: 10px;
  min-width: 0;
  max-width: 100%;
}

/* Running live card */
.atp-live-card {
  border: 1px solid var(--brand-border-soft, var(--line-subtle));
  border-left: 2px solid var(--brand);
  border-radius: 10px;
  background: var(--surface-subtle, var(--g2));
  overflow: hidden;
}

.atp-live-head {
  display: flex;
  align-items: center;
  min-height: 34px;
}

.atp-live-trigger {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-width: 0;
  padding: 6px 12px;
  border: 0;
  background: transparent;
  color: var(--text-1);
  font: inherit;
  font-size: var(--font-caption, 12px);
  font-weight: 500;
  cursor: pointer;
  text-align: left;
}

.atp-live-trigger:hover {
  background: var(--soft-chip-bg);
}

.atp-pulse-dot {
  width: 8px;
  height: 8px;
  flex: none;
  border-radius: 50%;
  background: var(--brand);
  box-shadow: 0 0 0 0 var(--brand-border-soft);
  animation: atp-pulse 1.6s ease-out infinite;
}

@keyframes atp-pulse {
  0% { transform: scale(0.92); opacity: 1; box-shadow: 0 0 0 0 var(--brand-border-soft); }
  70% { transform: scale(1); opacity: 0.78; box-shadow: 0 0 0 6px transparent; }
  100% { transform: scale(0.92); opacity: 1; box-shadow: 0 0 0 0 transparent; }
}

.atp-live-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-1);
}

.atp-meta-pill {
  flex: none;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--brand-chip-bg);
  color: var(--brand-chip-text, var(--brand));
  font-size: var(--font-caption, 12px);
  line-height: 18px;
}

.atp-meta-time {
  flex: none;
  color: var(--text-3);
  font-size: var(--font-caption, 12px);
}

.atp-chevron {
  flex: none;
  font-size: 12px;
  color: var(--text-3);
}

.atp-live-body {
  padding: 4px 12px 10px;
  border-top: 1px solid var(--divider-subtle, var(--line-subtle));
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.atp-reasoning-stream {
  max-height: 132px;
  overflow-y: auto;
  padding: 8px 10px;
  border-radius: 7px;
  background: var(--surface-panel, var(--g1));
  border: 1px solid var(--divider-subtle, var(--line-subtle));
}

.atp-reasoning-pre {
  margin: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-family: var(--font-mono);
  font-size: var(--font-caption, 12px);
  line-height: 1.65;
  color: var(--text-2);
}

/* Completed 1-line capsule */
.atp-done-wrap {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.atp-capsule-bar {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  max-width: 100%;
  min-height: 30px;
  padding: 3px 6px 3px 10px;
  border-radius: 8px;
  border: 1px solid var(--divider-subtle, var(--line-subtle));
  background: var(--surface-subtle, var(--g2));
  align-self: flex-start;
}

.atp-capsule-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  padding: 2px 4px 2px 0;
  border: 0;
  background: transparent;
  color: var(--text-2);
  font: inherit;
  font-size: var(--font-caption, 12px);
  line-height: 18px;
  cursor: pointer;
}

.atp-capsule-toggle:hover {
  color: var(--text-1);
}

.atp-done-icon {
  flex: none;
  font-size: 12px;
  color: var(--success);
}

.atp-capsule-text {
  text-align: left;
  white-space: normal;
}

.atp-drawer-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 8px;
  border: 0;
  border-left: 1px solid var(--divider-subtle, var(--line-subtle));
  border-radius: 0 6px 6px 0;
  background: transparent;
  color: var(--brand-chip-text, var(--brand));
  font: inherit;
  font-size: var(--font-caption, 12px);
  line-height: 18px;
  cursor: pointer;
  white-space: nowrap;
}

.atp-drawer-btn:hover {
  color: var(--brand-text-hover, var(--brand));
  text-decoration: underline;
}

.atp-pin-btn {
  display: inline-grid;
  place-items: center;
  width: 22px;
  height: 22px;
  padding: 0;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--text-3);
  font-size: 12px;
  cursor: pointer;
}

.atp-pin-btn:hover {
  background: var(--soft-chip-bg);
  color: var(--text-1);
}

.atp-pin-btn.pinned {
  background: var(--brand-chip-bg);
  color: var(--brand-chip-text, var(--brand));
}

.atp-tier-badge {
  flex: none;
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 7px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 500;
  line-height: 1;
  background: var(--soft-chip-bg);
  color: var(--text-2);
}

.atp-tier-badge.tier-external {
  background: var(--brand-chip-bg);
  color: var(--brand-chip-text, var(--brand));
}

.atp-tier-badge.tier-kg {
  background: var(--info-bg, var(--brand-bg));
  color: var(--info, var(--brand-text));
}

.atp-tier-badge.tier-degraded {
  background: var(--warning-chip-bg, var(--warning-bg));
  color: var(--warning);
}

.atp-tier-badge.tier-verified {
  background: var(--success-bg);
  color: var(--success);
}

.atp-drawer-arrow {
  font-size: 12px;
}

/* Shared step list & timeline */
.atp-step-list,
.atp-timeline {
  list-style: none;
  margin: 0;
  padding: 6px 0 6px 12px;
  border-left: 2px solid var(--line-subtle, var(--g5));
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.atp-timeline {
  margin-left: 6px;
  padding: 8px 12px;
  border-radius: 0 8px 8px 0;
  background: var(--surface-subtle, var(--g2));
}

.atp-step-row {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  min-width: 0;
  font-size: var(--font-caption, 12px);
  line-height: 1.55;
}

.atp-step-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.atp-step-line,
.atp-tl-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
}

.atp-tl-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: var(--font-caption, 12px);
  line-height: 1.55;
}

.atp-tl-indent {
  padding-left: 20px;
}

.atp-step-status {
  flex: none;
  display: inline-flex;
  align-items: center;
  font-size: 12px;
  margin-top: 2px;
}

.atp-tl-head .atp-step-status {
  margin-top: 0;
}

.tone-running .atp-step-status { color: var(--brand-chip-text, var(--brand)); }
.tone-ok .atp-step-status { color: var(--success); }
.tone-warning .atp-step-status { color: var(--warning); }
.tone-error .atp-step-status { color: var(--error); }

.atp-kind-icon {
  flex: none;
  font-size: 12px;
  color: var(--text-3);
  margin-top: 2px;
}

.atp-tl-head .atp-kind-icon,
.atp-dc-head .atp-kind-icon {
  margin-top: 0;
}

.atp-step-title {
  color: var(--text-1);
  font-weight: 500;
  overflow-wrap: anywhere;
}

.atp-step-dur {
  color: var(--text-3);
  font-size: var(--font-caption, 12px);
  margin-left: auto;
}

.atp-step-summary {
  margin: 0;
  color: var(--text-2);
  overflow-wrap: anywhere;
}

.atp-step-warn {
  margin: 0;
  color: var(--warning);
  overflow-wrap: anywhere;
}

.atp-step-error {
  margin: 0;
  color: var(--error);
  overflow-wrap: anywhere;
}

.atp-input-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.atp-chip {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  padding: 0 6px;
  border-radius: 5px;
  background: var(--soft-chip-bg);
  border: 1px solid var(--divider-subtle, var(--line-subtle));
  color: var(--text-2);
  font-size: var(--font-caption, 12px);
  line-height: 18px;
  overflow-wrap: anywhere;
}

.atp-inline-reasoning {
  margin: 2px 0 0;
  padding: 6px 8px;
  border-radius: 6px;
  background: var(--surface-panel, var(--g1));
  border: 1px solid var(--divider-subtle, var(--line-subtle));
  color: var(--text-3);
  font-family: var(--font-mono);
  font-size: var(--font-caption, 12px);
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 120px;
  overflow-y: auto;
}

.atp-correct-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 8px;
  border-radius: 999px;
  border: 1px solid var(--brand-border-soft, var(--line-subtle));
  background: var(--brand-chip-bg);
  color: var(--brand-chip-text, var(--brand));
  font: inherit;
  font-size: var(--font-caption, 12px);
  line-height: 18px;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.14s ease, border-color 0.14s ease;
}

.atp-correct-btn:hover {
  border-color: var(--brand);
  background: var(--brand-bg);
}

/* Detail Drawer */
.atp-drawer-summary {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(86px, 1fr));
  gap: 10px;
  margin-bottom: 16px;
}

.atp-stat {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--surface-subtle, var(--g2));
  border: 1px solid var(--divider-subtle, var(--line-subtle));
}

.atp-stat-label {
  font-size: var(--font-caption, 12px);
  color: var(--text-3);
}

.atp-stat-val {
  font-size: var(--font-section, 16px);
  color: var(--text-1);
  font-weight: 600;
}

.atp-drawer-steps {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.atp-drawer-card {
  padding: 12px 14px;
  border-radius: 10px;
  background: var(--surface-subtle, var(--g2));
  border: 1px solid var(--divider-subtle, var(--line-subtle));
  border-left: 3px solid var(--line-subtle);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.atp-drawer-card.tone-ok { border-left-color: var(--success); }
.atp-drawer-card.tone-warning { border-left-color: var(--warning); }
.atp-drawer-card.tone-error { border-left-color: var(--error); }
.atp-drawer-card.tone-running { border-left-color: var(--brand); }

.atp-dc-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.atp-dc-index {
  display: inline-grid;
  place-items: center;
  width: 20px;
  height: 20px;
  border-radius: 999px;
  background: var(--brand-chip-bg);
  color: var(--brand-chip-text, var(--brand));
  font-size: var(--font-caption, 12px);
  font-weight: 600;
}

.atp-dc-kind {
  font-size: var(--font-caption, 12px);
  color: var(--text-3);
}

.atp-dc-title {
  color: var(--text-1);
  font-size: var(--font-secondary, 13px);
  font-weight: 600;
  overflow-wrap: anywhere;
}

.atp-dc-summary {
  margin: 0;
  color: var(--text-2);
  font-size: var(--font-secondary, 13px);
  line-height: 1.65;
}

.atp-dc-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.atp-dc-label {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--font-caption, 12px);
  font-weight: 500;
  color: var(--text-3);
}

.atp-kv-grid {
  display: grid;
  grid-template-columns: minmax(84px, 132px) minmax(0, 1fr);
  gap: 4px 12px;
  margin: 0;
  padding: 8px 10px;
  border-radius: 7px;
  background: var(--surface-panel, var(--g1));
  border: 1px solid var(--divider-subtle, var(--line-subtle));
  font-size: var(--font-caption, 12px);
}

.atp-kv-grid dt {
  color: var(--text-3);
}

.atp-kv-grid dd {
  margin: 0;
  color: var(--text-1);
  overflow-wrap: anywhere;
}

.atp-dc-pre {
  margin: 0;
  padding: 8px 10px;
  border-radius: 7px;
  background: var(--surface-panel, var(--g1));
  border: 1px solid var(--divider-subtle, var(--line-subtle));
  color: var(--text-2);
  font-family: var(--font-mono);
  font-size: var(--font-caption, 12px);
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 220px;
  overflow: auto;
}

.atp-raw-toggle {
  align-self: flex-start;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--text-3);
  font: inherit;
  font-size: var(--font-caption, 12px);
  cursor: pointer;
}

.atp-raw-toggle:hover {
  color: var(--brand-chip-text, var(--brand));
}

.atp-sample-wrap {
  max-width: 100%;
  overflow-x: auto;
  border: 1px solid var(--divider-subtle, var(--line-subtle));
  border-radius: 7px;
  background: var(--surface-panel, var(--g1));
}

.atp-sample-table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--font-caption, 12px);
}

.atp-sample-table th,
.atp-sample-table td {
  padding: 6px 10px;
  text-align: left;
  border-bottom: 1px solid var(--divider-subtle, var(--line-subtle));
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}

.atp-sample-table th {
  background: var(--table-head-bg);
  color: var(--text-3);
  font-weight: 500;
}

.atp-sample-table tbody tr:last-child td {
  border-bottom: 0;
}

@media (max-width: 540px) {
  .atp-drawer-summary {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (prefers-reduced-motion: reduce) {
  .atp-pulse-dot {
    animation: none;
  }
}
</style>
