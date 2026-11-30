// Run: node scripts/check-external-navigation.mjs. Executes the SFC script with in-memory API/router stubs.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';

const tick = () => new Promise(setImmediate);
const clone = value => JSON.parse(JSON.stringify(value));
const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };
const system = id => ({ id, name: id, vendor: 'Test', category: 'ERP', endpoint: 'https://example.invalid', auth: '无需授权', authDetail: '', idempotent: true, idemKey: 'Idempotency-Key', timeoutMs: 5000, maxRetry: 0, retry: '', rateLimit: '', owner: 'Tester', status: '正常', env: '测试', actionTypes: [] });
const endpoint = n => ({ id: `endpoint_${n}`, name: `Endpoint ${n}`, purpose: 'action', method: 'POST', path: `/endpoint/${n}`, httpMapping: null });
const slice = (items, { page = 1, size = 10 }) => ({ items: clone(items.slice((page - 1) * size, page * size)), total: items.length, page, size });

function harness() {
  const context = vue.reactive({ ontologyId: '8', demoAs: null, ver: null, previewAs: null });
  const route = vue.reactive({ query: {} }), readonly = vue.ref(false), errors = [], successes = [], requests = [], writes = [];
  const scope = vue.effectScope();
  const server = {
    systems: Array.from({ length: 53 }, (_, n) => system(`EXT-${n}`)),
    endpoints: Array.from({ length: 23 }, (_, n) => endpoint(n)),
    version: 7, listError: null, listWait: null, detailWait: null, endpointWait: null, callsWait: null,
    confirm: async () => true, saveError: null,
  };
  const record = (kind, data = {}) => requests.push({ kind, ...clone(data), ontologyId: context.ontologyId });
  const integration = {
    integrationApi: { isReal: () => true },
    queryExtSystems: async (page, size, q = {}) => {
      record('systems', { page, size, ...q });
      if (server.listError) throw server.listError;
      const rows = server.listWait ? await server.listWait.promise : server.systems;
      return slice(rows.filter(row => !q.kw || row.name.includes(q.kw)), { page, size });
    },
    getExtSystem: async id => { record('detail', { id }); return server.detailWait ? server.detailWait.promise : system(id); },
    queryHttpEndpoints: async (id, q) => {
      record('endpoints', { id, ...q });
      const rows = server.endpointWait ? await server.endpointWait.promise : server.endpoints;
      return { ...slice(rows.filter(row => (!q.kw || row.name.includes(q.kw)) && (!q.purpose || row.purpose === q.purpose)), q), version: server.version };
    },
    getHttpEndpoints: async id => { record('all-endpoints', { id }); return { version: server.version, endpoints: clone(server.endpoints) }; },
    saveHttpEndpoints: async (id, body) => {
      writes.push({ id, ...clone(body) });
      if (server.saveError) throw server.saveError;
      assert.equal(body.version, server.version, 'endpoint PUT keeps the version lock');
      server.endpoints = clone(body.endpoints); server.version++;
      return { version: server.version, endpoints: clone(server.endpoints) };
    },
    listExtCalls: async (id, q) => {
      record('calls', { id, ...q });
      const rows = server.callsWait ? await server.callsWait.promise : Array.from({ length: 53 }, (_, n) => ({ id: `CALL-${n}`, sysId: id, result: '失败' }));
      return { ...slice(rows, q), counts: { 全部: rows.length } };
    },
    testExtSystem: async id => { record('probe', { id }); throw Object.assign(new Error('未配置真实探测'), { code: 'EXT_SYSTEM_TEST_UNAVAILABLE' }); },
  };
  const imports = {
    vue, 'vue-router': { useRoute: () => route, useRouter: () => ({ replace: async ({ query }) => { route.query = Object.fromEntries(Object.entries(query).filter(([, value]) => value !== undefined)); } }) },
    'ant-design-vue': { message: { error: m => errors.push(m), warning: m => errors.push(m), success: m => successes.push(m) } },
    '@ant-design/icons-vue': {}, '@/tableColumns': { fitColumns: columns => columns },
    '@/utils/definitionCode': { createDefinitionCode: (prefix, separator = '_') => `${prefix}${separator}0123456789abcdef` },
    '@/components/DefinitionCodeInput.vue': {},
    '@/components/AppPagination.vue': {}, '@/pages/ontology/ActionHttpMappingEditor.vue': {}, './SourceDatabaseBindingModal.vue': {},
    '@/stores/auth': { useAuthStore: () => ({ user: { name: 'Tester' } }) },
    '@/stores/confirm': { useConfirmStore: () => ({ ask: () => server.confirm() }) },
    '@/composables/useReadonly': { useReadonly: () => ({ readonly, reason: vue.ref('') }) },
    '@/composables/useAdaptivePageSize': { useAdaptivePageSize: () => ({ size: vue.ref(10), mode: vue.ref('auto') }) },
    '@/composables/useUnsavedGuard': { useUnsavedGuard: () => () => {}, confirmDiscard: async () => true },
    '@/composables/useDefinitionDelete': { useDefinitionDelete: () => ({ allowed: vue.ref(false), busy: vue.ref(false), error: vue.ref(''), run: async () => {} }) },
    '@/mock': { paginate: slice, EMPTY: '—' }, '@/mock/extsys': { EXT_SYSTEMS: [], extCalls: () => [] },
    '@/mock/actionEvent': { ACTION_TYPES: [], runsOf: () => [] }, '@/mock/actions': { ACTIONS: [], RULE_CONFIRMER: {}, OBJ_KIND_LABEL: {} },
    '@/api/http': { apiClient: () => ({ isReal: () => true, get: async () => ({}), post: async () => ({}) }), currentApiContext: () => context, isApiError: error => !!error?.code }, '@/api/integration': integration,
  };
  const source = readFileSync(new URL('../src/pages/data/ExternalSystems.vue', import.meta.url), 'utf8').match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
  const names = 'testCall, reqBody, respBody, loadSystems, systems, systemTotal, systemPage, systemSize, systemSearch, searchSystems, systemsLoading, systemsError, openSystem, backToList, changeTab, selected, selectedId, activeTab, endpointRows, endpointTotal, endpointPage, endpointSize, endpointSearch, searchEndpoints, endpointPurpose, loadEndpoints, editEndpoint, endpointEdit, endpointConflict, persistEndpoint, page, callsSize, result, paged, loadCalls, loadLinked, AUTHS, form, formErrors';
  const js = ts.transpileModule(`${source}\nexport { ${names} };`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
  const exports = {};
  scope.run(() => runInNewContext(js, { exports, console, URL, require: name => { if (name.endsWith('.vue')) return {}; assert.ok(name in imports, `Missing dependency ${name}`); return imports[name]; } }));
  return { page: exports, context, route, readonly, errors, successes, requests, writes, server, stop: () => scope.stop() };
}

const h = harness(), p = h.page;
const count = kind => h.requests.filter(request => request.kind === kind).length;
const last = kind => h.requests.filter(request => request.kind === kind).at(-1);
try {
  await tick();
  assert.deepEqual(h.requests.map(request => request.kind), ['systems'], 'list entry never loads a detail, endpoint directory or calls');
  assert.equal(p.selectedId.value, '');
  assert.equal(p.systems.length, 10); assert.equal(p.systemTotal.value, 53);
  p.systemPage.value = 2; await tick();
  assert.equal(last('systems').page, 2); assert.equal(p.systems[0].id, 'EXT-10');
  p.systemSize.value = 20; await tick();
  assert.equal(last('systems').size, 20); assert.equal(last('systems').page, 1);
  p.systemPage.value = 2; await tick();

  const beforeDetail = h.requests.length;
  await p.openSystem('EXT-20'); await tick();
  assert.deepEqual(h.requests.slice(beforeDetail).map(request => request.kind), ['detail'], 'overview fetches only the selected system');
  assert.equal(p.activeTab.value, 'overview');
  assert.equal(p.selected.value.id, 'EXT-20');
  assert.equal(p.systemPage.value, 2);
  await p.changeTab('endpoints'); await tick();
  assert.equal(count('endpoints'), 1); assert.equal(count('all-endpoints'), 0, 'browsing endpoints never reads the full edit catalog');
  assert.equal(p.endpointTotal.value, 23);
  assert.equal(count('calls'), 0);
  p.endpointPage.value = 2; await tick();
  assert.equal(last('endpoints').page, 2); assert.equal(last('endpoints').size, 10);
  assert.equal(p.endpointRows.value[0].id, 'endpoint_10');
  p.endpointSize.value = 5; await tick();
  assert.equal(last('endpoints').size, 5); assert.equal(p.systemSize.value, 20); assert.equal(p.callsSize.value, 10);
  p.endpointPage.value = 2; await tick();

  await p.changeTab('calls'); await tick();
  assert.equal(count('calls'), 1); assert.equal(last('calls').page, 1); assert.equal(last('calls').size, 10);
  p.page.value = 2; await tick();
  assert.equal(last('calls').page, 2); assert.equal(p.paged.value.items[0].id, 'CALL-10');
  p.callsSize.value = 20; await tick();
  assert.equal(last('calls').size, 20); assert.equal(last('calls').page, 1);
  p.page.value = 2; await tick();
  p.result.value = '失败'; await tick();
  assert.equal(last('calls').result, '失败'); assert.equal(last('calls').page, 1);
  assert.equal(p.endpointPage.value, 2); assert.equal(p.systemPage.value, 2);
  p.page.value = 2; await tick();
  const callReads = count('calls');
  await p.changeTab('endpoints'); await tick();
  assert.equal(last('endpoints').page, 2, 'tab navigation preserves each page independently');
  p.endpointSearch.value = 'Endpoint 1'; p.searchEndpoints(); await tick();
  assert.equal(last('endpoints').kw, 'Endpoint 1'); assert.equal(last('endpoints').page, 1);
  p.endpointPurpose.value = 'action'; await tick();
  assert.equal(last('endpoints').purpose, 'action'); assert.equal(count('calls'), callReads);
  assert.equal(p.page.value, 2); assert.equal(p.systemPage.value, 2);

  p.endpointSearch.value = ''; p.searchEndpoints(); await tick();
  p.endpointPage.value = 2; await tick();
  const visible = p.endpointRows.value[0], originalEndpoints = clone(h.server.endpoints), savedIds = originalEndpoints.map(row => row.id).sort();
  assert.ok(p.endpointRows.value.length < savedIds.length);
  await p.editEndpoint(visible);
  assert.equal(count('all-endpoints'), 1, 'editing explicitly fetches the full versioned catalog');
  p.endpointEdit.value.name = 'Edited endpoint';
  await p.persistEndpoint(); await tick();
  assert.equal(h.writes.length, 1); assert.equal(h.writes[0].version, 7);
  assert.deepEqual(h.writes[0].endpoints.map(row => row.id).sort(), savedIds, 'saving a visible endpoint retains all hidden pages');
  assert.deepEqual(h.writes[0].endpoints.filter(row => row.id !== visible.id), originalEndpoints.filter(row => row.id !== visible.id));
  assert.equal(h.server.endpoints.find(row => row.id === visible.id).name, 'Edited endpoint');
  await p.editEndpoint(p.endpointRows.value[0]);
  const beforeConflict = clone(h.server.endpoints);
  h.server.saveError = Object.assign(new Error('version changed'), { code: 'VERSION_CONFLICT', status: 409 });
  await p.persistEndpoint();
  assert.equal(p.endpointConflict.value, true); assert.ok(p.endpointEdit.value, 'conflict retains the unsaved edit');
  assert.deepEqual(h.server.endpoints, beforeConflict, 'conflict does not change the catalog');
  const failedWrites = h.writes.length;
  await p.persistEndpoint(); assert.equal(h.writes.length, failedWrites, 'a conflict requires reloading before another save');
  h.server.saveError = null;

  assert.ok(p.AUTHS.includes('无需授权'));
  Object.assign(p.form, { name: 'Local', vendor: 'Demo', endpoint: 'https://127.0.0.1:8443', auth: '无需授权', authDetail: '' });
  assert.equal(p.formErrors.value.length, 0, 'no authorization does not require credentials');
  const systemsBeforeProbe = clone(p.systems), callsBeforeProbe = count('calls');
  await p.testCall();
  assert.equal(count('probe'), 1); assert.ok(h.errors.at(-1).includes('EXT_SYSTEM_TEST_UNAVAILABLE'));
  assert.deepEqual(clone(p.systems), systemsBeforeProbe); assert.equal(count('calls'), callsBeforeProbe, 'failed probe never fabricates a call');
  h.readonly.value = true; await p.testCall(); h.readonly.value = false;
  assert.equal(count('probe'), 1, 'read-only context does not probe');
  const approval = deferred(); h.server.confirm = () => approval.promise;
  const staleProbe = p.testCall(); h.context.ontologyId = '9'; approval.resolve(true); await staleProbe; await tick();
  assert.equal(count('probe'), 1, 'confirmation from an old ontology cannot send a probe');
  assert.equal(p.reqBody({ http: 200 }), '未保存原始请求体');
  assert.ok(p.respBody({ http: 200 }).includes('未保存原始响应体'));

  await p.backToList(); await tick();
  assert.equal(p.systemPage.value, 2);
  p.systemSearch.value = 'EXT-2'; p.searchSystems(); await tick();
  assert.equal(last('systems').kw, 'EXT-2'); assert.equal(last('systems').page, 1);
  p.systemSearch.value = ''; p.searchSystems(); await tick();
  h.server.systems = []; await p.loadSystems();
  assert.equal(p.systems.length, 0); assert.equal(p.systemTotal.value, 0); assert.equal(p.systemsError.value, '');
  assert.equal(p.systemsLoading.value, false);
  h.server.listError = Object.assign(new Error('offline'), { code: 'NETWORK_ERROR' }); await p.loadSystems();
  assert.ok(p.systemsError.value.includes('NETWORK_ERROR')); assert.equal(p.systems.length, 0); assert.equal(p.systemsLoading.value, false);
  h.server.listError = null; h.server.systems = [system('RETRY')]; await p.loadSystems();
  assert.equal(p.systemsError.value, ''); assert.equal(p.systems[0].id, 'RETRY'); assert.equal(p.systemTotal.value, 1);
} finally { h.stop(); }

// Delayed reads from each old ontology must lose to the new ontology's response.
for (const kind of ['systems', 'detail', 'endpoints', 'calls']) {
  const h = harness(), p = h.page;
  try {
    await tick();
    if (kind !== 'systems') { await p.openSystem('EXT-0'); await tick(); }
    if (kind === 'endpoints' || kind === 'calls') { await p.changeTab(kind); await tick(); }
    const waiting = deferred();
    const field = { systems: 'listWait', detail: 'detailWait', endpoints: 'endpointWait', calls: 'callsWait' }[kind];
    h.server[field] = waiting;
    const pending = { systems: () => p.loadSystems(), detail: () => p.loadLinked('EXT-0'), endpoints: () => p.loadEndpoints(), calls: () => p.loadCalls() }[kind]();
    if (kind === 'systems') assert.equal(p.systemTotal.value, 53, 'same-context loading preserves the server total');
    h.server[field] = null;
    h.context.ontologyId = 'other'; await tick();
    waiting.resolve(kind === 'systems' ? [system('PRIVATE-OLD')] : kind === 'detail' ? { ...system('EXT-0'), name: 'PRIVATE-OLD' } : kind === 'endpoints' ? [{ ...endpoint(0), name: 'PRIVATE-OLD' }] : [{ id: 'PRIVATE-OLD', sysId: 'EXT-0' }]);
    await pending; await tick();
    if (kind === 'systems') assert.equal(p.systems[0].id, 'EXT-0');
    if (kind === 'detail') assert.equal(p.selected.value.name, 'EXT-0');
    if (kind === 'endpoints') assert.equal(p.endpointRows.value[0].name, 'Endpoint 0');
    if (kind === 'calls') assert.equal(p.paged.value.items[0].id, 'CALL-0');
  } finally { h.stop(); }
}
console.log('External SFC in-memory checks passed: lazy navigation, independent server pagination/filtering, ontology isolation, full endpoint save/version conflict, empty/error/retry and probe guards.');
