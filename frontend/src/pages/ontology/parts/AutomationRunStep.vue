<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import type { AutomationApprovalDecision, AutomationStepRun } from '@/api/automations';
import { currentApiContext } from '@/api/http';
import Disclosure from '@/components/Disclosure.vue';
import StatusDot from '@/components/StatusDot.vue';
import { reviewFields } from '@/pages/ops/actionReview';
import { formatDateTime } from '@/utils/dateTime';
import { flowStates, flowTone, showFlowValue as show } from './automationPlan';

const props = defineProps<{
  step: AutomationStepRun;
  active: boolean;
  locked: boolean;
  approvalLocked: boolean;
  executionPaused: boolean;
  approvers?: { id: string; name: string }[];
}>();
const emit = defineEmits<{
  decide: [decision: AutomationApprovalDecision, comment: string];
  action: [operation: 'confirm-action' | 'query-action' | 'restore-effects'];
  resume: [];
  job: [id: string];
  child: [id: string];
}>();
const comment = ref('');
watch(() => props.step.approval?.assigneeId, () => { comment.value = ''; });
const children = computed(() => {
  const step = props.step;
  if (!['parallel', 'foreach', 'repeat'].includes(step.kind) || !step.result || typeof step.result !== 'object') return [];
  const items = (step.result as { children?: unknown }).children;
  return Array.isArray(items) ? items.filter(item => item && typeof item.id === 'string') : [];
});
const assignee = computed(() => {
  const id = props.step.approval?.assigneeId;
  return props.approvers?.find(person => person.id === id)?.name || id;
});
const approvalResult = computed(() => {
  const result = props.step.result;
  if (!result || typeof result !== 'object') return null;
  const value = result as { decision?: unknown; comment?: unknown };
  if (value.decision !== 'approve' && value.decision !== 'reject') return null;
  return { label: value.decision === 'approve' ? '已批准' : '已拒绝', comment: typeof value.comment === 'string' ? value.comment : '' };
});
const actionLink = computed(() => {
  const action = props.step.action;
  if (!action?.id) return undefined;
  const { ontologyId, ver } = currentApiContext();
  const tab = ['结果未知', '已对账'].includes(action.status) ? 'unknown' : action.status === '待确认' ? 'pending' : 'records';
  return { path: '/use/ops/actions', query: { ontology: ontologyId, ver, tab, act: action.id } };
});
</script>

