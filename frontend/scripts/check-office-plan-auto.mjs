import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { ref, reactive } from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const raw = readFileSync(new URL('../src/pages/office/OfficeMaintenance.vue', import.meta.url), 'utf8');
assert.match(raw, /value="plan"[^>]*>\s*审批模式\s*<\/a-radio-button\s*>/);
assert.match(raw, /value="auto"[^>]*>\s*自动模式\s*<\/a-radio-button\s*>/);
const { descriptor } = parse(raw);
const compiled = compileScript(descriptor, { id: 'office' });
assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: 'office', id: 'office',
  compilerOptions: { bindingMetadata: compiled.bindings } }).errors, []);
const ast = ts.createSourceFile('office.ts', descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
function handlers(names, state) {
  const nodes = ast.statements.filter(node => ts.isFunctionDeclaration(node) && names.includes(node.name.text));
  assert.equal(nodes.length, names.length);
  const sandbox = { ...state, exports: {} };
  runInNewContext(ts.transpileModule(nodes.map(node => node.getText(ast)).join('\n')
    + `\nObject.assign(exports,{${names.join(',')}})`, { compilerOptions: { target: ts.ScriptTarget.ES2020 } }).outputText, sandbox);
  return sandbox;
}

const pending = ref({ kind: 'goal', key: 'original', body: { goal: '修理打印机', mode: 'auto', assetIds: ['OA-1'], outcome: 'assigned' } });
let fail = true, finish;
const calls = [], selected = ref(null), updates = [];
const state = { pending, epoch: 0, alive: true, busy: ref(false), readonly: ref(false), error: ref(''),
  selected, goal: reactive({ goal: 'keep draft' }), assetOpen: ref(false), goalOpen: ref(true), activeTab: ref('tickets'), feedbackTicket: ref(null), feedbackText: ref(''),
  remember: value => { pending.value = value; }, err: e => e.message, isApiError: () => false,
  refresh: async () => updates.push('refresh'), office: { createGoal: async (body, key) => {
    calls.push({ body, key }); if (fail) throw Error('network'); return { id: 'run-1' };
  } } };
const vm = handlers(['sendPending'], state);
await vm.exports.sendPending(); assert.equal(pending.value.key, 'original');
fail = false; await vm.exports.sendPending();
assert.equal(calls.length, 2); assert.equal(calls[0].key, calls[1].key);
assert.equal(selected.value.id, 'run-1'); assert.equal(pending.value, null);
assert.equal(state.goalOpen.value, false); assert.equal(state.activeTab.value, 'runs');
pending.value = { kind: 'goal', key: 'old-scope', body: {} };
state.office.createGoal = () => new Promise(resolve => { finish = resolve; });
const late = vm.exports.sendPending(); vm.epoch++; finish({ id: 'late' }); await late;
assert.equal(selected.value.id, 'run-1'); assert.deepEqual(updates, ['refresh']);

let finishInstall; const writes = [];
const setup = handlers(['installApplication'], { blocked: ref(false), busy: ref(false), error: ref(''), epoch: 0, alive: true,
  err: String, currentApiContext: () => ({ ontologyId: '731' }),
  office: { install: id => { writes.push(['install', id]); return new Promise(resolve => { finishInstall = resolve; }); } },
  refresh: async () => writes.push('refresh') });
const oldSetup = setup.exports.installApplication(); setup.epoch++; finishInstall(); await oldSetup;
assert.deepEqual(writes, [['install', 731]], 'a stale completion cannot refresh a different workspace');

let discard; const open = ref(true);
const closing = handlers(['closeAsset'], { epoch: 0, busy: ref(false), assetOpen: open,
  guard: async close => { await new Promise(resolve => { discard = resolve; }); close(); } });
closing.exports.closeAsset(); closing.epoch++; discard(); await new Promise(setImmediate);
assert.equal(open.value, true, 'a stale discard prompt cannot close a different editor');
const healthRun = ref({ state: 'waiting_input', officeGoal: null, evidenceUnavailable: true });
const schedules = [];
const polling = handlers(['poll'], { selected: healthRun, installed: ref(true), alive: true, timer: null,
  clearTimeout: () => {}, setTimeout: (callback, delay) => { schedules.push(delay); return 1; }, refresh: () => {} });
polling.exports.poll();
assert.equal(schedules.pop(), 20000, 'even unavailable goal evidence needs slow status refresh');
healthRun.value = null;
polling.exports.poll(); assert.equal(schedules.pop(), 20000, 'idle page must notice a worker stopping');
healthRun.value = { state: 'queued', officeGoal: { stage: 'planning' } };
polling.exports.poll(); assert.equal(schedules.pop(), 4000);
healthRun.value = { state: 'running', officeGoal: null, goalRuntime: {phase:'planning'} };
polling.exports.poll(); assert.equal(schedules.pop(), 4000, 'unified goals update while their worker is running');
polling.alive = false; polling.exports.poll(); assert.equal(schedules.length, 0);
const refreshing = handlers(['refresh'], { epoch: 0, listSeq: 0, alive: true, readonly: ref(false),
  installed: ref(true), loading: ref(false), canWrite: ref(true), runtime: ref({online:true}),
  error: ref('keep operation error'), loadError: ref(''), selected: ref(null), people: ref([{id:'admin'}]),
  keyword: ref(''), archived: ref(false), assetPage: ref(1), ticketPage: ref(1), runPage: ref(1),
  assets: ref([]), tickets: ref([]), runs: ref([]), assetTotal: ref(0), ticketTotal: ref(0), runTotal: ref(0),
  err: e => e.message, poll: () => {}, office: { status: async () => {throw Error('connection lost');} } });
await refreshing.exports.refresh();
assert.equal(refreshing.runtime.value, null, 'failed status lookup must not retain an online badge');
assert.equal(refreshing.loadError.value, 'connection lost');
Object.assign(refreshing.office, { status: async () => ({installed:true, canWrite:true, runtime:{online:true}}),
  assets: async () => ({items:[], total:0}), tickets: async () => ({items:[],total:0}),
  goals: async () => ({items:[],total:0}) });
await refreshing.exports.refresh();
assert.equal(refreshing.runtime.value.online, true);
assert.equal(refreshing.loadError.value, '', 'successful reconnect must clear only the load error');
assert.equal(refreshing.error.value, 'keep operation error');
console.log('Office approval/automatic UI passed: mode labels, schema compile, stable request replay, context fences, editor and evidence guards.');
