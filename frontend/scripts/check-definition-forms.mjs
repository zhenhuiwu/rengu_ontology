// Run: node scripts/check-definition-forms.mjs. Actual API/SFC modules, delayed reads and CR writes mocked.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
const read = (p) => readFileSync(new URL(`../src/${p}`, import.meta.url), 'utf8');
function load(file, deps, names = '', globals = {}) {
  let source = read(file); if (file.endsWith('.vue')) source = source.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
  const { outputText } = ts.transpileModule(`${source}\n${names ? `export { ${names} };` : ''}`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } });
  const exports = {}; runInNewContext(outputText, { exports, structuredClone, URLSearchParams, crypto, Error, AbortController, ...globals, require: (name) => name === 'vue' ? { ...vue, watch() {}, onBeforeUnmount() {} } : name.endsWith('.vue') ? {} : name === '@/utils/definitionCode' ? load('utils/definitionCode.ts', {}) : name === '@/utils/typeLabels' ? load('utils/typeLabels.ts', {}) : name in deps ? deps[name] : (() => { throw Error(name); })() }); return exports;
}
const ctx = vue.reactive({ demoAs: 'real-user', previewAs: '', ver: '' });
const key = () => JSON.stringify(ctx);
const calls = [], writes = [], starts = [];
let conflict = false, delay = null;
const api = { isReal: () => true, get: async (path, options) => {
  calls.push([path, options]);
  if (delay && path === '/object-types') { const pending = delay; delay = null; return pending; }
  if (path === '/build/owners') return [{ id: 'U-1', name: 'DB User' }];
  if (path === '/object-types') { const page = options.query.page; return { items: Array.from({ length: page === 1 ? 200 : 1 }, (_, i) => ({ id: `O-${(page-1)*200+i}`, name: 'DB object', api: `object_${i}` })), total: 201 }; }
  return { items: [], total: 0 };
} };
const staticApi = { staticContextKey: key, crStart: async (target, opts) => { starts.push({ target, opts }); return { join: 'CR-DB' }; }, crSave: async (crId, target, section, rows) => { if (conflict) throw Error('409 VERSION_CONFLICT'); writes.push({ crId, target, section, rows }); }, applyModelChange: async (target, sections) => { if (conflict) throw Object.assign(Error('409 VERSION_CONFLICT'), { crId: 'CR-RETRY' }); starts.push({ target }); for (const section of sections) writes.push({ target, section: section.section, rows: section.rows }); return { targetId: target.id, ver: 'v-test' }; }, fetchCR: async () => ({}), fetchCRItems: async () => [] };
const forms = load('api/definitionForms.ts', { './http': { apiClient: () => api, currentApiContext: () => ({ ...ctx }) }, './static': staticApi });
const choices = await forms.definitionChoices('object'); assert.equal(choices.objects.length, 201); assert.equal(choices.owners[0].id, 'U-1');
assert.ok(calls.every(([, options]) => options.headers['X-Demo-As'] === 'real-user'));
let finish; delay = new Promise((resolve) => finish = resolve); const old = forms.definitionChoices('object'); ctx.demoAs = 'other'; finish({ items: [{ id: 'PRIVATE' }], total: 1 }); await assert.rejects(old, /身份或版本/);
const values = { name: 'New object', api: 'new_object', group: 'Trade', owner: 'U-1', pk: 'id' };
const property = { api: 'id', name: 'ID', type: 'string', source: 'id', desc: '', group: '标识' };
await forms.saveDefinition('object', values, [property], undefined, [], { title: 'New definition' }, undefined, undefined, 1);
assert.equal(starts.at(-1).target.id, 'new_object'); assert.equal(starts.at(-1).target.isNew, true); assert.equal(writes.at(-1).section, 'properties'); assert.equal(writes.at(-1).rows[0].op, 'add');
await forms.saveDefinition('object', { ...values, api: 'immutable_api', name: 'Edited' }, [], { ...values, id: 'EXISTING-ID' }, [property], { join: 'CR-EXISTING' }, 'CR-EXISTING', undefined, 1);
assert.equal(writes.at(-1).target.id, 'EXISTING-ID'); assert.equal(writes.at(-1).rows[0].op, 'delete'); assert.ok(writes.at(-2).rows.every((r) => r.key !== 'api'));
conflict = true; const startCount = starts.length;
await assert.rejects(forms.saveDefinition('metric', { ...values, dims: [], variants: [] }, [], undefined, [], {}, 'CR-RETRY', undefined, 1), (error) => error.crId === 'CR-RETRY'); assert.equal(starts.length, startCount, 'retry resumes existing CR'); conflict = false;
// Actual form load, explicit variants, 409 input preservation and read-only function guard.
const readonly = vue.ref(false), open = vue.ref(true), props = { kind: 'metric', targetId: 'gmv', crId: 'CR-1' }, emits = [];
let saves = 0, failSave = true;
const editor = load('pages/ontology/parts/DefinitionEditor.vue', {
  '@ant-design/icons-vue': {},
  '@/composables/useAdaptivePageSize': { useAdaptivePageSize: () => ({ size: vue.ref(20), mode: vue.ref(20), ready: vue.ref(true) }) },
  '@/composables/useUnsavedGuard': { useUnsavedGuard: () => (fn) => fn(), confirmDiscard: async () => true }, 'ant-design-vue': { message: { error() {}, success() {}, info() {} } }, '@/stores/confirm': { useConfirmStore: () => ({ ask: async () => true }) }, '@/composables/useReadonly': { useReadonly: () => ({ readonly, reason: vue.ref('read-only') }) }, '@/api/http': { currentApiContext: () => ctx },
  'vue-router': { useRouter: () => ({ push() {}, currentRoute: vue.ref({ query: {} }) }) },
  '@/api/datasources': { listSupportedDatasources: async () => [{ id: 'DS-9', name: '设备库', type: 'PostgreSQL' }], listDsTables: async (id) => id === 'DS-9' ? [{ schema: 'public', name: 'asset', comment: '设备' }] : [] },
  '@/api/definitionForms': { definitionChoices: async () => ({ owners: [{ id: 'U-1', name: 'DB User' }], objects: [], dimensions: [{ id: 'D1', name: 'Region', api: 'region' }], metrics: [{ id: 'gmv', name: 'GMV', api: 'gmv_api', version: 'v3', status: '已发布' }] }), definitionDetail: async () => ({ fields: { id: 'gmv', name: 'Database metric', api: 'gmv_api', owner: 'U-1', group: 'Sales', dims: ['Region'], formula: 'DB formula', source: '设备库', table: 'asset', variants: [{ code: 'gmv', label: 'Net', default: true, api: 'gmv_api', version: 'v3' }] }, properties: [], items: [] }), definitionProperties: async () => [], definitionContext: () => ({ options: {} }), saveDefinition: async () => { saves++; if (failSave) throw Object.assign(Error('409'), { crId: 'CR-1' }); return { id: 'gmv', crId: 'CR-1' }; } },
  '@/api/static': { isStaticReal: () => true, fetchCR: async () => ({}), fetchCRItems: async () => [], fetchCurrentAfterWrite: async () => ({ lockVersion: 1 }) }, './useStaticCr': { draftFields: () => ({}), draftRows: (rows) => rows },
}, 'load,values,properties,variants,validation,save,resume,defaultRangeMode,defaultRangeDays,objectSection,openProp,focusValidation', { defineProps: () => props, defineModel: () => open, defineEmits: () => (...args) => emits.push(args) });
await editor.load(); assert.equal(editor.values.formula, 'DB formula'); assert.equal(editor.variants.value[0].code, 'gmv'); assert.equal(editor.validation.value, '');
assert.equal(editor.defaultRangeMode.value, 'none', 'new/old definitions do not invent a default window');
editor.defaultRangeMode.value = 'rolling_days'; assert.match(editor.validation.value, /1至93天/);
editor.defaultRangeDays.value = 7; assert.equal(editor.validation.value, '');
assert.equal(editor.values.defaultRange.days, 7);
editor.defaultRangeDays.value = 94; assert.match(editor.validation.value, /1至93天/);
editor.defaultRangeMode.value = 'none'; assert.equal(editor.values.defaultRange, null);
const setDefault = forms.execChanges({ ...values, defaultRange: { kind: 'rolling_days', days: 7 } });
assert.equal(setDefault.find(row => row.key === 'defaultRange').after.days, 7);
assert.equal(setDefault.find(row => row.key === 'defaultRange').op, 'add');
const clearDefault = forms.execChanges({ ...values, defaultRange: null }, { ...values, defaultRange: { kind: 'rolling_days', days: 7 } });
assert.equal(clearDefault.find(row => row.key === 'defaultRange').op, 'delete');
assert.ok(!forms.execChanges({ ...values }, { ...values }).some(row => row.key === 'defaultRange'), 'ordinary edits cannot create a default window');
editor.values.name = 'Unsaved name'; await editor.save(); assert.equal(editor.values.name, 'Unsaved name'); assert.equal(editor.resume.value, 'CR-1'); assert.equal(emits.length, 0);
readonly.value = true; await editor.save(); assert.equal(saves, 1); readonly.value = false;
editor.variants.value.push({ code: 'gmv', label: 'Duplicate', default: false }); assert.match(editor.validation.value, /不能重复/); editor.variants.value.pop();
failSave = false; await editor.save(); assert.equal(emits[0][0], 'saved'); assert.equal(open.value, false);
open.value = true; props.kind = 'object'; props.targetId = 'Device'; await editor.load();
assert.equal(editor.values.source, 'DS-9', 'saved connection name selects the real connection');
assert.equal(editor.values.table, 'public.asset', 'bare table name selects the catalog table');
editor.properties.value = Array.from({ length: 40 }, (_, index) => ({ api: 'field_' + index, name: '字段' + index, type: 'string', source: '', desc: '' }));
editor.properties.value[37].name = '';
editor.focusValidation();
assert.equal(editor.objectSection.value, 'properties');
assert.equal(editor.openProp.value, 37, 'invalid property row is pinpointed directly in EditableTable');
assert.match(editor.validation.value, /属性名称必填/);
editor.properties.value[37].name = '字段37';
assert.equal(editor.validation.value, '');
// Build guide mock sends zero requests; stale real completion cannot overwrite the new identity.
let isReal = false, guideCalls = 0;
const guide = load('pages/ontology/parts/BuildGuideDrawer.vue', {
  './buildGuideState': load('pages/ontology/parts/buildGuideState.ts', {}),
  '@/api/datasources': { getDatasourceMeta: async()=>({types:['PostgreSQL']}) },
  'vue-router': { useRouter: () => ({ push() {} }) }, '@/api/static': { isStaticReal: () => isReal }, '@/api/http': { currentApiContext: () => ctx, isApiError: () => false, apiClient: () => ({ isReal: () => true, get: async (path) => { guideCalls++; return path === '/object-types' ? { items: [{ id: 'O1', name: 'First', table: 'public.first' }, { id: 'O2', name: 'Second', table: 'public.second' }], total: 2 } : { total: 0, items: [] }; } }) },
}, 'load,steps', { defineModel: () => vue.ref(true) });
await guide.load(); assert.equal(guideCalls, 0); assert.equal(guide.steps.value[0].state, '演示模式');
isReal = true; await guide.load(); assert.equal(guide.steps.value[1].state, '待核对授权');
assert.match(guide.steps.value[1].detail, /2\/2/);
const fnStep = guide.steps.value.find((s) => s.title === '函数（可选）');
assert.equal(fnStep.state, '按需配置'); assert.match(fnStep.detail, /0 个函数/);
assert.equal(fnStep.paths.map((p) => p.path).join(), '/build/ontology/functions');
assert.equal(guide.steps.value[0].state, '待接入');

