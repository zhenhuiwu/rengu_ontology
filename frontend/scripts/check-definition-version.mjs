// Execute the shared formatter without loading the app, HTTP or business data.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { computed, ref } from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const source = readFileSync(new URL('../src/composables/useDefinitionVersion.ts', import.meta.url), 'utf8');
const tree = ts.createSourceFile('useDefinitionVersion.ts', source, ts.ScriptTarget.Latest, true);
const formatter = tree.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === 'formatDefinitionVersion');
assert.ok(formatter);
const exports = {};
runInNewContext(ts.transpileModule(formatter.getText(tree), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports });
const format = exports.formatDefinitionVersion;
assert.equal(format(null, 'v2026.11.4'), '已保存生效');
assert.equal(format(null, 'v2026.11.4', 'v2026.11.1'), '已保存生效');
assert.equal(format('v2026.10.1', 'v2026.11.4', 'v2026.11.1'), '本体历史快照（只读）');
assert.equal(format('v2026.10.1', 'v2026.11.9', 'v2026.11.8', true), '本体历史快照（只读）');
assert.equal(format(null, 'v2026.11.4', undefined, true), '草稿视图（未保存生效）');
assert.ok(!format(null, 'v2026.11.4').includes('CR-'));
for (const name of ['ObjectTypesBody', 'LinkTypesBody', 'DimensionsBody', 'GlossaryBody', 'MetricsBody', 'ActionTypes', 'EventTypes']) {
  const filename = `${name}.vue`;
  const source = readFileSync(new URL(`../src/pages/ontology/${filename}`, import.meta.url), 'utf8');
  const { descriptor, errors } = parse(source, { filename });
  assert.deepEqual(errors, [], filename);
  const script = compileScript(descriptor, { id: name });
  assert.doesNotMatch(descriptor.template.content, /tab="版本历史"|tab="修改记录"/, `${filename}: entity history is removed`);
  assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename, id: name, compilerOptions: { bindingMetadata: script.bindings } }).errors, [], filename);
}
const metricSource = parse(readFileSync(new URL('../src/pages/ontology/MetricsBody.vue', import.meta.url), 'utf8')).descriptor.scriptSetup.content;
const metricTree = ts.createSourceFile('MetricsBody.ts', metricSource, ts.ScriptTarget.Latest, true);
const displayDefinition = metricTree.statements.find(node => ts.isVariableStatement(node)
  && node.declarationList.declarations.some(declaration => declaration.name.getText() === 'DISPLAY_DEF'));
assert.ok(displayDefinition);
for (const real of [true, false]) {
  const output = {};
  runInNewContext(ts.transpileModule(`${displayDefinition.getText(metricTree)}\nexport { DISPLAY_DEF };`, {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText, { exports: output, computed, ref, isStaticReal: () => real,
    DEF: ref([{ k: '单位', v: '台' }, { k: '生效版本', v: 'v3 · 随本体发布' }]),
    rawDefinition: ref({}), isDraft: ref(false) });
  assert.equal(JSON.stringify(output.DISPLAY_DEF.value), '[{"k":"单位","v":"台"}]', 'legacy metadata must not reintroduce a metric version');
}
console.log('Definition status and seven SFCs passed: no element version/history display, whole-ontology historical isolation and draft.');
