<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { ApartmentOutlined, LoadingOutlined, MoreOutlined } from '@ant-design/icons-vue';
import * as goals from '@/api/goals';
import * as office from '@/api/office';
import { currentApiContext } from '@/api/http';
import { buildFromGoal } from '@/api/autoOntologyPlans';
import { useAppStore } from '@/stores/app';
import { useAuthStore } from '@/stores/auth';
import { cancelReadTask, pauseReadTask, resumeReadTask, type ReadTask, type TaskCandidateChoice } from '@/api/qaTasks';
import type { AgentTracePayload, AgentTraceStep } from '@/api/assistantQueue';
import AgentTracePanel from '@/components/AgentTracePanel.vue';
import { approvalOperations, goalAnswer, goalReading, goalReadWait } from '../goalReply';
import QaReplyText from './QaReplyText.vue';

const props = defineProps<{ task: ReadTask; disabled?: boolean; paused?: boolean; liveSteps?: AgentTraceStep[]; liveReasoning?: string }>();
const emit = defineEmits<{
  update: [task: ReadTask]; details: [task: ReadTask]; edit: [task: ReadTask]; scope: [task: ReadTask];
  choose: [choice: TaskCandidateChoice]; supplement: [text: string]; control: [operation: 'pause' | 'resume' | 'cancel'];
}>();
const busy = ref(false), error = ref(''), reply = ref('');
let mounted = true;
onBeforeUnmount(() => { mounted = false; });
const runtime = computed(() => props.task.goalRuntime);
const author = useAuthStore();
async function repairOntology() {
  if (busy.value || props.disabled || !author.canBuildOntology || props.task.evidenceUnavailable) return;
  const id = props.task.id, scope = JSON.stringify(currentApiContext());
  busy.value = true;
  error.value = '';
  try {
    const value = await buildFromGoal(id);
    if (mounted && props.task.id === id && scope === JSON.stringify(currentApiContext())) useAppStore().openBuildConversation(value.id);
  } catch (cause) {
    if (mounted && props.task.id === id) error.value = cause instanceof Error ? cause.message : '暂时无法交接，请核对原目标';
  } finally { if (mounted && props.task.id === id) busy.value = false; }
}
const officeGoal = computed(() => runtime.value ? null : props.task.officeGoal);
const phase = computed(() => runtime.value?.phase || officeGoal.value?.stage);
const terminal = computed(() => ['completed', 'cancelled', 'budget_exhausted'].includes(props.task.state));
const approval = computed(() => phase.value === 'plan_ready' && props.task.state === 'waiting_input' && !!(runtime.value || officeGoal.value));
const scopeQuestion = computed(() => !props.task.evidenceUnavailable && runtime.value?.phase === 'clarifying' && runtime.value.questionKind === 'scope');
const question = computed(() => props.task.evidenceUnavailable ? '' : scopeQuestion.value ? '请选择这次要处理的对象。' : runtime.value?.phase === 'clarifying' ? runtime.value.question
  : officeGoal.value?.stage === 'clarifying' ? officeGoal.value.question
  : !runtime.value && !officeGoal.value && props.task.state === 'waiting_input' ? props.task.question?.text : '');
const candidates = computed(() => [...new Set((props.task.question?.options || []).map(item => typeof item === 'string' ? item : item.label).filter(Boolean))]);
const latestAssistant = computed(() => props.task.messages?.filter(item => item.role === 'assistant' &&
  item.goalRevision === props.task.goalRevision).slice(-1)[0]?.text || '');
const answer = computed(() => {
  if (props.task.evidenceUnavailable) return '';
  const conclusion = goalAnswer(props.task);
  if (conclusion) return conclusion;
  if (runtime.value || officeGoal.value || question.value || ['cancelled', 'unknown'].includes(props.task.state)) return '';
  return latestAssistant.value.trim() === props.task.goal.trim() ? '' : latestAssistant.value;
});
const operations = computed(() => approvalOperations(props.task));
const reading = computed(() => goalReading(props.task, answer.value));
const automaticWait = computed(() => goalReadWait(props.task));
const blocked = computed(() => props.disabled || props.paused || busy.value);
const replyLimit = computed(() => runtime.value ? 4000 : officeGoal.value ? 1000 : 500);
const replyTooLong = computed(() => Array.from(reply.value.trim()).length > replyLimit.value);
const legacyApproval = computed(() => !runtime.value && !officeGoal.value && !props.task.evidenceUnavailable && props.task.pendingAction && props.task.state === 'waiting_confirmation');
const issue = computed(() => replyTooLong.value ? `补充信息最多支持 ${replyLimit.value} 个字符，请精简后继续。` : error.value || props.task.evidenceUnavailable ||
  (['blocked', 'failed', 'unknown'].includes(props.task.state) ? props.task.error?.message : ''));
