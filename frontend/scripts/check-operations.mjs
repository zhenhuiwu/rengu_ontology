// In-memory component checks only. No HTTP, browser, database, or service imports.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, effectScope, nextTick, reactive, ref, watch } from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const operationsSource = readFileSync(new URL('../src/pages/admin/Operations.vue', import.meta.url), 'utf8');
assert.match(operationsSource, /@click="showQueueAttention"/);
assert.match(operationsSource, /@click="showTaskState\('todo'\)"/);
assert.match(operationsSource, /@click="showTaskState\('failed'\)"/);
assert.match(operationsSource, /\{\{ observedNumber\(queueSummary\.succeeded\) \}\}/);

function compile(filename) {
  const { descriptor, errors } = parse(readFileSync(filename, 'utf8'), { filename });
  assert.deepEqual(errors, []);
  const compiled = compileScript(descriptor, { id: filename });
  assert.deepEqual(compileTemplate({ filename, id: filename, source: descriptor.template.content,
    compilerOptions: { bindingMetadata: compiled.bindings } }).errors, []);
  const tree = ts.createSourceFile(filename, descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
  return ts.transpileModule(tree.statements.filter(statement => !ts.isImportDeclaration(statement))
    .map(statement => statement.getText(tree)).join('\n'),
  { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None } }).outputText;
}
const source = compile('src/pages/admin/Operations.vue');
compile('src/pages/admin/Settings.vue');
const settle = async () => { await nextTick(); await Promise.resolve(); await nextTick(); await Promise.resolve(); await nextTick(); };
const fixture = () => ({ observedAt: '2026-11-07T00:00:00Z', schemaReady: true, degraded: [], canRecover: true,
  scope: 'platform', processes: [], queues: [], currentWorkspace: { id: 8, name: '测试', workersPaused: false }, recovery: {} });
function harness({ query = {}, measured = true } = {}) {
  const scope = effectScope(), context = reactive({ ontologyId: '8' });
  const route = reactive({ query: { ontology: '8', tab: 'operations', ...query } });
  const readonly = ref(false), calls = [], timers = new Map(), dispose = [], events = [], listeners = new Map();
  const adaptiveSize = ref(10), adaptiveMode = ref('auto'), adaptiveReady = ref(measured);
  let adaptiveOptions;
  const measureAdaptive = height => {
    adaptiveSize.value = typeof adaptiveMode.value === 'number' ? adaptiveMode.value
      : Math.max(adaptiveOptions.min, Math.min(adaptiveOptions.max, Math.floor((height - adaptiveOptions.reserve) / adaptiveOptions.rowHeight)));
    adaptiveReady.value = true;
  };
  let timerId = 0;
  const request = (kind, query, signal) => new Promise((resolve, reject) => calls.push({ kind, query, signal, resolve, reject }));
  const sandbox = {
    ref, computed, watch, JSON, Date, Error, Number, Math, AbortController,
    useRoute: () => route, useRouter: () => ({ replace: async target => { route.query = target.query; } }),
    currentApiContext: () => context, isApiError: () => false, useReadonly: () => ({ readonly, reason: ref('') }),
    useConfirmStore: () => ({ ask: async () => true }), formatDateTime: value => value,
    useAdaptivePageSize: options => {
      adaptiveOptions = options; adaptiveSize.value = options.initialSize;
      watch(adaptiveMode, value => {
        if (typeof value === 'number') { adaptiveSize.value = value; adaptiveReady.value = true; }
      }, { flush: 'sync' });
      return { size: adaptiveSize, mode: adaptiveMode, ready: adaptiveReady };
    },
    getOperationsSummary: signal => request('summary', null, signal),
    getOperationsTasks: (query, signal) => request('tasks', query, signal),
    getOperationsHistory: (query, signal) => request('history', query, signal),
    recoverPeriodicTasks: signal => request('recover', null, signal),
    message: { success: value => events.push(value), error: value => events.push(value) },
    document: { hidden: false, addEventListener: (key, handler) => listeners.set(key, handler), removeEventListener: key => listeners.delete(key) },
    setTimeout: handler => { const id = ++timerId; timers.set(id, handler); return id; },
    clearTimeout: id => timers.delete(id), onScopeDispose: handler => dispose.push(handler),
  };
  vm.createContext(sandbox);
  scope.run(() => vm.runInContext(`${source}\nthis.exposed = { refresh, recover, summary, tasks, history, summaryError, listError, canRecover, refreshing, recovering, autoRefresh, showDetail, showQueueAttention, showTaskState, queueHealthFilter, detailObservedAt, p95Text, observedNumber, poolRows, workerText, queueSnapshot, snapshotQueues, changeMode, size, mode, ready };`, sandbox));
  return { ...sandbox.exposed, context, route, readonly, calls, timers, listeners, events, document: sandbox.document, adaptiveOptions, measureAdaptive,
    latest: kind => calls.filter(call => call.kind === kind).at(-1),
    dispose() { dispose.forEach(handler => handler()); scope.stop(); } };
}
const h = harness();
assert.equal(h.calls.length, 2, 'initial mount performs one summary and one task request');
await h.refresh();
assert.equal(h.calls.length, 2, 'refresh clicks cannot duplicate an in-flight request');
h.latest('summary').resolve(fixture());
h.latest('tasks').resolve({ items: [{ id: 1 }], total: 30, page: 1, size: 10 }); await settle();
assert.equal(h.tasks.value[0].id, 1);
assert.equal(h.timers.size, 1, 'one timer is scheduled after requests complete');

