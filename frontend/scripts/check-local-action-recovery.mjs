/** Execute the actual recovery handlers with spies; no HTTP, DB, browser or external effects. */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { ref } from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const helper = fs.readFileSync(new URL('../src/pages/ops/localEffects.ts', import.meta.url), 'utf8');
const helperContext = { exports: {} };
vm.runInNewContext(ts.transpileModule(helper, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, helperContext);
const { actionDispatching, actionPhaseText, canQueryReceipt, localEffectsPending, localEffectsText } = helperContext.exports;
const run = { id: 'ACT-original', status: '已对账', reconcile: '外部已成功', extRef: 'original-receipt', localEffectsState: 'failed', can: { restoreLocalEffects: true } };
assert.equal(localEffectsPending(run), true);
assert.match(localEffectsText(run), /本体后续处理待核/);
for (const dispatchPhase of ['queued', 'claimed']) {
  const pending = { status: '结果未知', dispatchPhase, can: { reconcile: false } };
  assert.equal(actionDispatching(pending), true);
  assert.equal(canQueryReceipt(pending), false);
  assert.equal(actionPhaseText(pending), dispatchPhase === 'queued' ? '待执行' : '调用中');
}
assert.equal(actionDispatching({ status: '结果未知' }), false);
assert.equal(canQueryReceipt({ status: '结果未知', can: { reconcile: true } }), true);
for (const patch of [{ status: '结果未知' }, { reconcile: '外部未执行' }, { localEffectsState: 'applied' }]) {
  assert.equal(localEffectsPending({ ...run, ...patch }), false);
}

function handler(path, name, sandbox) {
  const filename = new URL(path, import.meta.url);
  const { descriptor, errors } = parse(fs.readFileSync(filename, 'utf8'), { filename: filename.pathname });
  assert.deepEqual(errors, []);
  const script = compileScript(descriptor, { id: name });
  assert.deepEqual(compileTemplate({ id: name, filename: filename.pathname, source: descriptor.template.content, compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
  const tree = ts.createSourceFile(name, descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
  const fn = tree.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === name);
  assert.ok(fn);
  vm.runInNewContext(ts.transpileModule(`${fn.getText()}\nexports.call = ${name}`, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS } }).outputText, sandbox);
  return sandbox.exports.call;
}

let context = 'ontology-8', calls = [], applied = [];
const sandbox = {
  exports: {}, current: ref(run), live: ref(true), readonly: ref(false), restoringLocal: ref(false),
  dynamicContextKey: () => context,
  restoreActionLocalEffects: async id => { calls.push(id); return { ...run, localEffectsState: 'applied' }; },
  afterWrite: async value => applied.push(value), fail: error => { throw error; },
};
const restore = handler('../src/pages/ops/Actions.vue', 'restoreLocal', sandbox);
await restore();
assert.deepEqual(calls, ['ACT-original']);
assert.equal(applied[0].extRef, 'original-receipt');
sandbox.readonly.value = true; await restore(); assert.equal(calls.length, 1);
sandbox.readonly.value = false; sandbox.current.value = { ...run, can: { restoreLocalEffects: false } };
await restore(); assert.equal(calls.length, 1);
sandbox.current.value = run;
let release;
sandbox.restoreActionLocalEffects = id => { calls.push(id); return new Promise(resolve => { release = resolve; }); };
const pending = restore();
await restore(); assert.equal(calls.length, 2, 'double click cannot duplicate recovery');
context = 'ontology-9'; release({ ...run, localEffectsState: 'applied' }); await pending;
assert.equal(applied.length, 1, 'a response cannot replace a different ontology context');

const qaRun = ref({ ...run });
const qa = {
  exports: {}, actionRuns: ref({ turn: qaRun.value }), actionContext: 'ontology-8|session-1', actionIssues: ref({}),
  readonly: ref(false), actionBusy: ref(false),
  qaApi: { qaRequestOptions: () => ({}), restoreActionLocalEffects: async id => { calls.push(id); return { ...run, localEffectsState: 'applied' }; } },
  rememberAction: (turn, value) => applied.push([turn, value]), message: { error: error => { throw error; } }, errText: String,
};
const restoreQa = handler('../src/pages/qa/Workbench.vue', 'restoreActionLocalEffects', qa);
await restoreQa('turn');
assert.equal(calls.at(-1), 'ACT-original');
qa.actionIssues.value.turn = 'different target';
await restoreQa('turn'); assert.equal(calls.length, 3);
const conversation = fs.readFileSync(new URL('../src/pages/qa/components/QaConversation.vue', import.meta.url), 'utf8');
assert.match(conversation, /emit\('restore-local-effects', t\.id\)/);
console.log('local action recovery checks passed');
