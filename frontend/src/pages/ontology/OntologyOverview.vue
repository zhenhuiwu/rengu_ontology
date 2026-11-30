<script setup lang="ts">
/**
 * 本体总览（全域本体图谱工作台）：
 * 统一展示对象、关系（LinkType）、可执行动作、计算函数、派生指标、业务条件、监控规则、事件、共享接口、
 * 数据源就绪状态与跨对象最短导航路径；右侧语义检视面板支持点击查看完整业务定义与一键跳转智能助手。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, useTemplateRef, watch } from 'vue';
import { useRouter } from 'vue-router';
import { Empty, message } from 'ant-design-vue';
import type { Graph } from '@antv/x6';
import GraphCanvas from '@/components/GraphCanvas.vue';
import { fitGraphContent, relationshipRoutes } from '@/components/graphEdges';
import { layoutGraph } from '@/components/graphLayout';
import AppPagination from '@/components/AppPagination.vue';
import InstanceGraphLauncher from '@/components/InstanceGraphLauncher.vue';
import StartChangeModal from './parts/StartChangeModal.vue';
import BuildGuideDrawer from './parts/BuildGuideDrawer.vue';
import ObjectSetAlgebraModal from './parts/ObjectSetAlgebraModal.vue';
import OverviewEmptyOnboarding from './parts/OverviewEmptyOnboarding.vue';
import OverviewInspector, { type OverviewSelectionState } from './parts/OverviewInspector.vue';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { createCR, staticContextKey, isStaticReal } from '@/api/static';
import { useReadonly } from '@/composables/useReadonly';
import { GRAY, chrome, statusColors } from '@/theme';
import { useDraftView } from './parts/useDraftView';
import { useAppStore } from '@/stores/app';
import { RELEASES } from '@/api/releases';
import { backend, fallBackIfDown } from '@/api/fallback';
import { currentApiContext } from '@/api/http';
import {
  demoAddChange,
  demoCrOfRelease,
  demoFailedTypes,
  demoTodos,
  fetchFullOntologyGraph,
  fetchOverviewReleases,
  fetchOverviewTodos,
  isOverviewReal,
  mockFullOntologyGraph,
  type CapabilityKind,
  type FullOntologyGraph,
  type OntologyCapabilityEdge,
  type OntologyCapabilityNode,
  type OntologyObjectNode,
  type OverviewTodo,
} from '@/api/overview';

const router = useRouter();
const { readonly, reason } = useReadonly();
const app = useAppStore();
const NEXT_VERSION = computed(() => app.ontologyNextVersion);
const histVer = computed(() => (app.viewMode === 'history' ? app.viewVersion : null));
const live = computed(() => isOverviewReal() && !backend.down);
const loadError = shallowRef('');
const recent = ref<(typeof RELEASES)[number][]>([]);
const contextKey = () => {
  const { ontologyId, demoAs, previewAs, ver } = currentApiContext();
  return JSON.stringify([ontologyId, demoAs, previewAs, ver]);
};

type Tone = 'normal' | 'attention' | 'failed';
const failedByType = demoFailedTypes();

/* ── 待处理与发布记录抽屉（按需展开） ── */
interface Todo {
  id: string;
  kind: '变更' | '数据质量';
  title: string;
  who: string;
  status: string;
  tone: Tone;
  time: string;
  go: () => void;
}
const goTodo = (t: OverviewTodo) => () =>
  router.push(
    t.kind === '数据质量'
      ? { path: '/build/data/quality', query: { result: '失败', check: t.id } }
      : { path: '/build/ontology/releases', query: { cr: t.id } },
  );
const mockTodos = computed<Todo[]>(() => demoTodos().map((t) => ({ ...t, go: goTodo(t) })));
const filterKind = shallowRef<'全部' | '变更' | '数据质量'>('全部');
const sideView = shallowRef<'todos' | 'releases'>('todos');
const filterKinds = ['全部', '变更', '数据质量'] as const;
const sideViews = [
  { label: '待处理', value: 'todos' },
  { label: '发布记录', value: 'releases' },
] as const;
const overviewDetailsOpen = shallowRef(false);
const shown = computed(() => mockTodos.value.filter((t) => filterKind.value === '全部' || t.kind === filterKind.value));
const page = shallowRef(1);
const listEl = useTemplateRef<HTMLElement>('listEl');
const { size } = useAdaptivePageSize({ container: listEl, rowHeight: 64, rowSelector: '.oo-row', min: 1, max: 50 });
const realTodos = ref<{ items: OverviewTodo[]; total: number }>({ items: [], total: 0 });
watch([contextKey, filterKind], () => {
  page.value = 1;
  realTodos.value = { items: [], total: 0 };
});
const todoError = shallowRef('');
const pageRows = computed<Todo[]>(() =>
  live.value
    ? realTodos.value.items.map((t) => ({ ...t, go: goTodo(t) }))
    : shown.value.slice((page.value - 1) * size.value, page.value * size.value),
);
const todoTotal = computed(() => (live.value ? realTodos.value.total : shown.value.length));
let todoSeq = 0;
async function loadTodos() {
  const my = ++todoSeq;
  todoError.value = '';
  if (!overviewDetailsOpen.value || sideView.value !== 'todos' || !live.value || histVer.value) return;
  try {
    const r = await fetchOverviewTodos(filterKind.value, page.value, size.value);
    if (my !== todoSeq) return;
    if (r.page !== page.value) {
      page.value = r.page;
      return;
    }
    realTodos.value = r;
  } catch (e) {
    if (my === todoSeq && !fallBackIfDown(e)) {
      todoError.value = `待处理加载失败：${String(e)}`;
      realTodos.value = { items: [], total: 0 };
    }
  }
}
watch([contextKey, live, filterKind, page, size, overviewDetailsOpen, sideView], loadTodos, { immediate: true });
const stCls = (t: Tone) => (t === 'failed' ? 'tl-failed' : t === 'attention' ? 'tl-attention' : 'c-3');

/* ── 全域本体知识图谱状态与图层控制 ── */
const emptyFullGraph = (): FullOntologyGraph => ({
  objects: [],
  relations: [],
  capabilityNodes: [],
  capabilityEdges: [],
  glossary: [],
  navigationPaths: [],
  summary: {
    objects: 0,
    readyObjects: 0,
    relations: 0,
    interfaces: 0,
    actions: 0,
    functions: 0,
    metrics: 0,
    conditions: 0,
    rules: 0,
    events: 0,
    glossary: 0,
  },
});

