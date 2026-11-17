// Actual shared action/event metadata editor with controlled replies, no HTTP or business writes.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';
import ts from 'typescript';
import * as vue from 'vue';

const source = readFileSync(new URL('../src/pages/ontology/parts/BasicDefinitionEditor.vue', import.meta.url), 'utf8');
assert.match(source, /<a-form layout="vertical" :disabled="!allowed">/);
const { descriptor } = parse(source);
const script = compileScript(descriptor, { id: 'basic-editor' });
assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: 'BasicDefinitionEditor.vue', id: 'basic-editor', compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
const tick = async () => { await vue.nextTick(); await Promise.resolve(); };
const props = vue.reactive({ kind: 'event', target: { id: 'EVENT-1', name: '原名称', desc: '原说明' }, disabled: false });
const readonly = vue.ref(false), calls = [], events = [], page = {};
let failure = true, resolveWrite;
const imports = {
  vue: { ...vue, onBeforeUnmount() {} }, 'ant-design-vue': { message: { success() {} } },
  '@/api/http': { currentApiContext: () => ({ ontologyId: 'synthetic' }) },
  '@/composables/useReadonly': { useReadonly: () => ({ readonly, reason: vue.ref('') }) },
  '@/composables/useUnsavedGuard': { useUnsavedGuard: () => action => action() },
  '@/api/static': {
    fetchCurrentAfterWrite: async () => ({ lockVersion: 31 }),
    applyModelChange: async (...args) => {
      calls.push(JSON.parse(JSON.stringify(args)));
      if (failure === true) throw Error('version conflict');
      if (failure === 'pending') await new Promise(resolve => { resolveWrite = resolve; });
    },
  },
};
const compiled = ts.transpileModule(`${descriptor.scriptSetup.content}\nexport { edit, save, form, open, error, saving };`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
runInNewContext(compiled, { exports: page, Error, defineProps: () => props, defineEmits: () => (...event) => events.push(event), require: name => imports[name] });
page.edit(); page.form.name = '新名称'; await page.save();
assert.equal(page.open.value, true); assert.match(page.error.value, /version conflict/);
failure = false; await page.save();
assert.equal(page.open.value, false); assert.deepEqual(events[0], ['saved', 'EVENT-1']);
assert.deepEqual(calls[1], [{ kind: 'event', id: 'EVENT-1', name: '原名称' }, [{ section: 'def', rows: [{ key: 'name', op: 'update', before: '原名称', after: '新名称' }] }], 31]);
readonly.value = true; page.edit(); assert.equal(page.open.value, false);
readonly.value = false; props.kind = 'action'; await tick(); page.edit(); page.form.desc = '  保留说明格式\n';
failure = 'pending'; const pending = page.save(); await tick();
props.target = { id: 'ACTION-2', name: '其他动作', desc: '' }; await tick(); resolveWrite(); await pending;
assert.equal(page.open.value, false); assert.equal(events.length, 1, 'late save cannot update another selected definition');
assert.equal(calls.at(-1)[1][0].rows[0].after, '  保留说明格式\n');
console.log('Basic definition editor passed: minimal changes, version pinning, failure preservation, readonly and stale-selection isolation.');
