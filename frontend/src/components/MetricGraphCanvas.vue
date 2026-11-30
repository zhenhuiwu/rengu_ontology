<script setup lang="ts">
/**
 * 指标体系共享画布组件（@antv/x6，支持浅色品牌蓝 / 海军蓝双主题）：
 * - tree: 指标树（北极星/杜邦拆解、节点折叠展开、实时值/环比/状态灯、点击下钻）
 * - network: 指标网络（多父多子 DAG、关系类型视觉区分、点击节点高亮上下游链路）
 * - container_map: 指标容器关联图（容器 KPI 摘要卡、跨容器传导边、点击边开桥接抽屉、点击展开看容器内树/网）
 * - 权限交集收敛：denied / access==='denied' 节点保留拓扑并以锁标脱敏，绝不崩溃整图。
 */
import { computed, getCurrentInstance, onBeforeUnmount, onMounted, ref, shallowRef, useTemplateRef, watch } from 'vue';
import { Graph, type Cell, type NodeProperties } from '@antv/x6';

type X6MarkupList = Exclude<NonNullable<NodeProperties['markup']>, string>;
import {
  ApartmentOutlined,
  AppstoreOutlined,
  ArrowLeftOutlined,
  ExpandOutlined,
  LockOutlined,
  MinusOutlined,
  NodeIndexOutlined,
  PlusOutlined,
  ReloadOutlined,
  SwapOutlined,
} from '@ant-design/icons-vue';
import {
  CONTAINER_LINK_LABEL,
  RELATION_KIND_LABEL,
  evaluateMetricSystem,
  isMetricSystemsReal,
  type MetricContainerEvalDto,
  type MetricContainerLinkDto,
  type MetricEvalPeriod,
  type MetricGraphMode,
  type MetricNodeDto,
  type MetricRelationDto,
  type MetricSystemEvalDto,
} from '@/api/metricSystems';
import { currentApiContext } from '@/api/http';
import { chrome, FONT_FAMILY, FONT_SIZES, FONT_WEIGHTS, GRAY, statusColors } from '@/theme';

const props = withDefaults(
  defineProps<{
    mode?: MetricGraphMode;
    period?: MetricEvalPeriod;
    showPeriodFilter?: boolean;
    data?: MetricSystemEvalDto | null;
    autoFetch?: boolean;
    rootMetricCode?: string | null;
    containerCodes?: string[] | null;
    filters?: Record<string, unknown>;
    loading?: boolean;
    compact?: boolean;
    height?: string;
  }>(),
  {
    mode: 'tree',
    period: 'all',
    showPeriodFilter: true,
    data: undefined,
    autoFetch: false,
    rootMetricCode: null,
    containerCodes: null,
    filters: undefined,
    loading: false,
    compact: false,
    height: '100%',
  },
);

const emit = defineEmits<{
  'update:mode': [mode: MetricGraphMode];
  'update:period': [period: MetricEvalPeriod];
  'filter-change': [payload: { period: MetricEvalPeriod; filters: Record<string, unknown> }];
  'node-click': [node: MetricNodeDto];
  'container-click': [container: MetricContainerEvalDto];
  refresh: [];
}>();

type Orientation = 'TB' | 'LR';
type ChainScope = 'both' | 'upstream' | 'downstream';

const containerEl = useTemplateRef<HTMLDivElement>('canvasRef');
const graph = shallowRef<Graph | null>(null);
const localMode = shallowRef<MetricGraphMode>(props.mode);
const localPeriod = shallowRef<MetricEvalPeriod>(props.period || 'all');
const orientation = shallowRef<Orientation>('TB');
const zoomPercent = shallowRef(100);
const internalLoading = shallowRef(false);
const internalError = shallowRef('');
const fetchedData = shallowRef<MetricSystemEvalDto | null>(null);

const collapsedSet = ref<Set<string>>(new Set());
const focusedMetricCode = shallowRef<string | null>(null);
const chainScope = shallowRef<ChainScope>('both');
const expandedContainerCode = shallowRef<string | null>(null);
const activeBridgeLink = shallowRef<MetricContainerLinkDto | null>(null);

let fetchController: AbortController | undefined;
let fetchSeq = 0;

watch(
  () => props.mode,
  (next) => {
    if (next && next !== localMode.value) {
      localMode.value = next;
      expandedContainerCode.value = null;
      focusedMetricCode.value = null;
    }
  },
);

watch(
  () => props.period,
  (next) => {
    if (next && next !== localPeriod.value) {
      localPeriod.value = next;
    }
  },
);

const activeMode = computed<MetricGraphMode>({
  get: () => localMode.value,
  set: (next) => {
    localMode.value = next;
    expandedContainerCode.value = null;
    focusedMetricCode.value = null;
    activeBridgeLink.value = null;
    emit('update:mode', next);
  },
});

const periodOptions: { label: string; value: MetricEvalPeriod }[] = [
  { label: '近7天', value: '7d' },
  { label: '近30天', value: '30d' },
  { label: '本季', value: 'quarter' },
  { label: '全部', value: 'all' },
];

const instance = getCurrentInstance();
const parentHandlesRefresh = computed(() => Boolean(instance?.vnode.props?.onRefresh));
const parentHandlesFilter = computed(() => {
  const p = instance?.vnode.props;
  return Boolean(p?.onFilterChange || p?.['onUpdate:period']);
});

const activePeriod = computed<MetricEvalPeriod>({
  get: () => localPeriod.value,
  set: (next) => {
    if (next === localPeriod.value) return;
    localPeriod.value = next;
    emit('update:period', next);
    emit('filter-change', { period: next, filters: dimensionFilters.value });
    if (!parentHandlesFilter.value && isMetricSystemsReal()) {
      void fetchEvaluation(true);
    }
  },
});

const dimensionFilters = computed(() => {
  const filters = { ...(props.filters ?? {}) };
  if (props.period && filters.period === props.period) delete filters.period;
  return filters;
});

const systemData = computed<MetricSystemEvalDto>(() => {
  const source = fetchedData.value ?? props.data;
  return (
    source ?? {
      mode: activeMode.value,
      nodes: [],
      edges: [],
      containers: [],
      containerLinks: [],
    }
  );
});

const propsDataSig = computed(() => (props.data ? JSON.stringify(props.data) : ''));

watch([propsDataSig, () => currentApiContext().ontologyId], () => {
  fetchedData.value = null;
});

const isBusy = computed(() => props.loading || internalLoading.value);
const nodeMap = computed(() => new Map(systemData.value.nodes.map((n) => [n.code, n])));
const containerMap = computed(() => new Map(systemData.value.containers.map((c) => [c.code, c])));
const expandedContainer = computed(() =>
  expandedContainerCode.value ? containerMap.value.get(expandedContainerCode.value) ?? null : null,
);

const effectiveCanvasMode = computed<MetricGraphMode>(() => {
  if (activeMode.value === 'container_map' && expandedContainer.value) {
    return expandedContainer.value.defaultLayout === 'network' ? 'network' : 'tree';
  }
  return activeMode.value;
});

const visibleNodes = computed<MetricNodeDto[]>(() => {
  const all = systemData.value.nodes;
  if (activeMode.value === 'container_map' && expandedContainer.value) {
    const allowed = new Set(expandedContainer.value.metricCodes);
    return all.filter((n) => allowed.has(n.code));
  }
  return all;
});

const visibleEdges = computed<MetricRelationDto[]>(() => {
  const codes = new Set(visibleNodes.value.map((n) => n.code));
  return systemData.value.edges.filter((e) => codes.has(e.from) && codes.has(e.to) && e.from !== e.to);
});