const status = computed(() => {
  if (runtime.value?.cancelRequested && props.task.state !== 'cancelled') return '正在取消，等待在途操作确认结果。';
  if (props.task.state === 'unknown') return '操作结果尚未确认，需要核对原操作记录。';
  if (props.task.state === 'paused') return '已暂停，继续后会从原进度处理。';
  if (props.task.state === 'cancelled') return '已取消。';
  if (props.task.state === 'budget_exhausted') return '本次处理已达到运行限额，已取得的结果保留在详情中。';
  if (props.task.state === 'blocked' || props.task.state === 'failed') return '处理暂时受阻。';
  if (approval.value) return '等待你的审批';
  if (question.value) return question.value;
  if (legacyApproval.value) return '等待你的审批';
  if (props.task.state === 'completed') return '本次处理已结束。';
  if (automaticWait.value) return automaticWait.value;
  if (phase.value === 'waiting_data') {
    if (runtime.value?.dataPollIntervalSeconds) return '正在后台定期检查，满足条件后会更新结果。';
    return '正在等待业务数据变化，收到变化后会继续处理。';
  }
  if (phase.value === 'waiting_feedback') return '已转入后台等待反馈，不阻塞当前对话。';
  if (phase.value === 'waiting_confirmation') return '操作正在等待业务审批。';
  if (phase.value === 'waiting_function') return '已转入后台等待计算结果，不阻塞当前对话。';
  if (phase.value === 'waiting_workflow') return '流程已在后台处理中，不阻塞当前对话。';
  if (phase.value === 'planning' && runtime.value?.adaptationAttempts) return '正在根据原操作结果调整方案。';
  if (phase.value === 'verifying' || phase.value === 'observing') return '正在核对实际处理结果。';
  if (phase.value === 'monitoring') return '已转入后台持续观察，不阻塞当前对话。';
  return '正在处理。';
});
const active = computed(() => ['queued', 'running', 'waiting_action', 'waiting_confirmation'].includes(props.task.state));
const backgroundWaiting = computed(() => props.task.state === 'waiting_action' && !runtime.value?.cancelRequested && !automaticWait.value);
const goalTrace = computed<AgentTracePayload | null>(() => {
  const direct = (props.task as ReadTask & { agentTrace?: AgentTracePayload | null }).agentTrace;
  if (direct?.steps?.length) return direct;
  const nested = (props.task.goalRuntime as { agentTrace?: AgentTracePayload | null } | null)?.agentTrace;
  if (nested?.steps?.length) return nested;
  return null;
});
function identity() { return `${currentApiContext().ontologyId}:${props.task.id}:${props.task.goalRevision}`; }
watch(identity, () => { reply.value = ''; error.value = ''; busy.value = false; });
watch(question, () => { reply.value = ''; });
async function control(operation: 'approve' | 'answer' | 'pause' | 'resume' | 'cancel') {
  if (blocked.value) return;
  if (operation === 'answer' && scopeQuestion.value) return;
  if (operation === 'answer' && (replyTooLong.value || !reply.value.trim())) return;
  if (!runtime.value && !officeGoal.value) {
    if (operation === 'answer') emit('supplement', reply.value.trim());
    else if (operation !== 'approve') emit('control', operation);
    return;
  }
  const task = props.task, key = identity();
  const oldOffice = !task.goalRuntime && task.officeGoal ? { ...task, officeGoal: task.officeGoal } : null;
  busy.value = true;
  error.value = '';
  try {
    let result: ReadTask;
    if (operation === 'approve') result = oldOffice ? await office.approve(oldOffice) : await goals.approve(task);
    else if (operation === 'answer') result = oldOffice ? await office.answer(oldOffice, reply.value.trim()) : await goals.answer(task, reply.value.trim());
    else result = await ({ pause: pauseReadTask, resume: resumeReadTask, cancel: cancelReadTask }[operation])(task.id, task.version);
    if (mounted && key === identity()) {
      reply.value = '';
      if (result.version >= props.task.version) emit('update', result);
    }
  } catch (cause) {
    if (mounted && key === identity()) error.value = cause instanceof Error ? cause.message : '操作未完成，请重试或查看详情。';
  } finally {
    if (mounted && key === identity()) busy.value = false;
  }
}
function choose(label: string) {
  const question = props.task.question;
  if (blocked.value || props.task.evidenceUnavailable || !question || props.task.state !== 'waiting_input' || !candidates.value.includes(label)) return;
  emit('choose', { label, taskId: props.task.id, expectedTaskVersion: props.task.version, questionId: question.id });
}
function answerKey(event: KeyboardEvent) {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return;
  event.preventDefault();
  if (reply.value.trim()) void control('answer');
}
</script>

