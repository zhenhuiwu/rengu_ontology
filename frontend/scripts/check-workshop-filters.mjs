// Run from frontend when regression checks are authorized.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';

const component = readFileSync(new URL('../src/pages/qa/pages/WorkshopFilters.vue', import.meta.url), 'utf8');
const source = component.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
const compilerOptions = { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 };
const references = {};
const referenceSource = readFileSync(new URL('../src/pages/qa/pages/workshopReference.ts', import.meta.url), 'utf8');
runInNewContext(ts.transpileModule(referenceSource, { compilerOptions }).outputText, { exports: references });
const { outputText } = ts.transpileModule(source + '\nexport { field, value, options, op, tagDraft };', {
  compilerOptions,
});
const properties = [
  { api: 'state', name: '状态', type: 'enum', filterable: true },
  { api: 'count', name: '数量', type: 'integer', filterable: true },
  { api: 'flag', name: '开关', type: 'boolean', filterable: true },
];
const props = vue.reactive({ objectType: 'known_type', properties, modelValue: {} });
const layout = {}, exports = {};
const dependencies = {
  vue,
  '@/api/http': { currentApiContext: () => ({ ontologyId: 'workspace' }) },
  './WorkshopObjectSelect.vue': {},
  './workshopReference': references,
  '@/api/qaObjects': { exploreSearch: async () => ({
    facets: [{ key: 'state', kind: 'enum', values: [{ value: '开放', count: 2 }] }],
  }) },
};

runInNewContext(outputText, {
  exports, AbortController,
  require: name => dependencies[name],
  defineProps: () => props,
  defineEmits: () => (event, value) => { if (event === 'update:modelValue') props.modelValue = value; },
  defineExpose: methods => Object.assign(layout, methods),
});

exports.field.value = 'state';
assert.equal(layout.commitPending(), false, 'Apply should keep an incomplete condition visible');
await new Promise(resolve => setImmediate(resolve));
assert.equal(exports.options.value[0].value, '开放', 'Options should come from the authorized enum facet');
exports.value.value = '开放';
assert.equal(layout.commitPending(), true, 'Apply should commit a complete condition without a separate Add click');
assert.equal(props.modelValue.state.value, '开放');
assert.equal(layout.commitPending(), true, 'No pending condition should permit applying the saved selections');

exports.field.value = 'count';
exports.op.value = 'in';
exports.tagDraft.value = '12，15';
assert.equal(layout.commitPending(), true, 'Apply should include the pending uncommitted list input');
assert.deepEqual([...props.modelValue.count.value], [12, 15]);

exports.field.value = 'flag';
exports.value.value = false;
assert.equal(layout.commitPending(), true);
assert.equal(props.modelValue.flag.value, false, 'A selected false value is a complete condition');
