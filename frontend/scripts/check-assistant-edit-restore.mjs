// Local edit-preview recovery and explicit fresh baseline lookup; no API/DB/model.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';
import ts from 'typescript';
import * as vue from 'vue';

const raw = readFileSync(new URL('../src/components/BuildAssistant.vue', import.meta.url), 'utf8');
const { descriptor, errors } = parse(raw);
assert.equal(errors.length, 0); compileScript(descriptor, { id: 'assistant' });
assert.equal(compileTemplate({ source: descriptor.template.content, filename: 'BuildAssistant.vue', id: 'assistant', compilerOptions: { expressionPlugins: ['typescript'] } }).errors.length, 0);
const output = ts.transpileModule(`${descriptor.scriptSetup.content}\nexport { editing, prompt, history, result, resultScope, historical, needsRebase, startEdit, editFunction, openAssistant, clearConversation, apply };`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const app = vue.reactive({ ontologyId: '16', ontologyVersion: 'v2026.11.1', persona: 'admin' });
const actor = vue.ref('user-a');
const route = vue.reactive({ name: 'functions', path: '/functions', query: { fn: 'FN-001', tab: 'test' }, fullPath: '/functions?ontology=16&fn=FN-001&tab=test' });
const context = () => ({ ontologyId: app.ontologyId, demoAs: actor.value });
const data = {};
const storage = { getItem: key => data[key] ?? null, setItem: (key, value) => { data[key] = value; }, removeItem: key => { delete data[key]; } };
const pointerKey = `ontology:assistant-edit:v2:user-a:16:${encodeURIComponent(route.fullPath)}`;
const definitionKey = 'ontology:assistant:v1:user-a:16:definition:function:FN-001';
const source = { id: 'FN-001', version: 'v1.0.0', lockVersion: 1, name: 'inspection_label', title: '巡检标签', desc: 'source description', timeoutS: 5, code: 'def inspection_label(score: int = None) -> str:\n    return "待检"' };
let getCount = 0, getSource = async () => source, applied = 0;
function mount() {
  const scope = vue.effectScope(), page = {};
  const imports = {
    vue: { ...vue, onMounted() {}, onBeforeUnmount() {} },
    'vue-router': { useRoute: () => route, useRouter: () => ({}) }, '@ant-design/icons-vue': {},
    'ant-design-vue': { message: { success() {} } }, '@/stores/app': { useAppStore: () => app },
    '@/api/http': { currentApiContext: context, apiClient: () => ({ get: async () => ({}) }) },
    '@/api/static': { invalidateStaticAfterWrite() {} }, '@/api/action': { invalidateActionSnapshot() {} },
    '@/api/releases': { loadReleases: async () => ({}) }, '@/composables/useAssistantDraft': { assistantFieldLabels: {} },
    '@/api/assistant': {
      assistantVersionReady: () => true, assistantCurrentDefinition: () => ({ target: 'function', targetId: route.query.fn }),
      clearAssistantPrefill() {}, putAssistantPrefill() { applied++; }, generateAssistantDraft: () => { throw Error('No model'); },
      getAssistantEditBase: async id => {
        assert.equal(id, 'function'); getCount++;
        const value = await getSource();
        return { target: 'function', targetId: value.id, version: value.version, lockVersion: value.lockVersion, name: value.name,
          base: { title: value.title, desc: value.desc, timeoutS: value.timeoutS, code: value.code } };
      },
    },
  };
  scope.run(() => runInNewContext(output, { exports: page, sessionStorage: storage, window: { location: { origin: 'http://localhost' }, dispatchEvent() {} }, require: name => { assert.ok(name in imports, name); return imports[name]; } }));
  return { page, stop: () => scope.stop() };
}
const first = mount();
await first.page.editFunction({ detail: { targetId: source.id } });
first.page.history.value = [{ role: 'user', content: 'only update the description' }];
first.page.prompt.value = 'unsent edit requirement';
first.page.result.value = { target: 'function', message: 'description patch', draft: { desc: 'new description' }, warnings: [], edit: { targetId: source.id, version: source.version, lockVersion: source.lockVersion } };
first.page.resultScope.value = { path: route.fullPath, version: app.ontologyVersion };
assert.deepEqual(Object.keys(JSON.parse(data[pointerKey])).sort(), ['lockVersion', 'target', 'targetId', 'version']);
const saved = { ...data }; first.stop();

const second = mount(), count = getCount;
assert.equal(second.page.editing.value, null, 'a pointer alone does not bind an edit session');
await second.page.openAssistant();
assert.equal(getCount, count, 'historical preview restoration does not silently rebase');
assert.equal(second.page.historical.value, true); assert.equal(second.page.needsRebase.value, true);
assert.equal(second.page.editing.value.base.desc, source.desc, 'comparison fields stay attached to their original preview');
assert.equal(second.page.prompt.value, 'unsent edit requirement');
assert.equal(second.page.result.value.draft.desc, 'new description');
await second.page.apply(); assert.equal(applied, 0, 'a restored historical preview cannot be adopted');
second.page.clearConversation();
assert.equal(second.page.editing.value, null, 'new conversation leaves the old edit context');
assert.equal(second.page.historical.value, false); assert.equal(second.page.needsRebase.value, false);
assert.equal(data[pointerKey], undefined, 'explicit clear removes the current recovery pointer');
assert.equal(data[definitionKey], undefined, 'explicit clear removes only the active conversation');
Object.assign(data, saved);
app.ontologyId = '4'; await second.page.openAssistant();
assert.equal(second.page.editing.value, null); assert.equal(getCount, count, 'another workspace cannot restore the old definition');
app.ontologyId = '16'; actor.value = 'user-b'; await second.page.openAssistant();
assert.equal(second.page.editing.value, null); assert.equal(getCount, count, 'another actor cannot restore the old conversation');
actor.value = 'user-a'; getSource = async () => ({ ...source, lockVersion: 2, version: 'v1.0.1' });
await second.page.openAssistant(); await second.page.startEdit(true);
assert.equal(second.page.editing.value.lockVersion, 2); assert.equal(second.page.result.value, null, 'explicit rebase discards the old preview');
assert.match(second.page.prompt.value, /unsent edit requirement/); assert.match(second.page.prompt.value, /only update/);
second.stop();

let finish;
getSource = () => new Promise(resolve => { finish = resolve; });
const third = mount(), pending = third.page.startEdit();
app.ontologyId = '4'; app.ontologyId = '16';
finish(source); await pending;
assert.equal(third.page.editing.value, null, 'a round-trip scope switch rejects the in-flight baseline');
third.stop();
const functions = readFileSync(new URL('../src/pages/functions/RealFunctions.vue', import.meta.url), 'utf8');
assert.match(functions, /key="versions" tab="版本历史"/);
console.log('assistant historical preview restoration, explicit rebase and scope rejection passed (no API/DB/model)');
