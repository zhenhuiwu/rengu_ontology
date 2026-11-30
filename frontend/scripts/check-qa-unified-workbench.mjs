// Actual controller/API and compiled Vue templates with controlled replies. No HTTP, model or business writes.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';
const read = file => readFileSync(new URL(`../src/${file}`, import.meta.url), 'utf8');
const transpile = source => ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const tick = async () => { for (let i = 0; i < 10; i++) { await Promise.resolve(); await vue.nextTick(); } };
const defer = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
const session = (id = 'S1', task = null) => ({ id, title: '原会话', scope: '', caliber: '', ownerId: 'U1', turns: [], head: null,
  linkedTasks: task ? [task] : [], activeTask: task, acceptedMessageIds: [], taskAvailability: { ready: true } });
const task = (state = 'running') => ({ id: 'T1', version: 4, goal: '真实合同的合成测试目标', taskType: 'goal-agent-v1', goalRevision: 1,
  readMode: 'current', relationId: null, state, steps: [], question: null, error: null, evidenceUnavailable: null,
  budget: { used: 2, limit: 24, remaining: 22, expiresAt: null }, messages: [], conclusion: null });
const reply = (body, values = {}) => ({ sessionId: 'S1', route: 'answer', operation: 'answer', clientMessageId: body.clientMessageId,
  acceptedMessageId: body.clientMessageId, head: 'S1-T1', turn: { id: 'S1-T1', kind: 'answer', question: body.message, answer: { card: 'text', text: '实际返回' } },
  answerTurn: null, task: null, clarification: null, replayed: false, ...values });
function setup({ query = {}, saved = new Map(), initialDetail } = {}) {
  const app = vue.reactive({ ontologyId: '8', workspace: { id: 8, role: 'owner', workersPaused: false }, workspaceEpoch: 1,
    workspaceLoading: false, workspaceError: '', ontologyVersion: 'v1' });
  const auth = vue.reactive({ user: { code: 'U1' } }), context = vue.reactive({ ontologyId: '8', ver: '', previewAs: '', dataPurpose: '' });
  const route = vue.reactive({ query }), calls = [], unmount = [], timers = new Map(), listeners = new Map();
  const state = { detail: initialDetail ?? session(), nextDetail: null, nextDispatch: null, request: null, task: task(), availability: { ready: true }, serverPaused: false, nextWorkspace: null };
  let nonce = 0;
  const api = {
    getWorkbenchHistory: async (page, size) => { calls.push(['history', page, size]); return { items: [], total: 0, ...state.history, page, size, taskAvailability: state.availability }; },
    deleteWorkbenchHistory: async item => {
      calls.push(['delete', item.kind, item.id]);
      if (state.deleteFailure) throw state.deleteFailure;
      if (state.nextDelete) await state.nextDelete.promise;
    },
    renameWorkbenchSession: async (id, title) => {
      calls.push(['rename', id, title]);
      if (state.renameFailure) throw state.renameFailure;
      if (state.nextRename) await state.nextRename.promise;
      return { ...session(id), title };
    },
    getWorkbenchSession: async id => { calls.push(['session', id]); return state.nextDetail?.promise ?? { ...state.detail, id }; },
    dispatchWorkbench: async body => { calls.push(['dispatch', body]); return state.nextDispatch?.promise ?? reply(body); },
    getWorkbenchRequest: async id => { calls.push(['request', id]); return state.request ?? { state: 'notaccepted', accepted: false, clientMessageId: id }; },
  };
  const tasks = { getReadTask: async id => { calls.push(['task', id]); return { ...state.task, id }; },
    confirmTaskAction: async (id, body) => { calls.push(['confirm', id, body]); if (state.confirmFail) throw Error('lost confirm response'); return state.task; },
    queryTaskAction: async (id, version) => { calls.push(['query', id, version]); return state.task; } };
  const deps = { vue: { ...vue, onBeforeUnmount: fn => unmount.push(fn) },
    'vue-router': { useRoute: () => route, useRouter: () => ({ replace: async ({ query }) => { route.query = query; } }) },
    '@/stores/app': { useAppStore: () => app }, '@/stores/auth': { useAuthStore: () => auth },
    '@/api/http': { currentApiContext: () => context, isApiError: e => typeof e?.status === 'number' },
    '@/api/workbench': api, '@/api/qaTasks': tasks, '@/api/goals': { status: async () => ({ enabled: true }) },
    './useQaSession': { errText: e => e.message ?? String(e) } };
  deps['@/api/workspaces'] = { currentWorkspace: async id => state.nextWorkspace?.promise ?? { id: Number(id), workersPaused: state.serverPaused } };
  const exports = {}, scope = vue.effectScope();
  scope.run(() => runInNewContext(transpile(read('pages/qa/useUnifiedWorkbench.ts')), { exports,
    require: key => deps[key] ?? (() => { throw Error(key); })(),
    crypto: { randomUUID: () => `nonce_${++nonce}` },
    sessionStorage: { getItem: key => saved.get(key) ?? null, setItem: (key, value) => saved.set(key, value), removeItem: key => saved.delete(key) },
    setTimeout: fn => { timers.set(1, fn); return 1; }, clearTimeout: id => timers.delete(id),
    window: { addEventListener: (name, fn) => listeners.set(name, fn), removeEventListener: name => listeners.delete(name) },
  }));
  let wb; scope.run(() => { wb = exports.useUnifiedWorkbench(); });
  return { ...wb, app, auth, context, route, calls, state, api, tasks, timers, saved, listeners, close: () => { unmount.forEach(fn => fn()); scope.stop(); } };
}
// A global search question is a context-bound draft and never an implicit POST.
const queryDraft = setup({ query:{ ontology:'8',q:'请解释这个指标的计算口径' } }); await tick();
assert.equal(queryDraft.draft.value,'请解释这个指标的计算口径');
assert.equal(queryDraft.route.query.q,undefined);
assert.equal(queryDraft.calls.some(call=>call[0]==='dispatch'),false);
queryDraft.draft.value='用户尚未发送的草稿';
queryDraft.route.query={ ...queryDraft.route.query,q:'新的全局问题' }; await tick();
assert.equal(queryDraft.draft.value,'用户尚未发送的草稿');
assert.equal(queryDraft.calls.some(call=>call[0]==='dispatch'),false); queryDraft.close();
const pendingQuery = setup({ query:{ ontology:'8',q:'等待期间的另一个问题' },saved:new Map([['rg.qa.workbench.pending.U1.8','original-request']]) }); await tick();
assert.equal(pendingQuery.draft.value,'');
assert.equal(pendingQuery.pending.value.id,'original-request');
assert.equal(pendingQuery.calls.some(call=>call[0]==='dispatch'),false); pendingQuery.close();
const selectedQuery = setup({ query:{ ontology:'8',session:'S1' } }); await tick();
selectedQuery.state.nextDetail=defer();
selectedQuery.route.query={ ontology:'8',session:'S1',q:'只属于原会话的问题' }; await tick();
assert.equal(selectedQuery.draft.value,'只属于原会话的问题');
selectedQuery.draft.value='';
selectedQuery.state.nextDetail=defer();
selectedQuery.route.query={ ontology:'8',session:'S2',q:'应当随切换丢弃的问题' }; await tick();
await selectedQuery.select(historyItemForQuery('S3')); await tick();
selectedQuery.state.nextDetail.resolve(session('S3')); await tick();
assert.equal(selectedQuery.draft.value,'');
assert.equal(selectedQuery.calls.some(call=>call[0]==='dispatch'),false); selectedQuery.close();
const changingQuery=setup(); await tick();
changingQuery.app.workspaceLoading=true;
changingQuery.route.query={ontology:'8',q:'旧本体里的问题'}; await tick();
changingQuery.app.ontologyId='9'; changingQuery.app.workspace={id:9,role:'owner',workersPaused:false}; changingQuery.context.ontologyId='9';
changingQuery.route.query={...changingQuery.route.query,ontology:'9'}; changingQuery.app.workspaceLoading=false; await tick();
assert.equal(changingQuery.draft.value,'');
assert.equal(changingQuery.calls.some(call=>call[0]==='dispatch'),false); changingQuery.close();
const incomingWorkspace=setup({query:{ontology:'9',q:'目标本体里的新问题'}}); await tick();
assert.equal(incomingWorkspace.draft.value,'');
incomingWorkspace.app.workspaceLoading=true;
incomingWorkspace.app.ontologyId='9'; incomingWorkspace.app.workspace={id:9,role:'owner',workersPaused:false}; incomingWorkspace.context.ontologyId='9';
incomingWorkspace.app.workspaceLoading=false; await tick();
assert.equal(incomingWorkspace.draft.value,'目标本体里的新问题');
assert.equal(incomingWorkspace.calls.some(call=>call[0]==='dispatch'),false); incomingWorkspace.close();
function historyItemForQuery(id) { return { kind:'session',id,title:id,taskId:null,updatedAt:'2026-11-15' }; }
// Deletion preserves the selected record on failure and fences stale context/read responses.
const historyItem = id => ({ kind: 'session', id, title: id, taskId: null, updatedAt: '2026-11-12' });
const deletingCurrent = setup({ query: { session: 'S1' } }); await tick();
deletingCurrent.rows.value = [historyItem('S1')]; deletingCurrent.total.value = 1;
deletingCurrent.requestDelete(deletingCurrent.rows.value[0]);
deletingCurrent.state.deleteFailure = Error('network failure'); await deletingCurrent.deleteHistory();
assert.equal(deletingCurrent.sessionId.value, 'S1'); assert.equal(deletingCurrent.rows.value.length, 1);
assert.match(deletingCurrent.deleteError.value, /network failure/);
deletingCurrent.state.deleteFailure = null; deletingCurrent.state.nextDelete = defer();
const removingCurrent = deletingCurrent.deleteHistory();
assert.equal(deletingCurrent.canSend.value, false);
await deletingCurrent.deleteHistory();
assert.equal(deletingCurrent.calls.filter(call => call[0] === 'delete').length, 2, 'busy deletion cannot be duplicated');
deletingCurrent.state.nextDelete.resolve(); await removingCurrent; await tick();
assert.equal(deletingCurrent.detail.value, null); assert.equal(deletingCurrent.sessionId.value, '');
assert.equal(deletingCurrent.deleteTarget.value, null); assert.equal(deletingCurrent.total.value, 0);
deletingCurrent.close();
const deletingOther = setup({ query: { session: 'S1' } }); await tick();
deletingOther.rows.value = [historyItem('S1'), historyItem('S2')]; deletingOther.total.value = 2;
deletingOther.state.history = { items: [historyItem('S1')], total: 1 };
deletingOther.draft.value = '未发送草稿'; deletingOther.requestDelete(historyItem('S2'));
await deletingOther.deleteHistory(); await tick();
assert.equal(deletingOther.sessionId.value, 'S1'); assert.equal(deletingOther.draft.value, '未发送草稿');
deletingOther.page.value = 2; await tick(); deletingOther.rows.value = [historyItem('S3')]; deletingOther.total.value = 11;
deletingOther.requestDelete(historyItem('S3')); await deletingOther.deleteHistory(); await tick();
assert.equal(deletingOther.page.value, 1, 'deleting the last item of a page returns to a valid page');
deletingOther.rows.value = [historyItem('S4')]; deletingOther.requestDelete(historyItem('S4'));
deletingOther.state.nextDelete = defer(); const staleDelete = deletingOther.deleteHistory();
deletingOther.app.workspaceEpoch++; await tick();
deletingOther.state.nextDelete.resolve(); await staleDelete;
assert.equal(deletingOther.deleteTarget.value, null); assert.equal(deletingOther.deleting.value, false);
deletingOther.close();

