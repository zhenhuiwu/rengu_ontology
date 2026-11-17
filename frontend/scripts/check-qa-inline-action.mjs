// Run: node scripts/check-qa-inline-action.mjs (pure UI logic; no server or database writes).
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const source = readFileSync(new URL('../src/pages/qa/Workbench.vue', import.meta.url), 'utf8');
const script = source.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
const compiled = ts.transpileModule(`${script}\nexport { runAction, actionBusy, actionRuns, actionIssues, refreshAction, restoreActions, matchesAction };`, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText;
const deferred = () => { let resolve; const promise = new Promise((r) => { resolve = r; }); return { promise, resolve }; };
const tick = () => new Promise(setImmediate);
const phaseExports = {};
runInNewContext(ts.transpileModule(readFileSync(new URL('../src/pages/ops/localEffects.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS },
}).outputText, { exports: phaseExports });
const action = () => ({ type: 'safe', name: 'Update note', canStage: true, stageVersion: 1, dryRun: { passed: true, checked: 0, failed: [] }, stage: { typeId: 'safe', objKind: 'item', objId: 'item-1', params: '{"note":"hello"}' } });
const run = (patch = {}) => ({ id: 'ACT-1', typeId: 'safe', action: 'Update note', objKind: 'item', objId: 'item-1', objLabel: 'Item 1', alertId: null, params: '{"note":"hello"}', status: '待确认', can: { confirm: true }, ...patch });
function harness(overrides = {}) {
  const calls = [], messages = [];
  const readonly = vue.ref(false), context = vue.ref('workspace-1');
  const session = { real: true, activeId: vue.ref('session-1'), detail: vue.ref({ id: 'session-1', turns: [{ id: 'turn-1', kind: 'answer', answer: { card: 'action', action: action() } }] }) };
  const route = { query: {} }, options = { frozen: true };
  const api = {
    actionsReal: () => true, qaRequestOptions: () => options,
    stageTurnAction: async (...args) => { calls.push(['stage', ...args]); return run(); },
    getAction: async (...args) => { calls.push(['get', ...args]); return run(); },
    confirmAction: async (...args) => { calls.push(['confirm', ...args]); return run({ status: '执行中', can: { confirm: false } }); },
    withdrawAction: async (...args) => { calls.push(['withdraw', ...args]); return run({ status: '已撤回' }); },
    ...overrides,
  };
  const confirmation = { ask: async (request) => { calls.push(['dialog', request]); return true; } };
  const imports = {
    vue: { ...vue, watch() {}, onMounted() {}, onBeforeUnmount() {} },
    'vue-router': { useRoute: () => route, useRouter: () => ({ replace: ({ query }) => { route.query = query; } }) },
    'ant-design-vue': { message: Object.fromEntries(['error', 'warning', 'success', 'info'].map((name) => [name, (text) => messages.push([name, text])])) },
    '@ant-design/icons-vue': {}, '@/pages/ops/actionReview': { reviewFields: () => [] },
    '@/pages/ops/localEffects': phaseExports,
    '@/composables/useDrawer': { useDrawer: () => ({}) }, '@/stores/confirm': { useConfirmStore: () => confirmation },
    '@/mock': {}, './useQueryParam': { useQueryParam: () => vue.ref('') },
    '@/composables/useReadonly': { useReadonly: () => ({ readonly, reason: vue.ref('') }) },
    '@/composables/usePreview': { usePreview: () => ({}) },
    './useQaSession': { useQaSession: () => session, errText: String }, './qaScope': { useScopeCaliber: () => ({}) },
    '@/pages/objects/objMeta': { metaContextKey: () => context.value }, '@/api/qa': api,
    '@/api/http': { currentApiContext: () => ({ ontologyId: '16' }) },
  };
  const exports = {};
  // Keep real post-confirm polling inert in this pure harness; it must not throw or start timers.
  runInNewContext(compiled, { exports, window: { setInterval: () => 0, clearInterval() {} }, require: (name) => {
    if (name in imports) return imports[name];
    if (name.endsWith('.vue')) return {};
    throw new Error(`Missing test dependency ${name}`);
  } });
  return { ...exports, calls, messages, readonly, context, session, api, confirmation, options };
}
const a = action();
const h = harness();
const staleSource = harness();
staleSource.session.activeId.value = 'session-2'; staleSource.session.detail.value = { id: 'session-2', turns: [] };
await staleSource.runAction(undefined, action(), 'turn-1'); assert.equal(staleSource.calls.length, 0, 'a card removed by session selection must never stage under the new session');
const staleParams = harness(); staleParams.session.detail.value.turns[0].answer.action.stage.objId = 'new-target';
await staleParams.runAction(undefined, action(), 'turn-1'); assert.equal(staleParams.calls.length, 0, 'a detached old target cannot replace the canonical action card');
const canonicalRun = harness({ getAction: async (...args) => { canonicalRun.calls.push(['get', ...args]); return run({ status: '结果未知', can: { confirm: false } }); } });
canonicalRun.session.detail.value.turns[0].answer.action.runId = 'ACT-1';
await canonicalRun.runAction(undefined, action(), 'turn-1'); assert.deepEqual(canonicalRun.calls.map(call => call[0]), ['get'], 'a stale detached card without runId must still reuse the canonical original run, including UNKNOWN');
const sessionRoute = { query: { ontology: '16', sessQ: '设备' } };
const selectedSession = vue.ref('S0002');
runInNewContext(`${script.match(/const routeMatchesContext = .*;/)[0]}\n${script.match(/watch\(sess\.activeId, id => \{[\s\S]*?\}, \{ immediate: true \}\);/)[0]}`, {
  watch: vue.watch, sess: { activeId: selectedSession }, route: sessionRoute,
  currentApiContext: () => ({ ontologyId: '16' }),
  router: { replace: ({ query }) => { sessionRoute.query = query; } },
});
assert.equal(sessionRoute.query.session, 'S0002', 'the selected historical session must survive refresh in the URL');
selectedSession.value = 'S0003'; await vue.nextTick();
assert.deepEqual({ ...sessionRoute.query }, { ontology: '16', sessQ: '设备', session: 'S0003' }, 'selection preserves workspace and list filters');
selectedSession.value = ''; await vue.nextTick();
assert.equal(sessionRoute.query.session, undefined, 'context reset removes the previous workspace session');
assert.equal(h.matchesAction(run({ params: '{"score":90}' }), { ...a, params: { score: 90 }, stage: { ...a.stage, params: 'score=90' } }), true, 'compare the structured parameters used by the stage endpoint, not the display summary');
assert.equal(h.matchesAction(run({ params: '{"score":91}' }), { ...a, params: { score: 90 }, stage: { ...a.stage, params: 'score=91' } }), false, 'a matching summary cannot override different structured card parameters');
assert.equal(h.matchesAction(run({ params: '{"b":[2,1],"a":{"c":1}}' }), { stage: { ...a.stage, params: '{"a":{"c":1},"b":[2,1]}' } }), true);
assert.equal(h.matchesAction(run({ params: '{}' }), { stage: { ...a.stage, params: null } }), true);
assert.equal(h.matchesAction(run({ params: 'null' }), { stage: { ...a.stage, params: null } }), false);
assert.equal(h.matchesAction(run({ alertId: 'ALERT-1' }), { ...a, decision: { alertId: 'ALERT-1' } }), true);
assert.equal(h.matchesAction(run({ alertId: 'ALERT-1' }), { ...a, decision: { alertId: 'ALERT-2' } }), false);
assert.equal(h.matchesAction(run({ alertId: 'ALERT-1' }), a), false);
assert.equal(h.matchesAction(run({ alertId: undefined }), a), false, 'missing alert metadata must not be inferred as no alert');
for (const patch of [{ typeId: 'other' }, { objKind: 'other' }, { objId: 'other' }, { params: '{"note":"other"}' }]) {
  const mismatch = harness({ stageTurnAction: async () => run(patch) });
  await mismatch.runAction(undefined, action(), 'turn-1');
  assert.equal(mismatch.calls.length, 0, 'mismatched stage record must not open confirmation or dispatch');
  assert.match(mismatch.actionIssues.value['turn-1'], /不一致/);
  assert.equal(mismatch.actionRuns.value['turn-1'].id, 'ACT-1');
}
for (const patch of [{ params: '{"note":"from another card"}' }, { alertId: 'ALERT-other' }, { alertId: undefined }]) {
  const restored = harness({ getAction: async () => run({ status: '成功', ...patch }) });
  restored.session.detail.value.turns[0].answer.action.runId = 'ACT-1';
  await restored.restoreActions();
  assert.ok(restored.actionIssues.value['turn-1'], 'restoration must validate ownership before presenting a terminal status');
  assert.equal(restored.actionRuns.value['turn-1'].status, '成功', 'raw record remains available but marked as unrelated');
  await restored.refreshAction('turn-1');
  assert.ok(restored.actionIssues.value['turn-1'], 'manual refresh must not clear a content/context mismatch');
  await restored.refreshAction('turn-1', true);
  assert.ok(restored.actionIssues.value['turn-1'], 'poll refresh must use the same content/context checks');
  await restored.runAction(undefined, restored.session.detail.value.turns[0].answer.action, 'turn-1');
  assert.equal(restored.calls.length, 0, 'a restored mismatch can never open confirmation or dispatch');
}
const dialog = deferred(), dispatch = deferred();
h.confirmation.ask = async (request) => { h.calls.push(['dialog', request]); return dialog.promise; };
h.api.confirmAction = async (...args) => { h.calls.push(['confirm', ...args]); return dispatch.promise; };
const first = h.runAction(undefined, a, 'turn-1');
await tick();
assert.equal(h.actionBusy.value, true);
assert.equal(a.runId, undefined, 'test input is detached from stored card');
assert.equal(h.session.detail.value.turns[0].answer.action.runId, 'ACT-1');
await h.runAction(undefined, action(), 'turn-1');
assert.equal(h.calls.filter(([name]) => name === 'stage').length, 1, 'double click while dialog is open must not stage again');
dialog.resolve(true);
await tick();
await h.runAction(undefined, action(), 'turn-1');
assert.equal(h.calls.filter(([name]) => name === 'confirm').length, 1, 'dispatch must remain locked until the response');
assert.equal(h.calls.find(([name]) => name === 'confirm')[2], h.options, 'dispatch keeps frozen request context');
dispatch.resolve(run({ status: '结果未知', can: { confirm: false } }));
await first;
assert.equal(h.actionRuns.value['turn-1'].status, '结果未知');
assert.equal(h.messages.some(([name]) => name === 'success'), false, 'unknown result is never a success notification');
assert.equal(h.actionBusy.value, false);

for (const status of ['审批中', '执行中', '成功', '失败', '结果未知', '已撤回']) {
  const restored = harness({ getAction: async () => run({ status, can: { confirm: false } }) });
  await restored.runAction(undefined, { ...action(), runId: 'ACT-1' }, 'turn-1');
  assert.equal(restored.calls.length, 0, 'existing nonpending run never stages or confirms again');
  assert.equal(restored.actionRuns.value['turn-1'].status, status);
}
const denied = harness({ stageTurnAction: async () => run({ can: { confirm: false, reasons: { confirm: 'Permission denied' } } }) });
await denied.runAction(undefined, action(), 'turn-1');
assert.equal(denied.calls.length, 0, 'server confirm permission remains authoritative');
const legacy = harness();
await legacy.runAction(undefined, { ...action(), stageVersion: undefined }, 'turn-1');
assert.equal(legacy.calls.length, 0, 'old card without runId and stageVersion cannot be resent');
const failedCard = { ...action(), dryRun: { passed: false, checked: 1, failed: [{ msg: 'Preflight failed' }] } };
const failedCheck = harness();
await failedCheck.runAction(undefined, failedCard, 'turn-1');
assert.equal(failedCheck.calls.length, 0, 'failed dry-run cannot stage or confirm a new run');
for (const status of ['待确认', '成功']) {
  const recovered = harness({ getAction: async (...args) => { recovered.calls.push(['get', ...args]); return run({ status }); } });
  recovered.session.detail.value.turns[0].answer.action = { ...failedCard, runId: 'ACT-1' };
  await recovered.runAction(undefined, recovered.session.detail.value.turns[0].answer.action, 'turn-1');
  await recovered.refreshAction('turn-1');
  assert.equal(recovered.actionRuns.value['turn-1'].status, status, 'failed card still reads and refreshes the original run');
  assert.deepEqual(recovered.calls.map(([name]) => name), ['get', 'get'], 'failed card never confirms an existing pending run');
  await recovered.runAction('ACT-1');
  assert.deepEqual(recovered.calls.map(([name]) => name), ['get', 'get', 'get'], 'URL recovery uses the original card check');
}
const conversationSource = readFileSync(new URL('../src/pages/qa/components/QaConversation.vue', import.meta.url), 'utf8');
const actionButtonDisabled = conversationSource.split('\n').find((line) => line.includes('确认并执行')).match(/:disabled="([^"]+)"/)[1];
const buttonDisabled = (card, record, operationReadOnly = false) => runInNewContext(actionButtonDisabled, { t: { id: 'turn-1', answer: { action: card } }, actionRuns: { 'turn-1': record }, actionIssues: {}, readonly: false, operationReadOnly, actionBusy: false });
assert.equal(buttonDisabled(failedCard), true, 'failed new card disables confirmation');
assert.equal(buttonDisabled({ ...failedCard, runId: 'ACT-1' }), false, 'unread run still offers viewing its state');
assert.equal(buttonDisabled({ ...failedCard, runId: 'ACT-1' }, run()), true, 'failed pending card disables confirmation');
assert.equal(buttonDisabled(action()), false, 'passed new card can proceed');
assert.equal(buttonDisabled(action(), undefined, true), true, 'a read-only conversation cannot stage a new QA action');
assert.equal(buttonDisabled({ ...action(), runId: 'ACT-1' }, run(), true), true, 'a pending original run still cannot be newly confirmed under the conversation constraint');
for (const [label, record] of [['查询幂等回执', run()], ['恢复本体后续处理', run({ can: { restoreLocalEffects: true } })]]) {
  const disabled = conversationSource.split('\n').find(line => line.includes(label)).match(/:disabled="([^"]+)"/)[1];
  const context = { t: { id: 'turn-1' }, actionRuns: { 'turn-1': record }, readonly: false, actionBusy: false, operationReadOnly: true };
  assert.equal(runInNewContext(disabled, context), false, `${label} remains available for already issued operations`);
  assert.equal(runInNewContext(disabled, { ...context, readonly: true }), true, 'existing historical readonly behavior stays intact');
}

