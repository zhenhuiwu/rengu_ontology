/** Execute the actual Rules.vue watchers with deferred request spies; no HTTP/DB/browser. */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, nextTick, reactive, ref, watch } from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const filename = new URL('../src/pages/ontology/Rules.vue', import.meta.url);
const { descriptor, errors } = parse(fs.readFileSync(filename, 'utf8'), { filename: filename.pathname });
assert.equal(errors.length, 0);
const syntax = ts.createSourceFile('Rules.ts', descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
const selected = syntax.statements.filter(node =>
  ts.isFunctionDeclaration(node) && ['needsActionCatalog', 'watchRuleCatalog'].includes(node.name?.text)
  || ts.isIfStatement(node) && (node.getText().includes('loadStatic(') || node.getText().includes('await loadActionParams(')));
assert.equal(selected.length, 4);
const context = ref('workspace8'), history = ref('');
const catalogs = [], parameters = [], staticCalls = [], pendingCatalog = [], pendingParams = [];
const sandbox = {
  ref, watch, computed, REAL_API: true, mounted: true,
  catalogSequence: 0, parameterSequence: 0,
  actionApi: { isReal: () => true }, isStaticReal: () => true,
  actionContextKey: () => context.value, dynamicContextKey: () => context.value,
  currentApiContext: () => ({ ver: history.value }),
  tab: ref('cond'), rule: ref({ trigger: { kind: '定时' } }), isDraft: ref(false),
  stageEdit: ref({ enabled: false }), newOpen: ref(false), assistantNew: ref(null), assistantPending: ref(null),
  catalogKey: ref(''), catTick: ref(0), paramsKey: ref(''), stageType: ref({ id: 'A', version: 'v1' }),
  loadSnapshot: () => { catalogs.push(context.value); return new Promise(resolve => pendingCatalog.push(resolve)); },
  loadActionParams: id => { parameters.push([context.value, id]); return new Promise(resolve => pendingParams.push(resolve)); },
  loadStatic: sets => { staticCalls.push([context.value, [...sets]]); return Promise.resolve(); },
  fail: error => { throw error; }, fallBackIfDown: () => false, console,
};
sandbox.actionCatalogReady = computed(() => sandbox.catalogKey.value === context.value);
vm.createContext(sandbox);
const functions = selected.filter(ts.isFunctionDeclaration).map(node => node.getText()).join('\n');
const watchers = selected.filter(ts.isIfStatement).map(node => node.getText()).join('\n');
const evaluate = text => vm.runInContext(ts.transpileModule(text, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None },
}).outputText, sandbox);
evaluate(functions);
evaluate(watchers);
const stop = sandbox.watchRuleCatalog();
const settle = async () => { await nextTick(); await Promise.resolve(); await nextTick(); };
await settle();
assert.equal(catalogs.length, 0);
assert.equal(parameters.length, 0);
assert.equal(staticCalls.length, 0);
sandbox.newOpen.value = true;
await settle();
assert.equal(catalogs.length, 0); // Ordinary new-rule object choices already come from rules/meta.
sandbox.assistantNew.value = {};
await settle();
assert.equal(catalogs.length, 1);
context.value = 'workspace9';
await settle();
assert.equal(catalogs.length, 2);
pendingCatalog.shift()();
await settle();
assert.equal(sandbox.catalogKey.value, '');
assert.equal(parameters.length, 0);
pendingCatalog.shift()();
await settle();
assert.equal(sandbox.catalogKey.value, 'workspace9');
assert.equal(parameters.length, 1);
sandbox.stageType.value = { id: 'A', version: 'v2' };
await settle();
assert.equal(parameters.length, 2);
pendingParams.shift()();
await settle();
assert.equal(sandbox.paramsKey.value, ''); // Old version cannot release the save guard.
pendingParams.shift()();
await settle();
assert.equal(sandbox.paramsKey.value, 'workspace9:A:v2');
sandbox.newOpen.value = false; sandbox.assistantNew.value = null;
sandbox.tab.value = 'trigger'; sandbox.rule.value.trigger.kind = '定时';
await settle();
assert.equal(catalogs.length, 2);
sandbox.rule.value.trigger.kind = '事件';
await settle();
assert.equal(catalogs.length, 3);
pendingCatalog.shift()(); await settle();
sandbox.tab.value = 'cond'; sandbox.isDraft.value = true; sandbox.stageEdit.value.enabled = true;
await settle();
assert.equal(sandbox.needsActionCatalog(), true);
history.value = 'v1'; context.value = 'workspace9@v1';
await settle();
assert.equal(staticCalls.length, 1);
assert.equal(staticCalls[0][0], 'workspace9@v1');
stop();

// Execute the actual summary loader and its guard with delayed responses and failures.
const loaderNames = new Set(['guard', 'loadOverview']);
const loaderNodes = syntax.statements.filter(node =>
  ts.isVariableStatement(node) && node.declarationList.declarations.some(d => loaderNames.has(d.name.getText())));
assert.equal(loaderNodes.length, 2);
const scope = ref('workspace8'), id = ref('');
const hitReads = [], failures = [];
const overviewRemote = reactive({ hits7: 0 });
const loaderSandbox = { mounted: true, realId: id, remote: overviewRemote,
  dynamicContextKey: () => scope.value, readFail: error => failures.push(error),
  listRuleHits: (...args) => new Promise((resolve, reject) => hitReads.push({ scope: scope.value, args, resolve, reject })),
};
vm.createContext(loaderSandbox);
vm.runInContext(ts.transpileModule(loaderNodes.map(node => node.getText()).join('\n'), {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None },
}).outputText, loaderSandbox);
const loadOverview = () => vm.runInContext('loadOverview()', loaderSandbox);
await loadOverview();
assert.equal(hitReads.length, 0, 'an empty selection cannot request summary data');
id.value = 'R1';
const firstSummary = loadOverview();
assert.equal(hitReads.length, 1);
assert.deepEqual(JSON.parse(JSON.stringify(hitReads[0].args)), ['R1', '7d', 1, 1], 'overview retains only the required summary count');
hitReads[0].resolve({ total: 4, items: [] }); await firstSummary;
assert.equal(overviewRemote.hits7, 4);