const resizedHistory = setup(); await tick();
resizedHistory.state.history = { items: [], total: 100 };
resizedHistory.page.value = 9; await tick();
resizedHistory.pageSize.value = 24; await tick();
assert.deepEqual(resizedHistory.calls.filter(call => call[0] === 'history').at(-1), ['history', 4, 24]);
resizedHistory.pageSize.value = 10; await tick();
assert.equal(resizedHistory.page.value, 9, 'resizing back keeps the original history position');
resizedHistory.close();

const renamingSession = setup({ query: { session: 'S1' } }); await tick();
renamingSession.rows.value = [historyItem('S1')]; renamingSession.draft.value = '保留草稿';
renamingSession.requestRename(historyItem('S1')); renamingSession.renameTitle.value = '新会话标题';
renamingSession.state.renameFailure = Error('save unavailable'); await renamingSession.renameHistory();
assert.equal(renamingSession.detail.value.title, '原会话'); assert.ok(renamingSession.renameError.value);
renamingSession.state.renameFailure = null;
renamingSession.state.nextDetail = defer(); const renameOldRead = renamingSession.loadDetail();
await renamingSession.renameHistory();
renamingSession.state.nextDetail.resolve(session('S1')); await renameOldRead;
assert.equal(renamingSession.detail.value.title, '新会话标题', 'late GET cannot restore the old title');
assert.equal(renamingSession.rows.value[0].title, '新会话标题');
assert.equal(renamingSession.draft.value, '保留草稿'); assert.equal(renamingSession.loading.value, false);
renamingSession.requestRename({ ...historyItem('T1'), kind: 'tasklegacy' });
assert.equal(renamingSession.renameTarget.value, null, 'task goal changes use the task revision workflow');
renamingSession.requestRename(historyItem('S1')); renamingSession.renameTitle.value = '再次改名';
renamingSession.state.nextRename = defer(); const staleRename = renamingSession.renameHistory();
renamingSession.app.workspaceEpoch++; await tick();
renamingSession.state.nextRename.resolve(); await staleRename;
assert.equal(renamingSession.renameTarget.value, null); assert.equal(renamingSession.renaming.value, false);
renamingSession.close();

// Runtime pause status is live metadata, not an immutable login/session snapshot.
const workspaceSync = setup({ query: { session: 'S1' } }); await tick();
workspaceSync.app.workspace.workersPaused = true;
workspaceSync.draft.value = '尚未发送的实际需求';
workspaceSync.pending.value = { id: 'original-nonce' };
await workspaceSync.loadHistory(); await tick();
assert.equal(workspaceSync.paused.value, false, 'refresh clears stale paused state when the backend is enabled');
assert.equal(workspaceSync.draft.value, '尚未发送的实际需求');
assert.equal(workspaceSync.pending.value.id, 'original-nonce');
assert.equal(workspaceSync.sessionId.value, 'S1');
workspaceSync.state.serverPaused = true;
workspaceSync.listeners.get('focus')(); await tick();
assert.equal(workspaceSync.paused.value, true, 'returning to the window detects a real pause');
workspaceSync.state.nextWorkspace = defer();
const staleStatus = workspaceSync.refreshWorkspaceState();
workspaceSync.app.workspace = { ...workspaceSync.app.workspace, workersPaused: false };
workspaceSync.state.nextWorkspace.resolve({ id: 8, workersPaused: true }); await staleStatus;
assert.equal(workspaceSync.paused.value, false, 'late status response cannot reverse a newer local update');
workspaceSync.state.nextWorkspace = defer();
const failedStatus = workspaceSync.refreshWorkspaceState();
workspaceSync.state.nextWorkspace.reject(Error('network unavailable')); await failedStatus;
assert.equal(workspaceSync.paused.value, false, 'network failure does not fabricate a pause');
assert.match(workspaceSync.workspaceStateError.value, /无法同步/);
workspaceSync.state.nextWorkspace = null;
workspaceSync.state.serverPaused = false;
await workspaceSync.refreshWorkspaceState();
assert.equal(workspaceSync.workspaceStateError.value, '');
assert.equal(workspaceSync.calls.some(call => call[0] === 'dispatch'), false, 'status refresh never sends a business request');
workspaceSync.close(); assert.equal(workspaceSync.listeners.size, 0);

// A failed selected-record GET must never turn a continuation into an unrelated first message.
const missingSession = setup(); await tick();
missingSession.api.getWorkbenchSession = async () => { throw Error('selected session unavailable'); };
missingSession.route.query = { session: 'MISSING' }; await tick(); missingSession.draft.value = '保留给原会话的问题';
assert.equal(missingSession.detail.value, null); assert.ok(missingSession.detailError.value);
assert.equal(missingSession.canSend.value, false, 'a selected session without its matching detail must block send');
await missingSession.submit(); assert.equal(missingSession.calls.some(call => call[0] === 'dispatch'), false);
assert.equal(missingSession.draft.value, '保留给原会话的问题');
missingSession.api.getWorkbenchSession = async id => session(id); await missingSession.loadDetail();
assert.equal(missingSession.canSend.value, true); assert.equal(missingSession.draft.value, '保留给原会话的问题');
assert.equal(missingSession.calls.some(call => call[0] === 'dispatch'), false, 'GET recovery never resends the preserved draft'); missingSession.close();

const missingLegacy = setup(); await tick();
missingLegacy.tasks.getReadTask = async () => { throw Error('original task unavailable'); };
missingLegacy.route.query = { qaMode: 'task', task: 'ORIGINAL' }; await tick(); missingLegacy.draft.value = '继续原任务';
assert.equal(missingLegacy.task.value, null); assert.equal(missingLegacy.canSend.value, false, 'a failed legacy task GET cannot silently enable sessionless creation');
await missingLegacy.submit(); assert.equal(missingLegacy.calls.some(call => call[0] === 'dispatch'), false);
assert.equal(missingLegacy.draft.value, '继续原任务');
missingLegacy.tasks.getReadTask = async id => ({ ...task(), id }); await missingLegacy.loadDetail();
assert.equal(missingLegacy.canSend.value, true); assert.equal(missingLegacy.draft.value, '继续原任务'); missingLegacy.close();

const missingLinked = setup(); await tick(); missingLinked.state.detail = { ...session('S1', task()), linkedTasks: [task(), { id: 'EARLIER' }] };
missingLinked.tasks.getReadTask = async () => { throw Error('selected earlier task unavailable'); };
missingLinked.route.query = { session: 'S1', task: 'EARLIER' }; await tick(); missingLinked.draft.value = '继续选中的历史目标';
assert.equal(missingLinked.detail.value.id, 'S1'); assert.equal(missingLinked.task.value.id, 'T1');
assert.equal(missingLinked.canSend.value, false, 'a failed explicit linked-task GET cannot fall through to another active task');
await missingLinked.submit(); assert.equal(missingLinked.calls.some(call => call[0] === 'dispatch'), false); missingLinked.close();
// Transient GET/POST failures must not strand an independently running task.
const pollRecovery = setup(); await tick();
pollRecovery.state.detail = session('S1', task());
pollRecovery.route.query = { session: 'S1' }; await tick();
pollRecovery.draft.value = '尚未发送的草稿';
pollRecovery.state.nextDetail = defer();
const failedPoll = pollRecovery.timers.get(1); pollRecovery.timers.clear(); failedPoll();
pollRecovery.state.nextDetail.reject(Error('temporary network failure')); await tick();
assert.ok(pollRecovery.timers.size, 'transient poll failure schedules another read');
pollRecovery.state.nextDetail = null;
pollRecovery.state.detail = session('S1', task('completed'));
const recoveredPoll = pollRecovery.timers.get(1); pollRecovery.timers.clear(); recoveredPoll(); await tick();
assert.equal(pollRecovery.task.value.state, 'completed');
assert.equal(pollRecovery.timers.size, 0, 'terminal tasks stop polling');
assert.equal(pollRecovery.draft.value, '尚未发送的草稿');
assert.equal(pollRecovery.calls.some(call => call[0] === 'dispatch'), false);
pollRecovery.close();

const deniedPoll = setup(); await tick();
deniedPoll.state.detail = session('S1', task());
deniedPoll.route.query = { session: 'S1' }; await tick();
deniedPoll.api.getWorkbenchSession = async () => { throw { status: 403, message: 'permission revoked' }; };
await deniedPoll.loadDetail(true);
assert.equal(deniedPoll.timers.size, 0, 'permission denial stops automatic reads');
assert.ok(deniedPoll.detailError.value);
deniedPoll.close();

const overlappingReads = setup(); await tick();
overlappingReads.state.detail = session('S1', task());
overlappingReads.route.query = { session: 'S1' }; await tick();
const manualRead = defer(), quietRead = defer(); let reads = 0;
overlappingReads.api.getWorkbenchSession = () => (++reads === 1 ? manualRead.promise : quietRead.promise);
const manualLoading = overlappingReads.loadDetail();
const quietLoading = overlappingReads.loadDetail(true);
quietRead.resolve(session('S1', task('completed'))); await quietLoading;
assert.equal(overlappingReads.loading.value, false, 'latest quiet read releases manual loading state');
manualRead.resolve(session('S1', task())); await manualLoading;
assert.equal(overlappingReads.task.value.state, 'completed', 'late manual response cannot overwrite latest state');
assert.equal(overlappingReads.canSend.value, true);
overlappingReads.close();

