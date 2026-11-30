<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue';
import { BellOutlined, EllipsisOutlined, PlusOutlined } from '@ant-design/icons-vue';
import { Empty } from 'ant-design-vue';
import type { Graph } from '@antv/x6';
import { currentApiContext, isApiError } from '@/api/http';
import { dynamicApi } from '@/api/dynamic';
import { exploreSearch } from '@/api/qaObjects';
import type { ScenarioResult } from '@/api/scenarios';
import {
  expandInstanceGraph, findInstancePath, readInstanceAlerts,
  type GraphAlertGroup, type GraphEdge, type GraphExpansion, type GraphInstanceNode, type GraphInstanceRef, type GraphPath,
} from '@/api/instanceGraph';
import GraphCanvas from '@/components/GraphCanvas.vue';
import { fitGraphContent, relationshipRoutes } from '@/components/graphEdges';
import { usePolling } from '@/composables/usePolling';
import { useReadonly } from '@/composables/useReadonly';
import { readPublishedTypes, type TypeBrief } from '@/pages/objects/objMeta';
import WorkshopObjectSelect from '@/pages/qa/pages/WorkshopObjectSelect.vue';
import { useAppStore } from '@/stores/app';
import { FONT_FAMILY, FONT_SIZES, FONT_WEIGHTS, GRAY, chrome, statusColors } from '@/theme';
import InstanceGraphNodeAction from './InstanceGraphNodeAction.vue';
import { instanceDepths, instanceKey } from './instanceGraphLayout';

const props = withDefaults(defineProps<{ open: boolean; initialObjectType?: string; initialSeeds?: GraphInstanceRef[]; initialHops?: number; zIndex?: number }>(), { zIndex: 1040 });
const emit = defineEmits<{ close: [roots?: GraphInstanceRef[], hops?: number] }>();
const { readonly } = useReadonly();
const app = useAppStore();
const canExecute = computed(() => !readonly.value && dynamicApi.isReal()
  && (app.workspace?.role === 'owner' || app.workspace?.functionPermissions?.['action-center'] === 'manage'));
const apiContext = computed(() => JSON.stringify(currentApiContext()));
const selectedType = ref<string>(), candidateIds = ref<string[]>([]);
const types = shallowRef<TypeBrief[]>([]), catalogIssue = ref(''), emptyReason = ref('');
const hops = ref(props.initialHops ?? 1), pathHops = ref(6);
const hopOptions = [1, 2, 3].map(value => ({ value, label: `${value} 跳` }));
const pathHopOptions = [1, 2, 3, 4, 5, 6].map(value => ({ value, label: `${value} 跳` }));
const nodes = shallowRef<GraphInstanceNode[]>([]), edges = shallowRef<GraphEdge[]>([]);
const roots = new Set<string>();
const nodeIndex = computed(() => new Map(nodes.value.map(node => [instanceKey(node), node])));
const selected = ref<string[]>([]), active = ref<string>();
const activeNode = computed(() => active.value ? nodeIndex.value.get(active.value) : undefined);
const endpointOptions = computed(() => nodes.value.map(node => ({ value: instanceKey(node), label: `${node.label} · ${node.objectName}${node.label !== node.objectId ? ` · ${node.objectId}` : ''}` })));
const pathSource = ref<string>(), pathTarget = ref<string>();
const foundPath = shallowRef<GraphPath>();
const impact = shallowRef<{ nodes: Set<string>; edges: Set<string> }>();
const busy = ref(false), issue = ref(''), notices = ref<string[]>([]);
const alerts = shallowRef(new Map<string, GraphAlertGroup>());
const alertsAvailable = ref<boolean>(), alertsIssue = ref('');
const activeAlerts = computed(() => active.value ? alerts.value.get(active.value) : undefined);
const stage = ref<HTMLElement>(), menuElement = ref<HTMLElement>();
const menu = ref<{ key: string; x: number; y: number }>();
const menuNode = computed(() => menu.value ? nodeIndex.value.get(menu.value.key) : undefined);
const nodeAction = shallowRef<{ node: GraphInstanceNode; mode: 'execute' | 'simulate' }>();
let graph: Graph | undefined;
let work: AbortController | undefined, alertsWork: AbortController | undefined;
let lastSeeds: GraphInstanceRef[] | null = null;
let catalog: Promise<TypeBrief[]>;
let edgeFrame: number | undefined;
const canvasLimit = 300, edgeLimit = 1_200;
const width = 186, height = 62;

