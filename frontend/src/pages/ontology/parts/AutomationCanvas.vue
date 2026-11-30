<script setup lang="ts">
import { computed, onBeforeUnmount, shallowRef, watch } from 'vue';
import type { Cell, Graph, NodeProperties } from '@antv/x6';

type X6MarkupList = Exclude<NonNullable<NodeProperties['markup']>, string>;
import type { AutomationPlan, AutomationStepRun } from '@/api/automations';
import GraphCanvas from '@/components/GraphCanvas.vue';
import { fitGraphContent, graphEdgeRoutes } from '@/components/graphEdges';
import { chrome, FONT_FAMILY, FONT_SIZES, FONT_WEIGHTS, GRAY, statusColors } from '@/theme';
import { flowStates, stepKinds } from './automationPlan';
import { endId, entryId, forwardLinks, type SagaConnection } from './automationCanvasLinks';

type Phase = AutomationStepRun['phase'];
interface NodeBox {
  id: string;
  x: number;
  y: number;
  width: number;
  height: number;
  title: string;
  detail?: string;
  state?: string;
  stepId?: string;
  stepKind?: string;
  phase?: Phase;
}
interface Link {
  id: string;
  from: string;
  to: string;
  text?: string;
  kind: 'forward' | 'compensation' | 'sla';
  taken?: boolean;
}

const props = withDefaults(
  defineProps<{
    plan: AutomationPlan;
    selectedId?: string;
    selectedPhase?: Phase;
    runSteps?: AutomationStepRun[];
    editable?: boolean;
    triggerLabel?: string;
    aiStepIds?: string[];
  }>(),
  { selectedPhase: 'forward', triggerLabel: '开始' },
);
const emit = defineEmits<{
  select: [id: string, phase: Phase];
  connect: [from: string, port: SagaConnection, to: string];
}>();

const graph = shallowRef<Graph>();
const width = 224;
const height = 68;
const sideX = 316;
const rowGap = 112;
const nodeKey = (stepId: string, phase: Phase = 'forward') => `${phase}:${stepId}`;

const kinds = new Map<string, string>([
  ...stepKinds.map((item) => [item.value, item.label] as [string, string]),
  ['fetch', '信息获取'],
  ['emit', '消息发送'],
]);

const short = (text: string, max = 14) => (text.length > max ? `${text.slice(0, max - 1)}…` : text);
const runByKey = computed(() => new Map((props.runSteps ?? []).map((step) => [nodeKey(step.id, step.phase), step])));
const aiSteps = computed(() => new Set(props.aiStepIds));
const status = (state?: string) => (state ? flowStates[state] ?? state : '');
const selectedKey = computed(() => (props.selectedId ? nodeKey(props.selectedId, props.selectedPhase) : undefined));
const selectedIndex = computed(() => props.plan.steps.findIndex((step) => step.id === props.selectedId));
const selectedStep = computed(() => props.plan.steps[selectedIndex.value]);
const successorOptions = computed(() => [
  ...props.plan.steps.slice(selectedIndex.value + 1).map((step) => ({ value: step.id, label: step.name })),
  { value: endId, label: '结束' },
]);
const nextOptions = computed(() => [{ value: '', label: '按顺序继续' }, ...successorOptions.value]);

function updateConnection(port: SagaConnection, value: unknown) {
  if (props.editable && selectedStep.value && typeof value === 'string') {
    emit('connect', selectedStep.value.id, port, value);
  }
}

