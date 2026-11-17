<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import type { ReadTask, TaskConfirmation } from '@/api/qaTasks';
import { currentApiContext } from '@/api/http';
import { useConfirmStore } from '@/stores/confirm';
import ActionReview from '@/pages/ops/ActionReview.vue';
import Disclosure from '@/components/Disclosure.vue';
import { declaredEditText, reviewFields } from '@/pages/ops/actionReview';
import { actionPhaseText, localEffectsText } from '@/pages/ops/localEffects';

const props = defineProps<{ task: ReadTask; disabled: boolean; paused: boolean }>();
const emit = defineEmits<{ confirm: [body: TaskConfirmation]; query: [] }>();
const confirm = useConfirmStore(), confirming = ref(false);
const proposal = computed(() => props.task.pendingAction || props.task.suggestedAction);
const declaredEffects = computed(() => [...(proposal.value?.action?.writeback?.edits ?? []).map(item => ({ kind: '编辑', ...item })),
  ...(proposal.value?.action?.writeback?.effects ?? [])]);
const run = computed(() => props.task.actionRun?.runId ? { ...props.task.actionRun.receipt, status: props.task.actionRun.status } : null);
const blocked = computed(() => props.task.evidenceUnavailable || (props.paused ? '当前本体自动化已暂停' : '')
  || (!props.task.pendingAction && props.task.suggestedAction ? props.task.suggestedAction.executionBlockedReason || '这是已保存的建议，未执行；不能从该建议直接确认操作。' : '')
  || (props.task.readOnlyConstraint === true ? proposal.value?.executionBlockedReason || '当前任务有只读约束；如需操作，请明确修订目标后重新核对建议。' : '')
  || proposal.value?.executionBlockedReason
  || ((props.task.actionSuggestions ?? props.task.allowActions) !== true ? '当前目标未允许提出需要确认的操作' : '')
  || (proposal.value && proposal.value.goalRevision !== props.task.goalRevision ? '目标已修订，请重新核对当前建议' : ''));
const signature = () => JSON.stringify([currentApiContext(), props.task.id, props.task.version, props.task.state, props.task.goalRevision,
  proposal.value?.proposalId, proposal.value?.digest, props.paused, props.task.readOnlyConstraint, props.task.actionSuggestions, !!props.task.pendingAction, proposal.value?.executionBlockedReason]);
const verificationText = computed(() => {
  const value = props.task.verificationOutcome;
  const state = value?.outcome || value?.status;
  return state === 'verified' ? '目标效果已核验' : state === 'not_met' ? '目标效果尚未达到'
    : state === 'unobservable' ? '当前无法核验目标效果' : '目标效果待核验';
});
const show = (value: unknown) => JSON.stringify(value, null, 2);
function stopConfirmation() { if (confirming.value) { confirm.settle(false); confirming.value = false; } }
watch(signature, stopConfirmation);
onBeforeUnmount(stopConfirmation);
async function requestConfirmation() {
  const item = proposal.value, key = signature();
  if (!item || props.task.state !== 'waiting_confirmation' || props.disabled || blocked.value || confirming.value || props.task.actionRun) return;
  const body = { expectedVersion: props.task.version, proposalId: item.proposalId, digest: item.digest };
  confirming.value = true;
  try {
    const ok = await confirm.ask({
      title: item.action?.name || item.input.actionType, target: `${item.input.objKind} · ${item.input.objId}`,
      tag: '任务操作待确认', irreversible: true, okText: '确认本次操作', blocked: blocked.value,
      fields: [
        { label: '目标修订', value: String(item.goalRevision) },
        { label: '动作版本', value: item.input.expectedTypeVersion },
        ...Object.entries(item.input.params).map(([label, value]) => ({ label, value: JSON.stringify(value) })),
        { label: '依据', value: item.reason },
        ...(declaredEffects.value.length ? [{ label: '定义声明的影响', value: declaredEffects.value.map(declaredEditText).join('；') }] : []),
        { label: '证据步骤', value: item.evidenceStepIds.join('、') },
        { label: '效果核验', value: `${item.verification.objectType} · ${item.verification.objectId}：`
          + item.verification.conditions.map(condition => `${condition.field} = ${JSON.stringify(condition.equals)}`).join('；') },
        ...reviewFields(item.action ?? {}),
      ],
      impact: item.action?.desc || '确认后依照当前动作策略提交；成功回执后仍须读取并核验目标效果。',
    });
    if (ok && key === signature() && !props.disabled && !blocked.value && !props.task.actionRun) emit('confirm', body);
  } finally { confirming.value = false; }
}
</script>