const fullGraph = ref<FullOntologyGraph>(isOverviewReal() ? emptyFullGraph() : mockFullOntologyGraph());
const graphLoaded = shallowRef(false);

type LayerKey = 'action' | 'function' | 'metric' | 'condition' | 'ruleEvent' | 'interface';
const layers = reactive<Record<LayerKey, boolean>>({
  action: true,
  function: true,
  metric: true,
  condition: true,
  ruleEvent: true,
  interface: true,
});

const CAP_KIND_LABEL: Record<CapabilityKind, string> = {
  action: '可执行动作',
  function: '计算函数',
  metric: '派生指标',
  condition: '业务条件',
  rule: '监控规则',
  event: '业务事件',
  interface: '共享接口',
};

const readinessBannerDismissed = shallowRef(false);
watch(contextKey, () => {
  readinessBannerDismissed.value = false;
});

const layerDefs = computed(() => {
  const s = fullGraph.value.summary;
  return [
    { key: 'action' as const, label: '动作', count: s.actions },
    { key: 'function' as const, label: '函数', count: s.functions },
    { key: 'metric' as const, label: '指标', count: s.metrics },
    { key: 'condition' as const, label: '条件', count: s.conditions },
    { key: 'ruleEvent' as const, label: '规则/事件', count: s.rules + s.events },
    { key: 'interface' as const, label: '接口', count: s.interfaces },
  ];
});

function isCapKindEnabled(kind: CapabilityKind): boolean {
  if (kind === 'rule' || kind === 'event') return layers.ruleEvent;
  return layers[kind];
}

function toggleLayer(key: LayerKey) {
  layers[key] = !layers[key];
}

function resetLayersAndFit() {
  layers.action = true;
  layers.function = true;
  layers.metric = true;
  layers.condition = true;
  layers.ruleEvent = true;
  layers.interface = true;
  clearGraphSelection();
  if (graphRef && graphRef.getNodes().length) {
    fitGraphContent(graphRef, 36, 1.15);
  }
}

const objectsMap = computed(() => new Map(fullGraph.value.objects.map((o) => [o.id, o])));
const capNodesMap = computed(() => new Map(fullGraph.value.capabilityNodes.map((n) => [n.id, n])));

/** 每个对象挂载的能力节点聚合（用于卡片副标题和右侧语义详情面板） */
const objectAttachedMap = computed(() => {
  const map = new Map<string, OntologyCapabilityNode[]>();
  for (const obj of fullGraph.value.objects) map.set(obj.id, []);
  for (const edge of fullGraph.value.capabilityEdges) {
    const cap = capNodesMap.value.get(edge.to);
    if (cap && map.has(edge.from)) {
      map.get(edge.from)!.push(cap);
    }
  }
  return map;
});

/** 连接到画布内对象的可见能力节点（避免悬浮孤立节点干扰对象拓扑） */
const visibleCapabilityEdges = computed<OntologyCapabilityEdge[]>(() => {
  const allowedCapIds = new Set(
    fullGraph.value.capabilityNodes.filter((n) => isCapKindEnabled(n.kind)).map((n) => n.id),
  );
  return fullGraph.value.capabilityEdges.filter(
    (e) =>
      (objectsMap.value.has(e.from) && allowedCapIds.has(e.to)) ||
      (allowedCapIds.has(e.from) && allowedCapIds.has(e.to)),
  );
});

const visibleCapabilityNodes = computed<OntologyCapabilityNode[]>(() => {
  const linkedIds = new Set<string>();
  for (const e of visibleCapabilityEdges.value) {
    if (capNodesMap.value.has(e.from)) linkedIds.add(e.from);
    if (capNodesMap.value.has(e.to)) linkedIds.add(e.to);
  }
  return fullGraph.value.capabilityNodes.filter((n) => isCapKindEnabled(n.kind) && linkedIds.has(n.id));
});

interface CanvasEdgeItem {
  id: string;
  from: string;
  to: string;
  name: string;
  isCapability: boolean;
  status?: string;
}

const allCanvasEdges = computed<CanvasEdgeItem[]>(() => [
  ...fullGraph.value.relations.map((r) => ({
    id: r.id,
    from: r.from,
    to: r.to,
    name: r.cardinality ? `${r.name} (${r.cardinality})` : r.name,
    isCapability: false,
    status: r.status,
  })),
  ...visibleCapabilityEdges.value.map((e) => ({
    id: e.id,
    from: e.from,
    to: e.to,
    name: e.name,
    isCapability: true,
    status: '已发布',
  })),
]);

const nodeCount = computed(() => fullGraph.value.objects.length);

/* ── 选中态与路径高亮 ── */
const selection = ref<OverviewSelectionState | null>(null);
const searchValue = shallowRef<string | undefined>(undefined);

const searchOptions = computed(() => {
  const opts: { value: string; label: string }[] = [];
  for (const o of fullGraph.value.objects) {
    opts.push({ value: `object:${o.id}`, label: `对象 · ${o.name}` });
  }
  for (const r of fullGraph.value.relations) {
    opts.push({ value: `relation:${r.id}`, label: `关系 · ${r.name}` });
  }
  for (const c of fullGraph.value.capabilityNodes) {
    opts.push({ value: `capability:${c.id}`, label: `${CAP_KIND_LABEL[c.kind]} · ${c.name}` });
  }
  return opts;
});

function handleSearchSelect(val: unknown) {
  if (!val || typeof val !== 'string') {
    clearGraphSelection();
    return;
  }
  searchValue.value = val;
  if (val.startsWith('object:')) {
    selectObject(val.slice(7));
  } else if (val.startsWith('relation:')) {
    selection.value = { kind: 'relation', id: val.slice(9) };
    focusGraph();
  } else if (val.startsWith('capability:')) {
    const capId = val.slice(11);
    const cap = capNodesMap.value.get(capId);
    if (cap) {
      if (cap.kind === 'rule' || cap.kind === 'event') layers.ruleEvent = true;
      else layers[cap.kind] = true;
    }
    selection.value = { kind: 'capability', id: capId };
    nextTick(() => focusGraph());
  }
}

function selectObject(id: string) {
  if (!objectsMap.value.has(id)) return;
  selection.value = { kind: 'object', id };
  searchValue.value = `object:${id}`;
  focusGraph();
}

function selectCapability(id: string) {
  const cap = capNodesMap.value.get(id);
  if (!cap) return;
  if (cap.kind === 'rule' || cap.kind === 'event') layers.ruleEvent = true;
  else layers[cap.kind] = true;
  selection.value = { kind: 'capability', id };
  searchValue.value = `capability:${id}`;
  nextTick(() => focusGraph());
}