function batch<T>(items: T[], size: number) {
  return Array.from({ length: Math.ceil(items.length / size) }, (_, index) => items.slice(index * size, (index + 1) * size));
}

function merge(result: GraphExpansion, required = new Set<string>(), exactPath = false) {
  const mergedNodes = new Map(nodeIndex.value);
  const returned = new Set(result.nodes.map(instanceKey));
  const reserve = [...required].filter(key => !mergedNodes.has(key) && !returned.has(key)).length;
  const prioritized = [...result.nodes].sort((a, b) => Number(required.has(instanceKey(b))) - Number(required.has(instanceKey(a))));
  let limited = false;
  for (const node of prioritized) {
    const key = instanceKey(node);
    if (mergedNodes.has(key) || mergedNodes.size < canvasLimit - reserve) mergedNodes.set(key, node);
    else limited = true;
  }
  const mergedEdges = new Map(edges.value.map(edge => [edge.id, edge]));
  for (const edge of result.edges) {
    if (!mergedNodes.has(instanceKey(edge.source)) || !mergedNodes.has(instanceKey(edge.target))) limited = true;
    else if (mergedEdges.has(edge.id) || mergedEdges.size < edgeLimit) mergedEdges.set(edge.id, edge);
    else limited = true;
  }
  const reasons = result.issues.map(item => item.message);
  if (!result.complete && !reasons.length) reasons.push('部分关联仍待展开');
  if (limited) reasons.push(`画布最多显示 ${canvasLimit} 个实例及 ${edgeLimit} 条关系，移除部分实例后可继续查看。`);
  notices.value = [...new Set([...notices.value, ...reasons])];
  if (limited && exactPath) return false;
  if (!result.nodes.length && !result.edges.length) return true;
  nodes.value = [...mergedNodes.values()];
  edges.value = [...mergedEdges.values()];
  updateCanvas();
  return true;
}

function reference(node: GraphInstanceRef) {
  return { objectType: node.objectType, objectId: node.objectId };
}

function startWork() {
  work?.abort();
  work = new AbortController();
  busy.value = true;
  issue.value = '';
  notices.value = [];
  return work;
}

async function startingInstance(type: string | undefined, signal: AbortSignal) {
  const candidates = type ? [type] : (await catalog).map(item => item.id);
  let hasSource = false, readIssue = '';
  for (const objectType of candidates) {
    if (signal.aborted) return;
    try {
      const page = await exploreSearch(objectType, { page: 1, size: 1, withFacets: false }, signal);
      if (signal.aborted) return;
      hasSource ||= page.bound;
      if (page.items.length) {
        const ref = { objectType, objectId: page.items[0].id };
        const result = await expandInstanceGraph([ref], hops.value, signal);
        if (signal.aborted) return;
        if (!result.nodes.length) {
          readIssue ||= result.issues.map(item => item.message).join(' · ');
          continue;
        }
        selectedType.value = objectType;
        return { ref, result };
      }
    } catch (error) {
      if (signal.aborted) return;
      if (type || (isApiError(error) && error.status === 401)) throw error;
      readIssue ||= error instanceof Error ? error.message : '部分对象来源读取失败';
    }
  }
  if (!signal.aborted) {
    emptyReason.value = readIssue || (!candidates.length ? '当前没有可选的已发布对象类型'
      : !hasSource ? '对象类型尚未接入数据'
      : currentApiContext().ver ? '此版本在当前范围内没有可见实例' : '当前范围内没有可见实例');
  }
}

async function expand(input: GraphInstanceRef[] | null, addRoots = false) {
  if (input?.length === 0 || busy.value) return;
  const request = startWork(), wasEmpty = nodes.value.length === 0;
  if (wasEmpty) lastSeeds = input;
  emptyReason.value = '';
  try {
    const starting = input ? undefined : await startingInstance(selectedType.value, request.signal);
    const seeds = input ?? (starting ? [starting.ref] : []);
    if (request.signal.aborted || !seeds.length) return;
    const required = new Set(addRoots ? seeds.map(instanceKey) : []);
    if (nodeIndex.value.size + [...required].filter(key => !nodeIndex.value.has(key)).length > canvasLimit) {
      issue.value = `画布最多显示 ${canvasLimit} 个实例，请减少本次选择或先从画布移除部分实例。`;
      return;
    }
    for (const refs of batch(seeds, 50)) {
      const result = starting?.result ?? await expandInstanceGraph(refs.map(reference), hops.value, request.signal);
      if (request.signal.aborted) return;
      if (addRoots) for (const node of refs) roots.add(instanceKey(node));
      merge(result, required);
      for (const node of refs) required.delete(instanceKey(node));
    }
    if (wasEmpty && nodes.value.length) {
      const root = seeds.map(instanceKey).find(key => nodeIndex.value.has(key));
      if (root) select(root);
      if (graph) fitGraphContent(graph, 42);
    } else if (!nodes.value.length) {
      emptyReason.value = notices.value[0] || '所选实例在当前范围内不可见';
    }
  } catch (error) {
    if (!request.signal.aborted) issue.value = error instanceof Error ? error.message : '无法展开实例关系';
  } finally {
    if (!request.signal.aborted) {
      busy.value = false;
      void refreshAlerts(true);
    }
  }
}

