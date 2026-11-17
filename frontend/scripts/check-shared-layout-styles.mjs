// Pure CSS and navigation assertions. No browser, HTTP, build output or backend.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import postcss from 'postcss';
import ts from 'typescript';
import { parse } from '@vue/compiler-sfc';

const read = path => readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8');
const tokens = postcss.parse(read('styles/tokens.css'));
const lists = postcss.parse(read('styles/side-list.css'));
function declarations(sheet, selector) {
  const values = {};
  sheet.walkRules(selector, rule => rule.walkDecls(declaration => { values[declaration.prop] = declaration.value; }));
  return values;
}
const light = declarations(tokens, ':root');
const navy = { ...light, ...declarations(tokens, 'html[data-chrome="navy"]') };
const aliases = { '--text-1': '--g10', '--text-2': '--g9', '--text-3': '--g8', '--c-2': '--g9', '--blue': '--brand' };
for (const [alias, target] of Object.entries(aliases)) {
  assert.equal(light[alias], `var(${target})`);
  assert.equal(navy[alias], `var(${target})`);
  assert.ok(light[target] && navy[target]);
  assert.notEqual(light[target], navy[target], `${alias} follows the selected palette`);
}
const fontAliases = { '--fs-12': '--font-caption', '--fs-14': '--font-body', '--fs-16': '--font-section', '--fs-20': '--font-page' };
for (const [alias, target] of Object.entries(fontAliases)) assert.equal(light[alias], `var(${target})`);
for (const [token, value] of Object.entries({ '--font-caption': '12px', '--font-body': '14px', '--font-section': '16px', '--font-page': '20px', '--fs-kpi': '24px', '--control-height': '28px' })) {
  assert.equal(light[token], value, `${token} keeps the shared type and control scale`);
}
assert.equal(declarations(tokens, '.t-14')['font-size'], 'var(--font-body)');
assert.equal(declarations(tokens, 'button, input, textarea, select')['font-size'], 'inherit');
assert.equal(declarations(lists, '.side-list').width, 'var(--list-width)');
const interfaceSource = read('pages/ontology/ObjectInterfaces.vue');
assert.match(interfaceSource, /class="panel side-list interface-sidebar"/);
assert.match(interfaceSource, /rowHeight:\s*36/);
assert.match(interfaceSource, /class="side-list-item interface-row"/);
const interfaceStyles = parse(interfaceSource).descriptor.styles.map(style => postcss.parse(style.content));
assert.ok(interfaceStyles.some(style => declarations(style, '.detail-heading').padding === 'var(--detail-header-padding)'));
assert.ok(interfaceStyles.some(style => declarations(style, '.detail-content').padding === 'var(--detail-body-padding)'));
const panel = declarations(tokens, '.panel');
const sidebar = declarations(lists, '.side-list');
assert.equal(panel.display, 'flex');
assert.equal(panel['flex-direction'], 'column');
assert.equal(sidebar['align-self'], 'stretch');
assert.equal(sidebar['min-height'], '0');
assert.equal(sidebar['max-height'], '100%');
assert.equal(sidebar.overflow, undefined, 'the sidebar does not clip its footer');
const items = declarations(lists, '.side-list-items');
assert.equal(items.flex, '1');
assert.equal(items['min-height'], '0');
assert.equal(items.overflow, 'auto');
assert.equal(declarations(lists, '.side-list-foot').flex, 'none');
assert.equal(declarations(tokens, '.ant-table-wrapper')['max-width'], '100%');
assert.equal(declarations(tokens, '.ant-table-wrapper')['min-width'], '0');
const radioFocus = declarations(tokens, '.ant-radio-button-wrapper:not(.ant-radio-button-wrapper-disabled):focus-within');
assert.deepEqual(radioFocus, { outline: '2px solid var(--brand)', 'outline-offset': '2px', 'z-index': '2' },
  'one theme-aware wrapper outline stays above adjacent checked buttons without changing their colors or borders');
assert.deepEqual(declarations(tokens, '.ant-radio-button-wrapper.ant-radio-button-wrapper-disabled:focus-within'), { outline: 'none' },
  'disabled wrappers retain their disabled appearance without a false focus outline');