function selectRelation(id: string) {
  selection.value = { kind: 'relation', id };
  searchValue.value = `relation:${id}`;
  focusGraph();
}

function selectNavigationPath(index: number) {
  if (selection.value?.kind === 'path' && selection.value.index === index) {
    clearGraphSelection();
    return;
  }
  selection.value = { kind: 'path', index };
  searchValue.value = undefined;
  focusGraph();
}

function clearGraphSelection() {
  selection.value = null;
  searchValue.value = undefined;
  focusGraph();
}

const selectedObject = computed<OntologyObjectNode | null>(() =>
  selection.value?.kind === 'object' ? (objectsMap.value.get(selection.value.id) ?? null) : null,
);

/* ── 工具栏键盘无障碍 Roving Tabindex Fallback（modern-web-guidance: toolbar） ── */
const toolbarEl = useTemplateRef<HTMLDivElement>('toolbarEl');
let cleanupToolbarFallback: (() => void) | null = null;

function setupToolbarRovingFallback() {
  cleanupToolbarFallback?.();
  cleanupToolbarFallback = null;
  const bar = toolbarEl.value;
  if (!bar || 'focusGroup' in HTMLElement.prototype) return;

  const getItems = () => Array.from(bar.querySelectorAll<HTMLButtonElement>('button[type="button"]'));
  const initTabs = () => {
    const items = getItems();
    if (!items.length) return;
    if (!items.some((b) => b.tabIndex === 0)) {
      items.forEach((b, i) => {
        b.tabIndex = i === 0 ? 0 : -1;
      });
    }
  };
  initTabs();

  const onFocusIn = (ev: FocusEvent) => {
    const items = getItems();
    const target = ev.target as HTMLButtonElement | null;
    if (target && items.includes(target)) {
      items.forEach((b) => {
        b.tabIndex = b === target ? 0 : -1;
      });
    }
  };

  const onKeyDown = (ev: KeyboardEvent) => {
    const items = getItems();
    const currentIdx = items.indexOf(document.activeElement as HTMLButtonElement);
    if (currentIdx < 0 || !items.length) return;
    const rtl = getComputedStyle(bar).direction === 'rtl';
    let nextIdx = -1;
    if (ev.key === 'ArrowRight') nextIdx = (currentIdx + (rtl ? -1 : 1) + items.length) % items.length;
    else if (ev.key === 'ArrowLeft') nextIdx = (currentIdx + (rtl ? 1 : -1) + items.length) % items.length;
    else if (ev.key === 'Home') nextIdx = 0;
    else if (ev.key === 'End') nextIdx = items.length - 1;
    if (nextIdx >= 0) {
      ev.preventDefault();
      items.forEach((b, i) => {
        b.tabIndex = i === nextIdx ? 0 : -1;
      });
      items[nextIdx]?.focus();
    }
  };

  bar.addEventListener('focusin', onFocusIn);
  bar.addEventListener('keydown', onKeyDown);
  cleanupToolbarFallback = () => {
    bar.removeEventListener('focusin', onFocusIn);
    bar.removeEventListener('keydown', onKeyDown);
  };
}

onMounted(() => {
  setupToolbarRovingFallback();
});

/* ── 图谱加载与 X6 渲染 ── */
let graphRef: Graph | null = null;
let overviewSeq = 0;

async function loadGraph() {
  const my = ++overviewSeq;
  const key = contextKey();
  recent.value = [];
  loadError.value = '';
  graphLoaded.value = false;
  fullGraph.value = live.value ? emptyFullGraph() : mockFullOntologyGraph();
  selection.value = null;
  searchValue.value = undefined;
  if (graphRef) graphRef.clearCells();
  if (!live.value) {
    graphLoaded.value = true;
    if (graphRef) addCells(graphRef);
    return;
  }
  const valid = () => my === overviewSeq && key === contextKey();
  try {
    const g = await fetchFullOntologyGraph();
    if (!valid()) return;
    fullGraph.value = g;
    // 若能力节点过多（>28），默认只开动作与函数层以保持首屏清爽；中小型本体默认全开展示完整全域图谱
    const dense = g.capabilityNodes.length > 28;
    layers.action = true;
    layers.function = true;
    layers.metric = !dense;
    layers.condition = !dense;
    layers.ruleEvent = !dense;
    layers.interface = !dense;
    graphLoaded.value = true;
    if (graphRef) addCells(graphRef);
    nextTick(() => setupToolbarRovingFallback());
  } catch (e) {
    if (valid() && !fallBackIfDown(e)) {
      loadError.value = `本体图谱加载失败：${String(e)}`;
    }
  }
}

watch([contextKey, live], loadGraph, { immediate: true });

let releaseRead = 0;
watch([overviewDetailsOpen, sideView, contextKey], async () => {
  const revision = ++releaseRead;
  const key = contextKey();
  if (!overviewDetailsOpen.value || sideView.value !== 'releases' || !live.value) return;
  recent.value = [];
  try {
    const response = await fetchOverviewReleases();
    if (revision === releaseRead && key === contextKey() && overviewDetailsOpen.value) recent.value = response.items;
  } catch (error) {
    if (revision === releaseRead && key === contextKey() && overviewDetailsOpen.value) {
      message.error(error instanceof Error ? error.message : '发布记录加载失败');
    }
  }
});

watch(
  [chrome, () => [layers.action, layers.function, layers.metric, layers.condition, layers.ruleEvent, layers.interface]],
  () => {
    if (graphRef) addCells(graphRef);
  },
);

onBeforeUnmount(() => {
  ++overviewSeq;
  ++releaseRead;
  cleanupToolbarFallback?.();
  graphRef = null;
});

function truncateText(str: string, maxChars: number): string {
  if (!str) return '';
  return str.length > maxChars ? `${str.slice(0, maxChars - 1)}…` : str;
}

function objectSubSummary(obj: OntologyObjectNode): string {
  const parts: string[] = [`${obj.properties.length} 属性`];
  const caps = objectAttachedMap.value.get(obj.id) ?? [];
  const actCount = caps.filter((c) => c.kind === 'action').length;
  const fnCount = caps.filter((c) => c.kind === 'function').length;
  const metCount = caps.filter((c) => c.kind === 'metric').length;
  if (actCount) parts.push(`${actCount} 动作`);
  if (fnCount) parts.push(`${fnCount} 函数`);
  if (!actCount && !fnCount && metCount) parts.push(`${metCount} 指标`);
  return parts.join(' · ');
}

