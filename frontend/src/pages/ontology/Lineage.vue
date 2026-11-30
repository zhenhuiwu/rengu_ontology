<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import type { Graph } from '@antv/x6';
import GraphCanvas from '@/components/GraphCanvas.vue';
import AppPagination from '@/components/AppPagination.vue';
import { fitGraphContent, relationshipRoutes } from '@/components/graphEdges';
import { layoutGraph, relationshipColor } from '@/components/graphLayout';
import { currentApiContext } from '@/api/http';
import { fetchLineage, fetchRuntimeLineage, fetchRuntimeRecords, type LineageGraph, type RuntimeKind, type RuntimeRoot, type RuntimeRecord } from '@/api/lineage';
import { chrome, GRAY } from '@/theme';
import { flowStates } from './parts/automationPlan';

const props = defineProps<{ runtimeRoot?: RuntimeRoot }>();
const mode = ref('current'), runtimeKind = ref<RuntimeKind>('automation'), runtimeId = ref('');
const runtime = computed(() => !!props.runtimeRoot || mode.value === 'runtime');
const kinds: Record<string, string> = { source: '来源字段', source_observation: '来源水位', object: '对象', interface: '共享接口', property: '属性', metric: '指标', condition: '业务条件', rule: '规则', action: '动作', parameter: '参数', endpoint: '外部接口', external: '外部系统', query: '问数运行', function: '计算函数', function_job: '函数任务', automation: '流程运行', step: '步骤', event: '事件', delivery: '投递', source_run: '同步运行', external_write_call: '外部写入调用', external_query_call: '回执查询调用', receipt: '外部回执' };
const edgeNames: Record<string, string> = { maps: '来源映射', contains: '定义归属', relates: '对象关联', implements: '实现接口', reads: '读取引用', aggregates: '对象聚合', writes: '写入属性', triggers: '触发动作', dispatches: '外部调用', belongs: '接口归属', request: '请求字段映射', observed: '运行关联', steps: '步骤归属', calculates: '指标执行', delivers: '实际投递', write_call: '写入调用记录', query_call: '状态查询记录', calls_system: '调用系统', records_receipt: '保留回执' };
const EVIDENCE_LABELS: Record<string, string> = {
  'objects.properties': '对象定义包含业务属性',
  'properties.source': '属性来源字段映射',
  'properties.source_column': '数据表字段映射',
  'source.view_definition': '外部视图来源定义',
  'metrics.baseObject': '指标归属基础对象',
  'metrics.formula': '指标计算公式引用',
  'metrics.formula.metricVersion': '派生指标版本引用',
  'metrics.defaultFilter': '指标默认过滤条件',
  'metrics.timeField': '指标时间字段配置',
  'rules.expr': '规则判断表达式',
  'rules.conds': '规则触发条件',
  'rules.conds.metric': '规则引用指标',
  'rules.conds.metricVer': '规则指标版本约束',
  'rules.conds.field': '规则引用对象属性',
  'rules.actionTypeId': '规则触发执行动作',
  'rules.autoStage.actionTypeId': '规则自动编排动作',
  'rules.autoStage.mapping': '规则自动编排参数映射',
  'actions.conds.expr': '动作前置条件校验',
  'actions.writeback.edits': '动作执行写回属性',
  'actions.writeback.sources': '动作写回值来源',
  'actions.sysId': '动作绑定外部系统',
  'actions.httpEndpointId': '调用外部系统接口',
  'actions.params': '动作输入参数定义',
  'actions.httpMapping.request.object': '请求映射对象属性',
  'actions.httpMapping.request.params': '请求映射动作参数',
  'external.http_endpoints': '外部系统声明接口',
  'source_write_binding.actions.fields': '源库受控写回字段映射',
  'source_write_binding.key_column': '源库受控写回主键映射',
  'persisted dataSources watermark': '已记录数据源同步水位',
  'external_mirror_run.id = observed mirrorRunId': '关联镜像同步批次记录',
  'qa_turn.sql_text real relation after completed query': '问数实际读取的数据表',
  'automation_step_run.run_id': '自动化流程步骤运行记录',
  'retained fixed metric execution': '固化留存的指标计算结果',
  'writeback_call.action_run_id': '动作触发的外部调用记录',
  'writeback_call.sys_id = ext_system.id': '外部系统实际调用记录',
  'action_run.ext_ref': '外部系统执行回执',
  'event_delivery.event_id': '事件实际投递记录',
};
const evidenceLabel = (raw?: string) => (raw ? (EVIDENCE_LABELS[raw] ?? raw) : '');
const cleanRawPath = (name: string) =>
  name
    .replace(/\bpublic\./gi, '')
    .replace(/(?:rg_gov|ont_m)_\d+_[a-z0-9_]+\./gi, '受控存储.')
    .replace(/(?:rg_gov|ont_m)_\d+_[a-z0-9_]+/gi, '受控存储')
    .replace(/\bfield_[0-9a-f]{6,}\b/gi, '托管字段');