// Actual import contract: stable ids, whitelisted relationship selection and lock join; no property/SQL payload.
const importPosts = [];
const importApi = load('api/objectImport.ts', { './http': { apiClient: () => ({ post: async (path, body, options) => { importPosts.push({ path, body, options }); return { crId: 'CR-IMPORT', targets: [{ kind: 'object', id: 'Imported' }] }; } }) }, './definitionForms': { definitionContext: () => ({ key: key(), options: { headers: { 'X-Demo-As': ctx.demoAs }, query: { previewAs: ctx.previewAs, ver: ctx.ver } } }) }, './static': { staticContextKey: key, fetchCR: async () => ({ lockVersion: 17 }), invalidateStaticAfterWrite() {} } });
const importPreview = { datasourceId: 'DS-DB', schema: 'public', fingerprint: 'database-fingerprint', generator: '规则', warnings: [], tables: [{ name: 'orders', pk: ['id'], columns: [], fks: [] }], proposal: { objectTypes: [{ table: 'orders', id: 'orders', api: 'Orders', name: 'Orders', pk: 'id', group: 'Trade', datasource: 'DS-DB', desc: '', props: [property] }], linkTypes: [{ id: 'FK-1', name: 'belongs to', from: 'orders', to: 'stores' }] } };
await importApi.commitObjectImport(importPreview, ['orders'], importPreview.proposal.objectTypes, true, 17, ['FK-1']);
assert.equal(importPosts[0].body.releaseLockVersion, 17); assert.equal(importPosts[0].body.publish, true); assert.deepEqual(Array.from(importPosts[0].body.linkIds), ['FK-1']); assert.equal(importPosts[0].body.objectTypes[0].props, undefined);
let importWrites = 0, importEmits = [];
const importOpen = vue.ref(true);
const importer = load('pages/ontology/parts/ObjectImportDrawer.vue', {
  'vue-router': { useRouter: () => ({ push() {} }) },
  '@/composables/useUnsavedGuard': { useUnsavedGuard: () => (fn) => fn(), confirmDiscard: async () => true }, 'ant-design-vue': { message: { info() {}, success() {} } }, '@/api/http': { currentApiContext: () => ctx }, '@/api/datasources': { listSupportedDatasources: async () => [{ id: 'DS-DB', name: 'Database' }], listDsTables: async () => [], isDataReal: () => true }, '@/api/definitionForms': { definitionChoices: async () => ({ owners: [{ id: 'U-1', name: 'DB User' }] }) }, '@/composables/useReadonly': { useReadonly: () => ({ readonly, reason: vue.ref('read-only') }) }, '@/api/static': { fetchCurrentAfterWrite: async () => ({ lockVersion: 1 }) }, '@/api/objectImport': { previewObjectImport: async () => structuredClone(importPreview), commitObjectImport: async (_preview, _tables, rows, _include, _opts, linkIds) => { importWrites++; assert.equal(rows[0].id, rows[0].api); assert.deepEqual(Array.from(linkIds), []); return { crId: 'CR-IMPORT', targets: [{ kind: 'object', id: rows[0].id }] }; } },
}, 'load,tables,datasource,schema,selected,buildPreview,objects,selectedLinks,validation,commit', { defineModel: () => importOpen, defineEmits: () => (...args) => importEmits.push(args) });
await importer.load(); importer.tables.value = [{ schema: 'public', name: 'orders', comment: '' }]; importer.datasource.value = 'DS-DB'; importer.schema.value = 'public'; importer.selected.value = ['orders']; await importer.buildPreview();
assert.equal(importer.objects.value[0].id, 'Orders'); assert.equal(importer.selectedLinks.value.length, 0); importer.objects.value[0].owner = 'U-1'; assert.equal(importer.validation.value, '');
readonly.value = true; await importer.commit({ title: 'Import' }); assert.equal(importWrites, 0); readonly.value = false; await importer.commit({ title: 'Import' }); assert.equal(importWrites, 1); assert.equal(importEmits[0][1].crId, 'CR-IMPORT');

