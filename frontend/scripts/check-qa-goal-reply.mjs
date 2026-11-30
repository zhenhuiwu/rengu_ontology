import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { parse, compileTemplate } from '@vue/compiler-sfc';

const compilerOptions = { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 };
const replySource = readFileSync(new URL('../src/pages/qa/goalReply.ts', import.meta.url), 'utf8');
const timeHelpers = {};
runInNewContext(ts.transpileModule(readFileSync(new URL('../src/utils/dateTime.ts', import.meta.url), 'utf8'), { compilerOptions }).outputText, { exports:timeHelpers });
const helpers = {};
runInNewContext(ts.transpileModule(replySource, { compilerOptions }).outputText, { exports: helpers, require: name => name==='@/utils/dateTime' ? timeHelpers : {} });
const task = () => ({
  id: 'goal-1', version: 7, goalRevision: 1, goal: '为打印机建单并指派', state: 'waiting_input',
  steps: [{ state: 'completed', goalRevision: 1, result: { items: [{ id: 'person-1', name: '张工' }] } }],
  goalRuntime: {
    phase: 'plan_ready', mode: 'plan',
    plan: { steps: [
      { id: 'read', name: '核验建单前提', tool: 'inspect_operation', arguments: {} },
      { id: 'open', name: '建立维修工单', tool: 'office_operation', arguments: { assetId: 'asset-1', operation: 'open_ticket', priority: 'high' } },
      { id: 'assign', name: '指派维修人', tool: 'office_operation', arguments: { assetId: 'asset-1', operation: 'assign_ticket', assignee: 'person-1' } },
    ] },
    lastAcceptance: { kind: 'office_ticket', evidence: {
      assets: [{ id: 'asset-1', name: '会议室打印机' }],
      tickets: { 'asset-1': { id: 'ticket-1', assetId: 'asset-1', assignee: 'person-1', priority: 'high', status: 'assigned' } },
    } },
  },
});
const approval = helpers.approvalOperations(task());
assert.equal(approval.length, 2);
assert.equal(approval[0].detail, '会议室打印机 · 高优先级');
assert.equal(approval[1].detail, '会议室打印机 · 维修人 张工');
const complete = task();
complete.state = 'completed';
complete.goalRuntime.phase = 'achieved';
complete.conclusion = { aiExplanation: '已核实打印机位置为三楼会议室。' };
assert.equal(helpers.goalAnswer(complete), complete.conclusion.aiExplanation);
complete.state = 'running';
assert.equal(helpers.goalAnswer(complete), '');

const limited = task();
limited.state = 'waiting_action';
limited.goalRuntime.phase = 'read_rate_limited';
limited.nextWakeAt = '2026-11-21T02:15:30Z';
assert.equal(helpers.goalReadWait(limited), '等待读取额度恢复，预计 2026-11-21 10:15:30 自动继续。');
limited.nextWakeAt = null;
assert.equal(helpers.goalReadWait(limited), '读取额度恢复后将自动继续。');
limited.state = 'paused';
assert.equal(helpers.goalReadWait(limited), '', 'an explicitly paused goal does not promise automatic continuation');

