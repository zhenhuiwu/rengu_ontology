// Actual public-chat state with controlled promises; no HTTP, model, browser or database.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';
import { renderToString } from 'vue/server-renderer';

function moduleAt(path, deps, globals = {}) {
  const source = readFileSync(new URL(path, import.meta.url), 'utf8');
  const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
  const exports = {};
  runInNewContext(js, { exports, AbortController, Error, URL, ...globals, require: key => { assert.ok(key in deps, key); return deps[key]; } });
  return exports;
}
const network = [];
let reply = { ok: true, json: async () => ({ workspaces: [], selected: null }) };
const apiModule = moduleAt('../src/agent/api.ts', {}, { window: { location: { href: 'https://example.test/agent.html' } }, fetch: async (url, options) => {
  network.push({ url, options }); return reply;
} });
await apiModule.publicApi.config('', new AbortController().signal);
await apiModule.publicApi.create('4', new AbortController().signal);
await apiModule.publicApi.ask('4', `P_${'a'.repeat(43)}`, '空会话问题', new AbortController().signal, null);
await apiModule.publicApi.session('4', `P_${'a'.repeat(43)}`, new AbortController().signal, true);
assert.equal(network[0].url, 'https://example.test/api/agent/v1/config');
assert.equal(apiModule.publicApiUrl('/config', 'https://example.test/rengu/agent.html?ontology=4'), 'https://example.test/rengu/api/agent/v1/config', 'subpath stays on the same origin and deployment directory');
assert.equal(network[0].options.credentials, 'omit');
assert.equal(network[0].options.cache, 'no-store');
assert.deepEqual(Object.keys(network[0].options.headers), [], 'no platform identity headers');
assert.equal(JSON.parse(network[1].options.body).ontologyId, 4, 'strict backend integer contract');
assert.equal(JSON.parse(network[2].options.body).expectedHead, null, 'new public callers explicitly fence an empty conversation');
assert.ok(network[3].url.endsWith('&settled=true'), 'recovery reads wait for the generation lock');
reply = { ok: false, status: 404, json: async () => ({ detail: 'Not Found' }) };
await assert.rejects(apiModule.publicApi.config('', new AbortController().signal), /公开问数服务尚未就绪/);
reply = { ok: false, status: 404, json: async () => ({ code: 'NOT_FOUND', message: '本体尚未公开' }) };
await assert.rejects(apiModule.publicApi.config('4', new AbortController().signal), /本体尚未公开/, 'business refusal remains intact');

const stateModule = moduleAt('../src/agent/useAgentChat.ts', { vue, './api': apiModule });
const workspaces = [{ id: '4', label: '公开本体四' }, { id: '5', label: '公开本体五' }];
const configCalls = [], creates = [], asks = [], restores = [];
let sessionFailure = null, sessionGate = null;
function deferred() { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; }
async function flush() { for (let i = 0; i < 8; i++) await Promise.resolve(); }
const session = (ontologyId, marker) => ({ ontologyId, id: `P_${marker.repeat(43)}`, title: '新会话', turns: [] });
const api = {
  config: async id => { configCalls.push(id); return { workspaces, selected: workspaces.find(w => w.id === id) ?? null }; },
  create: (id, signal) => { const task = { id, signal, ...deferred() }; creates.push(task); return task.promise; },
  ask: (ontologyId, id, question, signal, expectedHead) => { const task = { ontologyId, id, question, signal, expectedHead, ...deferred() }; asks.push(task); return task.promise; },
  session: (id, code, signal, settled) => {
    restores.push({ id, code, signal, settled });
    if (sessionGate) { const gate = sessionGate; sessionGate = null; return gate.promise; }
    if (sessionFailure) { const error = sessionFailure; sessionFailure = null; return Promise.reject(error); }
    return Promise.resolve(session(id, id === '5' ? 'b' : 'a'));
  },
};
const saved = new Map();
const pointerKey = id => `rengu-agent:public-session:${id}`;
const storage = { getItem: key => saved.get(key) ?? null, setItem: (key, value) => saved.set(key, value), removeItem: key => saved.delete(key) };
const chat = stateModule.createAgentChat(api, storage);
await chat.load(undefined);
assert.equal(configCalls.at(-1), '', 'missing ontology loads choices without selecting a default');
assert.equal(chat.ontologyId.value, '');
await chat.load(['4', '5']);
assert.match(chat.error.value, /本体编号无效/);
assert.equal(configCalls.length, 1, 'ambiguous ontology is rejected locally');
await chat.load('99');
assert.equal(chat.config.value, null, 'unpublished ontology never mounts a conversation');
await chat.load('4');
chat.draft.value = '第一次提问';
const cancelledCreate = chat.send();
const oldCreate = creates.at(-1);
chat.newSession();
assert.equal(oldCreate.signal.aborted, true);
oldCreate.resolve(session('4', 'a')); await cancelledCreate;
assert.equal(asks.length, 0, 'late creation cannot start an ask after new conversation');
assert.equal(saved.size, 0);

