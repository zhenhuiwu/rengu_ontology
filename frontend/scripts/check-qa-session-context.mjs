// Run: node scripts/check-qa-session-context.mjs. Actual module, controlled promises; no model/HTTP calls.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc';
const context = vue.reactive({ ontologyId: '8', demoAs: 'admin', ver: '', previewAs: '' });
const errors = [], reads = [], asks = [], creates = [];
let fallbackAsks = 0;
function deferred() { let resolve, reject; const promise = new Promise((r, j) => { resolve = r; reject = j; }); return { promise, resolve, reject }; }
const options = signal => ({ headers: { 'X-Demo-As': context.demoAs }, query: { ver: context.ver, previewAs: context.previewAs }, readonlyParams: false, signal });
const deps = {
  vue, 'ant-design-vue': { message: { error: m => errors.push(m) } }, '@/mock': { QA_SESSION_LIST: [], QA_TODAY: '2026-10-25' },
  '@/api/http': { currentApiContext: () => context, isApiError: () => false }, './qaFallback': { qaLive: vue.ref(true), qaFallBackIfDown: () => false },
  '@/api/qa': { qaReal: () => true, qaRequestOptions: options,
    getSession: (id, opts) => { const d = deferred(); reads.push({ id, opts, ...d }); return d.promise; },
    QaStreamUnsupported: class QaStreamUnsupported extends Error {},
    askTurnStream: (id, q, onEvent, signal, expectedHead) => { const d = deferred(); asks.push({ id, q, onEvent, signal, expectedHead, ...d }); return d.promise; },
    askTurn: (id, q, opts, expectedHead) => { fallbackAsks++; const d = deferred(); asks.push({ id, q, opts, expectedHead, ...d }); return d.promise; },
    createSession: (body, opts) => { const d = deferred(); creates.push({ body, opts, ...d }); return d.promise; },
  },
};
const source = readFileSync(new URL('../src/pages/qa/useQaSession.ts', import.meta.url), 'utf8');
const js = ts.transpileModule(`${source}\nexport { draftVersion };`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const exports = {}, scope = vue.effectScope();
scope.run(() => runInNewContext(js, { exports, AbortController, defineExpose: () => {}, defineEmits: () => () => {}, require: k => { assert.ok(k in deps, k); return deps[k]; } }));
const session = exports.useQaSession();
const detail = id => ({ id, title: '新会话', scope: '', caliber: '', turns: [] });
async function tick() { await Promise.resolve(); await vue.nextTick(); await Promise.resolve(); }
session.activeId.value = 'A'; await tick(); const old = reads.at(-1); assert.equal(old.id, 'A');
session.draft.value = 'question while loading';
assert.equal(session.send(), false, 'loading a selected session must block every shared send entrance');
assert.equal(asks.length, 0); assert.equal(session.draft.value, 'question while loading');
assert.equal(await session.newSessionReal('old scope', ''), '', 'new-session creation waits for the selected detail');
assert.equal(creates.length, 0);
session.activeId.value = 'B'; await tick(); assert.equal(old.opts.signal.aborted, true);
reads.at(-1).resolve(detail('B')); await tick(); old.resolve(detail('A')); await tick(); assert.equal(session.detail.value.id, 'B');
const beforeReselect = reads.length;
session.activeId.value = 'A'; session.activeId.value = 'B';
assert.equal(session.detail.value, null, 'a rapid return must not revive the previous detail snapshot');
await tick(); assert.equal(reads.length, beforeReselect + 1); assert.equal(reads.at(-1).id, 'B');
reads.at(-1).resolve({ ...detail('B'), turns: [{ id: 'SERVER-COMPLETED-TURN' }] }); await tick();
assert.equal(session.detail.value.turns[0].id, 'SERVER-COMPLETED-TURN');
context.demoAs = 'viewer'; assert.equal(session.detail.value, null, 'old identity detail hides synchronously'); assert.equal(session.activeId.value, '');
session.activeId.value = 'C'; await tick(); assert.equal(reads.at(-1).opts.headers['X-Demo-As'], 'viewer');
reads.at(-1).resolve(detail('C')); await tick(); assert.equal(session.detail.value.id, 'C');
session.send('controlled question'); const lateAsk = asks.at(-1); assert.equal(session.sending.value, true);
assert.equal(lateAsk.expectedHead, null, 'empty session explicitly sends a null head');
lateAsk.onEvent({ event: 'status', data: { text: 'current phase' } }); assert.equal(session.streamStatus.value, 'current phase');
session.activeId.value = 'D'; await tick(); reads.at(-1).resolve(detail('D')); await tick();
lateAsk.onEvent({ event: 'status', data: { text: 'PRIVATE OLD PHASE' } }); assert.notEqual(session.streamStatus.value, 'PRIVATE OLD PHASE', 'late stream events cannot replace another session status');
lateAsk.reject(Error('old question failure')); await tick(); assert.equal(session.draft.value, ''); assert.equal(session.sending.value, false); assert.equal(errors.length, 0);
session.send('controlled second question'); const lateSuccess = asks.at(-1); context.ver = 'old'; context.previewAs = 'U2';
lateSuccess.resolve({ turn: { id: 'OLD-TURN' } }); await tick(); assert.equal(session.detail.value, null); assert.equal(session.sending.value, false);
session.activeId.value = 'E'; await tick(); reads.at(-1).resolve(detail('E')); await tick();
const firstCreate = session.newSessionReal('actual', 'actual'); assert.equal(await session.newSessionReal('actual', 'actual'), '', 'busy prevents duplicate creation');
session.activeId.value = 'F'; await tick(); reads.at(-1).resolve(detail('F')); await tick();
creates.at(-1).resolve(detail('CREATED-OLD')); assert.equal(await firstCreate, ''); assert.equal(session.activeId.value, 'F'); assert.equal(session.detail.value.id, 'F');
// Returning to the same ID cannot revive a create started under an older selection.
const abaCreate = session.newSessionReal('actual', 'actual');
session.activeId.value = 'G'; session.activeId.value = 'F'; await tick(); reads.at(-1).resolve(detail('F')); await tick();
session.draft.value = 'input after selecting F again';
creates.at(-1).resolve(detail('CREATED-ABA')); assert.equal(await abaCreate, '');
assert.equal(session.activeId.value, 'F'); assert.equal(session.draft.value, 'input after selecting F again');
// Reproduce new-session -> immediate input/send using a second component's shared entry point.
session.send('old in-flight question'); const previousAsk = asks.at(-1);
const nextCreate = session.newSessionReal('new scope', 'new caliber'); const askCount = asks.length;
const otherComponent = exports.useQaSession();
session.draft.value = 'typed during creation';
assert.equal(otherComponent.send(), false); assert.equal(otherComponent.send('favorite question'), false);
assert.equal(otherComponent.send('换成折线图'), false, 'local chart shortcuts obey the same pending fence');
assert.equal(asks.length, askCount); assert.equal(session.sending.value, false);
previousAsk.reject(Error('late failure from previous session')); await tick();
assert.equal(session.draft.value, 'typed during creation'); assert.equal(errors.length, 0);
creates.at(-1).resolve(detail('CREATED-CURRENT')); assert.equal(await nextCreate, 'CREATED-CURRENT'); await tick();
assert.equal(session.creating.value, false); assert.equal(session.detail.value.id, 'CREATED-CURRENT');
assert.equal(session.draft.value, 'typed during creation', 'creation must preserve the latest pending input');
assert.equal(otherComponent.send(), true); assert.equal(asks.at(-1).id, 'CREATED-CURRENT');
assert.equal(asks.at(-1).q, 'typed during creation');
asks.at(-1).resolve({ turn: { id: 'CURRENT-TURN' } }); await tick();
const failedCreate = session.newSessionReal('actual', 'actual');
session.draft.value = 'keep input when creation fails';
creates.at(-1).reject(Error('controlled create failure')); assert.equal(await failedCreate, '');
assert.equal(session.activeId.value, 'CREATED-CURRENT'); assert.equal(session.creating.value, false);
assert.equal(session.draft.value, 'keep input when creation fails'); assert.match(errors.pop(), /controlled create failure/);
const crossOntologyCreate = session.newSessionReal('actual', 'actual');
session.draft.value = 'private ontology 8 input'; context.ontologyId = '9';
session.draft.value = 'ontology 9 input';
creates.at(-1).resolve(detail('PRIVATE-ONTOLOGY-8')); assert.equal(await crossOntologyCreate, '');
assert.equal(session.activeId.value, ''); assert.equal(session.detail.value, null);
assert.equal(session.draft.value, 'ontology 9 input'); context.ontologyId = '8';
session.activeId.value = 'F'; await tick(); reads.at(-1).resolve(detail('F')); await tick();
const lateDetail = session.loadDetail('F'); const pending = reads.at(-1); context.demoAs = 'other'; pending.reject(Error('old private failure')); await lateDetail; assert.equal(errors.length, 0); assert.equal(session.detail.value, null);
assert.equal(fallbackAsks, 0, 'ordinary stream errors must not trigger a duplicate synchronous question');
assert.ok(!reads.some(x => !x.opts || x.opts.readonlyParams !== false));
context.demoAs = 'admin'; session.activeId.value = 'F'; await tick(); reads.at(-1).resolve(detail('F')); await tick();
session.send('original failed question'); const failedAsk = asks.at(-1);
session.draft.value = 'typed while waiting';
failedAsk.reject(Error('controlled ask failure')); await tick();
assert.equal(session.draft.value, 'typed while waiting', 'input typed during a failed ask must replace the restored question');
assert.equal(session.needsSync.value, true); assert.equal(reads.at(-1).opts.query.settled, true);
const askCountBeforeSync = asks.length;
assert.equal(session.send('must wait'), false, 'every ask remains blocked while reconciling the previous POST');
assert.equal(asks.length, askCountBeforeSync);
reads.at(-1).reject(Error('recovery unavailable')); await tick();
assert.equal(session.sending.value, false); assert.equal(session.needsSync.value, true);
assert.match(session.sendError.value, /会话同步失败/);
assert.equal(session.send('must still wait'), false, 'failed synchronization does not release the send fence');
const retrySync = session.loadDetail();
reads.at(-1).resolve({ ...detail('F'), turns: [{ id: 'RECOVERED-TURN', question: 'original failed question' }] });
await retrySync; await tick();
assert.equal(session.needsSync.value, false); assert.equal(session.sendError.value, '');
assert.equal(session.draft.value, 'typed while waiting', 'recovered history cannot erase a newer draft');
session.draft.value = '';
session.send('restore when untouched');
assert.equal(asks.at(-1).expectedHead, 'RECOVERED-TURN', 'next ask uses the recovered server head');
asks.at(-1).reject(Error('untouched failure')); await tick();
assert.equal(session.draft.value, 'restore when untouched', 'an empty box restores the failed question');
reads.at(-1).resolve({ ...detail('F'), turns: [{ id: 'RECOVERED-TURN', question: 'original failed question' }, { id: 'RECOVERED-SECOND', question: 'restore when untouched' }] });
await tick();
assert.equal(session.draft.value, '', 'a committed answer clears only the automatically restored question');
assert.equal(session.sendError.value, '', 'a recovered answer must not suggest sending the same question again');
session.send('restore when untouched'); asks.at(-1).reject(Error('connection lost')); await tick();
reads.at(-1).resolve({ ...detail('F'), turns: [{ id: 'RECOVERED-SECOND', question: 'restore when untouched' }] }); await tick();
assert.equal(session.draft.value, 'restore when untouched', 'an identical historical question does not prove this POST was saved'); assert.match(session.sendError.value, /未确认原问题已保存/);
assert.equal(session.needsSync.value, false, 'only a successful settled read releases the fence');
session.send('old recovery question'); asks.at(-1).reject(Error('old recovery')); await tick();
const staleRecovery = reads.at(-1);
session.activeId.value = 'SYNC-NEW'; await tick(); reads.at(-1).resolve(detail('SYNC-NEW')); await tick();
session.draft.value = 'new selection draft';
staleRecovery.resolve({ ...detail('F'), turns: [{ id: 'PRIVATE-RECOVERY', question: 'old recovery question' }] }); await tick();
assert.equal(session.detail.value.id, 'SYNC-NEW'); assert.equal(session.draft.value, 'new selection draft');
assert.equal(session.sendError.value, ''); assert.equal(session.needsSync.value, false, 'late reconciliation belongs only to its original selection');
session.send('question lost on context switch'); const switchedAsk = asks.at(-1);
session.draft.value = 'must not restore after switch'; context.ontologyId = '9';
switchedAsk.reject(Error('stale context failure')); await tick();
assert.equal(session.draft.value, '', 'a context change clears the draft and does not refill the old question');
assert.equal(errors.length, 0); context.ontologyId = '8';
// Actual Workbench scope watcher: quiet synchronization sends no PATCH; late PATCH cannot replace another session.
context.ver = ''; context.previewAs = ''; session.activeId.value = 'WB'; await tick(); reads.at(-1).resolve(detail('WB')); await tick();
const patches = [], unmounts = [], mounts = [];
const route = vue.reactive({ query: {} });
const wbSource = readFileSync(new URL('../src/pages/qa/Workbench.vue', import.meta.url), 'utf8').match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
const wbJs = ts.transpileModule(`${wbSource}\nexport { scope, caliber };`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const wb = {};
const wbDeps = {
  '@/pages/ops/actionReview': { reviewFields: () => [] },
  '@/pages/ops/localEffects': { actionDispatching: () => false },
  vue: { ...vue, onMounted: cb => mounts.push(cb), onBeforeUnmount: cb => unmounts.push(cb) },
  'vue-router': { useRoute: () => route, useRouter: () => ({ replace({ query }) { route.query = query; } }) },
  'ant-design-vue': { message: { error: m => errors.push(m) } }, '@ant-design/icons-vue': {}, '@/mock': {},
  '@/composables/useDrawer': { useDrawer: () => ({}) }, '@/stores/confirm': { useConfirmStore: () => ({}) },
  './useQueryParam': { useQueryParam: () => vue.ref('') },
  '@/composables/useReadonly': { useReadonly: () => ({ readonly: vue.ref(false) }) },
  '@/composables/usePreview': { usePreview: () => ({ limited: vue.ref([]), active: vue.ref(false) }) },
  './useQaSession': { useQaSession: () => session, errText: String },
  './qaScope': { ensureScopeOptions: async () => {}, useScopeCaliber: () => ({ normScope: x => x ?? '', defaultScope: () => '', caliberOpts: vue.ref([]) }) },
  '@/pages/objects/objMeta': { metaContextKey: () => JSON.stringify(context) },
  '@/api/http': { currentApiContext: () => context },
  '@/api/qa': { qaRequestOptions: options, patchSession: (id, body, opts) => { const d = deferred(); patches.push({ id, body, opts, ...d }); return d.promise; } },
};
scope.run(() => runInNewContext(wbJs, { exports: wb, defineExpose: () => {}, defineEmits: () => () => {}, require: k => k.endsWith('.vue') ? {} : (() => { assert.ok(k in wbDeps, k); return wbDeps[k]; })() }));
await tick(); await tick(); await tick(); assert.equal(patches.length, 0, 'loading/synchronizing a session is read-only');
// Actual sidebar + shared session: an initial delayed list must not steal a pending new-session selection.
route.query = { ontology: context.ontologyId }; await tick();
assert.equal(session.activeId.value, '');
const panelFile = parse(readFileSync(new URL('../src/pages/qa/components/QaSessionPanel.vue', import.meta.url), 'utf8')).descriptor;
const panelBindings = compileScript(panelFile, { id: 'qa-panel-create' }).bindings;
assert.equal(compileTemplate({ source: panelFile.template.content, filename: 'QaSessionPanel.vue', id: 'qa-panel-create', compilerOptions: { bindingMetadata: panelBindings } }).errors.length, 0);
const initialList = deferred(), panelScope = vue.effectScope(), panelUnmounts = [];
const panelParams = { sessQ: vue.ref(''), sessRange: vue.ref('all'), sessPage: vue.ref(1) };
let listReads = 0;
const panelDeps = {
  vue: { ...vue, onBeforeUnmount: fn => panelUnmounts.push(fn) },
  'ant-design-vue': { message: { error: m => errors.push(m) } },
  '../useQaSession': { useQaSession: () => session, errText: String },
  '../qaFallback': { qaFallBackIfDown: () => false }, '@/api/http': { currentApiContext: () => context },
  '@/api/qa': { listSessions: () => ++listReads === 1 ? initialList.promise : Promise.resolve({ items: [{ id: session.activeId.value, title: '新会话', date: '2026-11-06' }], total: 1 }), listFavorites: async () => ({ items: [] }) },
  '@/composables/useAdaptivePageSize': { useAdaptivePageSize: () => ({ size: vue.ref(10) }) },
  '../useQueryParam': { useQueryParam: key => panelParams[key], useQueryPage: key => panelParams[key] },
  '@/composables/useReadonly': { useReadonly: () => ({ readonly: vue.ref(false) }) },
  '@/composables/usePreview': { usePreview: () => ({}) },
  '../qaScope': { useScopeCaliber: () => ({}) },
};
panelScope.run(() => runInNewContext(ts.transpileModule(panelFile.scriptSetup.content, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText,
  { exports: {}, defineEmits: () => () => {}, defineExpose: () => {}, require: key => key === '@/mock' || key === '@ant-design/icons-vue' || key.endsWith('.vue') ? {} : (() => { assert.ok(key in panelDeps, key); return panelDeps[key]; })() }));
assert.equal(listReads, 1);
const createWhileInitialListPending = session.newSessionReal('new scope', '');
session.draft.value = '保留新建期间的输入';
initialList.resolve({ items: [{ id: 'S0014', title: '旧会话', date: '2026-11-06' }], total: 18 }); await tick();
assert.equal(session.creating.value, true); assert.equal(session.activeId.value, '', 'initial list cannot auto-select an old session during creation');
creates.at(-1).resolve(detail('S0018'));
assert.equal(await createWhileInitialListPending, 'S0018'); await tick(); await tick();
assert.equal(session.activeId.value, 'S0018'); assert.equal(session.detail.value.id, 'S0018');
assert.equal(route.query.session, 'S0018'); assert.equal(session.isNew.value, true);
assert.equal(session.draft.value, '保留新建期间的输入');
panelUnmounts.forEach(fn => fn()); panelScope.stop();
route.query = { session: 'URL-SELECTED', ontology: context.ontologyId }; await tick();
assert.equal(session.activeId.value, 'URL-SELECTED', 'URL changes select the requested session without remounting');
reads.at(-1).resolve(detail('URL-SELECTED')); await tick(); await tick();
const pendingWorkbenchCreate = session.newSessionReal('new scope', '');
wb.scope.value = 'scope while creating'; await tick(); assert.equal(patches.length, 0, 'pending creation cannot PATCH the old session');
creates.at(-1).resolve(detail('WB-CREATED')); await pendingWorkbenchCreate; await tick(); await tick();
wb.scope.value = 'actual new scope'; await tick(); assert.equal(patches.length, 1); assert.equal(patches[0].id, 'WB-CREATED');
session.draft.value = 'question after scope change';
assert.equal(session.send(), false, 'an ask cannot overtake its session scope PATCH');
assert.equal(session.draft.value, 'question after scope change');
const beforeBlockedCreate = creates.length;
assert.equal(await session.newSessionReal('old scope', ''), '', 'creation cannot inherit stale scope while PATCH is pending');
assert.equal(creates.length, beforeBlockedCreate);
session.activeId.value = 'CURRENT'; await tick(); reads.at(-1).resolve(detail('CURRENT')); await tick();
patches[0].resolve({ ...detail('WB-CREATED'), scope: 'actual new scope' }); await tick(); assert.equal(session.detail.value.id, 'CURRENT');
assert.equal(session.updatingScope.value, false, 'switching sessions releases the previous scope save fence');
wb.scope.value = 'another actual scope'; await tick(); const oldPatch = patches.at(-1); context.demoAs = 'changed'; oldPatch.reject(Error('old PATCH error')); await tick(); assert.equal(errors.length, 0); assert.equal(session.detail.value, null);
// Drive the actual composer v-model callback while Workbench detail/URL watchers are mounted.
context.demoAs = 'admin'; session.activeId.value = 'COMPOSER'; await tick(); reads.at(-1).resolve(detail('COMPOSER')); await tick(); await tick();
const composerFile = parse(readFileSync(new URL('../src/pages/qa/components/QaComposer.vue', import.meta.url), 'utf8')).descriptor;
const composerBindings = compileScript(composerFile, { id: 'qa-composer' }).bindings;
assert.equal(compileTemplate({ source: composerFile.template.content, filename: 'QaComposer.vue', id: 'qa-composer', compilerOptions: { bindingMetadata: composerBindings } }).errors.length, 0);
assert.doesNotMatch(composerFile.template.content, /followUps|onChip|qa-cp-chip/, 'the composer does not duplicate answer choices');
const composer = {}, modelRender = {};
const composerDeps = {
  vue, '../useQaSession': { useQaSession: () => session },
  '../qaScope': { useScopeCaliber: () => ({ scopeOpts: vue.ref([]), caliberOpts: vue.ref([]) }) },
  '@/composables/useReadonly': { useReadonly: () => ({ readonly: vue.ref(false), reason: vue.ref('') }) },
  '@/composables/usePreview': { usePreview: () => ({ active: vue.ref(false) }) },
};
scope.run(() => runInNewContext(ts.transpileModule(`${composerFile.scriptSetup.content}\nexport { text, readonly, reason, input, inputDisabled, onKey, onSend, canSend };`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText,
  { exports: composer, defineModel: () => vue.ref(''), defineProps: () => ({}), defineEmits: () => () => {}, defineExpose: () => {}, require: key => { assert.ok(key in composerDeps, key); return composerDeps[key]; } }));
const textareaTemplate = composerFile.template.content.match(/<a-textarea\b[\s\S]*?\/>/)[0];
const renderedModel = compileTemplate({ source: textareaTemplate, filename: 'QaComposer.vue', id: 'composer-model' });
assert.equal(renderedModel.errors.length, 0);
runInNewContext(ts.transpileModule(renderedModel.code, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText,
  { exports: modelRender, require: () => ({ ...vue, resolveComponent: () => 'textarea' }) });
const composerContext = vue.proxyRefs(composer);
const inputModel = () => modelRender.render(composerContext, []).props;
const typeWhenReady = text => {
  const input = inputModel();
  if (input.disabled) return false;
  input['onUpdate:value'](text);
  return true;
};
// Reload/selection gaps must disable the actual textarea before the async detail watcher runs.
session.activeId.value = '';
assert.equal(inputModel().disabled, true, 'no selected session must not accept a draft that selection will clear');
assert.equal(typeWhenReady('too early before selection'), false);
session.activeId.value = 'RELOAD-FENCE';
assert.equal(inputModel().disabled, true, 'selection without a matching detail is blocked synchronously');
await tick();
const reloadHistory = [
  { id: 'RELOAD-T001', kind: 'answer', question: 'original first question', answer: { card: 'text', text: 'saved' } },
  { id: 'RELOAD-T002', kind: 'empty', question: 'original empty question' },
];
const heldReload = reads.at(-1);
assert.equal(heldReload.id, 'RELOAD-FENCE');
assert.equal(session.loading.value, true);
assert.equal(inputModel().disabled, true, 'a delayed reload response keeps the textarea disabled');
assert.equal(typeWhenReady('must not be swallowed while restoring'), false);
assert.equal(composer.canSend.value, false);
heldReload.resolve({ ...detail('RELOAD-FENCE'), turns: reloadHistory }); await tick(); await tick();
assert.equal(inputModel().disabled, false, 'matching restored detail releases input');
assert.equal(typeWhenReady('new question after restoration'), true); await tick(); await tick();
assert.equal(session.draft.value, 'new question after restoration', 'late route/detail watchers keep the ready-session draft');
const refreshSameSession = session.loadDetail();
assert.equal(inputModel().disabled, true, 'same-session reconciliation also disables input while its GET is pending');
reads.at(-1).resolve({ ...detail('RELOAD-FENCE'), turns: reloadHistory }); await refreshSameSession; await tick();
assert.equal(inputModel().disabled, false);
assert.equal(session.draft.value, 'new question after restoration');
session.sending.value = true;
assert.equal(inputModel().disabled, false, 'model waiting still allows the next draft');
assert.equal(typeWhenReady('next draft while model waits'), true);
assert.equal(composer.canSend.value, false, 'typing while waiting does not enable another POST');
session.sending.value = false;
context.ontologyId = '9';
assert.equal(inputModel().disabled, true, 'switching ontology closes input before a new detail arrives');
assert.equal(session.draft.value, '', 'the old ontology draft is not carried into the new boundary');
context.ontologyId = '8'; session.activeId.value = 'COMPOSER'; await tick();
reads.at(-1).resolve(detail('COMPOSER')); await tick(); await tick();
assert.equal(inputModel().disabled, false);
assert.equal(session.draft.value, '');
assert.ok(readFileSync(new URL('../src/pages/qa/Workbench.vue', import.meta.url), 'utf8').includes(':inert="sess.loading.value"'), 'the existing restoration inert gate stays in place');
inputModel()['onUpdate:value']('原问题已提交'); await tick();
assert.equal(session.draft.value, '原问题已提交'); composer.onSend();
asks.at(-1).reject(Error('committed response lost')); await tick();
assert.equal(session.needsSync.value, true); assert.equal(composer.canSend.value, false);
const versionBeforeInput = exports.draftVersion;
inputModel()['onUpdate:value']('保留这段尚未发送的新草稿'); await tick();
assert.ok(exports.draftVersion > versionBeforeInput, 'the template v-model update must advance the shared draft version');
assert.equal(session.draft.value, '保留这段尚未发送的新草稿');
reads.at(-1).resolve({ ...detail('COMPOSER'), turns: [{ id: 'COMPOSER-COMMITTED', question: '原问题已提交', kind: 'answer', answer: { card: 'text', text: '真实保存的回答' } }] });
await tick(); await tick();
assert.equal(inputModel().value, '保留这段尚未发送的新草稿', 'settled recovery, detail synchronization and listTick cannot erase the composer model');
assert.equal(route.query.session, 'COMPOSER'); assert.equal(session.sendError.value, '');
// A failed detail read stays actionable; the same session can be explicitly reloaded.
session.activeId.value = 'UX'; await tick(); reads.at(-1).reject(Error('detail unavailable')); await tick();
assert.match(session.detailError.value, /detail unavailable/); assert.equal(session.detail.value, null);
assert.equal(composer.canSend.value, false);
const failedReadCount = reads.length;
session.activeId.value = 'UX'; await tick(); assert.equal(reads.length, failedReadCount);
const reloadDetail = session.loadDetail(); reads.at(-1).resolve(detail('UX')); await reloadDetail; await tick();
assert.equal(session.detailError.value, ''); assert.equal(session.detail.value.id, 'UX');
// Length is Unicode code points, not UTF-16 units, and no entry can submit an oversized question.
const beforeLongAsks = asks.length, beforeLongReads = reads.length;
inputModel()['onUpdate:value']('😀'.repeat(501)); await tick();
assert.equal(session.questionLength.value, 501); assert.equal(composer.canSend.value, false);
assert.equal(session.send(), false); assert.equal(session.send('字'.repeat(501)), false);
assert.equal(asks.length, beforeLongAsks); assert.equal(reads.length, beforeLongReads);
assert.equal(session.draft.value, '😀'.repeat(501)); assert.match(session.sendError.value, /500/);
inputModel()['onUpdate:value']('😀'.repeat(500)); await tick();
assert.equal(session.questionLength.value, 500); assert.equal(composer.canSend.value, true);
let prevented = 0;
const enter = { key: 'Enter', shiftKey: false, isComposing: false, keyCode: 13, preventDefault() { prevented++; } };
composer.onKey({ ...enter, isComposing: true }); composer.onKey({ ...enter, keyCode: 229 }); composer.onKey({ ...enter, shiftKey: true });
assert.equal(asks.length, beforeLongAsks);
composer.onKey(enter); composer.onKey(enter); composer.onSend();
assert.equal(asks.length, beforeLongAsks + 1); assert.equal(prevented, 2);
assert.equal(session.pendingQuestion.value, '😀'.repeat(500), 'the submitted question is immediately visible without a persisted turn');
assert.equal(session.detail.value.turns.length, 0);
asks.at(-1).resolve({ turn: { id: 'UNICODE-ANSWER', question: '😀'.repeat(500), kind: 'answer', answer: { card: 'text', text: '回答' } } }); await tick();
assert.equal(session.pendingQuestion.value, '');
// A failed original question survives alongside a different draft and cannot overwrite it.
inputModel()['onUpdate:value']('失败时仍需保留的原问题'); composer.onSend();
inputModel()['onUpdate:value']('等待时输入的新问题');
asks.at(-1).reject(Error('known failure')); await tick();
reads.at(-1).resolve({ ...detail('UX'), turns: [{ id: 'UNICODE-ANSWER', question: '😀'.repeat(500), kind: 'answer', answer: { card: 'text', text: '回答' } }] }); await tick();
assert.equal(session.pendingQuestion.value, '失败时仍需保留的原问题');
session.restorePendingQuestion(); assert.equal(session.draft.value, '等待时输入的新问题');
inputModel()['onUpdate:value'](''); session.restorePendingQuestion();
assert.equal(session.draft.value, '失败时仍需保留的原问题');
// Stopping aborts only the client wait, invalidates its callbacks and enters the settled-read fence.
inputModel()['onUpdate:value']('停止等待的问题'); composer.onSend(); const stoppedAsk = asks.at(-1);
inputModel()['onUpdate:value']('停止时保留的新草稿');
const beforeStopAsks = asks.length, beforeStopReads = reads.length;
const stopped = session.stopWaiting();
assert.equal(stoppedAsk.signal.aborted, true); assert.equal(session.needsSync.value, true);
assert.equal(session.sending.value, false); assert.equal(session.send('不得绕过停止后的同步'), false);
assert.equal(asks.length, beforeStopAsks); assert.equal(reads.length, beforeStopReads + 1);
stoppedAsk.reject(Error('client abort')); await tick();
reads.at(-1).reject(Error('settled read unavailable')); await stopped; await tick();
assert.equal(session.needsSync.value, true); assert.equal(session.pendingQuestion.value, '停止等待的问题');
assert.equal(session.draft.value, '停止时保留的新草稿');
const stoppedRetry = session.loadDetail();
reads.at(-1).resolve({ ...detail('UX'), turns: [{ id: 'STOPPED-BUT-COMMITTED', question: '停止等待的问题', kind: 'answer', answer: { card: 'text', text: '已经保存' } }] }); await stoppedRetry; await tick();
assert.equal(session.needsSync.value, false); assert.equal(session.pendingQuestion.value, '');
assert.equal(session.draft.value, '停止时保留的新草稿'); assert.equal(session.sendError.value, '');
assert.equal(asks.length, beforeStopAsks, 'stop and synchronization never repeat the POST');
// Answer clarification and shared shortcut sends preserve an unrelated draft on success and failure.
const clarification = { id: 'CLARIFY-DRAFT', question: '原问题', kind: 'answer', answer: { card: 'clarify', text: '请选择', clarify: { term: '期间', chosen: null, options: [{ value: 'o1', label: '本月' }] } } };
session.detail.value = { ...detail('UX'), turns: [clarification] }; await tick();
const conversationSource = readFileSync(new URL('../src/pages/qa/components/QaConversation.vue', import.meta.url), 'utf8');
const clarifyEntry = {};
runInNewContext(`${conversationSource.match(/const canClarify = .*;/)[0]}\n${conversationSource.match(/function onClarify\(.*\) \{.*\}/)[0]}\nexports.onClarify = onClarify;`.replace(/\(t: QaRealTurn\)/g, '(t)').replace(/t: QaRealTurn, label: string/g, 't, label'),
  { exports: clarifyEntry, readonly: vue.ref(false), sending: session.sending, loading: session.loading, creating: session.creating, updatingScope: session.updatingScope, needsSync: session.needsSync, TURNS: vue.computed(() => session.detail.value.turns), send: session.send });
inputModel()['onUpdate:value']('另一个尚未发送的新问题');
clarifyEntry.onClarify(clarification, '本月');
assert.equal(asks.at(-1).q, '本月'); assert.equal(asks.at(-1).expectedHead, 'CLARIFY-DRAFT');
assert.equal(session.draft.value, '另一个尚未发送的新问题');
asks.at(-1).resolve({ turn: { id: 'CLARIFY-ANSWER', question: '本月', kind: 'answer', answer: { card: 'text', text: '回答' } } }); await tick();
assert.equal(session.draft.value, '另一个尚未发送的新问题', 'successful shortcut cannot consume an unrelated draft');
session.send('按门店查看');
assert.equal(asks.at(-1).q, '按门店查看'); assert.equal(session.draft.value, '另一个尚未发送的新问题');
asks.at(-1).reject(Error('shortcut response lost')); await tick();
reads.at(-1).resolve(session.detail.value); await tick();
assert.equal(session.draft.value, '另一个尚未发送的新问题'); assert.equal(session.needsSync.value, false);
inputModel()['onUpdate:value']('  按门店查看  '); session.send('按门店查看');
assert.equal(session.draft.value, '', 'a shortcut consumes only a matching trimmed draft');
asks.at(-1).resolve({ turn: { id: 'CHIP-ANSWER', question: '按门店查看', kind: 'answer', answer: { card: 'table', text: '回答', table: {} } } }); await tick();
inputModel()['onUpdate:value']('保留图表之外的新草稿'); const beforeChartAsks = asks.length;
assert.equal(session.send('换成折线图'), true); assert.equal(asks.length, beforeChartAsks);
assert.equal(session.draft.value, '保留图表之外的新草稿');
inputModel()['onUpdate:value']('换成折线图'); session.send(); assert.equal(session.draft.value, '');
// AppLayout can remount the old route after enterWorkspace changes API context but before navigation confirms.
route.query = { ontology: '8', session: 'OLD-WORKSPACE-SESSION' };
context.ontologyId = '9'; await tick();
const beforeTransitionReads = reads.length, beforeTransitionMounts = mounts.length;
scope.run(() => runInNewContext(wbJs, { exports: {}, defineExpose: () => {}, defineEmits: () => () => {}, require: k => k.endsWith('.vue') ? {} : (() => { assert.ok(k in wbDeps, k); return wbDeps[k]; })() }));
mounts.slice(beforeTransitionMounts).forEach(callback => callback()); await tick();
assert.equal(session.activeId.value, '', 'an old route session cannot initialize state under the new ontology');
assert.equal(reads.length, beforeTransitionReads, 'initialization and mounted recovery must not read the previous ontology session');
route.query = { ontology: '9', session: 'NEW-WORKSPACE-SESSION' }; await tick();
assert.equal(session.activeId.value, 'NEW-WORKSPACE-SESSION');
assert.equal(reads.at(-1).id, 'NEW-WORKSPACE-SESSION');
reads.at(-1).resolve(detail('NEW-WORKSPACE-SESSION')); await tick();
unmounts.forEach(fn => fn()); scope.stop();
console.log('QA session context passed: initial-list/new-session race, clarification/shortcut/chart draft retention, clean composer, detail retry, pending/failed questions, Unicode/Enter fences, settled recovery, selection/ABA/context isolation and Workbench PATCH races.');
