// Actual modal setup with in-memory requests only; no browser, backend tests or source connections.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, effectScope, nextTick, reactive, ref, watch } from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const filename = 'src/pages/data/SourceDatabaseBindingModal.vue';
const { descriptor, errors } = parse(readFileSync(filename, 'utf8'), { filename });
assert.deepEqual(errors, []);
const compiled = compileScript(descriptor, { id: 'source-grants' });
assert.deepEqual(compileTemplate({ filename, id: 'source-grants', source: descriptor.template.content,
  compilerOptions: { bindingMetadata: compiled.bindings } }).errors, []);
const tree = ts.createSourceFile(filename, descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
const source = ts.transpileModule(tree.statements.filter(s => !ts.isImportDeclaration(s)).map(s => s.getText(tree)).join('\n'),
  { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None } }).outputText;
const props = reactive({ systemId: 'EXT-fixture' }), open = ref(false), calls = [], scope = effectScope();
const request = (kind, path, body) => new Promise((resolve, reject) => calls.push({ kind, path, body, resolve, reject }));
const context = { computed, reactive, ref, watch, defineProps: () => props, defineModel: () => open,
  useReadonly: () => ({ readonly: ref(false) }), currentApiContext: () => ({ ontologyId: '8' }),
  apiClient: () => ({ get: path => request('get', path), put: (path, body) => request('put', path, body), post: path => request('post', path) }),
  message: { success: () => undefined, info: () => undefined } };
vm.createContext(context);
scope.run(() => vm.runInContext(source + '\nthis.editor = { form, data, actionOptions, grantCount, staleAction, boundaryChanged, valid, chooseAction, reauthorizeAction, save };', context));
const e = context.editor;
const settle = async () => { await nextTick(); await Promise.resolve(); await nextTick(); };
const latest = kind => { const call = calls.filter(c => c.kind === kind).at(-1); assert.ok(call); return call; };
const detail = { binding: { version: 5, datasourceId: 'DS', objectTypeCode: 'Fixture', username: 'writer', receiptTable: 'receipts',
  enabled: true, hasPassword: true, actions: { score_action: { version: 'v1', fields: { score: 'desired_score' } },
    name_action: { version: 'v1', fields: { name: 'desired_name' } }, retired_action: { version: 'v1', fields: { score: 'desired_score' } } } },
  datasources: [{ id: 'DS', name: 'source' }], objects: [{ id: 'Fixture', name: 'fixture', source: 'DS', columns: ['name', 'score'] }],
  actions: [{ id: 'score_action', name: 'score', version: 'v1', object: 'Fixture', parameters: [{ api: 'desired_score', name: 'score' }] },
    { id: 'name_action', name: 'name', version: 'v2', object: 'Fixture', parameters: [{ api: 'desired_name', name: 'name' }] },
    { id: 'fresh_action', name: 'fresh', version: 'v1', object: 'Fixture', parameters: [{ api: 'desired_name', name: 'name' }] }] };
open.value = true; await settle(); latest('get').resolve(structuredClone(detail)); await settle();
assert.equal(e.form.actionId, '', 'multiple grants require an explicit selection');
assert.equal(e.grantCount.value, 3);
assert.equal(e.actionOptions.value.length, 4, 'saved unavailable grants remain selectable');
e.chooseAction('score_action');
assert.deepEqual(JSON.parse(JSON.stringify(e.form.mapping)), [{ column: 'score', parameter: 'desired_score' }]);
e.form.mapping[0].parameter = 'unsaved';
assert.equal(e.data.value.binding.actions.score_action.fields.score, 'desired_score', 'editing never mutates the saved grant');
e.chooseAction('name_action');
assert.equal(e.form.actionVersion, 'v1'); assert.equal(e.staleAction.value, true); assert.equal(e.valid.value, false);
assert.equal(e.form.mapping[0].column, 'name', 'selecting a saved action loads that action mapping');
e.reauthorizeAction(); assert.equal(e.form.actionVersion, 'v2'); assert.equal(e.form.mapping.length, 0);
e.chooseAction('retired_action'); assert.equal(e.form.mapping[0].column, 'score'); assert.equal(e.staleAction.value, true);
e.chooseAction('fresh_action'); e.form.mapping.push({ column: 'name', parameter: 'desired_name' });
assert.equal(e.valid.value, true);
e.form.username = 'other-writer'; assert.equal(e.boundaryChanged.value, true); assert.equal(e.valid.value, false);
e.form.username = 'writer'; e.form.password = 'fixture-new-password';
assert.equal(e.boundaryChanged.value, false); assert.equal(e.valid.value, true, 'same-account password rotation remains available');
e.form.password = '';
const saving = e.save(); await settle(); const put = latest('put');
assert.equal(put.body.actionId, 'fresh_action'); assert.equal(put.body.password, undefined);
put.resolve({ version: 6 }); await settle();
const updated = structuredClone(detail); updated.binding.version = 6;
updated.binding.actions.fresh_action = { version: 'v1', fields: { name: 'desired_name' } };
latest('get').resolve(updated); await saving; await settle();
assert.equal(e.form.actionId, 'fresh_action', 'saving retains the selected action');
assert.equal(e.grantCount.value, 4); assert.equal(e.form.mapping[0].column, 'name');
scope.stop();
console.log('Source database grants modal: SFC, per-action mappings, stale versions, additive refresh, boundaries and password maintenance passed.');
