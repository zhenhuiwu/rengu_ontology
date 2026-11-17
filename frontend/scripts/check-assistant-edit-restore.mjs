// Local conversation recovery is scoped to the actor and workspace. No API/DB/model.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';
import ts from 'typescript';
import * as vue from 'vue';

const raw = readFileSync(new URL('../src/components/BuildAssistant.vue', import.meta.url), 'utf8');
const { descriptor, errors } = parse(raw);
assert.equal(errors.length, 0);
compileScript(descriptor, { id: 'assistant-restore' });
assert.equal(compileTemplate({ source: descriptor.template.content, filename: 'BuildAssistant.vue', id: 'assistant-restore', compilerOptions: { expressionPlugins: ['typescript'] } }).errors.length, 0);
const output = ts.transpileModule(`${descriptor.scriptSetup.content}\nexport { prompt, history, conversation, error, notice, newConversation };`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const data = {};
const sessionStorage = { getItem: key => data[key] ?? null, setItem: (key, value) => { data[key] = value; }, removeItem: key => { delete data[key]; } };
const app = vue.reactive({ ontologyId: '16', ontologyVersion: 'v2026.11.1', persona: 'admin', assistantOpen: false, setAssistantOpen(value) { this.assistantOpen = value; } });
const actor = vue.reactive({ code: 'user-a', name: '管理员', account: 'user-a' });
const context = () => ({ ontologyId: app.ontologyId, demoAs: actor.code });
function mount() {
  const scope = vue.effectScope(), page = {};
  scope.run(() => runInNewContext(output, {
    exports: page, crypto, TextEncoder, sessionStorage,
    window: { location: { origin: 'http://localhost' }, addEventListener() {}, removeEventListener() {} },
    document: { querySelector: () => null, getElementById: () => null, addEventListener() {}, removeEventListener() {} },
    require: name => {
      const dependencies = {
        vue, 'vue-router': { useRoute: () => ({ name: 'functions', fullPath: '/functions', query: {} }), useRouter: () => ({}) },
        '@ant-design/icons-vue': {},
        '@/stores/app': { useAppStore: () => app },
        '@/composables/useAssistantQueue': { useAssistantQueue: () => ({ items: vue.ref([]), active: vue.ref(false), error: vue.ref(''), submitting: vue.ref(false), uncertain: vue.ref(''), nextBefore: vue.ref(null), refresh: async () => {}, recover: async () => {}, retry: async () => {}, enqueue: async () => {}, change: async () => {} }) },
'@/stores/auth': { useAuthStore: () => ({ user: actor }) },
        '@/api/http': { currentApiContext: context, isApiError: () => false },
        '@/api/static': { invalidateStaticAfterWrite() {} }, '@/api/action': { invalidateActionSnapshot() {} },
        '@/api/releases': { loadReleases: async () => ({ kind: 'ok' }) },
        '@/composables/useAssistantDraft': { assistantFieldLabels: {} },
        '@/api/assistant': { assistantVersionReady: () => true, assistantCurrentDefinition: () => undefined },
        '@/api/autoOntologyPlans': {
          applyWholeBuildPlan: async () => ({}), cancelBuildJob: async () => ({}), resumeBuildJob: async () => ({}),
          getBuildPlan: async () => null, listBuildPlans: async () => ({ items: [] }), listBuildConversations: async () => ({ items: [] }),
          createBuildConversation: async () => ({ id: 'C1', title: '', version: 1, messageCount: 0, messages: [] }),
          getBuildConversation: async () => ({ id: 'C1', title: '', version: 1, messageCount: 0, messages: [] }),
          sendBuildMessage: async () => ({ id: 'C1', title: '', version: 2, messageCount: 0, messages: [] }),
          renameBuildConversation: async () => ({ id: 'C1', version: 2 }), deleteBuildConversation: async () => {},
        },
      };
      if (name.endsWith('.vue')) return {};
      assert.ok(name in dependencies, name);
      return dependencies[name];
    },
  }));
  return { page, stop: () => scope.stop() };
}
const keyFor = (user, ontology) => `ontology:build-conversation:v3:${JSON.stringify([user, ontology, undefined, undefined])}`;
const first = mount();
first.page.prompt.value = 'unsent edit requirement';
first.page.history.value = [{ role: 'user', content: 'only update the description' }];
await vue.nextTick();
assert.equal(JSON.parse(data[keyFor('user-a', '16')]).prompt, 'unsent edit requirement');
first.stop();
const second = mount();
assert.equal(second.page.prompt.value, 'unsent edit requirement', 'the same actor and workspace restore the unsent requirement');
assert.equal(second.page.history.value[0].content, 'only update the description');
app.ontologyId = '4';
await vue.nextTick();
assert.equal(second.page.prompt.value, '', 'another workspace cannot restore the old conversation');
assert.equal(second.page.history.value.length, 0);
app.ontologyId = '16';
await vue.nextTick();
assert.equal(second.page.prompt.value, 'unsent edit requirement');
actor.code = 'user-b'; actor.account = 'user-b';
await vue.nextTick();
assert.equal(second.page.prompt.value, '', 'another actor cannot restore the old conversation');
actor.code = 'user-a'; actor.account = 'user-a';
await vue.nextTick();
second.page.prompt.value = 'api_key sk-live-secret-value';
await vue.nextTick();
assert.equal(data[keyFor('user-a', '16')], undefined, 'credential-marked text is removed from the browser cache');
assert.match(second.page.notice.value, /凭据/);
second.page.prompt.value = 'clean requirement';
second.page.conversation.value = { id: 'C1', title: '', version: 1, messageCount: 0 };
second.page.newConversation();
assert.equal(second.page.conversation.value, null, 'a new conversation leaves the old server binding');
assert.equal(second.page.history.value.length, 0);
second.stop();
console.log('assistant conversation restore checks passed (same scope, other workspace, other actor, credential cache)');
