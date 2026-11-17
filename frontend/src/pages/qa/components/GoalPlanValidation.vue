<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import * as goals from '@/api/goals';
import type { ReadTask } from '@/api/qaTasks';
import { currentApiContext } from '@/api/http';
import { formatDateTime } from '@/utils/dateTime';

const props = defineProps<{ task: ReadTask; disabled?: boolean }>();
const observation = ref<goals.PlanValidation | null>(null);
const busy = ref(false);
const error = ref('');
let sequence = 0;

const runtime = computed(() => props.task.goalRuntime);
const saved = computed(() => {
  const validation = runtime.value?.planValidation;
  if (validation?.planHash && runtime.value?.planHash && validation.planHash !== runtime.value.planHash) return undefined;
  return validation;
});
const current = computed(() => {
  if (!observation.value) return saved.value;
  if (!saved.value) return observation.value;
  return Date.parse(observation.value.observedAt) >= Date.parse(saved.value.observedAt)
    ? observation.value
    : saved.value;
});
const manual = computed(() => !!observation.value && current.value === observation.value);
const identity = computed(() => JSON.stringify([
  props.task.id,
  props.task.goalRevision,
  runtime.value?.planHash,
  runtime.value?.eventRevision,
  runtime.value?.done,
  currentApiContext(),
]));
const labels: Record<goals.PlanValidation['status'], string> = {
  valid: '方案通过验证',
  conditional: '情景推演已完成',
  invalid: '方案未通过验证',
  unverifiable: '证据不足，尚无法验证',
  unsupported: '方案包含尚未支持的建模方式',
  timeout: '方案验证超时',
};
const stepLabels: Record<string, string> = {
  valid: '通过',
  invalid: '未通过',
  unverifiable: '无法核验',
  unsupported: '尚不支持',
  applicable: '条件满足',
  simulated: '已推演',
  pending: '待核验',
  blocked: '前序结果阻断',
  replayed: '复用相同操作',
};
const stepName = (id: string) => runtime.value?.plan?.steps.find(step => step.id === id)?.name || '相关步骤';
function display(value: unknown) {
  if (value === undefined) return '未取得';
  if (value === null) return '空值';
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (typeof value === 'object') return 'status' in value && value.status === 'unknown' ? '结果未知' : JSON.stringify(value);
  return String(value);
}

async function validate() {
  if (busy.value || props.disabled || !runtime.value?.plan) return;
  const request = ++sequence;
  busy.value = true;
  error.value = '';
  try {
    const value = await goals.validatePlan(props.task.id);
    if (request === sequence) observation.value = value;
  } catch (cause) {
    if (request === sequence) error.value = cause instanceof Error ? cause.message : '方案验证尚未完成，请重新核验';
  } finally {
    if (request === sequence) busy.value = false;
  }
}

watch(identity, () => {
  sequence++;
  observation.value = null;
  error.value = '';
  busy.value = false;
});
onBeforeUnmount(() => { sequence++; });
</script>