// Mapping uses actual GET choices/detail and the current release version for direct apply.
const mappingPuts = [];
const mappingApi = load('api/objectImport.ts', { './http': { apiClient: () => ({ isReal: () => true, get: async () => ({ items: [{ id: 'OBJ-REAL', name: 'Object', api: 'Object' }], total: 1 }), post: async (path, body, options) => { mappingPuts.push({ path, body, options }); return { targetId: 'OBJ-REAL', ver: 'v2' }; } }) }, './definitionForms': { definitionContext: () => ({ key: key(), options: { headers: { 'X-Demo-As': ctx.demoAs } } }) }, './static': { staticContextKey: key, invalidateStaticAfterWrite() {} } });
await mappingApi.commitTableMapping('DS-DB', 'public', 'orders', 'OBJ-REAL', 18);
assert.equal(mappingPuts[0].body.objectId, 'OBJ-REAL'); assert.equal(mappingPuts[0].body.lockVersion, 18); assert.match(mappingPuts[0].path, /mapping:apply$/); assert.equal(mappingPuts[0].body.objectType, undefined);
let mappingWrites = 0, mappingFails = true;
const mappingOpen = vue.ref(true), mappingEmits = [];
const mapper = load('pages/ontology/parts/ObjectMappingModal.vue', {
  '@/api/static': { fetchCurrentAfterWrite: async () => ({ lockVersion: 18 }) },
  'ant-design-vue': { message: { info() {}, success() {}, error() {} } }, '@/composables/useUnsavedGuard': { useUnsavedGuard: () => (fn) => fn() }, '@/composables/useReadonly': { useReadonly: () => ({ readonly, reason: vue.ref('read-only') }) }, '@/api/http': { currentApiContext: () => ctx }, '@/api/datasources': { isDataReal: () => true }, '@/api/definitionForms': { definitionDetail: async () => ({ fields: { source: 'old DS', table: 'old.table' } }) }, '@/api/objectImport': { mappingObjectChoices: async () => [{ id: 'OBJ-REAL', name: 'Object', api: 'Object' }], commitTableMapping: async () => { mappingWrites++; if (mappingFails) throw Error('409'); return { crId: 'CR-MAP' }; } },
}, 'load,loadObject,objectId,save', { defineProps: () => ({ datasourceId: 'DS-DB', datasourceName: 'DB', schema: 'public', table: 'orders', currentObjectId: 'OBJ-REAL' }), defineModel: () => mappingOpen, defineEmits: () => (...args) => mappingEmits.push(args) });
await mapper.load(); await mapper.loadObject(); await mapper.save({ title: 'Mapping' }); assert.equal(mapper.objectId.value, 'OBJ-REAL'); assert.equal(mappingEmits.length, 0);
readonly.value = true; await mapper.save(); assert.equal(mappingWrites, 1); readonly.value = false; mappingFails = false; await mapper.save(); assert.equal(mappingEmits[0][0], 'saved');

// The current release screen has its own permission, paging and stale-response checks.
await import('./check-release-history.mjs');

console.log('definition forms: full choices/context, new/existing targets, CR retry, real fields/variants, read-only and guide facts passed');