function capNodePalette(kind: CapabilityKind) {
  const isDark = chrome.value === 'navy';
  if (kind === 'action') {
    return {
      fill: GRAY.brandBg,
      stroke: GRAY.brand,
      accent: isDark ? '#93C5FD' : GRAY.brand,
      dash: '',
    };
  }
  if (kind === 'function') {
    return {
      fill: isDark ? '#1f3558' : '#f0f5ff',
      stroke: isDark ? '#60A5FA' : '#4a7be0',
      accent: isDark ? '#93C5FD' : GRAY.brand,
      dash: '',
    };
  }
  if (kind === 'condition' || kind === 'interface') {
    return {
      fill: GRAY.g1,
      stroke: GRAY.g7,
      accent: GRAY.g9,
      dash: '4 2',
    };
  }
  return {
    fill: GRAY.g1,
    stroke: GRAY.g6,
    accent: GRAY.g9,
    dash: '',
  };
}

function computeSpacedLayout(
  nodes: { id: string; name: string; width: number; height: number }[],
  edges: { from: string; to: string; name?: string }[],
) {
  const base = layoutGraph(nodes, edges);
  const items = nodes.map((n) => {
    const p = base.get(n.id) ?? { x: 0, y: 0, width: 72, height: 72 };
    return {
      id: n.id,
      cx: (p.x + 36) * 1.66,
      cy: (p.y + 36) * 1.48,
      width: n.width,
      height: n.height,
    };
  });
  // Ensure card bounding boxes and edge label midpoints never collide
  for (let pass = 0; pass < 28; pass++) {
    for (let i = 0; i < items.length; i++) {
      for (let j = i + 1; j < items.length; j++) {
        const a = items[i], b = items[j];
        const dx = b.cx - a.cx;
        const dy = b.cy - a.cy;
        const dist = Math.hypot(dx, dy) || 1;
        const minDist = (a.width + b.width) / 2 + 112;
        if (dist >= minDist) continue;
        const push = (minDist - dist) / 2;
        a.cx -= (dx / dist) * push;
        a.cy -= (dy / dist) * push;
        b.cx += (dx / dist) * push;
        b.cy += (dy / dist) * push;
      }
    }
  }
  return new Map(
    items.map((item) => [
      item.id,
      {
        x: Math.round(item.cx - item.width / 2),
        y: Math.round(item.cy - item.height / 2),
        width: item.width,
        height: item.height,
      },
    ]),
  );
}

function draw(g: Graph) {
  graphRef = g;
  g.options.interacting = {
    nodeMovable: true,
    edgeMovable: false,
    edgeLabelMovable: false,
    magnetConnectable: false,
  };
  addCells(g);
  g.on('node:click', ({ node }) => {
    const id = String(node.id);
    if (objectsMap.value.has(id)) {
      selectObject(id);
    } else if (capNodesMap.value.has(id)) {
      selectCapability(id);
    }
  });
  g.on('edge:click', ({ edge }) => {
    const id = String(edge.id);
    if (fullGraph.value.relations.some((r) => r.id === id)) {
      selectRelation(id);
    } else {
      selection.value = { kind: 'cap-edge', id };
      searchValue.value = undefined;
      focusGraph();
    }
  });
  g.on('blank:click', clearGraphSelection);
  g.on('node:mouseenter', ({ node }) => {
    if (!selection.value) focusGraph(String(node.id));
  });
  g.on('node:mouseleave', () => focusGraph());
  g.on('node:change:position', () => {
    const routes = relationshipRoutes(
      g.getNodes().map((node) => ({ id: String(node.id), ...node.getBBox() })),
      allCanvasEdges.value.map((e) => ({ id: e.id, from: e.from, to: e.to, text: e.name })),
    );
    g.batchUpdate('relationship-drag', () => {
      for (const edge of g.getEdges()) {
        const vertices = routes.get(String(edge.id))?.vertices ?? [];
        if (JSON.stringify(vertices) !== JSON.stringify(edge.getVertices())) edge.setVertices(vertices);
      }
    });
  });
  g.on('resize', () => {
    if (g.getNodes().length) fitGraphContent(g, 36, 1.15);
  });
}

function activeHighlightSet(hoverId?: string): { focused: boolean; nodeIds: Set<string>; edgeIds: Set<string>; primaryId: string } {
  const edges = allCanvasEdges.value;
  if (hoverId) {
    const relEdges = edges.filter((e) => e.from === hoverId || e.to === hoverId);
    const nodeIds = new Set<string>([hoverId, ...relEdges.flatMap((e) => [e.from, e.to])]);
    return { focused: true, nodeIds, edgeIds: new Set(relEdges.map((e) => e.id)), primaryId: hoverId };
  }
  const sel = selection.value;
  if (!sel) return { focused: false, nodeIds: new Set(), edgeIds: new Set(), primaryId: '' };

  if (sel.kind === 'object' || sel.kind === 'capability') {
    const relEdges = edges.filter((e) => e.from === sel.id || e.to === sel.id);
    const nodeIds = new Set<string>([sel.id, ...relEdges.flatMap((e) => [e.from, e.to])]);
    return { focused: true, nodeIds, edgeIds: new Set(relEdges.map((e) => e.id)), primaryId: sel.id };
  }
  if (sel.kind === 'relation' || sel.kind === 'cap-edge') {
    const hit = edges.find((e) => e.id === sel.id);
    const nodeIds = hit ? new Set([hit.from, hit.to]) : new Set<string>();
    return { focused: true, nodeIds, edgeIds: new Set(hit ? [hit.id] : []), primaryId: '' };
  }
  if (sel.kind === 'path') {
    const path = fullGraph.value.navigationPaths[sel.index];
    if (!path) return { focused: false, nodeIds: new Set(), edgeIds: new Set(), primaryId: '' };
    const nodeIds = new Set<string>([path.fromObject, path.toObject, ...(path.viaObject ? [path.viaObject] : [])]);
    const edgeIds = new Set<string>(
      path.relationId ? [path.relationId] : (path.steps ?? []).map((s) => s.relationId),
    );
    return { focused: true, nodeIds, edgeIds, primaryId: path.fromObject };
  }
  return { focused: false, nodeIds: new Set(), edgeIds: new Set(), primaryId: '' };
}