function addCandidates() {
  const type = selectedType.value;
  if (!type || !candidateIds.value.length || busy.value) return;
  const candidates = candidateIds.value.map(objectId => ({ objectType: type, objectId }));
  void expand(candidates, true);
}

function chooseType(type: string) {
  selectedType.value = type;
  candidateIds.value = [];
  if (!nodes.value.length) {
    work?.abort();
    busy.value = false;
    void expand(null, true);
  }
}

function loadTypes() {
  const context = apiContext.value;
  catalogIssue.value = '';
  catalog = readPublishedTypes();
  void catalog.then(rows => {
    if (apiContext.value === context) types.value = rows;
  }).catch(error => {
    if (apiContext.value === context) catalogIssue.value = error instanceof Error ? error.message : '无法读取对象类型';
  });
}

function retry() {
  if (catalogIssue.value) loadTypes();
  void expand(lastSeeds, true);
}

function close() {
  emit('close', nodes.value.filter(node => roots.has(instanceKey(node))).map(reference), hops.value);
}

function expandSelection() {
  void expand(selected.value.flatMap(key => {
    const node = nodeIndex.value.get(key);
    return node ? [node] : [];
  }));
}

async function trace() {
  const from = pathSource.value ? nodeIndex.value.get(pathSource.value) : undefined;
  const to = pathTarget.value ? nodeIndex.value.get(pathTarget.value) : undefined;
  if (!from || !to || busy.value) return;
  foundPath.value = undefined;
  const request = startWork();
  try {
    const result = await findInstancePath(reference(from), reference(to), pathHops.value, request.signal);
    if (request.signal.aborted) return;
    const pathNodes = new Set(result.path?.nodes.map(instanceKey));
    const pathEdges = new Set(result.path?.edges ?? []);
    if (!merge({ ...result, nodes: result.nodes.filter(node => pathNodes.has(instanceKey(node))),
      edges: result.edges.filter(edge => pathEdges.has(edge.id)) }, pathNodes, true)) return;
    foundPath.value = result;
    const boxes = graph?.getNodes().filter(node => pathNodes.has(String(node.id))).map(node => node.getBBox()) ?? [];
    if (boxes.length) graph?.zoomToRect(boxes.reduce((region, box) => region.union(box)), { padding: 42, maxScale: 1.15 });
  } catch (error) {
    if (!request.signal.aborted) issue.value = error instanceof Error ? error.message : '无法计算实例关系链路';
  } finally {
    if (!request.signal.aborted) {
      busy.value = false;
      void refreshAlerts(true);
    }
  }
}

const pathSummary = computed(() => {
  const result = foundPath.value;
  if (!result) return '';
  if (!result.found) return result.complete ? `在 ${pathHops.value} 跳内没有可见链路` : '部分关系未能读取，尚不能确认是否有链路';
  const count = result.path?.edges.length ?? 0;
  return result.shortestProven ? `最短关系链路 · ${count} 跳` : `已找到 ${count} 跳链路，暂未证实最短`;
});

async function refreshAlerts(force = false) {
  if (!props.open || !nodes.value.length || document.hidden) return;
  if (!force && (alertsWork || alertsAvailable.value === false)) return;
  alertsWork?.abort();
  const request = new AbortController();
  alertsWork = request;
  try {
    const result = await readInstanceAlerts(nodes.value.map(reference), request.signal);
    if (request.signal.aborted) return;
    alertsAvailable.value = result.available;
    alerts.value = new Map(result.available ? result.alerts.flatMap(item => {
      const key = instanceKey(item);
      return nodeIndex.value.has(key) ? [[key, item] as const] : [];
    }) : []);
    alertsIssue.value = result.available && !result.complete ? '部分实例的告警未刷新' : '';
  } catch (error) {
    if (request.signal.aborted) return;
    if (isApiError(error) && [401, 403].includes(error.status)) {
      alerts.value = new Map();
      alertsAvailable.value = false;
    }
    alertsIssue.value = error instanceof Error ? error.message : '告警更新失败';
  } finally {
    if (alertsWork === request) alertsWork = undefined;
  }
}