const isEmpty = computed(() => {
  if (activeMode.value === 'container_map' && !expandedContainer.value) {
    return systemData.value.containers.length === 0;
  }
  return visibleNodes.value.length === 0;
});

const modeOptions = [
  { label: '树状', value: 'tree' as const },
  { label: '网络', value: 'network' as const },
  { label: '容器关联', value: 'container_map' as const },
];

function isNodeDenied(node: MetricNodeDto): boolean {
  return Boolean(node.denied || node.access === 'denied');
}

const numFmt = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 });

function formatMetricValue(node: MetricNodeDto): string {
  if (isNodeDenied(node)) return '无权查看';
  if (node.value === null || node.value === undefined || Number.isNaN(node.value)) {
    return node.recommended ? '待建模' : '—';
  }
  return numFmt.format(node.value);
}

function formatMom(momPct: number | null | undefined): string {
  if (momPct === null || momPct === undefined || Number.isNaN(momPct)) return '';
  const arrow = momPct > 0 ? '↑' : momPct < 0 ? '↓' : '→';
  return `${arrow} ${Math.abs(momPct).toFixed(1)}%`;
}

function toneHex(tone?: string): string {
  if (tone === 'error') return statusColors.error;
  if (tone === 'warning') return statusColors.warning;
  if (tone === 'success') return statusColors.success;
  return GRAY.g7;
}