const firstAsk = chat.send('本体四的问题');
creates.at(-1).resolve(session('4', 'a')); await flush();
const late = asks.at(-1);
await chat.load('5');
assert.equal(late.signal.aborted, true);
late.resolve({ turnId: 'old', turn: { id: 'old', kind: 'answer', question: '旧问题', answer: { card: 'table', text: '旧本体回答' } } });
await firstAsk;
assert.equal(chat.ontologyId.value, '5'); assert.equal(chat.turns.value.length, 0);

const nextAsk = chat.send('本体五的问题');
creates.at(-1).resolve(session('5', 'b')); await flush();
asks.at(-1).resolve({ turnId: 'new', turn: { id: 'new', kind: 'answer', question: '本体五的问题', answer: { card: 'clarify', text: '请明确范围' } } });
await nextAsk;
assert.equal(chat.turns.value[0].id, 'new');
assert.equal(asks.at(-1).expectedHead, null);
assert.deepEqual(JSON.parse(saved.get(pointerKey('5'))), { ontologyId: '5', sessionId: session('5', 'b').id }, 'only public scope and random session pointer are stored');
assert.equal(saved.size, 2, 'creating in ontology five preserves the ontology four pointer');
const restored = stateModule.createAgentChat(api, storage);
await restored.load('5');
assert.equal(restored.sessionId.value, session('5', 'b').id); assert.equal(restores.at(-1).id, '5');
const pointer = JSON.parse(saved.get(pointerKey('5')));
sessionFailure = new apiModule.PublicApiError(500, '暂时不可用');
await restored.load('5');
assert.deepEqual(JSON.parse(saved.get(pointerKey('5'))), pointer, 'a temporary 500 keeps the scoped restore pointer');
assert.match(restored.error.value, /暂时不可用/);
await restored.load('5');
assert.equal(restored.sessionId.value, pointer.sessionId, 'retry after 500 requests the same public session');
sessionFailure = new TypeError('Failed to fetch');
await restored.load('5');
assert.deepEqual(JSON.parse(saved.get(pointerKey('5'))), pointer, 'a network failure keeps the scoped restore pointer');
await restored.load('5');
assert.equal(restored.sessionId.value, pointer.sessionId, 'retry after a network failure requests the same public session');
const lateSession = deferred(); sessionGate = lateSession;
const lateRestore = restored.load('5'); await flush();
const switchedOntology = restored.load('4');
lateSession.reject(new apiModule.PublicApiError(500, '迟到的本体五失败'));
await lateRestore; await switchedOntology;
assert.deepEqual(JSON.parse(saved.get(pointerKey('5'))), pointer, 'a late failure from the previous ontology must not delete the saved pointer');
assert.equal(restored.sessionId.value, session('4', 'a').id, 'returning to ontology four restores its own pointer');
await restored.load('5');
assert.equal(restored.sessionId.value, pointer.sessionId);