function select(key: string, multiple = false) {
  active.value = key;
  selected.value = multiple ? (selected.value.includes(key) ? selected.value.filter(id => id !== key) : [...selected.value, key]) : [key];
}

function openMenu(key: string, clientX: number, clientY: number) {
  const bounds = stage.value?.getBoundingClientRect();
  if (!nodeIndex.value.has(key) || !bounds) return;
  active.value = key;
  menu.value = {
    key,
    x: Math.max(8, Math.min(clientX - bounds.left, bounds.width - 164)),
    y: Math.max(8, Math.min(clientY - bounds.top, bounds.height - 244)),
  };
  void nextTick(() => menuElement.value?.querySelector<HTMLButtonElement>('button')?.focus());
}

function openNodeOptions(node: GraphInstanceNode) {
  const bounds = stage.value?.getBoundingClientRect();
  if (bounds) openMenu(instanceKey(node), bounds.left + 12, bounds.top + 12);
}

function removeNode(key: string) {
  menu.value = undefined;
  nodes.value = nodes.value.filter(node => instanceKey(node) !== key);
  edges.value = edges.value.filter(edge => instanceKey(edge.source) !== key && instanceKey(edge.target) !== key);
  roots.delete(key);
  selected.value = selected.value.filter(id => id !== key);
  if (active.value === key) active.value = undefined;
  if (pathSource.value === key) pathSource.value = undefined;
  if (pathTarget.value === key) pathTarget.value = undefined;
  if (foundPath.value?.path?.nodes.some(node => instanceKey(node) === key)) foundPath.value = undefined;
  if (impact.value) impact.value = { nodes: new Set([...impact.value.nodes].filter(id => id !== key)),
    edges: new Set(edges.value.filter(edge => impact.value?.edges.has(edge.id)).map(edge => edge.id)) };
  alerts.value = new Map([...alerts.value].filter(([id]) => id !== key));
  updateCanvas();
}

function nodeCommand(command: 'expand' | 'source' | 'target' | 'execute' | 'simulate' | 'remove') {
  const node = menuNode.value;
  menu.value = undefined;
  if (!node) return;
  const key = instanceKey(node);
  if (command === 'expand') void expand([node]);
  else if (command === 'remove') removeNode(key);
  else if (command === 'source') pathSource.value = key;
  else if (command === 'target') pathTarget.value = key;
  else nodeAction.value = { node, mode: command };
}

function markImpact(result: ScenarioResult) {
  const affected = new Set(result.changes.map(instanceKey));
  const relationEdges = new Set<string>();
  for (const change of result.relations ?? []) {
    if (!('fromType' in change) || typeof change.fromType !== 'string' || !('toType' in change) || typeof change.toType !== 'string') continue;
    const from = instanceKey({ objectType: change.fromType, objectId: change.fromObjectId });
    const to = instanceKey({ objectType: change.toType, objectId: change.toObjectId });
    affected.add(from);
    affected.add(to);
    for (const edge of edges.value) if (edge.relationId === change.relationId && instanceKey(edge.source) === from && instanceKey(edge.target) === to) relationEdges.add(edge.id);
  }
  impact.value = { nodes: new Set([...affected].filter(id => nodeIndex.value.has(id))), edges: relationEdges };
}

function edgeRoutes(g: Graph) {
  return relationshipRoutes(g.getNodes().map(node => ({ id: String(node.id), ...node.getBBox() })),
    edges.value.map(edge => ({ id: `edge:${edge.id}`, from: instanceKey(edge.source), to: instanceKey(edge.target) })));
}

function shortened(value: string, length: number) {
  return value.length > length ? `${value.slice(0, length - 1)}…` : value;
}

