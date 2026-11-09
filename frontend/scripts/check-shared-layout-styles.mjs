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
  'pages/data/Connections.vue': ['1110'],
  'pages/data/SourceSyncPanel.vue': ['1050'],
  'pages/admin/Roles.vue': ['850', '700', '880'],
  'pages/admin/ApiKeys.vue': ['1440'],
  'pages/admin/AuditLog.vue': ['1080'],
  'pages/ontology/MetricsBody.vue': ['680'],
  'pages/functions/FunctionInvocations.vue': ['1000'],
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
console.log('Shared layout styles passed: palette aliases, full-height lists, item-only scrolling, footer, native table sizing, radio wrapper focus/disabled guards, wide callers and navigation metadata.');
