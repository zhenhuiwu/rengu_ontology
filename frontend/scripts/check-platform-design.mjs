import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import postcss from 'postcss';
import { parse, compileScript, compileStyle, compileTemplate } from '@vue/compiler-sfc';

const read = path => readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8');
const exports = {};
runInNewContext(ts.transpileModule(read('theme.ts'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText, { exports, require: name => name === 'vue' ? vue : { theme: { darkAlgorithm: {} } } });

const original = {
  light: { brand:'#1f5fd1', brandBg:'#e8effb', g1:'#ffffff', g2:'#fafafa', g3:'#f5f5f5', g4:'#f0f0f0', g5:'#e5e6e8', g6:'#d9d9d9', g7:'#bfbfbf', g8:'#6E6E6E', g9:'#595959', g10:'#262626' },
  navy: { brand:'#2563EB', brandBg:'#243A66', g1:'#212D4B', g2:'#1D2845', g3:'#19233C', g4:'#2B395D', g5:'#3A4C70', g6:'#4E638D', g7:'#8EA0C0', g8:'#B7C4DA', g9:'#D5DEEE', g10:'#F4F7FC' },
};
const sheet = postcss.parse(read('styles/tokens.css'));
function variables(selector) {
  const values = {};
  sheet.walkRules(selector, rule => rule.walkDecls(d => { values[d.prop] = d.value; }));
  return values;
}
const root = variables(':root');
const navy = variables('html[data-chrome="navy"]');
for (const [key,value] of Object.entries(original.light)) {
  assert.equal(exports.colors[key], value, `the original light ${key} is fixed`);
  assert.equal(root[`--${key === 'brandBg' ? 'brand-bg' : key}`], value);
}
exports.applyChrome('navy');
for (const [key,value] of Object.entries(original.navy)) {
  assert.equal(exports.colors[key], value, `the original navy ${key} is fixed`);
  assert.equal(navy[`--${key === 'brandBg' ? 'brand-bg' : key}`], value);
}
assert.equal(root['--font-body'], '14px');
assert.equal(root['--font-caption'], '12px');
assert.equal(root['--surface-panel'], 'var(--g1)');
assert.equal(root['--surface-canvas'], 'var(--g3)');
assert.equal(exports.lightTheme.token.fontSize, 14);
assert.equal(exports.navyTheme.token.fontSize, 14);
assert.equal(exports.lightTheme.components.Table.cellFontSizeSM, 14);
assert.equal(exports.navyTheme.components.Table.cellFontSizeSM, 14);

for (const file of ['ontology/BusinessConditions', 'qa/components/QaGoalReply', 'qa/components/QaReplyText', 'office/OfficeMaintenance', 'qa/BusinessGoals', 'qa/components/GoalDetail']) {
  const filename = `${file}.vue`;
  const { descriptor, errors } = parse(read(`pages/${filename}`));
  assert.deepEqual(errors, []);
  const script = compileScript(descriptor, { id:filename });
  assert.deepEqual(compileTemplate({ source:descriptor.template.content, filename, id:filename,
    compilerOptions:{bindingMetadata:script.bindings} }).errors, []);
  for (const style of descriptor.styles) assert.deepEqual(compileStyle({source:style.content, filename, id:filename, scoped:style.scoped}).errors, []);
}
const conditions = read('pages/ontology/BusinessConditions.vue');
for (const tab of ['核验对象', '观察记录', '条件定义']) assert.ok(conditions.includes(tab));
assert.match(conditions, /<CatalogPage/);
assert.match(conditions, /<DetailPage/);
assert.match(conditions, /<FormModal/);
for (const control of ["control(selected, 'publish')", "control(selected, 'delete')", 'copyReference', 'nextObjects', 'next']) assert.ok(conditions.includes(control));
assert.match(read('components/GroupedTabs.vue'), /font-size: var\(--font-body\)/);
console.log('Platform design passed: exact original palettes, 14px body typography, shared surfaces, styles and working definition tabs.');