const statusLabel: Record<string, string> = { ...flowStates, running: '执行中', succeeded: '成功', failed: '失败', unknown: '结果未知', done: '已完成', pending: '待执行', skipped: '已跳过', full: '完整', partial: '部分数据', confirmation: '待确认', waiting: '等待中', read: '已读取', observed: '已记录', queued: '排队中', submitting: '提交中', cancel_requested: '取消待确认', cancelled: '已取消', claimed: '执行中', not_sent: '未发起调用', query_completed: '查询完成', query_failed: '查询失败', query_unknown: '查询结果未知' };
const data = ref<LineageGraph>(), error = ref(''), loading = ref(false);
const focus = ref(''), selected = ref(''), selectedEdge = ref(''), depth = ref(3);
const records = ref<RuntimeRecord[]>([]), selectedRecord = ref<RuntimeRecord>();
const recordsPage = ref(1), recordsTotal = ref(0), recordsKw = ref(''), recordsLoading = ref(false), recordsError = ref('');
const recordsSearch = ref('');
const recordsUnavailable = computed(() => !!(currentApiContext().ver || currentApiContext().previewAs));
const runtimeEmpty = computed(() => recordsUnavailable.value ? '当前模式无法浏览运行记录' : recordsError.value ? '运行记录读取失败，请重试' : records.value.length ? '选择一条运行记录查看血缘' : recordsKw.value ? `未找到匹配的${kinds[runtimeKind.value]}` : `暂无${kinds[runtimeKind.value]}记录`);
const shortTime = (at?: string) => (at ? at.replace(/^\d{4}-/, '').replace('T', ' ').slice(0, 11) : '');
const recordLabel = (item: RuntimeRecord) => item.name;
const selectedRecordTitle = computed(() => {
  const item = selectedRecord.value;
  return item ? `${item.name} · ${statusLabel[item.status] ?? item.status}${item.at ? ` · ${item.at}` : ''}` : undefined;
});
const recordOptions = computed(() => records.value.map(item => ({ value: item.runId, label: recordLabel(item), record: item })));
const pickerValue = computed(() => selectedRecord.value ? { value: selectedRecord.value.runId, label: recordLabel(selectedRecord.value) } : undefined);
let graph: Graph | undefined, controller: AbortController | undefined, generation = 0, mounted = true;
let recordsController: AbortController | undefined, recordsGeneration = 0, searchTimer: ReturnType<typeof setTimeout> | undefined;
const context = () => JSON.stringify(currentApiContext());
function clearGraph() {
  generation++; controller?.abort(); loading.value = false;
  data.value = undefined; focus.value = ''; selected.value = ''; selectedEdge.value = ''; error.value = '';
}
async function load() {
  const seq = ++generation, key = context();
  controller?.abort(); controller = new AbortController();
  data.value = undefined; focus.value = ''; selected.value = ''; selectedEdge.value = ''; error.value = ''; loading.value = true;
  try {
    const root = props.runtimeRoot ?? { kind: runtimeKind.value, runId: runtimeId.value.trim() };
    if (runtime.value && !root.runId) { loading.value = false; return; }
    const result = runtime.value ? await fetchRuntimeLineage(root, controller.signal) : await fetchLineage(controller.signal);
    if (!mounted || seq !== generation || key !== context()) return;
    data.value = result;
    focus.value = result.root ?? result.nodes.find(n => n.kind === 'object')?.id ?? result.nodes[0]?.id ?? '';
  } catch (e) {
    if (mounted && seq === generation && key === context() && (e as Error).name !== 'AbortError') error.value = e instanceof Error ? e.message : '血缘加载失败';
  } finally { if (mounted && seq === generation && key === context()) loading.value = false; }
}
async function loadRecords(autoSelect = false) {
  if (props.runtimeRoot || !runtime.value || recordsUnavailable.value) return;
  const seq = ++recordsGeneration, key = context(), kind = runtimeKind.value;
  recordsController?.abort(); recordsController = new AbortController();
  records.value = []; recordsError.value = ''; recordsLoading.value = true;
  try {
    const result = await fetchRuntimeRecords(kind, recordsKw.value, recordsPage.value, recordsController.signal);
    if (!mounted || seq !== recordsGeneration || key !== context()) return;
    records.value = result.items; recordsTotal.value = result.total;
    if (autoSelect && !runtimeId.value && result.items[0]) selectRecord(result.items[0].runId);
  } catch (e) {
    if (mounted && seq === recordsGeneration && key === context() && (e as Error).name !== 'AbortError') {
      records.value = []; recordsTotal.value = 0;
      recordsError.value = e instanceof Error ? e.message : '运行记录加载失败';
    }
  } finally { if (mounted && seq === recordsGeneration && key === context()) recordsLoading.value = false; }
}
function selectRecord(id: string) {
  const record = records.value.find(item => item.runId === id && item.kind === runtimeKind.value);
  if (!record) return;
  selectedRecord.value = record; runtimeId.value = record.runId; recordsSearch.value = ''; void load();
}
function searchRecords(kw: string) {
  recordsSearch.value = kw;
  clearTimeout(searchTimer); recordsGeneration++; recordsController?.abort();
  records.value = []; recordsTotal.value = 0; recordsLoading.value = true; recordsError.value = '';
  searchTimer = setTimeout(() => {
    recordsKw.value = kw.trim(); recordsPage.value = 1; void loadRecords();
  }, 250);
}
function changeRecordsPage(page: number) { recordsPage.value = page; void loadRecords(); }
function resetScope() {
  clearTimeout(searchTimer); recordsGeneration++; recordsController?.abort();
  clearGraph(); runtimeId.value = ''; selectedRecord.value = undefined; records.value = [];
  recordsTotal.value = 0; recordsKw.value = ''; recordsSearch.value = ''; recordsLoading.value = false; recordsError.value = '';
  recordsPage.value = 1;
  if (props.runtimeRoot || !runtime.value) void load();
  else if (recordsUnavailable.value) recordsError.value = '历史版本或预览模式暂不支持浏览运行记录，请切回当前版本。';
  else void loadRecords(true);
}
function refresh() {
  if (runtime.value && !props.runtimeRoot && !runtimeId.value) void loadRecords(true);
  else void load();
}
watch(() => JSON.stringify([context(), props.runtimeRoot, mode.value, runtimeKind.value]), resetScope, { immediate: true, flush: 'sync' });
onBeforeUnmount(() => { mounted = false; clearTimeout(searchTimer); recordsGeneration++; recordsController?.abort(); generation++; controller?.abort(); graph = undefined; });
const sourceSemanticMap = computed(() => {
  const out = new Map<string, { fullName: string; circleLabel: string }>();
  if (!data.value) return out;
  const nodeMap = new Map(data.value.nodes.map((n) => [n.id, n]));
  const propOwner = new Map<string, string>();
  for (const e of data.value.edges) {
    if (e.kind === 'contains') {
      const src = nodeMap.get(e.source);
      if (src?.kind === 'object') propOwner.set(e.target, src.name);
    }
  }
  for (const n of data.value.nodes) {
    if (n.kind !== 'source') continue;
    const mapEdge = data.value.edges.find((e) => e.source === n.id && e.kind === 'maps');
    const propNode = mapEdge ? nodeMap.get(mapEdge.target) : undefined;
    const ownerName = propNode ? propOwner.get(propNode.id) : undefined;
    const parts = n.code.split('.');
    const rawCol = parts[parts.length - 1] ?? '';
    const rawTbl = parts[parts.length - 2] ?? '';
    const isManagedTbl = /^(?:rg_gov|ont_m)_\d+_/i.test(rawTbl);
    const isHashedCol = /^field_[0-9a-f]{6,}$/i.test(rawCol);
    const colDisplay = (isManagedTbl || isHashedCol) && propNode ? propNode.name : (isHashedCol ? '托管字段' : rawCol);
    const tblDisplay = isManagedTbl ? (ownerName ? `${ownerName}受控存储` : '受控存储') : rawTbl;
    out.set(n.id, {
      fullName: isManagedTbl
        ? `平台受控存储 · ${ownerName ? `${ownerName}.` : ''}${colDisplay}`
        : `${tblDisplay ? `${tblDisplay}.` : ''}${colDisplay}`,
      circleLabel: `${colDisplay}\n${isManagedTbl ? '受控存储' : tblDisplay}`,
    });
  }
  return out;
});
const displayNodeName = (n?: { id: string; kind: string; name: string }) => {
  if (!n) return '';
  if (n.kind === 'source' && !runtime.value) {
    const sem = sourceSemanticMap.value.get(n.id);
    if (sem) return sem.fullName;
  }
  return cleanRawPath(n.name);
};
const cleanNodeName = (name: string) => cleanRawPath(name);
const options = computed(() => {
  const byKind = new Map<string, { value: string; label: string }[]>();
  for (const n of data.value?.nodes ?? []) {
    const group = kinds[n.kind] ?? n.kind;
    const list = byKind.get(group) ?? [];
    list.push({ value: n.id, label: displayNodeName(n) });
    byKind.set(group, list);
  }
  return [...byKind.entries()].map(([label, items]) => ({ label, options: items }));
});
const focusTitle = computed(() => {
  const node = data.value?.nodes.find(n => n.id === focus.value);
  return node ? `${kinds[node.kind] ?? node.kind} · ${displayNodeName(node)}` : undefined;
});
const groups = computed(() => [...new Set(data.value?.nodes.map(n => kinds[n.kind] ?? n.kind) ?? [])].sort());
const visible = computed(() => {
  if (!data.value || !focus.value) return { nodes: [], edges: [] };
  const ids = new Set([focus.value]);
  for (let level = 0; level < depth.value; level++) {
    const next = new Set(ids);
    for (const edge of data.value.edges) if (ids.has(edge.source) || ids.has(edge.target)) { next.add(edge.source); next.add(edge.target); }
    if (next.size === ids.size) break;
    next.forEach(id => ids.add(id));
  }
  return { nodes: data.value.nodes.filter(n => ids.has(n.id)), edges: data.value.edges.filter(e => ids.has(e.source) && ids.has(e.target)) };
});
const current = computed(() => data.value?.nodes.find(n => n.id === selected.value));
const currentEdge = computed(() => data.value?.edges.find(e => e.id === selectedEdge.value));
const relationships = computed(() => visible.value.edges.map(e => ({ id: e.id, from: e.source, to: e.target, name: edgeNames[e.kind] ?? e.kind })));
const related = computed(() => data.value?.edges.filter(e => e.source === selected.value || e.target === selected.value) ?? []);
const unresolved = computed(() => data.value?.unresolved.filter(i => i.node === selected.value) ?? []);
const nameOf = (id: string) => displayNodeName(data.value?.nodes.find(n => n.id === id));
function choose(id: string) { focus.value = id; selected.value = id; selectedEdge.value = ''; }
function fit() {
  if (graph?.getNodes().length) fitGraphContent(graph);
}
function highlight(hoverId?: string) {
  if (!graph) return;
  const id = hoverId ?? selected.value;
  const edges = visible.value.edges.filter(e => id ? e.source === id || e.target === id : e.id === selectedEdge.value);
  const ids = new Set([id, ...edges.flatMap(e => [e.source, e.target])]);
  const focused = !!id || !!selectedEdge.value;
  graph.batchUpdate('relationship-focus', () => {
    for (const node of graph!.getNodes()) {
      const active = !focused || ids.has(node.id);
      node.attr('body/opacity', active ? 1 : 0.2); node.attr('label/opacity', active ? 1 : 0.25);
      node.attr('body/strokeWidth', node.id === id ? 3 : 1.5);
    }
    for (const edge of graph!.getEdges()) {
      const active = !focused || edges.some(e => e.id === edge.id);
      edge.attr('line/opacity', active ? 1 : 0.12);
      edge.attr('line/strokeWidth', focused && active ? 1.8 : 1);
      edge.attr('line/stroke', focused && active ? GRAY.g10 : (GRAY.g8 ?? GRAY.g7));
      const label = edge.getLabelAt(0);
      const opacity = active ? 1 : 0.18;
      if (label) edge.setLabelAt(0, { ...label, attrs: { ...label.attrs,
        label: { ...label.attrs?.label, opacity }, body: { ...label.attrs?.body, opacity },
      } });
    }
  });
}
function draw() {
  if (!graph) return;
  const g = graph, positions = layoutGraph(visible.value.nodes, relationships.value);
  const routes = relationshipRoutes(visible.value.nodes.map(n => ({ id: n.id, ...positions.get(n.id)! })), relationships.value);
  const nodes = visible.value.nodes.map(n => {
      const sem = n.kind === 'source' && !runtime.value ? sourceSemanticMap.value.get(n.id) : undefined;
      const sourcePath = n.code.split('.');
      const rawTable = sourcePath[sourcePath.length - 2] ?? '';
      const tableCaption = /^(?:rg_gov|ont_m)_\d+_/i.test(rawTable) ? '受控存储' : rawTable;
      const rawStatus = n.status ? ((typeof statusLabel !== 'undefined' ? statusLabel[n.status] : undefined) ?? n.status) : '';
      const isFailed = n.status === 'failed' || n.status === 'query_failed';
      const isUnknown = n.status === 'unknown' || n.status === 'query_unknown';
      const statePrefix = isFailed ? '✕ ' : isUnknown ? '? ' : '';
      const label = sem ? sem.circleLabel : (n.kind === 'source' && !runtime.value ? `${sourcePath[sourcePath.length - 1]}\n${tableCaption}` : `${displayNodeName(n)}${rawStatus ? `\n${statePrefix}${rawStatus}` : ''}`);
      return { id: n.id, shape: 'circle', ...positions.get(n.id)!, zIndex: 1, label,
        attrs: {
          body: { fill: relationshipColor(kinds[n.kind] ?? n.kind, chrome.value === 'navy', groups.value), stroke: isFailed ? 'var(--error)' : isUnknown ? 'var(--warning)' : (GRAY.g8 ?? GRAY.g7), strokeWidth: isFailed || isUnknown ? 2 : 1.5, strokeDasharray: isFailed ? '4 2' : isUnknown ? '2 2' : '', cursor: 'grab' },
          label: { fill: GRAY.g10, fontSize: 14, fontWeight: 600, title: displayNodeName(n), textWrap: { width: 58, height: 54, ellipsis: true, breakWord: true }, cursor: 'grab' },
        } };
  });
  const edges = relationships.value.flatMap(e => {
      const route = routes.get(e.id);
      if (!route) return [];
      return [{ id: e.id, ...route, zIndex: 0, relationship: true,
        attrs: { line: { title: e.name, stroke: GRAY.g8 ?? GRAY.g7, strokeWidth: 1, targetMarker: { name: 'classic', width: 7, height: 6 }, cursor: 'pointer' }, wrap: { strokeWidth: 14, cursor: 'pointer' } },
        labels: [{ position: route.labelPosition, attrs: { label: { text: e.name, title: e.name, fontSize: 14, fill: GRAY.g9, cursor: 'pointer' }, body: { fill: GRAY.g2, stroke: GRAY.g2, strokeWidth: 6, rx: 2, ry: 2, cursor: 'pointer' } } }],
      }];
  });
  // Reset cancels pending same-ID jobs and removes old views before rendering the replacement.
  g.fromJSON({ nodes, edges });
  highlight();
  fit();
  const firstNode = g.getNodes()[0];
  requestAnimationFrame(() => {
    if (graph === g && g.getNodes()[0] === firstNode) fit();
  });
}
function ready(value: Graph) {
  graph = value;
  graph.options.interacting = { nodeMovable: true, edgeMovable: false, edgeLabelMovable: false, magnetConnectable: false };
  graph.on('node:click', ({ node }) => { selected.value = node.id; selectedEdge.value = ''; highlight(); });
  graph.on('edge:click', ({ edge }) => { selected.value = ''; selectedEdge.value = edge.id; highlight(); });
  graph.on('blank:click', () => { selected.value = ''; selectedEdge.value = ''; highlight(); });
  graph.on('node:mouseenter', ({ node }) => { if (!selected.value && !selectedEdge.value) highlight(node.id); });
  graph.on('node:mouseleave', () => highlight());
  graph.on('node:change:position', () => {
    if (!graph) return;
    const routes = relationshipRoutes(graph.getNodes().map(node => ({ id: node.id, ...node.getBBox() })), relationships.value);
    graph.batchUpdate('relationship-drag', () => {
      for (const edge of graph!.getEdges()) {
        const vertices = routes.get(edge.id)?.vertices ?? [];
        if (JSON.stringify(vertices) !== JSON.stringify(edge.getVertices())) edge.setVertices(vertices);
      }
    });
  });
  graph.on('resize', fit);
  draw();
}
watch([visible, chrome], draw);
</script>