const rejectedMessage = setup(); await tick();
rejectedMessage.state.detail = session('S1', task());
rejectedMessage.route.query = { session: 'S1' }; await tick();
rejectedMessage.draft.value = '当前任务的追问';
rejectedMessage.api.dispatchWorkbench = async () => { throw { status: 422, message: '输入需要修正' }; };
await rejectedMessage.submit();
assert.equal(rejectedMessage.pending.value, null);
assert.ok(rejectedMessage.timers.size, 'rejected message does not stop the running task polling');
assert.equal(rejectedMessage.draft.value, '当前任务的追问');
rejectedMessage.close();

const first = setup(); await tick();
assert.equal(first.canSend.value, true, 'an empty conversation accepts its first natural-language message without a preliminary POST or form');
assert.equal('examples' in first, false);
assert.doesNotMatch(read('pages/qa/components/QaUnifiedWorkbench.vue'), /unified-examples|chooseExample/);
assert.doesNotMatch(read('pages/qa/useUnifiedWorkbench.ts'), /loadExamples|getWorkbenchExamples/);
assert.equal(first.calls.some(call => call[0] === 'dispatch'), false);
first.draft.value = '先了解这个对象'; first.state.nextDispatch = defer(); const sending = first.submit();
const body = first.calls.find(call => call[0] === 'dispatch')[1];
assert.equal(body.sessionId, undefined); assert.equal(body.taskType, undefined); assert.equal(body.allowActions, undefined);
assert.equal(first.busy.value, true); first.draft.value = '处理期间保留的新草稿';
first.state.nextDispatch.resolve(reply(body)); await sending; await tick();
assert.equal(first.route.query.session, 'S1'); assert.equal(first.detail.value.id, 'S1');
assert.equal(first.draft.value, '处理期间保留的新草稿');
assert.equal(first.calls.filter(call => call[0] === 'dispatch').length, 1, 'one dispatch does not call the old QA POST');
first.close();

const unknown = setup(); await tick(); unknown.draft.value = '原问题不自动重发'; unknown.state.nextDispatch = defer();
const lost = unknown.submit(); const original = unknown.calls.at(-1)[1];
unknown.state.nextDispatch.reject({ status: 500, code: 'INTERNAL_ERROR', message: 'backend failed' }); await lost; await tick();
assert.equal(unknown.pending.value.id, original.clientMessageId); assert.equal(unknown.draft.value, original.message);
await unknown.submit(); assert.equal(unknown.calls.filter(call => call[0] === 'dispatch').length, 1);
await unknown.recover(); assert.equal(unknown.pending.value.notaccepted, true);
assert.equal(unknown.calls.filter(call => call[0] === 'dispatch').length, 1, 'notaccepted never auto-resubmits');
unknown.state.nextDispatch = null; await unknown.retryPending(); await tick();
assert.equal(unknown.calls.filter(call => call[0] === 'dispatch').length, 2);
assert.equal(unknown.calls.filter(call => call[0] === 'dispatch')[1][1].clientMessageId, original.clientMessageId, 'explicit retry retains original nonce and body');
assert.equal(unknown.pending.value, null); unknown.close();

// Reproduce a committed model-budget charge followed by rollback of the dispatch transaction.
const charged = setup({ query: { session: 'S1' } }); await tick();
charged.state.detail = { ...session('S1', { ...task('waiting_input'), readOnlyConstraint: true,
  question: { id: 'Q-charge', field: 'text', text: '补充范围', options: ['平台'] } }), head: 'ORIGINAL-HEAD' };
await charged.loadDetail(); charged.draft.value = '平台'; let failAfterCharge = true;
charged.api.dispatchWorkbench = async body => {
  charged.calls.push(['dispatch', body]);
  if (body.expectedTaskVersion !== charged.state.detail.activeTask.version) throw { status: 409, code: 'VERSION_CONFLICT', message: '旧版本' };
  if (failAfterCharge) {
    failAfterCharge = false; const previous = charged.state.detail.activeTask;
    charged.state.detail = { ...charged.state.detail, activeTask: { ...previous, version: previous.version + 1,
      budget: { ...previous.budget, modelUsed: 1, modelRemaining: 11 }, updatedAt: '2026-11-11T10:00:00Z' } };
    throw { status: 500, code: 'INTERNAL_ERROR', message: '模型扣费已提交，主请求事务已回滚' };
  }
  return reply(body, { route: 'task', operation: 'supplement', task: charged.state.detail.activeTask });
};
await charged.chooseCandidate({ label: '平台', taskId: 'T1', expectedTaskVersion: 4, questionId: 'Q-charge' });
const chargedOriginal = charged.calls.filter(call => call[0] === 'dispatch')[0][1];
assert.equal(charged.pending.value.id, chargedOriginal.clientMessageId); await charged.recover();
assert.equal(charged.task.value.version, 5, 'settled notaccepted must GET the original task after the independent budget charge');
assert.equal(charged.pending.value.body.expectedTaskVersion, 5, 'only an unchanged semantic snapshot may rebind the latest optimistic version');
assert.equal(charged.calls.filter(call => call[0] === 'dispatch').length, 1, 'recovery must never automatically POST');
await charged.retryPending(); await tick();
const chargedRetry = charged.calls.filter(call => call[0] === 'dispatch')[1][1];
assert.equal(chargedRetry.clientMessageId, chargedOriginal.clientMessageId); assert.equal(chargedRetry.message, chargedOriginal.message);
assert.equal(chargedRetry.expectedHead, 'ORIGINAL-HEAD'); assert.equal(chargedRetry.questionId, 'Q-charge');
assert.equal(chargedOriginal.expectedTaskVersion, 4); assert.equal(chargedRetry.expectedTaskVersion, 5);
assert.equal(charged.pending.value, null, 'explicit same-key retry must escape the old-version 409 loop after budget-only changes'); charged.close();

const lookupFailure = setup({ query: { session: 'S1' } }); await tick();
lookupFailure.state.detail = session('S1', task()); await lookupFailure.loadDetail(); lookupFailure.draft.value = '原消息';
lookupFailure.state.nextDispatch = defer(); const pendingLookup = lookupFailure.submit();
lookupFailure.state.nextDispatch.reject({ status: 500, message: 'unknown' }); await pendingLookup; await lookupFailure.recover();
assert.equal(lookupFailure.canRetry.value, true); lookupFailure.state.nextDispatch = null;
lookupFailure.api.getWorkbenchRequest = async () => { throw { status: 0, message: '本次原请求核对失败' }; };
await lookupFailure.retryPending(); assert.equal(lookupFailure.calls.filter(call => call[0] === 'dispatch').length, 1, 'a failed latest settled lookup cannot reuse the earlier retry-ready flag');
assert.equal(lookupFailure.canRetry.value, false); assert.match(lookupFailure.error.value, /本次原请求核对失败/);
lookupFailure.releaseUnaccepted(); assert.ok(lookupFailure.pending.value, 'a failed latest lookup cannot leave an old notaccepted flag that permits abandoning an uncertain request'); lookupFailure.close();

for (const [changed, mutate] of [
  ['session head', detail => ({ ...detail, head: 'NEW-HEAD' })],
  ['session scope', detail => ({ ...detail, scope: '新的范围' })],
  ['conversation readonly', detail => ({ ...detail, conversationReadOnly: true })],
  ['task identity', detail => ({ ...detail, activeTask: { ...detail.activeTask, id: 'OTHER-TASK' } })],
  ['goal', detail => ({ ...detail, activeTask: { ...detail.activeTask, goal: '已修改的目标' } })],
  ['goal revision', detail => ({ ...detail, activeTask: { ...detail.activeTask, goalRevision: 2 } })],
  ['question', detail => ({ ...detail, activeTask: { ...detail.activeTask, question: { id: 'NEW-Q', field: 'text', text: '新问题' } } })],
  ['state', detail => ({ ...detail, activeTask: { ...detail.activeTask, state: 'completed' } })],
  ['readonly constraint', detail => ({ ...detail, activeTask: { ...detail.activeTask, readOnlyConstraint: false } })],
  ['step progress', detail => ({ ...detail, activeTask: { ...detail.activeTask, steps: [{ id: 's1', state: 'completed', result: { text: '新证据' } }] } })],
  ['original action run', detail => ({ ...detail, activeTask: { ...detail.activeTask, actionRun: { runId: 'ACT-original', status: '结果未知' } } })],
  ['evidence access', detail => ({ ...detail, activeTask: { ...detail.activeTask, evidenceUnavailable: '当前证据不可用' } })],
]) {
  const guarded = setup({ query: { session: 'S1' } }); await tick();
  guarded.state.detail = { ...session('S1', { ...task('waiting_input'), readOnlyConstraint: true,
    question: { id: 'ORIGINAL-Q', field: 'text', text: '原问题' } }), head: 'ORIGINAL-HEAD' };
  await guarded.loadDetail(); guarded.draft.value = '原始回答'; guarded.state.nextDispatch = defer();
  const failed = guarded.submit(); guarded.state.nextDispatch.reject({ status: 500, message: 'response unknown' }); await failed;
  guarded.draft.value = '工作期间另写的新草稿';
  guarded.state.detail = mutate({ ...guarded.state.detail, activeTask: { ...guarded.state.detail.activeTask, version: 5 } });
  await guarded.recover(); assert.equal(guarded.canRetry.value, false, `${changed} prevents rebinding the old intent`);
  assert.equal(guarded.pending.value.body.expectedTaskVersion, 4); assert.match(guarded.error.value, /原请求未接收.*核对最新进展/);
  await guarded.retryPending(); assert.equal(guarded.calls.filter(call => call[0] === 'dispatch').length, 1, `${changed} never repeats POST`);
  assert.equal(guarded.draft.value, '工作期间另写的新草稿'); guarded.releaseUnaccepted(); assert.equal(guarded.pending.value, null);
  assert.equal(guarded.draft.value, '工作期间另写的新草稿'); guarded.close();
}

const failedRecovery = setup({ query: { session: 'S1' } }); await tick();
failedRecovery.state.detail = session('S1', task()); await failedRecovery.loadDetail();
failedRecovery.draft.value = '保留失败时的问题'; failedRecovery.state.nextDispatch = defer(); const recoveringFailure = failedRecovery.submit();
failedRecovery.state.nextDispatch.reject({ status: 500, message: 'unknown' }); await recoveringFailure;
failedRecovery.api.getWorkbenchSession = async () => { throw { status: 403, message: '真实权限错误' }; };
await failedRecovery.recover(); assert.equal(failedRecovery.canRetry.value, false); assert.match(failedRecovery.detailError.value, /真实权限错误/);
await failedRecovery.retryPending(); assert.equal(failedRecovery.calls.filter(call => call[0] === 'dispatch').length, 1);
assert.equal(failedRecovery.draft.value, '保留失败时的问题'); failedRecovery.close();