const diagram = computed(() => {
  const nodes: NodeBox[] = [];
  const links: Link[] = [];
  const steps = props.plan.steps;
  if (!steps.length) return { nodes, links, hasSideLane: false };
  const connections = forwardLinks(steps);
  const caps = { x: 47, width: 130, height: 36 };
  nodes.push({ id: entryId, ...caps, y: 0, title: props.triggerLabel });
  if (connections.some((link) => link.to === endId)) {
    nodes.push({ id: endId, ...caps, y: 68 + rowGap * steps.length, title: '结束' });
  }
  const repairs: string[] = [];
  let hasSideLane = false;

  for (const [index, step] of steps.entries()) {
    const key = nodeKey(step.id);
    const y = 68 + index * rowGap;
    const record = runByKey.value.get(key);
    const rawKind = String(step.kind);
    const kindLabel = aiSteps.value.has(step.id) ? 'AI 语义函数' : kinds.get(rawKind) ?? rawKind;
    const targetHint = (rawKind === 'fetch' || rawKind === 'emit') && step.target ? step.target : '';
    const detail = [status(record?.state), kindLabel, targetHint].filter(Boolean).join(' · ');

    nodes.push({
      id: key,
      x: 0,
      y,
      width,
      height,
      title: step.name,
      stepId: step.id,
      stepKind: rawKind,
      phase: 'forward',
      detail,
      state: record?.state,
    });

    if (step.approval?.escalateTo) {
      hasSideLane = true;
      const id = `sla:${step.id}`;
      const escalated = !!record?.approval?.escalatedAt;
      nodes.push({
        id,
        x: sideX,
        y,
        width,
        height,
        title: escalated ? '已转派' : '审批转派',
        detail: escalated ? record?.approval?.assigneeId : `${step.approval.timeoutSeconds} 秒后`,
        stepId: step.id,
        stepKind: 'approval',
        phase: 'forward',
        state: escalated ? 'waiting_approval' : undefined,
      });
      links.push({ id: `escalate:${step.id}`, from: key, to: id, text: '超时', kind: 'sla', taken: escalated });
    }

    const repairKey = nodeKey(step.id, 'compensation');
    const repair = runByKey.value.get(repairKey);
    const hasChildRecovery = ['parallel', 'foreach', 'repeat'].includes(rawKind) && props.plan.failure === 'compensate';
    if (!step.compensation && !repair && !hasChildRecovery) continue;
    hasSideLane = true;
    const repairStarted = !!repair && repair.state !== 'pending';
    nodes.push({
      id: repairKey,
      x: sideX,
      y,
      width,
      height,
      title: `补偿 · ${step.name}`,
      stepId: step.id,
      stepKind: 'compensation',
      phase: 'compensation',
      detail: status(repair?.state),
      state: repair?.state,
    });
    links.push({ id: `repair:${step.id}`, from: key, to: repairKey, text: '补偿', kind: 'compensation', taken: repairStarted });
    if (!props.runSteps || record?.state === 'succeeded' || repairStarted) repairs.push(repairKey);
  }

  for (const link of connections) {
    const record = runByKey.value.get(nodeKey(link.from));
    const matched = (record?.result as { matched?: boolean } | undefined)?.matched;
    const taken =
      link.from === entryId
        ? !!props.runSteps
        : record?.state === 'succeeded' && (!link.label || matched === (link.port === 'next'));
    links.push({
      id: `${link.from}:${link.port ?? 'start'}`,
      kind: 'forward',
      text: link.label,
      taken,
      from: link.from === entryId ? entryId : nodeKey(link.from),
      to: link.to === endId ? endId : nodeKey(link.to),
    });
  }
  repairs.reverse();
  for (const [index, key] of repairs.entries()) {
    const previous = repairs[index - 1];
    if (!previous) continue;
    const current = runByKey.value.get(key);
    links.push({
      id: `reverse:${key}`,
      from: previous,
      to: key,
      text: index === 1 ? '逆序' : undefined,
      kind: 'compensation',
      taken: !!current && current.state !== 'pending',
    });
  }
  return { nodes, links, hasSideLane };
});

const nodeById = computed(() => new Map(diagram.value.nodes.map((node) => [node.id, node])));
const nodeOptions = computed(() =>
  diagram.value.nodes.flatMap((node) =>
    node.stepId && !node.id.startsWith('sla:')
      ? [{ value: node.id, label: [node.title, status(node.state)].filter(Boolean).join(' · ') }]
      : [],
  ),
);

