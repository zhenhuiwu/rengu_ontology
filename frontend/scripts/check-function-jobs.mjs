// Controlled component checks. No HTTP, database, workers or browser.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

for (const path of ['functions/RealFunctions', 'functions/FunctionJobs', 'functions/FunctionInvocations', 'ontology/parts/AutomationDrawer', 'ontology/Lineage']) {
  const filename = `${path}.vue`, source = readFileSync(new URL(`../src/pages/${filename}`, import.meta.url), 'utf8');
  const { descriptor, errors } = parse(source, { filename });
  assert.deepEqual(errors, []);
  const script = compileScript(descriptor, { id: filename });
  const template = compileTemplate({ source: descriptor.template.content, filename, id: filename, compilerOptions: { bindingMetadata: script.bindings } });
  assert.deepEqual(template.errors, [], filename);
}

const tick = () => new Promise(setImmediate);
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; };
const context = vue.reactive({ ontologyId: 'a', demoAs: 'user', ver: null, previewAs: null });
const props = vue.reactive({ functionId: 'fn', jobId: 'first' });
const details = [], lists = [], operations = [], timers = new Set(), cleanup = [];
const job = (id, status = 'running') => ({ id, functionId: 'fn', version: 'v1', status, allowedOperations: ['query', 'cancel'], resourceLabels: [], progress: null });
const source = readFileSync(new URL('../src/pages/functions/FunctionJobs.vue', import.meta.url), 'utf8');
const { descriptor } = parse(source);
const compiled = ts.transpileModule(`${descriptor.scriptSetup.content}\nexport { job, rows, total, page, loadList, loadDetail, operate, busy };`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const state = {}, scope = vue.effectScope();
scope.run(() => runInNewContext(compiled, {
  exports: state, defineProps: () => props, defineEmits: () => () => {},
  setTimeout: callback => { timers.add(callback); return callback; }, clearTimeout: callback => timers.delete(callback),
  require(name) {
    if (name === 'vue') return { ...vue, onBeforeUnmount: callback => cleanup.push(callback) };
    if (name.endsWith('.vue')) return {};
    if (name === '@/api/http') return { currentApiContext: () => context };
    if (name === '@/composables/useReadonly') return { useReadonly: () => ({ readonly: vue.ref(false), reason: vue.ref('') }) };
    if (name === '@/composables/useAdaptivePageSize') return { useAdaptivePageSize: () => ({ size: vue.ref(10) }) };
    if (name === '@/tableColumns') return { fitColumns: value => value };
    if (name === '@/utils/definitionCode') return { createDefinitionCode: (prefix, separator = '_') => `${prefix}${separator}${'0'.repeat(16)}`, isGeneratedCode: () => false, functionCodeName: () => undefined };
    if (name === '@/stores/auth') return { useAuthStore: () => ({ user: { functionPermissions: { functions: 'manage' } } }) };
    if (name === '@/stores/app') return { useAppStore: () => ({ workspace: { role: 'owner' } }) };
    if (name === '@/api/functions') return {
      listFunctionJobs: (...args) => { const request = { args, ...deferred() }; lists.push(request); return request.promise; },
      getFunctionJob: (...args) => { const request = { args, ...deferred() }; details.push(request); return request.promise; },
      controlFunctionJob: (...args) => { const request = { args, ...deferred() }; operations.push(request); return request.promise; },
      reviewFunctionJobNotAccepted: (...args) => { const request = { args, ...deferred() }; operations.push(request); return request.promise; },
    };
    throw new Error(`Missing dependency ${name}`);
  },
}));

props.jobId = 'second';
details[0].resolve(job('first'));
details[1].resolve(job('second'));
await tick();
assert.equal(state.job.value.id, 'second', 'late detail cannot replace the selected job');
lists.at(-1).resolve({ items: [job('second')], total: 21, page: 1 });
await tick();
state.page.value = 2;
await tick();
assert.equal(lists.at(-1).args[1].page, 2, 'pagination reaches the server');
assert.equal(state.total.value, 21, 'known total survives same-scope pagination');
lists.at(-1).resolve({ items: [], total: 21, page: 2 });
await tick();

const operation = state.operate('cancel');
await state.operate('cancel');
assert.equal(operations.length, 1, 'duplicate controls are blocked');
context.ontologyId = 'b'; context.ontologyId = 'a';
operations[0].resolve(job('second', 'cancel_requested'));
await operation;
assert.equal(state.job.value, undefined, 'round-trip ontology switches invalidate pending controls');
assert.equal(state.busy.value, false);
details.at(-1).resolve(job('second', 'unknown'));
lists.at(-1).resolve({ items: [], total: 0, page: 1 });
await tick();
assert.equal(state.job.value.status, 'unknown');
assert.equal(timers.size, 0, 'unknown jobs do not schedule automatic refresh');
assert.equal(operations.length, 1, 'GET polling never invokes a remote control');

for (const dispose of cleanup) dispose();
scope.stop();

const realSource = readFileSync(new URL('../src/pages/functions/RealFunctions.vue', import.meta.url), 'utf8');
const realScript = parse(realSource).descriptor.scriptSetup.content;
const route = vue.reactive({ query: { fn: 'fn' } }), storage = new Map();
const pending = { requestKey: 'original-key', functionId: 'fn', version: 'v1', context: JSON.stringify(context), submittedAt: '2026-11-07 12:00:00' };
const storageKey = `ui-vue:function-job:${JSON.stringify(['user', 'a', 'fn'])}`;
storage.set(storageKey, JSON.stringify(pending));
const lookups = [], submits = [], real = {}, realScope = vue.effectScope();
const originalJob = job('recovered', 'unknown');
let lookupResult = { job: originalJob };
realScope.run(() => runInNewContext(ts.transpileModule(`${realScript}\nexport { pendingJobIntent, lookupSubmission, runTest, running };`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText, {
  exports: real, window: {}, sessionStorage: { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key) },
  require(name) {
    if (name === 'vue') return { ...vue, onMounted() {}, onBeforeUnmount() {} };
    if (name.endsWith('.vue')) return {};
    if (name === 'vue-router') return { useRoute: () => route, useRouter: () => ({ replace: async ({ query }) => Object.assign(route.query, query) }) };
    if (name === 'ant-design-vue') return { message: { info() {}, error() {}, warning() {}, success() {} } };
    if (name === '@ant-design/icons-vue') return {};
    if (name === '@/api/http') return { currentApiContext: () => context, isApiError: () => false };
    if (name === '@/api/assistant') return { consumeAssistantPrefill: () => null, isAssistantPrefillCurrent: () => false };
    if (name === '@/api/static') return { invalidateStaticAfterWrite() {} };
    if (name === '@/stores/confirm') return { useConfirmStore: () => ({}) };
    if (name === '@/composables/useReadonly') return { useReadonly: () => ({ readonly: vue.ref(false), reason: vue.ref('') }) };
    if (name === '@/composables/useUnsavedGuard') return { useUnsavedGuard: () => action => action(), confirmDiscard: async () => true };
    if (name === '@/composables/useDefinitionDelete') return { useDefinitionDelete: () => ({}) };
    if (name === '@/composables/useAssistantDraft') return { useAssistantCurrentDefinition() {} };
    if (name === '@/utils/definitionCode') return { createDefinitionCode: (prefix, separator = '_') => `${prefix}${separator}${'0'.repeat(16)}`, isGeneratedCode: () => false, functionCodeName: () => undefined };
    if (name === '@/tableColumns') return { fitColumns: columns => columns };
    if (name === '@/composables/useAdaptivePageSize') return { useAdaptivePageSize: () => ({ size: vue.ref(10) }) };
    if (name === '@/api/functions') return {
      listFunctions: async () => ({ items: [], total: 0, page: 1 }),
      getFunction: async () => ({ id: 'fn', runtimeMode: 'remote_job', version: 'v1', sampleIn: {}, remote: {}, usedBy: [], inputs: [], output: {} }),
      functionVersions: async () => ({ items: [], total: 0, page: 1 }), functionTargets: async () => ({ items: [] }),
      lookupFunctionJob: async (...args) => { lookups.push(args); return lookupResult; },
      submitFunctionJob: async (...args) => { submits.push(args); return originalJob; },
    };
    throw new Error(`Missing dependency ${name}`);
  },
}));
await tick();
assert.equal(real.pendingJobIntent.value.requestKey, 'original-key', 'refresh restores only the original submission identity');
await real.runTest();
assert.equal(submits.length, 0, 'an unresolved submission cannot be submitted again');
lookupResult = { job: null };
await real.lookupSubmission();
assert.ok(real.pendingJobIntent.value, 'no record is not proof that a new task is safe');
lookupResult = { job: originalJob };
await real.lookupSubmission();
assert.equal(lookups.at(-1)[1], 'original-key');
assert.equal(route.query.job, 'recovered');
assert.equal(route.query.tab, 'jobs');
assert.equal(storage.has(storageKey), false);
assert.equal(submits.length, 0, 'recovery only looks up platform state');
realScope.stop();
console.log('function job SFC, pagination, async boundary and original submission recovery checks passed');