const failed = restored.send('模型不可用时的问题');
asks.at(-1).reject(new Error('模型服务暂不可用')); await failed;
assert.equal(restored.turns.value.length, 0, 'failure produces no mock answer');
assert.equal(restored.draft.value, '模型不可用时的问题');
assert.match(restored.error.value, /模型服务暂不可用/);
assert.equal(restores.at(-1).settled, true);
const syncGate = deferred(); sessionGate = syncGate;
const uncertain = restored.send('响应丢失但已保存的问题');
const beforeRecovery = asks.length;
asks.at(-1).reject(new TypeError('response lost')); await flush();
assert.equal(restored.needsSync.value, true); assert.equal(restored.loading.value, true);
await restored.send('不能越过同步'); assert.equal(asks.length, beforeRecovery);
syncGate.reject(new Error('sync unavailable')); await uncertain;
assert.equal(restored.needsSync.value, true); assert.equal(restored.sending.value, false);
assert.match(restored.error.value, /会话同步失败/);
await restored.send('失败后仍不能发送'); assert.equal(asks.length, beforeRecovery);
const recoveredTurn = { id: 'COMMITTED-TURN', question: '响应丢失但已保存的问题', kind: 'answer', answer: { card: 'text', text: '真实持久回答' } };
const retryGate = deferred(); sessionGate = retryGate;
const syncRetry = restored.syncSession();
restored.draft.value = '同步期间输入的新草稿';
retryGate.resolve({ ...session('5', 'b'), turns: [recoveredTurn] }); await syncRetry;
assert.equal(restored.needsSync.value, false); assert.equal(restored.error.value, '');
assert.equal(restored.draft.value, '同步期间输入的新草稿');
const clearGate = deferred(); sessionGate = clearGate;
const confirmed = restored.send('自动恢复的原问题');
assert.equal(asks.at(-1).expectedHead, 'COMMITTED-TURN', 'next public POST uses the recovered visible head');
asks.at(-1).reject(new Error('done lost')); await flush();
clearGate.resolve({ ...session('5', 'b'), turns: [recoveredTurn, { ...recoveredTurn, id: 'NEXT-TURN', question: '自动恢复的原问题' }] }); await confirmed;
assert.equal(restored.draft.value, '', 'a committed answer clears the automatically restored question');
assert.equal(restored.error.value, '');
const staleGate = deferred(); sessionGate = staleGate;
const staleAsk = restored.send('旧本体同步中的问题'); asks.at(-1).reject(new Error('old connection')); await flush();
await restored.load('4'); restored.draft.value = '本体四的新草稿';
staleGate.resolve({ ...session('5', 'b'), turns: [recoveredTurn] }); await staleAsk;
assert.equal(restored.ontologyId.value, '4'); assert.equal(restored.draft.value, '本体四的新草稿');
assert.equal(restored.needsSync.value, false); assert.equal(restored.error.value, '', 'late reconciliation cannot rewrite another ontology');
sessionFailure = new apiModule.PublicApiError(404, '公开会话不存在');
await restored.load('5');
assert.equal(saved.has(pointerKey('5')), false, 'a confirmed 404 removes only the current ontology pointer');
assert.equal(saved.has(pointerKey('4')), true);
assert.match(restored.error.value, /上次会话已失效/);
chat.dispose(); restored.dispose();

// A legacy pointer migrates only when its exact ontology is selected.
saved.clear(); saved.set('rengu-agent:public-session', JSON.stringify({ ontologyId: '4', sessionId: session('4', 'a').id }));
const migrating = stateModule.createAgentChat(api, storage);
await migrating.load('5'); assert.equal(migrating.sessionId.value, ''); assert.equal(saved.has('rengu-agent:public-session'), true);
await migrating.load('4'); assert.equal(migrating.sessionId.value, session('4', 'a').id);
assert.equal(saved.has('rengu-agent:public-session'), false); assert.equal(saved.has(pointerKey('4')), true);
migrating.newSession(); assert.equal(saved.has(pointerKey('4')), false); migrating.dispose();
saved.set('rengu-agent:public-session', JSON.stringify({ ontologyId: '4', sessionId: session('4', 'a').id }));
const readOnlyStorage = { ...storage, setItem() { throw Error('quota unavailable'); } };
const blockedMigration = stateModule.createAgentChat(api, readOnlyStorage);
await blockedMigration.load('4');
assert.equal(blockedMigration.sessionId.value, session('4', 'a').id, 'a migration write failure cannot erase a readable old session');
assert.equal(saved.has('rengu-agent:public-session'), true); blockedMigration.dispose();

