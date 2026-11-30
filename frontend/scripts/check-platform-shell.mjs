import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import * as vue from 'vue';
import ts from 'typescript';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const read = path => readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8');
const files = ['layouts/TopBar.vue', 'layouts/SideNav.vue', 'layouts/AppLayout.vue', 'components/PageHeader.vue'];
const parsed = new Map();
for (const file of files) {
  const { descriptor, errors } = parse(read(file));
  assert.deepEqual(errors, []);
  const script = compileScript(descriptor, { id: file });
  assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: file, id: file,
    compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
  parsed.set(file, descriptor);
}
function functions(file, names, globals) {
  const source = parsed.get(file).scriptSetup.content;
  const ast = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true);
  const selected = ast.statements.filter(node => ts.isFunctionDeclaration(node) && names.includes(node.name?.text)
    || ts.isVariableStatement(node) && node.declarationList.declarations.some(declaration => names.includes(declaration.name.getText(ast))));
  const exports = {};
  runInNewContext(ts.transpileModule(selected.map(node => node.getText(ast)).join('\n')
    + `\nObject.assign(exports,{${names.join(',')}});`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText,
  { exports, ...globals });
  return exports;
}

const navigations = [], closes = [];
const search = functions('layouts/TopBar.vue', ['searchOptions', 'options', 'onSelect'], {
  computed: vue.computed,
  q: vue.ref('资产'),
  searchTypes: vue.ref([]),
  objectHits: vue.ref([]),
  pageList: [
    { key: 'allowed', title: '资产查询', module: { title: '本体' } },
    { key: 'hidden', title: '资产管理', module: { title: '管理' } },
  ],
  preview: { canPage: key => key === 'allowed' },
  app: { ontologyId: '23', canPage: () => true },
  router: { push: route => { navigations.push(route); } },
  closeSearch: restore => closes.push(restore),
});
assert.deepEqual(Array.from(search.options(), option => option.value), ['page:allowed', 'ask:资产']);
search.onSelect('page:hidden');
search.onSelect('unexpected:input');
assert.equal(navigations.length, 0);
search.onSelect('page:allowed');
search.onSelect('ask:设备有多少台');
assert.deepEqual(navigations.map(route => JSON.parse(JSON.stringify(route))), [
  { name: 'allowed', query: { ontology: '23' } },
  { name: 'qa-workbench', query: { ontology: '23', q: '设备有多少台' } },
]);
assert.deepEqual(closes, [false, false]);
let focusCalls = 0;
const searchOpen = vue.ref(true), q = vue.ref('pending');
const focus = functions('layouts/TopBar.vue', ['closeSearch'], {
  searchOpen, q, nextTick: callback => callback(), searchTrigger: vue.ref({ focus: () => focusCalls++ }),
});
focus.closeSearch();
assert.equal(searchOpen.value, false);
assert.equal(q.value, '');
assert.equal(focusCalls, 1);
focus.closeSearch(false);
assert.equal(focusCalls, 1);