<template>
  <article class="flow-run-step">
    <header>
      <strong>{{ step.name }}</strong>
      <span>{{ step.phase === 'compensation' ? '补偿' : '正向' }} · 尝试 {{ step.attempts }}</span>
      <StatusDot :tone="flowTone(step.state)" :text="flowStates[step.state] || step.state" />
    </header>
    <template v-if="step.approval">
      <dl class="flow-record">
        <dt>当前审批人</dt><dd>{{ assignee }}</dd>
        <dt>审批截止</dt><dd>{{ formatDateTime(step.approval.dueAt) }}</dd>
        <template v-if="step.approval.escalatedAt">
          <dt>已转派</dt><dd>{{ formatDateTime(step.approval.escalatedAt) }}</dd>
        </template>
        <template v-if="approvalResult">
          <dt>审批结论</dt><dd>{{ approvalResult.label }}</dd>
          <template v-if="approvalResult.comment"><dt>审批意见</dt><dd>{{ approvalResult.comment }}</dd></template>
        </template>
      </dl>
      <template v-if="active && step.approval.canDecide">
        <a-textarea v-model:value="comment" placeholder="审批意见（选填）" aria-label="审批意见" :maxlength="500" :rows="2" :disabled="approvalLocked || executionPaused" />
        <a-space wrap>
          <a-popconfirm title="批准并按保存的流程继续运行？" @confirm="emit('decide', 'approve', comment.trim())">
            <a-button type="primary" :disabled="approvalLocked || executionPaused">批准</a-button>
          </a-popconfirm>
          <a-popconfirm title="拒绝并按流程的失败策略处理？" @confirm="emit('decide', 'reject', comment.trim())">
            <a-button danger :disabled="approvalLocked || executionPaused">拒绝</a-button>
          </a-popconfirm>
        </a-space>
      </template>
    </template>
    <template v-else-if="['parallel', 'foreach', 'repeat'].includes(step.kind)">
      <div v-if="children.length" class="flow-child-runs">
        <button v-for="(child, index) in children" :key="child.id" type="button" @click="emit('child', child.id)">
          <span class="flow-child-index">{{ index + 1 }}</span>
          <span><strong>{{ child.name }}</strong><small class="num">{{ child.id }}</small></span>
          <StatusDot :tone="flowTone(child.state)" :text="flowStates[child.state] || child.state" />
          <span>查看</span>
        </button>
      </div>
      <Disclosure title="查看冻结输入与汇合结果">
        <dl class="flow-record"><dt>实际入参</dt><dd>{{ show(step.inputs) }}</dd><dt>步骤结果</dt><dd>{{ show(step.result) }}</dd></dl>
      </Disclosure>
    </template>
    <dl v-else class="flow-record"><dt>实际入参</dt><dd>{{ show(step.inputs) }}</dd><dt>步骤结果</dt><dd>{{ show(step.result) }}</dd></dl>
    <a-button v-if="step.jobId" class="flow-job-btn" @click="emit('job', step.jobId)">查看原函数任务 {{ step.jobId }}</a-button>
    <p v-if="step.errorMessage" class="c-error">{{ step.errorMessage }}</p>
    <div v-if="step.action" class="flow-action">
      <div class="flow-action-title">
        <strong>{{ step.action.action }}</strong>
        <span>{{ step.action.status }}</span>
      </div>
      <dl class="flow-record">
        <dt>对象</dt><dd>{{ step.action.objLabel || step.action.objId }}</dd>
        <dt>参数</dt><dd>{{ step.action.params }}</dd>
        <template v-if="actionLink"><dt>动作运行</dt><dd><router-link :to="actionLink">{{ step.action.id }}</router-link></dd></template>
        <dt>原回执</dt><dd>{{ step.action.extRef || '尚无外部回执' }}</dd>
        <template v-for="field in reviewFields(step.action)" :key="field.label"><dt>{{ field.label }}</dt><dd>{{ field.value }}</dd></template>
      </dl>
      <p v-if="step.action.unknownReason" class="c-error">{{ step.action.unknownReason }}</p>
      <a-space v-if="active" wrap>
        <a-popconfirm v-if="step.action.can?.confirm && step.action.status === '待确认'" title="已核对当前对象、参数及效果，确认执行？" @confirm="emit('action', 'confirm-action')">
          <a-button type="primary" :disabled="locked || executionPaused">确认执行此动作</a-button>
        </a-popconfirm>
        <a-button v-if="['blocked_unknown', 'waiting_action'].includes(step.state)" :disabled="locked" @click="emit('action', 'query-action')">查询原回执</a-button>
        <a-popconfirm v-if="step.action.can?.restoreLocalEffects" title="仅恢复该动作已完成外部回执对应的平台效果？" @confirm="emit('action', 'restore-effects')">
          <a-button :disabled="locked">恢复平台效果</a-button>
        </a-popconfirm>
        <a-button v-if="step.state === 'blocked_effects' && step.action.localEffectsState === 'applied'" :disabled="locked || executionPaused" @click="emit('resume')">平台效果已恢复，继续</a-button>
      </a-space>
    </div>
    <Disclosure v-if="step.history?.length" title="步骤处置记录">
      <ul><li v-for="(entry, index) in step.history" :key="index">{{ show(entry) }}</li></ul>
    </Disclosure>
  </article>
</template>

<style scoped>
.flow-run-step { border-top: var(--border); padding: 14px 0; display: grid; gap: 12px; min-width: 0; }
.flow-run-step > header { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.flow-run-step > header > span { font-size: var(--font-secondary); color: var(--text-3); }
.flow-record { margin: 0; display: grid; grid-template-columns: 90px minmax(0, 1fr); gap: 6px 12px; font-size: var(--font-secondary); }
.flow-record dt { color: var(--text-3); }
.flow-record dd { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.flow-action { background: var(--g2); padding: 12px 14px; border-radius: var(--radius); display: grid; gap: 10px; }
.flow-action-title { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; }
.flow-action-title span { color: var(--text-3); font-size: var(--font-secondary); }
.flow-job-btn { justify-self: start; }
.flow-child-runs { display: grid; gap: 8px; }
.flow-child-runs > button { display: flex; align-items: center; gap: 14px; width: 100%; padding: 10px 12px; background: var(--g1); color: inherit; border: var(--border); border-radius: var(--radius); text-align: left; cursor: pointer; }
.flow-child-runs > button:hover { border-color: var(--brand); }
.flow-child-runs > button > span:nth-child(2) { display: grid; gap: 4px; flex: 1; min-width: 0; }
.flow-child-runs small { font-size: var(--font-caption); color: var(--text-3); overflow-wrap: anywhere; }
.flow-child-index { color: var(--text-3); min-width: 20px; }
@media (max-width: 650px) { .flow-record { grid-template-columns: 76px minmax(0, 1fr); } }
</style>
