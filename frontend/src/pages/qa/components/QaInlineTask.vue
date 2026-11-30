<script setup lang="ts">
import { computed, ref } from 'vue';
import { message } from 'ant-design-vue';
import {
  CheckCircleFilled,
  ClockCircleOutlined,
  CloseCircleFilled,
  CopyOutlined,
  ExclamationCircleFilled,
  LoadingOutlined,
} from '@ant-design/icons-vue';
import type { ReadTask, ReadTaskResult, TaskCandidateChoice, TaskConfirmation } from '@/api/qaTasks';
import QaTaskAction from './QaTaskAction.vue';
import QaGoalAcceptance from './QaGoalAcceptance.vue';
import QaQuerySources from './QaQuerySources.vue';
import Disclosure from '@/components/Disclosure.vue';
import type { QaQuerySource } from '@/api/qa';
import { formatDateTime } from '@/utils/dateTime';
const props = defineProps<{ task: ReadTask; disabled: boolean; paused: boolean; submittedMessageIds?: string[] }>();
const emit = defineEmits<{ confirm: [body: TaskConfirmation]; query: []; choose: [choice: TaskCandidateChoice]; control: [kind: 'pause' | 'resume' | 'cancel'] }>();
const labels: Record<string, string> = { queued: '等待推进', running: '正在处理', waiting_input: '等待补充', blocked: '受阻', budget_exhausted: '已达到运行限额', completed: '结论已交付', failed: '处理失败', cancelled: '已取消', pending: '待处理', paused: '已暂停', waiting_confirmation: '等待确认', waiting_action: '等待原操作回执', unknown: '操作结果未知' };
const operations: Record<string, string> = { search_resources: '查找相关能力', read_definition: '读取选中定义', quality_report: '核验目标并生成说明', plan: '核对目标与下一步', inspect_relation: '核对关系完整性', read_objects: '读取受控对象证据', propose_action: '准备操作建议', execute_action: '提交已确认的原操作', query_action: '查询原运行回执', verify_goal: '独立核验目标效果' };
const outcomeLabels: Record<string, string> = { goal_verified: '已核验达标', not_met: '未达标', unverifiable: '暂无法核验', completed: '已完成', ok: '正常', partial: '部分完成', failed: '失败' };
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

const rawOpen = ref<Record<string, boolean>>({});
function toggleRaw(key: string) {
  rawOpen.value = { ...rawOpen.value, [key]: !rawOpen.value[key] };
}
async function copyJson(value: unknown) {
  try {
    await navigator.clipboard.writeText(show(value));
    message.success('已复制 JSON');
  } catch {
    message.warning('复制失败，请手动选中复制');
  }
}

interface EvidencePill { label: string; value: string; tone?: 'neutral' | 'ok' | 'warn' | 'error' }
function resultPills(result: Record<string, unknown> | null | undefined): EvidencePill[] {
  if (!result) return [];
  const pills: EvidencePill[] = [];
  const rawOutcome = typeof result.outcome === 'string' ? result.outcome : typeof result.status === 'string' ? result.status : '';
  if (rawOutcome) {
    const tone: EvidencePill['tone'] = ['goal_verified', 'completed', 'ok'].includes(rawOutcome)
      ? 'ok' : ['not_met', 'failed', 'error'].includes(rawOutcome) ? 'error' : 'warn';
    pills.push({ label: '状态', value: outcomeLabels[rawOutcome] || rawOutcome, tone });
  }
  if (typeof result.objectType === 'string' && result.objectType) pills.push({ label: '对象', value: result.objectType });
  if (typeof result.total === 'number') pills.push({ label: '命中', value: `${result.total} 条` });
  else if (Array.isArray(result.rows)) pills.push({ label: '记录', value: `${result.rows.length} 条` });
  else if (Array.isArray(result.items)) pills.push({ label: '条目', value: `${result.items.length} 项` });
  if (typeof result.runId === 'string' && result.runId) pills.push({ label: '运行', value: result.runId });
  if (Array.isArray(result.findings) && result.findings.length) pills.push({ label: '发现', value: `${result.findings.length} 项`, tone: 'warn' });
  if (Array.isArray(result.unresolved) && result.unresolved.length) pills.push({ label: '未解决', value: `${result.unresolved.length} 项`, tone: 'warn' });
  if (Array.isArray(result.limitations) && result.limitations.length) pills.push({ label: '边界', value: `${result.limitations.length} 项` });
  if (typeof result.summary === 'object' && result.summary) {
    for (const [k, v] of Object.entries(result.summary as Record<string, unknown>).slice(0, 4)) {
      if (typeof v === 'number' || typeof v === 'string' || typeof v === 'boolean') {
        pills.push({ label: k, value: String(v) });
      }
    }
  }
  return pills;
}

