// Run: node scripts/check-router-return-url.mjs (actual guards, memory history, no HTTP).
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vueRouter from 'vue-router';

function load(path, dependencies) {
  const source = readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8');
  const exports = {};
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  });
  runInNewContext(outputText, {
    exports, URL, window: { location: { origin: 'http://localhost' } }, document: { title: '' },
    require(name) {
      if (name in dependencies) return dependencies[name];
      if (name.endsWith('.vue')) return {};
      throw new Error(`Missing dependency: ${name}`);
    },
  });
  return exports;
}

const authApi = load('api/auth.ts', { './http': {} });
const auth = { authenticated: false, user: { code: 'U1' }, restore: async () => {} };
const app = {
  ontologyId: '', workspace: null, workspaceError: '', workspaceSelectionSaved: false, viewVersion: '',
  enterWorkspace(id, workspace, error) { this.ontologyId = id; this.workspace = workspace; this.workspaceError = error; this.viewVersion = ''; },
  can: () => true, setViewVersion(version) { this.viewVersion = version; }, rememberRoute() {},
};
const preview = { active: false, exit() {} };
const { router } = load('router/index.ts', {
  'vue-router': { ...vueRouter, createWebHistory: vueRouter.createMemoryHistory },
  '@/nav': {
    PAGES: [
      { key: 'qa-workbench', path: '/use/qa/workbench', area: { key: 'use' }, component: async () => ({}) },
      { key: 'users', path: '/admin/system/users', area: { key: 'admin' }, component: async () => ({}) },
    ],
  },
  './pdePages': { PDE_PAGES: {} },
  '@/stores/preview': { previewGuard() {}, usePreviewStore: () => preview },
  '@/api/http': { invalidateWorkspaceRequests() {}, isApiError: () => false },
  '@/api/workspaces': {
    currentWorkspace: async id => ({ id }),
    workspaceCatalog: async () => ({ items: [{ id: 7, isDefault: true }], currentOntologyId: 7 }),
  },
  '@/api/config': { anyReal: () => true },
  '@/api/releases': { loadReleases: async () => ({ kind: 'empty' }), RELEASES: [] },
  '@/pages/ontology/useDraftEdits': { resetDraftEdits() {} },
  '@/pages/ontology/parts/useDraftView': { resetDraftState() {} },
  '@/stores/confirm': { useConfirmStore: () => ({ settle() {} }) },
  '@/stores/app': { useAppStore: () => app },
  '@/stores/auth': { useAuthStore: () => auth },
  '@/api/auth': authApi,
});

const destination = '/use/qa/workbench?ontology=10&session=S0004';
await router.push(destination);
assert.equal(router.currentRoute.value.name, 'login');
assert.equal(router.currentRoute.value.query.returnUrl, destination);
auth.authenticated = true;
await router.replace(authApi.safeReturnUrl(router.currentRoute.value.query.returnUrl));
assert.equal(router.currentRoute.value.query.ontology, '10');
assert.equal(router.currentRoute.value.query.session, 'S0004', 'login must preserve the requested conversation');

await router.push('/workspaces');
await router.push('/use/qa/workbench?ontology=9&session=ENTRY&record=REC-ENTRY');
assert.equal(router.currentRoute.value.query.session, 'ENTRY', 'an entry without a previous ontology is not a workspace switch');
assert.equal(router.currentRoute.value.query.record, 'REC-ENTRY');

await router.push('/use/qa/workbench?ontology=10&session=OLD&record=REC-OLD&drawer=object:OLD&confirm=1&run=ACT-OLD&ver=v-old');
assert.deepEqual(Object.keys(router.currentRoute.value.query), ['ontology'], 'an actual workspace switch must discard old contextual selections');
assert.equal(router.currentRoute.value.query.ontology, '10');

await router.push(destination);
assert.equal(router.currentRoute.value.query.session, 'S0004', 'same-workspace navigation keeps its explicit session');
// Bare route and empty ?ontology= recover from saved workspace or workspaceCatalog instead of rewriting to ?ontology=.
app.ontologyId = '';
app.workspace = null;
app.workspaceSelectionSaved = false;
await router.push('/admin/system/users');
assert.equal(router.currentRoute.value.path, '/admin/system/users');
assert.equal(router.currentRoute.value.query.ontology, '7', 'bare route resolves default workspace from catalog');
app.ontologyId = '';
await router.push('/admin/system/users?ontology=');
assert.equal(router.currentRoute.value.query.ontology, '7', 'empty ontology query resolves default workspace');
assert.equal(authApi.safeReturnUrl('//outside.example/path'), '/');
assert.equal(authApi.safeReturnUrl('/login?returnUrl=/use/qa/workbench'), '/');

console.log('Router return URL checks passed (login deep link, workspace entry, same-workspace selection, cross-workspace cleanup, bare-route fallback).');
