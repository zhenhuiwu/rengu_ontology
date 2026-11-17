<script setup lang="ts">
import { computed } from 'vue';
import type { QaQueryExecution, QaQuerySource } from '@/api/qa';
import { formatTableValue } from '@/utils/dateTime';

const props = defineProps<{ sources?: QaQuerySource[]; execution?: QaQueryExecution }>();
const sources = computed(() => {
  const seen = new Set<string>();
  return (props.sources ?? []).filter(source => {
    const key = JSON.stringify([source.datasourceId, source.objectType, source.index]);
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
});
const sourceName = (source: QaQuerySource) => [source.sourceType || '数据库', source.objectName || source.objectType].filter(Boolean).join(' · ');
const readTime = (source: QaQuerySource) => {
  const value = source.readAt || source.queriedAt;
  return value ? formatTableValue(value, 'timestamp') : '';
};
const capturedTime = (source: QaQuerySource) => {
  const value = source.dataUpdatedAt || source.dataCheckedAt;
  return value ? { label: source.dataUpdatedAt ? '捕获数据更新时间' : '捕获数据核验时间', value: formatTableValue(value, 'timestamp') } : null;
};
const cdcNotice = (source: QaQuerySource) => {
  const phase = source.cdc?.phase;
  if (typeof phase !== 'string' || !phase || phase === 'streaming') return '';
  return `当次读取证据：${phase === 'reconnecting' ? 'CDC重连中' : 'CDC未处于持续同步状态'}；实时新鲜度未核验；仅代表已捕获数据。`;
};
</script>

<template>
  <details v-if="sources.length || execution?.steps?.length" class="qa-query-sources t-12">
    <summary><span>数据来源<template v-if="execution?.steps?.length">与查询过程</template></span><span class="qa-source-names">{{ [...new Set(sources.map(source => source.sourceType || '数据库'))].join(' · ') }}</span></summary>
    <div class="qa-source-content">
      <ul v-if="sources.length" class="qa-source-list">
        <li v-for="(source, index) in sources" :key="index"><span>{{ sourceName(source) }}<span v-if="source.dataVersion != null" class="qa-source-version">数据版本 {{ source.dataVersion }}</span></span><span v-if="readTime(source) || capturedTime(source)" class="qa-source-times"><span v-if="readTime(source)">读取时间：<time>{{ readTime(source) }}</time></span><span v-if="capturedTime(source)">{{ capturedTime(source)?.label }}：<time>{{ capturedTime(source)?.value }}</time></span></span><span v-if="cdcNotice(source)" class="qa-source-freshness c-warning">{{ cdcNotice(source) }}</span></li>
      </ul>
      <p v-if="execution?.consistency" class="qa-consistency">{{ execution.consistency.mode === 'shared_local_snapshot' ? '本次本地读取共用事务快照' : '本次跨源读取采用各来源独立快照' }}</p>
      <ol v-if="execution?.steps?.length" class="qa-query-steps">
        <li v-for="step in execution.steps" :key="step.id"><span>{{ step.name || step.object || step.id }}</span><span class="qa-step-result"><template v-if="step.reused">复用本轮结果</template><template v-else-if="typeof step.rows === 'number'">读取 {{ step.rows }} 条</template><span v-if="typeof step.elapsedMs === 'number'">{{ (step.elapsedMs / 1000).toFixed(2) }} 秒</span></span></li>
      </ol>
    </div>
  </details>
</template>

<style scoped>
.qa-query-sources { margin: 0 40px 10px 0; color: var(--g9); }
.qa-source-version { margin-left: 12px; color: var(--g8); }
.qa-consistency { margin: 8px 0; color: var(--g8); }
summary { cursor: pointer; padding: 7px 12px; width: fit-content; max-width: 100%; border-radius: var(--radius); }
summary:hover { background: var(--g2); }
summary:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
.qa-source-names { margin-left: 12px; color: var(--g9); overflow-wrap: anywhere; }
.qa-source-content { margin-top: 4px; padding: 8px 16px; border: var(--border); border-radius: var(--radius); background: var(--g1); }
.qa-source-list { margin: 0; padding: 0; list-style: none; }
.qa-source-times { display: grid; gap: 4px; }
.qa-source-freshness { flex-basis: 100%; }
.qa-source-list li, .qa-query-steps li { display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap; gap: 6px 20px; padding: 6px 0; overflow-wrap: anywhere; }
time, .qa-step-result { color: var(--g9); font-variant-numeric: tabular-nums; }
.qa-query-steps { margin: 6px 0 0; padding: 6px 0 0; list-style: none; border-top: var(--border); counter-reset: steps; }
.qa-query-steps li > span:first-child::before { counter-increment: steps; content: counter(steps) '. '; color: var(--g8); }
.qa-step-result { display: inline-flex; gap: 12px; }
</style>