const retry = harness({ confirmAction: async () => { throw new Error('network lost after accept'); }, getAction: async () => run({ status: '执行中', can: { confirm: false } }) });
await retry.runAction(undefined, action(), 'turn-1');
assert.equal(retry.actionRuns.value['turn-1'].status, '执行中', 'network error retrieves the original run');
await retry.runAction(undefined, retry.session.detail.value.turns[0].answer.action, 'turn-1');
assert.equal(retry.calls.filter(([name]) => name === 'stage').length, 1, 'network retry reuses saved runId');
const unavailable = harness({ getAction: async () => { throw new Error('offline'); } });
await unavailable.runAction(undefined, { ...action(), runId: 'ACT-1' }, 'turn-1');
assert.equal(unavailable.calls.length, 0, 'unreadable run never falls back to creating a new one');
for (const changed of ['context', 'readonly']) {
  const switched = harness();
  switched.confirmation.ask = async () => { switched[changed].value = changed === 'context' ? 'workspace-2' : true; return true; };
  await switched.runAction(undefined, action(), 'turn-1');
  assert.equal(switched.calls.filter(([name]) => name === 'confirm').length, 0, `${changed} change while confirming must stop dispatch`);
}
const cancelled = harness();
cancelled.confirmation.ask = async () => { cancelled.calls.push(['dialog']); return false; };
await cancelled.runAction(undefined, action(), 'turn-1');
assert.deepEqual(cancelled.calls.map(([name]) => name), ['stage', 'dialog'], 'closing a newly staged card sends no withdraw or confirm');
assert.equal(cancelled.actionRuns.value['turn-1'].status, '待确认');
assert.equal(cancelled.messages.some(([, text]) => String(text).includes('撤回')), false);
const confirmed = harness();
await confirmed.runAction(undefined, action(), 'turn-1');
assert.equal(confirmed.calls.filter(([name]) => name === 'confirm').length, 1, 'confirm executes exactly once');
assert.equal(confirmed.calls.filter(([name]) => name === 'withdraw').length, 0);
const restoredCancel = harness();
restoredCancel.session.detail.value.turns[0].answer.action = { ...action(), runId: 'ACT-1' };
restoredCancel.confirmation.ask = async () => { restoredCancel.calls.push(['dialog']); return false; };
await restoredCancel.runAction(undefined, restoredCancel.session.detail.value.turns[0].answer.action, 'turn-1');
assert.deepEqual(restoredCancel.calls.map(([name]) => name), ['get', 'dialog'], 'closing a restored card keeps the original run');
assert.equal(restoredCancel.actionRuns.value['turn-1'].id, 'ACT-1');
assert.equal(restoredCancel.actionRuns.value['turn-1'].status, '待确认');