function truncate(text: string, max: number): string {
  if (!text) return '';
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

function edgeVisual(edge: MetricRelationDto) {
  const kind = edge.relationKind;
  if (kind === 'constrains') {
    return {
      stroke: statusColors.error,
      dash: '6 3 2 3',
      width: 1.8,
      label: edge.operator || RELATION_KIND_LABEL[kind] || '制约',
    };
  }
  if (kind === 'drives') {
    const neg = edge.polarity === 'negative';
    const baseLabel = edge.operator || (neg ? '负向驱动' : '驱动');
    const weightText = edge.weight != null ? ` ${edge.weight}` : '';
    return {
      stroke: neg ? statusColors.warning : GRAY.brand,
      dash: neg ? '5 4' : 'none',
      width: 2,
      label: `${baseLabel}${weightText}`,
    };
  }
  if (kind === 'correlates') {
    return {
      stroke: statusColors.info,
      dash: '3 3',
      width: 1.5,
      label: edge.operator || '相关',
    };
  }
  if (kind === 'derived_from' || kind === 'references') {
    return {
      stroke: GRAY.g7,
      dash: 'none',
      width: 1.3,
      label: edge.operator || '公式',
    };
  }
  return {
    stroke: GRAY.g8,
    dash: 'none',
    width: 1.8,
    label: edge.operator || (edge.weight != null ? `×${edge.weight}` : '拆解'),
  };
}

function containerLinkVisual(link: MetricContainerLinkDto) {
  const kind = link.linkKind;
  const neg = link.polarity === 'negative' || kind === 'risk_propagation' || kind === 'constrains';
  const stroke =
    kind === 'constrains'
      ? statusColors.error
      : neg
        ? statusColors.warning
        : kind === 'derived_bridge'
          ? statusColors.info
          : GRAY.brand;
  const dash = kind === 'constrains' ? '6 3 2 3' : kind === 'derived_bridge' ? '5 4' : 'none';
  const count = link.bridges?.length ?? 0;
  const baseLabel = link.label?.trim() || CONTAINER_LINK_LABEL[kind] || '关联';
  const label = count > 0 ? `${truncate(baseLabel, 12)} · ${count}条` : truncate(baseLabel, 16);
  return { stroke, dash, label };
}

/** 计算网络模式下点击节点关联的上下游节点集合与边集合 */
const dependencyHighlight = computed(() => {
  const target = focusedMetricCode.value;
  if (effectiveCanvasMode.value !== 'network' || !target || !nodeMap.value.has(target)) {
    return null;
  }
  const edges = visibleEdges.value;
  const outMap = new Map<string, MetricRelationDto[]>();
  const inMap = new Map<string, MetricRelationDto[]>();
  for (const e of edges) {
    if (!outMap.has(e.from)) outMap.set(e.from, []);
    outMap.get(e.from)!.push(e);
    if (!inMap.has(e.to)) inMap.set(e.to, []);
    inMap.get(e.to)!.push(e);
  }
  const activeNodes = new Set<string>([target]);
  const activeEdges = new Set<string>();

  const walk = (start: string, adj: Map<string, MetricRelationDto[]>, nextNode: (e: MetricRelationDto) => string) => {
    const queue: { id: string; depth: number }[] = [{ id: start, depth: 0 }];
    const visited = new Set<string>([start]);
    while (queue.length) {
      const cur = queue.shift()!;
      if (cur.depth >= 6) continue;
      for (const edge of adj.get(cur.id) ?? []) {
        activeEdges.add(edge.code);
        const nxt = nextNode(edge);
        activeNodes.add(nxt);
        if (!visited.has(nxt)) {
          visited.add(nxt);
          queue.push({ id: nxt, depth: cur.depth + 1 });
        }
      }
    }
  };

  if (chainScope.value === 'upstream' || chainScope.value === 'both') {
    walk(target, inMap, (e) => e.from);
  }
  if (chainScope.value === 'downstream' || chainScope.value === 'both') {
    walk(target, outMap, (e) => e.to);
  }
  return { target, nodes: activeNodes, edges: activeEdges };
});

interface BoxPos {
  id: string;
  x: number;
  y: number;
  width: number;
  height: number;
}

/** 树状布局（支持 TB / LR 及子树折叠），保证无重叠且对环安全 */
function computeTreeLayout(
  nodes: MetricNodeDto[],
  edges: MetricRelationDto[],
  dir: Orientation,
): { positions: Map<string, BoxPos>; treeEdges: MetricRelationDto[]; childCounts: Map<string, number> } {
  const cardW = 236;
  const cardH = 96;
  const siblingGap = dir === 'TB' ? 28 : 22;
  const levelGap = dir === 'TB' ? 74 : 96;

  const nodeByCode = new Map(nodes.map((n) => [n.code, n]));
  const childrenMap = new Map<string, { code: string; edge: MetricRelationDto }[]>();
  const inDegree = new Map<string, number>();
  for (const n of nodes) inDegree.set(n.code, 0);

  // Build spanning forest prioritizing decompositions & explicit root
  const sortedEdges = [...edges].sort((a, b) => {
    const rank = (k: string) => (k === 'decomposes_into' || k === 'decomposes' ? 0 : k === 'drives' ? 1 : 2);
    return rank(a.relationKind) - rank(b.relationKind);
  });

  const parentOf = new Map<string, string>();
  const keptEdges: MetricRelationDto[] = [];
  for (const e of sortedEdges) {
    if (!nodeByCode.has(e.from) || !nodeByCode.has(e.to)) continue;
    if (parentOf.has(e.to)) continue;
    // Prevent cycle
    let cur: string | undefined = e.from;
    let createsCycle = false;
    while (cur) {
      if (cur === e.to) {
        createsCycle = true;
        break;
      }
      cur = parentOf.get(cur);
    }
    if (createsCycle) continue;
    parentOf.set(e.to, e.from);
    if (!childrenMap.has(e.from)) childrenMap.set(e.from, []);
    childrenMap.get(e.from)!.push({ code: e.to, edge: e });
    inDegree.set(e.to, (inDegree.get(e.to) ?? 0) + 1);
    keptEdges.push(e);
  }

  const childCounts = new Map<string, number>();
  for (const [parent, list] of childrenMap.entries()) {
    childCounts.set(parent, list.length);
  }

  const rootCode = props.rootMetricCode && nodeByCode.has(props.rootMetricCode) ? props.rootMetricCode : null;
  const roots = rootCode
    ? [rootCode]
    : nodes.filter((n) => (inDegree.get(n.code) ?? 0) === 0).map((n) => n.code);
  if (!roots.length && nodes.length) roots.push(nodes[0].code);

  const visibleSubtree = new Set<string>();
  const activeTreeEdges: MetricRelationDto[] = [];
  const positions = new Map<string, BoxPos>();

  const subtreeSpan = new Map<string, number>();
  const unitSpan = dir === 'TB' ? cardW : cardH;

  function measure(code: string): number {
    visibleSubtree.add(code);
    if (collapsedSet.value.has(code)) {
      subtreeSpan.set(code, unitSpan);
      return unitSpan;
    }
    const kids = childrenMap.get(code) ?? [];
    if (!kids.length) {
      subtreeSpan.set(code, unitSpan);
      return unitSpan;
    }
    let total = 0;
    for (const [i, k] of kids.entries()) {
      activeTreeEdges.push(k.edge);
      total += measure(k.code) + (i > 0 ? siblingGap : 0);
    }
    const span = Math.max(unitSpan, total);
    subtreeSpan.set(code, span);
    return span;
  }

  function place(code: string, depth: number, startOffset: number) {
    const span = subtreeSpan.get(code) ?? unitSpan;
    const centerOffset = startOffset + (span - unitSpan) / 2;
    const x = dir === 'TB' ? centerOffset : depth * (cardW + levelGap);
    const y = dir === 'TB' ? depth * (cardH + levelGap) : centerOffset;
    positions.set(code, { id: code, x, y, width: cardW, height: cardH });

    if (collapsedSet.value.has(code)) return;
    const kids = childrenMap.get(code) ?? [];
    if (!kids.length) return;
    const totalKidsSpan = kids.reduce((acc, k, idx) => acc + (subtreeSpan.get(k.code) ?? unitSpan) + (idx > 0 ? siblingGap : 0), 0);
    let cursor = startOffset + Math.max(0, (span - totalKidsSpan) / 2);
    for (const k of kids) {
      const kSpan = subtreeSpan.get(k.code) ?? unitSpan;
      place(k.code, depth + 1, cursor);
      cursor += kSpan + siblingGap;
    }
  }

  const measuredRoots = roots.map((r) => ({ code: r, span: measure(r) }));
  if (activeTreeEdges.length === 0 && measuredRoots.length > 1) {
    // No hierarchy edges yet: arrange isolated metrics in a clean balanced grid instead of a tall single column
    const cols = Math.min(3, measuredRoots.length);
    const gridGapX = 28;
    const gridGapY = 24;
    measuredRoots.forEach(({ code }, idx) => {
      const col = idx % cols;
      const row = Math.floor(idx / cols);
      positions.set(code, {
        id: code,
        x: col * (cardW + gridGapX),
        y: row * (cardH + gridGapY),
        width: cardW,
        height: cardH,
      });
    });
    return { positions, treeEdges: activeTreeEdges, childCounts };
  }

  let forestCursor = 0;
  for (const { code, span } of measuredRoots) {
    place(code, 0, forestCursor);
    forestCursor += span + siblingGap * 1.6;
  }

  // Place any isolated/unreached nodes cleanly in a bottom row if rootMetricCode wasn't explicitly filtering
  if (!rootCode) {
    const unplaced = nodes.filter((n) => !visibleSubtree.has(n.code));
    if (unplaced.length) {
      unplaced.forEach((n, idx) => {
        const x = dir === 'TB' ? forestCursor + idx * (cardW + siblingGap) : 0;
        const y = dir === 'TB' ? 0 : forestCursor + idx * (cardH + siblingGap);
        positions.set(n.code, { id: n.code, x, y, width: cardW, height: cardH });
      });
    }
  }

  return { positions, treeEdges: activeTreeEdges, childCounts };
}

/** 分层 DAG 布局（用于网络模式 & 容器关联图，支持 TB / LR，环安全） */
function computeLayeredLayout(
  ids: string[],
  edges: { from: string; to: string }[],
  cardW: number,
  cardH: number,
  dir: Orientation,
): Map<string, BoxPos> {
  const idSet = new Set(ids);
  const adj = new Map<string, string[]>();
  const indeg = new Map<string, number>();
  for (const id of ids) {
    adj.set(id, []);
    indeg.set(id, 0);
  }
  for (const e of edges) {
    if (!idSet.has(e.from) || !idSet.has(e.to) || e.from === e.to) continue;
    adj.get(e.from)!.push(e.to);
    indeg.set(e.to, (indeg.get(e.to) ?? 0) + 1);
  }

  // Kahn topological layering with cycle fallback
  const layer = new Map<string, number>();
  const queue: string[] = [];
  for (const id of ids) {
    if ((indeg.get(id) ?? 0) === 0) {
      queue.push(id);
      layer.set(id, 0);
    }
  }
  const visited = new Set<string>();
  while (visited.size < ids.length) {
    if (!queue.length) {
      const fallback = ids.find((id) => !visited.has(id));
      if (!fallback) break;
      queue.push(fallback);
      if (!layer.has(fallback)) layer.set(fallback, 0);
    }
    const u = queue.shift()!;
    if (visited.has(u)) continue;
    visited.add(u);
    const uLayer = layer.get(u) ?? 0;
    for (const v of adj.get(u) ?? []) {
      if (!visited.has(v)) {
        layer.set(v, Math.max(layer.get(v) ?? 0, uLayer + 1));
      }
      const nextDeg = (indeg.get(v) ?? 1) - 1;
      indeg.set(v, nextDeg);
      if (nextDeg === 0 && !visited.has(v)) queue.push(v);
    }
  }

  const buckets = new Map<number, string[]>();
  for (const id of ids) {
    const l = layer.get(id) ?? 0;
    if (!buckets.has(l)) buckets.set(l, []);
    buckets.get(l)!.push(id);
  }

  // Wrap overly wide single layers (e.g., when no edges exist yet) into a clean grid
  const maxPerRow = dir === 'TB' ? 4 : 3;
  const normalizedBuckets: string[][] = [];
  const sortedLevels = [...buckets.keys()].sort((a, b) => a - b);
  for (const lvl of sortedLevels) {
    const row = buckets.get(lvl)!;
    if (sortedLevels.length === 1 && row.length > maxPerRow) {
      for (let i = 0; i < row.length; i += maxPerRow) {
        normalizedBuckets.push(row.slice(i, i + maxPerRow));
      }
    } else {
      normalizedBuckets.push(row);
    }
  }

  const hGap = 36;
  const vGap = 80;
  const positions = new Map<string, BoxPos>();
  const maxCols = Math.max(1, ...normalizedBuckets.map((b) => b.length));
  const totalBreadth = maxCols * ((dir === 'TB' ? cardW : cardH) + hGap) - hGap;

  normalizedBuckets.forEach((row, depth) => {
    const unit = dir === 'TB' ? cardW : cardH;
    const rowBreadth = row.length * (unit + hGap) - hGap;
    const offset = Math.max(0, (totalBreadth - rowBreadth) / 2);
    row.forEach((id, idx) => {
      const along = offset + idx * (unit + hGap);
      const x = dir === 'TB' ? along : depth * (cardW + vGap);
      const y = dir === 'TB' ? depth * (cardH + vGap) : along;
      positions.set(id, { id, x, y, width: cardW, height: cardH });
    });
  });

  return positions;
}

let _measureCtx: CanvasRenderingContext2D | null | undefined;
function measureSvgTextWidth(text: string, fontSize: number, fontWeight: number | string = 400): number {
  if (!text) return 0;
  if (_measureCtx === undefined) {
    try {
      _measureCtx = typeof document !== 'undefined' ? document.createElement('canvas').getContext('2d') : null;
    } catch {
      _measureCtx = null;
    }
  }
  if (_measureCtx) {
    _measureCtx.font = `${fontWeight} ${fontSize}px ${FONT_FAMILY}`;
    return Math.ceil(_measureCtx.measureText(text).width);
  }
  // Accurate CJK/em-dash fallback when Canvas 2D is unavailable
  let total = 0;
  for (const ch of text) {
    total += /[\u2000-\u9fff\uff00-\uffef]/.test(ch) ? fontSize : fontSize * 0.62;
  }
  return Math.ceil(total);
}

function createMetricNodeCell(
  canvas: Graph,
  node: MetricNodeDto,
  box: BoxPos,
  opts: {
    dimmed?: boolean;
    selected?: boolean;
    childCount?: number;
    collapsed?: boolean;
  } = {},
): Cell {
  const denied = isNodeDenied(node);
  const recommended = Boolean(node.recommended);
  const selected = Boolean(opts.selected);
  const opacity = opts.dimmed ? 0.22 : 1;
  const accent = denied ? GRAY.g6 : recommended ? GRAY.brand : toneHex(node.tone);
  const border = selected ? GRAY.brand : recommended ? GRAY.brand : denied ? GRAY.g6 : GRAY.g5;
  const fill = selected ? GRAY.brandBg : denied ? GRAY.g2 : GRAY.g1;
  const valueText = formatMetricValue(node);
  const isEmptyVal = !denied && valueText === '—';
  const momText = denied ? '' : formatMom(node.momPct);
  const momColor =
    node.momPct == null ? GRAY.g8 : node.momPct < 0 ? statusColors.error : node.momPct > 0 ? statusColors.success : GRAY.g8;
  const hasChildren = (opts.childCount ?? 0) > 0;
  const versionText = truncate(node.version || (recommended ? '推荐' : ''), 8);
  const footerText = truncate(node.group || node.code, 18);

  const markup: X6MarkupList = [
    { tagName: 'rect', selector: 'card' },
    { tagName: 'rect', selector: 'stripe' },
    { tagName: 'circle', selector: 'dot' },
    { tagName: 'text', selector: 'name' },
    { tagName: 'text', selector: 'version' },
    { tagName: 'text', selector: 'value' },
    { tagName: 'text', selector: 'unit' },
    { tagName: 'text', selector: 'mom' },
    { tagName: 'text', selector: 'footer' },
    { tagName: 'title', selector: 'tooltip' },
  ];

  if (hasChildren) {
    markup.push(
      { tagName: 'rect', selector: 'toggleBg', attrs: { 'data-role': 'toggle' } },
      { tagName: 'text', selector: 'toggleLabel', attrs: { 'data-role': 'toggle' } },
    );
  }

  const valueX = 16;
  const valueFontSize = denied ? FONT_SIZES.secondary : isEmptyVal ? 18 : 20;
  const measuredValueW = measureSvgTextWidth(denied ? '无权查看' : valueText, valueFontSize, FONT_WEIGHTS.strong);
  const momReserved = momText ? measureSvgTextWidth(momText, FONT_SIZES.aux, FONT_WEIGHTS.strong) + 22 : 14;
  const rawUnitText = denied || !node.unit ? '' : truncate(node.unit, 6);
  const unitOffset = valueX + measuredValueW + 6;
  const availForUnit = box.width - momReserved - unitOffset;
  const unitText = availForUnit >= 14 ? rawUnitText : '';

  return canvas.createNode({
    id: node.code,
    x: box.x,
    y: box.y,
    width: box.width,
    height: box.height,
    zIndex: selected ? 4 : 2,
    data: { kind: 'metric', node },
    markup,
    attrs: {
      card: {
        width: box.width,
        height: box.height,
        rx: 10,
        ry: 10,
        fill,
        stroke: border,
        strokeWidth: selected ? 2.2 : 1.2,
        strokeDasharray: recommended || denied ? '5 3' : 'none',
        cursor: 'pointer',
        opacity,
      },
      stripe: {
        x: 4,
        y: 14,
        width: 3,
        height: box.height - 28,
        rx: 1.5,
        fill: accent,
        stroke: 'none',
        opacity,
        pointerEvents: 'none',
      },
      dot: {
        cx: box.width - 16,
        cy: 18,
        r: 4,
        fill: accent,
        stroke: 'none',
        opacity,
        pointerEvents: 'none',
      },
      name: {
        refX: 0,
        refY: 0,
        x: valueX,
        y: 22,
        textAnchor: 'start',
        textVerticalAnchor: 'middle',
        text: truncate(node.name, 14),
        fontFamily: FONT_FAMILY,
        fontSize: FONT_SIZES.secondary,
        fontWeight: FONT_WEIGHTS.strong,
        fill: denied ? GRAY.g8 : GRAY.g10,
        stroke: 'none',
        opacity,
        pointerEvents: 'none',
      },
      version: {
        refX: 0,
        refY: 0,
        x: box.width - 28,
        y: 22,
        textAnchor: 'end',
        textVerticalAnchor: 'middle',
        text: versionText,
        fontFamily: FONT_FAMILY,
        fontSize: FONT_SIZES.aux,
        fill: recommended ? GRAY.brandText : GRAY.g8,
        stroke: 'none',
        opacity,
        pointerEvents: 'none',
      },
      value: {
        refX: 0,
        refY: 0,
        x: valueX,
        y: 52,
        textAnchor: 'start',
        textVerticalAnchor: 'middle',
        text: denied ? '无权查看' : valueText,
        fontFamily: FONT_FAMILY,
        fontSize: valueFontSize,
        fontWeight: FONT_WEIGHTS.strong,
        fill: denied || isEmptyVal ? GRAY.g8 : GRAY.g10,
        stroke: 'none',
        opacity,
        pointerEvents: 'none',
      },
      unit: {
        refX: 0,
        refY: 0,
        x: unitOffset,
        y: 53,
        textAnchor: 'start',
        textVerticalAnchor: 'middle',
        text: unitText,
        fontFamily: FONT_FAMILY,
        fontSize: FONT_SIZES.aux,
        fill: GRAY.g8,
        stroke: 'none',
        opacity,
        pointerEvents: 'none',
      },
      mom: {
        refX: 0,
        refY: 0,
        x: box.width - 14,
        y: 53,
        textAnchor: 'end',
        textVerticalAnchor: 'middle',
        text: momText,
        fontFamily: FONT_FAMILY,
        fontSize: FONT_SIZES.aux,
        fontWeight: FONT_WEIGHTS.strong,
        fill: momColor,
        stroke: 'none',
        opacity,
        pointerEvents: 'none',
      },
      footer: {
        refX: 0,
        refY: 0,
        x: valueX,
        y: 78,
        textAnchor: 'start',
        textVerticalAnchor: 'middle',
        text: footerText,
        fontFamily: FONT_FAMILY,
        fontSize: FONT_SIZES.aux,
        fill: GRAY.g8,
        stroke: 'none',
        opacity,
        pointerEvents: 'none',
      },
      ...(hasChildren
        ? {
            toggleBg: {
              x: box.width - 52,
              y: 67,
              width: 40,
              height: 20,
              rx: 10,
              fill: GRAY.g3,
              stroke: GRAY.g5,
              strokeWidth: 1,
              cursor: 'pointer',
              opacity,
            },
            toggleLabel: {
              refX: 0,
              refY: 0,
              x: box.width - 32,
              y: 77,
              textAnchor: 'middle',
              textVerticalAnchor: 'middle',
              text: opts.collapsed ? `+${opts.childCount}` : `−${opts.childCount}`,
              fontFamily: FONT_FAMILY,
              fontSize: FONT_SIZES.aux,
              fontWeight: FONT_WEIGHTS.strong,
              fill: GRAY.brandText,
              stroke: 'none',
              cursor: 'pointer',
              opacity,
            },
          }
        : {}),
      tooltip: {
        text: denied
          ? `${node.name}（无权查看数值）`
          : `${node.name}${node.unit ? `（${node.unit}）` : ''}：${valueText}${momText ? ` · 环比 ${momText}` : ''}${node.error ? `\n说明：${node.error}` : ''}`,
      },
    },
  });
}

function createContainerNodeCell(canvas: Graph, c: MetricContainerEvalDto, box: BoxPos): Cell {
  const accent = c.recommended ? GRAY.brand : toneHex(c.health);
  const headlines = (c.headlines ?? []).slice(0, 3);
  const markup: X6MarkupList = [
    { tagName: 'rect', selector: 'card' },
    { tagName: 'rect', selector: 'headerBg' },
    { tagName: 'circle', selector: 'healthDot' },
    { tagName: 'text', selector: 'title' },
    { tagName: 'rect', selector: 'expandBg', attrs: { 'data-role': 'expand' } },
    { tagName: 'text', selector: 'expandText', attrs: { 'data-role': 'expand' } },
    { tagName: 'line', selector: 'divider' },
    { tagName: 'text', selector: 'footer' },
    { tagName: 'text', selector: 'owner' },
    { tagName: 'title', selector: 'tooltip' },
  ];

  const attrs: NonNullable<NodeProperties['attrs']> = {
    card: {
      width: box.width,
      height: box.height,
      rx: 12,
      ry: 12,
      fill: GRAY.g1,
      stroke: c.recommended ? GRAY.brand : GRAY.g5,
      strokeWidth: 1.4,
      strokeDasharray: c.recommended ? '5 3' : 'none',
      cursor: 'pointer',
    },
    headerBg: {
      x: 1,
      y: 1,
      width: box.width - 2,
      height: 36,
      rx: 11,
      ry: 11,
      fill: GRAY.g2,
      stroke: 'none',
      pointerEvents: 'none',
    },
    healthDot: {
      cx: 16,
      cy: 19,
      r: 4.5,
      fill: accent,
      stroke: 'none',
      pointerEvents: 'none',
    },
    title: {
      refX: 0,
      refY: 0,
      x: 28,
      y: 19,
      textAnchor: 'start',
      textVerticalAnchor: 'middle',
      text: truncate(c.name, 13),
      fontFamily: FONT_FAMILY,
      fontSize: FONT_SIZES.body,
      fontWeight: FONT_WEIGHTS.strong,
      fill: GRAY.g10,
      stroke: 'none',
      pointerEvents: 'none',
    },
    expandBg: {
      x: box.width - 54,
      y: 8,
      width: 44,
      height: 22,
      rx: 6,
      fill: GRAY.brandBg,
      stroke: 'none',
      cursor: 'pointer',
    },
    expandText: {
      refX: 0,
      refY: 0,
      x: box.width - 32,
      y: 19,
      textAnchor: 'middle',
      textVerticalAnchor: 'middle',
      text: '展开',
      fontFamily: FONT_FAMILY,
      fontSize: FONT_SIZES.aux,
      fontWeight: FONT_WEIGHTS.strong,
      fill: chrome.value === 'navy' ? GRAY.g10 : GRAY.brand,
      stroke: 'none',
      cursor: 'pointer',
    },
    divider: {
      x1: 12,
      y1: box.height - 28,
      x2: box.width - 12,
      y2: box.height - 28,
      stroke: GRAY.g4,
      strokeWidth: 1,
      pointerEvents: 'none',
    },
    footer: {
      refX: 0,
      refY: 0,
      x: 14,
      y: box.height - 14,
      textAnchor: 'start',
      textVerticalAnchor: 'middle',
      text: `共 ${c.metricCount ?? c.metricCodes.length} 项指标`,
      fontFamily: FONT_FAMILY,
      fontSize: FONT_SIZES.aux,
      fill: GRAY.g8,
      stroke: 'none',
      pointerEvents: 'none',
    },
    owner: {
      refX: 0,
      refY: 0,
      x: box.width - 14,
      y: box.height - 14,
      textAnchor: 'end',
      textVerticalAnchor: 'middle',
      text: truncate(c.owner || (c.virtual ? '按分组自动汇聚' : c.code), 14),
      fontFamily: FONT_FAMILY,
      fontSize: FONT_SIZES.aux,
      fill: GRAY.g8,
      stroke: 'none',
      pointerEvents: 'none',
    },
    tooltip: {
      text: `${c.name}（${c.code}）· 共 ${c.metricCount ?? c.metricCodes.length} 项指标`,
    },
  };

  if (headlines.length) {
    headlines.forEach((h, idx) => {
      const y = 56 + idx * 24;
      const kName = `kpiName${idx}`;
      const kVal = `kpiVal${idx}`;
      markup.push(
        { tagName: 'text', selector: kName },
        { tagName: 'text', selector: kVal },
      );
      const denied = isNodeDenied(h);
      const valDisplay = denied ? '无权查看' : `${formatMetricValue(h)}${h.unit ? ` ${h.unit}` : ''}`;
      attrs[kName] = {
        refX: 0,
        refY: 0,
        x: 14,
        y,
        textAnchor: 'start',
        textVerticalAnchor: 'middle',
        text: truncate(h.name, 13),
        fontFamily: FONT_FAMILY,
        fontSize: FONT_SIZES.aux,
        fill: GRAY.g9,
        stroke: 'none',
        pointerEvents: 'none',
      };
      attrs[kVal] = {
        refX: 0,
        refY: 0,
        x: box.width - 14,
        y,
        textAnchor: 'end',
        textVerticalAnchor: 'middle',
        text: truncate(valDisplay, 14),
        fontFamily: FONT_FAMILY,
        fontSize: FONT_SIZES.aux,
        fontWeight: FONT_WEIGHTS.strong,
        fill: denied ? GRAY.g8 : toneHex(h.tone) === GRAY.g7 ? GRAY.g10 : toneHex(h.tone),
        stroke: 'none',
        pointerEvents: 'none',
      };
    });
  } else {
    markup.push({ tagName: 'text', selector: 'emptyHint' });
    attrs.emptyHint = {
      refX: 0,
      refY: 0,
      x: box.width / 2,
      y: 82,
      textAnchor: 'middle',
      textVerticalAnchor: 'middle',
      text: '暂无核心摘要指标',
      fontFamily: FONT_FAMILY,
      fontSize: FONT_SIZES.aux,
      fill: GRAY.g8,
      stroke: 'none',
      pointerEvents: 'none',
    };
  }

  return canvas.createNode({
    id: c.code,
    x: box.x,
    y: box.y,
    width: box.width,
    height: box.height,
    zIndex: 2,
    data: { kind: 'container', container: c },
    markup,
    attrs,
  });
}

function createDirectionalEdge(
  canvas: Graph,
  params: {
    id: string;
    from: string;
    to: string;
    fromBox: BoxPos;
    toBox: BoxPos;
    stroke: string;
    dash: string;
    width: number;
    label?: string;
    opacity?: number;
    data?: Record<string, unknown>;
    clickable?: boolean;
  },
): Cell {
  const dir = orientation.value;
  const forward = dir === 'TB' ? params.fromBox.y <= params.toBox.y : params.fromBox.x <= params.toBox.x;
  const sourceAnchor = dir === 'TB' ? (forward ? 'bottom' : 'top') : forward ? 'right' : 'left';
  const targetAnchor = dir === 'TB' ? (forward ? 'top' : 'bottom') : forward ? 'left' : 'right';

  return canvas.createEdge({
    id: params.id,
    zIndex: params.opacity === 1 ? 3 : 1,
    data: params.data,
    source: { cell: params.from, anchor: { name: sourceAnchor }, connectionPoint: { name: 'anchor' } },
    target: { cell: params.to, anchor: { name: targetAnchor }, connectionPoint: { name: 'anchor' } },
    connector: { name: 'smooth' },
    attrs: {
      line: {
        stroke: params.stroke,
        strokeWidth: params.width,
        strokeDasharray: params.dash,
        opacity: params.opacity ?? 1,
        cursor: params.clickable ? 'pointer' : 'default',
        targetMarker: { name: 'block', width: 8, height: 6, fill: params.stroke },
      },
    },
    labels: params.label
      ? [
          {
            position: 0.5,
            attrs: {
              label: {
                text: params.label,
                fill: params.stroke === GRAY.brand ? GRAY.brandText : params.stroke,
                fontFamily: FONT_FAMILY,
                fontSize: FONT_SIZES.aux,
                fontWeight: FONT_WEIGHTS.strong,
                cursor: params.clickable ? 'pointer' : 'default',
              },
              body: {
                fill: GRAY.g1,
                stroke: params.stroke,
                strokeWidth: 0.8,
                rx: 8,
                ry: 8,
                refWidth: 10,
                refHeight: 4,
                refX: -5,
                refY: -2,
                opacity: params.opacity ?? 1,
                cursor: params.clickable ? 'pointer' : 'default',
              },
            },
          },
        ]
      : [],
  });
}

function renderGraph(fit = false) {
  const canvas = graph.value;
  if (!canvas) return;
  const cells: Cell[] = [];
  const dir = orientation.value;

  if (activeMode.value === 'container_map' && !expandedContainer.value) {
    const containers = systemData.value.containers;
    const clinks = systemData.value.containerLinks;
    const positions = computeLayeredLayout(
      containers.map((c) => c.code),
      clinks.map((lk) => ({ from: lk.fromContainer, to: lk.toContainer })),
      274,
      152,
      dir,
    );
    for (const c of containers) {
      const box = positions.get(c.code);
      if (box) cells.push(createContainerNodeCell(canvas, c, box));
    }
    for (const lk of clinks) {
      const fromBox = positions.get(lk.fromContainer);
      const toBox = positions.get(lk.toContainer);
      if (!fromBox || !toBox) continue;
      const vis = containerLinkVisual(lk);
      cells.push(
        createDirectionalEdge(canvas, {
          id: `clink:${lk.code}`,
          from: lk.fromContainer,
          to: lk.toContainer,
          fromBox,
          toBox,
          stroke: vis.stroke,
          dash: vis.dash,
          width: 2.2,
          label: vis.label,
          clickable: true,
          data: { kind: 'container_link', link: lk },
        }),
      );
    }
  } else if (effectiveCanvasMode.value === 'tree') {
    const { positions, treeEdges, childCounts } = computeTreeLayout(visibleNodes.value, visibleEdges.value, dir);
    for (const n of visibleNodes.value) {
      const box = positions.get(n.code);
      if (!box) continue;
      cells.push(
        createMetricNodeCell(canvas, n, box, {
          childCount: childCounts.get(n.code) ?? 0,
          collapsed: collapsedSet.value.has(n.code),
        }),
      );
    }
    for (const e of treeEdges) {
      const fromBox = positions.get(e.from);
      const toBox = positions.get(e.to);
      if (!fromBox || !toBox) continue;
      const vis = edgeVisual(e);
      cells.push(
        createDirectionalEdge(canvas, {
          id: `edge:${e.code}`,
          from: e.from,
          to: e.to,
          fromBox,
          toBox,
          stroke: vis.stroke,
          dash: vis.dash,
          width: vis.width,
          label: vis.label,
          data: { kind: 'metric_edge', edge: e },
        }),
      );
    }
  } else {
    // Network DAG
    const positions = computeLayeredLayout(
      visibleNodes.value.map((n) => n.code),
      visibleEdges.value.map((e) => ({ from: e.from, to: e.to })),
      236,
      96,
      dir,
    );
    const hl = dependencyHighlight.value;
    for (const n of visibleNodes.value) {
      const box = positions.get(n.code);
      if (!box) continue;
      cells.push(
        createMetricNodeCell(canvas, n, box, {
          selected: hl?.target === n.code,
          dimmed: Boolean(hl && !hl.nodes.has(n.code)),
        }),
      );
    }
    for (const e of visibleEdges.value) {
      const fromBox = positions.get(e.from);
      const toBox = positions.get(e.to);
      if (!fromBox || !toBox) continue;
      const vis = edgeVisual(e);
      const isHighlighted = !hl || hl.edges.has(e.code);
      cells.push(
        createDirectionalEdge(canvas, {
          id: `edge:${e.code}`,
          from: e.from,
          to: e.to,
          fromBox,
          toBox,
          stroke: vis.stroke,
          dash: vis.dash,
          width: hl && isHighlighted ? vis.width + 0.6 : vis.width,
          label: vis.label,
          opacity: isHighlighted ? 1 : 0.16,
          data: { kind: 'metric_edge', edge: e },
        }),
      );
    }
  }

  canvas.resetCells(cells);
  if (fit && cells.length) {
    fitToView();
  }
}

let resizeObs: ResizeObserver | null = null;
let programmaticFit = false;
let userAdjustedZoom = false;

function fitToView() {
  const canvas = graph.value;
  if (!canvas || !canvas.getCells().length || !containerEl.value) return;
  if (containerEl.value.clientWidth < 32 || containerEl.value.clientHeight < 32) return;
  programmaticFit = true;
  try {
    canvas.zoomToFit({ padding: props.compact ? 20 : 36, maxScale: 1 });
    zoomPercent.value = Math.round(canvas.zoom() * 100);
  } finally {
    programmaticFit = false;
  }
}

function zoomBy(delta: number) {
  const canvas = graph.value;
  if (!canvas) return;
  userAdjustedZoom = true;
  canvas.zoom(delta, { minScale: 0.25, maxScale: 3 });
  zoomPercent.value = Math.round(canvas.zoom() * 100);
}

function resetZoom() {
  const canvas = graph.value;
  if (!canvas) return;
  userAdjustedZoom = true;
  canvas.zoomTo(1);
  canvas.centerContent();
  zoomPercent.value = 100;
}

function toggleOrientation() {
  orientation.value = orientation.value === 'TB' ? 'LR' : 'TB';
  renderGraph(true);
}

async function fetchEvaluation(force = false) {
  if (!isMetricSystemsReal()) return;
  if (!force && (!props.autoFetch || props.data !== undefined)) return;
  fetchController?.abort();
  const controller = new AbortController();
  fetchController = controller;
  const seq = ++fetchSeq;
  internalLoading.value = true;
  internalError.value = '';
  try {
    const res = await evaluateMetricSystem(
      {
        mode: activeMode.value,
        rootMetricCode: props.rootMetricCode,
        containerCodes: props.containerCodes,
        period: activePeriod.value,
        filters: dimensionFilters.value,
      },
      controller.signal,
    );
    if (seq === fetchSeq && !controller.signal.aborted) {
      fetchedData.value = res;
    }
  } catch (err) {
    if (seq === fetchSeq && !controller.signal.aborted && (err as Error)?.name !== 'AbortError') {
      internalError.value = err instanceof Error ? err.message : '指标体系计算失败';
    }
  } finally {
    if (seq === fetchSeq) internalLoading.value = false;
  }
}

function handleRefresh() {
  emit('refresh');
  if (!parentHandlesRefresh.value || (props.autoFetch && props.data === undefined)) {
    void fetchEvaluation(true);
  }
}

function openBridgeMetric(code: string) {
  const node = nodeMap.value.get(code);
  if (node) emit('node-click', node);
}

function expandContainerByCode(code: string) {
  activeBridgeLink.value = null;
  expandedContainerCode.value = code;
  collapsedSet.value = new Set();
  renderGraph(true);
}

const bridgeSourceName = computed(() =>
  activeBridgeLink.value ? containerMap.value.get(activeBridgeLink.value.fromContainer)?.name ?? activeBridgeLink.value.fromContainer : '',
);
const bridgeTargetName = computed(() =>
  activeBridgeLink.value ? containerMap.value.get(activeBridgeLink.value.toContainer)?.name ?? activeBridgeLink.value.toContainer : '',
);

onMounted(() => {
  if (!containerEl.value) return;
  const g = new Graph({
    container: containerEl.value,
    autoResize: true,
    background: { color: GRAY.g2 },
    grid: { visible: true, size: 18, type: 'dot', args: { color: GRAY.g5, thickness: 1 } },
    panning: true,
    mousewheel: {
      enabled: true,
      modifiers: null,
      factor: 1.1,
      minScale: 0.25,
      maxScale: 3,
      zoomAtMousePosition: true,
    },
    interacting: { nodeMovable: true, edgeMovable: false, edgeLabelMovable: false, magnetConnectable: false },
  });

  g.on('scale', ({ sx }) => {
    if (!programmaticFit) userAdjustedZoom = true;
    zoomPercent.value = Math.round(sx * 100);
  });

  g.on('node:click', ({ node, e }) => {
    const data = node.getData() as { kind?: string; node?: MetricNodeDto; container?: MetricContainerEvalDto } | undefined;
    const role = (e?.target as Element | null)?.closest?.('[data-role]')?.getAttribute('data-role');

    if (data?.kind === 'metric' && data.node) {
      if (role === 'toggle') {
        const next = new Set(collapsedSet.value);
        if (next.has(data.node.code)) next.delete(data.node.code);
        else next.add(data.node.code);
        collapsedSet.value = next;
        renderGraph(false);
        return;
      }
      if (effectiveCanvasMode.value === 'network') {
        focusedMetricCode.value = focusedMetricCode.value === data.node.code ? null : data.node.code;
        renderGraph(false);
      }
      emit('node-click', data.node);
    } else if (data?.kind === 'container' && data.container) {
      if (role === 'expand') {
        expandContainerByCode(data.container.code);
        return;
      }
      emit('container-click', data.container);
    }
  });

  g.on('node:dblclick', ({ node }) => {
    const data = node.getData() as { kind?: string; container?: MetricContainerEvalDto } | undefined;
    if (data?.kind === 'container' && data.container) {
      expandContainerByCode(data.container.code);
    }
  });

  g.on('edge:click', ({ edge }) => {
    const data = edge.getData() as { kind?: string; link?: MetricContainerLinkDto } | undefined;
    if (data?.kind === 'container_link' && data.link) {
      activeBridgeLink.value = data.link;
    }
  });

  g.on('blank:click', () => {
    if (focusedMetricCode.value) {
      focusedMetricCode.value = null;
      renderGraph(false);
    }
  });

  graph.value = g;
  renderGraph(true);

  if (typeof ResizeObserver !== 'undefined') {
    let lastW = containerEl.value.clientWidth;
    let lastH = containerEl.value.clientHeight;
    resizeObs = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect;
      if (!rect || rect.width < 32 || rect.height < 32) return;
      if (Math.abs(rect.width - lastW) > 12 || Math.abs(rect.height - lastH) > 12 || zoomPercent.value <= 5) {
        lastW = rect.width;
        lastH = rect.height;
        if (!userAdjustedZoom || zoomPercent.value <= 5) {
          requestAnimationFrame(() => fitToView());
        }
      }
    });
    resizeObs.observe(containerEl.value);
  }
});