// Execute the real answer SFC computeds with controlled turns; no chart renderer or model.
const answerFile = readFileSync(new URL('../src/agent/AgentAnswer.vue', import.meta.url), 'utf8');
const { descriptor, errors } = parse(answerFile);
assert.equal(errors.length, 0);
compileScript(descriptor, { id: 'agent-answer' });
assert.equal(compileTemplate({ source: descriptor.template.content, filename: 'AgentAnswer.vue', id: 'agent-answer', compilerOptions: { expressionPlugins: ['typescript'] } }).errors.length, 0);
function answerState(question, answer) {
  const exports = {};
  const props = vue.reactive({ turn: { id: 'controlled', kind: 'answer', question, answer }, busy: false, navy: false, clarifyDisabled: false }), emitted = [];
  const code = ts.transpileModule(`${descriptor.scriptSetup.content}\nObject.assign(exports, { view, showTable, chartData, rows, chartOption, clarify });`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
  runInNewContext(code, { exports, defineProps: () => props, defineEmits: () => (...args) => emitted.push(args), require: key => key === 'vue' ? vue : key === '@/utils/dateTime' ? moduleAt('../src/utils/dateTime.ts', {}) : key === 'echarts/core' ? { use() {} } : {} });
  return { ...exports, props, emitted };
}
const statsTable = { id: 'controlled', title: '按状态统计', columns: [{ key: 'status', title: '状态' }, { key: 'count', title: '数量' }], items: [{ status: '搜救中', count: 3 }], total: 1 };
for (const [question, expected] of [['不限定时间，按状态统计数量，用柱状图显示', 'bar'], ['用柱形图显示', 'bar'], ['用条形图显示', 'bar'], ['用折线图显示', 'line'], ['按状态统计数量', 'table'], [undefined, 'table']]) {
  const state = answerState(question, { card: 'table', text: '真实结果', table: statsTable });
  assert.equal(state.view.value, expected);
  assert.ok(state.chartData.value);
  assert.equal(state.showTable.value, true);
}
const singleton = value => ({ id: 'controlled', title: '查询结果', columns: [{ key: 'value', title: '结果' }], items: [{ value }], total: 1 });
assert.equal(answerState('有哪些对象类型', { text: '事件、任务', table: singleton('事件、任务') }).showTable.value, false);
assert.equal(answerState('数量', { text: '数量为 3', table: singleton(3) }).showTable.value, true);
assert.equal(answerState('数量', { text: '3', table: singleton(3) }).showTable.value, true, 'numeric result is not identical to string prose');
assert.equal(answerState('对象', { text: '事件', table: singleton('事件 ') }).showTable.value, true, 'only exact string equality hides a table');
assert.equal(answerState('对象', { text: '事件', table: { ...singleton('事件'), total: 2 } }).showTable.value, true, 'one visible row of a larger result is not a duplicate singleton');
assert.equal(answerState('对象', { text: '事件', table: { ...singleton('事件'), items: [{ value: '事件' }, { value: '任务' }], total: 2 } }).showTable.value, true);
const timestamp = '2026-11-05T07:14:07.710833+00:00';
const temporalTable = { ...statsTable, columns: [{ key: 'at', title: '时间', dataType: 'timestamp' }, { key: 'n', title: '数量' }], items: [{ at: timestamp, n: 2 }] };
const displayed = answerState('折线图', { card: 'table', table: temporalTable });
assert.equal(displayed.rows.value[0].at, '2026-11-05 15:14:07');
assert.equal(temporalTable.items[0].at, timestamp);
assert.equal(displayed.chartData.value.names[0], timestamp);
assert.equal(displayed.chartOption.value.xAxis.axisLabel.formatter(timestamp), '2026-11-05 15:14:07');
assert.equal(displayed.chartOption.value.xAxis.axisPointer.label.formatter({ value: timestamp }), '2026-11-05 15:14:07');
assert.equal(displayed.chartOption.value.series[0].data[0], 2);
displayed.props.turn.answer.table.columns[0].dataType = 'text';
assert.equal(displayed.rows.value[0].at, timestamp, 'explicit text columns preserve identifiers');
const clarification = answerState('待澄清', { card: 'clarify' });
clarification.props.clarifyDisabled = true; clarification.clarify('旧选项'); assert.equal(clarification.emitted.length, 0);
clarification.props.clarifyDisabled = false; clarification.props.busy = true; clarification.clarify('发送中'); assert.equal(clarification.emitted.length, 0);
clarification.props.busy = false; clarification.clarify('最新选项'); assert.equal(clarification.emitted[0][1], '最新选项');
const chatFile = readFileSync(new URL('../src/agent/AgentChat.vue', import.meta.url), 'utf8');
assert.ok(chatFile.includes(':clarify-disabled="loading || needsSync || turn.id !== turns[turns.length - 1]?.id"'));
const sourceTemplate = descriptor.template.content.match(/<div v-if="turn.answer\?\.sourceLabel"[^>]*>[\s\S]*?<\/div>/)[0];
const sourceRender = {};
runInNewContext(ts.transpileModule(compileTemplate({ source: sourceTemplate, filename: 'AgentAnswer.vue', id: 'source' }).code, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports: sourceRender, require: () => vue });
for (const sourceLabel of ['本会话与模型知识', undefined]) {
  const app = vue.createSSRApp({ setup: () => ({ turn: { answer: { sourceLabel } } }), render: sourceRender.render });
  assert.equal((await renderToString(app)).includes('来源：本会话与模型知识'), !!sourceLabel);
}
console.log('Public agent passed: expectedHead/settled recovery, no duplicate POST, scoped pointer/legacy migration, stale/draft fences, chart and answer presentation (controlled dependencies only).');
