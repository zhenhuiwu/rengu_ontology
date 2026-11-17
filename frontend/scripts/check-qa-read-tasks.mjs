// Actual task SFC and API with controlled promises/storage; no HTTP, task execution or database.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { createRequire } from 'node:module';
import ts from 'typescript';
import * as vue from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const source = readFileSync(new URL('../src/pages/qa/components/QaReadTaskPanel.vue', import.meta.url), 'utf8');
const sfc = parse(source);
assert.deepEqual(sfc.errors, []);
const script = compileScript(sfc.descriptor, { id: 'read-tasks' });
assert.deepEqual(compileTemplate({ source: sfc.descriptor.template.content, filename: 'QaReadTaskPanel.vue',
  id: 'read-tasks', compilerOptions: { bindingMetadata: script.bindings } }).errors, []);
const defer = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
const settle = async () => { for (let i = 0; i < 8; i++) { await Promise.resolve(); await vue.nextTick(); } };
const task = (id = 'T1', state = 'waiting_input') => ({ id, version: 3, goal: `核查${id}`, relationId: null,
  readMode: 'current', state, question: state === 'waiting_input' ? { id: 'Q3', field: 'relationId', text: '选择关系' } : null,
  budget: { limit: 8, used: 5, remaining: 3, expiresAt: '2026-11-10T15:00:00Z' },
  steps: [], conclusion: null, error: null, evidenceUnavailable: null, createdAt: '', updatedAt: '' });