function focusGraph(hoverId?: string) {
  const g = graphRef;
  if (!g) return;
  const { focused, nodeIds, edgeIds, primaryId } = activeHighlightSet(hoverId);
  g.batchUpdate('ontology-graph-focus', () => {
    for (const node of g.getNodes()) {
      const nid = String(node.id);
      const isObj = objectsMap.value.has(nid);
      const active = !focused || nodeIds.has(nid);
      const isPrimary = nid === primaryId;
      const contentOpacity = active ? 1 : 0.2;
      node.attr('body/opacity', contentOpacity);
      node.attr('kindLabel/opacity', contentOpacity);
      node.attr('title/opacity', contentOpacity);
      if (isObj) {
        node.attr('bar/opacity', contentOpacity);
        node.attr('dot/opacity', contentOpacity);
        node.attr('sub/opacity', contentOpacity);
        const failed = !live.value && failedByType.has(nid);
        node.attr(
          'body/stroke',
          isPrimary ? GRAY.brand : failed ? statusColors.error : GRAY.g6,
        );
        node.attr('body/strokeWidth', isPrimary ? 2.5 : failed ? 2 : 1.5);
      } else {
        const cap = capNodesMap.value.get(nid);
        const pal = cap ? capNodePalette(cap.kind) : { stroke: GRAY.g6 };
        node.attr('body/stroke', isPrimary ? GRAY.brand : pal.stroke);
        node.attr('body/strokeWidth', isPrimary ? 2.5 : 1.25);
      }
    }
    for (const edge of g.getEdges()) {
      const eid = String(edge.id);
      const meta = allCanvasEdges.value.find((e) => e.id === eid);
      const active = !focused || edgeIds.has(eid);
      const isCap = meta?.isCapability ?? false;
      edge.attr('line/opacity', active ? 1 : 0.12);
      edge.attr('line/strokeWidth', focused && active ? 2 : isCap ? 1.15 : 1.5);
      edge.attr(
        'line/stroke',
        focused && active ? GRAY.brand : isCap ? GRAY.g7 : (GRAY.g8 ?? GRAY.g7),
      );
      const label = edge.getLabelAt(0);
      const opacity = active ? 1 : 0.16;
      if (label) {
        edge.setLabelAt(0, {
          ...label,
          attrs: {
            ...label.attrs,
            label: { ...label.attrs?.label, opacity },
            body: { ...label.attrs?.body, opacity },
          },
        });
      }
    }
  });
}

function addCells(g: Graph) {
  const objs = fullGraph.value.objects;
  const caps = visibleCapabilityNodes.value;
  const edges = allCanvasEdges.value;
  if (!objs.length) {
    g.clearCells();
    return;
  }

  const sizingNodes = [
    ...objs.map((o) => ({ id: o.id, name: o.name, width: 204, height: 74 })),
    ...caps.map((c) => ({ id: c.id, name: c.name, width: 184, height: 52 })),
  ];
  const positions = computeSpacedLayout(sizingNodes, edges);

  const objectGraphNodes = objs.map((o) => {
    const p = positions.get(o.id)!;
    const failed = !live.value && failedByType.has(o.id);
    const statusText = failed ? '质量异常' : o.dataReady ? '已就绪' : '待绑定';
    const dotColor = failed ? statusColors.error : o.dataReady ? statusColors.success : statusColors.warning;
    const topCaption = truncateText(`${o.group || '业务对象'} · ${statusText}`, 17);
    return {
      id: o.id,
      shape: 'rect',
      x: p.x,
      y: p.y,
      width: p.width,
      height: p.height,
      zIndex: 2,
      markup: [
        { tagName: 'rect', selector: 'body' },
        { tagName: 'rect', selector: 'bar' },
        { tagName: 'circle', selector: 'dot' },
        { tagName: 'text', selector: 'kindLabel' },
        { tagName: 'text', selector: 'title' },
        { tagName: 'text', selector: 'sub' },
      ],
      attrs: {
        body: {
          refWidth: '100%',
          refHeight: '100%',
          rx: 10,
          ry: 10,
          fill: GRAY.g1,
          stroke: failed ? statusColors.error : GRAY.g6,
          strokeWidth: failed ? 2 : 1.5,
          strokeDasharray: o.draft ? '4 3' : '',
          cursor: 'grab',
        },
        bar: {
          x: 0,
          y: 12,
          width: 4,
          height: 50,
          rx: 2,
          ry: 2,
          fill: GRAY.brand,
          cursor: 'grab',
        },
        dot: {
          cx: p.width - 14,
          cy: 17,
          r: 4,
          fill: dotColor,
          cursor: 'grab',
        },
        kindLabel: {
          refX: 0,
          refY: 0,
          x: 14,
          y: 11,
          textAnchor: 'start',
          textVerticalAnchor: 'top',
          text: topCaption,
          fill: GRAY.g8,
          fontSize: 11,
          fontWeight: 500,
          cursor: 'grab',
        },
        title: {
          refX: 0,
          refY: 0,
          x: 14,
          y: 29,
          textAnchor: 'start',
          textVerticalAnchor: 'top',
          text: truncateText(o.name, 13),
          title: o.name,
          fill: GRAY.g10,
          fontSize: 14,
          fontWeight: 600,
          cursor: 'grab',
        },
        sub: {
          refX: 0,
          refY: 0,
          x: 14,
          y: 51,
          textAnchor: 'start',
          textVerticalAnchor: 'top',
          text: truncateText(objectSubSummary(o), 20),
          fill: GRAY.g8,
          fontSize: 11,
          cursor: 'grab',
        },
      },
    };
  });

  const capGraphNodes = caps.map((c) => {
    const p = positions.get(c.id)!;
    const pal = capNodePalette(c.kind);
    const kindText = truncateText(`${CAP_KIND_LABEL[c.kind]}${c.version ? ` · ${c.version}` : ''}`, 18);
    return {
      id: c.id,
      shape: 'rect',
      x: p.x,
      y: p.y,
      width: p.width,
      height: p.height,
      zIndex: 2,
      markup: [
        { tagName: 'rect', selector: 'body' },
        { tagName: 'text', selector: 'kindLabel' },
        { tagName: 'text', selector: 'title' },
      ],
      attrs: {
        body: {
          refWidth: '100%',
          refHeight: '100%',
          rx: 12,
          ry: 12,
          fill: pal.fill,
          stroke: pal.stroke,
          strokeWidth: 1.25,
          strokeDasharray: pal.dash,
          cursor: 'grab',
        },
        kindLabel: {
          refX: 0,
          refY: 0,
          x: 12,
          y: 9,
          textAnchor: 'start',
          textVerticalAnchor: 'top',
          text: kindText,
          fill: pal.accent,
          fontSize: 11,
          fontWeight: 600,
          cursor: 'grab',
        },
        title: {
          refX: 0,
          refY: 0,
          x: 12,
          y: 27,
          textAnchor: 'start',
          textVerticalAnchor: 'top',
          text: truncateText(c.name, 12),
          title: c.name,
          fill: GRAY.g10,
          fontSize: 13,
          fontWeight: 600,
          cursor: 'grab',
        },
      },
    };
  });

  const routes = relationshipRoutes(
    sizingNodes.map((n) => ({ id: n.id, ...positions.get(n.id)! })),
    edges.map((e) => ({ id: e.id, from: e.from, to: e.to, text: e.name })),
  );

  const graphEdges = edges.flatMap((e) => {
    const route = routes.get(e.id);
    if (!route) return [];
    const isCap = e.isCapability;
    return [
      {
        id: e.id,
        ...route,
        zIndex: 1,
        relationship: true,
        attrs: {
          line: {
            title: e.name,
            stroke: isCap ? GRAY.g7 : (GRAY.g8 ?? GRAY.g7),
            strokeWidth: isCap ? 1.15 : 1.5,
            strokeDasharray: isCap ? '4 3' : e.status === '已发布' ? '' : '4 3',
            targetMarker: { name: 'classic', width: 7, height: 6 },
            cursor: 'pointer',
          },
          wrap: { strokeWidth: 14, cursor: 'pointer' },
        },
        labels: [
          {
            position: route.labelPosition,
            attrs: {
              label: {
                text: e.name,
                title: e.name,
                fontSize: isCap ? 11 : 12,
                fontWeight: isCap ? 400 : 600,
                fill: isCap ? GRAY.g8 : GRAY.g9,
                cursor: 'pointer',
              },
              body: {
                fill: GRAY.g2,
                stroke: GRAY.g2,
                strokeWidth: 5,
                rx: 3,
                ry: 3,
                cursor: 'pointer',
              },
            },
          },
        ],
      },
    ];
  });

  g.fromJSON({ nodes: [...objectGraphNodes, ...capGraphNodes], edges: graphEdges });
  focusGraph();
  if (g.getNodes().length) {
    requestAnimationFrame(() => {
      if (graphRef !== g) return;
      fitGraphContent(g, 36, 1.15);
    });
  }
}