function updateCanvas() {
  if (!graph) return;
  const g = graph;
  const levels = instanceDepths(nodes.value, edges.value, roots);
  g.batchUpdate('instances', () => {
    g.removeCells(g.getEdges());
    g.removeCells(g.getNodes().filter(node => !nodeIndex.value.has(String(node.id))));
    const occupied = g.getNodes().map(node => node.getBBox());
    for (const node of nodes.value) {
      const id = instanceKey(node);
      if (g.getCellById(id)) continue;
      const x = 36 + (levels.get(id) ?? 0) * 284;
      let y = 40;
      while (occupied.some(box => x < box.x + box.width + 12 && x + width + 12 > box.x && y < box.y + box.height + 12 && y + height + 12 > box.y)) y += 98;
      const cell = g.addNode({ id, x, y, width, height, zIndex: 2,
        markup: [{ tagName: 'rect', selector: 'body' }, { tagName: 'text', selector: 'name' }, { tagName: 'text', selector: 'kind' }, { tagName: 'circle', selector: 'signal' }],
        attrs: { body: { width, height, rx: 8, ry: 8, cursor: 'grab' },
          name: { refX: 0, refY: 0, x: 13, y: 22, textAnchor: 'start', textVerticalAnchor: 'middle', fontFamily: FONT_FAMILY, fontSize: FONT_SIZES.body, fontWeight: FONT_WEIGHTS.strong, pointerEvents: 'none' },
          kind: { refX: 0, refY: 0, x: 13, y: 44, textAnchor: 'start', textVerticalAnchor: 'middle', fontFamily: FONT_FAMILY, fontSize: FONT_SIZES.aux, pointerEvents: 'none' },
          signal: { cx: width - 13, cy: 16, r: 4, pointerEvents: 'none' },
        },
      });
      occupied.push(cell.getBBox());
    }
    const routes = edgeRoutes(g);
    for (const edge of edges.value) {
      const id = `edge:${edge.id}`, route = routes.get(id);
      if (!route) continue;
      g.addEdge({ ...route, id, relationship: true, zIndex: 1,
        attrs: { line: { targetMarker: { name: 'block', width: 8, height: 6 } } },
        labels: [{ position: route.labelPosition, attrs: { label: { text: shortened(edge.label, 14), fontFamily: FONT_FAMILY, fontSize: FONT_SIZES.aux } } }],
      });
    }
    paint();
  });
}

function paint() {
  if (!graph) return;
  const path = foundPath.value?.path;
  const pathNodes = new Set(path?.nodes.map(instanceKey)), pathEdges = new Set(path?.edges ?? []);
  const selection = new Set(selected.value);
  for (const cell of graph.getNodes()) {
    const id = String(cell.id), node = nodeIndex.value.get(id);
    if (!node) continue;
    const chosen = selection.has(id) || active.value === id, onPath = pathNodes.has(id);
    const affected = impact.value?.nodes.has(id) === true;
    const alert = alerts.value.get(id);
    cell.setAttrs({
      body: { fill: chosen || onPath ? GRAY.brandBg : GRAY.g1, stroke: affected && !onPath ? statusColors.warning : chosen || onPath ? GRAY.brand : GRAY.g6,
        strokeWidth: chosen || onPath || affected ? 2 : 1, strokeDasharray: affected && !onPath ? '5 3' : 'none',
        opacity: path && !onPath && !chosen && !affected ? 0.65 : 1 },
      name: { text: shortened(node.label, 12), fill: GRAY.g10 },
      kind: { text: shortened(node.objectName, 13), fill: GRAY.g8 },
      signal: { fill: alert?.count ? statusColors.warning : 'none' },
    });
  }
  for (const cell of graph.getEdges()) {
    const id = String(cell.id).slice(5), onPath = pathEdges.has(id);
    const affected = impact.value?.edges.has(id) === true;
    cell.setAttrs({ line: { stroke: onPath ? GRAY.brand : affected ? statusColors.warning : GRAY.g7,
      strokeWidth: onPath || affected ? 3 : 1.4, strokeDasharray: affected && !onPath ? '5 3' : 'none', opacity: path && !onPath && !affected ? 0.32 : 1 } });
    const label = cell.getLabelAt(0);
    if (label) cell.setLabelAt(0, { ...label, attrs: { ...label.attrs,
      label: { ...label.attrs?.label, fill: onPath ? GRAY.brandText : affected ? statusColors.warning : GRAY.g8, opacity: path && !onPath && !affected ? 0.5 : 1 },
      body: { fill: GRAY.g3, stroke: 'none' },
    } });
  }
}