function focusNode(id: unknown, center = false) {
  const node = typeof id === 'string' ? nodeById.value.get(id) : undefined;
  if (!node?.stepId || !node.phase) return;
  emit('select', node.stepId, node.phase);
  const cell = graph.value?.getCellById(node.id);
  if (center && cell) graph.value?.centerCell(cell);
}

/** 运行态状态色：使用 @/theme statusColors，严格区分成功 / 运行中 / 等待阻塞 / 失败 */
function stateColor(state: string | undefined, stepKind?: string): string {
  if (state === 'succeeded' || state === 'compensated') return statusColors.success;
  if (state === 'running' || state === 'compensating') return statusColors.info;
  if (['failed', 'compensation_incomplete', 'expired'].includes(state ?? '')) return statusColors.error;
  if (state?.startsWith('blocked_') || state?.startsWith('waiting_')) return statusColors.warning;
  if (stepKind === 'fetch') return statusColors.info;
  if (stepKind === 'emit') return statusColors.warning;
  return GRAY.g6;
}

function stepBadge(stepKind?: string): { text: string; bg: string; fg: string } | null {
  if (stepKind === 'fetch') return { text: '信息获取', bg: GRAY.brandBg, fg: chrome.value === 'navy' ? GRAY.g10 : GRAY.brand };
  if (stepKind === 'emit') return { text: '消息发送', bg: GRAY.warningBg, fg: statusColors.warning };
  return null;
}

