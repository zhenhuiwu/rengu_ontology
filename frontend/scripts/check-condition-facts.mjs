// Authored only. Execute after explicit user authorization.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';
const source = path => readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8');
for (const file of ['pages/ontology/parts/ConditionFacts.vue', 'pages/ontology/BusinessConditions.vue']) {
  const { descriptor, errors } = parse(source(file));
  assert.deepEqual(errors, []);
  const script = compileScript(descriptor, { id: file });
  assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: file, id: file,
    compilerOptions: { bindingMetadata: script.bindings, expressionPlugins: ['typescript'] } }).errors, []);
}
const view = source('pages/ontology/parts/ConditionFacts.vue');
assert.match(view, /configureMaintenance\(enabled, status.value.version\)/);
assert.match(view, /key !== scope\(\) \|\| request !== sequence/);
assert.match(view, /clearInterval\(timer\)/);
assert.match(view, /v-if="detail.result"/);
assert.match(view, /variant="cursor"/);
console.log('Condition fact UI source checks passed.');