const reload = setup({ saved: new Map([['rg.qa.workbench.pending.U1.8', 'recover_nonce']]) });
reload.state.request = { ...reply({ clientMessageId: 'recover_nonce', message: 'saved' }), state: 'accepted', accepted: true };
await tick(); if (reload.pending.value) await reload.recover(); await tick();
assert.equal(reload.route.query.session, 'S1'); assert.equal(reload.calls.some(call => call[0] === 'dispatch'), false, 'refresh uses only GET recovery'); reload.close();

const stale = setup({ query: { ontology: '8', session: 'S1' } }); await tick();
stale.state.nextDispatch = defer(); stale.draft.value = '旧本体的消息'; const oldSend = stale.submit();
const oldBody = stale.calls.find(call => call[0] === 'dispatch')[1];
stale.context.ontologyId = '9'; stale.app.ontologyId = '9'; stale.app.workspace = { id: 9, role: 'owner', workersPaused: false };
assert.equal(stale.available.value, false, 'the previous route ontology is fenced before navigation completes');
stale.state.nextDispatch.resolve(reply(oldBody, { sessionId: 'OLD' })); await oldSend; await tick();
assert.equal(stale.detail.value, null); assert.notEqual(stale.route.query.session, 'OLD'); assert.equal(stale.draft.value, ''); stale.close();

const active = setup({ query: { session: 'S1' } }); await tick();
active.rows.value = [{ kind: 'session', id: 'S1', title: '当前', state: 'queued' }, { kind: 'session', id: 'S2', title: '另一对话', state: 'queued' }];
active.state.detail = { ...session('S1', task()), head: 'HEAD1' }; await active.loadDetail();
assert.equal(active.rows.value[0].state, 'running'); assert.equal(active.rows.value[1].state, 'queued', 'detail GET only updates the existing current history row');
active.draft.value = '暂停这项任务'; active.state.nextDispatch = defer(); const command = active.submit();
const commandBody = active.calls.filter(call => call[0] === 'dispatch').at(-1)[1];
assert.equal(commandBody.message, '暂停这项任务'); assert.equal(commandBody.taskId, 'T1'); assert.equal(commandBody.expectedTaskVersion, 4); assert.equal(commandBody.expectedHead, 'HEAD1');
assert.equal(commandBody.operation, undefined, 'the frontend does not guess an operation from words');
active.state.detail = session('S1', { ...task('paused'), version: 5 });
active.state.nextDispatch.resolve(reply(commandBody, { route: 'task', operation: 'pause', task: active.state.detail.activeTask })); await command; await tick();
assert.equal(active.task.value.state, 'paused'); assert.equal(active.timers.size, 0);
active.state.detail = session('S1', { ...task(), version: 6 }); await active.loadDetail();
active.draft.value = '后台推进时保留草稿'; active.state.detail = session('S1', { ...task('completed'), version: 7 });
await active.timers.get(1)(); await tick(); assert.equal(active.draft.value, '后台推进时保留草稿'); assert.equal(active.task.value.state, 'completed');
active.state.availability = { ready: false, message: '请审核0068-0070' }; await active.loadHistory();
assert.equal(active.canSend.value, true, 'task readiness does not disable ordinary answers');
active.error.value = '原业务错误'; active.state.availability = { ready: true }; await active.loadHistory();
assert.equal(active.taskAvailability.value.ready, true); assert.equal(active.error.value, '原业务错误', 'a GET readiness probe never clears unrelated errors'); active.close();

// The mode selector belongs to the next message; an explicit account/workspace preference survives task reads.
const modePreferenceKey = 'rg.qa.workbench.mode.U1.8';
const modeRestore = setup({ query: { session: 'S1' }, initialDetail: session('S1', { ...task(), goalRuntime: { mode: 'auto', deliverable: 'business' } }) });
await tick(); assert.equal(modeRestore.goalMode.value, 'auto', 'without a preference, opening an automatic business task restores its mode');
modeRestore.goalMode.value = 'plan'; await tick();
assert.equal(modeRestore.saved.get(modePreferenceKey), 'plan');
modeRestore.state.detail = session('S1', { ...task(), version: 5, goalRuntime: { mode: 'auto' } });
await modeRestore.loadDetail(true);
assert.equal(modeRestore.goalMode.value, 'plan', 'a poll of the same task cannot override a user-selected mode');
modeRestore.state.detail = session('S1', { ...task(), id: 'T2', goalRuntime: { mode: 'auto' } });
await modeRestore.loadDetail(true);
assert.equal(modeRestore.goalMode.value, 'plan', 'a newly active task also preserves the explicit next-message preference');
assert.equal(modeRestore.task.value.goalRuntime.mode, 'auto', 'the menu preference never changes the in-flight task mode');
modeRestore.close();

const approvalRestore = setup({ query: { session: 'S1' }, initialDetail: session('S1', {
  ...task(), goalRuntime: { mode: 'auto', authorization: 'approved_plan', deliverable: 'business' },
}) });
await tick(); assert.equal(approvalRestore.goalMode.value, 'plan', 'without a preference, an approved plan restores approval mode');
approvalRestore.close();
const legacyOfficeMode = setup({ query: { session: 'S1' }, initialDetail: session('S1', { ...task(), officeGoal: { mode: 'auto' } }) });
await tick(); assert.equal(legacyOfficeMode.goalMode.value, 'auto', 'without a preference, historical office tasks restore their recorded mode');
legacyOfficeMode.close();

const savedMode = new Map([[modePreferenceKey, 'auto']]);
const reportMode = setup({ query: { session: 'S1' }, saved: savedMode, initialDetail: session('S1', {
  ...task(), readOnlyConstraint: '本事项只查询和计算', goalRuntime: { mode: 'plan', deliverable: 'report' },
}) });
await tick(); assert.equal(reportMode.goalMode.value, 'auto', 'reloading a read-only report preserves the stored Auto preference');
reportMode.state.detail = session('S1', { ...task(), id: 'REPORT2', goalRuntime: { mode: 'plan', deliverable: 'report' } });
await reportMode.loadDetail(true);
assert.equal(reportMode.goalMode.value, 'auto', 'a new read-only report cannot turn the next message into approval mode');
assert.deepEqual([...savedMode.entries()], [[modePreferenceKey, 'auto']], 'mode storage contains only the scoped enum preference');
reportMode.close();
const reloadedMode = setup({ query: { session: 'S1' }, saved: savedMode });
await tick(); assert.equal(reloadedMode.goalMode.value, 'auto', 'the preference survives a fresh controller without any active task');
reloadedMode.close();
const noPreferenceReport = setup({ query: { session: 'S1' }, initialDetail: session('S1', {
  ...task(), goalRuntime: { mode: 'auto', deliverable: 'report' },
}) });
await tick(); assert.equal(noPreferenceReport.goalMode.value, 'plan', 'a report supplies no execution preference for a new user context');
noPreferenceReport.close();

const ordinaryMode = setup({ query: { session: 'S1' } }); await tick();
assert.equal(ordinaryMode.goalMode.value, 'plan', 'a new ordinary conversation starts in approval mode');
ordinaryMode.draft.value = '解释当前业务概念'; await ordinaryMode.submit();
assert.equal(ordinaryMode.calls.filter(call => call[0] === 'dispatch').at(-1)[1].goalMode, 'plan');
ordinaryMode.selectGoalMode('auto'); ordinaryMode.draft.value = '继续解释另一个概念'; await ordinaryMode.submit();
assert.equal(ordinaryMode.calls.filter(call => call[0] === 'dispatch').at(-1)[1].goalMode, 'auto');
assert.equal(ordinaryMode.calls.filter(call => call[0] === 'dispatch').at(-1)[1].revisionMode, undefined, 'choosing a mode without an active task sets only the next-message preference');
assert.equal(ordinaryMode.goalMode.value, 'auto', 'an ordinary answer keeps the selected mode for the next message');
ordinaryMode.route.query = { session: 'S2' }; await tick();
assert.equal(ordinaryMode.goalMode.value, 'auto', 'an ordinary conversation has no task mode to override the current selection');
ordinaryMode.app.workspaceEpoch++; await tick();
assert.equal(ordinaryMode.goalMode.value, 'auto', 'refreshing the same workspace retains its saved preference');
ordinaryMode.app.ontologyId = '9'; ordinaryMode.app.workspace = { id: 9, role: 'owner', workersPaused: false };
ordinaryMode.context.ontologyId = '9'; ordinaryMode.app.workspaceEpoch++; await tick();
assert.equal(ordinaryMode.goalMode.value, 'plan', 'a different ontology does not inherit the previous ontology Auto preference');
assert.equal(ordinaryMode.saved.get(modePreferenceKey), 'auto');
ordinaryMode.app.ontologyId = '8'; ordinaryMode.app.workspace = { id: 8, role: 'owner', workersPaused: false };
ordinaryMode.context.ontologyId = '8'; ordinaryMode.app.workspaceEpoch++; await tick();
assert.equal(ordinaryMode.goalMode.value, 'auto', 'returning to the original ontology restores its own preference');
ordinaryMode.auth.user = { code: 'U2' }; await tick();
assert.equal(ordinaryMode.goalMode.value, 'plan', 'another account has its own preference in the same ontology');
ordinaryMode.close();

let modeStorageWrites = 0;
const unavailableModeStorage = setup({ saved: { get() { throw Error('storage unavailable'); }, set() { modeStorageWrites++; }, delete() {} } });
await tick(); unavailableModeStorage.goalMode.value = 'auto'; await tick();
unavailableModeStorage.draft.value = '存储恢复前保留的消息'; await unavailableModeStorage.submit();
assert.equal(unavailableModeStorage.canSend.value, false);
assert.equal(unavailableModeStorage.calls.some(call => call[0] === 'dispatch'), false, 'mode preferences cannot bypass the request-recovery storage readiness guard');
assert.equal(modeStorageWrites, 0);
unavailableModeStorage.close();

// Only an explicit menu click can request a mode revision for an existing task.
const revisionMode = setup({ query: { session: 'S1' }, saved: new Map([[modePreferenceKey, 'auto']]),
  initialDetail: session('S1', { ...task('waiting_input'), goalRuntime: { mode: 'plan', deliverable: 'business' } }) });
