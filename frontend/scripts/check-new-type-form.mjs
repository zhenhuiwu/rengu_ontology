// Isolated SFC checks: real form logic, controlled promises, no HTTP/model/database calls.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
const require = createRequire(import.meta.url), vue = require('vue');
const context = vue.reactive({ ontologyId: '10', demoAs: 'DB-USER' });
const open = vue.ref(true), readonly = vue.ref(false), route = vue.reactive({ query: {} });
const writes = [], emitted = [], errors = [];
const confirmations = [];
let discard = true;
let failSave = false, catalogFailure = false, catalogReads = 0, catalogPending;
const api = { isReal: () => true, get: async (path, options) => {
  assert.equal(options.headers['X-Ontology-Id'], '10');
  if (path === '/build/owners') return [{ id: 'DB-USER', name: '真实负责人' }];
  assert.equal(path, '/object-types');
  return options.query.page === 1
    ? { items: Array.from({ length: 200 }, (_, n) => ({ id: `o${n}`, name: `实际对象${n}`, api: `o${n}` })), total: 201 }
    : { items: [{ id: 'o200', name: '实际对象200', api: 'o200' }], total: 201 };
} };
const imports = {
  vue: { ...vue, watch() {} },
  'vue-router': { useRoute: () => route, useRouter: () => ({ replace: async ({ query }) => { route.query = query; } }) },
  'ant-design-vue': { message: { success() {}, error: text => errors.push(text) } },
  '@/api/http': { apiClient: () => api, currentApiContext: () => context, isApiError: e => typeof e?.status === 'number' },
  '@/api/action': {
    loadWritebackSystems: async () => { catalogReads++; if (catalogPending) await catalogPending; if (catalogFailure) throw Error('系统目录暂时不可用'); },
    actionContextKey: (ctx = context) => JSON.stringify(ctx), crWriteOn: () => true, crErrText: e => e.message,
    fetchCR: async () => ({ id: 'OLD-CR', lockVersion: 7 }), fetchCRItems: async () => [], crChanges: {},
  },
  '@/api/static': {
    fetchCurrentAfterWrite: async () => ({ lockVersion: 7 }),
    applyModelChange: async (target, sections, version) => {
      writes.push(JSON.parse(JSON.stringify({ target, sections, version })));
      if (failSave) throw Error('保存失败');
      return { targetId: target.id };
    },
  },
  '@/composables/useReadonly': { useReadonly: () => ({ readonly, reason: vue.ref('历史版本') }) },
  '@/stores/confirm': { useConfirmStore: () => ({ ask: async request => { confirmations.push(request); return discard; } }) },
  '@/utils/definitionCode': { createDefinitionCode: kind => `${kind}_generated` },
};
const props = { kind: 'action', options: {}, rowForms: {
  params: { title: '参数', blank: () => ({}), fields: () => [{ k: 'api', label: 'API', required: true }] },
} };
const source = readFileSync(new URL('../src/pages/ontology/parts/NewActionEventForm.vue', import.meta.url), 'utf8')
  .match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1]
  + '\nexport { load, save, close, addRow, remove, rowId, mergeRows, form, rows, objects, canSave, saved, loading, error, saveError, selectedRows, activeTab, executionEditors };';