function ready(g: Graph) {
  graph = g;
  g.drawBackground({ color: GRAY.g3 });
  g.options.interacting = { nodeMovable: true, edgeMovable: false, edgeLabelMovable: false, magnetConnectable: false };
  g.on('node:click', ({ node, e }) => { menu.value = undefined; select(String(node.id), e.metaKey || e.ctrlKey); });
  g.on('node:contextmenu', ({ node, e }) => { e.preventDefault(); openMenu(String(node.id), e.clientX, e.clientY); });
  g.on('blank:click', () => { menu.value = undefined; });
  g.on('blank:contextmenu', ({ e }) => { e.preventDefault(); menu.value = undefined; });
  g.on('node:change:position', () => {
    if (edgeFrame !== undefined) return;
    edgeFrame = requestAnimationFrame(() => {
      edgeFrame = undefined;
      if (graph !== g) return;
      const routes = edgeRoutes(g);
      for (const edge of g.getEdges()) {
        const vertices = routes.get(String(edge.id))?.vertices ?? [];
        if (JSON.stringify(vertices) !== JSON.stringify(edge.getVertices())) edge.setVertices(vertices);
      }
    });
  });
  updateCanvas();
  if (nodes.value.length) fitGraphContent(g, 42);
}

function reset() {
  work?.abort();
  alertsWork?.abort();
  busy.value = false;
  nodes.value = []; edges.value = []; selected.value = []; candidateIds.value = []; roots.clear();
  active.value = undefined; menu.value = undefined; nodeAction.value = undefined;
  impact.value = undefined;
  pathSource.value = undefined; pathTarget.value = undefined; foundPath.value = undefined;
  issue.value = ''; notices.value = []; alertsIssue.value = ''; alertsAvailable.value = undefined;
  alerts.value = new Map();
  updateCanvas();
}

watch([pathSource, pathTarget, pathHops], () => { foundPath.value = undefined; });
watch([active, selected, alerts, foundPath, impact], paint);
watch(chrome, async () => { await nextTick(); graph?.drawBackground({ color: GRAY.g3 }); paint(); });
watch([() => props.open, apiContext], ([open, scope], previous) => {
  reset();
  types.value = []; catalogIssue.value = ''; emptyReason.value = '';
  if (!open) { graph = undefined; return; }
  if (previous?.[0] && previous[1] !== scope) return;
  loadTypes();
  selectedType.value = props.initialObjectType || props.initialSeeds?.[0]?.objectType;
  void expand(props.initialSeeds?.length ? props.initialSeeds : null, true);
}, { immediate: true });
usePolling(
  () => refreshAlerts(),
  {
    intervalMs: 15_000,
    enabled: () => Boolean(props.open && nodes.value.length > 0 && alertsAvailable.value !== false),
    resetKey: () => `${props.open}:${apiContext.value}`,
  },
);
onBeforeUnmount(() => {
  work?.abort(); alertsWork?.abort();
  if (edgeFrame !== undefined) cancelAnimationFrame(edgeFrame);
  graph = undefined;
});
</script>