const lastDispatch = flow => flow.calls.filter(call => call[0] === 'dispatch').at(-1)[1];
await tick(); revisionMode.draft.value = '查询已有进展'; await revisionMode.submit();
assert.equal(lastDispatch(revisionMode).goalMode, 'auto');
assert.equal(lastDispatch(revisionMode).revisionMode, undefined, 'restoring an Auto preference cannot authorize a task mode change');
revisionMode.goalMode.value = 'plan'; await tick();
revisionMode.draft.value = '补充一条说明'; await revisionMode.submit();
assert.equal(lastDispatch(revisionMode).goalMode, 'plan');
assert.equal(lastDispatch(revisionMode).revisionMode, undefined, 'ordinary preference assignment is not an explicit task authorization');
revisionMode.selectGoalMode('plan');
revisionMode.draft.value = '本事项继续使用审批模式'; await revisionMode.submit();
assert.equal(lastDispatch(revisionMode).revisionMode, 'plan', 'clicking the already selected mode still carries the explicit revision signal');
revisionMode.draft.value = '再查询一次进展'; await revisionMode.submit();
assert.equal(lastDispatch(revisionMode).revisionMode, undefined, 'accepted authorization applies to one message only');
revisionMode.selectGoalMode('auto');
revisionMode.state.detail = session('S2', { ...task('waiting_input'), id: 'T2', goalRuntime: { mode: 'plan' } });
revisionMode.route.query = { session: 'S2' }; await tick();
revisionMode.draft.value = '继续另一条会话'; await revisionMode.submit();
assert.equal(lastDispatch(revisionMode).revisionMode, undefined, 'switching the source conversation clears an unsent mode revision');
revisionMode.selectGoalMode('auto'); revisionMode.app.workspaceEpoch++; await tick();
revisionMode.draft.value = '重新进入当前本体后查询'; await revisionMode.submit();
assert.equal(lastDispatch(revisionMode).revisionMode, undefined, 'workspace context refresh clears an unsent task revision');
revisionMode.close();

const blockedModeClick = setup({ query: { session: 'S1' }, initialDetail: session('S1', { ...task('waiting_input'), goalRuntime: { mode: 'plan' } }) });
await tick(); blockedModeClick.busy.value = true; blockedModeClick.selectGoalMode('auto');
assert.equal(blockedModeClick.goalMode.value, 'plan');
blockedModeClick.busy.value = false; blockedModeClick.draft.value = '忙碌结束后正常查询'; await blockedModeClick.submit();
assert.equal(lastDispatch(blockedModeClick).revisionMode, undefined, 'a click suppressed while busy cannot leave authorization behind');
blockedModeClick.pending.value = { id: 'original-request' }; blockedModeClick.selectGoalMode('auto');
assert.equal(blockedModeClick.goalMode.value, 'plan');
blockedModeClick.pending.value = null; blockedModeClick.draft.value = '核对请求后正常查询'; await blockedModeClick.submit();
assert.equal(lastDispatch(blockedModeClick).revisionMode, undefined, 'a click suppressed while a request is pending cannot leave authorization behind');
blockedModeClick.close();

const retryMode = setup({ query: { session: 'S1' }, initialDetail: session('S1', { ...task('waiting_input'), goalRuntime: { mode: 'plan' } }) });
await tick(); retryMode.selectGoalMode('auto'); retryMode.draft.value = '明确将本事项改为自动处理';
retryMode.state.nextDispatch = defer(); const lostModeReply = retryMode.submit();
const originalModeBody = lastDispatch(retryMode);
retryMode.state.nextDispatch.reject(Error('lost mode response')); await lostModeReply;
assert.equal(retryMode.pending.value.body.revisionMode, 'auto');
retryMode.goalMode.value = 'plan'; await tick();
retryMode.selectGoalMode('plan');
await retryMode.recover(); assert.equal(retryMode.canRetry.value, true);
retryMode.state.nextDispatch = null; await retryMode.retryPending();
assert.deepEqual(JSON.parse(JSON.stringify(lastDispatch(retryMode))), JSON.parse(JSON.stringify(originalModeBody)), 'an explicit retry preserves the original body, mode authorization and opaque key');
retryMode.draft.value = '继续查询刚才的结果'; await retryMode.submit();
assert.equal(lastDispatch(retryMode).goalMode, 'plan');
assert.equal(lastDispatch(retryMode).revisionMode, undefined, 'settling a retried authorization clears it before the next message');
retryMode.close();

const nextGoal = setup({ query: { session: 'S1', task: 'T1' } }); await tick();
nextGoal.state.detail = session('S1', task()); await nextGoal.loadDetail(); nextGoal.draft.value = '明确建立新的独立目标';
nextGoal.state.nextDispatch = defer(); const starting = nextGoal.submit(); const startingBody = nextGoal.calls.find(call => call[0] === 'dispatch')[1];
nextGoal.state.detail = session('S1', { ...task(), id: 'T2' });
nextGoal.state.nextDispatch.resolve(reply(startingBody, { route: 'task', operation: 'start_task', task: nextGoal.state.detail.activeTask }));
await starting; await tick(); assert.equal(nextGoal.route.query.task, undefined); assert.equal(nextGoal.task.value.id, 'T2', 'a backend-created new task cannot remain hidden behind the selected earlier task'); nextGoal.close();

const legacy = setup({ query: { qaMode: 'task', task: 'OLD' } }); legacy.state.task = { ...task(), conversationId: 'ORIGINAL' }; await tick();
await legacy.loadDetail(); await tick(); assert.equal(legacy.route.query.session, 'ORIGINAL');
assert.equal(legacy.calls.some(call => call[0] === 'dispatch'), false, 'legacy deep links restore the original session with GET'); legacy.close();

const confirm = setup({ query: { session: 'S1' } }); await tick();
confirm.state.detail = session('S1', { ...task('waiting_confirmation'), pendingAction: { proposalId: 'P1', digest: 'DIGEST' } }); await confirm.loadDetail();
confirm.state.confirmFail = true; await confirm.taskAction('confirm', { expectedVersion: 4, proposalId: 'P1', digest: 'DIGEST' });
await confirm.taskAction('confirm', { expectedVersion: 4, proposalId: 'P1', digest: 'DIGEST' });
assert.equal(confirm.calls.filter(call => call[0] === 'confirm').length, 1, 'uncertain confirmation can only reload original task/run');
confirm.state.detail = session('S1', { ...task('unknown'), pendingAction: null, actionRun: { runId: 'ACT-original', status: '结果未知' } }); await confirm.loadDetail();
assert.equal(confirm.uncertainAction.value, ''); assert.equal(confirm.task.value.actionRun.runId, 'ACT-original'); confirm.close();

const reordered = setup({ query: { session: 'S1' } }); await tick(); const held = defer(); reordered.state.nextDetail = held;
const oldRead = reordered.loadDetail(); reordered.route.query = { session: 'S2' }; reordered.state.nextDetail = null;
await reordered.loadDetail(); held.resolve(session('S1', task())); await oldRead; await tick();
assert.equal(reordered.detail.value.id, 'S2', 'an earlier session response cannot overwrite the selected conversation');
reordered.app.workspaceLoading = true; assert.equal(reordered.detail.value, null); assert.equal(reordered.canSend.value, false); reordered.close();

// New API forwarding uses the exact dispatch envelope and explicit ontology/purpose context.
const apiCalls = [], apiExports = {}, requestOptions = () => ({ headers: { 'X-Ontology-Id': '8', 'X-Data-Purpose': 'scope-test' }, readonlyParams: false, query: { ver: '', previewAs: '' } });
runInNewContext(transpile(read('api/workbench.ts')), { exports: apiExports, require: key => key === './qa' ? { qaRequestOptions: requestOptions,
  deleteSession: async (id, opts) => { apiCalls.push({ module: 'qa', method: 'DELETE', id, opts }); },
  patchSession: async (id, body, opts) => { apiCalls.push({ module: 'qa', method: 'PATCH', id, body, opts }); } } : key === './http' ? {
  apiClient: module => ({ get: async (path, opts) => { apiCalls.push({ module, method: 'GET', path, opts }); return {}; }, post: async (path, body, opts) => { apiCalls.push({ module, method: 'POST', path, body, opts }); return {}; },
    delete: async (path, opts) => { apiCalls.push({ module, method: 'DELETE', path, opts }); } }),
} : (() => { throw Error(key); })() });
await apiExports.dispatchWorkbench({ message: '原问题', clientMessageId: 'opaque_nonce' });
await apiExports.getWorkbenchRequest('opaque_nonce'); await apiExports.getWorkbenchSession('S/1'); await apiExports.getWorkbenchHistory(2, 24);
assert.deepEqual(JSON.parse(JSON.stringify(apiCalls[0].body)), { message: '原问题', clientMessageId: 'opaque_nonce' });
assert.equal(apiCalls[0].path, '/workbench/dispatch'); assert.equal(apiCalls[0].opts.headers['X-Ontology-Id'], '8');
assert.equal(apiCalls[0].opts.headers['X-Data-Purpose'], 'scope-test'); assert.equal(apiCalls[0].opts.headers['Idempotency-Key'], undefined);
assert.equal(apiCalls[1].path, '/workbench/requests/opaque_nonce'); assert.equal(apiCalls[2].path, '/workbench/sessions/S%2F1');
assert.equal(apiCalls[3].opts.query.page, 2); assert.equal(apiCalls[3].opts.query.size, 24);
assert.equal(apiCalls.some(call => call.path.endsWith('/turns')), false);
await apiExports.deleteWorkbenchHistory(historyItem('S/1'));
await apiExports.deleteWorkbenchHistory({ ...historyItem('OLD'), kind: 'tasklegacy', taskId: 'T/1' });
assert.equal(apiCalls[4].id, 'S/1'); assert.equal(apiCalls[4].opts.headers['X-Ontology-Id'], '8');
assert.equal(apiCalls[5].path, '/workbench/history/tasks/T%2F1');
assert.equal(apiCalls[5].method, 'DELETE'); assert.equal(apiCalls[5].opts.headers['X-Data-Purpose'], 'scope-test');
await apiExports.renameWorkbenchSession('S1', '新标题');
assert.equal(apiCalls[6].method, 'PATCH'); assert.equal(apiCalls[6].body.title, '新标题');
assert.equal(apiCalls[6].opts.headers['X-Ontology-Id'], '8');