const exports = {};
runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText, {
  exports, defineProps: () => props, defineModel: () => open, defineEmits: () => (...args) => emitted.push(args),
  require: name => { if (name.endsWith('.vue')) return {}; assert.ok(name in imports, `Missing dependency: ${name}`); return imports[name]; },
});
const plain = value => JSON.parse(JSON.stringify(value));
let releaseCatalog;
catalogPending = new Promise(resolve => { releaseCatalog = resolve; });
const loading = exports.load();
await new Promise(setImmediate);
assert.equal(catalogReads, 1, 'new action reloads the external system directory');
assert.equal(exports.loading.value, true);
assert.equal(exports.canSave.value, false, 'saving waits for the external catalog');
releaseCatalog(); catalogPending = undefined; await loading;
assert.equal(exports.objects.value.length, 201, 'load every object directory page');
assert.equal(exports.form.owner, 'DB-USER');
Object.assign(exports.form, { name: '真实动作', api: 'new_action', targetKind: 'o200' });
exports.rows.params.push({ api: 'amount' });
assert.equal(exports.canSave.value, true);
await exports.save();
assert.equal(writes.length, 1, 'one atomic model change, no obsolete approval/CR write sequence');
assert.deepEqual(writes[0].target, { kind: 'action', id: 'new_action', name: '真实动作', isNew: true });
assert.equal(writes[0].version, 7);
assert.equal(writes[0].sections[0].rows.find(row => row.key === 'owner').after, 'DB-USER');
assert.equal(writes[0].sections[0].rows.find(row => row.key === 'approval').after, '免审');
assert.equal(writes[0].sections[1].rows[0].key, 'amount');
assert.deepEqual(emitted, [['saved', 'new_action']]);
assert.equal(open.value, false);
assert.equal(exports.saved.value, true);
open.value = true; exports.form.name = '保留本地修改'; failSave = true;
assert.equal(exports.saved.value, false);
await exports.save();
assert.equal(exports.form.name, '保留本地修改');
assert.equal(open.value, true);
assert.match(exports.saveError.value, /保存失败/);
const count = writes.length;
readonly.value = true; await exports.save(); assert.equal(writes.length, count);
readonly.value = false; context.demoAs = 'OTHER'; await exports.save(); assert.equal(writes.length, count);
context.demoAs = 'DB-USER'; catalogFailure = true;
await exports.load(); assert.match(exports.error.value, /系统目录暂时不可用/); assert.equal(exports.canSave.value, false);
catalogFailure = false; await exports.load(); assert.equal(exports.error.value, '');
assert.equal(catalogReads, 3, 'retry re-reads the failed catalog');
await exports.close();
assert.equal(confirmations.length, 0, 'automatic codes and default owner do not make an untouched form dirty');
open.value = true; await exports.load();
exports.form.name = '尚未保存'; discard = false;
await exports.close(); assert.equal(open.value, true, 'declining discard retains edits');
assert.equal(confirmations.length, 1);
discard = true; await exports.close(); assert.equal(open.value, false);
open.value = true; await exports.load();
exports.addRow('params'); exports.addRow('params');
assert.equal(exports.selectedRows.params, 1);
const retained = exports.rows.params[1], retainedKey = exports.rowId(retained);
await exports.remove('params', 0);
assert.equal(exports.rows.params[0], retained);
assert.equal(exports.rowId(retained), retainedKey, 'removing a preceding row retains editor identity');
assert.equal(exports.selectedRows.params, 0);
props.rowForms.effects = { title: '副作用', blank: () => ({}), fields: () => [] };
await exports.load();
Object.assign(exports.form, { name: '待校验动作', targetKind: 'o200' });
exports.rows.effects.push({ target: 'first' }, { target: 'second' });
exports.executionEditors.value = [{ section: 'effects', row: exports.rows.effects[1], validate: () => false }];
const beforeInvalid = writes.length;
await exports.save();
assert.equal(writes.length, beforeInvalid);
assert.equal(exports.activeTab.value, 'effects');
assert.equal(exports.selectedRows.effects, 1, 'failed validation opens the exact hidden editor');
exports.executionEditors.value = [];
props.assistantDraft = { name: '助手带入内容' }; await exports.load();
const beforeAssistantClose = confirmations.length;
await exports.close(); assert.equal(confirmations.length, beforeAssistantClose + 1, 'unsaved assistant input asks before discard');
props.assistantDraft = undefined; open.value = true;
const beforeEvent = catalogReads;
props.kind = 'event'; await exports.load(); assert.equal(catalogReads, beforeEvent, 'event forms do not depend on writeback systems');
const row = (key, after) => ({ key, op: 'add', after });
assert.deepEqual(plain(exports.mergeRows([row('a', 1)], [row('a', 2)], [row('a', 1), row('b', 3)])), [row('a', 2), row('b', 3)]);
assert.throws(() => exports.mergeRows([row('a', 1)], [row('a', 2)], [row('a', 3)]), /已在别处修改/);
console.log('New action/event form: catalog wait/retry, atomic direct-save, failed input preservation and context guards passed.');
