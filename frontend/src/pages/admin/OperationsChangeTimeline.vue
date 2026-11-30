<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import type { OperationsChange } from '@/api/operations';
import { currentApiContext } from '@/api/http';
import { formatDateTime } from '@/utils/dateTime';

const props = defineProps<{ rows: OperationsChange[]; loading: boolean; error: string }>();
const route = useRoute();
const scope = computed(() => ({ontology: route.query.ontology, ver: route.query.ver, previewAs: route.query.previewAs}));
const previewing = computed(() => !!(scope.value.previewAs || currentApiContext().previewAs));
const selected = ref<number>();
const detail = computed(() => props.rows.find(row => row.id === selected.value));
const sourceLink = computed(() => {
  const row = detail.value, src = row?.currentSource;
  if (!row || !src) return;
  const sync = src.canViewSync && !scope.value.ver && !currentApiContext().ver && !previewing.value;
  return { name: 'connections', query: { ...scope.value, ds: src.id, ...(sync ? { tab:'sync', syncQuery: row.objectType } : {}) } };
});
watch(() => props.rows, rows => { if (!rows.some(r => r.id === selected.value)) selected.value = undefined; });
const statuses: Record<string, string> = { satisfied: '目标已满足', pending: '目标尚未满足', unverifiable: '证据不足' };
const operations: Record<string, string> = { update: '更新', insert: '新增', delete: '删除', upsert: '写入', create: '新增' };
const operation = (value: string) => operations[value?.toLowerCase()] ?? value;
const at = (value: string | null | undefined) => {
  if (!value) return '未观测';
  const fraction = /:\d{2}\.(\d+)/.exec(value)?.[1];
  return formatDateTime(value) + (fraction ? '.' + fraction.slice(0, 3).padEnd(3, '0') : '');
};
function duration(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return '未观测';
  const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 3 });
  if (value < 0) return `时间顺序异常（${number.format(value)} ms）`;
  return value < 1000 ? `${number.format(value)} ms` : `${number.format(value / 1000)} 秒`;
}
const columns = [
  { title: '变更对象', key: 'object', width: '21%' }, { title: '源端变化时间', key: 'source', width: '19%' },
  { title: '平台应用时间', key: 'applied', width: '20%' }, { title: '首次目标核验时间', key: 'read', width: '23%' },
  { title: '端到端耗时', key: 'duration', width: '17%' },
];
const filePosition = computed(() => {
  const pos = detail.value?.position;
  return pos && [pos.file, pos.position].filter(item => item != null && item !== '').join(' · ');
});
</script>

<template>
  <a-table :columns="columns" :data-source="rows" :loading="loading" :pagination="false"
    row-key="id" size="small" table-layout="fixed" :scroll="{ x: 850 }"
    :locale="{ emptyText: error ? '变更时序未读取成功' : '当前本体和筛选范围内暂无变更记录' }">
    <template #bodyCell="{ column, record }">
      <template v-if="column.key === 'object'">
        <button type="button" class="ui-text-btn change-id" :title="record.objectType" @click="selected = record.id">{{ record.objectType }}</button>
        <div class="t-12 c-3 change-id" :title="record.objectId || ''">{{ operation(record.operation) }}{{ record.objectId ? ' · ' + record.objectId : '' }}</div>
      </template>
      <span v-else-if="column.key === 'source'" class="num">{{ at(record.sourceAt) }}</span>
      <template v-else-if="column.key === 'applied'">
        <div class="num">{{ at(record.appliedAt) }}</div>
        <div class="t-12 c-3">源端至应用 {{ duration(record.sourceToApplyMs) }}</div>
      </template>
      <template v-else-if="column.key === 'read'">
        <div class="num">{{ at(record.reads[0]?.observedAt) }}</div>
        <div class="t-12 c-3">应用至核验 {{ duration(record.applyToReadMs) }}</div>
      </template>
      <template v-else>
        <div class="num">{{ duration(record.sourceToReadMs) }}</div>
        <button type="button" class="ui-text-btn t-12" @click="selected = record.id">
          {{ record.reads.length ? (statuses[record.reads[0].status] ?? record.reads[0].status) : '查看记录' }}
        </button>
      </template>
    </template>
  </a-table>
  <a-drawer :open="!!detail" :width="'min(580px, 100vw)'" title="变更与目标核验" @close="selected = undefined">
    <template v-if="detail">
      <a-descriptions bordered size="small" :column="1">
        <a-descriptions-item label="对象类型">{{ detail.objectType }}</a-descriptions-item>
        <a-descriptions-item label="对象编号">{{ detail.objectId ?? '未观测' }}</a-descriptions-item>
        <a-descriptions-item label="变更操作">{{ operation(detail.operation) }}</a-descriptions-item>
        <a-descriptions-item v-if="sourceLink && detail.currentSource" label="当前绑定连接">
          <router-link :to="sourceLink">{{ detail.currentSource.name }}</router-link>
        </a-descriptions-item>
        <a-descriptions-item v-if="detail.eventId || detail.eventKey" label="变更事件">{{ detail.eventId || detail.eventKey }}</a-descriptions-item>
        <a-descriptions-item v-if="filePosition" label="源端日志位置">{{ filePosition }}</a-descriptions-item>
        <a-descriptions-item v-if="detail.position?.generation != null" label="源端代次">{{ detail.position.generation }}</a-descriptions-item>
        <a-descriptions-item label="源端变化">{{ at(detail.sourceAt) }}</a-descriptions-item>
        <a-descriptions-item label="平台应用">{{ at(detail.appliedAt) }}</a-descriptions-item>
      </a-descriptions>
      <h3 class="change-heading">目标核验记录</h3>
      <a-empty v-if="!detail.reads.length" description="暂无与此次变更匹配的目标核验记录" />
      <ul v-else class="change-reads">
        <li v-for="read in detail.reads" :key="read.taskId + read.observedAt">
          <strong>{{ statuses[read.status] ?? read.status }}</strong><span class="num">{{ at(read.observedAt) }}</span>
          <router-link v-if="!previewing" :to="{ name:'business-goals', query: { ...scope, task:read.taskId } }">查看目标任务 {{ read.taskId }}</router-link>
          <span v-else class="c-3">任务 {{ read.taskId }}</span>
        </li>
      </ul>
    </template>
  </a-drawer>
</template>

<style scoped>
.change-id { display: block; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.change-heading { margin: var(--space-5) 0 var(--space-3); font-size: var(--font-section); }
.change-reads { margin: 0; padding: 0; list-style: none; }
.change-reads li { display: grid; grid-template-columns: 1fr auto; gap: 4px 12px; padding: var(--space-3) 0; border-bottom: var(--border); }
.change-reads li > :last-child { grid-column: 1 / -1; overflow-wrap: anywhere; }
</style>