// Render the actual candidate buttons; a click uses the same dispatch and the original question snapshot.
const renderer = vue.createRenderer({
  createElement: tag => ({ tag, props: {}, children: [] }), createText: text => ({ text, children: [] }), createComment: text => ({ text, children: [] }),
  setText: (node, text) => { node.text = text; }, setElementText: (node, text) => { node.text = text; },
  patchProp: (node, key, _old, value) => { node.props[key] = value; }, parentNode: node => node.parent,
  nextSibling: node => node.parent?.children[node.parent.children.indexOf(node) + 1],
  insert: (node, parent, anchor) => { if (node.parent) node.parent.children.splice(node.parent.children.indexOf(node), 1); node.parent = parent;
    const index = anchor ? parent.children.indexOf(anchor) : -1; if (index < 0) parent.children.push(node); else parent.children.splice(index, 0, node); },
  remove: node => { if (node.parent) node.parent.children.splice(node.parent.children.indexOf(node), 1); },
});
const textOf = node => (node.text ?? '') + (node.children?.map(textOf).join('') ?? '');
const find = (node, predicate) => predicate(node) ? node : node.children?.map(child => find(child, predicate)).find(Boolean);

// A task reply replaces only its own canonical text summary; ordinary and earlier answers stay visible.
const conversationFile = parse(read('pages/qa/components/QaConversation.vue')).descriptor;
const conversationAst = ts.createSourceFile('conversation.ts', conversationFile.scriptSetup.content, ts.ScriptTarget.Latest, true);
const replacementFunction = conversationAst.statements.find(node => ts.isFunctionDeclaration(node) && node.name.text === 'taskReplyReplaces');
assert.ok(replacementFunction);
const replacementProps = vue.reactive({ concise: true, activeTaskId: 'T1' }), replacementExports = {};
runInNewContext(transpile(replacementFunction.getText(conversationAst) + '\nexport { taskReplyReplaces };'), { exports: replacementExports, props: replacementProps });
const canonicalSummary = { id: 'task-summary', kind: 'answer', taskReference: 'T1', answer: { card: 'text', text: '重复的任务摘要', taskReference: 'T1' } };
const normalAnswer = { id: 'normal-answer', kind: 'answer', taskReference: 'T1', answer: { card: 'text', text: '普通问题的直接回答' } };
const earlierSummary = { id: 'earlier-summary', kind: 'answer', taskReference: 'T0', answer: { card: 'text', text: '较早任务的回答', taskReference: 'T0' } };
const isReplaced = replacementExports.taskReplyReplaces;
assert.equal(isReplaced(canonicalSummary), true);
for (const turn of [normalAnswer, earlierSummary,
  { ...canonicalSummary, taskReference: undefined },
  { ...canonicalSummary, taskReference: 'T0' },
  { ...canonicalSummary, answer: { ...canonicalSummary.answer, taskReference: 'T0' } },
  { ...canonicalSummary, answer: { ...canonicalSummary.answer, card: 'table' } },
  { id: 'system', kind: 'system', taskReference: 'T1' },
]) assert.equal(isReplaced(turn), false);
replacementProps.activeTaskId = ''; assert.equal(isReplaced(canonicalSummary), false);
replacementProps.activeTaskId = 'T1'; replacementProps.concise = false;
assert.equal(isReplaced(canonicalSummary), false, 'the legacy full conversation retains its original answer rendering');
replacementProps.concise = true;
const answerStart = conversationFile.template.content.indexOf('<template v-if="isAction(t) || isChain(t)');
const answerEnd = conversationFile.template.content.indexOf('<div v-else-if="t.kind === \'denied\'"', answerStart);
assert.ok(answerStart >= 0 && answerEnd > answerStart);
const answerMarkup = '<template v-for="t in turns" :key="t.id">'
  + conversationFile.template.content.slice(answerStart, answerEnd)
  + '<slot name="after-turn" :turn="t" /></template>';
const answerRender = {};
runInNewContext(transpile(compileTemplate({ source: answerMarkup, filename: 'QaConversation.vue', id: 'canonical-task-reply' }).code), { exports: answerRender, require: () => vue });
const answerComponent = { setup: () => ({ turns: [canonicalSummary, normalAnswer, earlierSummary], taskReplyReplaces: isReplaced, isAction: () => false, isChain: () => false }), render: answerRender.render };
const answerView = renderer.createApp({ render: () => vue.h(answerComponent, null, {
  'after-turn': ({ turn }) => turn.id === canonicalSummary.id ? [vue.h('p', '唯一的任务答复')] : [],
}) });
answerView.component('ApartmentOutlined', { render() { return vue.h('span'); } });
answerView.component('QaReplyText', { props:['text'],render() { return vue.h('div',this.text); } });
for (const name of ['QaStoreAnswer', 'QaAnswer']) answerView.component(name, { render() { return vue.h('div'); } });
const answerHost = { children: [] }; answerView.mount(answerHost);
assert.match(textOf(answerHost), /唯一的任务答复/);
assert.equal(textOf(answerHost).match(/唯一的任务答复/g).length, 1);
assert.match(textOf(answerHost), /普通问题的直接回答/);
assert.match(textOf(answerHost), /较早任务的回答/);
assert.doesNotMatch(textOf(answerHost), /重复的任务摘要/);
replacementProps.concise = false; await tick();
assert.match(textOf(answerHost), /重复的任务摘要/);
answerView.unmount();

