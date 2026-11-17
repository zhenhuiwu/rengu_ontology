// Actual profile, authentication, header and formal-publication contracts. No HTTP writes.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';

const read = path => readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8');
const script = path => read(path).match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
const plain = value => JSON.parse(JSON.stringify(value));
function execute(source, globals = {}) {
  const exports = {};
  const output = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  runInNewContext(output, { exports, ...globals });
  return exports;
}
function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}

let real = true;
let context = { demoAs: 'A', ontologyId: '23', previewAs: 'P', ver: 'V' };
const requests = [];
const remoteProfile = { id: 'A', name: '当前用户', roleNames: ['审核员'], capabilities: { publish: false, rollback: true } };
const profile = execute(read('api/profile.ts'), { require: () => ({
  currentApiContext: () => context,
  apiClient: () => ({ isReal: () => real, get: async (path, options) => {
    requests.push({ path, options }); return remoteProfile;
  } }),
}) });
const loaded = await profile.loadMyProfile();
assert.equal(requests[0].path, '/me');
assert.equal(requests[0].options.headers['X-Demo-As'], 'A');
assert.equal(requests[0].options.query, undefined);
assert.equal(requests[0].options.ontologyScope, false);
assert.equal(requests[0].options.readonlyParams, false);
assert.equal(loaded.capabilities.publish, false);
assert.equal(loaded.capabilities.rollback, true);
real = false;
assert.equal(await profile.loadMyProfile(), null);
assert.equal(requests.length, 1);

let appDefinition;
execute(read('stores/app.ts'), { require: name => {
  if (name === 'pinia') return { defineStore: (_id, definition) => { appDefinition = definition; return definition; } };
  if (name === '@/api/config') return { isReal: () => real, anyReal: () => real };
  if (name === '@/mock') return { NOTICES: [] };
  if (name === '@/api/releases') return { releaseByVer: () => null };
  if (name === '@/api/notifications') return { notificationContextKey: () => '23' };
  return { NEXT_VERSION: 'mock-next' };
} });
for (real of [true, false]) {
  const state = appDefinition.state();
  assert.deepEqual(plain(state.user), { name: '', role: '' });
  assert.deepEqual(plain(state.permissions), []);
  appDefinition.actions.setPersona.call(state, 'viewer');
  assert.deepEqual(plain(state.user), { name: '', role: '' }, 'persona hints cannot authenticate a user');
}
real = true;
const app = vue.reactive(appDefinition.state());
app.enterWorkspace = (...args) => appDefinition.actions.enterWorkspace.call(app, ...args);
app.clearWorkspace = () => appDefinition.actions.clearWorkspace.call(app);
let authDefinition, invalidations = 0, storageClears = 0;
execute(read('stores/auth.ts'), { require: name => ({
  pinia: { defineStore: (_id, definition) => { authDefinition = definition; return definition; } },
  './app': { useAppStore: () => app },
  '@/nav': { PAGES: [{ key: 'visible', area: { key: 'use' } }, { key: 'denied', area: { key: 'admin' } }] },
  '@/api/auth': { clearSessionStorage: () => storageClears++ },
  '@/api/http': { invalidateWorkspaceRequests: () => invalidations++ },
}[name] || {}) });
const auth = authDefinition.state();
authDefinition.actions.applyUser.call(auth, {
  code: 'U1', account: 'server-account', name: '已认证用户', role: '管理员',
  functionPermissions: { visible: 'view', denied: 'none' },
});
assert.deepEqual(plain(app.user), { name: '已认证用户', role: '管理员' });
assert.deepEqual(plain(app.permissions), ['use'], 'a role label cannot grant an area without server page permissions');
appDefinition.actions.setPersona.call(app, 'viewer');
assert.equal(app.user.name, '已认证用户');
authDefinition.actions.applyUser.call(auth, { code: 'U2', account: 'fallback-account', name: '' });
assert.deepEqual(plain(app.user), { name: 'fallback-account', role: '成员' });
authDefinition.actions.clear.call(auth);
assert.deepEqual(plain(app.user), { name: '', role: '' });
assert.deepEqual(plain(app.permissions), []);
assert.equal(invalidations, 1);
assert.equal(storageClears, 1);