const conclusionUnresolved = computed<string[]>(() => {
  const raw = props.task.conclusion?.unresolved;
  if (!Array.isArray(raw)) return [];
  return raw.map((item) => (typeof item === 'string' ? item : JSON.stringify(item)));
});
const conclusionLimitations = computed<string[]>(() => {
  const raw = props.task.conclusion?.limitations;
  if (!Array.isArray(raw)) return [];
  return raw.map((item) => (typeof item === 'string' ? item : JSON.stringify(item)));
});
const conclusionPills = computed(() => resultPills(props.task.conclusion));

function stepTone(state: string): 'ok' | 'running' | 'error' | 'warn' | 'pending' {
  if (state === 'completed') return 'ok';
  if (state === 'running') return 'running';
  if (state === 'failed') return 'error';
  if (state === 'blocked' || state === 'unknown') return 'warn';
  return 'pending';
}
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
      <Disclosure class="task-conclusion-detail" title="查看结论依据与未解决项">
        <div class="task-ev-box">
          <div v-if="conclusionPills.length" class="task-pills">
            <span v-for="(pill, pIdx) in conclusionPills" :key="`${pill.label}-${pIdx}`" class="task-pill" :class="pill.tone ? `tone-${pill.tone}` : ''">
              <span class="task-pill-k">{{ pill.label }}</span>
              <strong class="num">{{ pill.value }}</strong>
            </span>
          </div>
          <ul v-if="conclusionUnresolved.length" class="task-kv-list">
            <li v-for="(item, uIdx) in conclusionUnresolved" :key="`unres-${uIdx}`" class="c-warning">{{ item }}</li>
          </ul>
          <ul v-if="conclusionLimitations.length" class="task-kv-list">
            <li v-for="(item, lIdx) in conclusionLimitations" :key="`lim-${lIdx}`" class="c-2">{{ item }}</li>
          </ul>
          <div class="task-raw-bar">
            <button type="button" class="ui-text-btn t-12" @click="toggleRaw('conclusion')">{{ rawOpen.conclusion ? '收起原始 JSON' : '查看原始 JSON' }}</button>
            <button type="button" class="ui-text-btn t-12 task-copy-btn" @click="copyJson(task.conclusion)"><CopyOutlined /> 复制 JSON</button>
          </div>
          <pre v-if="rawOpen.conclusion">{{ show(task.conclusion) }}</pre>
        </div>
      </Disclosure>
    </section>
    <p v-if="task.state === 'paused' || task.state === 'cancelled'" class="t-12 c-2">已停止后续步骤派发；已发出的操作仍按原运行查询回执。</p>
    <Disclosure class="task-details" title="运行详情与证据">
      <p class="task-original-goal"><strong>原始目标</strong>{{ task.goal }}</p>
      <div class="task-pills task-meta-pills">
        <span class="task-pill"><span class="task-pill-k">任务</span><strong class="num">{{ task.id }}</strong></span>
        <span class="task-pill"><span class="task-pill-k">目标修订</span><strong class="num">{{ task.goalRevision ?? 1 }}</strong></span>
        <span class="task-pill"><span class="task-pill-k">对象读取</span><strong class="num">{{ task.budget.used }}/{{ task.budget.limit }}</strong></span>
        <span v-if="task.budget.modelLimit != null" class="task-pill"><span class="task-pill-k">模型</span><strong class="num">{{ task.budget.modelUsed }}/{{ task.budget.modelLimit }}</strong></span>
        <span v-if="task.budget.modelLimit != null" class="task-pill"><span class="task-pill-k">工具</span><strong class="num">{{ task.budget.toolUsed }}/{{ task.budget.toolLimit }}</strong></span>
        <span v-if="task.budget.totalReads != null" class="task-pill"><span class="task-pill-k">累计读取</span><strong class="num">{{ task.budget.totalReads }} 次</strong></span>
        <span v-if="task.budget.expiresAt" class="task-pill"><span class="task-pill-k">有效至</span><strong class="num">{{ formatDateTime(task.budget.expiresAt) }}</strong></span>
      </div>
      <p v-if="task.error" class="t-12 c-error task-err-line">{{ task.error.code }}：{{ task.error.message }}</p>

      <!-- Visual Step Timeline -->
      <ol v-if="task.steps.length" class="task-timeline">
        <li v-for="(step, index) in task.steps" :key="step.id" class="task-tl-node" :class="`tone-${stepTone(step.state)}`">
          <span class="task-tl-dot" aria-hidden="true">
            <CheckCircleFilled v-if="stepTone(step.state) === 'ok'" />
            <LoadingOutlined v-else-if="stepTone(step.state) === 'running'" spin />
            <CloseCircleFilled v-else-if="stepTone(step.state) === 'error'" />
            <ExclamationCircleFilled v-else-if="stepTone(step.state) === 'warn'" />
            <ClockCircleOutlined v-else />
          </span>
          <div class="task-tl-card">
            <div class="task-tl-head">
              <span class="task-step-number num">{{ index + 1 }}</span>
              <strong class="task-tl-title">{{ stepName(step) }}</strong>
              <span class="task-step-state">{{ step.state === 'completed' ? '已完成' : labels[step.state] || step.state }}</span>
              <span class="t-12 c-3 num">尝试 {{ step.attempts }}<template v-if="step.goalRevision != null"> · R{{ step.goalRevision }}</template></span>
            </div>
            <p v-if="step.errorMessage" class="c-error t-12">{{ step.errorMessage }}</p>
            <template v-if="step.result && !task.evidenceUnavailable">
              <div v-if="resultPills(step.result).length" class="task-pills">
                <span v-for="(pill, pIdx) in resultPills(step.result)" :key="`${step.id}-${pIdx}`" class="task-pill" :class="pill.tone ? `tone-${pill.tone}` : ''">
                  <span class="task-pill-k">{{ pill.label }}</span>
                  <strong class="num">{{ pill.value }}</strong>
                </span>
              </div>
              <QaQuerySources :sources="sources(step.result)" />
              <p v-for="finding in step.result.findings" :key="finding.code" class="t-12" :class="finding.severity === 'error' ? 'c-warning' : 'c-2'">
                {{ finding.message }}<template v-if="finding.count != null">（{{ finding.count }}）</template>
              </p>
              <a-alert v-for="warning in step.result.warnings" :key="warning.code" type="warning" :message="warning.message" show-icon />
              <div v-if="step.operation !== 'plan' && Object.keys(evidence(step.result)).length" class="task-raw-bar">
                <button type="button" class="ui-text-btn t-12" @click="toggleRaw(step.id)">{{ rawOpen[step.id] ? '收起原始 JSON' : '查看原始 JSON' }}</button>
                <button type="button" class="ui-text-btn t-12 task-copy-btn" @click="copyJson(evidence(step.result))"><CopyOutlined /> 复制 JSON</button>
              </div>
              <pre v-if="rawOpen[step.id]">{{ show(evidence(step.result)) }}</pre>
            </template>
          </div>
        </li>
      </ol>

      <Disclosure v-if="history.length && !task.evidenceUnavailable" title="本任务过程记录"><article v-for="item in history" :key="item.id" class="task-record"><span class="t-12 c-3 task-meta-row"><span>{{ item.role === 'user' ? '你' : '助手' }}</span><span>修订 {{ item.goalRevision }}</span><span>{{ formatDateTime(item.at) }}</span></span><p class="preserve-text">{{ item.text }}</p></article></Disclosure>
      <Disclosure v-if="task.revisions?.length" title="目标修订历史"><article v-for="item in task.revisions" :key="item.revision" class="task-record"><span class="t-12 c-3">修订 {{ item.revision }} · {{ formatDateTime(item.at) }}</span><p class="preserve-text">{{ item.goal }}</p></article></Disclosure>
    </Disclosure>
  </section>