onBeforeUnmount(() => {
  resizeObs?.disconnect();
  resizeObs = null;
  fetchController?.abort();
  graph.value?.dispose();
  graph.value = null;
});

watch(
  [systemData, activeMode, expandedContainerCode],
  () => {
    renderGraph(true);
  },
  { flush: 'post' },
);

watch(
  [chainScope],
  () => {
    if (focusedMetricCode.value) renderGraph(false);
  },
  { flush: 'post' },
);

watch(
  chrome,
  () => {
    if (!graph.value) return;
    graph.value.drawBackground({ color: GRAY.g2 });
    graph.value.drawGrid({ type: 'dot', args: { color: GRAY.g5, thickness: 1 } });
    renderGraph(false);
  },
  { flush: 'post' },
);

watch(
  () => [props.autoFetch, activeMode.value, activePeriod.value, props.rootMetricCode, JSON.stringify(props.containerCodes), JSON.stringify(props.filters), currentApiContext().ontologyId],
  () => {
    if (props.autoFetch && props.data === undefined) void fetchEvaluation();
  },
  { immediate: true },
);

defineExpose({ fitToView, refresh: handleRefresh });
</script>

<template>
  <section class="mgc" :class="{ 'mgc-compact': compact }" :style="{ height }" aria-label="指标体系可视化画布">
    <div class="mgc-bar">
      <div class="mgc-bar-left">
        <a-segmented v-model:value="activeMode" :size="compact ? 'small' : 'middle'" :options="modeOptions">
          <template #label="{ value, label }">
            <span class="mgc-seg">
              <ApartmentOutlined v-if="value === 'tree'" />
              <NodeIndexOutlined v-else-if="value === 'network'" />
              <AppstoreOutlined v-else />
              <span>{{ label }}</span>
            </span>
          </template>
        </a-segmented>

        <a-segmented
          v-if="showPeriodFilter"
          v-model:value="activePeriod"
          size="small"
          class="mgc-period"
          aria-label="时间范围筛选"
          :options="periodOptions"
        />

        <template v-if="expandedContainer">
          <a-button size="small" @click="expandedContainerCode = null">
            <ArrowLeftOutlined />返回容器全景
          </a-button>
          <span class="mgc-crumb t-12 fw-600">{{ expandedContainer.name }}</span>
        </template>

        <template v-else-if="effectiveCanvasMode === 'network' && focusedMetricCode">
          <a-segmented
            v-model:value="chainScope"
            size="small"
            :options="[
              { label: '上下游', value: 'both' },
              { label: '上游根因', value: 'upstream' },
              { label: '下游波及', value: 'downstream' },
            ]"
          />
          <a-button size="small" type="text" @click="focusedMetricCode = null; renderGraph(false)">清除高亮</a-button>
        </template>
      </div>

      <div class="mgc-bar-right">
        <a-tooltip :title="orientation === 'TB' ? '切换为左右布局 (LR)' : '切换为上下布局 (TB)'">
          <a-button size="small" @click="toggleOrientation">
            <SwapOutlined />{{ orientation }}
          </a-button>
        </a-tooltip>
        <div class="mgc-zoom">
          <a-button size="small" aria-label="缩小" title="缩小" @click="zoomBy(-0.15)"><MinusOutlined /></a-button>
          <a-button size="small" class="mgc-zoom-pct num" title="重置 100%" @click="resetZoom">{{ zoomPercent }}%</a-button>
          <a-button size="small" aria-label="放大" title="放大" @click="zoomBy(0.15)"><PlusOutlined /></a-button>
          <a-button size="small" aria-label="适配全图" title="适配全图" @click="fitToView"><ExpandOutlined /></a-button>
        </div>
        <a-button size="small" :loading="isBusy" @click="handleRefresh">
          <ReloadOutlined />重新计算
        </a-button>
      </div>
    </div>

    <div class="mgc-stage">
      <div ref="canvasRef" class="mgc-canvas" />

      <div v-if="isBusy" class="mgc-overlay">
        <a-spin tip="正在计算指标体系…" />
      </div>
      <div v-else-if="internalError" class="mgc-overlay">
        <a-alert type="warning" show-icon :message="internalError">
          <template #action><a-button size="small" @click="handleRefresh">重试</a-button></template>
        </a-alert>
      </div>
      <div v-else-if="isEmpty" class="mgc-overlay mgc-empty">
        <a-empty :description="activeMode === 'container_map' ? '暂无指标容器，可新建容器或使用智能推荐' : '暂无指标节点与关系'" />
      </div>

      <div v-if="!compact && !isEmpty" class="mgc-legend t-12">
        <template v-if="effectiveCanvasMode === 'network'">
          <span class="mgc-leg-item"><i class="mgc-line mgc-line-decomp" />拆解</span>
          <span class="mgc-leg-item"><i class="mgc-line mgc-line-drive" />正向驱动</span>
          <span class="mgc-leg-item"><i class="mgc-line mgc-line-neg" />负向驱动</span>
          <span class="mgc-leg-item"><i class="mgc-line mgc-line-constrain" />制约</span>
          <span class="mgc-leg-item"><i class="mgc-line mgc-line-derived" />公式派生</span>
        </template>
        <template v-else>
          <span class="mgc-leg-item"><i class="mgc-dot mgc-dot-ok" />正常</span>
          <span class="mgc-leg-item"><i class="mgc-dot mgc-dot-warn" />预警</span>
          <span class="mgc-leg-item"><i class="mgc-dot mgc-dot-err" />异常</span>
          <span class="mgc-leg-item"><LockOutlined /> 无权查看</span>
        </template>
      </div>
    </div>

    <a-drawer
      :open="!!activeBridgeLink"
      title="跨容器指标桥接明细"
      :width="'min(480px, 94vw)'"
      @close="activeBridgeLink = null"
    >
      <template v-if="activeBridgeLink">
        <div class="mgc-bridge-head">
          <button type="button" class="mgc-bridge-node" @click="expandContainerByCode(activeBridgeLink.fromContainer)">
            {{ bridgeSourceName }}
          </button>
          <span class="mgc-bridge-arrow">→</span>
          <button type="button" class="mgc-bridge-node" @click="expandContainerByCode(activeBridgeLink.toContainer)">
            {{ bridgeTargetName }}
          </button>
        </div>

        <div class="mgc-bridge-meta t-12 c-2">
          <a-tag color="blue">{{ CONTAINER_LINK_LABEL[activeBridgeLink.linkKind] || activeBridgeLink.linkKind }}</a-tag>
          <a-tag v-if="activeBridgeLink.explicit">显式关联</a-tag>
          <a-tag v-else>跨容器指标自动汇聚</a-tag>
          <span v-if="activeBridgeLink.label">{{ activeBridgeLink.label }}</span>
        </div>

        <div v-if="activeBridgeLink.bridges?.length" class="mgc-bridge-list">
          <div
            v-for="(b, idx) in activeBridgeLink.bridges"
            :key="`${b.fromMetric}-${b.toMetric}-${idx}`"
            class="mgc-bridge-card"
          >
            <div class="mgc-bridge-pair">
              <button type="button" class="ui-text-btn fw-600" @click="openBridgeMetric(b.fromMetric)">
                {{ b.fromMetricName }}
              </button>
              <span class="t-12 c-3 num">
                {{ formatMetricValue(nodeMap.get(b.fromMetric) ?? { code: b.fromMetric, name: b.fromMetricName }) }}
              </span>
            </div>
            <div class="mgc-bridge-rel t-12">
              <a-tag :color="b.polarity === 'negative' ? 'orange' : b.relationKind === 'constrains' ? 'red' : 'blue'">
                {{ RELATION_KIND_LABEL[b.relationKind] || b.relationKind }}{{ b.operator ? ` · ${b.operator}` : '' }}
              </a-tag>
            </div>
            <div class="mgc-bridge-pair">
              <button type="button" class="ui-text-btn fw-600" @click="openBridgeMetric(b.toMetric)">
                {{ b.toMetricName }}
              </button>
              <span class="t-12 c-3 num">
                {{ formatMetricValue(nodeMap.get(b.toMetric) ?? { code: b.toMetric, name: b.toMetricName }) }}
              </span>
            </div>
          </div>
        </div>
        <a-empty v-else description="暂无跨容器细粒度指标传导边" />
      </template>
    </a-drawer>
  </section>
