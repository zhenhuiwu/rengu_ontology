// Run with the repository's frontend regression checks after authorization.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';

const compilerOptions = { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 };
function load(file, dependencies = {}) {
  const code = readFileSync(new URL(file, import.meta.url), 'utf8');
  const exports = {};
  runInNewContext(ts.transpileModule(code, { compilerOptions }).outputText, {
    exports, require: id => dependencies[id],
  });
  return exports;
}
const reference = load('../src/pages/qa/pages/workshopReference.ts');
const { scenarioActionDefaults, scenarioActionPayload } = load('../src/pages/qa/scenarios/scenarioAction.ts',
  { '../pages/workshopReference': reference });
const form = {
  actionId: 'action', version: 'v1', targetObjectType: 'object',
  params: [
    { api: 'count', name: '数量', type: '整数', required: true, defaultValue: '0', options: [] },
    { api: 'active', name: '启用', type: '布尔', required: true, defaultValue: 'false', options: [] },
    { api: 'statuses', name: '状态', type: '枚举列表', required: false, defaultValue: '', options: ['待核实', '已完成'] },
  ],
};
const defaults = scenarioActionDefaults(form);
assert.equal(defaults.count, 0);
assert.equal(defaults.active, false);
const selected = scenarioActionPayload(form, '42', { ...defaults, statuses: ['已完成'] });
assert.equal(selected.objectId, '42');
assert.equal(selected.params.active, false);
assert.deepEqual([...selected.params.statuses], ['已完成']);
assert.throws(() => scenarioActionPayload(form, '42', { ...defaults, statuses: ['自行输入'] }), /已发布选项/);
assert.throws(() => scenarioActionPayload(form, undefined, defaults), /目标对象/);
assert.equal(scenarioActionPayload({ ...form, createOnly: true }, undefined, defaults).objectId, '__new__');

const comparisonComponent = readFileSync(new URL('../src/pages/qa/scenarios/ScenarioResults.vue', import.meta.url), 'utf8');
const comparisonScript = comparisonComponent.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
const comparisonExports = {};
const metric = { id: 'count', name: '数量', before: 8, after: 9, delta: '1' };
const result = metrics => ({ changes: [], relations: [], rules: [], conditions: [], metrics });
const comparisonProps = { left: result([metric]), right: result([]) };
runInNewContext(ts.transpileModule(`${comparisonScript}\nexport { results, shown, showBaseline, changed };`, { compilerOptions }).outputText, {
  exports: comparisonExports,
  require: () => ({ computed: get => ({ get value() { return get(); } }), ref: value => ({ value }) }),
  defineProps: () => comparisonProps,
});
const { results, shown, showBaseline, changed } = comparisonExports;
assert.equal(shown(results.value.metrics[0].right?.value), '未核验');
assert.equal(showBaseline(results.value.metrics[0]), '8');
comparisonProps.right = result([{ ...metric, before: 10, after: null, afterStatus: 'unknown' }]);
assert.equal(showBaseline(results.value.metrics[0]), '基线有差异');
assert.equal(shown(null, results.value.metrics[0].right.valueUnknown), '未核验');
assert.equal(shown(null, false), '空');
assert.equal(changed({ baseline: '1', value: '1', delta: '1E-500' }), true);