</template>
<style scoped>
.inline-task { display: grid; gap: var(--space-4); padding: var(--detail-body-padding); border: var(--border); border-radius: var(--radius-panel); background: var(--g1); overflow-wrap: anywhere; min-width: 0; }
.inline-task p, .inline-task h2, .inline-task h3, .inline-task dl { margin: 0; }
.task-report-heading { display: flex; align-items: center; justify-content: space-between; gap: 16px; }
.task-report-heading > div { min-width: 0; }
.task-report-heading h2 { font-size: var(--font-page); font-weight: var(--fw-strong); line-height: var(--line-page); color: var(--text-1); margin-top: 4px; min-width: 0; overflow-wrap: break-word; text-wrap: balance; }
.task-report-heading :deep(.ant-tag) { margin: 0; flex: none; }
.task-eyebrow { font-size: 12px; line-height: 20px; color: var(--text-3); }
.inline-task h3 { font-size: var(--font-section); font-weight: var(--fw-strong); line-height: var(--line-section); color: var(--text-1); }
.preserve-text { white-space: pre-wrap; overflow-wrap: anywhere; font-size: var(--font-body); line-height: 1.7; color: var(--text-2); }
.task-meta-row { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 12px; }
.task-question { display: grid; gap: 12px; border: 1px solid var(--brand-border-soft); border-radius: var(--radius); background: var(--surface-subtle); padding: 12px 16px; }
.task-conclusion { display: grid; gap: 12px; }
.task-measures { padding: 16px 0 24px; border-bottom: var(--border); margin-bottom: 12px; }
.task-measures dl { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: var(--space-4); margin-top: var(--space-3); }
.task-measures dt { font-size: 13px; line-height: 22px; color: var(--text-3); }
.task-measures dd { font-size: var(--fs-kpi); line-height: 1.4; font-weight: var(--fw-strong); font-variant-numeric: tabular-nums; color: var(--text-1); margin: 4px 0 0; }
.task-boundaries { border: 1px solid var(--warning-border); border-radius: var(--radius); background: var(--warning-bg); padding: 12px 16px; margin: 8px 0; display: grid; gap: 8px; font-size: 13px; line-height: 1.7; color: var(--text-2); }
.task-boundaries strong { color: var(--warning); font-weight: 600; }
.task-details { border-top: var(--border); padding-top: 16px; }
.task-details > p, .task-record { margin-top: 12px; }
.task-original-goal { font-size: 13px; line-height: 1.7; color: var(--text-2); }
.task-original-goal strong { display: block; margin-bottom: 4px; }
.task-meta-pills { margin-top: 10px; }
.task-err-line { margin-top: 8px; }
.task-ev-box { display: flex; flex-direction: column; gap: 10px; padding: 8px 0; }
.task-pills { display: flex; flex-wrap: wrap; gap: 6px; }
.task-pill { display: inline-flex; align-items: center; gap: 5px; padding: 2px 8px; border-radius: 6px; border: 1px solid var(--divider-subtle, var(--line-subtle)); background: var(--surface-subtle, var(--g2)); font-size: 12px; line-height: 18px; color: var(--text-1); }
.task-pill-k { color: var(--text-3); }
.task-pill.tone-ok { border-color: var(--success-border, var(--line-subtle)); background: var(--success-bg); color: var(--success); }
.task-pill.tone-warn { border-color: var(--warning-border); background: var(--warning-bg); color: var(--warning); }
.task-pill.tone-error { border-color: var(--error-border); background: var(--error-chip-bg); color: var(--error); }
.task-kv-list { margin: 0; padding-left: 18px; font-size: 12px; line-height: 1.65; }
.task-raw-bar { display: flex; align-items: center; gap: 12px; }
.task-copy-btn { display: inline-flex; align-items: center; gap: 4px; }
.task-timeline { list-style: none; margin: 14px 0 6px; padding: 0 0 0 12px; border-left: 2px solid var(--divider-subtle, var(--g5)); display: flex; flex-direction: column; gap: 12px; }
.task-tl-node { position: relative; display: flex; align-items: flex-start; gap: 10px; padding-left: 6px; }
.task-tl-dot { position: absolute; left: -21px; top: 10px; display: inline-grid; place-items: center; width: 16px; height: 16px; border-radius: 50%; background: var(--g1); font-size: 14px; color: var(--text-3); }
.task-tl-node.tone-ok .task-tl-dot { color: var(--success); }
.task-tl-node.tone-running .task-tl-dot { color: var(--brand); }
.task-tl-node.tone-warn .task-tl-dot { color: var(--warning); }
.task-tl-node.tone-error .task-tl-dot { color: var(--error); }
.task-tl-card { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 8px; padding: 10px 12px; border: var(--border); border-radius: var(--radius); background: var(--surface-subtle, var(--g2)); }
.task-tl-head { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.task-tl-title { font-size: 13px; font-weight: 600; color: var(--text-1); }
.task-step-number { display: inline-grid; place-items: center; width: 22px; height: 22px; flex: none; border-radius: 50%; background: var(--brand-chip-bg); color: var(--brand-chip-text, var(--brand)); font-size: 12px; font-weight: 600; }
.task-step-state { font-size: 12px; color: var(--text-2); padding: 0 6px; border-radius: 5px; background: var(--soft-chip-bg); line-height: 20px; }
.task-record { padding: 12px 0; }
.task-record .preserve-text { font-size: 13px; }
pre { margin: 4px 0 0; padding: 12px 14px; background: var(--surface-panel, var(--g3)); border: var(--border); border-radius: 6px; font-size: 12px; line-height: 1.65; white-space: pre-wrap; overflow-wrap: anywhere; max-height: 280px; overflow: auto; }
@media (max-width: 700px) { .task-report-heading { flex-wrap: wrap; }.task-measures dl { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--space-4); } }
</style>
