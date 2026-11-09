// Actual policy editor model: no writes, no auto-enablement and no silent normalization of old records.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { parse, compileTemplate } from '@vue/compiler-sfc';
const filename = 'ActionPolicyEditor.vue';
const sfc = parse(readFileSync(new URL('../src/pages/ontology/parts/ActionPolicyEditor.vue', import.meta.url), 'utf8'));
assert.equal(sfc.errors.length, 0);
assert.equal(compileTemplate({ source: sfc.descriptor.template.content, filename, id: filename }).errors.length, 0);
const code = ts.transpileModule(`${sfc.descriptor.scriptSetup.content}\nexport { text, policy, mode, limit, validate };`, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
function editor(initial) {
  const exports = {};
  runInNewContext(code, { exports, defineProps: () => ({ initial, params: [{ api: 'amount', name: '金额', type: '金额' }] }), defineExpose() {}, require: () => vue });
  return exports;
}
const original = { mode: 'confirm', unknown: { preserve: null } };
const invalid = editor(original);
assert.equal(JSON.stringify(JSON.parse(invalid.text.value)), JSON.stringify(original));
assert.equal(invalid.validate(), false, 'unknown old fields are retained, not silently normalized');
const edit = editor({ mode: 'confirm', overflow: 'stage' });
assert.equal(edit.policy.value.mode, 'confirm');
edit.mode('auto'); assert.equal(edit.validate(), false, 'auto needs an explicit daily limit');
edit.limit('dailyCount', 3); assert.equal(edit.validate(), true);
edit.text.value = JSON.stringify({ mode: 'auto', limits: { dailyCount: 3, amount: { param: 'amount', max: 0 } } });
assert.equal(edit.validate(), true, 'zero amount cap is legal');
edit.text.value = JSON.stringify({ mode: 'auto', limits: { dailyCount: 0 } }); assert.equal(edit.validate(), false);
edit.text.value = JSON.stringify({ mode: 'confirm', callers: [] }); assert.equal(edit.validate(), false);
edit.text.value = JSON.stringify({ mode: 'confirm', callers: null, limits: null }); assert.equal(edit.validate(), true);
edit.text.value = JSON.stringify({ mode: 'auto', limits: { dailyCount: 3 } }); edit.mode('suggest');
assert.equal(edit.policy.value.limits, undefined); assert.equal(edit.validate(), true);
console.log('Action policy editor passed: raw preservation, safe confirm, explicit auto limits, JSON/control roundtrip, nullable optional fields.');

// Action-only editors use the authorized catalog marker without a functions:view request.
const valueSource = parse(readFileSync(new URL('../src/pages/ontology/parts/ActionValueSource.vue', import.meta.url), 'utf8'));
assert.deepEqual(valueSource.errors, []);
const valueSourceCode = ts.transpileModule(`${valueSource.descriptor.scriptSetup.content}\nexport { selected, functionOptions, changeFunction };`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
let ontologyContext = 'ontology-1';
function functionEditor(initial, functions) {
  const output = {}, model = vue.ref(structuredClone(initial));
  let exposed;
  const scope = vue.effectScope();
  scope.run(() => runInNewContext(valueSourceCode, {
    exports: output, defineProps: () => ({ params: [], functions }), defineModel: () => model,
    defineExpose: value => { exposed = value; },
    require: name => {
      if (name === 'vue') return vue;
      assert.equal(name, '@/api/action', 'the action editor must not request the function API');
      return { actionContextKey: () => ontologyContext };
    },
  }));
  return { ...output, model, validate: () => exposed.validate(), stop: () => scope.stop() };
}
const contracts = [
  { id: 'calculate', name: '计算', version: 'v1.9.0', current: false, inputs: [{ name: 'previous', type: 'number' }] },
  { id: 'calculate', name: '计算', version: 'v1.10.0', current: true, inputs: [{ name: 'amount', type: 'number' }] },
];
const oldBinding = { function: 'calculate', version: 'v1.9.0', inputs: { previous: { value: 7 } } };
const bindingEditor = functionEditor(oldBinding, contracts);
await vue.nextTick();
assert.equal(JSON.stringify(bindingEditor.model.value), JSON.stringify(oldBinding), 'loading preserves the exact historical binding');
assert.equal(bindingEditor.selected.value.version, 'v1.9.0');
assert.equal(bindingEditor.functionOptions.value.length, 1, 'history is not a selectable revision');
bindingEditor.changeFunction('calculate');
assert.equal(bindingEditor.model.value.version, 'v1.10.0', 'explicit selection follows current, not the first array row');
assert.equal(JSON.stringify(bindingEditor.model.value.inputs), '{"amount":{"param":""}}');
assert.equal(bindingEditor.validate(), true);
bindingEditor.changeFunction('missing');
assert.equal(bindingEditor.model.value.invalid, true);
assert.equal(bindingEditor.validate(), false);
bindingEditor.stop();
const unavailable = functionEditor(oldBinding, [contracts[0]]);
unavailable.changeFunction('calculate');
assert.equal(unavailable.model.value.version, 'v1.9.0', 'a missing current contract never rewrites a saved revision');
assert.equal(unavailable.validate(), false);
unavailable.stop();
const missingRevision = functionEditor(oldBinding, [{ ...contracts[1], version: '' }]);
missingRevision.changeFunction('calculate');
assert.equal(missingRevision.model.value.version, 'v1.9.0');
assert.equal(missingRevision.validate(), false, 'a current marker must include a fixed revision');
missingRevision.stop();
const isolated = functionEditor(oldBinding, contracts);
ontologyContext = 'ontology-2';
isolated.changeFunction('calculate');
assert.equal(isolated.model.value.version, 'v1.9.0');
assert.equal(isolated.validate(), false, 'another ontology cannot reuse the captured catalog');
isolated.stop();
console.log('Action function catalog passed: explicit current marker, historical preservation, missing-contract gate and context isolation.');
