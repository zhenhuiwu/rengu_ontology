<script setup lang="ts">
import { computed } from 'vue';
import type { ReadTask, ReadTaskResult, TaskCandidateChoice, TaskConfirmation } from '@/api/qaTasks';
import QaTaskAction from './QaTaskAction.vue';
import QaGoalAcceptance from './QaGoalAcceptance.vue';
import QaQuerySources from './QaQuerySources.vue';
import type { QaQuerySource } from '@/api/qa';
import { formatDateTime } from '@/utils/dateTime';
const props = defineProps<{ task: ReadTask; disabled: boolean; paused: boolean; submittedMessageIds?: string[] }>();
const emit = defineEmits<{ confirm: [body: TaskConfirmation]; query: []; choose: [choice: TaskCandidateChoice]; control: [kind: 'pause' | 'resume' | 'cancel'] }>();
const labels: Record<string, string> = { queued: '等待推进', running: '正在处理', waiting_input: '等待补充', blocked: '受阻', budget_exhausted: '已达到运行限额', completed: '结论已交付', failed: '处理失败', cancelled: '已取消', pending: '待处理', paused: '已暂停', waiting_confirmation: '等待确认', waiting_action: '等待原操作回执', unknown: '操作结果未知' };
const operations: Record<string, string> = { search_resources: '查找相关能力', read_definition: '读取选中定义', quality_report: '核验目标并生成说明', plan: '核对目标与下一步', inspect_relation: '核对关系完整性', read_objects: '读取受控对象证据', propose_action: '准备操作建议', execute_action: '提交已确认的原操作', query_action: '查询原运行回执', verify_goal: '独立核验目标效果' };
const stepName = (step: ReadTask['steps'][number]) => operations[step.operation ?? ''] || step.name;
const currentSteps = computed(() => props.task.steps.filter(step => step.goalRevision == null || step.goalRevision === props.task.goalRevision));
const aggregateEvidence = computed(() => currentSteps.value.some(step => step.result?.executionMode === 'database_aggregate'));
const next = computed(() => currentSteps.value.find(step => step.state === 'running') || currentSteps.value.find(step => step.state === 'pending'));
const last = computed(() => props.task.messages?.filter(item => item.role === 'assistant' && item.goalRevision === props.task.goalRevision).slice(-1)[0]?.text ?? '');
const history = computed(() => props.task.messages?.filter(item => item.role !== 'user' || !props.submittedMessageIds?.includes(item.id)) ?? []);
const assistant = computed(() => props.task.evidenceUnavailable || last.value.trim() === props.task.question?.text.trim() ? '' : last.value);
const errorMessage = computed(() => props.task.error && ['QA_TASK_DECISION_REPEATED', 'QA_TASK_NO_PROGRESS'].includes(props.task.error.code)
  ? '这次查证没有取得新的证据，已停止重复检查。已完成结果会保留；你可以查看证据、补充需求，或继续检查，原任务预算继续累计。'
  : props.task.error?.message ?? '');
const candidates = computed<TaskCandidateChoice[]>(() => {
  const question = props.task.question;
  return question ? [...new Set((question.options ?? []).map(item => typeof item === 'string' ? item : item.label).filter(Boolean))]
    .map(label => ({ label, questionId: question.id, taskId: props.task.id, expectedTaskVersion: props.task.version })) : [];
});
function chooseCandidate(choice: TaskCandidateChoice) {
  if (props.disabled || props.paused || props.task.evidenceUnavailable || props.task.state !== 'waiting_input'
    || choice.questionId !== props.task.question?.id || choice.taskId !== props.task.id || choice.expectedTaskVersion !== props.task.version
    || !candidates.value.some(item => item.label === choice.label)) return;
  emit('choose', choice);
}
const conclusionText = computed(() => {
  const value = props.task.conclusion;
  return typeof value?.aiExplanation === 'string' ? value.aiExplanation : typeof value?.text === 'string' ? value.text : '';
});
const reportTitle = computed(() => taskOutcome.value === 'goal_verified' ? (props.task.qualityGoal ? '验收条件已满足' : '操作效果已核验')
  : taskOutcome.value === 'not_met' ? '目标尚未达成'
  : taskOutcome.value === 'unverifiable' ? '部分结果尚无法核验'
  : props.task.conclusion ? '本次核查结果' : ['running', 'queued'].includes(props.task.state) ? '正在为你处理' : labels[props.task.state] || '任务进展');