<template>
  <a-drawer :open="open" title="实例图谱" width="100%" :z-index="zIndex" :push="false"
    :body-style="{ padding: 0, overflow: 'hidden' }" @close="close">
    <div v-if="open" class="instance-workspace">
      <header class="instance-tools">
        <div class="instance-search">
          <a-select :value="selectedType" :options="types" :field-names="{ value: 'id', label: 'name' }"
            show-search option-filter-prop="name" placeholder="选择对象类型" aria-label="对象类型"
            :disabled="busy && !!nodes.length" @change="chooseType" />
          <WorkshopObjectSelect :value="candidateIds" :object-type="selectedType" multiple :disabled="busy"
            :placeholder="selectedType ? '选择实例' : '先选择对象类型'"
            aria-label="选择真实对象实例" @update:value="candidateIds = Array.isArray($event) ? $event : []" />
          <a-button type="primary" :loading="busy" :disabled="!candidateIds.length" @click="addCandidates"><PlusOutlined /> 添加实例</a-button>
        </div>
        <div class="instance-expand">
          <a-segmented v-model:value="hops" :options="hopOptions" :disabled="busy" aria-label="展开跳数" />
          <a-button :disabled="!selected.length || busy" @click="expandSelection">展开所选<span v-if="selected.length">（{{ selected.length }}）</span></a-button>
        </div>
      </header>
      <div class="instance-body">
        <main ref="stage" class="instance-stage" aria-label="实例关系画布" @keydown.esc.stop="menu = undefined">
          <GraphCanvas relationship @ready="ready">
            <template #empty><a-empty v-if="!nodes.length" :image="Empty.PRESENTED_IMAGE_SIMPLE"
              :description="busy ? '正在读取实例' : issue || emptyReason || '选择实例开始探索'" /></template>
          </GraphCanvas>
          <div v-if="menu && menuNode" ref="menuElement" class="instance-menu" :style="{ left: `${menu.x}px`, top: `${menu.y}px` }" aria-label="实例操作">
            <button type="button" :disabled="busy" @click="nodeCommand('expand')">展开关联</button>
            <button type="button" :disabled="busy" @click="nodeCommand('source')">设为链路起点</button>
            <button type="button" :disabled="busy" @click="nodeCommand('target')">设为链路终点</button>
            <button type="button" :disabled="!canExecute" :title="!dynamicApi.isReal() ? '动作中心尚未启用真实接口' : undefined"
              @click="nodeCommand('execute')">执行动作</button>
            <button type="button" @click="nodeCommand('simulate')">沙盘推演</button>
            <button type="button" :disabled="busy" @click="nodeCommand('remove')">从画布移除</button>
          </div>
        </main>
        <aside class="instance-details" aria-label="实例与关系链路">
          <section class="instance-side-section" aria-labelledby="instance-path-title">
            <h3 id="instance-path-title">最短关系链路</h3>
            <a-select v-model:value="pathSource" :options="endpointOptions" :disabled="busy" show-search allow-clear option-filter-prop="label" placeholder="选择起点" aria-label="链路起点" />
            <a-select v-model:value="pathTarget" :options="endpointOptions" :disabled="busy" show-search allow-clear option-filter-prop="label" placeholder="选择终点" aria-label="链路终点" />
            <div class="instance-expand instance-path-tools">
              <a-select v-model:value="pathHops" :options="pathHopOptions" :disabled="busy" aria-label="链路最大跳数" />
              <a-button :disabled="!pathSource || !pathTarget || pathSource === pathTarget || busy" @click="trace">查找链路</a-button>
              <a-button v-if="foundPath" type="text" @click="foundPath = undefined">清除</a-button>
            </div>
            <p v-if="pathSummary" class="instance-status" role="status">{{ pathSummary }}</p>
          </section>
          <section v-if="nodes.length" class="instance-side-section" aria-labelledby="instance-nodes-title">
            <h3 id="instance-nodes-title">画布实例 <small>{{ nodes.length }}</small></h3>
            <ul class="instance-list">
              <li v-for="node in nodes" :key="instanceKey(node)" :class="{ 'is-active': active === instanceKey(node) }">
                <a-checkbox :checked="selected.includes(instanceKey(node))" :aria-label="`选择 ${node.label}`" @change="select(instanceKey(node), true)" />
                <button class="instance-link" type="button" @click="select(instanceKey(node))"><strong>{{ node.label }}</strong><small>{{ node.objectName }}</small></button>
                <span v-if="alerts.get(instanceKey(node))?.count" class="instance-warning" :title="`${alerts.get(instanceKey(node))?.count} 条未关闭告警`"><BellOutlined /> {{ alerts.get(instanceKey(node))?.count }}</span>
                <a-button type="text" size="small" :aria-label="`${node.label} 的操作`" @click="openNodeOptions(node)"><EllipsisOutlined /></a-button>
              </li>
            </ul>
          </section>
          <section v-if="activeNode && (alertsAvailable || alertsIssue)" class="instance-side-section" aria-labelledby="instance-alerts-title">
            <h3 id="instance-alerts-title">{{ activeNode.label }}的告警</h3>
            <p v-if="alertsIssue" class="instance-warning" role="status">{{ alertsIssue }}</p>
            <ul v-if="activeAlerts?.alerts.length" class="instance-alerts">
              <li v-for="alert in activeAlerts.alerts" :key="alert.id">
                <router-link :to="{ path: '/use/ops/alerts', query: { alert: alert.id, ontology: currentApiContext().ontologyId, previewAs: currentApiContext().previewAs ?? undefined } }"
                  @click="emit('close')">{{ alert.title }}</router-link>
                <small>{{ alert.level }} · {{ alert.status }}</small>
              </li>
            </ul>
            <p v-else-if="!alertsIssue" class="instance-status">暂无未关闭告警</p>
          </section>
          <div v-if="impact && (impact.nodes.size || impact.edges.size)" class="instance-side-section instance-impact" role="status">
            <span>推演影响 · {{ impact.nodes.size }} 个实例 · {{ impact.edges.size }} 条关系</span>
            <a-button type="text" size="small" @click="impact = undefined">清除</a-button>
          </div>
          <section v-if="catalogIssue || issue || notices.length || (!nodes.length && emptyReason)" class="instance-side-section instance-warning" aria-label="关系读取状态" role="status">
            <p v-if="catalogIssue">{{ catalogIssue }}</p>
            <p v-if="issue && nodes.length">{{ issue }}</p>
            <p v-for="notice in notices.filter(text => text !== emptyReason)" :key="notice">{{ notice }}</p>
            <a-button v-if="!nodes.length && !busy" size="small" @click="retry">重新读取</a-button>
          </section>
        </aside>
      </div>
    </div>
  </a-drawer>
  <InstanceGraphNodeAction v-if="nodeAction" :node="nodeAction.node" :mode="nodeAction.mode" :readonly="readonly" :z-index="zIndex + 10"
    @close="nodeAction = undefined" @settled="refreshAlerts(true)" @simulated="markImpact" />
