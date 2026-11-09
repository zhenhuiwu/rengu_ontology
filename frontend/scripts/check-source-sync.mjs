// Execute real Vue setup functions; all responses are in memory, no backend tests.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, effectScope, nextTick, reactive, ref, watch } from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

function compile(filename) {
  const { descriptor, errors } = parse(readFileSync(filename, 'utf8'), { filename });
  assert.deepEqual(errors, []);
  const compiled = compileScript(descriptor, { id: filename });
  assert.deepEqual(compileTemplate({ filename, id: filename, source: descriptor.template.content,
    compilerOptions: { bindingMetadata: compiled.bindings } }).errors, []);
  const tree = ts.createSourceFile(filename, descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
  return ts.transpileModule(tree.statements.filter(s => !ts.isImportDeclaration(s)).map(s => s.getText(tree)).join('\n'),
    { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None } }).outputText;
}
const panelSource = compile('src/pages/data/SourceSyncPanel.vue');
const drawerSource = compile('src/pages/data/SourceSyncHealthDrawer.vue');
const settle = async () => { await nextTick(); await Promise.resolve(); await nextTick(); };
function harness(source, exports, { query = {}, measured = true } = {}) {
  const scope = effectScope(), context = reactive({ ontologyId: '8', ver: '' });
  const route = reactive({ query: { ontology: '8', ...query } });
  const props = reactive({ datasourceId: 'DS-1', objectId: 'Device' }), open = ref(false), readonly = ref(false);
  const app = reactive({ workspace: { workersPaused: false } });
  const size = ref(5), mode = ref('auto'), ready = ref(measured), calls = [], timers = [], dispose = [], events = [], navigations = [];
  const request = (kind, args) => new Promise((resolve, reject) => calls.push({ kind, args, resolve, reject }));
  const sandbox = {
    computed, ref, watch, JSON, Error, Date, document: { hidden: false },
    defineProps: () => props, defineModel: () => open, defineExpose: () => undefined,
    defineEmits: () => (...args) => events.push(args), currentApiContext: () => context,
    useReadonly: () => ({ readonly }), useRoute: () => route, useAppStore: () => app,
    useRouter: () => ({ push: async target => events.push(['route', target]), replace: async target => { navigations.push(target); route.query = target.query; } }),
    useConfirmStore: () => ({ ask: async () => false }), useAdaptivePageSize: () => {
      watch(mode, value => { if (typeof value === 'number') { size.value = value; ready.value = true; } }, { flush: 'sync' });
      return { size, mode, ready };
    },
    setInterval: fn => (timers.push(fn), timers.length), clearInterval: () => undefined,
    setTimeout: fn => (timers.push(fn), timers.length), clearTimeout: () => undefined,
    onScopeDispose: fn => dispose.push(fn),
    message: { success: text => events.push(['success', text]), error: text => events.push(['error', text]) },
    listSourceSync: (...args) => request('list', args), getSourceSyncHealth: (...args) => request('health', args),
    probeSourceRead: (...args) => request('probe', args), getObjectMirror: (...args) => request('mirror', args),
    startObjectMirror: (...args) => request('start', args), cancelObjectMirror: (...args) => request('cancel', args),
  };
  vm.createContext(sandbox);
  scope.run(() => vm.runInContext(`${source}\nthis.exposed = { ${exports} };`, sandbox));
  return { ...sandbox.exposed, props, open, readonly, app, context, size, mode, ready, route, calls, timers, events, navigations,
    latest: kind => calls.filter(c => c.kind === kind).at(-1),
    dispose() { dispose.forEach(fn => fn()); scope.stop(); } };
}
const row = (id = 'Device') => ({ objectId: id, name: id, readState: 'ready', binding: { version: 4 },
  cdc: { enabled: true }, mirror: { status: 'succeeded', complete: true }, actions: ['configure_cdc'] });