<template>
  <section class="lineage">
    <a-alert v-if="error || recordsError" :message="error || recordsError" type="error" show-icon><template #action><a-button v-if="recordsError && !recordsUnavailable" size="small" @click="loadRecords(!runtimeId)">重试</a-button></template></a-alert>
    <div class="lineage-tools">
      <template v-if="!runtimeRoot">
        <a-radio-group v-model:value="mode" button-style="solid"><a-radio-button value="current">定义血缘</a-radio-button><a-radio-button value="runtime">运行血缘</a-radio-button></a-radio-group>
        <template v-if="runtime">
          <a-select v-model:value="runtimeKind" aria-label="运行类型" class="lineage-runtime-kind" :options="['automation','function','function_job','action','event','rule','query'].map(value => ({value,label:kinds[value]}))" />
          <a-select :value="pickerValue" :search-value="recordsSearch" label-in-value show-search :virtual="false" :filter-option="false" :options="recordOptions" :loading="recordsLoading" :disabled="recordsUnavailable" :dropdown-match-select-width="280" :list-height="200" :title="selectedRecordTitle" class="lineage-record-picker" aria-label="选择运行记录" placeholder="选择运行记录" @search="searchRecords" @change="selectRecord($event.value)">
            <template #option="{ record }"><div class="lineage-record-option" :title="`${record.name} (${record.runId})`"><div class="lineage-record-row"><strong class="lineage-record-name">{{ record.name }}</strong><span class="lineage-record-meta">{{ statusLabel[record.status] ?? record.status }}</span></div><small v-if="record.at" class="lineage-record-time">{{ shortTime(record.at) }}</small></div></template>
            <template #notFoundContent><span class="t-12 c-3">{{ recordsLoading ? '正在读取运行记录' : recordsError ? '运行记录读取失败' : recordsKw ? `未找到匹配的${kinds[runtimeKind]}` : `暂无${kinds[runtimeKind]}记录` }}</span></template>
            <template #dropdownRender="{ menuNode }"><component :is="menuNode" /><div v-if="recordsTotal > 10" class="lineage-record-pages" @mousedown.prevent><AppPagination :page="recordsPage" :size="10" :total="recordsTotal" :empty="false" variant="simple" unit="次运行" @update:page="changeRecordsPage" /></div></template>
          </a-select>
        </template>
        <span class="lineage-divider" aria-hidden="true" />
      </template>
      <label for="lineage-focus" class="lineage-label">节点</label>
      <a-select id="lineage-focus" :value="focus || undefined" show-search option-filter-prop="label" :options="options" :loading="loading" :dropdown-match-select-width="280" :list-height="200" :title="focusTitle" placeholder="选择节点" class="lineage-select" @change="choose(String($event))" />
      <a-select id="lineage-depth" v-model:value="depth" aria-label="关联深度" title="关联深度" class="lineage-depth" :options="[1,2,3,6].map(value => ({ value, label: `深度 ${value} 层` }))" />
      <a-button class="lineage-refresh" :loading="loading || recordsLoading" :disabled="runtime && !runtimeRoot && recordsUnavailable" @click="refresh">重新读取</a-button>
    </div>
    <div class="lineage-body" :aria-busy="loading">
      <div class="lineage-graph">
        <div class="lineage-canvas"><GraphCanvas relationship @ready="ready"><template #empty><span v-if="!visible.nodes.length">{{ loading ? (runtime ? '正在读取运行血缘' : '正在读取可见定义') : recordsLoading ? '正在读取运行记录' : runtime && !runtimeRoot && !runtimeId ? runtimeEmpty : '当前没有可展示的血缘' }}</span></template></GraphCanvas></div>
        <div class="lineage-legend"><span v-for="group in groups" :key="group" class="t-12 c-2"><i aria-hidden="true" :style="{ background: relationshipColor(group, chrome === 'navy', groups) }" />{{ group }}</span></div>
      </div>
      <aside class="lineage-detail">
        <template v-if="currentEdge">
          <div class="t-12 c-3">依赖关系</div><h2 class="t-16 fw-600">{{ edgeNames[currentEdge.kind] ?? currentEdge.kind }}</h2>
          <a-button type="link" class="lineage-link" @click="choose(currentEdge.source)">{{ nameOf(currentEdge.source) }}</a-button>
          <div class="t-12 c-3 lineage-direction">↓</div>
          <a-button type="link" class="lineage-link" @click="choose(currentEdge.target)">{{ nameOf(currentEdge.target) }}</a-button>
          <h3 class="t-14 fw-600">依据</h3><div class="t-12 c-3">{{ evidenceLabel(currentEdge.evidence) }}</div>
        </template>
        <template v-else-if="current">
          <div class="t-12 c-3">{{ kinds[current.kind] ?? current.kind }}</div>
          <h2 class="t-16 fw-600">{{ displayNodeName(current) }}</h2>
          <template v-if="runtime"><p v-if="current.status">{{ statusLabel[current.status] ?? current.status }}<span v-if="current.at"> · {{ current.at }}</span></p><pre v-if="current.detail && Object.keys(current.detail).length" class="t-12 lineage-runtime-detail">{{ JSON.stringify(current.detail, null, 2) }}</pre></template>
          <h3 class="t-14 fw-600">上下游与依据</h3>
          <div v-for="edge in related" :key="edge.id" class="lineage-reference">
            <div class="t-12 c-3">{{ edgeNames[edge.kind] ?? edge.kind }} · {{ edge.target === selected ? '上游' : '下游' }}</div>
            <a-button type="link" class="lineage-link" @click="choose(edge.source === selected ? edge.target : edge.source)">{{ nameOf(edge.source === selected ? edge.target : edge.source) }}</a-button>
            <div class="t-12 c-3">{{ evidenceLabel(edge.evidence) }}</div>
          </div>
          <p v-if="!related.length" class="t-12 c-3">没有可见的显式上下游引用。</p>
          <a-alert v-for="issue in unresolved" :key="issue.location" :message="issue.reason" :description="evidenceLabel(issue.location)" type="warning" show-icon class="lineage-issue" />
        </template>
        <p v-else class="t-14 c-3">未选择节点</p>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.lineage { flex: 1; min-height: 0; min-width: 0; display: flex; flex-direction: column; gap: var(--gap); }
