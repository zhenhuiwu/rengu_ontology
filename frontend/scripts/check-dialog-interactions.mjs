// Run only with user authorization. These checks execute source with controlled dependencies.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { createPinia, defineStore, setActivePinia } from 'pinia';
import { ref } from 'vue';

const read = path => readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8');
const evaluate = (source, globals) => runInNewContext(ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText, globals);
setActivePinia(createPinia());
const exported = {};
evaluate(read('stores/confirm.ts'), {
  exports: exported,
  require: name => name === 'pinia' ? { defineStore } : { usePreviewStore: () => ({ active: false }) },
});
const dialog = exported.useConfirmStore();
const first = dialog.ask({ title: '旧请求', target: 'A', irreversible: true });
const second = dialog.ask({ title: '新请求', target: 'B' });
assert.equal(await first, false, 'replacing a confirmation releases the original caller');
assert.equal(dialog.open, true);
assert.equal(dialog.req.target, 'B');
dialog.settle(true);
assert.equal(await second, true);
assert.equal(dialog.resolver, null);
dialog.settle(false);
assert.match(read('components/ConfirmActionModal.vue'), /watch\(\(\) => \[store.open, store.req\]/);

const roleSource = read('pages/admin/Roles.vue').match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
const ast = ts.createSourceFile('roles.ts', roleSource, ts.ScriptTarget.Latest, true);
const save = ast.statements.find(node => ts.isFunctionDeclaration(node) && node.name.text === 'saveNewRole');
const role = {}, nrSaving = ref(false), nrOpen = ref(true), readonly = ref(false);
let context = 'A', complete;
const writes = [], routes = [];
evaluate(`${save.getText(ast)}\nexports.save = saveNewRole;`, {
  exports: role, nrSaving, nrOpen, readonly, disposed: false,
  nr: { name: '维修人员', desc: '', perms: ['查看对象'] }, nrBase: ref(''), remote: ref(true),
  currentApiContext: () => ({ ontologyId: context }),
  call: async action => action(),
  createRole: body => { writes.push(body); return new Promise(resolve => { complete = resolve; }); },
  setQuery: query => routes.push(query), message: { success() {} },
});
const pending = role.save();
await role.save();
assert.equal(writes.length, 1, 'repeated submission creates one role');
assert.equal(nrSaving.value, true);
complete({ id: 'R1', name: '维修人员' }); await pending;
assert.equal(nrSaving.value, false);
assert.equal(nrOpen.value, false);
assert.equal(routes.length, 1);
nrOpen.value = true;
const stale = role.save(); context = 'B';
complete({ id: 'R2', name: '维修人员' }); await stale;
assert.equal(nrOpen.value, true, 'a stale save cannot close the next workspace form');
assert.equal(routes.length, 1);
readonly.value = true; await role.save();
assert.equal(writes.length, 2);

assert.match(read('pages/ontology/parts/BasicDefinitionEditor.vue'), /<a-form layout="vertical" :disabled="!allowed">/);
assert.match(read('pages/ontology/parts/ActionExecutionEditor.vue'), /:disabled="disabled \|\| loading"/);
assert.match(read('pages/data/Connections.vue'), /readonly.value \|\| saving.value \|\| formTesting.value/);
assert.match(read('pages/data/ExternalSystems.vue'), /class="ex-form" :disabled="readonly \|\| savingEdit"/);
assert.doesNotMatch(read('pages/functions/RealFunctions.vue'), /更多函数操作/);
const triggers = read('pages/qa/components/GoalTriggers.vue');
assert.match(triggers, /key="event" tab="触发条件"/);
assert.match(triggers, /key="goal" tab="执行目标"/);
assert.match(triggers, /blocked\.value \|\| !form\.name\.trim\(\) \|\| !form\.goal\.trim\(\)/);
console.log('Dialog interaction checks passed.');
