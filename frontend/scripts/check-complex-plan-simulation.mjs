// Authored checks. Execute only after explicit user authorization.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';
for (const file of ['pages/ontology/parts/ActionSimulationEditor.vue', 'pages/qa/components/GoalPlanValidation.vue']) {
  const source = readFileSync(new URL(`../src/${file}`, import.meta.url), 'utf8');
  const { descriptor, errors } = parse(source);
  assert.deepEqual(errors, []);
  const script = compileScript(descriptor, { id: file });
  assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: file, id: file,
    compilerOptions: { bindingMetadata: script.bindings, expressionPlugins: ['typescript'] } }).errors, []);
}
const read = file => readFileSync(new URL(`../src/${file}`, import.meta.url), 'utf8');
assert.match(read('pages/qa/components/GoalPlanValidation.vue'), /conditional: '情景推演已完成'/);
assert.match(read('pages/qa/components/GoalPlanValidation.vue'), /current.scenarios/);
assert.match(read('pages/ontology/parts/ActionSimulationEditor.vue'), /expected|lockVersion/);
assert.match(read('pages/ontology/parts/ActionSimulationEditor.vue'), /useUnsavedGuard/);
assert.match(read('pages/ontology/ActionTypes.vue'), /<ActionSimulationEditor/);
console.log('Complex plan simulation UI source checks passed.');
