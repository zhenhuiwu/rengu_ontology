// Pure display checks: no HTTP, database, model, or browser.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { parse, compileTemplate } from '@vue/compiler-sfc';
import { renderToString } from '@vue/server-renderer';
const formatter = {};
runInNewContext(ts.transpileModule(readFileSync(new URL('../src/utils/dateTime.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText, { exports: formatter });
const { formatDateTime, formatTableValue } = formatter;
assert.equal(formatTableValue(false, 'boolean'), '否');
assert.equal(formatTableValue(true, 'boolean'), '是');
const iso = '2026-11-05T07:14:07.710833+00:00';
assert.equal(formatDateTime(iso), '2026-11-05 15:14:07');
assert.equal(formatDateTime('2026-11-05T23:14:07-05:00'), '2026-11-06 12:14:07');
assert.equal(formatDateTime('2026-11-05T07:14:07Z'), '2026-11-05 15:14:07');
assert.equal(formatDateTime('2026-11-05T07:14:07+0800'), '2026-11-05 07:14:07');
assert.equal(formatDateTime('2026-11-05T07:14:07.710833'), '2026-11-05 07:14:07');
assert.equal(formatDateTime('2026-11-05 07:14'), '2026-11-05 07:14:00');
for (const value of ['2026/11/5', '2026.11.5', '2026年11月5日']) assert.equal(formatDateTime(value), '2026-11-05');
for (const value of ['2026/11/05 07:14:07.710833+00:00', '2026.11.05T07:14:07Z', '2026年11月5日 07时14分07.710833秒+00:00']) assert.equal(formatDateTime(value), '2026-11-05 15:14:07');
assert.equal(formatDateTime('2026年11月5日7时4分'), '2026-11-05 07:04:00');
assert.equal(formatDateTime('2026.11.5 07:14'), '2026-11-05 07:14:00');
for (const value of ['05/11/2026', '20261105071407', '2026/02/30', '2026.13.05 07:14', '2026年11月5日25时4分', '2026年11月5日7时64分', '发生于2026/11/05 07:14:07Z']) assert.equal(formatDateTime(value), value);
for (const value of ['2026-11-05', '2026-02-30T07:14:07Z', '2026-11-05T24:00:00Z', '2026-11-05T07:14:07+25:00', 'ACT-20261105-001', `发生于${iso}`, `https://example.com/${iso}`]) assert.equal(formatDateTime(value), value);
assert.equal(formatTableValue(iso, 'text'), iso);
assert.equal(formatTableValue(iso, 'timestamp'), '2026-11-05 15:14:07');
assert.equal(formatTableValue(iso), '2026-11-05 15:14:07');
assert.equal(formatTableValue('2026-11-05', 'date'), '2026-11-05');
assert.equal(formatTableValue('2026/11/05 07:14:07+00:00', 'timestamp'), '2026-11-05 15:14:07');
assert.equal(formatTableValue('2026.11.5', 'date'), '2026-11-05');
for (const value of ['2026/11/05 07:14:07+00:00', '2026年11月5日7时4分']) {
  assert.equal(formatTableValue(value, 'text'), value);
  assert.equal(formatTableValue(value), value, 'untyped fallback stays limited to complete ISO timestamps');
}
assert.equal(formatTableValue(1793862847, 'timestamp'), 1793862847, 'numeric values are never guessed as epoch timestamps');
const source = readFileSync(new URL('../src/pages/qa/components/QaResultView.vue', import.meta.url), 'utf8').match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
const props = vue.reactive({ table: { columns: [{ key: 'at', title: '时间', dataType: 'timestamp' }, { key: 'n', title: '数量' }], items: [{ at: iso, n: 2 }] }, question: '折线图', sessionId: 'S1', turnId: 'T1' });
const output = {};
runInNewContext(ts.transpileModule(`${source}\nexport {rows,chartData,option};`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText, {
  exports: output, defineProps: () => props, localStorage: { getItem: () => null },
  require: name => name === 'vue' ? { ...vue, watch() {} } : name === '@/utils/dateTime' ? formatter : name === '@/stores/auth' ? { useAuthStore: () => ({ user: { code: 'U1' } }) } : name === '@/api/http' ? { currentApiContext: () => ({ ontologyId: '8' }) } : {},
});
assert.equal(output.rows.value[0].at, '2026-11-05 15:14:07');
assert.equal(props.table.items[0].at, iso, 'display must not mutate the original response');
assert.equal(output.chartData.value.names[0], iso, 'chart categories retain original identity');
assert.equal(output.option.value.xAxis.axisLabel.formatter(iso), '2026-11-05 15:14:07');
assert.equal(output.option.value.xAxis.axisPointer.label.formatter({ value: iso }), '2026-11-05 15:14:07', 'default chart tooltip shares the displayed axis label');
assert.equal(output.option.value.series[0].data[0], 2);
props.table.columns[0].dataType = 'text';
assert.equal(output.rows.value[0].at, iso, 'new query text metadata preserves an ISO-shaped string or identifier');
assert.equal(output.option.value.xAxis.axisLabel.formatter(iso), iso);
assert.equal(output.option.value.xAxis.axisPointer.label.formatter({ value: iso }), iso);

const sourceSfc = parse(readFileSync(new URL('../src/pages/qa/components/QaQuerySources.vue', import.meta.url), 'utf8')).descriptor;
const sourceRender = {}, compiledSource = compileTemplate({ source: sourceSfc.template.content,
  filename: 'QaQuerySources.vue', id: 'query-sources' });
assert.deepEqual(compiledSource.errors, []);
runInNewContext(ts.transpileModule(compiledSource.code, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText,
  { exports: sourceRender, require: () => vue });
const sourceTree = ts.createSourceFile('sources.ts', sourceSfc.scriptSetup.content, ts.ScriptTarget.Latest, true);
const sourceBindings = sourceTree.statements.flatMap(node => ts.isVariableStatement(node)
  ? node.declarationList.declarations.filter(item => ts.isIdentifier(item.name)).map(item => item.name.text)
  : ts.isFunctionDeclaration(node) && node.name ? [node.name.text] : []);
async function renderSources(sources) {
  const state = {}, props = { sources };
  runInNewContext(ts.transpileModule(sourceSfc.scriptSetup.content + `\nexport { ${sourceBindings.join(',')} };`,
    { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText,
  { exports: state, defineProps: () => props, require: name => name === 'vue' ? vue : formatter });
  const app = vue.createSSRApp({ setup: () => ({ ...state, execution: undefined }), render: sourceRender.render });
  return (await renderToString(app)).replace(/<!--[\s\S]*?-->|<[^>]*>/g, '').replace(/\s+/g, ' ');
}
const captured = { sourceType: 'PostgreSQL', objectType: 'Equipment', dataVersion: 7,
  readAt: '2026-11-11T01:49:52Z', dataUpdatedAt: '2026-11-06T00:38:07Z', dataCheckedAt: '2026-11-06T00:38:07Z',
  cdc: { phase: 'reconnecting' } };
const original = JSON.stringify(captured);
const capturedText = await renderSources([captured]);
assert.match(capturedText, /读取时间：2026-11-11 09:49:52/);
assert.match(capturedText, /捕获数据更新时间：2026-11-06 08:38:07/);
assert.match(capturedText, /CDC重连中/); assert.match(capturedText, /实时新鲜度未核验.*仅代表已捕获数据/);
assert.equal(JSON.stringify(captured), original, 'archived source evidence is never mutated or replaced');
const checkedOnly = await renderSources([{ objectType: 'Legacy', dataCheckedAt: captured.dataCheckedAt }]);
assert.match(checkedOnly, /捕获数据核验时间：2026-11-06 08:38:07/);
assert.doesNotMatch(checkedOnly, /读取时间|实时新鲜度未核验/);
for (const cdc of [undefined, null, {}, { phase: 'streaming' }]) {
  assert.doesNotMatch(await renderSources([{ ...captured, cdc }]), /CDC重连中|实时新鲜度未核验/);
}
const pausedCapture = await renderSources([{ ...captured, cdc: { phase: 'paused' } }]);
assert.match(pausedCapture, /实时新鲜度未核验/); assert.doesNotMatch(pausedCapture, /CDC重连中/);
assert.match(await renderSources([{ objectType: 'OldWithoutTimes' }]), /OldWithoutTimes/);
assert.equal(await renderSources([]), '');
console.log('Datetime/source display passed: timezone, immutable rows, chart labels, distinct read/capture times and archived CDC evidence without live reads.');