</template>

<style scoped>
.instance-workspace{height:100%;display:flex;flex-direction:column;overflow:hidden;background:var(--surface-canvas)}
.instance-tools,.instance-expand{display:flex;align-items:center;gap:var(--space-2)}
.instance-tools{justify-content:space-between;flex-wrap:wrap;padding:var(--space-3) var(--space-4);border-bottom:var(--border);background:var(--surface-panel)}
.instance-search{display:grid;grid-template-columns:minmax(138px,192px) minmax(168px,340px) auto;align-items:start;gap:var(--space-2);max-width:100%;flex:1}
.instance-search :deep(.ant-select){width:100%}
.instance-body{min-height:0;flex:1;display:grid;grid-template-columns:minmax(0,1fr) minmax(250px,300px)}
.instance-stage{position:relative;min-width:0;min-height:0;background:var(--surface-canvas)}
.instance-details{background:var(--surface-panel);border-left:var(--border);min-width:0;overflow:auto}
.instance-side-section{display:grid;gap:var(--space-2);padding:var(--space-3) var(--space-4);border-bottom:var(--border)}
.instance-side-section h3{font-size:var(--font-body);margin:0;color:var(--text-1);font-weight:var(--fw-strong);overflow-wrap:anywhere}
.instance-side-section h3 small,.instance-status{color:var(--text-3);font-size:var(--font-caption);margin:0}
.instance-path-tools{flex-wrap:wrap}
.instance-list,.instance-alerts{list-style:none;padding:0;margin:0}
.instance-list{max-height:42vh;overflow:auto;display:grid;gap:var(--space-1)}
.instance-list li{display:flex;align-items:center;gap:var(--space-1);padding:var(--space-1);border-radius:var(--radius-control)}
.instance-list li.is-active{background:var(--brand-bg)}
.instance-link{border:0;background:transparent;min-width:0;flex:1;text-align:start;padding:var(--space-1);color:var(--text-1);font:inherit;cursor:pointer}
.instance-link strong,.instance-link small{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.instance-link small,.instance-alerts small{color:var(--text-3);font-size:var(--font-caption)}
.instance-alerts li{padding-block:var(--space-1);overflow-wrap:anywhere}
.instance-alerts small{display:block}
.instance-warning{color:var(--warning);font-size:var(--font-caption)}
.instance-warning p{margin:0}
.instance-impact{display:flex;align-items:center;justify-content:space-between;color:var(--warning);font-size:var(--font-caption)}
.instance-menu{position:absolute;z-index:3;display:grid;min-width:156px;padding:var(--space-1);background:var(--surface-panel);border:var(--border);border-radius:var(--radius-control);box-shadow:var(--card-shadow)}
.instance-menu button{border:0;border-radius:var(--radius-control);background:transparent;text-align:start;padding:var(--space-1) var(--space-3);font:inherit;color:var(--text-1);cursor:pointer}
.instance-menu button:hover,.instance-menu button:focus-visible,.instance-link:focus-visible{background:var(--brand-bg);outline:1px solid var(--brand)}
.instance-menu button:disabled{color:var(--text-3);cursor:not-allowed}
@media(max-width:760px){.instance-search{grid-template-columns:minmax(105px,1fr) minmax(118px,1.2fr) auto}.instance-body{grid-template-columns:1fr;grid-template-rows:minmax(190px,1fr) minmax(140px,38%)}.instance-details{border-left:0;border-top:var(--border)}}
</style>
