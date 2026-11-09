// Actual form setup and controlled promises only; no HTTP or database access.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, effectScope, nextTick, reactive, ref, watch } from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const filename = 'src/pages/data/GovernedBindingModal.vue';
const { descriptor, errors } = parse(readFileSync(filename, 'utf8'), { filename });
assert.deepEqual(errors, []);
const compiled = compileScript(descriptor, { id: 'binding-check' });
assert.deepEqual(compileTemplate({ filename, id: 'binding-check', source: descriptor.template.content,
  compilerOptions: { bindingMetadata: compiled.bindings } }).errors, []);
const tree = ts.createSourceFile(filename, descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
const source = ts.transpileModule(tree.statements.filter(s => !ts.isImportDeclaration(s)).map(s => s.getText(tree)).join('\n'),
  { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None } }).outputText;
const settle = async () => { await nextTick(); await Promise.resolve(); await nextTick(); };
const plain = value => JSON.parse(JSON.stringify(value));
class ApiError extends Error { constructor() { super('version conflict'); this.code = 'VERSION_CONFLICT'; } }
function harness(external = true) {
  const props = reactive({ objectId: 'Device', external }), context = reactive({ ontologyId: '8', ver: '' });
  const open = ref(false), readonly = ref(false), scope = effectScope(), calls = [], events = [], cleanup = [];
  let accepted = false, reads = 0;
  const model = { table: 'device', columns: [{ column: 'id', name: '编号', api: 'id', writable: false },
    { column: 'score', name: '得分', api: 'score', writable: true }],
    properties: [{ api: 'score', name: '得分', column: 'score', type: 'number' }], mirrorSources: [],
    readColumns: ['id', 'score'], writeColumns: [], bound: true, supplementaryAvailable: true,
    bindingVersion: 'bv1', compositionVersion: 3, supplementary: null };
  const request = (method, path, body) => new Promise((resolve, reject) => calls.push({ method, path, body, resolve, reject }));
  const sandbox = { computed, ref, watch, structuredClone, JSON, Error,
    defineProps: () => props, defineModel: () => open, defineEmits: () => name => events.push(name),
    onScopeDispose: fn => cleanup.push(fn), currentApiContext: () => context,
    useReadonly: () => ({ readonly }), isApiError: e => e instanceof ApiError,
    confirmDiscard: async () => accepted, message: { success: () => events.push('success') },
    apiClient: () => ({ get: async () => { reads++; return structuredClone(model); },
      put: (path, body) => request('put', path, body), delete: path => request('delete', path) }) };
  vm.createContext(sandbox);
  scope.run(() => vm.runInContext(source + '\nthis.form = { data, sources, reads, writes, busy, error, conflict, valid, save, reload, remove };', sandbox));
  return { ...sandbox.form, props, context, open, readonly, calls, events, model,
    get readCount() { return reads; }, accept(value) { accepted = value; },
    async start() { open.value = true; await settle(); }, dispose() { cleanup.forEach(fn => fn()); scope.stop(); } };
}
function edit(h) {
  h.sources.value = [{ kind: 'table', inspecting: false,
    source: { table: 'scores', mainKey: 'id', joinKey: 'device_id', cardinality: 'many',
      fields: { score: { column: 'value', aggregate: 'sum', conflict: 'coalesce' } } },
    candidates: { table: 'scores', columns: [{ name: 'device_id', type: 'text' }], sourceColumns: [{ name: 'value', type: 'number' }] } }];
}
{
  const h = harness(); await h.start(); edit(h); assert.equal(h.valid.value, true);
  const saving = h.save(); assert.equal(h.calls[0].body.compositionVersion, 3);
  assert.equal(h.calls[0].path, '/external-read-bindings/Device/composition');
  assert.equal(h.calls[0].body.supplementary.version, 2);
  assert.equal(h.calls[0].body.supplementary.sources[0].fields.score.aggregate, 'sum');
  const draft = plain(h.sources.value); h.calls[0].reject(new ApiError()); await saving;
  assert.equal(h.conflict.value, true); assert.equal(h.open.value, true); assert.equal(h.valid.value, false);
  assert.deepEqual(plain(h.sources.value), draft, 'conflict must preserve the entire edited mapping');
  await h.save(); assert.equal(h.calls.length, 1, 'stale versions cannot be repeatedly saved');
  await h.reload(); assert.equal(h.readCount, 1); assert.deepEqual(plain(h.sources.value), draft, 'declining reload preserves input');
  h.model.compositionVersion = 4; h.accept(true); await h.reload();
  assert.equal(h.conflict.value, false); assert.equal(h.data.value.compositionVersion, 4); edit(h);
  const retry = h.save(); assert.equal(h.calls[1].body.compositionVersion, 4);
  h.calls[1].resolve({ compositionVersion: 5 }); await retry;
  assert.deepEqual(h.events, ['success', 'saved']); assert.equal(h.open.value, false); h.dispose();
}
{
  const h = harness(false); await h.start(); h.writes.value = ['score'];
  const saving = h.save(); assert.equal(h.calls[0].path, '/governed-bindings/Device');
  assert.equal(h.calls[0].body.bindingVersion, 'bv1'); assert.deepEqual(plain(h.calls[0].body.writeColumns), ['score']);
  h.calls[0].resolve({}); await saving; assert.equal(h.events.filter(e => e === 'saved').length, 1); h.dispose();
}
{
  const h = harness(); await h.start(); edit(h); const saving = h.save();
  h.context.ontologyId = '9'; await settle(); h.calls[0].resolve({}); await saving;
  assert.deepEqual(h.events, []); assert.equal(h.open.value, true); assert.equal(h.sources.value.length, 0);
  const next = h.save(); h.open.value = false; await settle(); await h.start();
  h.calls[1].reject(new ApiError()); await next;
  assert.equal(h.error.value, ''); assert.equal(h.conflict.value, false, 'a closed form cannot poison the reopened form'); h.dispose();
}
{
  const h = harness(false); await h.start(); h.readonly.value = true;
  await h.save(); await h.remove(); assert.equal(h.calls.length, 0);
  h.readonly.value = false; const removing = h.remove(); h.calls[0].resolve({}); await removing;
  assert.deepEqual(h.events, ['success', 'saved']); assert.equal(h.open.value, false); h.dispose();
}
{
  const h = harness(); await h.start(); const saving = h.save(); h.dispose();
  h.calls[0].resolve({}); await saving; assert.deepEqual(h.events, [], 'unmounted form cannot notify or close another form');
}
console.log('governed binding: optimistic conflict/reload, mapping preservation, parent notification, readonly and stale-response boundaries passed');