// A generation failure stays visible after the toast, and belongs only to its session/context.
const sessionSource = readFileSync(new URL('../src/pages/qa/useQaSession.ts', import.meta.url), 'utf8');
const sessionCompiled = ts.transpileModule(sessionSource, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const sessionExports = {}, watchers = [];
let askFailure = true;
const sessionImports = {
  vue: { ...vue, watch: (source, callback) => { watchers.push({ source, callback }); } },
  'ant-design-vue': { message: { error() {} } }, '@/mock': {},
  '@/api/qa': { qaReal: () => true, qaRequestOptions: () => ({}), getSession: async id => ({ id, title: 'Session', turns: [] }), QaStreamUnsupported: class extends Error {}, askTurnStream: async () => {
    if (askFailure) throw new Error('HTTP 500');
    return { turn: { id: 'safe-answer', kind: 'empty' } };
  } },
  '@/api/http': { currentApiContext: () => ({ ontologyId: 'safe' }), isApiError: () => false },
  './qaFallback': { qaLive: vue.ref(true), qaFallBackIfDown: () => false },
};
runInNewContext(sessionCompiled, { exports: sessionExports, AbortController, require: (name) => sessionImports[name] });
const session = sessionExports.useQaSession();
session.activeId.value = 'session-1';
session.detail.value = { id: 'session-1', title: 'Session', turns: [] };
session.send('safe question');
await tick();
assert.match(session.sendError.value, /HTTP 500/);
assert.equal(session.draft.value, 'safe question');
assert.equal(session.sending.value, false);
askFailure = false;
session.send();
assert.equal(session.sendError.value, '', 'retry clears the previous failure while pending');
await tick();
assert.equal(session.sendError.value, '');
session.sendError.value = 'old failure';
watchers.find(watcher => watcher.source === session.activeId).callback();
assert.equal(session.sendError.value, '', 'switching session clears its previous error');
session.sendError.value = 'old workspace failure';
watchers.find(watcher => typeof watcher.source === 'function').callback();
assert.equal(session.sendError.value, '', 'switching workspace/identity clears previous error');

const ruleMessages = [], ruleCalls = [];
function ruleDeferred() { let resolve, reject; const promise = new Promise((ok, bad) => { resolve = ok; reject = bad; }); return { promise, resolve, reject }; }
const ruleContext = vue.reactive({ ontologyId: '8', demoAs: 'user', ver: '', previewAs: '' });
const ruleSession = { activeId: vue.ref('S1'), detail: vue.ref({ id: 'S1', turns: [{ id: 'rule-1', kind: 'answer', answer: { card: 'rule', text: '规则', rule: { id: 'R1', version: 1, cardVersion: 1 } } }, { id: 'rule-2', kind: 'answer', answer: { card: 'rule', text: '定时', rule: { id: 'R2', version: 1, cardVersion: 1, triggerKind: '定时' } } }] }), live: vue.ref(true), isNew: vue.ref(false), activeTurns: vue.ref([]), draft: vue.ref(''), sending: vue.ref(false), loading: vue.ref(false), creating: vue.ref(false), updatingScope: vue.ref(false), send() {}, streamStatus: vue.ref(''), sendError: vue.ref('') };
const ruleEvents = [], ruleRuns = [];
Object.assign(ruleSession, { pendingQuestion: vue.ref(''), detailError: vue.ref(''), needsSync: vue.ref(false) });
const conversation = parse(readFileSync(new URL('../src/pages/qa/components/QaConversation.vue', import.meta.url), 'utf8'));
const conversationJs = ts.transpileModule(`${conversation.descriptor.scriptSetup.content}\nexports.openRule = openRule; exports.loadRuleEvents = loadRuleEvents; exports.confirmRule = confirmRule; exports.ruleDialog = ruleDialog; exports.ruleBusy = ruleBusy; exports.ruleLoading = ruleLoading; exports.ruleRunning = ruleRunning; exports.ruleChoices = ruleChoices; exports.selectedEvent = selectedEvent; exports.scheduledRule = scheduledRule; exports.ruleTurn = ruleTurn; exports.suggestAction = suggestAction;`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const conversationExports = {};
const conversationProps = vue.reactive({ applied: false, tips: [], actionRuns: {}, actionIssues: {}, actionBusy: false });
const conversationEvents = [], historyReadonly = vue.ref(false);
vue.effectScope().run(() => runInNewContext(conversationJs, {
  exports: conversationExports, AbortController, document: { getElementById: () => null },
  defineProps: () => conversationProps,
  defineEmits: () => (...event) => conversationEvents.push(event),
  require: (name) => {
    const deps = {
      vue: { ...vue, onMounted() {}, onBeforeUnmount() {} },
      'vue-router': { useRoute: () => ({ query: {} }) },
      'ant-design-vue': { message: { error: (text) => ruleMessages.push(['error', text]), warning: (text) => ruleMessages.push(['warning', text]), success: (text) => ruleMessages.push(['success', text]) } },
      '@/api/qa': {
        ruleEvents: (id, before, q) => { const task = { id, before, q, ...ruleDeferred() }; ruleEvents.push(task); return task.promise; },
        runRule: (id, eventId) => { const task = { id, eventId, ...ruleDeferred() }; ruleRuns.push(task); return task.promise; },
      },
      '@/api/http': { currentApiContext: () => ruleContext },
      '@/mock': { QA_DEMO_TURNS: [], QA_DEMO_CANNED: { text: '', meta: '' } },
      '@/composables/useReadonly': { useReadonly: () => ({ readonly: historyReadonly, reason: vue.ref('') }) },
      '../useQaSession': { useQaSession: () => ruleSession, chartRequests: vue.ref({}) },
      '@/stores/app': { useAppStore: () => ({ user: { name: '测' } }) },
      '@/stores/auth': { useAuthStore: () => ({ user: { code: 'user', name: '测' } }) },
      '@/api/autoOntologyPlans': { buildFromAnswer: async () => ({}) },
      '@/pages/ops/localEffects': { actionDispatching: () => false, actionPhaseText: () => '', canQueryReceipt: () => false, localEffectsPending: () => false, localEffectsText: () => '' },
    };
    if (name in deps) return deps[name];
    if (name.endsWith('.vue') || name.startsWith('@ant-design/icons-vue')) return {};
    throw new Error(`Missing conversation dependency ${name}`);
  },
}));
const events = (ids) => ({ items: ids.map((id) => ({ id, label: id, at: 't' })), nextBefore: null });
const opened = conversationExports.openRule('rule-1'); await tick();
const firstEvents = ruleEvents.at(-1);
conversationExports.selectedEvent.value = 'EVT-A';
const searched = conversationExports.loadRuleEvents(true);
assert.equal(conversationExports.selectedEvent.value, undefined, 'a new search clears the previous event');
const secondEvents = ruleEvents.at(-1);
secondEvents.resolve(events(['EVT-B', 'EVT-B'])); await searched; await tick();
firstEvents.resolve(events(['EVT-OLD'])); await opened; await tick();
assert.equal(conversationExports.ruleChoices.value.map((item) => item.value).join(','), 'EVT-B', 'a late event page cannot overwrite the latest search or duplicate ids');
conversationExports.selectedEvent.value = 'EVT-B';
const more = conversationExports.loadRuleEvents();
ruleEvents.at(-1).resolve(events(['EVT-B', 'EVT-C'])); await more; await tick();
assert.equal(conversationExports.ruleChoices.value.map((item) => item.value).join(','), 'EVT-B,EVT-C');
assert.equal(conversationExports.selectedEvent.value, 'EVT-B', 'loading more keeps the current selection');
conversationExports.selectedEvent.value = 'NOT-LISTED';
await conversationExports.confirmRule();
assert.equal(ruleRuns.length, 0, 'an event outside the current list never runs');
assert.equal(ruleMessages.at(-1)[0], 'warning');
conversationExports.selectedEvent.value = 'EVT-B';
const running = conversationExports.confirmRule();
assert.equal(conversationExports.ruleRunning.value, true);
const listsDuringRun = ruleEvents.length;
await conversationExports.loadRuleEvents(true);
await conversationExports.loadRuleEvents();
assert.equal(ruleEvents.length, listsDuringRun, 'search and load-more during confirmation do not start list requests');
assert.equal(conversationExports.ruleRunning.value, true, 'a list call cannot release the execution gate');
await conversationExports.confirmRule();
assert.equal(ruleRuns.length, 1, 'confirmation during execution does not start another run');
ruleRuns.at(-1).resolve({ status: 'done' }); await running; await tick();
assert.equal(ruleSession.detail.value.turns[0].answer.rule.result.status, 'done', 'the original execution still displays after interleaved list attempts');
assert.equal(conversationExports.ruleRunning.value, false);
assert.equal(conversationExports.ruleDialog.value, false);
const reopened = conversationExports.openRule('rule-1'); await tick();
ruleEvents.at(-1).resolve(events(['EVT-B'])); await reopened; await tick();
conversationExports.selectedEvent.value = 'EVT-B';
const lateRun = conversationExports.confirmRule();
ruleContext.ontologyId = '9'; await tick();
ruleRuns.at(-1).resolve({ status: 'late' }); await lateRun; await tick();
assert.equal(conversationExports.ruleDialog.value, false);
assert.equal(ruleSession.detail.value.turns[0].answer.rule.result.status, 'done', 'a late rule result cannot land in another ontology');
ruleContext.ontologyId = '8'; await tick();
const scheduled = conversationExports.openRule('rule-2', '定时'); await scheduled;
assert.equal(conversationExports.scheduledRule.value, true);
const timed = conversationExports.confirmRule();
assert.equal(ruleRuns.at(-1).eventId, undefined, 'a scheduled rule does not require an event');
ruleRuns.at(-1).resolve({ status: 'scheduled' }); await timed; await tick();
assert.equal(ruleSession.detail.value.turns[1].answer.rule.result.status, 'scheduled');
const ruleRunsBeforeReadonly = ruleRuns.length, eventReadsBeforeReadonly = ruleEvents.length;
conversationProps.operationReadOnly = true;
await conversationExports.openRule('rule-2', '定时');
conversationExports.ruleTurn.value = 'rule-2'; conversationExports.scheduledRule.value = true;
await conversationExports.confirmRule();
assert.equal(ruleRuns.length, ruleRunsBeforeReadonly, 'a direct handler invocation cannot run a rule in a read-only conversation');
assert.equal(ruleEvents.length, eventReadsBeforeReadonly, 'the blocked rule opener does not create a new event-selection flow');
const unsent = { id: 'readonly-action', kind: 'answer', answer: { card: 'action', action: action() } };
ruleSession.detail.value.turns.push(unsent);
conversationExports.suggestAction(unsent); assert.equal(conversationEvents.length, 0, 'a template bypass cannot stage an unsent action');
unsent.answer.action.runId = 'ACT-original'; conversationExports.suggestAction(unsent);
assert.deepEqual(conversationEvents.at(-1), ['refresh-action', 'readonly-action'], 'the original run is refreshed without reopening human confirmation');
conversationProps.operationReadOnly = false; historyReadonly.value = true;
await conversationExports.openRule('rule-2', '定时'); await conversationExports.confirmRule();
assert.equal(ruleRuns.length, ruleRunsBeforeReadonly, 'historical readonly remains a handler fence');
historyReadonly.value = false;
conversationProps.view = { detail: ruleSession.detail.value, busy: false, loading: false };
await conversationExports.openRule('removed-rule', '定时');
assert.equal(ruleRuns.length, ruleRunsBeforeReadonly); assert.equal(conversationExports.ruleTurn.value, 'rule-2', 'a controlled stale rule card cannot be rebound to a different session turn');
for (const file of ['Workbench.vue', 'components/QaConversation.vue']) {
  const filename = `src/pages/qa/${file}`;
  const { descriptor, errors } = parse(readFileSync(new URL(`../${filename}`, import.meta.url), 'utf8'), { filename });
  assert.deepEqual(errors, []);
  const scriptResult = compileScript(descriptor, { id: file });
  assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename, id: file, compilerOptions: { bindingMetadata: scriptResult.bindings } }).errors, []);
}
console.log('QA inline action guards and SFC compilation passed.');
