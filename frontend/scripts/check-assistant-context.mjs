// Run: node scripts/check-assistant-context.mjs. In-memory context contracts, no model or HTTP.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';
import ts from 'typescript';
import * as vue from 'vue';

const app = vue.reactive({ ontologyId: 'device-a', ontologyVersion: 'v1', ontologyNextVersion: '', workspaceLoading: false, workspaceError: '', persona: 'admin', assistantOpen: false, setAssistantOpen(value) { this.assistantOpen = value; } });
const identity = vue.ref('user-a');
const ctx = () => ({ ontologyId: app.ontologyId, demoAs: identity.value });
function loadModule(path, dependencies, globals = {}) {
  const source = readFileSync(new URL(path, import.meta.url), 'utf8');
  const output = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
  const exports = {};
  runInNewContext(output, { exports, ...globals, require: name => { assert.ok(name in dependencies, name); return dependencies[name]; } });
  return exports;
}
let releaseFailed = false;
const releases = loadModule('../src/api/releases.ts', {
  vue, '@/mock/releases': { RELEASES: [] }, './http': { currentApiContext: ctx, apiClient: () => ({ isReal: () => true, get: async path => {
    if (releaseFailed) throw Error('release read failed');
    return path === '/releases' ? { current: null, items: [] } : { current: null, next: 'v2026.11.1', release: null };
  } }) },
});
const storage = {};
const sessionStorage = { getItem: key => storage[key] ?? null, setItem: (key, value) => { storage[key] = value; }, removeItem: key => { delete storage[key]; } };
const assistantApi = loadModule('../src/api/assistant.ts', {
  './http': { currentApiContext: ctx, apiClient: () => ({}) }, '@/stores/app': { useAppStore: () => app }, './releases': releases,
}, { sessionStorage });
const draft = { target: 'function', draft: { name: 'device_label' }, ontologyId: 'device-a', version: 'v1', identity: 'user-a' };
assistantApi.putAssistantPrefill(draft);
assert.throws(() => assistantApi.putAssistantPrefill({ ...draft, draft: { name: 'password=secret' } }), /凭据/);
assert.equal(assistantApi.consumeAssistantPrefill('function', 'device-b'), null, 'another workspace cannot take the handoff');
assistantApi.putAssistantPrefill(draft);
assert.equal(assistantApi.consumeAssistantPrefill('object', 'device-a'), null, 'a different module leaves the handoff stored');
assert.equal(assistantApi.consumeAssistantPrefill('function', 'device-a').draft.name, 'device_label');
assert.equal(assistantApi.consumeAssistantPrefill('function', 'device-a'), null, 'a handoff is consumed once');
app.ontologyVersion = '—';
assert.equal(assistantApi.assistantVersionReady(), false, 'an unconfirmed empty version cannot hand off');
await releases.loadReleases();
assert.equal(assistantApi.assistantVersionReady(), true, 'successful empty release lookup establishes an explicit scoped baseline');
assistantApi.putAssistantPrefill({ ...draft, version: '—' });
assert.equal(assistantApi.consumeAssistantPrefill('function', 'device-a').version, '—', 'the confirmed empty baseline can be adopted');
releaseFailed = true;
await assert.rejects(releases.loadReleases(), /release read failed/);
assert.equal(assistantApi.assistantVersionReady(), false, 'a failed reload invalidates the empty baseline');
releaseFailed = false; await releases.loadReleases();
app.workspaceLoading = true;
assert.equal(assistantApi.assistantVersionReady(), false);
app.workspaceLoading = false;
app.ontologyVersion = 'v1';
assert.equal(assistantApi.assistantVersionReady(), true);