</template>

<style scoped>
.mgc {
  position: relative;
  display: flex;
  flex-direction: column;
  min-height: 280px;
  min-width: 0;
  width: 100%;
  background: var(--surface-panel);
  border: var(--border);
  border-radius: var(--radius-panel);
  overflow: hidden;
}
.mgc-compact {
  min-height: 260px;
  border-radius: var(--radius);
}
.mgc-bar {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--divider-subtle);
  background: var(--surface-panel);
}
.mgc-bar-left,
.mgc-bar-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}
.mgc-seg {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.mgc-crumb {
  color: var(--text-1);
  padding: 2px 8px;
  border-radius: var(--radius);
  background: var(--brand-bg);
}
.mgc-zoom {
  display: inline-flex;
  align-items: center;
  gap: 2px;
}
.mgc-zoom-pct {
  min-width: 52px;
  padding-inline: 6px;
}
.mgc-stage {
  position: relative;
  flex: 1;
  min-height: 0;
  width: 100%;
  background: var(--surface-subtle);
}
.mgc-canvas {
  position: absolute;
  inset: 0;
}
.mgc-overlay {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  background: color-mix(in srgb, var(--surface-panel) 65%, transparent);
  z-index: 4;
  padding: 16px;
}
.mgc-empty {
  background: transparent;
  pointer-events: none;
}
.mgc-legend {
  position: absolute;
  left: 12px;
  bottom: 12px;
  z-index: 3;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  padding: 6px 10px;
  border-radius: var(--radius);
  border: var(--border);
  background: color-mix(in srgb, var(--surface-panel) 90%, transparent);
  color: var(--text-2);
  pointer-events: none;
}
.mgc-leg-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.mgc-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  display: inline-block;
}
.mgc-dot-ok {
  background: var(--success);
}
.mgc-dot-warn {
  background: var(--warning);
}
.mgc-dot-err {
  background: var(--error);
}
.mgc-line {
  width: 16px;
  height: 0;
  border-top: 2px solid var(--g8);
  display: inline-block;
}
.mgc-line-drive {
  border-top-color: var(--brand);
}
.mgc-line-neg {
  border-top-color: var(--warning);
  border-top-style: dashed;
}
.mgc-line-constrain {
  border-top-color: var(--error);
  border-top-style: dotted;
}
.mgc-line-derived {
  border-top-color: var(--g7);
  border-top-width: 1.5px;
}
.mgc-bridge-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}
.mgc-bridge-node {
  flex: 1;
  min-width: 0;
  padding: 8px 12px;
  border: var(--border);
  border-radius: var(--radius);
  background: var(--surface-subtle);
  color: var(--text-1);
  font-weight: 600;
  cursor: pointer;
  text-align: center;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mgc-bridge-node:hover {
  border-color: var(--brand);
  color: var(--brand-text);
}
.mgc-bridge-arrow {
  color: var(--text-3);
  font-weight: 600;
}
.mgc-bridge-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 16px;
}
.mgc-bridge-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.mgc-bridge-card {
  padding: 10px 12px;
  border: var(--border);
  border-radius: var(--radius);
  background: var(--surface-subtle);
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.mgc-bridge-pair {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.mgc-bridge-rel {
  display: flex;
  align-items: center;
}
</style>
