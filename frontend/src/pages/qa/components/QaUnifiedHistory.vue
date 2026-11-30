<script setup lang="ts">
import { ref, watch } from 'vue';
import type { WorkbenchHistoryItem } from '@/api/workbench';
import { pageSizeForHeight } from '@/composables/useAdaptivePageSize';
import { DeleteOutlined, EditOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons-vue';

const props = defineProps<{ rows: WorkbenchHistoryItem[]; selected: string; loading: boolean; disabled: boolean; canDelete: boolean; total: number; page: number; pageSize: number; active: boolean }>();
const emit = defineEmits<{ select: [item: WorkbenchHistoryItem]; rename: [item: WorkbenchHistoryItem]; delete: [item: WorkbenchHistoryItem]; create: []; page: [page: number]; resize: [size: number]; refresh: [] }>();
const viewport = ref<HTMLElement | null>(null);
watch([viewport, () => props.active], ([element, active], _, onCleanup) => {
  if (!element || !active) return;
  const measure = () => {
    const height = element.clientHeight;
    if (!height) return;
    const style = getComputedStyle(element);
    const rowHeight = Number.parseFloat(style.getPropertyValue('--history-row-height'));
    const gap = Number.parseFloat(style.rowGap) || 0;
    const size = pageSizeForHeight(height + gap, rowHeight + gap, 0, 1, 50, props.pageSize);
    if (size !== props.pageSize) emit('resize', size);
  };
  measure();
  if (typeof ResizeObserver === 'undefined') return;
  const observer = new ResizeObserver(measure);
  observer.observe(element);
  onCleanup(() => observer.disconnect());
}, { flush: 'post' });
const states: Record<string, string> = { queued: '待处理', running: '处理中', waiting_input: '等待补充', blocked: '需要处理',
  budget_exhausted: '已到限额', failed: '处理失败', paused: '已暂停', cancelled: '已取消',
  waiting_confirmation: '等待审批', waiting_action: '等待结果', unknown: '结果待核对' };
const badgeLabels: Record<string, string> = {
  waiting_confirmation: '待审批',
  waiting_input: '待补充',
  running: '处理中',
  queued: '待处理',
  waiting_action: '等待中',
  blocked: '需处理',
  failed: '失败',
  unknown: '待核对',
};
const badgeTone = (state?: string | null) =>
  state === 'waiting_confirmation' || state === 'waiting_input' || state === 'blocked' || state === 'unknown'
    ? 'warn'
    : state === 'failed'
      ? 'err'
      : 'info';
const itemKey = (item: WorkbenchHistoryItem) => `${item.kind}:${item.id}`;
function act(action: 'rename' | 'delete', item: WorkbenchHistoryItem) {
  if (props.disabled || !props.canDelete) return;
  if (action === 'rename') {
    if (item.kind === 'session') emit('rename', item);
  } else emit('delete', item);
}
</script>
<template>
  <div class="unified-history">
    <div class="history-tools">
      <a-button class="history-create" aria-label="新对话" :disabled="disabled" @click="emit('create')"><PlusOutlined aria-hidden="true" />新对话</a-button>
      <a-button type="text" class="history-refresh" :loading="loading" :disabled="disabled" aria-label="刷新历史记录" title="刷新历史记录" @click="emit('refresh')"><ReloadOutlined /></a-button>
    </div>
    <div ref="viewport" class="history-items" aria-label="对话与任务历史" :aria-busy="loading">
      <p v-if="!loading && !rows.length" class="history-empty">暂无对话</p>
      <div v-for="item in rows" :key="itemKey(item)" class="history-row" :class="{ selected: selected === itemKey(item) }">
        <button type="button" class="history-item" :aria-current="selected === itemKey(item) ? 'page' : undefined" :title="item.title + (item.state && states[item.state] ? `\n${states[item.state]}` : '')" :disabled="disabled" @click="emit('select', item)">
          <span class="history-title">{{ item.title }}</span>
          <span v-if="item.state && badgeLabels[item.state]" class="history-badge" :data-tone="badgeTone(item.state)">{{ badgeLabels[item.state] }}</span>
        </button>
        <div class="history-actions">
          <a-button v-if="item.kind === 'session'" type="text" size="small" class="history-action" :disabled="disabled || !canDelete" :aria-label="`重命名${item.title}`" title="重命名" @click.stop="act('rename', item)"><EditOutlined /></a-button>
          <a-button type="text" size="small" class="history-action" :disabled="disabled || !canDelete" :aria-label="`删除${item.title}`" title="删除对话" @click.stop="act('delete', item)"><DeleteOutlined /></a-button>
        </div>
      </div>
    </div>
    <a-pagination v-if="total > pageSize" size="small" :current="page" :page-size="pageSize" :total="total" :show-less-items="true" :show-size-changer="false" :disabled="disabled" @change="emit('page', $event)" />
  </div>
</template>
<style scoped>
.unified-history { display: flex; flex-direction: column; flex: 1; min-height: 0; min-width: 0; gap: 12px; }
.unified-history :deep(.ant-pagination) { display: flex; flex: none; flex-wrap: nowrap; align-items: center; justify-content: center; gap: 4px; white-space: nowrap; padding-top: 8px; border-top: 1px solid var(--divider-subtle); }
.unified-history :deep(.ant-pagination-item),
.unified-history :deep(.ant-pagination-prev),
.unified-history :deep(.ant-pagination-next),
.unified-history :deep(.ant-pagination-jump-prev),
.unified-history :deep(.ant-pagination-jump-next) { min-width: 22px; height: 22px; line-height: 20px; margin-inline-end: 0; }
.history-tools { display: flex; align-items: center; gap: 8px; flex: none; }
.unified-history .history-create { flex: 1; height: 34px; display: inline-flex; align-items: center; gap: 8px; padding: 0 12px; text-align: left; border-radius: 8px; border-color: var(--divider-subtle); background: var(--surface-panel, var(--g1)); color: var(--text-1); box-shadow: none; font-size: var(--font-secondary, 13px); font-weight: 500; transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease; }
.unified-history .history-create :deep(.anticon + span) { margin-inline-start: 0; }
.unified-history .history-create:hover:not(:disabled) { border-color: var(--brand); color: var(--brand-chip-text, var(--brand)); background: var(--brand-chip-bg); }
.unified-history .history-create:disabled { color: var(--text-3); background: var(--surface-subtle, var(--g2)); border-color: var(--divider-subtle); cursor: not-allowed; }
.history-refresh { flex: none; width: 34px; height: 34px; border-radius: 8px; color: var(--text-3); }
.history-refresh:hover:not(:disabled) { color: var(--text-1); background: var(--soft-chip-bg); }
.history-items { --history-row-height: 36px; flex: 1; min-height: 0; overflow-y: auto; display: flex; flex-direction: column; gap: 2px; scrollbar-width: thin; }
.history-row { display: flex; align-items: center; min-width: 0; min-height: var(--history-row-height); flex: none; border-radius: 8px; transition: background-color 0.14s ease; }
.history-item { display: flex; align-items: center; gap: 8px; flex: 1; min-width: 0; border: 0; border-radius: inherit; padding: 8px 4px 8px 12px; background: transparent; color: var(--text-2); text-align: left; white-space: nowrap; cursor: pointer; }
.history-title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: var(--font-secondary, 13px); font-weight: 400; line-height: 20px; }
.history-badge { flex: none; font-size: 11px; line-height: 16px; padding: 2px 8px; border-radius: 999px; background: var(--brand-chip-bg); color: var(--brand-chip-text); font-weight: 500; }
.history-badge[data-tone="warn"] { background: var(--warning-chip-bg); color: var(--warning); }
.history-badge[data-tone="err"] { background: var(--error-chip-bg); color: var(--error); }
.history-row.selected { background: var(--brand-chip-bg); }
.history-row.selected .history-item { color: var(--text-1); }
.history-row.selected .history-title { font-weight: 500; }
.history-actions { display: flex; flex: none; padding-inline: 4px; gap: 2px; }
.history-action { width: 26px; height: 26px; padding: 0; color: var(--text-3); border-radius: 6px; }
.history-action:hover:not(:disabled) { color: var(--text-1); background: var(--soft-chip-bg); }
.history-item:focus-visible, .history-action:focus-visible { outline: 2px solid var(--brand); outline-offset: -2px; }
.history-item:disabled { color: var(--text-3); background: transparent; cursor: not-allowed; }
.history-empty { color: var(--text-3); font-size: 12px; text-align: center; padding: 28px 12px; margin: 0; }
@media (hover: hover) and (pointer: fine) {
  .history-actions { opacity: 0; transition: opacity 0.12s ease; }
  .history-row:hover .history-actions, .history-row:focus-within .history-actions { opacity: 1; }
  .history-row:not(.selected):hover { background: var(--soft-chip-bg); }
  .history-row:not(.selected):hover .history-item { color: var(--text-1); }
}
@media (pointer: coarse) {
  .history-items { --history-row-height: 44px; }
  .history-create, .history-refresh { height: 44px; }
  .history-refresh { width: 44px; }
  .history-action { width: 44px; height: 44px; }
}
</style>