tokens.walkRules(rule => {
  if (rule.selector.includes('.ant-radio-button-wrapper')) assert.doesNotMatch(rule.selector, /:has\(/);
});
tokens.walkRules(rule => {
  if (rule.selector.includes('.ant-table-') && />\s*table\b/.test(rule.selector)) {
    rule.walkDecls(declaration => assert.ok(!['width', 'min-width', 'table-layout'].includes(declaration.prop),
      `${rule.selector} must preserve the component's table sizing`));
  }
});
const wideCallers = {
  'agent/AgentAnswer.vue': ['max-content'],
};
for (const [path, expectedSizes] of Object.entries(wideCallers)) {
  const { descriptor, errors } = parse(read(path), { filename: path });
  assert.deepEqual(errors, []);
  const scrollSizes = new Set([...descriptor.template.content.matchAll(/:scroll="\{\s*x:\s*([^}]+?)\s*\}"/g)]
    .map(match => match[1].replace(/^['"]|['"]$/g, '')));
  for (const size of expectedSizes) assert.ok(scrollSizes.has(size), `${path} retains scroll.x=${size}`);
  for (const style of descriptor.styles) {
    postcss.parse(style.content).walkRules(rule => {
      if (/\.ant-table-(?:content|header|body|summary)\s*>\s*table\b/.test(rule.selector)) {
        rule.walkDecls('min-width', declaration => assert.ok(!(declaration.important && scrollSizes.has(declaration.value.replace(/px$/, ''))),
          `${path} must not replace native min-width:100% with its fixed scroll.x`));
      }
    });
  }
}
const navigation = {};
runInNewContext(ts.transpileModule(read('nav.ts'), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports: navigation });
assert.ok(navigation.OBJECT_TYPE_TAB_GROUPS.every(group => group.tabs.every(tab => tab.key !== 'history' && tab.key !== 'versions')));
for (const key of ['object-types', 'metrics', 'dimensions', 'glossary']) {
  assert.doesNotMatch(navigation.findPage(key).note, /版本历史|修改记录/);
}
assert.equal(navigation.findPage('releases').title, '变更与发布');
const objectTypes = read('pages/ontology/ObjectTypesBody.vue');
assert.doesNotMatch(objectTypes, /shownCount|\{\{ PROPS\.length \}\} 个属性/);
assert.match(objectTypes, /<AppPagination/);
assert.doesNotMatch(read('pages/functions/RealFunctions.vue'), /class="fn-meta|\{\{ item\.name \}\}<\/span>/);
assert.doesNotMatch(read('pages/ontology/EventTypes.vue'), /et-heading-meta/);
assert.doesNotMatch(read('pages/ontology/ObjectInterfaces.vue'), /class="c-2 description"/);
for (const page of ['ObjectTypesBody', 'LinkTypesBody', 'MetricsBody', 'DimensionsBody', 'GlossaryBody', 'ActionTypes', 'EventTypes', 'Rules']) {
  assert.doesNotMatch(read(`pages/ontology/${page}.vue`), /<a-segmented[^>]*:value="isDraft \? 'draft' : 'published'"/);
}
assert.doesNotMatch(objectTypes, /DIFF\[record\.api\]/);
assert.doesNotMatch(read('pages/ontology/GlossaryBody.vue'), /mark\('definition'\)|before\('definition'\)/);
const actionTypes = read('pages/ontology/ActionTypes.vue');
assert.match(actionTypes, /key="used" tab="引用规则"/);
assert.match(actionTypes, /key="monitor" tab="运行概况"/);
for (const viewport of ['paramsViewport', 'condViewport', 'usedViewport', 'editViewport', 'effectViewport', 'runsViewport']) {
  assert.ok(actionTypes.includes(`ref="${viewport}"`), `${viewport} measures its actual allocated area`);
}
assert.doesNotMatch(actionTypes, /at-ov-content|at-ov-right|at-policy-pre/);
assert.match(actionTypes, /results\.flatMap\(result => result.items\)/);
assert.match(actionTypes, /abnormalError/);
const paginationSource = read('components/AppPagination.vue');
assert.match(paginationSource, /:show-less-items="true"/);
assert.match(paginationSource, /\.pg \{[^}]*flex-wrap: wrap/);
for (const page of ['ObjectTypesBody', 'LinkTypesBody', 'MetricsBody', 'DimensionsBody', 'GlossaryBody', 'ActionTypes', 'EventTypes', 'Rules']) {
  const source = read(`pages/ontology/${page}.vue`);
  assert.doesNotMatch(source, /<span[^\n]*side-list-meta/);
  assert.doesNotMatch(source, /<a-tag[^\n]*:color="statusColor/);
}
assert.doesNotMatch(read('pages/functions/RealFunctions.vue'), /:text="fn.status"/);
console.log('Shared layout styles passed: palette aliases, full-height lists, item-only scrolling, footer, native table sizing, radio wrapper focus/disabled guards, wide callers and navigation metadata.');