<template>
  <article class="qa-goal-reply" :aria-busy="busy">
    <ApartmentOutlined class="goal-reply-av" aria-hidden="true" />
    <div class="goal-reply-main">
      <AgentTracePanel
        v-if="!task.evidenceUnavailable && (goalTrace || liveSteps?.length || liveReasoning)"
        :key="task.id + ':' + task.goalRevision"
        task-progress
        :started-at="task.createdAt"
        :live-steps="liveSteps"
        :live-reasoning="liveReasoning"
        :running="['running', 'queued'].includes(task.state) && !runtime?.cancelRequested"
        :trace="goalTrace"
        :turn-id="task.id"
        :allow-correct="false"
      />
      <div v-if="answer" class="goal-reply-answer"><QaReplyText v-if="reading.lead" class="goal-reply-lead" :text="reading.lead" /><QaReplyText v-if="reading.body" :text="reading.body" /></div>
      <p v-else-if="status !== '正在处理。' || !(goalTrace || liveSteps?.length || liveReasoning)" class="goal-reply-status" role="status"><span v-if="backgroundWaiting" class="goal-bg-dot" aria-hidden="true" /><LoadingOutlined v-else-if="active && !runtime?.cancelRequested && !automaticWait" spin />{{ status }}</p>
      <div v-if="approval" class="goal-reply-approval">
        <ul class="goal-reply-operations"><li v-for="operation in operations" :key="operation.id"><strong>{{ operation.title }}</strong><span v-if="operation.detail">{{ operation.detail }}</span></li></ul>
        <div class="goal-reply-actions"><a-button type="primary" :disabled="blocked || !!task.evidenceUnavailable" :loading="busy" @click="control('approve')">批准执行</a-button><a-button :disabled="blocked" @click="emit('edit', task)">调整</a-button><a-button type="text" :disabled="blocked" @click="control('cancel')">取消</a-button></div>
      </div>
      <div v-if="legacyApproval" class="goal-reply-approval"><strong>{{ task.pendingAction?.action?.name || '业务操作' }}</strong><p v-if="task.pendingAction?.reason" class="goal-reply-reason">{{ task.pendingAction.reason }}</p><a-button type="primary" :disabled="blocked" @click="emit('details', task)">核对操作</a-button></div>
      <div v-if="scopeQuestion" class="goal-reply-question"><a-button type="primary" class="goal-reply-select-scope" :disabled="blocked" @click="emit('scope', task)">选择对象</a-button></div>
      <div v-else-if="question" class="goal-reply-question">
        <div v-if="!runtime && candidates.length" class="goal-reply-actions"><a-button v-for="label in candidates" :key="label" :disabled="blocked || !!task.evidenceUnavailable" @click="choose(label)">{{ label }}</a-button></div>
        <a-textarea v-model:value="reply" aria-label="补充信息" placeholder="补充后继续处理" :auto-size="{ minRows: 2, maxRows: 5 }" :maxlength="runtime ? 4000 : undefined" :disabled="blocked" @keydown="answerKey" />
        <div class="goal-reply-actions"><a-button type="primary" :disabled="blocked || !reply.trim() || replyTooLong" :loading="busy" @click="control('answer')">继续</a-button></div>
      </div>
      <p v-if="issue" class="goal-reply-error" role="alert">{{ issue }}</p>
      <footer class="goal-reply-footer">
        <a-button v-if="runtime?.engineeringNeeds?.length && author.canBuildOntology && !task.evidenceUnavailable" type="link" size="small" :disabled="disabled || busy" @click="repairOntology">交给构建助手补齐</a-button>
        <time v-if="reading.verifiedAt" :datetime="reading.observedAt" class="goal-reply-time">核验于 {{ reading.verifiedAt }}</time>
        <a-button v-if="['paused', 'blocked', 'failed', 'unknown'].includes(task.state)" type="link" size="small" :disabled="blocked" :loading="busy" @click="task.state === 'unknown' && !runtime ? emit('details', task) : control('resume')">{{ task.state === 'unknown' ? '核对原操作结果' : '继续处理' }}</a-button>
        <a-button v-if="runtime?.phase === 'waiting_data'" type="link" size="small" :disabled="blocked" @click="control('resume')">立即检查</a-button>
        <a-dropdown v-if="!terminal" :trigger="['click']"><a-button type="text" size="small" :disabled="blocked" aria-label="处理操作"><MoreOutlined /></a-button><template #overlay><a-menu><a-menu-item v-if="active" key="pause" @click="control('pause')">暂停处理</a-menu-item><a-menu-item v-if="runtime && !approval" key="edit" @click="emit('edit', task)">调整事项</a-menu-item><a-menu-item v-if="runtime" key="scope" @click="emit('scope', task)">更改处理对象</a-menu-item><a-menu-item v-if="!runtime?.cancelRequested && !approval" key="cancel" @click="control('cancel')">取消处理</a-menu-item></a-menu></template></a-dropdown>
        <a-button type="text" size="small" class="goal-reply-details" @click="emit('details', task)">查看详情</a-button>
      </footer>
    </div>
  </article>
