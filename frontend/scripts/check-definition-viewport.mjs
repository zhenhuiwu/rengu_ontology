// Regression source for viewport-sized definition pages. Execution requires user authorization.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { parse, compileScript, compileStyle, compileTemplate } from '@vue/compiler-sfc';

const read = path => readFileSync(new URL(`../src/pages/ontology/${path}.vue`, import.meta.url), 'utf8');
const pages = [
  'EventTypes', 'ObjectTypesBody', 'MetricsBody', 'DimensionsBody', 'GlossaryBody', 'ObjectInterfaces',
  'parts/interfaces/InterfaceMappings', 'parts/interfaces/InterfaceRules', 'parts/interfaces/InterfaceData',
  'parts/DefinitionEditor', 'parts/RelationMetricEditor',
];
for (const name of pages) {
  const { descriptor, errors } = parse(read(name), { filename: name });
  assert.deepEqual(errors, []);
  const script = compileScript(descriptor, { id: name });
  const template = compileTemplate({ source: descriptor.template.content, filename: name, id: name,
    compilerOptions: { bindingMetadata: script.bindings } });
  assert.deepEqual(template.errors, []);
  for (const style of descriptor.styles) {
    assert.deepEqual(compileStyle({ source: style.content, filename: name, id: name }).errors, []);
  }
}

const event = read('EventTypes');
const overview = event.slice(event.indexOf('class="et-body et-definition"'), event.indexOf('class="et-body et-monitor"'));
assert.doesNotMatch(overview, /EChart|et-stats|近 14 天/);
for (const viewport of ['payloadViewport', 'subscriberViewport', 'recentViewport']) {
  assert.match(event, new RegExp(`ref="${viewport}"`));
}
assert.match(event, /subscriberPage\.items/);
assert.match(event, /v-model:page="sq\.page\.value"/);
assert.doesNotMatch(event, /:scroll="\{ x: 1050 \}"/);

const object = read('ObjectTypesBody');
for (const viewport of ['propertyViewport', 'mappingViewport', 'linkViewport']) {
  assert.match(object, new RegExp(`ref="${viewport}"`));
}
assert.match(object, /ppage\.value \* PPAGE\.value/);
assert.match(object, /mpage\.value \* MPAGE\.value/);
assert.match(object, /:title="meta\.desc"/);

const metrics = read('MetricsBody');
assert.match(metrics, /key="aggregation" tab="关系聚合"/);
assert.match(metrics, /key="variants" tab="口径变体"/);
assert.match(metrics, /VARIANTS\.slice\(/);
assert.match(metrics, /ref="referenceViewport"/);
assert.doesNotMatch(metrics, /:scroll="\{ x: 680 \}"/);

const knowledge = read('GlossaryBody');
assert.match(knowledge, /key="calendar" tab="日历区间"/);
assert.match(knowledge, /key="scope" tab="适用范围"/);
assert.match(knowledge, /cur\.periods\?\.slice\(/);
assert.match(read('ObjectInterfaces'), /definition\.resolvedProperties\.slice\(/);
assert.match(read('parts/interfaces/InterfaceMappings'), /v-for="row in visibleImplementations"/);
assert.match(read('parts/interfaces/InterfaceMappings'), /v-for="row in visibleEdits"/);
assert.match(read('parts/interfaces/InterfaceRules'), /v-if="currentRule"/);
assert.match(read('parts/interfaces/InterfaceRules'), /compiledRules\?\.slice\(/);
const editor = read('parts/DefinitionEditor');
assert.doesNotMatch(editor, /definition-no-tabs|overflowY: 'auto'|v-for="\(p, index\) in properties"/);
assert.match(editor, /key="formula" tab="计算公式"/);
assert.match(editor, /key="defaults" tab="时间与维度"/);
assert.match(editor, /v-for="entry in propertyEntries"/);
assert.match(editor, /v-for="entry in levelEntries"/);
assert.match(editor, /v-for="entry in variantEntries"/);
assert.match(editor, /focusValidation\(\); message\.warning\(validation\.value\)/);
assert.doesNotMatch(editor, /level\.api === level\.api/);
assert.match(read('parts/RelationMetricEditor'), /entry in visibleMeasures/);
assert.match(read('parts/RelationMetricEditor'), /defineExpose\(\{ focusInvalid \}\)/);
console.log('Definition viewport source and compilation regressions passed.');
