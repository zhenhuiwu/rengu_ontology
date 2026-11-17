<script setup lang="ts">
import type { ReadTask } from '@/api/qaTasks';
defineProps<{ task: ReadTask }>();
const states: Record<string, string> = { pending: '待核查', satisfied: '满足', not_met: '未满足', unverifiable: '无法核验' };
const outcomes: Record<string, string> = { in_progress: '尚未完成验收', achieved: '验收条件已满足', not_met: '验收条件未满足', unverifiable: '验收证据不足' };
</script>
<template>
  <section v-if="task.acceptance && !task.evidenceUnavailable" class="goal-acceptance" aria-label="目标验收">
    <header><h3>目标验收</h3><strong>{{ outcomes[task.acceptance.status] || task.acceptance.status }}</strong></header>
    <p v-if="task.origin?.kind === 'event'" class="t-12 c-3">由事件 {{ task.origin.eventId }} 自动发起</p>
    <ul><li v-for="item in task.acceptance.criteria" :key="item.id"><span>{{ item.description }}</span><a-tag :color="item.status === 'satisfied' ? 'success' : item.status === 'pending' ? 'default' : 'warning'">{{ states[item.status] }}</a-tag><p>{{ item.reason }}</p><small v-if="item.evidenceStepIds.length">证据步骤：{{ item.evidenceStepIds.join('、') }}</small></li></ul>
    <p v-if="task.conclusion?.modelWarning" class="c-warning">{{ task.conclusion.modelWarning }}</p>
  </section>
</template>
<style scoped>
.goal-acceptance { border: var(--border); border-radius: 8px; padding: 16px 20px; }
.goal-acceptance header { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 12px; }
.goal-acceptance h3, .goal-acceptance p { margin: 0; }
.goal-acceptance ul { padding: 0; margin: 12px 0 0; list-style: none; }
.goal-acceptance li { padding: 12px 0; border-top: var(--border); }
.goal-acceptance li > span { margin-right: 12px; }
.goal-acceptance p, .goal-acceptance small { display: block; color: var(--text-2); margin-top: 8px; line-height: 1.6; }
</style>