const source = readFileSync(new URL('../src/pages/qa/components/QaGoalReply.vue', import.meta.url), 'utf8');
const { descriptor } = parse(source);
assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename: 'QaGoalReply.vue', id: 'test' }).errors, []);
for (const removed of ['GoalWorld', 'GoalCriterion', 'GoalPlanValidation', '完整目标与约束']) assert.equal(source.includes(removed), false);
const script = ts.transpileModule(`${descriptor.scriptSetup.content}\nexport { control, reply, busy, answer, status, choose, replyLimit, replyTooLong, issue, scopeQuestion, question };`, { compilerOptions }).outputText;
function harness(api = {}, officeApi = {}) {
  const props = vue.reactive({ task: task(), disabled: false });
  const context = { ontologyId: '23' }, events = [], calls = [];
  const exports = {};
  const originals = {
    vue: { ...vue, watch() {}, onBeforeUnmount() {} },
    '@ant-design/icons-vue': {},
    '@/stores/auth': { useAuthStore: () => ({ canBuildOntology: true }) },
    '@/stores/app': { useAppStore: () => ({ openBuildConversation() {} }) },
    '@/api/autoOntologyPlans': {},
    '@/api/goals': {
      approve: async value => { calls.push(['approve', value.id, value.version]); return { ...value, version: value.version + 1 }; },
      answer: async (value, text) => { calls.push(['answer', text]); return { ...value, version: value.version + 1 }; },
      ...api,
    },
    '@/api/office': {
      approve: async value => { calls.push(['office-approve', value.id, value.version, value.officeGoal.planHash]); return { ...value, version: value.version + 1 }; },
      answer: async (value, text) => { calls.push(['office-answer', value.id, value.version, text]); return { ...value, version: value.version + 1 }; },
      ...officeApi,
    },
    '@/api/http': { currentApiContext: () => context },
    '@/api/qaTasks': {
      pauseReadTask: async (id, version) => { calls.push(['pause', id, version]); return { ...props.task, id, version: version + 1, state: 'paused' }; },
      resumeReadTask: async (id, version) => { calls.push(['resume', id, version]); return { ...props.task, id, version: version + 1, state: 'queued' }; },
      cancelReadTask: async (id, version) => { calls.push(['cancel', id, version]); return { ...props.task, id, version: version + 1, state: 'cancelled' }; },
    },
    '../goalReply': helpers,
  };
  runInNewContext(script, {
    exports, require: name => originals[name], defineProps: () => props,
    defineEmits: () => (...args) => events.push(args),
  });
  return { ...exports, props, context, calls, events };
}
const h = harness();
await h.control('approve');
assert.deepEqual(h.calls, [['approve', 'goal-1', 7]]);
assert.equal(h.events[0][0], 'update');
assert.equal(h.events[0][1].version, 8);
const scopeQuestion = harness();
scopeQuestion.props.task.goalRuntime.phase = 'clarifying';
scopeQuestion.props.task.goalRuntime.questionKind = 'scope';
scopeQuestion.props.task.goalRuntime.domain = 'office-maintenance';
scopeQuestion.props.task.goalRuntime.question = '请提供read_scope中OA-opaque-id的写入范围，GOAL_WRITE_SCOPE拒绝';
assert.equal(scopeQuestion.scopeQuestion.value, true);
assert.equal(scopeQuestion.status.value, '请选择这次要处理的对象。');
scopeQuestion.reply.value = 'OA-opaque-id';
await scopeQuestion.control('answer');
assert.equal(scopeQuestion.calls.length, 0, 'typed text cannot bind an execution scope');
scopeQuestion.props.task.goalRuntime.questionKind = 'fact';
scopeQuestion.props.task.goalRuntime.question = '设备出现了什么故障？';
assert.equal(scopeQuestion.scopeQuestion.value, false);
assert.equal(scopeQuestion.status.value, '设备出现了什么故障？');
assert.match(descriptor.template.content, /v-if="scopeQuestion"[\s\S]*?选择对象[\s\S]*?<\/div>\s*<div v-else-if="question"/);
h.props.disabled = true;
await h.control('approve');
assert.equal(h.calls.length, 1);
let release;
const deferred = new Promise(resolve => { release = resolve; });
const stale = harness({ approve: () => deferred });
const pending = stale.control('approve');
stale.context.ontologyId = '24';
release({ ...stale.props.task, version: 8 });
await pending;
assert.equal(stale.events.length, 0);
const legacy = harness();
legacy.props.task.goalRuntime = null;
legacy.props.task.question = { id: 'question-1', text: '选择一个关系', options: ['A', 'A', 'B'] };
legacy.choose('A');
assert.equal(legacy.events[0][0], 'choose');
assert.equal(legacy.events[0][1].questionId, 'question-1');
assert.equal(legacy.events[0][1].expectedTaskVersion, 7);
legacy.choose('unlisted');
assert.equal(legacy.events.length, 1);
legacy.reply.value = '补充信息';
await legacy.control('answer');
assert.deepEqual(legacy.events[1], ['supplement', '补充信息']);
legacy.reply.value = '长'.repeat(501);
await legacy.control('answer');
assert.equal(legacy.replyLimit.value, 500);
assert.equal(legacy.replyTooLong.value, true);
assert.match(legacy.issue.value, /500/);
assert.equal(legacy.events.length, 2, 'overlong legacy supplements stay visible and cannot silently submit');
assert.equal(h.replyLimit.value, 4000);
const oldOffice = harness();
oldOffice.props.task.goalRuntime = null;
oldOffice.props.task.officeGoal = {
  mode: 'plan', stage: 'plan_ready', outcome: 'assigned', assetIds: ['asset-1'], planHash: 'a'.repeat(64),
  memberSearches: [{ items: [{ id: 'old-person', name: '李工' }] }],
  plan: { summary: '为会议室打印机建单并指派', priority: 'high', steps: [
    { id: 'open', operation: 'open_ticket', title: '打印机维修', assetId: 'asset-1', dependsOn: [] },
    { id: 'assign', operation: 'assign_ticket', assignee: 'old-person', assetId: 'asset-1', dependsOn: ['open'] },
  ] },
};
oldOffice.props.task.steps.push({ state: 'completed', goalRevision: 1, result: {
  observed: { assets: [{ id: 'asset-1', name: '会议室打印机' }] },
} });
const oldOperations = helpers.approvalOperations(oldOffice.props.task);
assert.equal(oldOperations[0].title, '建立维修工单');
assert.equal(oldOperations[0].detail, '会议室打印机 · 工单 打印机维修 · 高优先级');
assert.equal(oldOperations[1].detail, '会议室打印机 · 维修人 李工');
assert.equal(oldOffice.status.value, '等待你的审批');
await oldOffice.control('approve');
assert.deepEqual(oldOffice.calls[0], ['office-approve', 'goal-1', 7, 'a'.repeat(64)]);
assert.equal(oldOffice.events[0][0], 'update');
oldOffice.props.task.officeGoal.stage = 'clarifying';
oldOffice.props.task.officeGoal.question = '请说明设备故障。';
assert.equal(oldOffice.status.value, '请说明设备故障。');
assert.equal(oldOffice.replyLimit.value, 1000);
oldOffice.reply.value = '长'.repeat(1001);
await oldOffice.control('answer');
assert.equal(oldOffice.calls.length, 1);
assert.match(oldOffice.issue.value, /1000/);
oldOffice.reply.value = '打印时卡纸。';
await oldOffice.control('answer');
assert.deepEqual(oldOffice.calls[1], ['office-answer', 'goal-1', 7, '打印时卡纸。']);
oldOffice.props.task.officeGoal.stage = 'waiting_feedback';
assert.equal(oldOffice.status.value, '正在等待维修反馈与验收，反馈后会继续处理。');
await oldOffice.control('pause');
assert.deepEqual(oldOffice.calls[2], ['pause', 'goal-1', 7]);
await oldOffice.control('resume');
assert.deepEqual(oldOffice.calls[3], ['resume', 'goal-1', 7]);
await oldOffice.control('cancel');
assert.deepEqual(oldOffice.calls[4], ['cancel', 'goal-1', 7]);
oldOffice.props.task.state = 'completed';
oldOffice.props.task.conclusion = { aiExplanation: '已按实际工单记录核验全部目标条件。' };
assert.equal(oldOffice.answer.value, oldOffice.props.task.conclusion.aiExplanation);
legacy.props.task.evidenceUnavailable = '当前身份不可查看';
legacy.props.task.state = 'completed';
legacy.props.task.conclusion = { aiExplanation: 'private result' };
assert.equal(legacy.answer.value, '');
console.log('Chat goal replies preserve business answers, approval scope and stale-response protection.');