.lineage-tools { flex: none; min-width: 0; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.lineage-divider { width: 1px; height: 16px; background: var(--g5); flex: none; margin: 0 2px; }
.lineage-label { font-size: var(--fs-12); color: var(--g8); flex: none; }
.lineage-runtime-kind { width: 108px; flex: none; }
.lineage-record-picker { width: 210px; max-width: 100%; flex: none; }
.lineage-record-option { display: flex; flex-direction: column; gap: 2px; padding: 2px 0; min-width: 0; }
.lineage-record-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-width: 0; }
.lineage-record-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: var(--fs-14); font-weight: var(--fw-strong); color: var(--g10); }
.lineage-record-meta, .lineage-record-time { flex: none; font-size: var(--fs-12); color: var(--g8); }
.lineage-record-pages { padding: 0 12px; border-top: var(--border); }
.lineage-detail h2 { margin: 0 0 var(--space-2); font-size: var(--font-section); line-height: 22px; min-width: 0; overflow-wrap: break-word; text-wrap: balance; }
.lineage-select { width: 200px; max-width: 100%; flex: none; }
.lineage-depth { width: 96px; flex: none; }
.lineage-refresh { margin-left: auto; flex: none; }
.lineage-body { flex: 1; min-height: 0; min-width: 0; display: grid; grid-template-columns: minmax(0, 1fr) clamp(280px, 24vw, 360px); grid-template-rows: minmax(0, 1fr); border: var(--border); border-radius: var(--radius); overflow: hidden; }
.lineage-graph { min-width: 0; min-height: 0; display: flex; flex-direction: column; }
.lineage-canvas { flex: 1; min-width: 0; min-height: 0; position: relative; }
.lineage-legend { flex: none; min-height: 48px; padding: 8px 16px; display: flex; align-items: center; flex-wrap: wrap; gap: 8px 16px; border-top: var(--border); background: var(--g1); }
.lineage-legend > span { display: inline-flex; align-items: center; gap: 6px; }
.lineage-legend i { width: 10px; height: 10px; border: 1px solid var(--g8); border-radius: 50%; }
.lineage-detail { min-height: 0; min-width: 0; padding: 16px; overflow: auto; border-left: var(--border); background: var(--g1); overflow-wrap: anywhere; }
.lineage-direction { margin: 12px 0; }
.lineage-detail h3 { margin: var(--space-4) 0 var(--space-3); font-size: var(--font-section); line-height: 22px; }
.lineage-reference { margin-bottom: 16px; }
.lineage-link { padding: 0; height: auto; white-space: normal; text-align: left; }
.lineage-issue { margin-top: 12px; }
.lineage-runtime-detail { white-space:pre-wrap; overflow-wrap:anywhere; padding:12px; background:var(--g2); border:var(--border); border-radius:4px; }
@media (max-width: 820px) { .lineage-body { grid-template-columns: minmax(0, 1fr); grid-template-rows: minmax(0, 1fr) minmax(160px, 35%); } .lineage-detail { border-left: 0; border-top: var(--border); } }
</style>