const olderSummary = loadOverview(), olderRead = hitReads.at(-1);
const newerSummary = loadOverview();
hitReads.at(-1).resolve({ total: 8 }); await newerSummary;
olderRead.resolve({ total: 99 }); await olderSummary;
assert.equal(overviewRemote.hits7, 8, 'a late success cannot overwrite a newer summary');

const staleFailure = loadOverview(), staleRead = hitReads.at(-1);
const currentSummary = loadOverview();
staleRead.reject(new Error('superseded failure')); await staleFailure;
assert.equal(failures.length, 0, 'a superseded failure must remain silent');
hitReads.at(-1).resolve({ total: 9 }); await currentSummary;
assert.equal(overviewRemote.hits7, 9);
const failedSummary = loadOverview();
const currentError = new Error('active summary failed');
hitReads.at(-1).reject(currentError); await failedSummary;
assert.equal(failures[0], currentError, 'the active request still reports its error');

const oldContext = loadOverview(), oldContextRead = hitReads.at(-1);
scope.value = 'workspace9'; id.value = 'R2';
const nextContext = loadOverview();
assert.equal(hitReads.at(-1).scope, 'workspace9');
assert.equal(hitReads.at(-1).args[0], 'R2');
hitReads.at(-1).resolve({ total: 12 }); await nextContext;
oldContextRead.resolve({ total: 100 }); await oldContext;
assert.equal(overviewRemote.hits7, 12, 'another workspace cannot replace the current summary');
const changedContext = loadOverview();
scope.value = 'workspace10';
hitReads.at(-1).reject(new Error('old workspace failure')); await changedContext;
assert.equal(failures.length, 1, 'a context change invalidates errors even before the next request');
const oldRule = loadOverview();
id.value = 'R3';
hitReads.at(-1).resolve({ total: 500 }); await oldRule;
assert.equal(overviewRemote.hits7, 12, 'changing the selected rule invalidates its pending summary');

const unmountedSummary = loadOverview();
loaderSandbox.mounted = false;
hitReads.at(-1).resolve({ total: 700 }); await unmountedSummary;
assert.equal(overviewRemote.hits7, 12, 'an unmounted page ignores pending successes');
const requestCount = hitReads.length;
await loadOverview();
assert.equal(hitReads.length, requestCount, 'an unmounted page cannot start another request');
const script = compileScript(descriptor, { id: 'rules-lazy' });
const template = compileTemplate({ source: descriptor.template.content, filename: filename.pathname,
  id: 'rules-lazy', compilerOptions: { bindingMetadata: script.bindings } });
assert.equal(template.errors.length, 0);
assert.doesNotMatch(descriptor.template.content, /最近命中|命中历史|hitOpen|tab === 'hits'/);
assert.match(descriptor.template.content, /<CatalogPage/);
assert.match(descriptor.template.content, /<DetailPage/);
assert.match(descriptor.template.content, /<FormModal/);
assert.doesNotMatch(descriptor.scriptSetup.content, /getRuleHit|remote\.(?:hits\b|recent\b|hit\b)/);
assert.doesNotMatch(descriptor.scriptSetup.content, /listRuleActionRuns|\bstagedOf\b|\bloadStaged\b|\bwatchRuleTabData\b|\bruleTabDataKey\b|remote\.staged\b/);
assert.doesNotMatch(descriptor.template.content, /已暂存的动作|stagedPending|staged\.slice|ru-act-right|ru-st-o/);
const tabs = syntax.statements.find(node => ts.isVariableStatement(node) && node.declarationList.declarations.some(d => d.name.getText() === 'TABS')).getText();
assert.doesNotMatch(tabs, /'hits'/, 'legacy hit-history URLs fall back to conditions');

const noticeFile = parse(fs.readFileSync(new URL('../src/components/NoticeList.vue', import.meta.url), 'utf8')).descriptor;
const noticeSyntax = ts.createSourceFile('NoticeList.ts', noticeFile.scriptSetup.content, ts.ScriptTarget.Latest, true);
const pick = noticeSyntax.statements.find(node => ts.isFunctionDeclaration(node) && node.name.text === 'pick').getText();
const routes = [];
const noticeSandbox = { mock: false, real: true, busy: ref(false), loading: ref(false), error: ref(''),
  listSequence: 0, mutationSequence: 0, notificationContextKey: () => 'workspace8',
  app: { ontologyId: '8' }, router: { push: async target => routes.push(target) }, emit() {},
  markNotificationRead: () => { throw Error('already-read notice must not write'); } };
vm.createContext(noticeSandbox);
vm.runInContext(ts.transpileModule(pick, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None } }).outputText, noticeSandbox);
await noticeSandbox.pick({ id: 'N-read', kind: 'rule', objId: 'R1', hitId: 'H-old', read: true });
assert.deepEqual(JSON.parse(JSON.stringify(routes)), [{ name: 'rules', query: { ontology: '8', rule: 'R1' } }]);
console.log('Rules lazy catalogs/summary guard/SFC passed: removed hit and staged views, notice routing, demand, latest response, errors, scope, rule, unmount and fixed-call guards preserved.');