const failedRefresh = h.refresh();
h.latest('summary').reject(new Error('offline'));
h.latest('tasks').reject(new Error('offline')); await failedRefresh;
assert.equal(h.summary.value.observedAt, fixture().observedAt, 'last observation survives refresh failure');
assert.equal(h.tasks.value[0].id, 1, 'last task page survives refresh failure');
assert.equal(h.summaryError.value, 'offline');
assert.equal(h.canRecover.value, false, 'recovery requires a fresh successful summary');

h.route.query = { ...h.route.query, opsPage: '2', opsSize: '20', opsQueue: 'rules', opsState: 'todo' }; await settle();
assert.equal(h.latest('tasks').query.page, 2);
assert.equal(h.latest('tasks').query.size, 20);
assert.equal(h.latest('tasks').query.queue, 'rules');
assert.equal(h.latest('tasks').query.state, 'todo');
const staleSummary = h.latest('summary'), staleTasks = h.latest('tasks');
h.context.ontologyId = '9'; h.route.query = { ontology: '9', tab: 'operations' }; await settle();
assert.equal(staleSummary.signal.aborted, true);
assert.equal(h.summary.value, null, 'workspace changes clear the prior observation');
assert.equal(h.tasks.value.length, 0);
h.latest('summary').resolve({ ...fixture(), currentWorkspace: { id: 9, name: '新空间', workersPaused: false } });
h.latest('tasks').resolve({ items: [{ id: 2 }], total: 1, page: 1, size: 10 }); await settle();
staleSummary.resolve(fixture()); staleTasks.resolve({ items: [{ id: 99 }], total: 1, page: 2, size: 20 }); await settle();
assert.equal(h.summary.value.currentWorkspace.id, 9, 'stale workspace responses are ignored');
assert.equal(h.tasks.value[0].id, 2);

h.document.hidden = true; h.listeners.get('visibilitychange')();
assert.equal(h.timers.size, 0, 'hidden documents do not retain a polling timer');
const beforeHidden = h.calls.length; await h.refresh(true);
assert.equal(h.calls.length, beforeHidden, 'polling never fetches while hidden');
h.document.hidden = false; h.listeners.get('visibilitychange')();
h.latest('summary').resolve(fixture()); h.latest('tasks').resolve({ items: [], total: 0, page: 1, size: 10 }); await settle();
h.route.query = { ...h.route.query, opsTab: 'history', opsProcess: 'process-1', opsPage: '3' }; await settle();
assert.equal(h.latest('history').query.page, 3);
assert.equal(h.latest('history').query.processId, 'process-1');
h.latest('summary').resolve(fixture()); h.latest('history').resolve({ items: [], total: 0, page: 3, size: 10 }); await settle();