<template>
  <section v-if="runtime?.plan || saved" class="goal-plan-validation">
    <header>
      <div>
        <h4>方案验证</h4>
        <p>依据已发布条件和动作效果检查步骤及预计结果。</p>
      </div>
      <a-button :loading="busy" :disabled="disabled || !runtime?.plan" @click="validate">
        验证当前方案
      </a-button>
    </header>
    <a-alert v-if="error" type="warning" :message="error" show-icon />
    <template v-if="current">
      <div class="validation-verdict" role="status">
        <a-tag :color="current.status === 'valid' ? 'success' : current.status === 'invalid' ? 'error' : 'warning'">{{ labels[current.status] }}</a-tag>
        <span>{{ manual ? '本次核验' : '制定时验证' }} · {{ formatDateTime(current.observedAt) }}</span>
      </div>
      <p v-if="current.hypothetical" class="validation-note">推演结果依据核验时的状态与已建模效果。实际执行时继续检查操作条件，完成后核验业务状态。</p>
      <ul v-if="current.assumptions?.length" class="validation-issues"><li v-for="assumption in current.assumptions" :key="assumption">{{ assumption }}</li></ul>
      <details v-if="current.scenarios?.length"><summary>查看结果情景</summary>
        <article v-for="(scenario, index) in current.scenarios" :key="index">
          <strong>{{ scenario.outcomes.filter(o => o.reachable !== false).map(o => `${stepName(o.stepId)} · ${o.name}`).join('，') || '已建模方案' }}</strong>
          <p v-if="scenario.blockedSteps?.length">前序结果阻断了 {{ scenario.blockedSteps.map(stepName).join('、') }}。</p>
          <p>{{ scenario.status === 'valid' ? '此情景下满足目标条件' : scenario.status === 'invalid' ? '此情景下未满足目标条件' : '此情景仍有无法核验的部分' }}</p>
          <p v-for="(issue, i) in scenario.issues" :key="i">{{ issue.message }}</p>
        </article>
      </details>
      <details v-if="current.timeline?.temporal && current.timeline.schedule?.length"><summary>查看时间安排</summary>
        <p v-for="step in current.timeline.schedule" :key="step.id">{{ stepName(step.id) }} · 最早 {{ step.earliestStartSeconds }} 秒开始，{{ step.latestFinishSeconds === null ? '完成时间尚未确定' : `最晚 ${step.latestFinishSeconds} 秒完成` }}</p>
        <p v-if="current.timeline.holdSeconds">方案结束后继续观测 {{ current.timeline.holdSeconds }} 秒。</p>
        <p v-for="(risk, index) in current.timeline.deadlineRisks" :key="index">{{ risk.message }}</p>
      </details>
      <p v-if="current.predictedGoal !== undefined" class="validation-prediction">
        {{ current.predictedGoal ? '预计执行后满足目标条件。' : '预计执行后仍有目标条件未满足。' }}
      </p>
      <ul v-if="current.issues.length" class="validation-issues">
        <li v-for="(issue, index) in current.issues" :key="`${issue.stepId || ''}:${issue.code}:${index}`">
          <strong v-if="issue.stepId">{{ stepName(issue.stepId) }}</strong>
          <span>{{ issue.message }}</span>
        </li>
      </ul>
      <details v-if="current.steps.length" class="validation-steps">
        <summary>查看逐步推演</summary>
        <article v-for="step in current.steps" :key="step.id">
          <div><strong>{{ stepName(step.id) }}</strong><span>{{ stepLabels[step.status] || '核验记录' }}</span></div>
          <ul v-if="step.changes?.length">
            <li v-for="(change, index) in step.changes" :key="index">
              <span>{{ change.field }}</span>
              <span>{{ display(change.before) }} → {{ display(change.after) }}</span>
            </li>
          </ul>
        </article>
      </details>
      <details class="validation-evidence">
        <summary>验证依据与记录</summary>
        <p v-if="current.engine">验证器 {{ current.engine }}</p>
        <p v-if="current.planHash">方案标识 {{ current.planHash }}</p>
        <pre>{{ JSON.stringify(current, null, 2) }}</pre>
      </details>
      <details v-if="manual && saved" class="validation-evidence">
        <summary>查看制定时的验证</summary>
        <p>{{ labels[saved.status] }} · {{ formatDateTime(saved.observedAt) }}</p>
        <pre>{{ JSON.stringify(saved, null, 2) }}</pre>
      </details>
    </template>
    <p v-else class="validation-note">当前方案尚无独立验证记录。</p>
  </section>
</template>

<style scoped>
.goal-plan-validation header { display: flex; align-items: start; justify-content: space-between; gap: 16px; }
.goal-plan-validation h4 { margin: 0 0 8px; }
.goal-plan-validation header p, .validation-note { margin: 0 0 12px; color: var(--text-3); font-size: var(--fs-12); line-height: 1.7; }
.validation-verdict { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin: 12px 0; }
.validation-verdict > span:last-child { font-size: var(--fs-12); color: var(--text-3); }
.validation-prediction { margin: 12px 0; }
.validation-issues { display: grid; gap: 12px; margin: 12px 0; padding-left: 20px; }
.validation-issues strong { display: block; margin-bottom: 4px; }
.validation-issues span { white-space: pre-wrap; overflow-wrap: anywhere; }
.validation-steps article { padding: 12px 0; border-bottom: var(--border); }
.validation-steps article > div { display: flex; justify-content: space-between; gap: 16px; }
.validation-steps article > div > span { color: var(--text-3); font-size: var(--fs-12); }
.validation-steps ul { display: grid; gap: 8px; padding-left: 20px; margin: 12px 0 0; }
.validation-steps li { overflow-wrap: anywhere; }
.validation-steps li > span:first-child { margin-right: 12px; }
.validation-steps summary, .validation-evidence summary { cursor: pointer; font-size: var(--fs-12); color: var(--text-3); padding: 6px 0; }
.validation-evidence { margin-top: 12px; }
.validation-evidence p { font-size: var(--fs-12); color: var(--text-3); overflow-wrap: anywhere; }
.validation-evidence pre { max-height: 320px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; font-size: var(--fs-12); }
@media (max-width: 700px) { .goal-plan-validation header { flex-wrap: wrap; } }
</style>
