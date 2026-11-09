// Pure frontend state check: no browser, backend, HTTP, model, or business data.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';
import ts from 'typescript';
import * as vue from 'vue';

const file = '../src/pages/qa/components/QaResultView.vue';
const { descriptor, errors } = parse(readFileSync(new URL(file, import.meta.url), 'utf8'));
assert.deepEqual(errors, []);
const compiled = compileScript(descriptor, { id: file });
assert.deepEqual(compileTemplate({ id: file, filename: file, source: descriptor.template.content,
  compilerOptions: { bindingMetadata: compiled.bindings } }).errors, []);
const output = ts.transpileModule(`${descriptor.scriptSetup.content}\nexport { view, selectView, storageKey };`, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText;
const storage = new Map();
const dateTime = {};
runInNewContext(ts.transpileModule(readFileSync(new URL('../src/utils/dateTime.ts', import.meta.url), 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports: dateTime });
let unavailable = false;
const localStorage = {
  getItem(key) { if (unavailable) throw Error('unavailable'); return storage.get(key) ?? null; },
  setItem(key, value) { if (unavailable) throw Error('unavailable'); storage.set(key, value); },
};
function mount(overrides = {}, identity = {}) {
  const { authCode = 'user-a', ...apiIdentity } = identity;
  const auth = vue.reactive({ user: authCode ? { code: authCode } : null });
  const context = vue.reactive({ demoAs: null, ontologyId: '8', ver: '', previewAs: '', ...apiIdentity });
  const props = vue.reactive({ sessionId: 'S0006', turnId: 'S0006-T009', question: '按状态统计数量',
    table: { title: 'NEVER_STORE_THIS_RESULT', summary: '2 rows', columns: [], items: [] }, ...overrides });
  const exports = {}, scope = vue.effectScope();
  scope.run(() => runInNewContext(output, { exports, localStorage, defineProps: () => props,
    require: name => name === 'vue' ? vue : name === '@/api/http' ? { currentApiContext: () => context }
      : name === '@/utils/dateTime' ? dateTime
      : name === '@/stores/auth' ? { useAuthStore: () => auth } : {},
  }));
  return { ...exports, props, context, auth, stop: () => scope.stop() };
}
let card = mount();
assert.equal(card.context.demoAs, null);
assert.ok(card.storageKey.value, 'a normal Cookie user must persist without any demo identity');
assert.equal(card.view.value, 'table');
card.selectView('bar'); const key = card.storageKey.value; card.stop();
card = mount(); assert.equal(card.view.value, 'bar', 'reload restores a toolbar choice');
card.props.request = { type: 'line' };
assert.equal(card.view.value, 'line'); card.stop();
card = mount(); assert.equal(card.view.value, 'line', 'reload restores a chart follow-up');
card.selectView('table'); card.stop();
card = mount({ request: { type: 'line' } });
assert.equal(card.view.value, 'table', 'saved manual selection takes priority over an old in-memory request');
card.context.ontologyId = '9';
assert.equal(card.view.value, 'table', 'a previous scope request cannot override the new scope default');
assert.equal(storage.size, 1, 'changing context must never write the previous card under a new scope');
card.stop();
for (const [props, identity] of [
  [{}, { ontologyId: '9' }], [{}, { authCode: 'user-b' }], [{}, { ver: 'old' }], [{}, { previewAs: 'user-b' }],
  [{ sessionId: 'S0007' }, {}], [{ turnId: 'S0006-T010' }, {}],
]) {
  card = mount(props, identity);
  assert.equal(card.view.value, 'table', 'another scope cannot inherit this card preference'); card.stop();
}
storage.set(key, 'invalid');
card = mount({ question: '用柱状图展示' }); assert.equal(card.view.value, 'bar');
card.selectView({ rows: ['NEVER_STORE_THIS_RESULT'] });
assert.equal(storage.get(key), 'invalid', 'unknown values must not be stored'); card.stop();
unavailable = true;
card = mount(); card.selectView('bar'); assert.equal(card.view.value, 'bar'); card.stop();
assert.ok(!JSON.stringify([...storage]).includes('NEVER_STORE_THIS_RESULT'));
console.log('QA chart preferences: reload, follow-up, manual table, scope isolation, invalid/blocked storage passed.');
