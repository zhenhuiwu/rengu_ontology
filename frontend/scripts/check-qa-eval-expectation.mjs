// Actual editor, mocked promises only. No HTTP, database, browser or model calls.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

for (const name of ['EvalExpectationEditor', 'EvalTab']) {
  const filename = fileURLToPath(new URL(`../src/pages/ontology/qa-tuning/${name}.vue`, import.meta.url));
  const { descriptor, errors } = parse(readFileSync(filename, 'utf8'), { filename });
  assert.deepEqual(errors, []);
  const script = compileScript(descriptor, { id: name });
  assert.deepEqual(compileTemplate({ id: name, filename, source: descriptor.template.content,
    compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
}
const props = vue.reactive({ open: true, id: '__new__', readonly: false });
const context = vue.reactive({ ontologyId: '8', demoAs: 'admin' });
const calls = [], events = [], errors = [];
const meta = { metrics: [{ key: 'M-real', code: 'M-real', name: 'Current metric' }], dims: ['State'], groups: [],
  actions: [{ id: 'A-real', name: 'Set score', targetKind: 'Fixture', params: [
    { api: 'score', name: 'Score', type: '整数', required: true },
    { api: 'enabled', name: 'Enabled', type: '布尔', required: false },
  ] }] };
let pendingCreate, createError, expectationRecord;
const deps = {
  vue: { ...vue, onBeforeUnmount() {} },
  'ant-design-vue': { message: { success() {}, error: text => errors.push(text) } },
  '@/api/http': { currentApiContext: () => context },
  '@/api/qa': { qaRequestOptions: () => ({ headers: { 'X-Ontology-Id': context.ontologyId } }) },
  '@/composables/useUnsavedGuard': { useUnsavedGuard() {}, confirmDiscard: async () => true },
  '@/api/qaEvaluation': {
    getEvalExpectationMeta: async () => structuredClone(meta),
    getEvalExpectation: async id => expectationRecord ?? ({ id, question: 'existing question', baseDigest: 'a'.repeat(64),
      expectedPlan: { metric: 'M-real', time: 'yesterday', filter: 'score > 42', dims: [] } }),
    createEvalQuestion: async (question, group, expectedPlan, options) => {
      calls.push({ operation: 'create', question, group, expectedPlan: JSON.parse(JSON.stringify(expectedPlan)), options });
      if (createError) throw createError;
      if (pendingCreate) await pendingCreate;
      return { id: 'EQ-platform-assigned', evaluation: { status: 'unrun' } };
    },
    saveEvalExpectation: async (id, expectedPlan, baseDigest, options) => {
      calls.push({ operation: 'save', id, expectedPlan, baseDigest, options });
      return { id, evaluation: { status: 'unrun' } };
    },
  },
};
const path = new URL('../src/pages/ontology/qa-tuning/EvalExpectationEditor.vue', import.meta.url);
const source = readFileSync(path, 'utf8').match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
const js = ts.transpileModule(`${source}\nexport { form, question, group, payload, save, blocked, issues, chooseAction, setParam, addTurn, legacy, error, saving };`,
  { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const exports = {}, scope = vue.effectScope();
scope.run(() => runInNewContext(js, { exports, structuredClone, defineProps: () => props,
  defineEmits: () => (name, ...args) => events.push({ name, args }),
  require: key => key.endsWith('.vue') ? {} : (assert.ok(key in deps, key), deps[key]) }));
async function tick() { for (let n = 0; n < 8; n++) await Promise.resolve(); await vue.nextTick(); }
await tick();
assert.equal(exports.blocked.value, false);
assert.ok(exports.issues.value.includes('请输入题目'));
exports.question.value = 'fixture score over 42 excluding cancelled';
Object.assign(exports.form, { metric: 'M-real', timeMode: 'range', start: '2026-11-01', end: '2026-12-01',
  filters: [{ field: 'fixture__score', op: '>', value: 42 }, { field: 'fixture__state', op: '!=', value: 'cancelled' }] });
assert.equal(exports.issues.value.length, 0);
const plan = exports.payload(); assert.equal(plan.filters[0].value, 42); assert.equal(typeof plan.filters[0].value, 'number');
assert.equal(plan.timeRange.start, '2026-11-01'); assert.equal(plan.filterMode, 'exact');
await exports.save(); assert.equal(calls.length, 1); assert.equal(calls[0].operation, 'create');
assert.equal(calls[0].options.headers['X-Ontology-Id'], '8');
assert.equal(events.filter(e => e.name === 'saved').length, 1);
// Saving is a configuration call, not startEvalRun. A failure must retain typed user content.
createError = Error('409 controlled duplicate'); await exports.save();
assert.equal(exports.question.value, 'fixture score over 42 excluding cancelled');
assert.match(exports.error.value, /409 controlled duplicate/); createError = undefined;
props.open = false; await tick(); props.open = true; props.id = 'EQ-existing'; await tick();
assert.match(exports.legacy.value, /旧时间：yesterday/);
assert.equal(exports.form.start, '', 'never reinterpret unverified legacy natural language as a range');
assert.equal(exports.form.filters.length, 0, 'legacy filter prose is not a secretly verified assertion');
exports.form.kind = 'action'; exports.form.action = 'A-real'; exports.chooseAction();
exports.form.objId = 'obj2'; exports.form.params.score = 42; exports.setParam('enabled', true, '布尔');
exports.form.params.enabled = false;
assert.equal(exports.payload().params.enabled, false); assert.equal(exports.payload().target.objKind, 'Fixture');
exports.form.timeMode = 'range'; exports.form.start = '2026-11-01'; exports.form.end = '2026-12-01';
exports.form.filters = [{ field: 'old_state', op: '=', value: 'cancelled' }]; exports.form.filterMode = 'contains';
assert.equal(exports.payload().timeRange, null, 'switching to action cannot carry metric-only assertions');
assert.equal(exports.payload().filters.length, 0); assert.equal(exports.payload().filterMode, 'exact');
exports.form.resultText = '{"rows":[{"c0":12}]}'; exports.form.expectedSql = 'SELECT SUM(amount) FROM orders';
assert.equal(exports.payload().result, null, 'switching to action cannot carry hidden result assertions');
assert.equal(exports.payload().expectedSql, null);
exports.form.kind = 'response'; exports.form.responseText = '{"refuse":{"code":"NO_DATA","reason":"not available"}}';
assert.equal(exports.payload().result, null); assert.equal(exports.payload().expectedSql, null);
exports.form.resultText = '{';
assert.equal(exports.issues.value.length, 0, 'hidden metric JSON cannot block a response expectation');
exports.form.kind = 'action'; exports.form.responseText = '{';
assert.equal(exports.issues.value.length, 0, 'hidden result/response JSON cannot block an action expectation');
await exports.save(); const saved = calls.at(-1); assert.equal(saved.operation, 'save');
assert.equal(saved.id, 'EQ-existing'); assert.equal(saved.baseDigest, 'a'.repeat(64));
props.readonly = true; const before = calls.length; await exports.save(); assert.equal(calls.length, before);
props.readonly = false; props.open = false; await tick();
const resultJson = '{"rows":[{"c0":9007199254740993,"c1":42,"c2":true,"c3":"9007199254740993"}]}';
const scenarioJson = `{"schemaVersion":2,"metric":"M-real","timeRange":null,"filters":[],"result":${resultJson}}`;
expectationRecord = { id: 'EQ-exact', question: 'exact integer', baseDigest: 'b'.repeat(64),
  expectedPlan: { schemaVersion: 2, metric: 'M-real', dims: [], timeRange: null, filters: [],
    result: JSON.parse(resultJson), scenario: ['legacy follow-up', { question: 'again', expectedPlan: JSON.parse(scenarioJson) }] },
  resultJson, scenarioExpectedJson: [null, scenarioJson] };
props.open = true; props.id = 'EQ-exact'; await tick();
assert.equal(exports.form.resultText, resultJson, 'load the server text before rounded browser numbers');
assert.equal(exports.form.scenario[1].expectedText, scenarioJson);
assert.equal(exports.issues.value.length, 0);
assert.equal(exports.payload().result, resultJson, 'send exact result text, never JSON.parse output');
assert.equal(exports.payload().scenario[0], 'legacy follow-up', 'legacy strings remain legacy scenes');
assert.equal(exports.payload().scenario[1].expectedPlan, scenarioJson);
await exports.save();
assert.equal(calls.at(-1).expectedPlan.result, resultJson);
assert.equal(calls.at(-1).expectedPlan.scenario[1].expectedPlan, scenarioJson);
exports.addTurn();
assert.equal(JSON.parse(exports.form.scenario.at(-1).expectedText).result, resultJson,
  'seeding another turn retains large integers as nested JSON text');
expectationRecord = undefined;
props.readonly = false; props.open = false; await tick(); props.open = true; props.id = '__new__'; await tick();
exports.question.value = 'private scope 8 question'; exports.form.metric = 'M-real';
let finish; pendingCreate = new Promise(resolve => { finish = resolve; });
const pending = exports.save(); const emitted = events.filter(e => e.name === 'saved').length;
context.ontologyId = '9'; finish(); await pending;
assert.equal(events.filter(e => e.name === 'saved').length, emitted, 'late save cannot refresh another ontology');
assert.equal(exports.saving.value, false); assert.equal(exports.blocked.value, true);
assert.equal(errors.length, 0); scope.stop();
console.log('QA eval editor checks passed: typed predicates/params, manual creation, baseline save, legacy review, readonly/context fence, SFC compilation. No backend/model requests.');