h.readonly.value = true; await h.recover();
assert.equal(h.calls.some(call => call.kind === 'recover'), false, 'readonly blocks recovery');
h.readonly.value = false;
const recovery = h.recover(); await settle();
assert.equal(h.latest('recover').kind, 'recover');
const recoveryCall = h.latest('recover');
h.context.ontologyId = '10'; await settle();
assert.equal(recoveryCall.signal.aborted, true, 'workspace changes abort pending recovery');
recoveryCall.resolve({ retired: 4 }); await recovery;
assert.equal(h.events.length, 0, 'old workspace mutations never produce a new workspace success message');

h.showDetail({ id: 'process-1', kind: 'worker', metrics: {}, pools: {} });
assert.equal(h.detailObservedAt.value, '', 'unobserved process details never invent a timestamp');
assert.equal(h.poolRows.value.length, 0, 'missing pool observations remain empty');
assert.equal(h.p95Text({ p95UpperMs: null }), '>60,000', 'overflow buckets never appear as precise percentiles');
assert.equal(h.observedNumber(undefined), '未观测', 'absent measurements never become zero');
h.showDetail({ id: 'process-1', kind: 'worker', metrics: {}, pools: { main: { initialized: false, checkedOut: null, capacity: 10 } } });
assert.equal(h.poolRows.value[0].initialized, false, 'an uninitialized pool keeps its state');
assert.equal(h.poolRows.value[0].checkedOut, null);
assert.equal(h.workerText({ workersObserved: false, liveWorkers: null }), '心跳未观测');
assert.equal(h.workerText({ workersObserved: true, liveWorkers: 0 }), '登记在线 0', 'registered zero workers differs from missing telemetry');
assert.equal(h.observedNumber(NaN), '未观测');
h.showDetail({ id: 1, processId: 'api-1', kind: 'api', observedAt: '2026-11-07 16:00:00',
  metrics: { queueSnapshot: { observedAt: '2026-11-07 16:00:00', available: false, queues: null, countWindowHours: 24 } }, pools: {} });
assert.equal(h.queueSnapshot.value.available, false, 'failed snapshots preserve the unobserved state');
assert.equal(h.snapshotQueues.value.length, 0);
h.showDetail({ id: 2, processId: 'api-1', kind: 'api', observedAt: '2026-11-07 16:01:00',
  metrics: { queueSnapshot: { observedAt: '2026-11-07 16:01:00', available: true, queues: [{ queue: 'rules', pending: 7 }], countWindowHours: 24 } }, pools: {} });
