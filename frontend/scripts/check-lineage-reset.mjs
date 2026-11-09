// Exercise installed X6 scheduler/queue and actual Lineage/Overview drawing with in-memory views.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';
import * as vue from 'vue';

function evaluate(source, deps = {}, globals = {}) {
  const exports = {};
  const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, experimentalDecorators: true } }).outputText;
  runInNewContext(js, { exports, ...globals, require: key => { assert.ok(key in deps, key); return deps[key]; } });
  return exports;
}
const x6 = file => readFileSync(new URL(`../node_modules/@antv/x6/src/renderer/${file}.ts`, import.meta.url), 'utf8');
let frame = 0;
const frames = new Map();
const window = { requestAnimationFrame: fn => { frames.set(++frame, fn); return frame; }, cancelAnimationFrame: id => frames.delete(id) };
const queueModule = evaluate(x6('queueJob'), {}, { window });
const { Scheduler } = evaluate(x6('scheduler'), {
  '../common': { Disposable: class {}, disposable: () => () => {} },
  '../constants': { FLAG_INSERT: 1, FLAG_REMOVE: 2 },
  '../view': {}, './queueJob': queueModule,
});
function fixture() {
  let cells = [];
  const mounted = new Set();
  const scheduler = Object.create(Scheduler.prototype);
  const model = { getCells: () => cells, getConnectedEdges: () => [] };
  scheduler.graph = { model, options: { async: true }, trigger() {} };
  scheduler.views = {}; scheduler.willRemoveViews = {}; scheduler.queue = new queueModule.JobQueue();
  scheduler.removeZPivots = () => {};
  scheduler.createCellView = cell => ({ cell, getBootstrapFlag: () => 1, hasAction: () => false, remove() { mounted.delete(this); } });
  scheduler.renderViewInArea = view => { mounted.add(view); scheduler.views[view.cell.id].state = 1; };
  const makeCells = data => [...data.nodes.map(n => ({ ...n, isNode: () => true, isEdge: () => false })), ...data.edges.map(e => ({ ...e, isNode: () => false, isEdge: () => true }))];
  const graph = {
    fromJSON(data) { const previous = cells; cells = makeCells(data); scheduler.onModelReseted({ options: {}, previous }); },
    oldReplace(data) { scheduler.removeViews(cells); cells = makeCells(data); scheduler.renderViews(cells); },
    clearCells() { scheduler.removeViews(cells); cells = []; },
    getNodes: () => cells.filter(cell => cell.isNode()),
  };
  return { graph, mounted, scheduler, flush: () => scheduler.queue.flushJobsSync() };
}
const source = readFileSync(new URL('../src/pages/ontology/Lineage.vue', import.meta.url), 'utf8');
const { descriptor, errors } = parse(source);
assert.equal(errors.length, 0);
compileScript(descriptor, { id: 'lineage-reset' });
assert.equal(compileTemplate({ source: descriptor.template.content, filename: 'Lineage.vue', id: 'lineage-reset' }).errors.length, 0);
const tree = ts.createSourceFile('Lineage.ts', descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
const draw = tree.statements.find(node => ts.isFunctionDeclaration(node) && node.name.text === 'draw').getText(tree);
const metadata = count => ({ nodes: Array.from({ length: count }, (_, i) => ({ id: `n${i}`, name: `Node ${i}`, code: `table.column${i}`, kind: i ? 'property' : 'source' })), edges: Array.from({ length: count - 1 }, (_, i) => ({ id: `e${i}`, from: `n${i}`, to: `n${i + 1}`, name: 'reads' })) });
const before = fixture();
before.graph.fromJSON(metadata(15)); before.flush();
before.graph.oldReplace(metadata(11)); before.flush();
assert.ok(before.mounted.size > 21, 'Installed async scheduler must reproduce stale same-ID views');

const after = fixture();
const visible = { value: metadata(15) }, relationships = { value: visible.value.edges };
const drawFrames = [];
const flushDrawFrames = () => { for (const callback of drawFrames.splice(0)) callback(); };
let highlights = 0, fits = 0;
const page = evaluate(`${draw}\nexport { draw };`, {}, {
  graph: after.graph, visible, relationships, groups: { value: [] }, kinds: {}, runtime: { value: false }, chrome: { value: 'navy' }, GRAY: {},
  layoutGraph: nodes => new Map(nodes.map((n, i) => [n.id, { x: i * 80, y: 0, width: 72, height: 72 }])),
  relationshipRoutes: (nodes, edges) => new Map(edges.map(e => [e.id, { source: e.from, target: e.to, labelPosition: 0.5 }])),
  relationshipColor: () => 'blue', highlight: () => highlights++, fit: () => fits++,
  requestAnimationFrame: callback => drawFrames.push(callback),
});
function verify(count, target = after) {
  assert.equal([...target.mounted].filter(v => v.cell.isNode()).length, count);
  assert.equal([...target.mounted].filter(v => v.cell.isEdge()).length, count - 1);
  assert.equal(new Set([...target.mounted].map(v => v.cell.id)).size, count * 2 - 1);
  assert.equal(Object.keys(target.scheduler.willRemoveViews).length, 0);
}
for (const count of [15, 11, 15, 5]) {
  visible.value = metadata(count); relationships.value = visible.value.edges;
  page.draw(); after.flush(); verify(count); flushDrawFrames();
}
// Rapid focus changes before the renderer flushes must cancel all obsolete pending views too.
for (const count of [15, 11, 5]) {
  visible.value = metadata(count); relationships.value = visible.value.edges; page.draw();
}
after.flush(); verify(5);
flushDrawFrames();
assert.equal(highlights, 7); assert.equal(fits, 12, 'only the current drawing gets its deferred label fit');
const node = after.scheduler.views.n0.view.cell;
assert.equal(node.label, 'column0\ntable');
assert.equal(node.attrs.label.fontSize, 14);
assert.equal(after.scheduler.views.e0.view.cell.attrs.line.targetMarker.name, 'classic');

const overviewSource = readFileSync(new URL('../src/pages/ontology/OntologyOverview.vue', import.meta.url), 'utf8');
const overviewSfc = parse(overviewSource);
assert.equal(overviewSfc.errors.length, 0);
compileScript(overviewSfc.descriptor, { id: 'overview-reset' });
assert.equal(compileTemplate({ source: overviewSfc.descriptor.template.content, filename: 'OntologyOverview.vue', id: 'overview-reset' }).errors.length, 0);
const overviewTree = ts.createSourceFile('Overview.ts', overviewSfc.descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
const addCells = overviewTree.statements.find(n => ts.isFunctionDeclaration(n) && n.name.text === 'addCells').getText(overviewTree);
const themeWatch = overviewTree.statements.find(n => ts.isExpressionStatement(n) && n.getText(overviewTree).startsWith('watch(chrome,')).getText(overviewTree);
// The single remaining clear is the intentional loading boundary, before async reads.
assert.equal((overviewSource.match(/\.clearCells\(/g) ?? []).length, 1);
const overview = fixture(), graphData = { value: metadata(15) }, chrome = { value: 'navy' };
let onTheme, overviewFocus = 0;
const overviewPage = evaluate(`${addCells}\n${themeWatch}\nexport { addCells };`, {}, {
  graphData, graphRef: overview.graph, live: { value: true }, failedByType: new Set(), graphGroups: { value: [] }, chrome, GRAY: {}, STATUS: {},
  layoutGraph: nodes => new Map(nodes.map((n, i) => [n.id, { x: i * 80, y: 0, width: 72, height: 72 }])),
  relationshipRoutes: (nodes, edges) => new Map(edges.map(e => [e.id, { source: e.from, target: e.to, labelPosition: 0.5 }])),
  relationshipColor: (group, navy) => navy ? 'navy-fill' : 'light-fill', focusGraph: () => overviewFocus++,
  requestAnimationFrame: window.requestAnimationFrame, fitGraphContent() {}, watch: (source, callback) => { assert.equal(source, chrome); onTheme = callback; },
});
overviewPage.addCells(overview.graph); overview.flush(); verify(15, overview);
for (const theme of ['light', 'navy', 'light']) { chrome.value = theme; onTheme(); }
overview.flush(); verify(15, overview);
assert.equal(overview.scheduler.views.n0.view.cell.attrs.body.fill, 'light-fill');
assert.equal(overview.scheduler.views.n0.view.cell.x, 0);
assert.equal(overview.scheduler.views.n1.view.cell.x, 80);
assert.equal(overview.scheduler.views.e0.view.cell.attrs.line.targetMarker.name, 'classic');
assert.equal(overviewFocus, 4);
overview.graph.clearCells();
graphData.value = metadata(11); overviewPage.addCells(overview.graph); overview.flush(); verify(11, overview);

// Both actual page focus functions must update the label model, retaining text and placement.
for (const [pageTree, functionName] of [[tree, 'highlight'], [overviewTree, 'focusGraph']]) {
  const relations = [{ id: 'e0', from: 'a', to: 'b', source: 'a', target: 'b' }, { id: 'e1', from: 'c', to: 'd', source: 'c', target: 'd' }];
  const edges = relations.map(relation => ({ id: relation.id, attrs: {},
    label: { position: { distance: 0.4, offset: -18 }, attrs: { label: { text: relation.id, fill: 'caption' }, body: { fill: 'background' } } },
    attr(path, value) { this.attrs[path] = value; }, getLabelAt() { return this.label; },
    setLabelAt(index, value) { assert.equal(index, 0); this.label = value; },
  }));
  const nodes = ['a', 'b', 'c', 'd'].map(id => ({ id, attr() {} }));
  const graph = { getNodes: () => nodes, getEdges: () => edges, batchUpdate: (_name, callback) => callback() };
  const selection = { value: { kind: 'edge', id: 'e0' } }, selected = { value: '' }, selectedEdge = { value: 'e0' };
  const focusSource = pageTree.statements.find(n => ts.isFunctionDeclaration(n) && n.name.text === functionName).getText(pageTree);
  const focusPage = evaluate(`${focusSource}\nexport { ${functionName} };`, {}, {
    graph, graphRef: graph, selection, selected, selectedEdge, graphData: { value: { edges: relations } },
    visible: { value: { edges: relations } }, GRAY: { g10: 'bright', g7: 'muted' },
  });
  const positions = edges.map(edge => edge.label.position);
  focusPage[functionName]();
  assert.equal(edges[0].label.attrs.label.opacity, 1);
  assert.equal(edges[1].label.attrs.label.opacity, 0.18);
  assert.equal(edges[1].label.attrs.body.opacity, 0.18);
  assert.equal(edges[1].attrs['line/opacity'], 0.12);
  selection.value = null; selectedEdge.value = '';
  focusPage[functionName]();
  for (const [index, edge] of edges.entries()) {
    assert.equal(edge.label.attrs.label.opacity, 1, 'blank selection restores all relationship captions');
    assert.equal(edge.label.attrs.body.opacity, 1);
    assert.equal(edge.label.position, positions[index]);
    assert.equal(edge.label.attrs.label.text, edge.id);
    assert.equal(edge.label.attrs.label.fill, 'caption');
    assert.equal(edge.label.attrs.body.fill, 'background');
  }
  selection.value = { kind: 'node', id: 'c' }; selected.value = 'c';
  focusPage[functionName]();
  assert.equal(edges[0].label.attrs.label.opacity, 0.18);
  assert.equal(edges[1].label.attrs.label.opacity, 1);
}
const fitSource = tree.statements.find(n => ts.isFunctionDeclaration(n) && n.name.text === 'fit').getText(tree);
let sharedFits = 0;
evaluate(`${fitSource}\nfit();`, {}, { graph: after.graph, fitGraphContent: graph => { assert.equal(graph, after.graph); sharedFits++; } });
assert.equal(sharedFits, 1, 'Lineage automatic fit shares the GraphCanvas fit helper');
// Execute the actual setup and API wrapper with deferred in-memory reads, including late aborted responses.
const lineageApi = readFileSync(new URL('../src/api/lineage.ts', import.meta.url), 'utf8');
const apiCalls = [];
const api = evaluate(lineageApi, { './http': { apiClient: key => {
  assert.equal(key, 'static'); return { get: (path, options) => { apiCalls.push({ path, options }); return Promise.resolve({}); } };
} } });
const apiSignal = new AbortController().signal;
await api.fetchRuntimeRecords('function', '评分', 2, apiSignal);
assert.equal(apiCalls[0].path, '/ontology/runtime-lineage/records');
assert.equal(JSON.stringify(apiCalls[0].options.query), JSON.stringify({ kind: 'function', kw: '评分', page: 2, size: 10 }));
assert.equal(apiCalls[0].options.signal, apiSignal);

const settle = async () => { await Promise.resolve(); await vue.nextTick(); await Promise.resolve(); };
const flowStates = evaluate(readFileSync(new URL('../src/pages/ontology/parts/automationPlan.ts', import.meta.url), 'utf8')).flowStates;
function runtimeFixture(root) {
  const ctx = vue.ref({ ontologyId: '8' }), props = vue.reactive({ runtimeRoot: root });
  const requests = [], timers = new Map(); let timerId = 0, dispose;
  const request = (type, args) => new Promise((resolve, reject) => requests.push({ type, args, resolve, reject }));
  const scope = vue.effectScope();
  const setup = scope.run(() => evaluate(`${descriptor.scriptSetup.content}\nexport { mode, runtimeKind, runtimeId, selectedRecord, records, recordsPage, recordsTotal, recordsKw, recordsSearch, recordsLoading, recordsError, recordsUnavailable, recordOptions, pickerValue, data, error, loading, load, loadRecords, searchRecords, changeRecordsPage, selectRecord, refresh };`, {
    vue: { ...vue, onBeforeUnmount: callback => { dispose = callback; } },
    '@/components/graphEdges': { fitGraphContent() {}, relationshipRoutes() {} },
    '@/components/graphLayout': { layoutGraph() {}, relationshipColor() {} },
    '@/api/http': { currentApiContext: () => ctx.value },
    '@/api/lineage': { fetchLineage: (...args) => request('definition', args), fetchRuntimeLineage: (...args) => request('graph', args), fetchRuntimeRecords: (...args) => request('records', args) },
    '@/theme': { chrome: vue.ref('navy'), GRAY: {} },
    './parts/automationPlan': { flowStates },
  }, { defineProps: () => props, Error, AbortController, setTimeout: callback => { timers.set(++timerId, callback); return timerId; }, clearTimeout: id => timers.delete(id) }));
  return { ...setup, ctx, props, requests, flushSearch() { for (const [id, callback] of [...timers]) { timers.delete(id); callback(); } }, stop() { dispose(); scope.stop(); } };
}
const row = (kind, runId) => ({ kind, runId, name: `名称-${runId}`, status: 'succeeded', at: '2026-11-06 10:00:00' });
const recordsResult = (items, total = items.length, page = 1) => ({ items, total, page, size: 10 });
const graphResult = id => ({ scope: 'runtime', root: id, nodes: [{ id, kind: 'automation', name: id, code: id }], edges: [], unresolved: [], notes: [] });
const live = runtimeFixture();
assert.equal(live.requests[0].type, 'definition');
live.mode.value = 'runtime';
assert.equal(live.requests.length, 2, 'runtime only discovers the current kind');
assert.equal(live.requests[0].args[0].aborted, true);
assert.equal(live.requests[1].args[0], 'automation');
live.requests[1].resolve(recordsResult([row('automation', 'A1')], 25)); await settle();
assert.equal(live.runtimeId.value, 'A1');
assert.equal(live.requests[2].type, 'graph');
assert.equal(live.requests[2].args[0].runId, 'A1');
live.requests[2].resolve(graphResult('A1')); await settle();
live.changeRecordsPage(2);
assert.equal(live.requests[3].args[2], 2);
live.requests[3].resolve(recordsResult([row('automation', 'A2')], 25, 2)); await settle();
assert.equal(live.runtimeId.value, 'A1');
assert.ok(live.pickerValue.value.label.includes('名称-A1'), 'paging keeps the selected friendly label');
assert.equal(live.data.value.root, 'A1');
assert.equal(live.requests.length, 4, 'paging alone never changes the graph');
live.selectRecord('A2');
assert.equal(live.requests[4].args[0].runId, 'A2');
live.runtimeKind.value = 'function';
assert.equal(live.runtimeId.value, ''); assert.equal(live.data.value, undefined);
assert.equal(live.requests[4].args[1].aborted, true);
live.requests[4].resolve(graphResult('OLD-A2')); await settle();
assert.equal(live.data.value, undefined, 'old graph cannot fill a new kind');
const oldList = live.requests.at(-1);
assert.equal(oldList.args[0], 'function');
live.ctx.value = { ontologyId: '9' };
assert.equal(oldList.args[3].aborted, true);
oldList.resolve(recordsResult([row('function', 'OLD-F')])); await settle();
assert.equal(live.records.value.length, 0); assert.equal(live.runtimeId.value, '');
live.requests.at(-1).resolve(recordsResult([])); await settle();
assert.equal(live.requests.at(-1).type, 'records', 'empty list never fetches an empty graph ID');
live.searchRecords('old'); live.flushSearch();
const oldSearch = live.requests.at(-1);
live.searchRecords('new');
assert.equal(oldSearch.args[3].aborted, true);
oldSearch.resolve(recordsResult([row('function', 'STALE')])); await settle();
assert.equal(live.records.value.length, 0);
live.flushSearch();
assert.equal(live.requests.at(-1).args[1], 'new'); assert.equal(live.requests.at(-1).args[2], 1);
live.requests.at(-1).reject(new Error('list failed')); await settle();
assert.equal(live.recordsError.value, 'list failed');
const retry = live.loadRecords(true);
live.requests.at(-1).resolve(recordsResult([row('function', 'F1')])); await retry; await settle();
assert.equal(live.runtimeId.value, 'F1');
assert.equal(live.requests.at(-1).type, 'graph');
const pendingGraph = live.requests.at(-1), beforeHistory = live.requests.length;
live.ctx.value = { ontologyId: '9', ver: 'v1' };
assert.equal(live.recordsSearch.value, '');
assert.equal(live.recordsUnavailable.value, true); assert.ok(live.recordsError.value.includes('历史版本'));
assert.equal(live.requests.length, beforeHistory, 'history requests no records or runtime graph');
assert.equal(pendingGraph.args[1].aborted, true);
pendingGraph.resolve(graphResult('STALE-F1')); await settle();
assert.equal(live.data.value, undefined);
live.ctx.value = { ontologyId: '9', previewAs: 'U1' };
assert.equal(live.requests.length, beforeHistory, 'preview also disables discovery');
live.ctx.value = { ontologyId: '9' };
const pendingList = live.requests.at(-1);
live.stop(); assert.equal(pendingList.args[3].aborted, true);
pendingList.resolve(recordsResult([row('function', 'UNMOUNTED')])); await settle();
assert.equal(live.records.value.length, 0);

const embedded = runtimeFixture({ kind: 'function', runId: 'DIRECT1' });
assert.equal(embedded.requests.length, 1); assert.equal(embedded.requests[0].type, 'graph');
assert.equal(embedded.requests[0].args[0].runId, 'DIRECT1');
embedded.props.runtimeRoot = { kind: 'automation', runId: 'DIRECT2' };
assert.equal(embedded.requests.length, 2); assert.equal(embedded.requests[0].args[1].aborted, true);
embedded.requests[0].resolve(graphResult('OLD-DIRECT1')); await settle();
assert.equal(embedded.data.value, undefined);
embedded.requests[1].resolve(graphResult('DIRECT2')); await settle();
assert.equal(embedded.data.value.root, 'DIRECT2');
assert.equal(embedded.requests.filter(r => r.type === 'records').length, 0, 'embedded roots never discover records');
embedded.stop();
console.log('Lineage/Overview reset + runtime picker PASS: X6 focus/theme replacement, real SFC/API setup, current-kind discovery, paging/search/retry, empty list, graph/list stale responses, ontology/history/preview isolation, unmount and embedded direct roots. Pure memory; no browser or HTTP.');
