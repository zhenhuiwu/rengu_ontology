// Metadata-only guide checks; no application imports, HTTP, source probes or computations.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const exports = {};
const helper = readFileSync(new URL('../src/pages/ontology/parts/buildGuideState.ts', import.meta.url), 'utf8');
runInNewContext(ts.transpileModule(helper, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports });
assert.equal(exports.sourceStatus({ items: [], total: 0 }).state, '待接入');
assert.equal(exports.sourceStatus({ items: [{ id: 'DS-1', name: 'source' }], total: 1 }).state, '待核对');
assert.equal(exports.sourceStatus({ items: [{ id: 'DS-1', name: 'source', lastTest: { ok: false } }], total: 1 }).state, '有检查失败');
assert.equal(exports.objectStatus({ items: [{ id: 'Blank', name: 'blank', table: '' }], total: 1 }).state, '缺来源映射');
assert.equal(exports.objectStatus({ items: [{ id: 'Mapped', name: 'mapped', table: 'office.device' }], total: 21 }).state, '待核对授权');
const metric = { items: [{ id: 'count' }], total: 30 };
assert.equal(exports.metricStatus(metric).state, '未评估执行映射');
assert.equal(exports.metricStatus(metric, { total: 1, ready: 0, items: [{ id: 'count', ready: false, issues: [{ message: '对象缺少绑定' }] }] }).state, '有口径缺项');
const ready = exports.metricStatus(metric, { total: 1, ready: 1, items: [{ id: 'count', ready: true, issues: [] }] });
assert.equal(ready.state, '待真实问数'); assert.ok(ready.detail.includes('1/30')); assert.ok(ready.detail.includes('没有执行计算'));
assert.equal(exports.syncStatus({ items: [], total: 0 }).state, '尚无外部同步对象');
assert.equal(exports.syncStatus({ items: [{ name: 'device', binding: { version: null }, readState: 'blocked', issues: [] }], total: 1 }).state, '有读取阻断');
const synced = exports.syncStatus({ items: [{ name: 'device', binding: { version: 1 }, readState: 'ready', issues: [] }], total: 1 });
assert.equal(synced.state, '待实际读取'); assert.ok(synced.detail.includes('没有探测源'));

const filename = 'BuildGuideDrawer.vue';
const source = readFileSync(new URL('../src/pages/ontology/parts/BuildGuideDrawer.vue', import.meta.url), 'utf8');
const { descriptor, errors } = parse(source, { filename }); assert.deepEqual(errors, []);
const script = compileScript(descriptor, { id: 'guide' });
assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename, id: 'guide', compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
assert.ok(!source.includes('trialMetric(')); assert.ok(!source.includes(':trial'));
assert.ok(!source.includes('probeSourceRead(')); assert.ok(!source.includes('read-probe'));
assert.ok(!source.includes('变更单')); assert.ok(!source.includes('审核'));
assert.ok(source.includes('if (my !== seq || key !== ctxKey() || !open.value) return;'));
assert.ok(source.includes('history ? Promise.resolve(historyRuntime())'));
assert.ok(source.includes('if (!open.value || !isStaticReal() || historical.value) return;'));
assert.ok(source.includes('ontology: ctx.ontologyId'));
console.log('Build guide metadata boundaries, scoped status, historical guards and SFC compilation passed.');
