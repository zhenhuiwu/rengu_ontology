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
    assert.match(descriptor.template.content, /<CatalogPage/);
    assert.match(descriptor.template.content, /<DetailPage/);
    assert.match(descriptor.template.content, /<FormModal/);
    assert.doesNotMatch(descriptor.template.content, /:open="secondaryOpen"|class="secondary-tabs"|1180px/);
    const detailStart = descriptor.template.content.indexOf('<DetailPage');
    const detailEnd = descriptor.template.content.indexOf('</DetailPage>', detailStart);
    const detail = descriptor.template.content.slice(detailStart, detailEnd > detailStart ? detailEnd : undefined);
    assert.doesNotMatch(detail, /<EChart/);
  }
}
const overview = read('pages/ontology/OntologyOverview.vue');
assert.doesNotMatch(overview, /class="oo-cards"|fetchOverview\(\)/);
assert.match(overview, /title="本体维护记录"/);
assert.match(read('pages/data/DataQuality.vue'), /<CatalogPage/);
console.log('Build configuration and secondary records source checks passed.');