<template>
  <section v-if="proposal || task.actionRun?.runId || task.verificationOutcome" class="task-action" aria-label="任务操作与效果核验">
    <template v-if="proposal && !task.actionRun">
      <h3>{{ !task.pendingAction ? '建议，未执行' : task.readOnlyConstraint ? '操作建议 · 当前只读' : '待你确认' }}</h3><p>{{ proposal.action?.name || proposal.input.actionType }} · {{ proposal.input.objKind }} / {{ proposal.input.objId }}</p>
      <p class="c-2">{{ proposal.reason }}</p><dl><dt>动作版本</dt><dd>{{ proposal.input.expectedTypeVersion }}</dd><dt>参数</dt><dd><pre>{{ show(proposal.input.params) }}</pre></dd><dt>依据步骤</dt><dd>{{ proposal.evidenceStepIds.join('、') }}</dd><dt>核验目标</dt><dd>{{ proposal.verification.objectType }} / {{ proposal.verification.objectId }}<p v-for="condition in proposal.verification.conditions" :key="condition.field">{{ condition.field }} = {{ JSON.stringify(condition.equals) }}</p></dd></dl>
      <div v-if="declaredEffects.length"><strong>定义声明的影响</strong><p v-for="(item, index) in declaredEffects" :key="index">{{ declaredEditText(item) }}</p></div>
      <Disclosure v-if="proposal.action?.conds?.length" title="查看提交条件，确认后仍按当前状态复核"><p v-for="(condition, index) in proposal.action.conds" :key="index">{{ condition.name }}：{{ condition.expr }}</p></Disclosure>
      <ActionReview v-bind="proposal.action || {}" />
      <a-alert v-if="blocked && (!paused || task.evidenceUnavailable)" type="warning" :message="blocked" show-icon />
      <a-button v-if="task.pendingAction && task.state === 'waiting_confirmation'" type="primary" :disabled="disabled || !!blocked || confirming" @click="requestConfirmation">核对并确认操作</a-button>
    </template>
    <template v-if="task.actionRun?.runId">
      <h3>原操作回执</h3><div class="task-action-tools"><a-tag>{{ run ? actionPhaseText(run) : task.actionRun.status }}</a-tag><span>{{ task.actionRun.runId }}</span><a-button :disabled="disabled" @click="emit('query')">查询原回执</a-button><router-link :to="{ name: 'action-center', query: { ontology: currentApiContext().ontologyId, act: task.actionRun.runId, tab: task.actionRun.status === '结果未知' ? 'unknown' : 'records' } }">查看原运行</router-link></div>
      <a-alert v-if="task.actionRun.status === '结果未知' || task.state === 'unknown'" type="warning" message="操作结果仍未知，请核对原运行；后续依赖步骤已阻断。" show-icon />
      <dl v-if="task.actionRun.receipt"><dt>外部回执编号</dt><dd>{{ task.actionRun.receipt.extRef || '未提供外部回执编号' }}</dd><template v-if="task.actionRun.receipt.reconcile"><dt>对账状态</dt><dd>{{ task.actionRun.receipt.reconcile }}</dd></template></dl>
      <p v-if="task.actionRun.receipt?.unknownReason || task.actionRun.receipt?.failReason" class="c-warning">{{ task.actionRun.receipt.unknownReason || task.actionRun.receipt.failReason }}</p>
      <p v-if="run && localEffectsText(run)" class="c-2">{{ localEffectsText(run) }}</p>
      <ActionReview v-bind="task.actionRun.receipt || {}" />
    </template>
    <div v-if="task.actionRun?.runId || task.verificationOutcome" class="task-verification"><strong>{{ verificationText }}</strong><p v-if="task.verificationOutcome?.message">{{ task.verificationOutcome.message }}</p><Disclosure v-if="task.verificationOutcome" title="查看效果核验证据"><pre>{{ show(task.verificationOutcome) }}</pre></Disclosure></div>
  </section>
</template>

<style scoped>
.task-action { display: grid; gap: 12px; padding: 16px 0; border-top: var(--border); overflow-wrap: anywhere; }
.task-action h3 { margin: 0; font-size: var(--font-section); }.task-action p { margin: 0; }
.task-action dl { display: grid; grid-template-columns: 96px minmax(0, 1fr); gap: 12px; margin: 0; }
.task-action dt { color: var(--text-2); }.task-action dd { margin: 0; }
.task-action pre { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.task-action-tools { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.task-verification { display: grid; gap: 8px; padding-top: 12px; border-top: var(--border); }
</style>