const taskOutcome = computed(() => props.task.conclusion?.outcome ?? props.task.conclusion?.status);
const conclusionParagraphs = computed(() => {
  const lines = conclusionText.value.split(/\n+/).filter(Boolean);
  if (lines.length !== 1) return lines;
  const sentences = lines[0].split(/(?<=。)/).filter(Boolean);
  const paragraphs: string[] = [];
  for (let index = 0; index < sentences.length; index += 2) paragraphs.push(sentences.slice(index, index + 2).join(''));
  return paragraphs;
});
const inspection = computed(() => props.task.evidenceUnavailable ? null : [...currentSteps.value].reverse()
  .find(step => step.state === 'completed' && step.operation === 'inspect_relation' && typeof step.result?.summary === 'object')?.result);
const metrics = computed(() => {
  const summary = inspection.value?.summary;
  if (!summary || typeof summary !== 'object') return [];
  return [['checkedRows', '核查记录'], ['foreignKeyNulls', '空关联键'], ['targetKeyDuplicateRows', '重复目标键'], ['orphans', '未匹配引用']]
    .flatMap(([key, label]) => typeof summary[key] === 'number' && Number.isFinite(summary[key]) && Number(summary[key]) >= 0
      ? [{ key, label, value: Number(summary[key]) }] : []);
});
const sourceWarnings = computed(() => props.task.evidenceUnavailable ? [] : [...new Set(currentSteps.value
  .filter(step => step.state === 'completed').flatMap(step => (step.result?.warnings ?? []).map(warning => warning.message)))]);
