// Conversation creation key and stale save. No model, HTTP or database.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';
import ts from 'typescript';
import * as vue from 'vue';

const raw = readFileSync(new URL('../src/components/BuildAssistant.vue', import.meta.url), 'utf8');
const { descriptor, errors } = parse(raw);
assert.deepEqual(errors, []);
compileScript(descriptor, { id: 'assistant-receipt' });
assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: 'BuildAssistant.vue', id: 'assistant-receipt', compilerOptions: { expressionPlugins: ['typescript'] } }).errors.length, 0);
const output = ts.transpileModule(`${descriptor.scriptSetup.content}\nexport { prompt, history, conversation, plan, creationKey, restoredConversationId, error, busy, saving, send, save };`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const app = vue.reactive({ ontologyId: '8', ontologyVersion: 'v1', persona: 'admin', assistantOpen: false, setAssistantOpen(value) { this.assistantOpen = value; } });
const context = vue.reactive({ ontologyId: '8', demoAs: 'admin', ver: '', previewAs: '' });
const created = [];
let finishSave;
const page = {};
const scope = vue.effectScope();
scope.run(() => runInNewContext(output, {
  exports: page, crypto, TextEncoder, sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  window: { location: { origin: 'http://localhost' }, addEventListener() {}, removeEventListener() {} },
  document: { querySelector: () => null, getElementById: () => null, addEventListener() {}, removeEventListener() {} },
  require: name => {
    const dependencies = {
      vue, 'vue-router': { useRoute: () => ({ name: 'glossary', fullPath: '/build/ontology/glossary', query: {} }), useRouter: () => ({}) },
      '@ant-design/icons-vue': {},
      '@/stores/app': { useAppStore: () => app },
      '@/composables/useAssistantQueue': { useAssistantQueue: () => ({ items: vue.ref([]), active: vue.ref(false), error: vue.ref(''), submitting: vue.ref(false), uncertain: vue.ref(''), nextBefore: vue.ref(null), refresh: async () => {}, recover: async () => {}, retry: async () => {}, enqueue: async () => {}, change: async () => {} }) },
'@/stores/auth': { useAuthStore: () => ({ user: { code: 'user-a', name: '管理员', account: 'user-a' } }) },
      '@/api/http': { currentApiContext: () => context, isApiError: () => false },
      '@/api/static': { invalidateStaticAfterWrite() {} }, '@/api/action': { invalidateActionSnapshot() {} },
      '@/api/releases': { loadReleases: async () => ({ kind: 'ok' }) },
      '@/composables/useAssistantDraft': { assistantFieldLabels: {} },
      '@/api/assistant': { assistantVersionReady: () => !!app.ontologyVersion && app.ontologyVersion !== '—', assistantCurrentDefinition: () => undefined },
      '@/api/autoOntologyPlans': {
        createBuildConversation: async body => { created.push(body); return { id: 'C1', title: '', version: 1, messageCount: 0, messages: [] }; },
        sendBuildMessage: async () => ({ id: 'C1', title: '', version: 2, messageCount: 1, messages: [] }),
        listBuildConversations: async () => ({ items: [] }), listBuildPlans: async () => ({ items: [] }),
        getBuildConversation: async () => ({ id: 'C1', title: '', version: 1, messageCount: 0, messages: [] }),
        getBuildPlan: async () => null,
        applyWholeBuildPlan: () => new Promise(resolve => { finishSave = resolve; }),
        cancelBuildJob: async () => ({}), resumeBuildJob: async () => ({}),
        renameBuildConversation: async () => ({ id: 'C1', version: 2 }), deleteBuildConversation: async () => {},
      },
    };
    if (name.endsWith('.vue')) return {};
    assert.ok(name in dependencies, name);
    return dependencies[name];
  },
}));
async function digest(content) {
  const turns = [{ role: 'user', content }];
  const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify({ turns, planId: undefined })));
  return [...new Uint8Array(bytes)].map(byte => byte.toString(16).padStart(2, '0')).join('');
}
page.history.value = [{ role: 'user', content: '保留原同义词' }];
page.creationKey.value = 'a'.repeat(32);
page.prompt.value = '继续这个说明';
await page.send();
assert.equal(created[0].clientKey, await digest('保留原同义词'), 'existing turns address the conversation by their digest');
assert.notEqual(created[0].clientKey, 'a'.repeat(32), 'a stored creation key cannot override a mismatched history digest');
page.conversation.value = null;
page.creationKey.value = '';
page.restoredConversationId.value = '';
page.history.value = [{ role: 'user', content: '改成另一段要求' }];
page.prompt.value = '继续';
await page.send();
assert.equal(created[1].clientKey, await digest('改成另一段要求'));
assert.notEqual(created[0].clientKey, created[1].clientKey, 'a different history cannot reuse the previous conversation key');
page.plan.value = { id: 'P1', lockVersion: 3, title: '计划', steps: [{ state: 'pending', target: 'knowledge', key: 's1', patch: {}, dependsOn: [] }] };
page.conversation.value = { id: 'C1', title: '', version: 2, messageCount: 1 };
const pending = page.save();
await vue.nextTick();
app.ontologyId = '9';
finishSave({ id: 'P1', lockVersion: 4, title: '过期计划', steps: [{ state: 'applied', target: 'knowledge', key: 's1', patch: {}, dependsOn: [] }] });
await pending;
assert.equal(page.plan.value, null, 'a save from the previous workspace cannot replace the cleared plan');
assert.equal(page.saving.value, false);
context.ver = 'v2026.11.1';
page.plan.value = { id: 'P2', lockVersion: 1, title: '只读', steps: [{ state: 'pending', target: 'knowledge', key: 's2', patch: {}, dependsOn: [] }] };
const writes = created.length;
await page.save();
assert.equal(created.length, writes, 'a raw version context does not save');
scope.stop();
console.log('assistant save checks passed (history digest, stale workspace save, raw version save)');