function draw(fit = false) {
  const canvas = graph.value;
  if (!canvas) return;
  const { nodes, links, hasSideLane } = diagram.value;
  const routes = graphEdgeRoutes(nodes, links);
  const cells: Cell[] = [];

  if (hasSideLane && nodes.length) {
    const laneBottom = Math.max(...nodes.map((n) => n.y + n.height)) + 20;
    cells.push(
      canvas.createNode({
        id: '__lane_divider',
        x: width + 44,
        y: -26,
        width: 2,
        height: laneBottom + 26,
        zIndex: 0,
        markup: [{ tagName: 'line', selector: 'sep' }],
        attrs: {
          sep: { x1: 0, y1: 0, x2: 0, y2: laneBottom + 26, stroke: GRAY.g5, strokeWidth: 1, strokeDasharray: '4 4', pointerEvents: 'none' },
        },
      }),
      canvas.createNode({
        id: '__lane_main',
        x: 0,
        y: -30,
        width,
        height: 20,
        zIndex: 0,
        markup: [{ tagName: 'text', selector: 'lbl' }],
        attrs: {
          lbl: {
            refX: 0,
            refY: 0,
            x: 4,
            y: 10,
            textAnchor: 'start',
            textVerticalAnchor: 'middle',
            text: '主流程执行',
            fontFamily: FONT_FAMILY,
            fontSize: FONT_SIZES.aux,
            fill: GRAY.g8,
            pointerEvents: 'none',
          },
        },
      }),
      canvas.createNode({
        id: '__lane_side',
        x: sideX,
        y: -30,
        width,
        height: 20,
        zIndex: 0,
        markup: [{ tagName: 'text', selector: 'lbl' }],
        attrs: {
          lbl: {
            refX: 0,
            refY: 0,
            x: 4,
            y: 10,
            textAnchor: 'start',
            textVerticalAnchor: 'middle',
            text: '审批转派与逆序补偿',
            fontFamily: FONT_FAMILY,
            fontSize: FONT_SIZES.aux,
            fill: GRAY.g8,
            pointerEvents: 'none',
          },
        },
      }),
    );
  }

  for (const node of nodes) {
    const selected = selectedKey.value === node.id;
    const accent = stateColor(node.state, node.stepKind);
    const isRunning = node.state === 'running' || node.state === 'compensating';
    const isSkipped = node.state === 'skipped' || node.state === 'cancelled';
    const border = selected ? GRAY.brand : accent;
    const terminal = !node.stepId;
    const badge = terminal ? null : stepBadge(node.stepKind);

    const markup: X6MarkupList = [
      { tagName: 'rect', selector: 'body' },
      ...(!terminal ? [{ tagName: 'rect', selector: 'stripe' }] : []),
      { tagName: 'text', selector: 'title' },
      { tagName: 'text', selector: 'detail' },
      ...(badge ? [{ tagName: 'rect', selector: 'badgeBg' }, { tagName: 'text', selector: 'badgeText' }] : []),
      { tagName: 'title', selector: 'tooltip' },
    ];

    cells.push(
      canvas.createNode({
        id: node.id,
        x: node.x,
        y: node.y,
        width: node.width,
        height: node.height,
        zIndex: 2,
        markup,
        attrs: {
          body: {
            width: node.width,
            height: node.height,
            rx: terminal ? 18 : 8,
            ry: terminal ? 18 : 8,
            fill: selected ? GRAY.brandBg : GRAY.g1,
            stroke: border,
            strokeWidth: selected || isRunning ? 2.2 : 1.2,
            strokeDasharray: isSkipped ? '4 3' : 'none',
            cursor: terminal ? 'default' : 'pointer',
            opacity: isSkipped ? 0.6 : 1,
          },
          ...(!terminal
            ? {
                stripe: {
                  x: 0,
                  y: 8,
                  width: 3.5,
                  height: node.height - 16,
                  rx: 2,
                  fill: accent,
                  pointerEvents: 'none',
                  opacity: isSkipped ? 0.5 : 1,
                },
              }
            : {}),
          title: {
            refX: 0,
            refY: 0,
            x: terminal ? node.width / 2 : 14,
            y: terminal ? 18 : 24,
            text: short(node.title, badge ? 9 : 14),
            textAnchor: terminal ? 'middle' : 'start',
            textVerticalAnchor: 'middle',
            fontFamily: FONT_FAMILY,
            fontSize: FONT_SIZES.body,
            fontWeight: FONT_WEIGHTS.strong,
            fill: GRAY.g10,
            pointerEvents: 'none',
          },
          detail: {
            refX: 0,
            refY: 0,
            x: 14,
            y: 47,
            text: node.detail ? short(node.detail, 22) : '',
            textAnchor: 'start',
            textVerticalAnchor: 'middle',
            fontFamily: FONT_FAMILY,
            fontSize: FONT_SIZES.aux,
            fill: isRunning ? statusColors.info : node.state === 'succeeded' ? statusColors.success : GRAY.g8,
            pointerEvents: 'none',
          },
          ...(badge
            ? {
                badgeBg: {
                  x: node.width - 66,
                  y: 12,
                  width: 56,
                  height: 20,
                  rx: 10,
                  fill: badge.bg,
                  pointerEvents: 'none',
                },
                badgeText: {
                  refX: 0,
                  refY: 0,
                  x: node.width - 38,
                  y: 22,
                  textAnchor: 'middle',
                  textVerticalAnchor: 'middle',
                  text: badge.text,
                  fontFamily: FONT_FAMILY,
                  fontSize: FONT_SIZES.aux,
                  fontWeight: FONT_WEIGHTS.strong,
                  fill: badge.fg,
                  pointerEvents: 'none',
                },
              }
            : {}),
          tooltip: { text: [node.title, node.detail].filter(Boolean).join(' · ') },
        },
      }),
    );
  }

  for (const link of links) {
    const route = routes.get(link.id);
    if (!route) continue;
    const tone = link.taken ? GRAY.brand : link.kind === 'sla' ? statusColors.warning : GRAY.g8;
    const labelTone = link.taken ? GRAY.brandText : tone;
    cells.push(
      canvas.createEdge({
        ...route,
        id: link.id,
        zIndex: 1,
        attrs: {
          line: {
            stroke: tone,
            strokeWidth: link.taken ? 2.4 : 1.4,
            strokeDasharray: link.kind === 'forward' ? 'none' : '5 4',
            targetMarker: { name: 'block', width: 8, height: 6, fill: tone },
          },
        },
        labels: link.text
          ? [
              {
                position: route.labelPosition,
                attrs: {
                  label: { text: link.text, fill: labelTone, fontFamily: FONT_FAMILY, fontSize: FONT_SIZES.aux },
                  body: { fill: GRAY.g3, stroke: 'none' },
                },
              },
            ]
          : [],
      }),
    );
  }

  canvas.resetCells(cells);
  if (!fit || !nodes.length) return;
  if (props.plan.steps.length <= 4) fitGraphContent(canvas, 25);
  else {
    const active = canvas.getCellById(selectedKey.value ?? nodeKey(props.plan.steps[0].id));
    if (active) canvas.centerCell(active);
  }
}

