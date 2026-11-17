// Run with node scripts/check-relation-metric-config.mjs. Real editor/query scripts with in-memory API stubs.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';
import ts from 'typescript';
import * as vue from 'vue';
const read = path => readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8');
const hooks = { ...vue, onBeforeUnmount() {} };
const tick = async () => { for (let i = 0; i < 10; i++) { await Promise.resolve(); await vue.nextTick(); } };
function load(path, deps, names, globals = {}) {
  let source = read(path);
  if (path.endsWith('.vue')) {
    const { descriptor } = parse(source, { filename: path });
    compileScript(descriptor, { id: path });
    assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: path, id: path, compilerOptions: { expressionPlugins: ['typescript'] } }).errors, []);
    source = descriptor.scriptSetup.content;
  }
  const code = ts.transpileModule(`${source}\nexport { ${names} };`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
  const exports = {};
  runInNewContext(code, { exports, structuredClone, Date, ...globals, require: name => name === 'vue' ? hooks : name === 'dayjs' ? () => ({ format: () => '' }) : name.endsWith('.vue') ? {} : deps[name] ?? (() => { throw Error(name); })() });
  return exports;
}
const context = vue.reactive({ ontologyId: '7', ver: '', dataPurpose: 'analysis' });
const contextKey = () => JSON.stringify(context);
const plan = vue.reactive({ schema: 1, root: { alias: 'base', objectType: 'Orders' }, joins: [], measures: [{ id: 'm1', aggregation: 'sum', expression: 'base.amount', grain: ['base'], allocation: 'exclusive' }], dimensions: [] });
const objects = ['Orders', 'Lines'].map(id => ({ id, api: id, name: id, status: '已发布' }));
const links = [{ id: 'order_lines', name: '订单行', from: 'Orders', to: 'Lines', status: '已发布' }];
const relationProps = vue.reactive({ plan, objects, links, disabled: false });
const relation = load('pages/ontology/parts/RelationMetricEditor.vue', {
  '@/api/definitionForms': { definitionContext: () => ({ key: contextKey() }), definitionProperties: async () => [{ api: 'id', name: '编号', type: 'string' }, { api: 'amount', name: '金额', type: 'decimal' }] },
}, 'validation, relationOptions, relation, parent, addJoin, removeJoin, fields, addMeasure', { defineProps: () => relationProps, defineEmits: () => () => {}, defineExpose: () => {}, dayjs: () => ({ format: () => '' }) });
await tick();
assert.equal(relation.validation.value, '');
assert.equal(relation.relationOptions.value[0].value, 'forward:order_lines');
relation.relation.value = 'forward:order_lines'; relation.addJoin(); await tick();
assert.equal(plan.joins[0].direction, 'forward'); assert.equal(plan.joins[0].kind, 'left');
assert.equal(relation.fields.value.some(f => f.value === 'obj2.amount'), true);
relation.parent.value = 'obj2'; assert.equal(relation.relationOptions.value[0].value, 'reverse:order_lines');
relation.relation.value = 'reverse:order_lines'; relation.addJoin(); await tick();
assert.equal(plan.joins[1].direction, 'reverse');
plan.measures[0].grain = ['missing']; await tick(); assert.match(relation.validation.value, /贡献对象/);
plan.measures[0].grain = ['base']; relation.removeJoin('obj2'); await tick(); assert.equal(plan.joins.length, 0);
relation.addMeasure(); assert.equal(plan.measures[1].id, 'm2'); plan.measures.pop();
const calls = [];
let hold;
const queryProps = vue.reactive({ id: 'sales', name: '销售额', version: 'v3', dimensions: [{ id: 'region', label: '区域' }] });
const open = vue.ref(true);
const query = load('pages/ontology/parts/MetricsQueryDrawer.vue', {
  '@/api/http': { currentApiContext: () => context, apiClient: () => ({ get: async () => ({ items: [{ ver: 'v2' }, { ver: 'v3' }], total: 2 }) }) },
  '@/api/definitionForms': { definitionContext: () => ({ key: contextKey(), options: {} }) },
  '@/api/metricsQuery': { queryMetric: async (id, body) => { calls.push({ id, body }); return hold ?? { id, version: 'v3', total: 95, page: body.page, size: body.size, rows: [{ date: `page-${body.page}`, value: body.page }], dimensions: [{ id: 'old_region', label: '旧区域' }] }; } },
}, 'metricVersion, snapshot, days, period, filters, groupBy, validation, buildInput, run, result, dimensions, versions, page, pageSize, total, rows, at, queried', { defineProps: () => queryProps, defineModel: () => open });
await tick();
query.groupBy.value = ['region'];
query.filters.value = [{ dimension: 'region', type: 'number', value: 12 }, { dimension: 'region', type: 'boolean', value: 'false' }, { dimension: 'region', type: 'null', value: '' }];
await tick(); const input = query.buildInput();
assert.deepEqual(JSON.parse(JSON.stringify(input.filters)), { region: [12, false, null] });
assert.equal(input.snapshot, true); assert.equal(input.period, 'none'); assert.equal('days' in input, false); assert.equal(input.page, 1); assert.equal(input.size, 10);
query.at.value = '2026-11-07T12:00'; assert.equal('at' in query.buildInput(), false, 'snapshot never sends an at value');
query.snapshot.value = false; await tick(); query.snapshot.value = true; await tick(); assert.equal(query.at.value, '', 'switching to snapshot clears the old cutoff');
query.snapshot.value = false; query.days.value = 94; await tick(); assert.match(query.validation.value, /1至93天/);
const before = calls.length; await query.run(); assert.equal(calls.length, before);
query.days.value = 7; await tick();
assert.equal(query.dimensions.value[0].id, 'region', 'a day change keeps published dimensions until the query returns discovered ones');
assert.deepEqual([...query.groupBy.value], ['region']); assert.equal(query.filters.value.length, 3, 'a day change keeps the filters the user already entered');
query.groupBy.value = []; query.filters.value = []; await tick();
assert.deepEqual(Array.from(query.buildInput().groupBy), [], 'no grouping explicitly requests the total');
await query.run(); assert.equal(query.dimensions.value[0].id, 'old_region');
assert.equal(query.total.value, 95); assert.equal(query.rows.value.length, 1);
query.page.value = 2; await tick(); assert.equal(calls.at(-1).body.page, 2); assert.equal(query.rows.value[0].date, 'page-2');
query.pageSize.value = 20; await tick(); assert.equal(query.page.value, 1); assert.equal(calls.at(-1).body.page, 1); assert.equal(calls.at(-1).body.size, 20);
let finishPage; hold = new Promise(resolve => { finishPage = resolve; }); query.page.value = 2; await tick();
hold = undefined; query.page.value = 3; await tick(); assert.equal(query.result.value.rows[0].date, 'page-3');
finishPage({ id: 'sales', version: 'v2', total: 95, page: 2, size: 20, rows: [{ date: 'late-page-2', value: '999' }] }); await tick();
assert.equal(query.result.value.rows[0].date, 'page-3', 'late previous-page responses cannot replace the selected page');
query.days.value = 14; await tick(); assert.equal(query.page.value, 1); assert.equal(query.result.value, undefined); assert.equal(query.queried.value, false);
let finish; hold = new Promise(resolve => { finish = resolve; }); const pending = query.run();
context.ontologyId = '8'; await tick(); finish({ id: 'sales', version: 'v2', rows: [{ date: 'stale', value: '999' }] }); await pending;
assert.equal(query.result.value, undefined, 'old workspace response cannot appear in a new context');
const forms = load('api/definitionForms.ts', { './http': { apiClient: () => ({}), currentApiContext: () => context }, './static': {} }, 'execChanges');
const values = { name: 'Sales', api: 'sales', group: '', owner: '', relationPlan: plan };
const added = forms.execChanges(values).find(row => row.key === 'relationPlan'); assert.equal(added.op, 'add'); assert.equal(added.after.root.objectType, 'Orders');
plan.measures[0].aggregation = 'count'; plan.measures[0].expression = '';
assert.equal(forms.execChanges(values).find(row => row.key === 'relationPlan').after.measures[0].expression, null);
plan.measures[0].aggregation = 'sum'; plan.measures[0].expression = 'base.amount';
const removed = forms.execChanges({ ...values, relationPlan: null }, values).find(row => row.key === 'relationPlan'); assert.equal(removed.op, 'delete');
assert.equal(forms.execChanges(values, values).some(row => row.key === 'relationPlan'), false);
const querySource = read('pages/ontology/parts/MetricsQueryDrawer.vue');
assert.equal(/rows\.value\.slice|visibleRows|按所选口径定义读取/.test(querySource), false);
assert.match(querySource, /:total="total"/); assert.match(querySource, /:disabled="snapshot"/);
const body = read('pages/ontology/MetricsBody.vue');
assert.equal(/runTrial|trialMetric|key="trial"/.test(body), false, 'ordinary trial remains hidden');
assert.match(body, /MetricsQueryDrawer/); assert.match(body, /function openQuery\(\) \{ queryOpen\.value = true; \}/); assert.match(body, /@click="openQuery\(\)"/);
console.log('Relation metric configuration passed. Forward/reverse published joins, contribution grain, branch removal, typed query filters, server paging, explicit total grouping, snapshot cutoffs, historical definitions, stale results and relationPlan save/delete checked.');
