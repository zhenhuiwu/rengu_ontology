// Run: node scripts/check-overview-integration.mjs (no server or database writes).
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
const defer = () => { let resolve; const promise = new Promise((r) => { resolve = r; }); return { promise, resolve }; };
const real = vue.ref(true);
const backend = vue.reactive({ down: false });
const pending = [];
let failure;
const context = vue.reactive({ ver: 'v1' });
const navigations = [];
const edgeSource = readFileSync(new URL('../src/components/graphEdges.ts', import.meta.url), 'utf8');
const edgeModule = ts.transpileModule(edgeSource, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.ESNext } }).outputText;
const graphEdges = await import(`data:text/javascript;base64,${Buffer.from(edgeModule).toString('base64')}`);
const imports = {
  '@/components/graphEdges': graphEdges,
  vue: { ...vue, watch() {}, onMounted() {}, onBeforeUnmount() {} },
  'vue-router': { useRouter: () => ({ push(to) { navigations.push(to); } }) }, 'ant-design-vue': {}, '@ant-design/icons-vue': {},
  '@/composables/useReadonly': { useReadonly: () => ({}) }, '@/theme': { GRAY: {}, STATUS: {}, chrome: vue.ref('light') },
  '@/components/graphLayout': { layoutGraph: nodes => new Map((nodes || []).map((node, index) => [node.id, { x: index * 40, y: 20, width: 80, height: 32 }])), relationshipColor: () => '#888' },
  '@/composables/useAdaptivePageSize': { useAdaptivePageSize: () => ({ size: vue.ref(8) }) },
  './parts/useDraftView': { useDraftView: () => ({}), draftOf: () => undefined }, '@/stores/app': { useAppStore: () => ({}) },
  '@/api/releases': { RELEASES: [{ ver: 'demo' }] }, '@/api/http': { currentApiContext: () => context },
  '@/api/static': {},
  '@/api/fallback': { backend, fallBackIfDown: () => false },
  '@/api/overview': {
    isOverviewReal: () => real.value, mockGraph: () => ({ nodes: [{ id: 'demo' }], edges: [] }),
    DEMO_DATA_AS_OF: 'demo', demoFailedTypes: () => new Set(), demoCrOfRelease: () => 'DEMO-CR', demoAddChange() {},
    demoCards: () => ['obj', 'link', 'action', 'event', 'metric', 'dim'].map((key) => ({ key, title: key, count: 0, unit: '个', health: [] })),
    demoTodos: () => [{ id: 'DEMO', kind: '变更' }],
    fetchOverview: () => { if (failure) return Promise.reject(failure); const p = defer(); pending.push(p); return p.promise; },
    fetchGraph: () => { if (failure) return Promise.reject(failure); const request = defer(); pending.push(request); return request.promise; },
    fetchOverviewReleases: async () => ({ items: [{ ver: context.ver }] }),
    fetchOverviewTodos: async () => { if (failure) throw failure; return { items: [{ id: 'REAL', kind: '变更' }], total: 1, page: 1 }; },
  },
};
const sfc = readFileSync(new URL('../src/pages/ontology/OntologyOverview.vue', import.meta.url), 'utf8');
assert.doesNotMatch(sfc, /from '@\/mock\//, 'overview page must reach demo data only through api/overview.ts');
const source = readFileSync(new URL('../src/pages/ontology/OntologyOverview.vue', import.meta.url), 'utf8').match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
const { outputText } = ts.transpileModule(`${source}\nexport { loadGraph, loadTodos, pageRows, releases, graphData, loadError, todoError, draw, overviewDetailsOpen, selection };`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } });
const page = {};
runInNewContext(outputText, { exports: page, requestAnimationFrame() {}, require: (name) => {
  if (name in imports) return imports[name];
  if (name.endsWith('.vue')) return {};
  throw new Error(`Missing dependency ${name}`);
} });
const old = page.loadGraph();
await Promise.resolve(); await vue.nextTick();
assert.equal(page.graphData.value.nodes.length, 0);
context.ver = 'v2';
const current = page.loadGraph();
pending[1].resolve({ nodes: [{ id: 'v2' }], edges: [] }); await current;
pending[0].resolve({ nodes: [{ id: 'v1' }], edges: [] }); await old;
assert.equal(page.graphData.value.nodes[0].id, 'v2');
assert.equal(page.releases.value.length, 0, 'maintenance records are loaded on demand');
page.overviewDetailsOpen.value = true;
await page.loadTodos();
assert.equal(page.pageRows.value[0].id, 'REAL');
failure = new Error('FORBIDDEN');
await page.loadGraph(); await page.loadTodos();
assert.equal(page.graphData.value.nodes.length, 0, 'business errors must not reveal previous real nodes');
assert.equal(page.pageRows.value.length, 0);
assert.match(page.loadError.value, /FORBIDDEN/);
assert.match(page.todoError.value, /FORBIDDEN/);
const handlers = {};
let drawn = { nodes: [], edges: [] };
page.graphData.value = {
  nodes: [{ id: 'store', name: '门店' }, { id: 'order', name: '订单' }, { id: 'future-object', name: '新对象' }, { id: 'warehouse', name: '仓库' }, { id: 'shipment', name: '出库单' }],
  edges: [
    { id: 'parallel-a', name: '下单门店', from: 'order', to: 'store', status: '已发布' },
    { id: 'parallel-b', name: '取货门店', from: 'order', to: 'store', status: '已发布' },
    { id: 'self', name: '上级门店', from: 'store', to: 'store', status: '已发布' },
    { id: 'future', name: '关联门店', from: 'future-object', to: 'store', status: '已发布' },
    { id: 'overlap', name: '补货仓', from: 'store', to: 'warehouse', status: '已发布' },
  ],
};
const cell = (id) => ({ id, attr() {}, getBBox: () => ({ x: 0, y: 0, width: 80, height: 32 }) });
page.draw({ options: {},
  fromJSON(data) { drawn = data; },
  getNodes: () => drawn.nodes.map(node => cell(node.id)),
  getEdges: () => drawn.edges.map(edge => ({ id: edge.id, attr() {}, getLabelAt: () => edge.labels?.[0], setLabelAt() {}, getVertices: () => edge.vertices ?? [] })),
  batchUpdate(_name, fn) { fn(); },
  on(name, callback) { handlers[name] = callback; },
});
assert.equal(drawn.edges.length, 5, 'parallel, self and newly published object relations must all remain visible');
assert.equal(drawn.edges[0].labels[0].attrs.label.text, '下单门店');
assert.equal(drawn.edges[0].attrs.line.targetMarker.name, 'classic');
assert.notEqual(JSON.stringify(drawn.edges[0].vertices), JSON.stringify(drawn.edges[1].vertices), 'parallel relations use separate lanes');
assert.equal(drawn.edges[2].source.cell, 'store');
assert.equal(drawn.edges[4].vertices.length, 0, 'a single direct relation stays on a straight link');
handlers['edge:click']({ edge: { id: 'parallel-b' } });
assert.equal(page.selection.value.kind, 'edge');
assert.equal(page.selection.value.id, 'parallel-b');
real.value = false;
assert.doesNotMatch(sfc, /class="oo-cards"/);
assert.equal(page.pageRows.value[0].id, 'DEMO');
page.pageRows.value[0].go();
assert.equal(navigations.at(-1).query.cr, 'DEMO');
console.log('Overview integration checks passed (real summary/todos/releases, late versions, forbidden errors, mock mode).');