/* ── 最近发布与发起变更 ── */
const releases = computed(() => {
  const list = live.value ? recent.value : RELEASES;
  const i = histVer.value ? list.findIndex((r) => r.ver === histVer.value) : 0;
  return histVer.value && i < 0 ? [] : list.slice(Math.max(0, i));
});
const crOf = (ver: string) => (live.value ? undefined : demoCrOfRelease(ver));
const openRelease = (ver: string) => {
  const cr = crOf(ver);
  router.push({ path: '/build/ontology/releases', query: cr ? { st: '已发布', cr } : { st: '已发布' } });
};

const changeOpen = shallowRef(false);
const guideOpen = shallowRef(false);
const algebraOpen = shallowRef(false);
const algebraSeedObjectId = shallowRef<string | undefined>(undefined);
const algebraSeedActionId = shallowRef<string | undefined>(undefined);
const algebraInitialView = shallowRef<'evaluate' | 'ledger' | 'whatif'>('evaluate');

function openAlgebraModal(
  seedObjId?: string,
  view: 'evaluate' | 'ledger' | 'whatif' = 'evaluate',
  seedActId?: string,
) {
  algebraSeedObjectId.value = seedObjId ?? selectedObject.value?.id;
  algebraSeedActionId.value = seedActId;
  algebraInitialView.value = view;
  algebraOpen.value = true;
}
const dv = useDraftView('object', () => '');
async function start(opts: { join?: string; title?: string; desc?: string }) {
  if (readonly.value) return;
  if (isStaticReal()) {
    const key = staticContextKey();
    try {
      const id = opts.join ?? (await createCR({ title: opts.title || '未命名变更', reason: opts.desc })).id;
      if (key !== staticContextKey()) return;
      await router.push({ path: '/build/ontology/releases', query: { cr: id } });
    } catch (e) {
      message.error(e instanceof Error ? e.message : String(e));
    }
    return;
  }
  if (opts.join) {
    router.push({ path: '/build/ontology/releases', query: { cr: opts.join } });
    return;
  }
  const id = dv.start({ title: opts.title, target: 'ontology' });
  demoAddChange(id, opts.title || '未命名变更', app.user?.name);
  message.success(`已创建变更单 ${id}，将随 ${NEXT_VERSION.value} 发布`);
  router.push({ path: '/build/ontology/releases', query: { cr: id } });
}
</script>

