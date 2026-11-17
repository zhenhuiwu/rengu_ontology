import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { ref, reactive } from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const raw = readFileSync(new URL('../src/pages/qa/components/QaQualityGoals.vue', import.meta.url), 'utf8');
const { descriptor } = parse(raw);
const compiled = compileScript(descriptor, { id: 'quality-goals' });
assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: 'quality-goals', id: 'quality-goals',
  compilerOptions: { bindingMetadata: compiled.bindings } }).errors, []);
const ast = ts.createSourceFile('quality.ts', descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
function handlers(names, state) {
  const functions = ast.statements.filter(node => ts.isFunctionDeclaration(node) && names.includes(node.name.text));
  assert.equal(functions.length, names.length);
  const sandbox = { ...state, exports: {} };
  const code = functions.map(node => node.getText(ast)).join('\n') + `\nObject.assign(exports,{${names.join(',')}})`;
  runInNewContext(ts.transpileModule(code, { compilerOptions: { target: ts.ScriptTarget.ES2020 } }).outputText, sandbox);
  return sandbox;
}
let fail = true;
const writes = [], opened = [], pending = ref(null);
const state = { busy: ref(false), props: { disabled: false, paused: false }, form: reactive({ relationIds: ['L1'],
  requireClean: true, requireStreaming: false, timeBudgetMinutes: 30, name: '', eventType: '', enabled: true }), mode: ref('once'),
  editing: ref(null), pending, epoch: 0, alive: true, error: ref(''), crypto: { randomUUID: () => 'stable-key' },
  remember: value => { pending.value = value; }, reset() {}, message: { success() {} }, load: async () => {},
  openTask: async id => opened.push(id), errText: e => e.message, isApiError: () => false,
  api: { startQualityGoal: async (body, key) => { writes.push({ body, key }); if (fail) throw Error('network'); return { id: 'QT1' }; } } };
const vm = handlers(['submit'], state);
await vm.exports.submit(); assert.equal(pending.value.key, 'stable-key');
state.form.relationIds = ['L2']; fail = false; await vm.exports.submit();
assert.equal(writes[0].key, writes[1].key);
assert.deepEqual(Array.from(writes[1].body.relationIds), ['L1'], 'ambiguous retries keep the original payload');
assert.equal(writes[1].body.timeBudgetMinutes, 30);
assert.deepEqual(opened, ['QT1']);
let finish;
state.api.startQualityGoal = () => new Promise(resolve => { finish = resolve; });
const old = vm.exports.submit(); vm.epoch++; finish({ id: 'OLD' }); await old;
assert.deepEqual(opened, ['QT1'], 'late response from a previous workspace cannot navigate');

let accept; const deleted = [];
const removal = handlers(['maintain'], { alive: true, epoch: 0, busy: ref(false), pending: ref(null),
  props: { disabled: false }, error: ref(''), editing: ref(null), reset() {}, load: async () => {}, errText: String,
  confirm: { ask: () => new Promise(resolve => { accept = resolve; }) },
  api: { deleteTrigger: async row => deleted.push(row.id) } });
const obsolete = removal.exports.maintain({ id: 'T1', name: 'Old scope' }, true);
removal.epoch++; accept(true); await obsolete;
assert.deepEqual(deleted, [], 'a stale confirmation cannot delete a trigger in a new context');
console.log('Quality goals passed: SFC compilation, stable retry payload, stale responses and confirmation isolation.');