const raw = readFileSync(new URL('../src/components/BuildAssistant.vue', import.meta.url), 'utf8');
const { descriptor, errors } = parse(raw);
assert.equal(errors.length, 0);
compileScript(descriptor, { id: 'assistant-context' });
assert.equal(compileTemplate({ source: descriptor.template.content, filename: 'BuildAssistant.vue', id: 'assistant-context', compilerOptions: { expressionPlugins: ['typescript'] } }).errors.length, 0);
const output = ts.transpileModule(`${descriptor.scriptSetup.content}\nexport { prompt, history, conversation, error, busy, send };`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const page = {};
let finishSend;
const scope = vue.effectScope();
scope.run(() => runInNewContext(output, {
  exports: page, crypto, TextEncoder, sessionStorage,
  window: { location: { origin: 'http://localhost' }, addEventListener() {}, removeEventListener() {} },
  document: { querySelector: () => null, getElementById: () => null, addEventListener() {}, removeEventListener() {} },
  require: name => {
    const dependencies = {
      vue,
      'vue-router': { useRoute: () => ({ name: 'object-types', fullPath: '/objects?ontology=device-a', query: {} }), useRouter: () => ({}) },
      '@ant-design/icons-vue': {},
      '@/stores/app': { useAppStore: () => app },
      '@/composables/useAssistantQueue': { useAssistantQueue: () => ({ items: vue.ref([]), active: vue.ref(false), error: vue.ref(''), submitting: vue.ref(false), uncertain: vue.ref(''), nextBefore: vue.ref(null), refresh: async () => {}, recover: async () => {}, retry: async () => {}, enqueue: async () => {}, change: async () => {} }) },
'@/stores/auth': { useAuthStore: () => ({ user: { code: 'user-a', name: '管理员', account: 'user-a' } }) },
      '@/api/http': { currentApiContext: ctx, isApiError: () => false, apiClient: () => ({}) },
      '@/api/static': { invalidateStaticAfterWrite() {} }, '@/api/action': { invalidateActionSnapshot() {} },
      '@/api/releases': { loadReleases: async () => ({ kind: 'ok' }) },
      '@/composables/useAssistantDraft': { assistantFieldLabels: {} },
      '@/api/assistant': { ...assistantApi, assistantCurrentDefinition: () => undefined },
      '@/api/autoOntologyPlans': {
        applyWholeBuildPlan: async () => ({}), cancelBuildJob: async () => ({}), resumeBuildJob: async () => ({}),
        getBuildPlan: async () => null, listBuildPlans: async () => ({ items: [] }), listBuildConversations: async () => ({ items: [] }),
        createBuildConversation: async () => ({ id: 'C1', title: '', version: 1, messageCount: 0, messages: [] }),
        getBuildConversation: async () => ({ id: 'C1', title: '', version: 1, messageCount: 0, messages: [] }),
        sendBuildMessage: () => new Promise(resolve => { finishSend = resolve; }),
        renameBuildConversation: async () => ({ id: 'C1', version: 2 }), deleteBuildConversation: async () => {},
      },
    };
    if (name.endsWith('.vue')) return {};
    assert.ok(name in dependencies, name);
    return dependencies[name];
  },
}));
page.prompt.value = 'device object draft';
page.history.value = [{ role: 'user', content: 'first requirement' }];
const busyBefore = page.busy.value;
const pending = page.send();
for (let i = 0; i < 10 && typeof finishSend !== 'function'; i++) await new Promise(resolve => setImmediate(resolve));
assert.equal(typeof finishSend, 'function', JSON.stringify({ busyBefore, error: page.error.value, busy: page.busy.value, prompt: page.prompt.value, history: page.history.value.length }));
app.ontologyId = 'device-b';
finishSend({ id: 'C-stale', title: '', version: 2, messageCount: 1, messages: [{ role: 'assistant', seq: 1, content: 'wrong workspace' }] });
await pending;
assert.equal(page.conversation.value, null, 'workspace switch discards an in-flight conversation');
assert.equal(page.history.value.some(turn => turn.content === 'wrong workspace'), false);
assert.equal(page.history.value.some(turn => turn.content === 'first requirement'), false, 'the previous workspace history is not restored into the new scope');
scope.stop();
console.log('assistant context checks passed (prefill identity, empty baseline, stale workspace reply)');