</template>

<style scoped>
.qa-goal-reply { display: flex; align-items: flex-start; gap: 12px; min-width: 0; padding: 2px 0 10px; color: var(--text-1); font-size: var(--font-body, 13px); font-weight: 400; }
.goal-reply-av { display: inline-flex; align-items: center; justify-content: center; width: 28px; height: 28px; flex: none; margin-top: 1px; border-radius: 8px; background: var(--brand-chip-bg); border: 1px solid var(--brand-border-soft); color: var(--brand-chip-text); font-size: 14px; }
.goal-reply-main { flex: 1; min-width: 0; padding-top: 2px; }
.goal-reply-answer { margin: 0; overflow-wrap: anywhere; font-size: var(--font-body, 13px); line-height: 1.75; font-weight: 400; }
.goal-reply-answer :deep(.qa-reply-text) { color: var(--text-1); }
.goal-reply-answer :deep(.goal-reply-lead) { color: var(--text-1); font-weight: 600; margin: 0 0 6px; }
.goal-reply-status { display: flex; align-items: flex-start; gap: 8px; margin: 0; color: var(--text-2); font-size: var(--font-body, 13px); line-height: 1.75; font-weight: 400; }
.goal-reply-status :deep(.anticon) { margin-top: 5px; color: var(--brand-chip-text, var(--brand)); }
.goal-bg-dot { width: 8px; height: 8px; flex: none; margin-top: 7px; border-radius: 50%; background: var(--brand, #1f5fd1); box-shadow: 0 0 0 3px color-mix(in srgb, var(--brand, #1f5fd1) 22%, transparent); animation: goal-bg-pulse 1.8s ease-in-out infinite; }
@keyframes goal-bg-pulse { 0%, 100% { opacity: 1; transform: scale(1); } 50% { opacity: 0.55; transform: scale(0.86); } }
.goal-reply-approval { margin-top: 12px; padding: 14px 16px; background: var(--surface-subtle, var(--g2)); border: 1px solid var(--divider-subtle, var(--g5)); border-radius: 12px; }
.goal-reply-operations { display: grid; gap: 10px; margin: 0 0 14px; padding: 0; list-style: none; }
.goal-reply-operations li { display: grid; gap: 3px; }
.goal-reply-operations strong { font-size: var(--font-body, 13px); line-height: 1.6; font-weight: 500; color: var(--text-1); overflow-wrap: anywhere; }
.goal-reply-operations span { font-size: var(--font-caption, 12px); color: var(--text-3); overflow-wrap: anywhere; }
.goal-reply-reason { font-size: var(--font-body, 13px); line-height: 1.7; color: var(--text-2); }
.goal-reply-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.goal-reply-question { display: grid; gap: 12px; margin-top: 14px; }
.goal-reply-select-scope { justify-self: start; }
.goal-reply-error { margin: 10px 0 0; font-size: var(--font-body, 13px); line-height: 1.7; color: var(--error); overflow-wrap: anywhere; }
.goal-reply-footer { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 12px; min-height: 22px; margin-top: 10px; font-size: var(--font-caption, 12px); line-height: 20px; color: var(--text-3); }
.goal-reply-footer :deep(.ant-btn) { font-size: inherit; height: 24px; line-height: 22px; }
.goal-reply-time { font-size: inherit; font-weight: 400; }
.goal-reply-details { color: var(--text-3); padding: 0 8px; border-radius: 6px; }
.goal-reply-details:hover { color: var(--text-1); background: var(--soft-chip-bg); }
@media (max-width: 700px) { .goal-reply-approval { padding: 12px; } }
</style>