let failed = false, calls = 0;
const old = deferred();
app.user = { name: '已认证A', role: '原角色' };
const top = execute(`${script('layouts/TopBar.vue')}\nexport { reloadProfile, profileError };`, { require: name => ({
  vue: { ...vue, watch() {}, onMounted() {}, onBeforeUnmount() {} },
  'vue-router': { useRouter: () => ({ currentRoute: vue.ref({ name: 'home' }) }) },
  '@/stores/app': { useAppStore: () => app },
  '@/stores/auth': { useAuthStore: () => auth },
  '@/stores/preview': { usePreviewStore: () => ({ canPage: () => false }) },
  '@/composables/useAreaSwitch': { useAreaSwitch: () => ({ areaKey: vue.ref('use'), areaOptions: vue.ref([]) }) },
  '@/api/admin': { adminApiOn: () => real },
  '@/api/config': { anyReal: () => real },
  '@/api/http': { currentApiContext: () => context },
  '@/api/profile': { loadMyProfile: async () => {
    calls++;
    if (failed) throw Error('403');
    return context.demoAs === 'A' ? old.promise : { id: 'B', name: '数据库姓名', roleNames: ['真实审核角色'] };
  } },
  '@/nav': { PAGES: [] },
  'ant-design-vue': { message: { info() {} } },
}[name] || {}) });
context = { demoAs: 'A', ontologyId: '23' };
const first = top.reloadProfile();
assert.equal(app.user.name, '已认证A', 'profile enrichment retains the authenticated identity while reading');
context = { demoAs: 'B', ontologyId: '23' };
app.user = { name: '已认证B', role: 'B角色' };
await top.reloadProfile();
old.resolve({ id: 'A', name: '旧身份私有姓名', roleNames: ['Old role'] });
await first;
assert.deepEqual(plain(app.user), { name: '数据库姓名', role: '真实审核角色' });
failed = true;
await top.reloadProfile();
assert.deepEqual(plain(app.user), { name: '数据库姓名', role: '真实审核角色' });
assert.ok(top.profileError.value);
real = false;
const count = calls;
await top.reloadProfile();
assert.equal(calls, count);

const watched = [], published = [], preflight = deferred();
const readonly = vue.ref(false);
let publishProfile = { capabilities: { publish: false, rollback: true } }, useDeferredPreflight = false;
context = { ontologyId: '23' };
const releaseApp = { user: { name: '王敏', role: '管理员' } };
const releases = execute(`${script('pages/ontology/Releases.vue')}\nexport { mayPublish, publishDisabled, publishOpen, openPublish, publish, note };`, {
  AbortController,
  require: name => ({
    vue: { ...vue, watch: (source, callback) => watched.push(callback), onBeforeUnmount() {} },
    'vue-router': { useRoute: () => ({ query: {} }), useRouter: () => ({ replace: async () => {} }) },
    '@/api/http': { currentApiContext: () => context, isApiError: () => false },
    '@/api/profile': { loadMyProfile: async () => publishProfile },
    '@/stores/app': { useAppStore: () => releaseApp },
    '@/composables/useReadonly': { useReadonly: () => ({ readonly, reason: vue.ref('') }) },
    '@/composables/useDebouncedRef': { useDebouncedRef: value => value },
    '@/composables/usePagedQuery': { usePagedQuery: () => ({ page: vue.ref(1), size: vue.ref(20), mode: vue.ref('auto') }) },
    '@/api/releases': {
      fetchReleasePage: async () => ({ items: [], total: 0, page: 1, current: 'v2' }),
      fetchCurrentRelease: async () => ({ current: 'v2', next: 'v3', formalRelease: { publishedAt: 'now' } }),
      loadReleases: async () => [],
    },
    '@/api/static': {
      fetchCurrentAfterWrite: async () => useDeferredPreflight ? preflight.promise : { lockVersion: 19 },
      publishFormalRelease: async (version, note) => { published.push([version, note]); return { ver: 'v2' }; },
    },
    'ant-design-vue': { message: { success() {}, warning() {}, error() {} } },
  }[name] || {}),
});
const refreshCapabilities = () => watched[0](JSON.stringify(context));
await refreshCapabilities();
releases.openPublish();
await releases.publish();
assert.equal(releases.publishDisabled.value, true);
assert.equal(published.length, 0, 'display names and rollback capability do not grant publish capability');
publishProfile = { capabilities: { publish: true, rollback: false } };
await refreshCapabilities();
releases.openPublish(); releases.note.value = '说明';
await releases.publish();
assert.deepEqual(published, [[19, '说明']]);
assert.equal(releaseApp.ontologyVersion, 'v2');
readonly.value = true;
releases.openPublish();
await releases.publish();
assert.equal(published.length, 1);
readonly.value = false;
releases.openPublish(); useDeferredPreflight = true;
const stalePublish = releases.publish();
context = { ontologyId: '24' };
publishProfile = { capabilities: { publish: false, rollback: false } };
await refreshCapabilities();
preflight.resolve({ lockVersion: 99 });
await stalePublish;
assert.equal(published.length, 1, 'an earlier workspace preflight cannot publish in the next workspace');
assert.equal(releases.publishOpen.value, false);
console.log('Current profile passed: authenticated identities, revoked sessions, stale enrichment, server capabilities, readonly and contextual publication.');