const sources = (result: ReadTaskResult): QaQuerySource[] => (result.sources ?? result.sourceRead?.dataSources ?? []) as QaQuerySource[];
const evidence = (result: ReadTaskResult) => Object.fromEntries(Object.entries(result).filter(([key]) => ['summary', 'findings', 'warnings', 'items', 'rows', 'total', 'objectType', 'status', 'runId', 'outcome', 'conditions', 'unresolved', 'limitations', 'sourceRead', 'consistency', 'text', 'answer'].includes(key)));
const show = (value: unknown) => JSON.stringify(value, null, 2);
</script>
<template>
  <section class="inline-task" aria-label="当前任务进展">
    <header class="task-report-heading"><div><span class="task-eyebrow">{{ task.conclusion ? '核查报告' : '任务进展' }}<template v-if="task.readOnlyConstraint"> · 只读</template></span><h2>{{ task.evidenceUnavailable ? '结果暂不可查看' : reportTitle }}</h2></div><a-tag>{{ labels[task.state] || task.state }}</a-tag></header>
    <p v-if="task.evidenceUnavailable" class="c-warning" role="alert">{{ task.evidenceUnavailable }}</p>
    <a-alert v-if="task.error" :type="task.state === 'failed' ? 'error' : 'warning'" :message="errorMessage" show-icon />
    <p v-if="task.state === 'budget_exhausted'" class="c-warning">运行已停止，当前限额不允许继续读取或执行。已完成的证据保留；恢复和修订不会重置预算。</p>
    <p v-if="assistant && assistant !== conclusionText" class="preserve-text">{{ assistant }}</p>
    <p v-if="next && !['completed', 'paused', 'cancelled', 'budget_exhausted', 'blocked', 'failed', 'unknown'].includes(task.state)" class="t-12 c-2" role="status">{{ labels[next.state] || next.state }}：{{ stepName(next) }}</p>
    <div v-if="task.question && !task.evidenceUnavailable" class="task-question"><strong>{{ task.question.text }}</strong><a-space v-if="candidates.length" wrap><a-button v-for="candidate in candidates" :key="candidate.label" :disabled="disabled || paused || task.state !== 'waiting_input'" @click="chooseCandidate(candidate)">{{ candidate.label }}</a-button></a-space><span class="t-12 c-2">{{ candidates.length ? '选择一项，或在下方补充信息。' : '在下方输入补充信息即可。' }}</span></div>
    <QaTaskAction :task="task" :disabled="disabled" :paused="paused" @confirm="emit('confirm', $event)" @query="emit('query')" />
    <QaGoalAcceptance :task="task" />
    <a-space v-if="task.qualityGoal && !task.evidenceUnavailable && !['completed', 'cancelled'].includes(task.state)" wrap>
      <a-button v-if="['queued', 'running'].includes(task.state)" :disabled="disabled" @click="emit('control', 'pause')">暂停核查</a-button>
      <a-button v-if="['paused', 'blocked', 'failed'].includes(task.state)" :disabled="disabled || paused" @click="emit('control', 'resume')">继续原任务</a-button>
      <a-button :disabled="disabled" @click="emit('control', 'cancel')">取消核查</a-button>
    </a-space>
    <section v-if="task.conclusion && !task.evidenceUnavailable" class="task-conclusion">
      <p v-if="aggregateEvidence" class="t-12 c-3">各关系按本次授权数据完整统计；每类异常最多展示20个样例。</p>
      <div v-if="metrics.length" class="task-measures"><span class="task-eyebrow">最近一次关系核查 · 当前读取范围</span><dl><div v-for="metric in metrics" :key="metric.key"><dt>{{ metric.label }}</dt><dd>{{ metric.value.toLocaleString() }}</dd></div></dl></div>
      <h3>结论与说明</h3><p v-for="(paragraph, index) in conclusionParagraphs" :key="index" class="preserve-text">{{ paragraph }}</p>
      <aside v-if="sourceWarnings.length" class="task-boundaries" aria-label="数据边界"><strong>数据边界</strong><p v-for="warning in sourceWarnings" :key="warning">{{ warning }}</p></aside>
      <details class="task-conclusion-detail"><summary>查看结论依据与未解决项</summary><pre>{{ show(task.conclusion) }}</pre></details>
    </section>
    <p v-if="task.state === 'paused' || task.state === 'cancelled'" class="t-12 c-2">已停止后续步骤派发；已发出的操作仍按原运行查询回执。</p>
    <details class="task-details"><summary>运行详情与证据</summary>
      <p class="task-original-goal"><strong>原始目标</strong>{{ task.goal }}</p>
      <p class="t-12 c-2">{{ task.id }} · 目标修订 {{ task.goalRevision ?? 1 }} · 当前已捕获数据，具体时点以来源证据为准。</p>
      <p class="t-12 c-2">对象读取 {{ task.budget.used }}/{{ task.budget.limit }}<template v-if="task.budget.modelLimit != null"> · 模型 {{ task.budget.modelUsed }}/{{ task.budget.modelLimit }} · 工具 {{ task.budget.toolUsed }}/{{ task.budget.toolLimit }}</template><template v-if="task.budget.expiresAt"> · 有效至 {{ formatDateTime(task.budget.expiresAt) }}</template>。恢复和修订继续累计。</p>
      <p v-if="task.error" class="t-12 c-2">{{ task.error.code }}：{{ task.error.message }}</p>
      <details v-for="(step, index) in task.steps" :key="step.id" class="task-step"><summary><span class="task-step-number">{{ index + 1 }}</span><strong>{{ stepName(step) }}</strong><span class="task-step-state">{{ step.state === 'completed' ? '已完成' : labels[step.state] || step.state }}</span></summary><div class="task-step-body"><p class="t-12 c-3">尝试 {{ step.attempts }}<template v-if="step.goalRevision != null"> · 修订 {{ step.goalRevision }}</template></p><p v-if="step.errorMessage" class="c-error">{{ step.errorMessage }}</p><template v-if="step.result && !task.evidenceUnavailable"><QaQuerySources :sources="sources(step.result)" /><p v-for="finding in step.result.findings" :key="finding.code" :class="finding.severity === 'error' ? 'c-warning' : 'c-2'">{{ finding.message }}<template v-if="finding.count != null">（{{ finding.count }}）</template></p><a-alert v-for="warning in step.result.warnings" :key="warning.code" type="warning" :message="warning.message" show-icon /><details v-if="step.operation !== 'plan' && Object.keys(evidence(step.result)).length"><summary>读取结果与依据</summary><pre>{{ show(evidence(step.result)) }}</pre></details></template></div></details>
      <details v-if="history.length && !task.evidenceUnavailable"><summary>本任务过程记录</summary><article v-for="item in history" :key="item.id" class="task-record"><span class="t-12 c-3">{{ item.role === 'user' ? '你' : '助手' }} · 修订 {{ item.goalRevision }} · {{ formatDateTime(item.at) }}</span><p class="preserve-text">{{ item.text }}</p></article></details>
      <details v-if="task.revisions?.length"><summary>目标修订历史</summary><article v-for="item in task.revisions" :key="item.revision" class="task-record"><span class="t-12 c-3">修订 {{ item.revision }} · {{ formatDateTime(item.at) }}</span><p class="preserve-text">{{ item.goal }}</p></article></details>
    </details>
  </section>
