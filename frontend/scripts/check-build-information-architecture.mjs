// Source regression. Run only after the user authorizes validation.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { parse, compileScript, compileTemplate, compileStyle } from '@vue/compiler-sfc';

const files = ['pages/ontology/ActionTypes.vue', 'pages/ontology/EventTypes.vue', 'pages/functions/RealFunctions.vue', 'pages/ontology/OntologyOverview.vue', 'pages/data/DataQuality.vue'];
const read = file => readFileSync(new URL(`../src/${file}`, import.meta.url), 'utf8');
for (const file of files) {
  const { descriptor, errors } = parse(read(file), { filename: file });
  assert.deepEqual(errors, []);
  const script = compileScript(descriptor, { id: file });
  assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: file, id: file, compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
  for (const style of descriptor.styles) assert.deepEqual(compileStyle({ source: style.content, filename: file, id: file }).errors, []);
  if (file.includes('ActionTypes') || file.includes('EventTypes') || file.includes('RealFunctions')) {
    const primary = descriptor.template.content.split(/<a-drawer[^>]*:open="secondaryOpen"/)[0];
    assert.doesNotMatch(primary, /<EChart|key="monitor"|key="runs"|key="stats"|key="invocations"/);
    assert.match(descriptor.template.content, /class="secondary-tabs"/);
    assert.match(descriptor.template.content, /v-model:active[Kk]ey="configTab"|v-model:active-key="configTab"/);
  }
}
const overview = read('pages/ontology/OntologyOverview.vue');
assert.doesNotMatch(overview, /class="oo-cards"|fetchOverview\(\)/);
assert.match(overview, /title="本体维护记录"/);
assert.match(read('pages/data/DataQuality.vue'), /:open="summaryOpen"/);
console.log('Build configuration and secondary records source checks passed.');