const choices = setup({ query: { session: 'S1' } }); await tick();
choices.state.detail = session('S1', { ...task('waiting_input'), question: { id: 'Q1', text: '请选择业务对象', field: 'text', options: [{ id: 'ObjP', label: '平台' }, '装备'] } });
await choices.loadDetail(); choices.draft.value = '保留尚未发送的草稿'; choices.state.nextDispatch = defer();
const inlineFile = parse(read('pages/qa/components/QaInlineTask.vue')).descriptor, inlineExports = {};
const inlineProps = vue.reactive({ task: choices.task.value, disabled: false, paused: false });
runInNewContext(transpile(inlineFile.scriptSetup.content + '\nexport { candidates, chooseCandidate, errorMessage, labels, next, assistant, conclusionText, history, stepName, sources, evidence, show, reportTitle, metrics, sourceWarnings, conclusionParagraphs };'), { exports: inlineExports,
  defineProps: () => inlineProps, defineEmits: () => (kind, value) => { if (kind === 'choose') void choices.chooseCandidate(value); },
  require: key => key === 'vue' ? vue : {},
});
const questionMarkup = inlineFile.template.content.match(/<div v-if="task.question[^]*?class="task-question"[^]*?<\/div>/)[0], questionRender = {};
runInNewContext(transpile(compileTemplate({ source: questionMarkup, filename: 'QaInlineTask.vue', id: 'candidate-click' }).code), { exports: questionRender, require: () => vue });
const candidateApp = renderer.createApp({ setup: () => ({ ...inlineExports, task: vue.computed(() => inlineProps.task), disabled: false, paused: false }), render: questionRender.render });
candidateApp.component('a-space', { render() { return vue.h('div', this.$slots.default?.()); } });
candidateApp.component('a-button', { inheritAttrs: false, render() { return vue.h('button', this.$attrs, this.$slots.default?.()); } });
const candidateHost = { children: [] }; candidateApp.mount(candidateHost);
const platformButton = find(candidateHost, node => node.tag === 'button' && textOf(node) === '平台');
assert.ok(platformButton); assert.match(textOf(candidateHost), /装备/); assert.doesNotMatch(textOf(candidateHost), /ObjP/);
const oldChoiceClick = platformButton.props.onClick; oldChoiceClick(); await tick();
const choiceBody = choices.calls.filter(call => call[0] === 'dispatch').at(-1)[1];
assert.equal(choiceBody.message, '平台'); assert.equal(choiceBody.questionId, 'Q1'); assert.equal(choiceBody.taskId, 'T1'); assert.equal(choiceBody.expectedTaskVersion, 4);
assert.equal(choiceBody.optionId, undefined, 'only the business label is sent; the server resolves and validates the actual candidate');
assert.equal(choices.draft.value, '保留尚未发送的草稿');
choices.state.detail = session('S1', { ...task('waiting_input'), version: 5, question: { id: 'Q2', text: '新的问题', field: 'text', options: ['平台'] } });
choices.state.nextDispatch.resolve(reply(choiceBody, { route: 'task', operation: 'supplement', task: choices.state.detail.activeTask })); await tick();
inlineProps.task = choices.task.value; await tick(); const beforeOldClick = choices.calls.filter(call => call[0] === 'dispatch').length;
oldChoiceClick(); await tick(); assert.equal(choices.calls.filter(call => call[0] === 'dispatch').length, beforeOldClick, 'an old rendered candidate cannot be reinterpreted under a new questionId');
candidateApp.unmount(); choices.close();

// The main card explains repeated/no-progress stops; exact backend diagnostics stay in collapsed details.
const taskErrorRender = {};
runInNewContext(transpile(compileTemplate({ source: inlineFile.template.content, filename: 'QaInlineTask.vue', id: 'task-stop-message' }).code), { exports: taskErrorRender, require: () => vue });
inlineProps.task = { ...task('blocked'), question: null, error: { code: 'QA_TASK_DECISION_REPEATED', message: '请依据已有观测选择未完成下一步，禁止重复读取' },
  steps: [{ id: 's1', name: '原步骤', state: 'failed', attempts: 1, errorMessage: '原步骤诊断仍保留', result: null }] };
// Report metrics use only current authorized completed evidence, never model prose.
const blockedTask = inlineProps.task;
inlineProps.task = { ...task('completed'), conclusion: { status: 'report_ready', aiExplanation: '报告已交付，不能据此判断实时健康' }, steps: [
  { id: 'e1', operation: 'inspect_relation', goalRevision: 1, state: 'completed', result: { summary: { checkedRows: 68, foreignKeyNulls: 0, targetKeyDuplicateRows: 0, orphans: 0 }, warnings: [{ code: 'stale', message: '数据新鲜度未知' }] } },
  { id: 'old', operation: 'inspect_relation', goalRevision: 0, state: 'completed', result: { summary: { checkedRows: 999 } } }
] };
inlineProps.task.conclusion.aiExplanation = '范围内完成。存在限制。来源较旧。不能推定实时健康。';
assert.equal(inlineExports.conclusionParagraphs.value.length, 2);
assert.equal(inlineExports.conclusionParagraphs.value.join(''), inlineProps.task.conclusion.aiExplanation, 'paragraph layout preserves every statement');
assert.equal(inlineExports.metrics.value.length, 4);
assert.equal(inlineExports.metrics.value[0].value, 68);
assert.equal(inlineExports.metrics.value[1].value, 0, 'zero is valid evidence, not a missing value');
assert.deepEqual(Array.from(inlineExports.sourceWarnings.value), ['数据新鲜度未知']);
assert.equal(inlineExports.reportTitle.value, '本次核查结果', 'completion does not claim healthy data');
inlineProps.task.evidenceUnavailable = '权限已变化';
assert.equal(inlineExports.metrics.value.length, 0);
assert.equal(inlineExports.sourceWarnings.value.length, 0);
inlineProps.task = blockedTask;
const taskErrorApp = renderer.createApp({ setup: () => ({ ...inlineExports, task: vue.computed(() => inlineProps.task), disabled: false, paused: false, emit() {}, formatDateTime: String }), render: taskErrorRender.render });
taskErrorApp.component('a-alert', { props: ['message'], render() { return vue.h('div', this.message); } });
for (const name of ['a-tag', 'a-space', 'a-button', 'QaTaskAction', 'QaQuerySources', 'QaGoalAcceptance']) taskErrorApp.component(name, { render() { return vue.h('div', this.$slots.default?.()); } });
taskErrorApp.component('Disclosure', { inheritAttrs: false, props: ['title', 'open', 'defaultOpen'], render() { return vue.h('div', { class: [this.$attrs.class, 'disclosure-stub'].filter(Boolean).join(' '), open: !!(this.open ?? this.defaultOpen) }, this.$slots.default?.()); } });
const taskErrorHost = { children: [] }; taskErrorApp.mount(taskErrorHost);
const visibleText = node => String(node.props?.class ?? '').includes('disclosure-stub') ? '' : (node.text ?? '') + (node.children?.map(visibleText).join('') ?? '');
for (const code of ['QA_TASK_DECISION_REPEATED', 'QA_TASK_NO_PROGRESS']) {
  inlineProps.task.error = { code, message: code === 'QA_TASK_NO_PROGRESS' ? '需要用户进一步补充条件' : '请依据已有观测选择未完成下一步，禁止重复读取' }; await tick();
  assert.match(visibleText(taskErrorHost), /这次查证没有取得新的证据，已停止重复检查/);
  assert.match(visibleText(taskErrorHost), /原任务预算继续累计/); assert.match(visibleText(taskErrorHost), /受阻/);
  assert.doesNotMatch(visibleText(taskErrorHost), /请依据已有观测|需要用户进一步补充条件|结论已交付/);
  const details = find(taskErrorHost, node => String(node.props?.class ?? '').includes('task-details'));
  assert.notEqual(details.props.open, true); assert.ok(textOf(details).includes(code));
  assert.ok(textOf(details).includes(inlineProps.task.error.message)); assert.match(textOf(details), /原步骤诊断仍保留/);
  assert.equal(inlineProps.task.state, 'blocked');
}
inlineProps.task.error = { code: 'OTHER_ERROR', message: '其它错误按原文保留' }; await tick();
assert.match(visibleText(taskErrorHost), /其它错误按原文保留/); assert.doesNotMatch(visibleText(taskErrorHost), /已停止重复检查/); taskErrorApp.unmount();

const historyFile = parse(read('pages/qa/components/QaUnifiedHistory.vue')).descriptor, historyExports = {}, historyRender = {};
const historyEvents = [], historyScope = vue.effectScope();
const historyProps = vue.reactive({ rows: [
  { kind: 'session', id: 'S1', title: '正在核对', state: 'running', updatedAt: '2026-11-11' },
  { kind: 'tasklegacy', id: 'T0', title: '已保存结论', state: 'completed', updatedAt: '2026-11-10' },
], selected: '', loading: false, disabled: false, canDelete: true, total: 2, page: 1, pageSize: 24, active: false });
const historyEmit = (...event) => historyEvents.push(event);
historyScope.run(() => runInNewContext(transpile(historyFile.scriptSetup.content + '\nexport { states, badgeLabels, badgeTone, itemKey, act };'), {
  exports: historyExports, defineProps: () => historyProps, defineEmits: () => historyEmit,
  require: key => key === 'vue' ? vue : key === '@/utils/dateTime' ? { formatDateTime: String } : {},
}));
runInNewContext(transpile(compileTemplate({ source: historyFile.template.content, filename: 'QaUnifiedHistory.vue', id: 'history-state' }).code), { exports: historyRender, require: () => vue });
const historyView = renderer.createApp({ setup: () => ({ ...historyExports, ...vue.toRefs(historyProps), emit: historyEmit, formatDateTime: String }), render: historyRender.render });
for (const name of ['DeleteOutlined', 'EditOutlined', 'EllipsisOutlined', 'PlusOutlined', 'ReloadOutlined'])
  historyView.component(name, { render() { return vue.h('span'); } });
historyView.component('a-button', { inheritAttrs: false, render() { return vue.h('button', this.$attrs, this.$slots.default?.()); } });
historyView.component('a-dropdown', { props: ['open', 'disabled'], emits: ['openChange'], render() {
  const trigger = this.$slots.default?.()[0];
  return vue.h('div', [trigger && vue.cloneVNode(trigger, { onClick: () => {
    if (!this.disabled) this.$emit('openChange', !this.open);
  } }), this.open ? this.$slots.overlay?.() : null]);
} });
historyView.component('a-menu', { render() { return vue.h('div', this.$slots.default?.()); } });
historyView.component('a-menu-item', { inheritAttrs: false, render() { return vue.h('button', { ...this.$attrs, role: 'menuitem' }, this.$slots.default?.()); } });
for (const name of ['a-empty', 'a-pagination']) historyView.component(name, { render() { return vue.h('div'); } });
const historyHost = { children: [] }; historyView.mount(historyHost);
const clickHistory = node => {
  assert.ok(node);
  const handlers = Array.isArray(node.props.onClick) ? node.props.onClick : [node.props.onClick];
  for (const handler of handlers) handler({ stopPropagation() {} });
};
assert.match(textOf(historyHost), /正在核对/);
assert.doesNotMatch(textOf(historyHost), /2026-11-11|2026-11-10/);
const action = label => find(historyHost, node => node.tag === 'button' && node.props?.['aria-label'] === label);
const remove = action('删除正在核对'), rename = action('重命名正在核对');
clickHistory(remove); await tick();
assert.equal(historyEvents.at(-1)[0], 'delete');
clickHistory(rename); await tick();
assert.equal(historyEvents.at(-1)[0], 'rename');
const eventCountBeforeDisabled = historyEvents.length;
historyProps.disabled = true; await tick();
assert.equal(action('重命名正在核对').props.disabled, true);
clickHistory(remove); clickHistory(rename);
assert.equal(historyEvents.length, eventCountBeforeDisabled);
historyProps.disabled = false; historyProps.canDelete = false; await tick();
clickHistory(remove); clickHistory(rename);
assert.equal(historyEvents.length, eventCountBeforeDisabled);
historyProps.canDelete = true; await tick();
assert.equal(action('重命名已保存结论'), undefined);
assert.ok(action('删除已保存结论'));
historyView.unmount(); historyScope.stop();

// Compile every changed SFC and exercise the actual controlled composer events.
for (const file of ['QaUnifiedWorkbench', 'QaUnifiedHistory', 'QaInlineTask', 'QaComposer', 'QaConversation', 'QaTaskAction']) {
  const sfc = parse(read(`pages/qa/components/${file}.vue`)).descriptor;
  const script = compileScript(sfc, { id: file });
  assert.deepEqual(compileTemplate({ source: sfc.template.content, filename: `${file}.vue`, id: file, compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
}
const composerFile = parse(read('pages/qa/components/QaComposer.vue')).descriptor;
const controls = vue.reactive({ control: { draft: '自然语言补充', busy: false, disabled: false, blocked: false } }), events = [], composerExports = {}, composerExposed = {};
const old = { draft: vue.ref('old'), real: true, sending: vue.ref(false), loading: vue.ref(false), creating: vue.ref(false), updatingScope: vue.ref(false), needsSync: vue.ref(false), activeId: vue.ref(''), detail: vue.ref(null), questionLength: vue.ref(0), questionLimit: 500, send: () => { throw Error('old QA POST must not run'); } };
const composerDeps = { vue, '../useQaSession': { useQaSession: () => old }, '@ant-design/icons-vue': {},
  '../qaScope': { useScopeCaliber: () => ({ scopeOpts: vue.ref([]), caliberOpts: vue.ref([]) }) },
  '@/composables/useReadonly': { useReadonly: () => ({ readonly: vue.ref(false), reason: vue.ref('') }) },
  '@/composables/usePreview': { usePreview: () => ({ active: vue.ref(false) }) } };
runInNewContext(transpile(composerFile.scriptSetup.content + '\nexport { text, onKey, onSend, inputDisabled, canSend, input };'), {
  exports: composerExports, defineModel: () => vue.ref(''), defineProps: () => controls, defineExpose: value => Object.assign(composerExposed, value), defineEmits: () => (...event) => events.push(event), require: key => composerDeps[key],
});
assert.equal(composerExports.inputDisabled.value, false); assert.equal(composerExports.canSend.value, true);
let composerFocus = 0;
composerExports.input.value = { focus: () => composerFocus++ };
composerExposed.focus(); assert.equal(composerFocus, 1, 'approval adjustments can focus the actual composer through its public ref');
const textareaMarkup = composerFile.template.content.match(/<a-textarea\b[\s\S]*?\/>/)[0], textareaRender = {};
runInNewContext(transpile(compileTemplate({ source: textareaMarkup, filename: 'QaComposer.vue', id: 'unified-model' }).code), { exports: textareaRender, require: () => ({ ...vue, resolveComponent: () => 'textarea' }) });
const model = textareaRender.render(vue.proxyRefs({ ...composerExports, control: controls.control, readonly: false, reason: '' }), []).props;
model['onUpdate:value']('补充实际对象编号'); assert.deepEqual(events.at(-1), ['update:draft', '补充实际对象编号']);
let prevented = false; model.onKeydown({ key: 'Enter', preventDefault() { prevented = true; } });
assert.equal(prevented, true); assert.equal(events.at(-1)[0], 'submit', 'the actual textarea Enter event reaches unified submit without an Ant Form gate');
const count = events.length; model.onKeydown({ key: 'Enter', isComposing: true }); assert.equal(events.length, count);
controls.control.busy = true; composerExports.onSend(); assert.equal(events.length, count, 'busy suppresses a duplicate send while preserving editable text');
const workbench = read('pages/qa/Workbench.vue'); assert.doesNotMatch(workbench, /a-segmented|QaReadTaskPanel/);
const unified = read('pages/qa/components/QaUnifiedWorkbench.vue'); assert.match(unified, /after-open-change="afterHistoryChange"/);
assert.match(unified, /historyTrigger\.value\?\.focus/); assert.doesNotMatch(unified, /a-select|a-checkbox|a-form/);
// An unanchored historical task appears only on its explicit task link or its original standalone view.
const fallbackMarkup = parse(unified).descriptor.template.content.match(/<template v-if="wb\.task\.value && !taskAnchor[\s\S]*?<\/template>/)?.[0];
assert.ok(fallbackMarkup);
const fallbackRender = {};
runInNewContext(transpile(compileTemplate({ source: fallbackMarkup, filename: 'QaUnifiedWorkbench.vue', id: 'unanchored-task-fence' }).code), { exports: fallbackRender, require: () => vue });
const fallbackRoute = vue.reactive({ query: {} }), fallbackAnchor = vue.ref(), fallbackWb = { task: vue.ref(task()), detail: vue.ref(null), paused: vue.ref(false) };
const fallbackView = renderer.createApp({ setup: () => ({ wb: fallbackWb, taskAnchor: fallbackAnchor, taskDisabled: false, requestAdjustment() {} }), render: fallbackRender.render });
fallbackView.config.globalProperties.$route = fallbackRoute;
fallbackView.component('QaGoalReply', { props: ['task'], render() { return vue.h('p', { class: 'fallback-task-reply' }, this.task.id); } });
const fallbackHost = { children: [] }; fallbackView.mount(fallbackHost);
const hasFallbackReply = () => !!find(fallbackHost, node => node.props?.class === 'fallback-task-reply');
assert.equal(hasFallbackReply(), true, 'a standalone historical task retains its answer');
fallbackWb.detail.value = session('S1', task()); await tick();
assert.equal(hasFallbackReply(), false, 'a task with no matching turn cannot append itself to a normal conversation');
fallbackRoute.query.task = 'OTHER'; await tick(); assert.equal(hasFallbackReply(), false);
fallbackRoute.query.task = 'T1'; await tick(); assert.equal(hasFallbackReply(), true, 'an explicitly selected task retains its unanchored fallback');
fallbackAnchor.value = 'task-turn'; await tick(); assert.equal(hasFallbackReply(), false, 'the anchored slot remains the single task reply');
fallbackAnchor.value = undefined; fallbackWb.task.value = null; await tick(); assert.equal(hasFallbackReply(), false);
fallbackView.unmount();
// The actual controlled view forwards old QA actions only with the visible canonical source session.
const bridge = setup({ query: { session: 'S1' } }); await tick();
const cardAction = { type: 'adjust', name: '合成动作', reason: '真实卡片合同测试', params: { enabled: false }, stage: { typeId: 'adjust', objKind: 'Obj', objId: '1', params: '{"enabled":false}' }, canStage: true };
bridge.detail.value = { ...session(), turns: [{ id: 'S1-T1', kind: 'answer', question: '原卡', answer: { card: 'action', text: '建议', action: cardAction } }] };
const bridgeEvents = [], bridgeExports = {}, bridgeUnmount = [], bridgeScope = vue.effectScope();
const queueRows = vue.ref([]), localMessage = vue.ref(null);
const bridgeDeps = { vue: { ...vue, onMounted() {}, onBeforeUnmount: fn => bridgeUnmount.push(fn) }, '../useUnifiedWorkbench': { useUnifiedWorkbench: () => bridge }, '@ant-design/icons-vue': {},
  'vue-router': { useRoute: () => bridge.route, useRouter: () => ({ replace: async ({ query }) => { bridge.route.query = query; } }) },
  '@/composables/useAssistantQueue': { useAssistantQueue: () => ({ items: queueRows, localMessage, active: vue.ref(false), error: vue.ref(''), submitting: vue.ref(false), uncertain: vue.ref(''), nextBefore: vue.ref(null), refresh: async () => {}, recover: async () => {}, retry: async () => {}, enqueue: async () => {}, change: async () => {} }) },
  '../goalPresentation': { goalModeLabel: mode => mode === 'auto' ? '自动模式' : '审批模式' } };
bridgeScope.run(() => runInNewContext(transpile(parse(unified).descriptor.scriptSetup.content + '\nexport { forwardSuggest, forwardAction, compact, expanded, historyTrigger, closeHistory, afterHistoryChange, toggleHistory, composer, composerInput, requestAdjustment, scopeOpen, adjusting, taskAnchor, outgoing };'), {
  exports: bridgeExports, defineProps: () => ({}), defineExpose() {}, defineEmits: () => (...event) => bridgeEvents.push(event), require: key => key.endsWith('.vue') ? {} : bridgeDeps[key],
}));
let adjustmentFocus = 0;
localMessage.value = { id: 'MSG1', conversationId: 'S1', message: '查询当前记录' };
assert.equal(bridgeExports.outgoing.value[0].message, '查询当前记录');
queueRows.value = [{ ...localMessage.value, state: 'running', previewText: '已读取', result: {} }];
assert.equal(bridgeExports.outgoing.value.length, 1);
assert.equal(bridgeExports.outgoing.value[0].previewText, '已读取');
bridge.detail.value.acceptedMessageIds = ['MSG1'];
assert.equal(bridgeExports.outgoing.value.length, 0, 'the committed turn replaces its pending bubble');
queueRows.value = []; localMessage.value = null;
bridgeExports.composerInput.value = { focus: () => adjustmentFocus++ };
const draftBeforeAdjustment = bridge.draft.value;
bridgeExports.requestAdjustment();
assert.equal(adjustmentFocus, 1);
assert.match(bridgeExports.composer.value.placeholder, /调整/);
assert.equal(bridge.draft.value, draftBeforeAdjustment, 'requesting an approval adjustment preserves the user draft');
bridge.pending.value = { id: 'pending-message' }; bridge.busy.value = true;
assert.equal(bridgeExports.composer.value.hint, undefined, 'normal in-flight processing must not ask users to reconcile');
bridge.busy.value = false;
assert.match(bridgeExports.composer.value.hint, /核对原请求/, 'uncertain settled requests retain recovery guidance');
bridge.pending.value = null;
bridgeExports.forwardSuggest(cardAction, 'S1-T1'); assert.deepEqual(bridgeEvents.map(item => item[0]), ['session', 'suggest']);
assert.equal(bridgeEvents[0][1].id, 'S1'); assert.equal(bridgeEvents[1][2], 'S1-T1');
for (const kind of ['refresh-action', 'query-action', 'restore-local-effects']) bridgeExports.forwardAction(kind, 'S1-T1');
assert.deepEqual(bridgeEvents.slice(2).map(item => item[0]), ['session', 'refresh-action', 'session', 'query-action', 'session', 'restore-local-effects']);
bridge.detail.value.conversationReadOnly = true; const beforeReadonlyForward = bridgeEvents.length;
bridgeExports.forwardSuggest(cardAction, 'S1-T1'); assert.equal(bridgeEvents.length, beforeReadonlyForward, 'the unified forwarding handler cannot stage an unsent read-only suggestion');
bridge.detail.value.turns[0].answer.action.runId = 'ACT-original';
bridgeExports.forwardSuggest(cardAction, 'S1-T1'); assert.deepEqual(bridgeEvents.slice(-2).map(item => item[0]), ['session', 'refresh-action'], 'an original QA run is read without a new confirmation');
for (const kind of ['refresh-action', 'query-action', 'restore-local-effects']) bridgeExports.forwardAction(kind, 'S1-T1');
assert.deepEqual(bridgeEvents.slice(-6).map(item => item[0]), ['session', 'refresh-action', 'session', 'query-action', 'session', 'restore-local-effects'], 'conversation readonly preserves original receipt/effects recovery forwarding');
bridge.detail.value.conversationReadOnly = false; delete bridge.detail.value.turns[0].answer.action.runId;
const eventCount = bridgeEvents.length;
bridge.detail.value.turns[0].answer.action.params.enabled = true;
bridgeExports.forwardSuggest({ ...cardAction, params: { enabled: false } }, 'S1-T1'); assert.equal(bridgeEvents.length, eventCount, 'old parameters cannot be staged after a card update');
bridge.route.query = { session: 'S2' }; await tick(); const afterSelection = bridgeEvents.length;
bridgeExports.forwardSuggest(cardAction, 'S1-T1'); bridgeExports.forwardAction('query-action', 'S1-T1');
assert.equal(bridgeEvents.length, afterSelection, 'a removed card from another session cannot submit/query/restore under the new source');
let focusReturns = 0; bridgeExports.historyTrigger.value = { focus: () => focusReturns++ };
bridgeExports.compact.value = true; bridgeExports.expanded.value = true; bridgeExports.closeHistory(); assert.equal(focusReturns, 0);
bridgeExports.afterHistoryChange(false); assert.equal(focusReturns, 1, 'focus returns to the opening button after user drawer close animation');
bridgeExports.afterHistoryChange(false); assert.equal(focusReturns, 1, 'background updates never steal focus');
bridge.detail.value = { ...session('S2', task()), turns: [
  { id: 'task-start', kind: 'system', taskReference: 'T1' },
  { id: 'new-answer', kind: 'answer', answer: { card: 'text', text: '新的问题回答' } }
] };
assert.equal(bridgeExports.taskAnchor.value, 'task-start', 'task report stays before later independent answers');
bridge.detail.value.turns.push({ id: 'task-followup', kind: 'system', taskReference: 'T1' });
assert.equal(bridgeExports.taskAnchor.value, 'task-followup', 'task continuation moves its one report to the latest related message');
bridge.detail.value.turns = [];
assert.equal(bridgeExports.taskAnchor.value, undefined, 'a missing task turn has no invented anchor');
bridge.detail.value.activeTask = { ...task('waiting_input'), goalRuntime: { phase: 'clarifying', questionKind: 'scope' } };
bridge.draft.value = '保留范围调整前的草稿';
bridgeExports.adjusting.value = false; bridgeExports.scopeOpen.value = false;
const focusBeforeScopeAdjustment = adjustmentFocus;
bridgeExports.requestAdjustment();
assert.equal(bridgeExports.scopeOpen.value, true);
assert.equal(bridgeExports.adjusting.value, false);
assert.equal(adjustmentFocus, focusBeforeScopeAdjustment, 'missing scope opens the selector without moving focus to free text');
assert.equal(bridge.draft.value, '保留范围调整前的草稿');
bridgeExports.scopeOpen.value = false;
bridge.detail.value.activeTask.goalRuntime.questionKind = 'text';
bridgeExports.requestAdjustment();
assert.equal(bridgeExports.scopeOpen.value, false);
assert.equal(adjustmentFocus, focusBeforeScopeAdjustment + 1, 'other adjustments continue through the existing composer');
assert.equal(bridge.draft.value, '保留范围调整前的草稿');
bridge.close(); assert.equal(bridge.available.value, false, 'detached handlers are fenced'); bridgeScope.stop();
console.log('Unified Workbench passed: atomic first message, backend-only dispatch, nonce settled recovery/same-key explicit retry, context/selection fences, legacy GET restore, task polling/drafts, original-run confirmation, controlled Enter and compatibility compilation.');
