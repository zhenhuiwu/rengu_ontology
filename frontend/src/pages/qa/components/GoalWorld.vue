<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import * as goals from '@/api/goals';
import type { ReadTask } from '@/api/qaTasks';
import { formatDateTime } from '@/utils/dateTime';

const props = defineProps<{ task: ReadTask }>();
const snapshot = ref<goals.WorldState | null>(null);
const inspection = ref<goals.OperationInspection | null>(null);
const busy = ref(false);
const error = ref('');
let epoch = 0;
const saved = computed(() => props.task.goalRuntime?.world);
/** 新观测比已保存的更新才替换；否则继续显示上次保存的事实。 */
const current = computed(() => (
  snapshot.value && (!saved.value || Date.parse(snapshot.value.observedAt || '') > Date.parse(saved.value.observedAt || ''))
    ? snapshot.value
    : saved.value || snapshot.value
));
const steps = computed(() => props.task.goalRuntime?.plan?.steps.filter(step => (
  ['execute_action', 'office_operation'].includes(step.tool)
)) || []);
const text = (value: unknown) => {
  if (value === undefined) return '未取得';
  if (value === null) return '空值';
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
};
const kindLabel: Record<string, string> = {
  office_ticket: '工单状态与办理条件',
  sustained: '持续观察窗口',
  metric: '指标条件',
  collection: '对象集合条件',
  object: '对象状态',
};
const label = (path: string, kind?: string) => (
  props.task.goalRuntime?.acceptanceLabels?.[path]
  || kindLabel[kind || '']
  || `条件 ${path.replace('root', '1')}`
);

async function refresh(step?: string) {
  if (busy.value) return;
  const token = epoch;
  busy.value = true;
  error.value = '';
  try {
    if (step) {
      const value = await goals.inspectStep(props.task.id, step);
      if (token === epoch) inspection.value = value;
      return;
    }
    const value = await goals.world(props.task.id);
    if (token === epoch) snapshot.value = value;
  } catch (cause) {
    if (token === epoch) error.value = cause instanceof Error ? cause.message : '状态核对未完成';
  } finally {
    if (token === epoch) busy.value = false;
  }
}

function dropSnapshot() {
  epoch++;
  snapshot.value = null;
  inspection.value = null;
  busy.value = false;
}

watch([() => props.task.id, () => props.task.goalRevision], () => {
  dropSnapshot();
  error.value = '';
}, { immediate: true });
watch(() => saved.value?.invalidated, (value) => {
  if (value) snapshot.value = null;
});
watch(() => props.task.goalRuntime?.eventRevision, dropSnapshot);
watch(() => JSON.stringify(props.task.goalRuntime?.acceptance), dropSnapshot);
onBeforeUnmount(() => { epoch++; });
</script>

<template>
  <section class="goal-world">
    <header>
      <div>
        <h4>事实与目标差距</h4>
        <p>从本体重新读取并核验；预计变化与已经发生的事实分别显示。</p>
      </div>
      <a-button :loading="busy" @click="refresh()">核对当前状态</a-button>
    </header>
    <a-alert v-if="error" type="warning" :message="error" show-icon />
    <template v-if="current">
      <a-alert v-if="current.invalidated" type="warning" message="对象发生了新变化，以下旧观测需要重新核对。" show-icon />
      <p class="muted">观测时间：{{ formatDateTime(current.observedAt) }} · 当前核对不改写历史结论</p>
      <ul class="facts">
        <li v-for="fact in current.facts" :key="fact.path">
          <a-tag :color="current.invalidated ? 'warning' : fact.truth === 'true' ? 'success' : fact.truth === 'unknown' ? 'warning' : 'default'">
            {{ current.invalidated ? '待重新核对' : fact.truth === 'true' ? '已证实' : fact.truth === 'false' ? '尚未满足' : '未知' }}
          </a-tag>
          <div>
            <strong>{{ label(fact.path, fact.kind) }}</strong>
            <p v-if="fact.actual !== undefined">
              实际：{{ text(fact.actual) }}
              <template v-if="fact.expected !== undefined"> · 要求：{{ text(fact.expected) }}</template>
            </p>
            <p v-if="fact.reason">{{ fact.reason }}</p>
          </div>
        </li>
      </ul>
      <p v-if="current.changes.length">本次观测到 {{ current.changes.length }} 项条件变化。</p>
      <p class="muted">{{ current.meaning }}</p>
    </template>
    <p v-else class="muted">尚无独立状态观测。未知信息不会被当作目标已满足。</p>
    <details v-if="steps.length">
      <summary>检查操作条件与预计变化</summary>
      <a-space wrap>
        <a-button v-for="step in steps" :key="step.id" :disabled="busy" @click="refresh(step.id)">{{ step.name }}</a-button>
      </a-space>
      <template v-if="inspection">
        <p>{{ inspection.alreadySatisfied ? '当前状态已经满足，无需重复修改。' : inspection.applicable ? '当前提交条件通过；以下为声明效果，尚未执行。' : '当前条件不允许执行。' }}</p>
        <ul>
          <li v-for="failure in inspection.checks.failed" :key="failure.name">{{ failure.fail }}</li>
          <li v-for="(change, index) in inspection.expectedChanges" :key="index">
            {{ change.field || change.criterion?.field }}：{{ text(change.before) }} → {{ text(change.after) }}
          </li>
          <li v-for="(item, index) in inspection.unmodelledEffects" :key="`unknown-${index}`">无法推演：{{ item.reason }}</li>
        </ul>
      </template>
    </details>
  </section>
</template>

<style scoped>
.goal-world { border-top: 1px solid var(--g5); padding: 16px 0; }
.goal-world header { display: flex; justify-content: space-between; gap: 16px; align-items: flex-start; }
.goal-world h4 { margin: 0; }
.goal-world p { line-height: 1.6; margin: 6px 0; font-size: var(--fs-12); }
.muted, .goal-world header p { color: var(--text-3); }
.facts { list-style: none; padding: 0; display: grid; gap: 12px; }
.facts li { display: flex; align-items: flex-start; gap: 8px; }
.facts strong { font-weight: 500; }
.goal-world details { margin-top: 12px; }
.goal-world summary { cursor: pointer; margin-bottom: 10px; }
.goal-world ul { overflow-wrap: anywhere; }
@media (max-width: 700px) {
  .goal-world header { display: block; }
}
</style>