<template>
  <Teleport defer to="#page-extra">
    <a-space wrap>
      <InstanceGraphLauncher :object-type="selectedObject?.id" />
      <a-button @click="openAlgebraModal()">对象集推演</a-button>
      <a-button @click="sideView = 'todos'; overviewDetailsOpen = true">待处理</a-button>
      <a-button @click="sideView = 'releases'; overviewDetailsOpen = true">发布记录</a-button>
      <a-button @click="guideOpen = true">构建引导</a-button>
      <a-tooltip :title="reason">
        <a-button type="primary" :disabled="readonly" @click="changeOpen = true">发起变更</a-button>
      </a-tooltip>
    </a-space>
  </Teleport>

  <div class="oo">
    <a-alert v-if="loadError || todoError" type="error" :message="loadError || todoError" show-icon>
      <template #action><a-button size="small" @click="loadGraph(); loadTodos()">重试</a-button></template>
    </a-alert>

    <div class="oo-main">
      <!-- 左侧：全域本体知识图谱画布 -->
      <div class="panel oo-graph">
        <div class="panel-head oo-graph-head">
          <div class="oo-title-wrap">
            <span class="t-16 fw-600 c-1">本体全域图谱</span>
            <span class="t-12 c-3 num">
              {{ fullGraph.summary.objects }} 对象（{{ fullGraph.summary.readyObjects }} 已就绪） ·
              {{ fullGraph.summary.relations }} 关系
            </span>
          </div>

          <a-select
            :value="searchValue"
            allow-clear
            show-search
            option-filter-prop="label"
            :options="searchOptions"
            placeholder="定位对象、关系、动作或函数"
            aria-label="定位本体图谱节点"
            class="oo-search"
            @change="handleSearchSelect"
          />

          <div
            ref="toolbarEl"
            role="toolbar"
            aria-label="本体图谱图层与视图控制"
            aria-controls="ontology-graph-canvas"
            v-bind="{ focusgroup: 'toolbar wrap' }"
            class="oo-toolbar"
          >
            <div role="group" aria-label="能力图层" class="oo-layer-group">
              <button
                v-for="item in layerDefs"
                :key="item.key"
                type="button"
                class="oo-layer-btn"
                :aria-pressed="layers[item.key]"
                @click="toggleLayer(item.key)"
              >
                <span>{{ item.label }}</span>
                <span class="oo-layer-num num">{{ item.count }}</span>
              </button>
            </div>
            <span role="separator" aria-orientation="vertical" class="oo-toolbar-sep" />
            <button type="button" class="oo-action-btn" @click="resetLayersAndFit">全览居中</button>
          </div>
        </div>

        <OverviewEmptyOnboarding
          v-if="live && graphLoaded && nodeCount > 0 && fullGraph.summary.readyObjects === 0 && !readinessBannerDismissed"
          mode="banner"
          :object-count="fullGraph.summary.objects"
          :ready-count="fullGraph.summary.readyObjects"
          :readonly="readonly"
          @dismiss="readinessBannerDismissed = true"
        />

        <div id="ontology-graph-canvas" class="oo-canvas">
          <GraphCanvas relationship @ready="draw" />
          <OverviewEmptyOnboarding
            v-if="live && graphLoaded && !nodeCount"
            mode="full"
            :object-count="0"
            :ready-count="0"
            :readonly="readonly"
            @open-guide="guideOpen = true"
          />
        </div>

        <div class="oo-legend-bar">
          <span class="t-12 c-3 oo-legend-item"><i class="oo-lg-bar" aria-hidden="true" />业务对象</span>
          <span class="t-12 c-3 oo-legend-item"><i class="oo-lg-dot ok" aria-hidden="true" />数据源已就绪</span>
          <span class="t-12 c-3 oo-legend-item"><i class="oo-lg-dot warn" aria-hidden="true" />待绑定数据源</span>
          <span class="t-12 c-3 oo-legend-item"><i class="oo-lg-line solid" aria-hidden="true" />对象关联关系</span>
          <span class="t-12 c-3 oo-legend-item"><i class="oo-lg-line dash" aria-hidden="true" />挂载能力（动作 / 函数 / 指标 / 条件）</span>
        </div>
      </div>

      <!-- 右侧：本体语义与拓扑检视器 -->
      <OverviewInspector
        :full-graph="fullGraph"
        :selection="selection"
        :objects-map="objectsMap"
        :cap-nodes-map="capNodesMap"
        :object-attached-map="objectAttachedMap"
        @clear-selection="clearGraphSelection"
        @select-object="selectObject"
        @select-capability="selectCapability"
        @select-relation="selectRelation"
        @select-path="selectNavigationPath"
        @open-algebra="openAlgebraModal"
      />
    </div>
  </div>

  <!-- 本体维护记录抽屉（待处理 + 发布记录） -->
  <a-drawer
    :open="overviewDetailsOpen"
    title="本体维护记录"
    :width="'min(760px, 94vw)'"
    :body-style="{ display: 'flex', flexDirection: 'column', minHeight: 0, padding: 0 }"
    @close="overviewDetailsOpen = false"
  >
    <div class="oo-side secondary-overview">
      <div class="panel-head oo-side-head">
        <div class="oo-pills" role="tablist" aria-label="总览事项">
          <button
            v-for="item in sideViews"
            :key="item.value"
            type="button"
            role="tab"
            :aria-selected="sideView === item.value"
            class="oo-pill"
            :class="{ on: sideView === item.value }"
            @click="sideView = item.value"
          >
            {{ item.label }}
          </button>
        </div>
      </div>
      <div v-show="sideView === 'todos'" class="oo-side-content oo-todo">
        <div v-if="!histVer" class="oo-side-toolbar">
          <div class="oo-pills" role="group" aria-label="筛选类型">
            <button
              v-for="kind in filterKinds"
              :key="kind"
              type="button"
              class="oo-pill sm"
              :class="{ on: filterKind === kind }"
              @click="filterKind = kind"
            >
              {{ kind }}
            </button>
          </div>
        </div>
        <div v-if="histVer" class="oo-hist">
          <a-empty :image="Empty.PRESENTED_IMAGE_SIMPLE" description="查看历史版本时不显示待处理" />
        </div>
        <div v-show="!histVer" ref="listEl" class="oo-list">
          <a-empty
            v-if="live && !pageRows.length"
            :image="Empty.PRESENTED_IMAGE_SIMPLE"
            :description="filterKind === '数据质量' ? '暂无待处理的质量检查' : '暂无待处理事项'"
          />
          <button v-for="t in pageRows" :key="t.id" type="button" class="oo-row" @click="t.go()">
            <span class="oo-row-main">
              <span class="t-12 c-3 oo-kind">{{ t.kind }}</span>
              <span class="t-14 c-1 oo-ell oo-title" :title="t.title">{{ t.title }}</span>
            </span>
            <span class="oo-row-meta">
              <span class="t-12 c-3 oo-ell oo-who" :title="t.who">{{ t.who }}</span>
              <span class="t-12 c-3 num oo-time" :title="t.time">{{ t.time.slice(5) }}</span>
              <span class="t-12 oo-st" :class="stCls(t.tone)"><i class="oo-dot" aria-hidden="true" />{{ t.status }}</span>
            </span>
          </button>
        </div>
        <AppPagination
          v-if="!histVer"
          v-model:page="page"
          variant="simple"
          :total="todoTotal"
          :size="size"
          :empty="false"
          unit="项"
          class="oo-pager"
        />
      </div>

      <div v-show="sideView === 'releases'" class="oo-side-content oo-rel">
        <div class="oo-side-toolbar">
          <router-link class="t-12 c-2 oo-more" :to="{ path: '/build/ontology/releases', query: { st: '已发布' } }">
            全部发布记录
          </router-link>
        </div>
        <div class="oo-release-list">
          <a-empty v-if="!releases.length" :image="Empty.PRESENTED_IMAGE_SIMPLE" description="暂无本体发布记录" />
          <button v-for="r in releases" :key="r.ver" type="button" class="oo-rrow" @click="openRelease(r.ver)">
            <span class="oo-row-main">
              <span class="t-14 num c-1 oo-ver">{{ r.ver }}</span>
              <span class="t-14 c-2 oo-ell oo-note" :title="r.note">{{ r.note }}</span>
            </span>
            <span class="oo-row-meta">
              <span class="t-12 c-3 oo-ell oo-by" :title="r.by">{{ r.by }}</span>
              <span class="t-12 c-3 num oo-time" :title="r.publishedAt">{{ r.publishedAt.slice(5) }}</span>
            </span>
          </button>
        </div>
      </div>
    </div>
  </a-drawer>

  <ObjectSetAlgebraModal
    v-model:open="algebraOpen"
    :graph="fullGraph"
    :initial-object-id="algebraSeedObjectId"
    :initial-action-id="algebraSeedActionId"
    :initial-view="algebraInitialView"
  />
  <BuildGuideDrawer v-model:open="guideOpen" />
  <StartChangeModal
    v-model:open="changeOpen"
    target-name="本体（可在草稿中添加任意对象、关系、指标）"
    title-placeholder="例如：门店新增“业态”枚举值"
    @ok="start"
  />