assert.equal(h.snapshotQueues.value[0].pending, 7, 'history displays its saved queue snapshot');
const inflight = h.latest('summary'); h.dispose();
assert.equal(inflight.signal.aborted, true);
assert.equal(h.timers.size, 0);
assert.equal(h.listeners.size, 0);
const readonlyLinks = harness();
readonlyLinks.latest('summary').resolve(fixture());
readonlyLinks.latest('tasks').resolve({ items: [], total: 0, page: 1, size: 10 }); await settle();
assert.equal(readonlyLinks.readonly.value, false);
assert.equal(readonlyLinks.canRecover.value, true);
for (const query of [{ ver: 'v2026.11.13' }, { ver: 'unknown-version' }, { previewAs: 'user-2' }, { ver: ['v2026.11.13', 'unknown-version'] }]) {
  readonlyLinks.route.query = { ontology: '8', tab: 'operations', ...query }; await settle();
  readonlyLinks.latest('summary').resolve(fixture());
  readonlyLinks.latest('tasks').resolve({ items: [], total: 0, page: 1, size: 10 }); await settle();
  assert.equal(readonlyLinks.canRecover.value, false, 'raw version and preview parameters block writes even when store readonly is false');
  await readonlyLinks.recover();
  assert.equal(readonlyLinks.calls.some(call => call.kind === 'recover'), false);
}
readonlyLinks.route.query = { ontology: '8', tab: 'operations' }; await settle();
readonlyLinks.latest('summary').resolve(fixture());
readonlyLinks.latest('tasks').resolve({ items: [], total: 0, page: 1, size: 10 }); await settle();
const pendingRecovery = readonlyLinks.recover(); await settle();
const pendingRecoveryCall = readonlyLinks.latest('recover');
readonlyLinks.route.query = { ontology: '8', tab: 'operations', ver: 'v2026.11.13' }; await settle();
assert.equal(pendingRecoveryCall.signal.aborted, true, 'raw URL version changes abort in-flight recovery');
assert.equal(readonlyLinks.summary.value, null, 'raw readonly context changes clear stale observations');
pendingRecoveryCall.resolve({ retired: 2 }); await pendingRecovery;
assert.equal(readonlyLinks.events.length, 0, 'a recovery from the prior raw URL context cannot report success');
readonlyLinks.dispose();
const automatic = harness({ query: { opsPage: '2' }, measured: false });
assert.equal(automatic.calls.length, 0, 'automatic pagination waits for its allocated viewport');
assert.equal(automatic.adaptiveOptions.rowSelector, '.ant-table-tbody > tr.ant-table-row', 'row height is measured from the table row, not from the returned item count');
automatic.measureAdaptive(640); await settle();
assert.equal(automatic.calls.length, 2, 'first measurement starts exactly one summary and one page request');
assert.equal(automatic.latest('tasks').query.size, 9);
assert.equal(automatic.latest('tasks').query.page, 2, 'initial automatic measurement preserves a saved page');
assert.equal(automatic.route.query.opsSize, undefined, 'automatic measurements never become explicit URL size selections');
automatic.latest('summary').resolve(fixture());
automatic.latest('tasks').resolve({ items: [], total: 200, page: 2, size: 9 }); await settle();
automatic.measureAdaptive(704); await settle();
assert.equal(automatic.latest('tasks').query.size, 10, 'resizing fetches the actual measured server page size');
const resizedCalls = automatic.calls.length;
automatic.measureAdaptive(704); await settle();
assert.equal(automatic.calls.length, resizedCalls, 'unchanged measurements never repeat requests');
automatic.dispose();
const explicit = harness({ query: { opsSize: '20', opsPage: '3' }, measured: false });
assert.equal(explicit.calls.length, 2, 'explicit URL sizes do not wait for automatic measurement');
assert.equal(explicit.latest('tasks').query.size, 20);
assert.equal(explicit.latest('tasks').query.page, 3);
explicit.measureAdaptive(1200); await settle();
assert.equal(explicit.latest('tasks').query.size, 20, 'resizes preserve an explicit user page size');
const beforeSelection = explicit.calls.length;
await explicit.changeMode(50); await settle();
assert.equal(explicit.calls.length, beforeSelection + 2, 'one manual size change resets the page and sends one summary/page pair');
assert.equal(explicit.latest('tasks').query.size, 50);
assert.equal(explicit.latest('tasks').query.page, 1);
assert.equal(explicit.route.query.opsSize, '50');
await explicit.changeMode('auto'); await settle();
explicit.measureAdaptive(640); await settle();
assert.equal(explicit.mode.value, 'auto');
assert.equal(explicit.route.query.opsSize, undefined);
assert.equal(explicit.latest('tasks').query.size, 9, 'returning to automatic mode resumes container-based sizing');
explicit.dispose();
const drilldown = harness({ query: { opsTab: 'history', opsQueue: 'previous', opsPage: '3' } });
drilldown.showTaskState('failed'); await settle();
assert.equal(drilldown.route.query.opsTab, undefined);
assert.equal(drilldown.route.query.opsState, 'failed');
assert.equal(drilldown.route.query.opsQueue, undefined);
assert.equal(drilldown.route.query.opsPage, undefined);
drilldown.showQueueAttention(); await settle();
assert.equal(drilldown.route.query.opsTab, 'queues');
assert.equal(drilldown.queueHealthFilter.value, 'attention');
drilldown.dispose();
console.log('operations in-memory checks passed');