function setup({ id = '', saved = new Map(), storageFails = false } = {}) {
  const context = vue.reactive({ ontologyId: '8', ver: '', previewAs: '', dataPurpose: '' });
  const app = vue.reactive({ ontologyId: '8', workspace: { id: 8, role: 'owner', workersPaused: false },
    workspaceEpoch: 1, workspaceLoading: false, workspaceError: '', ontologyVersion: 'v1' });
  const auth = vue.reactive({ user: { code: 'U1' } }), route = vue.reactive({ query: { qaMode: 'task', task: id } });
  const calls = [], timers = new Map(), unmount = [], mounted = [], state = { nextCreate: null, nextGet: null, lookup: [], storageFails };
  const api = {
    readTasksReal: () => true,
    listReadTasks: async (page, key) => { calls.push(['list', page, key]); return { items: key ? state.lookup : [], total: 0, page: 1, size: 10 }; },
    getReadTask: async selected => { calls.push(['get', selected]); const next = state.nextGet; state.nextGet = null; return next ? next.promise : { ...task(selected), goal: `${auth.user.code}:${context.ontologyId}` }; },
    createReadTask: async (body, key) => { calls.push(['create', body, key]); return state.nextCreate?.promise ?? task('CREATED'); },
    inputReadTask: async (selected, body) => { calls.push(['input', selected, body]); return { ...task(selected, 'queued'), version: 4 }; },
    resumeReadTask: async (selected, version) => { calls.push(['resume', selected, version]); return { ...task(selected, 'queued'), version: 4 }; },
    cancelReadTask: async (selected, version) => { calls.push(['cancel', selected, version]); return { ...task(selected, 'cancelled'), version: 4 }; },
  };
  const deps = { vue: { ...vue, onMounted: callback => mounted.push(callback), onBeforeUnmount: callback => unmount.push(callback) },
    'vue-router': { useRoute: () => route, useRouter: () => ({ replace: async ({ query }) => { route.query = query; } }) },
    '@/api/http': { currentApiContext: () => context, isApiError: value => typeof value?.status === 'number' },
    '@/api/static': { isStaticReal: () => true, staticContextKey: () => JSON.stringify(context), loadStatic: async () => {} },
    '@/api/qaTasks': api, '@/mock/links': { LINKS: [{ id: 'Published', name: '已发布', status: '已发布', from: 'A', to: 'B' },
      { id: 'Draft', name: '草稿', status: '草稿', from: 'A', to: 'C' }] },
    '@/stores/app': { useAppStore: () => app }, '@/stores/auth': { useAuthStore: () => auth } };
  const exports = {}, scope = vue.effectScope();
  const js = ts.transpileModule(sfc.descriptor.scriptSetup.content + '\nexport { goal, relation, answerRelation, task, rows, pendingKey, pendingText, recoveryMessage, error, serviceError, serviceReady, available, canStart, busy, relationOptions, create, recover, operate, loadList, loadDetail, accept, taskType, allowActions, messageDraft, inputText, revisedGoal, revisionActions, revisionOpen, submitText, openRevision, confirmAction, canRevise, compact, listExpanded, updateLayout, labels, conclusionLabel, conclusionText, assistantText, listTrigger, closeTaskList, toggleTaskList, afterTaskListChange };',
    { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
  const viewport = { innerWidth: 1280, addEventListener() {}, removeEventListener() {} };
  scope.run(() => runInNewContext(js, { exports, window: viewport,
    crypto: { randomUUID: () => state.nextKey ?? 'stable-create-key' },
    sessionStorage: { getItem: key => { if (state.storageFails) throw Error('storage denied'); return saved.get(key) ?? null; },
      setItem: (key, value) => { if (state.storageFails) throw Error('storage denied'); saved.set(key, value); },
      removeItem: key => saved.delete(key) },
    setTimeout: callback => { timers.set(1, callback); return 1; }, clearTimeout: key => timers.delete(key),
    require: name => name.endsWith('.vue') ? {} : deps[name] ?? (() => { throw Error(name); })(),
  }));
  return { ...exports, app, auth, context, route, api, state, calls, timers, saved, viewport,
    mount: () => mounted.forEach(fn => fn()), close: () => { unmount.forEach(fn => fn()); scope.stop(); } };
}

const current = setup({ id: 'T1' }); await settle();
assert.equal(current.task.value.id, 'T1');
assert.equal(current.calls.filter(call => ['create', 'input', 'resume', 'cancel'].includes(call[0])).length, 0, 'refresh/URL restoration uses GET only');
assert.deepEqual(Array.from(current.relationOptions.value, row => row.value), ['Published']);
current.app.workspace.workersPaused = true;
assert.equal(current.canStart.value, false);
current.answerRelation.value = 'Published'; await current.operate('input'); await current.operate('resume');
assert.equal(current.calls.some(call => call[0] === 'input' || call[0] === 'resume'), false);
await current.operate('cancel'); assert.deepEqual(current.calls.find(call => call[0] === 'cancel'), ['cancel', 'T1', 3]);
assert.equal(current.task.value.state, 'cancelled', 'paused still permits cancellation');
current.close();

const sidebar = setup({ id: 'T1' }); await settle();
sidebar.rows.value = [task('T1', 'queued'), task('OTHER', 'queued')];
const callsBeforeAcceptance = sidebar.calls.length;
sidebar.accept({ ...task('T1', 'completed'), version: 8, budget: { limit: 8, used: 4, remaining: 4, expiresAt: null } });
assert.equal(sidebar.rows.value[0].state, 'completed', 'detail progress updates the same task in the existing sidebar');
assert.equal(sidebar.rows.value[0].budget.used, 4); assert.equal(sidebar.rows.value[0].version, 8);
assert.deepEqual(Array.from(sidebar.rows.value, row => row.id), ['T1', 'OTHER'], 'accept keeps the sidebar order');
assert.equal(sidebar.rows.value[1].state, 'queued', 'unselected rows retain their latest list snapshot');
assert.equal(sidebar.calls.length, callsBeforeAcceptance, 'accept adds no requests or polling');
const oldList = defer(); sidebar.api.listReadTasks = () => oldList.promise; const listing = sidebar.loadList();
oldList.resolve({ items: [task('T1', 'queued'), task('OTHER', 'queued')], total: 2, page: 1, size: 10 }); await listing;
assert.equal(sidebar.rows.value[0].version, 8, 'a delayed older list snapshot cannot regress the selected detail');
assert.equal(sidebar.rows.value[0].state, 'completed');
sidebar.close();

const input = setup({ id: 'T1' }); await settle(); input.answerRelation.value = 'Published';
await input.operate('input');
assert.deepEqual(JSON.parse(JSON.stringify(input.calls.find(call => call[0] === 'input'))),
  ['input', 'T1', { expectedVersion: 3, questionId: 'Q3', relationId: 'Published' }]);
assert.equal(input.task.value.budget.used, 5, 'input accepts the stored backend budget instead of resetting it');
input.accept({ ...task('T1', 'failed'), version: 7 }); await input.operate('resume');
assert.deepEqual(input.calls.find(call => call[0] === 'resume'), ['resume', 'T1', 7]);
const readsBeforeHistory = input.calls.length; input.context.ver = 'historical'; await settle();
assert.equal(input.available.value, false); assert.equal(input.task.value, null);
assert.equal(input.calls.length, readsBeforeHistory, 'historical view neither reads current task data nor sends operations');
input.close();

const pending = setup(); await settle();
pending.goal.value = '核对已捕获关系'; pending.relation.value = 'Published'; pending.state.nextCreate = defer();
const creating = pending.create(); await pending.create();
assert.equal(pending.calls.filter(call => call[0] === 'create').length, 1, 'busy prevents duplicate create');
assert.equal(pending.saved.get('rg.qa.readtask.pending.U1.8'), 'stable-create-key');
pending.state.nextCreate.reject(Error('network unknown')); await creating;
assert.equal(pending.pendingKey.value, 'stable-create-key'); assert.equal(pending.canStart.value, false);
await pending.recover(); assert.match(pending.recoveryMessage.value, /仍待确认/);
assert.equal(pending.calls.filter(call => call[0] === 'create').length, 1, 'lookup miss never creates automatically');
pending.state.lookup = [task('RECOVERED')]; await pending.recover(); await settle();
assert.equal(pending.route.query.task, 'RECOVERED'); assert.equal(pending.pendingKey.value, '');
assert.equal(pending.task.value.id, 'RECOVERED', 'the restored detail remains visible after the URL changes');
assert.equal(pending.saved.has('rg.qa.readtask.pending.U1.8'), false);
pending.close();

const rejected = setup(); await settle(); rejected.goal.value = '请选择其他关系';
for (const code of ['QA_TASK_RELATION_UNAVAILABLE', 'QA_TASK_CONTRACT_CHANGED', 'QA_TASK_BINDING_UNAVAILABLE', 'WORKSPACE_PAUSED']) {
  rejected.state.nextCreate = defer(); const attempt = rejected.create();
  rejected.state.nextCreate.reject({ status: 409, code, message: '明确拒绝创建：' + code }); await attempt;
  assert.equal(rejected.pendingKey.value, '', 'a definite business rejection clears the creation nonce');
  assert.match(rejected.error.value, /明确拒绝创建/); assert.equal(rejected.canStart.value, true);
}
rejected.state.nextCreate = defer(); const conflict = rejected.create();
rejected.state.nextCreate.reject({ status: 409, code: 'IDEMPOTENCY_CONFLICT', message: 'different original request' }); await conflict;
assert.equal(rejected.pendingKey.value, 'stable-create-key', 'an original-key conflict remains a recovery request');
assert.equal(rejected.canStart.value, false); rejected.close();

const missingService = setup(); await settle(); missingService.goal.value = '未更新服务';
missingService.api.listReadTasks = async () => { throw { status: 404, code: 'HTTP_404', message: 'Not Found' }; };
await missingService.loadList(); assert.match(missingService.serviceError.value, /任务服务尚不可用/);
await missingService.create(); assert.equal(missingService.calls.some(call => call[0] === 'create'), false);
missingService.error.value = '原操作结果仍需核对';
missingService.api.listReadTasks = async () => ({ items: [], total: 0, page: 1, size: 10 });
await missingService.loadList();
assert.equal(missingService.serviceError.value, '', 'a successful service probe removes its old 404');
assert.equal(missingService.serviceReady.value, true); assert.equal(missingService.canStart.value, true);
assert.equal(missingService.goal.value, '未更新服务'); assert.equal(missingService.error.value, '原操作结果仍需核对');
missingService.pendingKey.value = 'original-unconfirmed-key';
missingService.saved.set('rg.qa.readtask.pending.U1.8', 'original-unconfirmed-key');
const schemaMessage = '任务存储尚未就绪，请管理员审核并应用0068-0070任务增量迁移后重试';
missingService.api.listReadTasks = async () => { throw { status: 503, code: 'QA_TASK_SCHEMA_NOT_READY', message: schemaMessage }; };
await missingService.loadList();
assert.equal(missingService.serviceReady.value, false); assert.equal(missingService.serviceError.value, schemaMessage);
missingService.api.listReadTasks = async () => { throw { status: 500, code: 'INTERNAL_ERROR', message: '真实后端500' }; };
await missingService.loadList(); assert.equal(missingService.serviceError.value, '真实后端500', '500 replaces stale probe text without claiming a missing route or migration');
missingService.api.listReadTasks = async () => ({ items: [], total: 0, page: 1, size: 10 });
await missingService.loadList();
assert.equal(missingService.serviceError.value, ''); assert.equal(missingService.error.value, '原操作结果仍需核对');
assert.equal(missingService.goal.value, '未更新服务'); assert.equal(missingService.pendingKey.value, 'original-unconfirmed-key');
assert.equal(missingService.saved.get('rg.qa.readtask.pending.U1.8'), 'original-unconfirmed-key');
assert.equal(missingService.canStart.value, false, 'a service probe cannot remove an unknown-create fence');
assert.equal(missingService.calls.some(call => call[0] === 'create'), false, 'service recovery never resubmits a task');
missingService.close();

const schemaSubmit = setup(); await settle(); schemaSubmit.goal.value = '保留原目标'; schemaSubmit.state.nextCreate = defer();
const schemaCreating = schemaSubmit.create(); schemaSubmit.state.nextCreate.reject({ status: 503, code: 'QA_TASK_SCHEMA_NOT_READY', message: schemaMessage });
await schemaCreating;
assert.equal(schemaSubmit.goal.value, '保留原目标'); assert.equal(schemaSubmit.pendingKey.value, 'stable-create-key');
assert.equal(schemaSubmit.serviceError.value, schemaMessage);
await schemaSubmit.loadList(); assert.equal(schemaSubmit.serviceError.value, '');
assert.equal(schemaSubmit.pendingKey.value, 'stable-create-key');
assert.equal(schemaSubmit.calls.filter(call => call[0] === 'create').length, 1); schemaSubmit.close();

// Mount the installed Ant Form with the actual compiled creation markup, then submit its real form.
const AntForm = createRequire(import.meta.url)('ant-design-vue/lib/form/Form.js').default;
const formMarkup = sfc.descriptor.template.content.match(/<a-form layout="vertical"[\s\S]*?<\/a-form>/)[0];
const formRender = {}, compiledForm = compileTemplate({ source: formMarkup, filename: 'QaReadTaskPanel.vue', id: 'task-create' });
assert.deepEqual(compiledForm.errors, []);
runInNewContext(ts.transpileModule(compiledForm.code, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText,
  { exports: formRender, require: name => { assert.equal(name, 'vue'); return vue; } });
const renderer = vue.createRenderer({
  createElement: tag => ({ tag, props: {}, children: [] }),
  createText: text => ({ text, children: [] }), createComment: text => ({ text, children: [] }),
  setText: (node, text) => { node.text = text; }, setElementText: (node, text) => { node.text = text; },
  patchProp: (node, key, _old, value) => { node.props[key] = value; },
  parentNode: node => node.parent, nextSibling: node => node.parent?.children[node.parent.children.indexOf(node) + 1],
  insert: (node, parent, anchor) => {
    if (node.parent) node.parent.children.splice(node.parent.children.indexOf(node), 1);
    node.parent = parent; const index = anchor ? parent.children.indexOf(anchor) : -1;
    if (index < 0) parent.children.push(node); else parent.children.splice(index, 0, node);
  },
  remove: node => { if (node.parent) node.parent.children.splice(node.parent.children.indexOf(node), 1); },
});
const submitted = setup(); await settle(); submitted.goal.value = '实际表单提交回归';
const formApp = renderer.createApp({ setup: () => ({ ...submitted, catalogError: '' }), render: formRender.render });
formApp.component('a-form', AntForm);
for (const name of ['a-form-item', 'a-textarea', 'a-select', 'a-alert', 'a-checkbox', 'a-segmented']) {
  formApp.component(name, { render() { return vue.h('div', this.$slots.default?.()); } });
}
formApp.component('a-button', { props: ['htmlType', 'type'], render() { return vue.h('button', { type: this.htmlType }, this.$slots.default?.()); } });
const host = { children: [] }; formApp.mount(host);
const findForm = node => node.tag === 'form' ? node : node.children?.map(findForm).find(Boolean);
const findSubmit = node => node.tag === 'button' ? node : node.children?.map(findSubmit).find(Boolean);
assert.equal(findSubmit(host).props.type, 'submit'); assert.notEqual(findSubmit(host).props.disabled, true);
let prevented = false;
findForm(host).props.onSubmit({ preventDefault() { prevented = true; }, stopPropagation() {} });
await settle();
assert.equal(prevented, true);
assert.equal(submitted.calls.filter(call => call[0] === 'create').length, 1,
  'submitting the real Ant Form must emit finish and invoke the task POST exactly once');
assert.equal(submitted.task.value.id, 'CREATED'); formApp.unmount(); submitted.close();

const agent = setup({ id: 'G1' }); await settle();
let serverTask = { ...task('G1'), taskType: 'goal-agent-v1', goal: '核对当前数据并解释异常', goalRevision: 1,
  allowActions: false, messages: [], revisions: [{ revision: 1, goal: '核对当前数据并解释异常', at: 'now' }],
  question: { id: 'Q-goal-1', field: 'text', text: '请补充要核对的对象范围' },
  budget: { limit: 24, used: 4, remaining: 20, expiresAt: 'deadline', modelUsed: 2, modelLimit: 12,
    modelRemaining: 10, toolUsed: 3, toolLimit: 12, toolRemaining: 9 } };
const copy = value => JSON.parse(JSON.stringify(value));
agent.api.getReadTask = async () => copy(serverTask);
agent.api.messageReadTask = async (id, body) => {
  agent.calls.push(['message', id, body]);
  serverTask = { ...serverTask, version: serverTask.version + 1,
    messages: [...serverTask.messages, { id: body.clientMessageId, role: 'user', mode: body.mode, text: body.text, goalRevision: serverTask.goalRevision, at: 'now' }] };
  return copy(serverTask);
};
agent.api.inputReadTask = async (id, body) => {
  agent.calls.push(['goal-input', id, body]);
  serverTask = { ...serverTask, question: null, state: 'queued', version: serverTask.version + 1,
    messages: [...serverTask.messages, { id: body.clientMessageId, role: 'user', mode: 'supplement', text: body.text, goalRevision: serverTask.goalRevision, at: 'now' }] };
  return copy(serverTask);
};
agent.api.reviseReadTask = async (id, body) => {
  agent.calls.push(['revise', id, body]);
  serverTask = { ...serverTask, version: serverTask.version + 1, goalRevision: serverTask.goalRevision + 1,
    goal: body.goal, allowActions: body.allowActions, pendingAction: null,
    revisions: [...serverTask.revisions, { revision: serverTask.goalRevision + 1, goal: body.goal, at: 'now' }],
    messages: [...serverTask.messages, { id: body.clientMessageId, role: 'user', mode: 'revise', text: body.goal, goalRevision: serverTask.goalRevision + 1, at: 'now' }] };
  return copy(serverTask);
};
agent.api.pauseReadTask = async (id, version) => { agent.calls.push(['pause', id, version]); serverTask = { ...serverTask, state: 'paused', version: version + 1 }; return copy(serverTask); };
agent.accept(copy(serverTask)); agent.state.nextKey = 'followup-1'; agent.messageDraft.value = '解释已有证据，不改目标';
agent.task.value.state = 'waiting_confirmation'; assert.equal(agent.canRevise.value, true, 'a pending proposal can be replaced only through an explicit goal revision');
agent.task.value.state = 'unknown'; assert.equal(agent.canRevise.value, false, 'UNKNOWN retains the original goal/run until reconciled');
agent.task.value.state = 'waiting_action'; assert.equal(agent.canRevise.value, false);
agent.task.value.state = 'waiting_input';
agent.task.value.messages.push({ id: 'A-question', role: 'assistant', mode: 'reply', text: agent.task.value.question.text, goalRevision: 1, at: 'now' });
assert.equal(agent.assistantText.value, '', 'the current question is rendered once in the actionable input block');
await agent.submitText('followup');
assert.equal(agent.task.value.goal, '核对当前数据并解释异常'); assert.equal(agent.task.value.goalRevision, 1);
assert.equal(agent.calls.find(call => call[0] === 'message')[2].mode, 'followup');
assert.equal(agent.messageDraft.value, ''); assert.equal(agent.pendingText.value, null);
agent.state.nextKey = 'input-1'; agent.inputText.value = '只核对已发布的关系与当前捕获数据'; await agent.operate('input');
assert.equal(agent.calls.find(call => call[0] === 'goal-input')[2].questionId, 'Q-goal-1');
assert.equal(agent.task.value.goalRevision, 1); assert.equal(agent.task.value.budget.used, 4);
agent.openRevision(); assert.equal(agent.revisionActions.value, false);
agent.state.nextKey = 'revision-1'; agent.revisedGoal.value = '仅交付异常证据与无法确认项'; await agent.submitText('revise');
assert.equal(agent.task.value.goalRevision, 2); assert.equal(agent.task.value.goal, '仅交付异常证据与无法确认项');
assert.equal(agent.task.value.revisions[0].goal, '核对当前数据并解释异常'); assert.equal(agent.task.value.allowActions, false);
assert.equal(agent.task.value.budget.used, 4); assert.equal(agent.task.value.budget.expiresAt, 'deadline');
assert.equal(agent.task.value.budget.limit, 24, 'goal tasks retain the backend limit instead of the fixed inspection limit');
await agent.operate('pause'); assert.equal(agent.task.value.state, 'paused');
agent.state.nextKey = 'paused-followup'; agent.messageDraft.value = '暂停期间补充一个解释问题'; await agent.submitText('followup');
assert.equal(agent.task.value.state, 'paused', 'ordinary messages never resume a paused task');
const lostMessage = defer(); agent.api.messageReadTask = async (id, body) => { agent.calls.push(['lost-message', id, body]); return lostMessage.promise; };
agent.state.nextKey = 'message-unknown'; agent.messageDraft.value = '结果未知的原消息';
const sending = agent.submitText('followup'); await agent.submitText('followup'); lostMessage.reject(Error('unknown response')); await sending;
assert.equal(agent.calls.filter(call => call[0] === 'lost-message').length, 1);
assert.equal(agent.pendingText.value.id, 'message-unknown'); assert.equal(agent.messageDraft.value, '结果未知的原消息');
assert.doesNotMatch(agent.saved.get('rg.qa.readtask.pending.U1.8.message.G1'), /结果未知的原消息/);
serverTask.acceptedMessageIds = ['message-unknown'];
await agent.loadDetail(); assert.equal(agent.pendingText.value, null); assert.equal(agent.messageDraft.value, '');
agent.accept({ ...serverTask, state: 'completed', conclusion: { status: 'report_ready', summary: { status: 'report_ready', evidenceCount: 1 }, aiExplanation: '实际模型报告正文' } });
assert.equal(agent.conclusionLabel.value, '报告已交付'); assert.equal(agent.conclusionText.value, '实际模型报告正文');
agent.viewport.innerWidth = 900; agent.mount(); assert.equal(agent.compact.value, true); assert.equal(agent.listExpanded.value, false);
agent.close();

const focusPanel = setup({ id: 'T1' }); await settle(); let focused = 0;
focusPanel.compact.value = true; focusPanel.listExpanded.value = true;
focusPanel.listTrigger.value = { focus() { focused++; } };
focusPanel.closeTaskList(); assert.equal(focused, 0, 'focus waits for the closing animation');
focusPanel.afterTaskListChange(true); assert.equal(focused, 0);
focusPanel.afterTaskListChange(false); assert.equal(focused, 1, 'Escape/close returns focus to the task-list trigger');
focusPanel.accept(task('T1', 'completed')); focusPanel.afterTaskListChange(false);
assert.equal(focused, 1, 'background progress never moves focus');
focusPanel.toggleTaskList(); focusPanel.closeTaskList(); focusPanel.toggleTaskList(); focusPanel.afterTaskListChange(false);
assert.equal(focused, 1, 'a reopened drawer keeps its own focus'); focusPanel.close();

function checkHouseDrawerFocus(path, names, globals) {
  const script = parse(readFileSync(new URL(path, import.meta.url), 'utf8')).descriptor.scriptSetup.content;
  const tree = ts.createSourceFile('drawer.ts', script, ts.ScriptTarget.Latest, true);
  const nodes = tree.statements.filter(node => ts.isFunctionDeclaration(node) && names.includes(node.name?.text)
    || ts.isVariableStatement(node) && node.declarationList.declarations.some(item => item.name.getText(tree) === globals.flag));
  let count = 0; const api = {}, context = { ...globals.values, [globals.trigger]: vue.ref({ focus() { count++; } }) };
  runInNewContext(ts.transpileModule(nodes.map(node => node.getText(tree)).join('\n')
    + `\nexport { ${names.join(',')} };`, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText,
    { exports: api, ...context });
  api[names[0]](); assert.equal(count, 0); api[names[2]](false); assert.equal(count, 1);
  api[names[2]](false); assert.equal(count, 1, 'unrelated repeated lifecycle callbacks do not steal focus');
}
checkHouseDrawerFocus('../src/pages/qa/Workbench.vue', ['closeSessionList', 'toggleSessionList', 'afterSessionListChange'],
  { flag: 'returnSessionFocus', trigger: 'sessionListTrigger', values: { compactQa: vue.ref(true), sessionListOpen: vue.ref(true), taskMode: vue.ref(false) } });
checkHouseDrawerFocus('../src/layouts/AppLayout.vue', ['closeWorkbenchNavigation', 'toggleWorkbenchNavigation', 'afterNavigationChange'],
  { flag: 'returnNavigationFocus', trigger: 'navigationTrigger', values: { navigationDrawer: vue.ref(true), compactWorkbench: vue.ref(true), workbench: vue.ref(true), navigationCollapsed: vue.ref(true) } });

// Task confirmation uses the shared human dialog and binds the exact version/proposal digest.
const actionSource = readFileSync(new URL('../src/pages/qa/components/QaTaskAction.vue', import.meta.url), 'utf8');
const actionSfc = parse(actionSource), actionScript = compileScript(actionSfc.descriptor, { id: 'task-action' });
assert.deepEqual(compileTemplate({ source: actionSfc.descriptor.template.content, filename: 'QaTaskAction.vue',
  id: 'task-action', compilerOptions: { bindingMetadata: actionScript.bindings } }).errors, []);
function pureHelper(name) {
  const exports = {};
  runInNewContext(ts.transpileModule(readFileSync(new URL(`../src/pages/ops/${name}.ts`, import.meta.url), 'utf8'),
    { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports });
  return exports;
}
const actionEvents = [], actionUnmount = [], dialog = { request: null, pending: null,
  ask(value) { this.request = value; this.pending = defer(); return this.pending.promise; },
  settle(value) { this.pending?.resolve(value); this.pending = null; } };
const proposal = { proposalId: 'PA-unit', digest: 'd'.repeat(64), goalRevision: 1, operationKey: 'never-send-new-key',
  action: { name: '合成操作', conds: [{ name: '条件', expr: '受控表达式' }],
    writeback: { edits: [{ op: '修改', obj: 'Device', field: '评分' }], effects: [] } },
  input: { actionType: 'adjust', objKind: 'Device', objId: '1', expectedTypeVersion: 'v2', params: { score: 0, enabled: false, label: '原值', items: [1, 2] } },
  verification: { objectType: 'Device', objectId: '1', conditions: [{ field: 'score', equals: 0 }] },
  reason: '依据真实样例证据的合成建议', evidenceStepIds: ['s0002'] };
const actionProps = vue.reactive({ task: { ...task('G2', 'waiting_confirmation'), taskType: 'goal-agent-v1',
  goalRevision: 1, allowActions: false, pendingAction: proposal, actionRun: null, verificationOutcome: null }, disabled: false, paused: false });
const actionExports = {}, actionScope = vue.effectScope();
const actionDeps = { vue: { ...vue, onBeforeUnmount: fn => actionUnmount.push(fn) },
  '@/api/http': { currentApiContext: () => ({ ontologyId: '8' }) },
  '@/stores/confirm': { useConfirmStore: () => dialog },
  '@/pages/ops/actionReview': pureHelper('actionReview'), '@/pages/ops/localEffects': pureHelper('localEffects') };
actionScope.run(() => runInNewContext(ts.transpileModule(actionSfc.descriptor.scriptSetup.content
  + '\nexport { requestConfirmation, verificationText, blocked };', { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText,
  { exports: actionExports, defineProps: () => actionProps, defineEmits: () => (...event) => actionEvents.push(event),
    require: name => name.endsWith('.vue') ? {} : actionDeps[name] ?? (() => { throw Error(name); })() }));
await actionExports.requestConfirmation(); assert.equal(dialog.request, null, 'allowActions is required before opening a confirmation');
actionProps.task.actionSuggestions = true; actionProps.task.readOnlyConstraint = true;
await actionExports.requestConfirmation(); assert.equal(dialog.request, null, 'suggestions are not execution authorization and readonly blocks confirmation');
actionProps.task.readOnlyConstraint = false; actionProps.task.pendingAction.executionBlockedReason = '当前动作只给建议';
await actionExports.requestConfirmation(); assert.equal(dialog.request, null, 'the current execution policy blocks confirmation');
delete actionProps.task.pendingAction.executionBlockedReason; delete actionProps.task.actionSuggestions;
actionProps.task.allowActions = true;
const confirmed = actionExports.requestConfirmation();
assert.equal(dialog.request.irreversible, true);
assert.equal(dialog.request.fields.find(field => field.label === 'score').value, '0');
assert.equal(dialog.request.fields.find(field => field.label === 'enabled').value, 'false');
assert.equal(dialog.request.fields.find(field => field.label === 'items').value, '[1,2]');
assert.match(dialog.request.fields.find(field => field.label === '效果核验').value, /score = 0/);
dialog.settle(true); await confirmed;
assert.deepEqual(JSON.parse(JSON.stringify(actionEvents[0])), ['confirm', { expectedVersion: 3, proposalId: 'PA-unit', digest: 'd'.repeat(64) }]);
const staleConfirmation = actionExports.requestConfirmation(); actionProps.task.goalRevision = 2; await settle();
dialog.settle(true); await staleConfirmation; assert.equal(actionEvents.length, 1, 'a changed goal invalidates the old human dialog');
actionProps.task.goalRevision = 1; actionProps.task.version = 5; actionProps.task.actionRun = { runId: 'ACT-original', status: '成功', receipt: { extRef: 'receipt-1' } };
assert.equal(actionExports.verificationText.value, '目标效果待核验', 'a successful receipt does not prove the goal');
actionProps.task.verificationOutcome = { status: 'not_met', message: '受控读取仍未满足目标' };
assert.equal(actionExports.verificationText.value, '目标效果尚未达到');
actionProps.task.state = 'unknown'; actionProps.task.actionRun.status = '结果未知';
await actionExports.requestConfirmation(); assert.equal(actionEvents.length, 1, 'UNKNOWN retains the original run and offers no new confirmation');
actionProps.task.verificationOutcome = { status: 'unobservable' }; assert.equal(actionExports.verificationText.value, '当前无法核验目标效果');
const actionViewRender = {}, actionView = compileTemplate({ source: actionSfc.descriptor.template.content,
  filename: 'QaTaskAction.vue', id: 'task-action-receipt' });
runInNewContext(ts.transpileModule(actionView.code, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText,
  { exports: actionViewRender, require: () => vue });
actionProps.task.state = 'completed'; actionProps.task.pendingAction = null;
actionProps.task.actionRun = { runId: 'ACT-local', status: '成功', receipt: { extRef: null } };
actionProps.task.verificationOutcome = { status: 'verified' };
const localEffects = pureHelper('localEffects');
const receiptView = renderer.createApp({ setup: () => ({ task: vue.computed(() => actionProps.task),
  proposal: vue.computed(() => actionProps.task.pendingAction), run: vue.computed(() => ({ ...actionProps.task.actionRun.receipt, status: actionProps.task.actionRun.status })),
  disabled: false, verificationText: actionExports.verificationText, currentApiContext: () => ({ ontologyId: '8' }),
  actionPhaseText: localEffects.actionPhaseText, localEffectsText: localEffects.localEffectsText,
  show: JSON.stringify, emit() {} }), render: actionViewRender.render });
for (const name of ['a-tag', 'a-button', 'a-alert', 'router-link', 'ActionReview']) receiptView.component(name,
  { render() { return vue.h('div', this.$slots.default?.()); } });
const receiptHost = { children: [] }; receiptView.mount(receiptHost);
const textOf = node => (node.text ?? '') + (node.children?.map(textOf).join('') ?? '');
const receiptText = textOf(receiptHost);
assert.match(receiptText, /成功/); assert.match(receiptText, /外部回执编号/);
assert.match(receiptText, /未提供外部回执编号/); assert.doesNotMatch(receiptText, /尚无成功回执/);
receiptView.unmount();
actionProps.task.actionRun = null; actionProps.task.pendingAction = null; actionProps.task.suggestedAction = proposal;
actionProps.task.state = 'completed'; actionProps.task.actionSuggestions = true; actionProps.task.readOnlyConstraint = true;
const beforeSuggestionEvents = actionEvents.length;
await actionExports.requestConfirmation(); assert.equal(actionEvents.length, beforeSuggestionEvents, 'an archived suggestion has no executable confirmation entrance');
assert.match(actionExports.blocked.value, /建议|只读/);
actionUnmount.forEach(fn => fn()); actionScope.stop();

const reloadMap = new Map([['rg.qa.readtask.pending.U1.8', 'lost-response-key']]);
const reload = setup({ saved: reloadMap }); await settle();
assert.ok(reload.calls.some(call => call[0] === 'list' && call[2] === 'lost-response-key'));
assert.equal(reload.calls.some(call => call[0] === 'create'), false);
reload.close();

const crossed = setup(); await settle(); crossed.goal.value = '本体8原目标'; crossed.state.nextCreate = defer();
const oldCreate = crossed.create(); crossed.context.ontologyId = '9'; crossed.app.ontologyId = '9';
crossed.app.workspace = { id: 9, role: 'owner', workersPaused: false }; await settle();
crossed.state.nextCreate.resolve(task('PRIVATE-OLD')); await oldCreate; await settle();
assert.equal(crossed.task.value, null); assert.equal(crossed.route.query.task, '');
assert.equal(crossed.saved.get('rg.qa.readtask.pending.U1.8'), 'stable-create-key', 'old creation remains recoverable in its original workspace');
assert.equal(crossed.pendingKey.value, '');
crossed.route.query.task = 'T2'; await settle();
const oldRead = defer(); crossed.state.nextGet = oldRead; const late = crossed.loadDetail();
crossed.auth.user.code = 'U2'; await settle(); oldRead.resolve(task('PRIVATE-READ')); await late;
assert.equal(crossed.task.value.goal, 'U2:9', 'old user responses cannot overwrite the new user detail');
crossed.close();

const stale = setup({ id: 'T1' }); await settle(); const deferred = defer(); stale.state.nextGet = deferred;
const read = stale.loadDetail(); stale.app.workspaceLoading = true; deferred.resolve(task('OLD')); await read;
assert.equal(stale.task.value, null); assert.equal(stale.rows.value.length, 0);
stale.close();
const unavailable = setup({ storageFails: true }); await settle(); unavailable.goal.value = 'cannot recover'; await unavailable.create();
assert.equal(unavailable.calls.some(call => call[0] === 'create'), false); unavailable.close();

const apiCalls = [], apiExports = {}, apiContext = { ontologyId: '8', dataPurpose: 'review', ver: '', previewAs: '' };
const apiSource = readFileSync(new URL('../src/api/qaTasks.ts', import.meta.url), 'utf8');
runInNewContext(ts.transpileModule(apiSource, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText,
  { exports: apiExports, require: () => ({ currentApiContext: () => apiContext,
    apiClient: () => ({ isReal: () => true, get: async (path, options) => apiCalls.push({ method: 'GET', path, options }),
      post: async (path, body, options) => apiCalls.push({ method: 'POST', path, body, options }) }) }) });
await apiExports.createReadTask({ goal: '核查', readMode: 'current' }, 'stable-key');
await apiExports.listReadTasks(1, 'stable-key'); await apiExports.getReadTask('T1');
await apiExports.inputReadTask('T1', { expectedVersion: 3, questionId: 'Q3', relationId: 'Published' });
await apiExports.resumeReadTask('T1', 4); await apiExports.cancelReadTask('T1', 5);
await apiExports.pauseReadTask('G1', 6);
await apiExports.messageReadTask('G1', { expectedVersion: 6, clientMessageId: 'msg-original', text: '解释证据', mode: 'followup' });
await apiExports.reviseReadTask('G1', { expectedVersion: 7, clientMessageId: 'rev-original', goal: '明确新目标', allowActions: false });
await apiExports.confirmTaskAction('G1', { expectedVersion: 8, proposalId: 'PA-unit', digest: 'bound-digest' });
await apiExports.queryTaskAction('G1', 9);
assert.equal(apiCalls[0].options.headers['Idempotency-Key'], 'stable-key');
assert.equal(apiCalls[1].method, 'GET'); assert.equal(apiCalls[1].options.query.requestKey, 'stable-key');
assert.ok(apiCalls.every(call => call.options.headers['X-Ontology-Id'] === '8' && call.options.headers['X-Data-Purpose'] === 'review'));
assert.deepEqual(JSON.parse(JSON.stringify(apiCalls[4].body)), { expectedVersion: 4 });
assert.equal(apiCalls.at(-1).path, '/tasks/G1:action-status');
assert.deepEqual(JSON.parse(JSON.stringify(apiCalls.at(-2).body)), { expectedVersion: 8, proposalId: 'PA-unit', digest: 'bound-digest' });
assert.equal(apiCalls.some(call => call.path.includes('/machine/actions')), false, 'task UI never bypasses the original task/action authorization boundary');
const workbench = readFileSync(new URL('../src/pages/qa/Workbench.vue', import.meta.url), 'utf8');
assert.match(workbench, /QaUnifiedWorkbench v-if="sess.real"/);
assert.doesNotMatch(workbench, /a-segmented|QaReadTaskPanel/, 'the primary entry is one conversation; the fixed inspection maintenance panel stays separate');
assert.match(source, /固定关系核查/);
assert.match(workbench, /route\.query\.task \|\| route\.query\.confirm/);
for (const name of ['QaTaskList', 'QaTaskAction']) {
  const parsed = parse(readFileSync(new URL(`../src/pages/qa/components/${name}.vue`, import.meta.url), 'utf8'));
  const bindings = compileScript(parsed.descriptor, { id: name });
  assert.deepEqual(compileTemplate({ source: parsed.descriptor.template.content, filename: `${name}.vue`, id: name,
    compilerOptions: { bindingMetadata: bindings.bindings } }).errors, []);
}
console.log('Task UI/API contracts passed with controlled responses: fixed inspection, goal followups/revisions, shared confirmation, UNKNOWN receipts, independent verification, scope recovery and drawers.');
