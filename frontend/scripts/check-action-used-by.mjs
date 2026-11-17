import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
const context = vue.reactive({ demoAs: 'admin', ver: 'v1' });
const backend = vue.reactive({ down: false });
const pending = [];
let failure;
let confirms = 0;
const dryCalls = [], notices = [];
let dryFailure;
const type = { id: 'A', name: 'Action', usedBy: ['R'], specific: [] };
function loadPage(name, real = true) {
  const api = {
    actionApi: { isReal: () => real }, actionContextKey: () => JSON.stringify(context), snapshotReady: () => true, actionDetailReady: () => true, eventDetailReady: () => true, crWriteOn: () => false,
    crWriter: () => ({}), loadWritebackSystems: async () => {}, actionTypes: () => [type], eventTypes: () => [type],
    dryRunAction: async (...args) => { dryCalls.push(args); if (dryFailure) throw dryFailure; return { passed: false, checked: 2, failed: [{ name: '真实参数', fail: '未提供参数' }] }; },
    getActionUsedBy: () => {
      if (failure) return Promise.reject(failure);
      let resolve; const promise = new Promise((r) => { resolve = r; }); pending.push(resolve); return promise;
    },
  };
  const imports = {
    vue: { ...vue, watch() {}, onScopeDispose() {} }, 'vue-router': { useRoute: () => ({ query: { action: 'A', event: 'A', tab: 'used' } }), useRouter: () => ({}) },
    'ant-design-vue': { message: { success: m => notices.push(['success', m]), warning: m => notices.push(['warning', m]), error: m => notices.push(['error', m]) } }, '@ant-design/icons-vue': {},
    '@/api/action': api, '@/api/http': { currentApiContext: () => context, isApiError: () => false },
    '@/api/fallback': { backend, fallBackIfDown: () => false },
    '@/mock/actionEvent': { ACTION_TYPES: [type], EVENT_TYPES: [type], EVENT_SOURCES: ['全部'], eventsOf: () => [], eventDaily: () => [], RULE_ACTION: {}, ruleConfirmer: () => '', withSystem: (x) => x },
    '@/mock/dynamic': { RULES: { R: { name: 'Demo', trigger: '定时' } }, ALERTS: [] }, '@/mock/extsys': {},
    '@/mock/paginate': { paginate: (rows, { page, size }) => ({ items: rows.slice((page - 1) * size, page * size), total: rows.length }) }, '@/mock/format': { fmtInt: () => '', fmtPct: () => '' },
    '@/composables/useDrawer': { useDrawer: () => ({}) },
    '@/composables/useDefinitionVersion': { useDefinitionVersion: () => vue.ref('当前已发布版本') },
    '@/composables/useDefinitionDelete': { useDefinitionDelete: () => ({ allowed: vue.ref(false), busy: vue.ref(false), error: vue.ref('') }) },
    '@/composables/useAssistantDraft': { useAssistantDraft() {}, useAssistantCurrentDefinition() {} },
    '@/composables/useDebouncedRef': { useDebouncedRef: value => value },
    '@/composables/useUnsavedGuard': { useUnsavedGuard: () => fn => fn() },
    '@/composables/usePagedQuery': { usePagedQuery: () => ({ page: vue.ref(1), size: vue.ref(12) }) },
    '@/composables/useAdaptivePageSize': { DEFAULT_PAGE_SIZE: 20, useAdaptivePageSize: () => ({ size: vue.ref(10), mode: vue.ref('auto'), ready: vue.ref(true) }) },
    '@/tableColumns': { fitColumns: columns => columns },
    '@/stores/confirm': { useConfirmStore: () => ({ ask: async () => { confirms++; return true; } }) },
    '@/stores/app': { useAppStore: () => ({ workspace: { role: 'owner' } }) },
    '@/utils/eventOutcome': { eventOutcomeText: () => '' },
    '@/theme': { GRAY: new Proxy({}, { get: () => '#888' }), STATUS: new Proxy({}, { get: () => '#888' }) },
    './parts/useStaticCr': { draftFields: () => ({}), useStaticCr: () => ({ items: vue.ref([]), loading: vue.ref(false), error: vue.ref(''), head: vue.ref(null) }) },
 './parts/useDraftView': { useDraftView: () => ({ draft: vue.ref(null), isDraft: vue.ref(false), readonly: vue.ref(true) }), draftOf: () => undefined, forgetTarget() {} },
    './useDraftEdits': { useDraftEdits: () => ({ section: () => ({ rows: vue.ref([]) }), canEdit: vue.ref(false), editTip: vue.ref(''), dirty: vue.ref(false), bannerDraft: vue.ref(null), submit() {}, discard(fn) { fn?.(); } }) },
    '@/utils/definitionCode': { createDefinitionCode: (prefix, separator = '_') => `${prefix}${separator}${'0'.repeat(16)}`, isGeneratedCode: value => /^[a-z]+[_-][0-9a-f]{16}$/.test(String(value)), functionCodeName: () => undefined },
  };
  const source = readFileSync(new URL(`../src/pages/ontology/${name}.vue`, import.meta.url), 'utf8').match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
  const expose = name === 'ActionTypes' ? 'loadUsedBy, usedState, usedBy, dryRun, trialOpen' : 'simulate';
  const { outputText } = ts.transpileModule(`${source}\nexport { ${expose} };`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } });
  const exports = {};
  runInNewContext(outputText, { exports, AbortController, require: (key) => {
    if (key in imports) return imports[key];
    if (key.endsWith('.vue')) return {};
    throw new Error(`Missing boundary: ${key}`);
  } });
  return exports;
}
const page = loadPage('ActionTypes');
const old = page.loadUsedBy();
assert.equal(page.usedState.loading, true);
context.ver = 'v2';
const current = page.loadUsedBy();
pending[1]([{ ruleId: 'REAL', ruleName: 'Current version', alerts: 3, openAlerts: 1 }]); await current;
pending[0]([{ ruleId: 'OLD', ruleName: 'Old private data' }]); await old;
assert.equal(page.usedBy.value[0].id, 'REAL');
assert.equal(page.usedState.loading, false);
context.demoAs = 'viewer';
assert.equal(page.usedBy.value.length, 0);
failure = new Error('403 FORBIDDEN'); await page.loadUsedBy();
assert.match(page.usedState.error, /403/);
assert.equal(page.usedBy.value.length, 0);
failure = new Error('404 NOT_FOUND'); await page.loadUsedBy();
assert.match(page.usedState.error, /404/);
assert.equal(page.usedBy.value.length, 0, 'business failures never return demo relationships');
backend.down = true;
assert.equal(page.usedBy.value.length, 0, 'unavailable backend must not restore demo relationships in real mode');
await page.dryRun(); await loadPage('EventTypes').simulate();
assert.equal(confirms, 0, 'real dry-run opens the parameter form without synthetic confirmation');
assert.equal(page.trialOpen.value, true);
assert.equal(dryCalls.length, 0, 'opening the form cannot run against sample parameters');
assert.ok(!notices.some(([kind]) => kind === 'success'), 'opening a form cannot claim validation success');
const previewPage = loadPage('ActionTypes'); context.previewAs = 'preview-user';
await previewPage.dryRun(); assert.equal(previewPage.trialOpen.value, false, 'identity preview blocks direct dry-run calls');
context.previewAs = '';
assert.equal(loadPage('ActionTypes', false).usedBy.value[0].name, 'Demo');
console.log('Action used-by and real dry-run checks passed (scope, honest failures, no samples, stale confirmation, read-only simulate).');