const header = parsed.get('components/PageHeader.vue').scriptSetup.content;
const headerExports = {};
runInNewContext(ts.transpileModule(header.replace("import { computed } from 'vue';", '')
  + '\nObject.assign(exports,{ancestors});', { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText,
{ exports: headerExports, computed: vue.computed,
  defineProps: () => ({ title: '对象类型', crumbs: [{ title: '构建' }, { title: '本体' }, { title: '对象类型' }] }) });
assert.deepEqual(Array.from(headerExports.ancestors.value, crumb => crumb.title), ['构建', '本体']);

const compactWorkbench = vue.ref(true), navigationDrawer = vue.ref(true), navigationCollapsed = vue.ref(true);
const nav = functions('layouts/AppLayout.vue', ['closeWorkbenchNavigation', 'afterNavigationChange', 'toggleWorkbenchNavigation'], {
  compactWorkbench, navigationDrawer, navigationCollapsed,
  returnNavigationFocus: false,
  navigationTrigger: vue.ref({ focus: () => focusCalls++ }),
});
nav.closeWorkbenchNavigation();
assert.equal(navigationDrawer.value, false);
nav.afterNavigationChange(false);
assert.equal(focusCalls, 2);
nav.afterNavigationChange(false);
assert.equal(focusCalls, 2);
compactWorkbench.value = false;
nav.toggleWorkbenchNavigation();
assert.equal(navigationCollapsed.value, false);

const visiblePages = vue.reactive(new Set(['connections', 'functions', 'metrics', 'loose']));
const sideArea = vue.ref({ modules: [
  { key: 'data', title: '数据接入', pages: [{ key: 'connections', title: '数据连接' }, { key: 'hidden-source', title: '隐藏连接' }] },
  { key: 'ontology', title: '本体', pages: [
    { key: 'functions', title: '函数', group: '资源' },
    { key: 'metrics', title: '指标', group: '语义' },
    { key: 'loose', title: '独立页面' },
  ] },
  { key: 'hidden-module', title: '隐藏模块', pages: [{ key: 'hidden-page', title: '隐藏页面' }] },
] });
const sideAreaKey = vue.ref('build');
const sidebarApp = vue.reactive({
  ontologyId: '23', navigationClosedGroups: { use: [], build: [], admin: [] },
  canPage: () => true,
  setNavigationClosedGroups(area, keys) { this.navigationClosedGroups[area] = [...keys]; },
});
const selectedPage = vue.ref({ key: 'functions' });
const sideNavigations = [];
const sidebar = () => functions('layouts/SideNav.vue', ['items', 'groupKeys', 'selectedKeys', 'closedKeys', 'openKeys', 'setClosed', 'toggleGroup', 'selectedGroup', 'navigationRows', 'navigate'], {
  computed: vue.computed, app: sidebarApp,
  pv: { canPage: key => visiblePages.has(key) },
  area: sideArea, areaKey: sideAreaKey, currentPage: selectedPage,
  PAGES: sideArea.value.modules.flatMap(module => module.pages),
  router: { push: route => sideNavigations.push(route) },
});
const desktopSide = sidebar(), drawerSide = sidebar();
assert.deepEqual(Array.from(desktopSide.openKeys.value), ['data', 'ontology-资源', 'ontology-语义'], 'groups start expanded');
assert.deepEqual(Array.from(desktopSide.items.value, item => item.key), ['data', 'ontology-资源', 'ontology-语义', 'loose']);
assert.ok(desktopSide.selectedGroup('ontology-资源'), 'the current page marks its group');
assert.ok(!desktopSide.selectedGroup('data'));
desktopSide.toggleGroup('data');
assert.deepEqual(Array.from(drawerSide.openKeys.value), ['ontology-资源', 'ontology-语义'], 'desktop and drawer share closed groups');
drawerSide.toggleGroup('data');
assert.deepEqual(Array.from(desktopSide.openKeys.value), ['data', 'ontology-资源', 'ontology-语义'], 'a closed group reopens');
desktopSide.toggleGroup('ontology-语义');
sideAreaKey.value = 'admin';
assert.deepEqual(Array.from(desktopSide.openKeys.value), ['data', 'ontology-资源', 'ontology-语义'], 'each area keeps its own closed groups');
sideAreaKey.value = 'build';
assert.deepEqual(Array.from(desktopSide.openKeys.value), ['data', 'ontology-资源'], 'returning to an area retains the user choice');
visiblePages.delete('functions');
assert.deepEqual(Array.from(desktopSide.openKeys.value), ['data'], 'withdrawn groups stay hidden');
assert.deepEqual(Array.from(desktopSide.navigationRows.value, row => row.key), ['data', 'connections', 'ontology-语义', 'loose'],
  'closed groups keep their heading only');
assert.equal(desktopSide.navigationRows.value.find(row => row.key === 'connections').parent, '数据接入');
visiblePages.add('functions');
desktopSide.navigate({ key: 'hidden-source' });
desktopSide.navigate({ key: 'connections' });
assert.deepEqual(sideNavigations.map(route => JSON.parse(JSON.stringify(route))), [{ name: 'connections', query: { ontology: '23' } }]);
assert.match(read('stores/app.ts'), /navigationClosedGroups:\s*\{ use: \[\], build: \[\], admin: \[\] \}/);
assert.match(parsed.get('layouts/SideNav.vue').template.content, /:aria-expanded="item.group \? openKeys.includes\(item.key\) : undefined"/);
assert.match(parsed.get('layouts/SideNav.vue').template.content, /toggleGroup\(item.key\)/);
assert.doesNotMatch(parsed.get('layouts/SideNav.vue').template.content, /<AppPagination/, 'navigation is never paginated');
assert.doesNotMatch(read('layouts/TopBar.vue'), /overflow-x:\s*auto/);
const layout = parsed.get('layouts/AppLayout.vue').template.content;
assert.match(layout, /route\.name !== 'workspaces' && compactWorkbench && navigationDrawer/);
assert.match(layout, /!compactWorkbench && \(!workbench \|\| !navigationCollapsed\)/);
console.log('Platform shell passed: compact SFCs, contextual search, title hierarchy, expanded groups with remembered closed state and shared narrow-screen navigation.');