</template>
<style scoped>
.inline-task { display: grid; gap: var(--space-4); padding: var(--detail-body-padding); border: var(--border); border-radius: var(--radius-panel); background: var(--g1); overflow-wrap: anywhere; min-width: 0; }
.inline-task p, .inline-task h2, .inline-task h3, .inline-task dl { margin: 0; }
.task-report-heading { display: flex; align-items: center; justify-content: space-between; gap: 16px; }
.task-report-heading h2 { font-size: var(--font-page); font-weight: var(--fw-strong); line-height: var(--line-page); color: var(--text-1); margin-top: 4px; }
.task-report-heading :deep(.ant-tag) { margin: 0; flex: none; }
.task-eyebrow { font-size: 12px; line-height: 20px; color: var(--text-3); }
.inline-task h3 { font-size: var(--font-section); font-weight: var(--fw-strong); line-height: var(--line-section); color: var(--text-1); }
.preserve-text { white-space: pre-wrap; overflow-wrap: anywhere; font-size: var(--font-body); line-height: 1.7; color: var(--text-2); }
.task-question { display: grid; gap: 12px; border-left: 3px solid var(--brand); padding: 8px 0 8px 20px; }
.task-conclusion { display: grid; gap: 12px; }
.task-measures { padding: 16px 0 24px; border-bottom: var(--border); margin-bottom: 12px; }
.task-measures dl { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: var(--space-4); margin-top: var(--space-3); }
.task-measures dt { font-size: 13px; line-height: 22px; color: var(--text-3); }
.task-measures dd { font-size: var(--fs-kpi); line-height: 1.4; font-weight: var(--fw-strong); font-variant-numeric: tabular-nums; color: var(--text-1); margin: 4px 0 0; }
.task-boundaries { border-left: 3px solid var(--warning); background: var(--warning-bg); padding: 12px 16px; margin: 8px 0; display: grid; gap: 8px; font-size: 13px; line-height: 1.7; color: var(--text-2); }
.task-boundaries strong { color: var(--warning); font-weight: 600; }
.task-details { border-top: var(--border); padding-top: 16px; }
.task-details > p, .task-record { margin-top: 12px; }
.task-original-goal { font-size: 13px; line-height: 1.7; color: var(--text-2); }
.task-original-goal strong { display: block; margin-bottom: 4px; }
.task-step { border-bottom: var(--border); }
.task-step > summary { display: flex; align-items: center; gap: 12px; padding: 14px 0; list-style: none; }
.task-step > summary::-webkit-details-marker { display: none; }
.task-step > summary::after { content: '+'; font-size: 18px; width: 16px; text-align: center; }
.task-step[open] > summary::after { content: '−'; }
.task-step-number { display: inline-grid; place-items: center; width: 24px; height: 24px; flex: none; border-radius: 50%; background: var(--g3); color: var(--text-3); font-size: 12px; }
.task-step > summary strong { font-size: 13px; font-weight: 500; flex: 1; min-width: 0; }
.task-step-state { font-size: 12px; flex: none; color: var(--text-3); }
.task-step-body { display: grid; gap: 12px; padding: 0 0 16px 36px; }
.task-record { padding: 12px 0; }
.task-record .preserve-text { font-size: 13px; }
details > summary { cursor: pointer; color: var(--text-2); font-size: 13px; line-height: 24px; }
summary:focus-visible { outline: 2px solid var(--brand); outline-offset: 4px; border-radius: 2px; }
pre { margin: 12px 0; padding: 16px; background: var(--g3); border-radius: 6px; font-size: 12px; line-height: 1.7; white-space: pre-wrap; overflow-wrap: anywhere; }
@media (max-width: 700px) { .task-report-heading { flex-wrap: wrap; }.task-measures dl { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--space-4); }.task-step-body { padding-left: 0; } }
</style>