</template>

<style scoped>
.oo {
  flex: 1;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: var(--gap);
}

.oo-main {
  flex: 1;
  min-height: 0;
  min-width: 0;
  display: grid;
  grid-template-columns: minmax(0, 1fr) clamp(310px, 26vw, 376px);
  grid-template-rows: minmax(0, 1fr);
  gap: var(--gap);
}

.oo-graph {
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.oo-graph-head {
  height: auto;
  min-height: 46px;
  padding: 8px 14px;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
}

.oo-title-wrap {
  display: inline-flex;
  align-items: baseline;
  gap: 10px;
  margin-inline-end: auto;
  min-width: 0;
}

.oo-search {
  width: 220px;
  min-width: 170px;
}

.oo-toolbar {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.oo-layer-group {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}

.oo-layer-btn,
.oo-action-btn {
  min-inline-size: 28px;
  min-block-size: 26px;
  padding: 0 9px;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  border: 1px solid var(--g5);
  border-radius: var(--radius);
  background: var(--g1);
  color: var(--text-2);
  font: inherit;
  font-size: var(--font-caption);
  cursor: pointer;
}

.oo-layer-btn[aria-pressed='true'] {
  background: var(--brand-bg);
  color: var(--brand-chip-text, var(--brand));
  border-color: color-mix(in srgb, var(--brand) 42%, var(--g5));
  font-weight: 600;
}

.oo-layer-num {
  font-size: 11px;
  opacity: 0.82;
}

.oo-toolbar-sep {
  inline-size: 0;
  block-size: 16px;
  border-inline-start: 1px solid var(--g5);
  margin-inline: 2px;
}

.oo-layer-btn:focus-visible,
.oo-action-btn:focus-visible,
.oo-row:focus-visible,
.oo-rrow:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 2px;
}

@media (hover: hover) {
  .oo-layer-btn:hover,
  .oo-action-btn:hover {
    border-color: var(--brand);
    color: var(--text-1);
  }
  .oo-row:hover,
  .oo-rrow:hover {
    background: var(--g2);
  }
}

@media (prefers-reduced-motion: no-preference) {
  .oo-layer-btn,
  .oo-action-btn {
    transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
  }
}

@media (pointer: coarse) {
  .oo-layer-btn,
  .oo-action-btn {
    min-inline-size: 36px;
    min-block-size: 34px;
  }
}

.oo-canvas {
  flex: 1;
  min-height: 0;
  position: relative;
}

.oo-legend-bar {
  flex: none;
  min-height: 36px;
  padding: 6px 14px;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 16px;
  border-top: var(--border);
  background: var(--g1);
}

.oo-legend-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.oo-lg-bar {
  inline-size: 4px;
  block-size: 12px;
  border-radius: 2px;
  background: var(--brand);
}

.oo-lg-dot {
  inline-size: 8px;
  block-size: 8px;
  border-radius: 50%;
}

.oo-lg-dot.ok {
  background: var(--success);
}

.oo-lg-dot.warn {
  background: var(--warning);
}

.oo-lg-line {
  inline-size: 16px;
  block-size: 0;
}

.oo-lg-line.solid {
  border-block-start: 2px solid var(--g8);
}

.oo-lg-line.dash {
  border-block-start: 1.5px dashed var(--g7);
}

/* ── 抽屉内维护记录样式 ── */
.oo-hist {
  flex: 1;
  min-height: 0;
  display: flex;
  align-items: center;
  justify-content: center;
}

.oo-side {
  flex: 1;
  min-width: 0;
  width: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.oo-side-content {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.oo-side-head {
  min-width: 0;
  gap: 8px;
  height: auto;
  min-height: 44px;
}

.oo-pills {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.oo-pill {
  height: 28px;
  padding: 0 10px;
  border: 1px solid transparent;
  border-radius: var(--radius);
  background: transparent;
  color: var(--text-2);
  font: inherit;
  font-size: var(--font-caption);
  cursor: pointer;
}

.oo-pill.sm {
  height: 24px;
  padding: 0 8px;
}

.oo-pill.on {
  color: var(--brand-chip-text, var(--brand));
  background: var(--brand-bg);
  border-color: color-mix(in srgb, var(--brand) 30%, transparent);
  font-weight: 500;
}

.oo-side-toolbar {
  flex: none;
  min-height: 44px;
  padding: 8px 12px;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  border-bottom: var(--border);
}

.oo-list {
  flex: 1;
  min-height: 0;
  overflow: hidden;
}

.oo-row,
.oo-rrow {
  width: 100%;
  border: 0;
  border-bottom: 1px solid var(--g4);
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  display: flex;
  flex-direction: column;
  align-items: stretch;
  justify-content: center;
  gap: 4px;
  height: 64px;
  box-sizing: border-box;
  padding: 8px 12px;
  cursor: pointer;
  min-width: 0;
}

.oo-row-main {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.oo-row-meta {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto auto;
  align-items: center;
  column-gap: 12px;
  min-width: 0;
}

.oo-kind,
.oo-ver {
  flex: none;
  white-space: nowrap;
}

.oo-title,
.oo-note {
  flex: 1;
}

.oo-time {
  white-space: nowrap;
}

.oo-ell {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}

.oo-st {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
}

.oo-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  flex: none;
}

.c-3 > .oo-dot {
  background: var(--g7);
}

.oo-pager {
  padding: 8px 16px;
  border-top: var(--border);
  flex: none;
}

.oo-release-list {
  flex: 1;
  min-height: 0;
  overflow: auto;
}

.oo-rrow .oo-row-meta {
  grid-template-columns: minmax(0, 1fr) auto;
}

.oo-rrow:last-child {
  border-bottom: none;
}

@media (max-width: 960px) {
  .oo-main {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: minmax(320px, 1fr) minmax(240px, 42%);
  }
}

@media (forced-colors: active) {
  .oo-layer-btn[aria-pressed='true'] {
    outline: 2px solid Highlight;
    color: ButtonText;
  }
}
</style>
