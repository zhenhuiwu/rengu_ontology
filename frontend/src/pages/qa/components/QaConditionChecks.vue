<script setup lang="ts">
import type { QaConditionCheck } from '@/api/qa';
import { formatDateTime } from '@/utils/dateTime';
defineProps<{ checks?: QaConditionCheck[] }>();
const labels: Record<string, string> = {
  true: '已满足',
  false: '未满足',
  unknown: '无法核验',
  conflict: '证据冲突',
};
</script>
<template>
  <section v-if="checks?.length" class="condition-checks" aria-label="本体条件核验">
    <article v-for="check in checks" :key="check.observationId">
      <strong>{{ check.name }}</strong>
      <a-tag :color="check.truth === 'true' ? 'success' : check.truth === 'false' ? 'default' : 'warning'">
        {{ labels[check.truth] }}
      </a-tag>
      <p>由本体条件核验器计算 · {{ formatDateTime(check.observedAt) }}</p>
      <details>
        <summary>查看核验对象与版本</summary>
        <p>对象：{{ check.objectId }} · 条件版本：{{ check.version }}</p>
        <p>观察记录：{{ check.observationId }}</p>
      </details>
    </article>
  </section>
</template>
<style scoped>
.condition-checks {
  margin: 12px 40px 16px 0;
  display: grid;
  gap: 12px;
}
.condition-checks article {
  border: var(--border);
  border-radius: var(--radius);
  padding: 16px;
  background: var(--g1);
}
.condition-checks strong {
  margin-right: 12px;
}
.condition-checks p,
.condition-checks summary {
  font-size: var(--fs-12);
  color: var(--text-3);
  margin: 8px 0;
  overflow-wrap: anywhere;
}
.condition-checks summary {
  cursor: pointer;
}
</style>