const response = (items, page = 1) => ({ items, page, total: 6, size: 5 });
{
  const h = harness(panelSource, 'load, page, rows, changeMode', { query: { syncPage: '2' }, measured: false });
  assert.equal(h.calls.length, 0, 'an unmeasured automatic viewport must not fetch a placeholder page');
  h.size.value = 9; h.ready.value = true; await settle();
  assert.equal(h.calls.length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(h.calls[0].args[1])), { page: 2, size: 9 });
  assert.equal(h.navigations.length, 0, 'initial measurement must preserve the saved URL page');
  h.calls[0].resolve({ ...response([row('Page2')], 2), total: 80, size: 9 }); await settle();
  const before = h.calls.length;
  await h.changeMode(20); await settle();
  assert.equal(h.calls.length, before + 1, 'manual size and page reset make one server request');
  assert.equal(h.latest('list').args[1].page, 1); assert.equal(h.latest('list').args[1].size, 20);
  assert.equal(h.route.query.syncSize, '20'); assert.equal(h.navigations.length, 1);
  h.route.query = { ontology: '8', syncSize: '10', syncPage: '2' }; await settle();
  assert.equal(h.mode.value, 10); assert.equal(h.latest('list').args[1].page, 2);
  assert.equal(h.latest('list').args[1].size, 10, 'browser history restores the requested server page size');
  h.dispose();
}
{
  const h = harness(panelSource, 'load', { query: { syncSize: '10', syncPage: '2' }, measured: false });
  assert.equal(h.calls.length, 1, 'explicit sizes do not wait for viewport measurement');
  assert.equal(h.calls[0].args[1].page, 2); assert.equal(h.calls[0].args[1].size, 10); h.dispose();
}
{
  const h = harness(panelSource, 'load, refresh, page, rows, act, busyId');
  await h.load(); await h.load();
  assert.equal(h.calls.length, 1, 'repeated refresh clicks do not duplicate a pending page request');
  const oldPage = h.latest('list'); h.page.value = 2; await settle();
  assert.equal(h.calls.length, 2, 'a changed page still loads while the previous page is pending');
  h.latest('list').resolve(response([row('Page2')], 2)); await settle();
  oldPage.resolve(response([row('Page1')])); await settle();
  assert.equal(h.rows.value[0].objectId, 'Page2');
  const stale = h.load(), staleCall = h.latest('list'); const fresh = h.refresh();
  assert.notEqual(h.latest('list'), staleCall, 'binding/CDC save notifications must fetch data newer than an in-flight pre-save read');
  h.latest('list').resolve(response([row('AfterSave')], 2)); await fresh;
  staleCall.resolve(response([row('BeforeSave')], 2)); await stale;
  assert.equal(h.rows.value[0].objectId, 'AfterSave');
  for (const action of ['resume_mirror', 'cancel_mirror']) {
    const pending = h.act(action, row()); h.readonly.value = true;
    h.latest('mirror').resolve({ resumable: true }); await pending;
    assert.equal(h.calls.some(c => ['start', 'cancel'].includes(c.kind)), false, 'readonly acquired during mirror lookup blocks the subsequent write');
    assert.equal(h.busyId.value, ''); h.readonly.value = false;
  }
  h.dispose();
}
{
  const h = harness(panelSource, 'load, page, rows, act, error, observationText');
  assert.equal(h.observationText({ cdc: { installed: true, captureMode: 'trigger', positionObservation: { state: 'caught_up' } } }), '观测时无待处理变更');
  assert.equal(h.observationText({ cdc: { installed: true, captureMode: 'binlog', positionObservation: { state: 'behind' } } }), '尚有日志待追赶');
  assert.equal(h.calls.length, 1); assert.deepEqual(JSON.parse(JSON.stringify(h.calls[0].args)), ['DS-1', { page: 1, size: 5 }]);
  h.calls[0].resolve(response([row()])); await settle();
  h.page.value = 2; await settle(); assert.equal(h.latest('list').args[1].page, 2);
  h.latest('list').resolve(response([row('SecondPage')], 2)); await settle();
  assert.equal(h.rows.value[0].objectId, 'SecondPage', 'page content comes from the backend');
  const first = h.load(true), requestCount = h.calls.length; await h.load(true);
  assert.equal(h.calls.length, requestCount, 'slow periodic reads do not overlap');
  const fresh = h.load(); h.latest('list').resolve(response([row('Fresh')], 2)); await fresh;
  h.calls[requestCount - 1].resolve(response([row('Old')], 2)); await first;
  assert.equal(h.rows.value[0].objectId, 'Fresh');
  const previous = h.load(), previousCall = h.latest('list'); h.context.ontologyId = '9'; await settle();
  h.latest('list').resolve(response([row('Workspace9')])); await settle();
  previousCall.resolve(response([row('Workspace8')])); await previous;
  assert.equal(h.rows.value[0].objectId, 'Workspace9');
  h.readonly.value = true; await h.act('configure_cdc', row()); assert.equal(h.events.length, 0);
  h.readonly.value = false; h.app.workspace.workersPaused = true;
  const beforePaused = h.calls.length; await h.act('resume_mirror', row()); await h.act('restart_mirror', row());
  assert.equal(h.calls.length, beforePaused, 'paused workspace cannot enqueue phantom mirror work');
  assert.match(h.events.pop()[1], /本体后台任务已暂停/); h.events.length = 0; h.app.workspace.workersPaused = false;
  h.readonly.value = false; await h.act('restart_mirror', row()); assert.equal(h.calls.some(c => c.kind === 'start'), false, 'cancelled recovery does not execute');
  const changed = h.act('resume_mirror', row()); h.latest('mirror').resolve({ resumable: false }); await changed;
  assert.equal(h.calls.some(c => c.kind === 'start'), false, 'a stale resume cannot silently restart a baseline');
  assert.match(h.events.pop()[1], /状态已变化/);
  const resume = h.act('resume_mirror', row()); h.latest('mirror').resolve({ resumable: true }); await settle();
  assert.equal(h.latest('start').args[1].restart, false); h.latest('start').reject(new Error('源端不可用')); await resume;
  assert.equal(h.events.pop()[1], '源端不可用');
  await h.act('configure_cdc', row()); assert.deepEqual(h.events[0], ['configureCdc', 'Device', 'Device']);
  const stopped = h.load(); const pending = h.latest('list'); h.dispose(); pending.resolve(response([row('Disposed')])); await stopped;
  assert.notEqual(h.rows.value[0]?.objectId, 'Disposed');
}
{
  const h = harness(drawerSource, 'health, load, readCheck, probe, probeError, act');
  await h.load(); assert.equal(h.calls.length, 0, 'a closed drawer cannot start a diagnostic request');
  h.open.value = true; await settle(); h.latest('health').resolve(row()); await settle();
  const check = h.readCheck(); assert.deepEqual(h.latest('probe').args, ['Device', 4]);
  h.latest('probe').resolve({ ok: true, hasVisibleRows: false, message: '读取成功，当前权限下没有记录' }); await check;
  assert.equal(h.probe.value.hasVisibleRows, false, 'empty is an actual checked result, not a fabricated fallback');
  const old = h.readCheck(); h.props.objectId = 'Other'; await settle();
  h.latest('health').resolve(row('Other')); await settle(); h.latest('probe').resolve({ ok: true, message: 'Old' }); await old;
  assert.equal(h.probe.value, undefined, 'old object probes cannot fill the next drawer');
  h.health.value.readState = 'blocked'; const count = h.calls.length; await h.readCheck(); assert.equal(h.calls.length, count);
  h.health.value.readState = 'ready'; const failed = h.readCheck(); h.latest('probe').reject(new Error('治理策略拒绝')); await failed;
  assert.equal(h.probeError.value, '治理策略拒绝');
  h.readonly.value = true; h.act('configure_binding'); assert.equal(h.events.length, 0);
  h.readonly.value = false; h.props.workersPaused = true; h.act('restart_mirror');
  assert.equal(h.events.length, 0, 'diagnostic drawer respects the same mirror pause gate');
  h.dispose();
}
{
  const h = harness(drawerSource, 'health, load, readCheck, probe, probeError, error, act');
  h.open.value = true; await settle(); await h.load(); await h.load();
  assert.equal(h.calls.length, 1, 'repeated drawer refreshes do not duplicate a pending diagnostic request');
  const first = h.latest('health'); h.props.objectId = 'Other'; await settle();
  assert.equal(h.calls.length, 2, 'switching objects starts a fresh diagnostic request');
  h.latest('health').resolve(row('Other')); await settle();
  first.resolve(row()); await settle(); assert.equal(h.health.value.objectId, 'Other');
  const probe = h.readCheck(); h.dispose(); h.latest('probe').resolve({ ok: true, message: 'Disposed' }); await probe;
  assert.equal(h.probe.value, undefined, 'an unmounted drawer discards a late read receipt');
  h.act('history'); assert.equal(h.events.length, 0, 'unmounted drawers cannot dispatch actions');
}
{
  const h = harness(drawerSource, 'health, error');
  h.open.value = true; await settle(); const pending = h.latest('health'); h.dispose();
  pending.reject(new Error('Disposed')); await settle();
  assert.equal(h.error.value, '', 'an unmounted drawer discards a late diagnostic failure');
}
console.log('source sync: server pagination, request deduplication, polling, stale context, readonly transitions, unmount isolation, cancelled recovery, real probe and error boundaries passed');
