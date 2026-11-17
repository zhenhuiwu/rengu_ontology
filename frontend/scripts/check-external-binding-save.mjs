// Runs the actual Vue setup with in-memory responses, without backend tests or source writes.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, effectScope, nextTick, reactive, ref, watch } from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const filename = 'src/pages/data/ExternalReadBindingModal.vue';
const { descriptor, errors } = parse(readFileSync(filename, 'utf8'), { filename });
assert.deepEqual(errors, []);
const compiled = compileScript(descriptor, { id: 'external-binding-check' });
assert.deepEqual(compileTemplate({ filename, id: 'external-binding-check', source: descriptor.template.content,
  compilerOptions: { bindingMetadata: compiled.bindings } }).errors, []);
const tree = ts.createSourceFile(filename, descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
const source = ts.transpileModule(tree.statements.filter(s => !ts.isImportDeclaration(s)).map(s => s.getText(tree)).join('\n'),
  { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None } }).outputText;
// Binding discovery precedes database-only status reads; drain both async stages before assertions.
const settle = async () => { await nextTick(); await new Promise(setImmediate); await nextTick(); };

function harness({ kind = 'table', enabled = false, version = 4, native = false, columnCount = 2 } = {}) {
  const props = reactive({ objectId: 'Device' }), open = ref(false), readonly = ref(false);
  const context = reactive({ ontologyId: '8', ver: '' }), calls = [], events = [], scope = effectScope(), cleanup = [];
  const statusReads = [], captureReads = [];
  const runtimeReads = [];
  let deferStatus = false;
  let discard = true, discardRequests = 0;
  const status = (pending, value) => deferStatus ? new Promise(resolve => pending.push(resolve)) : Promise.resolve(value);
  const model = { version, datasourceId: 'DS-001', schema: 'MixedCase', table: 'DeviceRows',
    datasourceType: native ? 'Elasticsearch' : 'MySQL',
    availableColumns: [native ? '_id' : 'ID', 'Score', ...Array.from({ length: columnCount - 2 }, (_, i) => `Field${i}`)], requiredColumn: native ? '_id' : 'ID', readColumns: [native ? '_id' : 'ID', 'Score'],
    sourceKind: kind, declaredUniqueKey: kind === 'view' ? 'ID' : null };
  const sandbox = {
    computed, ref, watch, JSON, Error, onScopeDispose: fn => cleanup.push(fn),
    useAdaptivePageSize: () => ({ size: ref(5) }),
    useUnsavedGuard: dirty => async action => { if (dirty()) { discardRequests++; if (!discard) return false; } action(); return true; },
    defineProps: () => props, defineModel: () => open,
    defineEmits: () => name => events.push(['emit', name]), currentApiContext: () => context,
    useReadonly: () => ({ readonly }), getObjectMirror: () => { runtimeReads.push('mirror'); return status(statusReads, { complete: true }); },
    getObjectCdc: () => { runtimeReads.push('cdc'); return status(captureReads, { enabled }); },
    apiClient: () => ({ get: async () => structuredClone(model),
      put: (path, body) => new Promise((resolve, reject) => calls.push({ path, body, resolve, reject })) }),
    message: { success: text => events.push(['success', text]), info: text => events.push(['info', text]) },
  };
  vm.createContext(sandbox);
  scope.run(() => vm.runInContext(source + '\nthis.modal = { binding, columns, valid, hasChanges, error, busy, save, close, compositionSaved, mirror, cdc, page, search, size, filtered, visibleColumns };', sandbox));
  return { ...sandbox.modal, open, props, readonly, context, calls, events,
    statusReads, captureReads, runtimeReads, deferStatus() { deferStatus = true; },
    setDiscard(value) { discard = value; }, get discardRequests() { return discardRequests; },
    async start() { open.value = true; await settle(); }, dispose() { cleanup.forEach(fn => fn()); scope.stop(); } };
}

{
  const h = harness({ native: true, columnCount: 82 }); await h.start();
  h.page.value = 9;
  assert.equal(h.visibleColumns.value.size, 5);
  const selected = [...h.columns.value];
  h.columns.value.push([...h.visibleColumns.value][0]);
  h.search.value = 'Score'; await nextTick();
  assert.equal(h.page.value, 1);
  assert.equal(h.filtered.value.length, 1);
  assert.ok(selected.every(column => h.columns.value.includes(column)), 'search and paging retain off-page selections');
  h.setDiscard(false); await h.close(); assert.equal(h.open.value, true);
  h.setDiscard(true); await h.close(); assert.equal(h.open.value, false);
  assert.equal(h.discardRequests, 2); h.dispose();
  assert.match(descriptor.template.content, /v-for="column in binding.availableColumns" v-show="visibleColumns.has\(column\)"/, 'all checkbox registrations survive page changes');
}