function ready(canvas: Graph) {
  graph.value = canvas;
  canvas.drawBackground({ color: GRAY.g3 });
  canvas.options.interacting = { nodeMovable: false, edgeMovable: false, edgeLabelMovable: false, magnetConnectable: false };
  canvas.on('node:click', ({ node }) => focusNode(node.id));
  draw(true);
}

watch([diagram, selectedKey], () => draw(), { flush: 'post' });
watch(
  chrome,
  () => {
    graph.value?.drawBackground({ color: GRAY.g3 });
    draw();
  },
  { flush: 'post' },
);
watch(() => props.plan.steps[0]?.id, () => draw(true), { flush: 'post' });
onBeforeUnmount(() => { graph.value = undefined; });
</script>

<template>
  <section class="saga-canvas" aria-label="流程画布">
    <div class="saga-toolbar">
      <strong>流程画布</strong>
      <div class="saga-tools-right">
        <span class="saga-legend t-12 c-3">
          <i class="saga-dot saga-dot-ok" />成功
          <i class="saga-dot saga-dot-run" />运行中
          <i class="saga-dot saga-dot-warn" />等待
          <i class="saga-dot saga-dot-err" />失败
        </span>
        <a-select
          v-if="nodeOptions.length"
          class="saga-select"
          aria-label="定位画布步骤"
          :value="selectedKey"
          :options="nodeOptions"
          show-search
          option-filter-prop="label"
          placeholder="定位步骤"
          size="small"
          @change="focusNode($event, true)"
        />
      </div>
    </div>
    <div class="saga-stage" aria-label="可平移缩放的流程图">
      <GraphCanvas @ready="ready"><template #empty><span v-if="!plan.steps.length">尚未添加步骤</span></template></GraphCanvas>
    </div>
    <div v-if="editable && selectedStep && selectedPhase === 'forward'" class="saga-connections">
      <label>
        <span>{{ selectedStep.kind === 'branch' ? '满足条件' : '完成后' }}</span>
        <a-select
          class="saga-select"
          :aria-label="selectedStep.kind === 'branch' ? '满足条件后的去向' : '完成后的去向'"
          :value="selectedStep.next || ''"
          :options="nextOptions"
          @change="updateConnection('next', $event)"
        />
      </label>
      <label v-if="selectedStep.kind === 'branch'">
        <span>不满足条件</span>
        <a-select
          class="saga-select"
          aria-label="不满足条件后的去向"
          :value="selectedStep.otherwise || endId"
          :options="successorOptions"
          @change="updateConnection('otherwise', $event)"
        />
      </label>
    </div>
  </section>
</template>

<style scoped>
.saga-canvas { min-width: 0; border: var(--border); border-radius: var(--radius-panel); overflow: hidden; background: var(--surface-panel); }
.saga-toolbar, .saga-connections { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2) var(--space-3); padding: var(--space-2) var(--space-3); }
.saga-toolbar { justify-content: space-between; color: var(--text-1); border-bottom: var(--border); }
.saga-tools-right { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.saga-legend { display: inline-flex; align-items: center; gap: 6px; }
.saga-dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; margin-left: 4px; }
.saga-dot:first-child { margin-left: 0; }
.saga-dot-ok { background: var(--success); }
.saga-dot-run { background: var(--brand); }
.saga-dot-warn { background: var(--warning); }
.saga-dot-err { background: var(--error); }
.saga-stage { height: clamp(320px, 49vh, 540px); background: var(--surface-canvas); }
.saga-connections { border-top: var(--border); }
.saga-connections label { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-2); color: var(--text-2); }
.saga-select { width: 178px; max-width: 100%; }
</style>