{
  const h = harness({ native: true }); await h.start();
  assert.equal(h.valid.value, true, 'native grants do not require a mirror');
  assert.deepEqual(h.runtimeReads, [], 'native binding does not probe mirror or CDC');
  h.columns.value = ['_id']; const saving = h.save();
  assert.deepEqual([...h.calls[0].body.readColumns], ['_id']);
  h.calls[0].resolve({ changed: true }); await saving;
  assert.match(h.events.find(event => event[0] === 'success')[1], /直接查询 Elasticsearch/);
  assert.deepEqual(h.runtimeReads, []); h.dispose();
}

{
  const h = harness(); await h.start(); h.columns.value = ['ID']; h.deferStatus();
  const refresh = h.compositionSaved();
  assert.deepEqual(h.events, [['emit', 'saved']], 'composition save reaches the owning page');
  h.statusReads[0]({ complete: false, stale: true }); h.captureReads[0]({ enabled: true }); await refresh;
  assert.equal(h.mirror.value.stale, true); assert.equal(h.cdc.value.enabled, true);
  assert.deepEqual([...h.columns.value], ['ID'], 'summary refresh preserves unsaved read-column edits');
  assert.equal(h.binding.value.version, 4); assert.equal(h.open.value, true);
  const old = h.compositionSaved(); h.context.ontologyId = '9'; await settle();
  h.statusReads[2]({ complete: true }); h.captureReads[2]({ enabled: false }); await settle();
  h.statusReads[1]({ complete: false, stale: true }); h.captureReads[1]({ enabled: true }); await old;
  assert.equal(h.mirror.value.complete, true); assert.equal(h.mirror.value.stale, undefined);
  assert.equal(h.cdc.value.enabled, false, 'old composition status cannot overwrite the next workspace');
  h.dispose();
}

for (const kind of ['table', 'view']) {
  const h = harness({ kind, enabled: kind === 'table' }); await h.start();
  assert.equal(h.valid.value, true, 'unchanged grant can be checked while CDC is active');
  h.columns.value.reverse(); assert.equal(h.hasChanges.value, false, 'order is not a grant change');
  const saving = h.save(); assert.equal(h.calls.length, 1, 'all saves reach the shared server contract');
  assert.equal(h.calls[0].body.version, 4);
  if (kind === 'view') assert.equal(h.calls[0].body.declaredUniqueKey, 'ID');
  h.calls[0].resolve({ changed: false }); await saving;
  assert.deepEqual(h.events, [['info', '读取授权未变化']]); assert.equal(h.open.value, false);
  h.dispose();
}
{
  const h = harness({ enabled: true }); await h.start();
  h.columns.value = ['ID']; assert.equal(h.hasChanges.value, true); assert.equal(h.valid.value, false);
  await h.save(); assert.equal(h.calls.length, 0, 'active CDC still blocks grant changes');
  h.dispose();
}
{
  const h = harness(); await h.start(); h.columns.value = ['ID'];
  const saving = h.save(); h.calls[0].resolve({ changed: true }); await saving;
  assert.deepEqual(h.events.map(e => e[0]), ['success', 'emit']); assert.equal(h.open.value, false);
  h.dispose();
}
{
  const h = harness(); await h.start(); const saving = h.save();
  h.calls[0].reject(new Error('绑定版本冲突')); await saving;
  assert.equal(h.open.value, true); assert.equal(h.error.value, '绑定版本冲突');
  assert.deepEqual([...h.columns.value], ['ID', 'Score']); assert.equal(h.busy.value, false);
  h.dispose();
}
{
  const h = harness(); await h.start(); const saving = h.save();
  h.context.ontologyId = '9'; await settle(); h.calls[0].resolve({ changed: true }); await saving;
  assert.deepEqual(h.events, []); assert.equal(h.open.value, true, 'old response cannot close a new workspace form');
  h.dispose();
}
{
  const h = harness(); await h.start(); h.readonly.value = true;
  await h.save(); assert.equal(h.calls.length, 0); h.dispose();
}
{
  const h = harness(); await h.start(); const saving = h.save(); h.dispose();
  h.calls[0].resolve({ changed: true }); await saving;
  assert.deepEqual(h.events, [], 'an unmounted parent cannot publish a stale save notification');
}
console.log('external binding save: table/view no-op, active CDC, real change, conflict, workspace switch and readonly passed');
