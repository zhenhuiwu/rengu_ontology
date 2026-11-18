<script setup lang="ts">
import type { WorkbenchHistoryItem } from '@/api/workbench';
import { DeleteOutlined, EditOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons-vue';

const props = defineProps<{ rows: WorkbenchHistoryItem[]; selected: string; loading: boolean; disabled: boolean; canDelete: boolean; total: number; page: number }>();
const emit = defineEmits<{ select: [item: WorkbenchHistoryItem]; rename: [item: WorkbenchHistoryItem]; delete: [item: WorkbenchHistoryItem]; create: []; page: [page: number]; refresh: [] }>();
const states: Record<string, string> = { queued: '待处理', running: '处理中', waiting_input: '等待补充', blocked: '需要处理',
  budget_exhausted: '已到限额', failed: '处理失败', paused: '已暂停', cancelled: '已取消',
  waiting_confirmation: '等待审批', waiting_action: '等待结果', unknown: '结果待核对' };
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
    <div class="history-items" aria-label="对话与任务历史" :aria-busy="loading">
      <p v-if="!loading && !rows.length" class="history-empty">暂无对话</p>
      <div v-for="item in rows" :key="itemKey(item)" class="history-row" :class="{ selected: selected === itemKey(item) }">
        <button type="button" class="history-item" :aria-current="selected === itemKey(item) ? 'page' : undefined" :title="item.title + (item.state && states[item.state] ? `\n${states[item.state]}` : '')" :disabled="disabled" @click="emit('select', item)">
          <span class="history-title">{{ item.title }}</span>
        </button>
        <div class="history-actions">
          <a-button v-if="item.kind === 'session'" type="text" size="small" class="history-action" :disabled="disabled || !canDelete" :aria-label="`重命名${item.title}`" title="重命名" @click.stop="act('rename', item)"><EditOutlined /></a-button>
          <a-button type="text" size="small" class="history-action" :disabled="disabled || !canDelete" :aria-label="`删除${item.title}`" title="删除对话" @click.stop="act('delete', item)"><DeleteOutlined /></a-button>
        </div>
      </div>
    </div>
    <a-pagination v-if="total > 10" size="small" :current="page" :page-size="10" :total="total" :show-less-items="true" :show-size-changer="false" :disabled="disabled" @change="emit('page', $event)" />
  </div>
</template>
<style scoped>
.unified-history { display: flex; flex-direction: column; flex: 1; min-height: 0; min-width: 0; gap: 14px; }
.unified-history :deep(.ant-pagination) { display: flex; flex-wrap: nowrap; align-items: center; justify-content: center; gap: 2px; white-space: nowrap; }
.unified-history :deep(.ant-pagination-item),
.unified-history :deep(.ant-pagination-prev),
.unified-history :deep(.ant-pagination-next),
.unified-history :deep(.ant-pagination-jump-prev),
.unified-history :deep(.ant-pagination-jump-next) { min-width: 22px; height: 22px; line-height: 20px; margin-inline-end: 0; }
.history-tools { display: flex; align-items: center; gap: 6px; flex: none; }
.unified-history .history-create { flex: 1; height: 32px; text-align: left; border-radius: 6px; border-color: var(--line-subtle, var(--g5)); background: var(--surface-panel, var(--g1)); color: var(--text-1); box-shadow: none; font-size: var(--font-body, 13px); font-weight: 400; }
.unified-history .history-create:disabled { color: var(--text-3); background: var(--surface-subtle, var(--g2)); opacity: .55; }
.history-refresh { flex: none; width: 30px; color: var(--text-3); }
.history-items { flex: 1; min-height: 0; overflow-y: auto; display: flex; flex-direction: column; gap: 3px; scrollbar-width: thin; }
.history-row { display: flex; align-items: center; min-width: 0; flex: none; border-radius: 7px; }
.history-item { display: block; flex: 1; min-width: 0; border: 0; border-radius: inherit; padding: 8px 0 8px 10px; background: transparent; color: var(--text-1); text-align: left; cursor: pointer; }
.history-title { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: var(--font-body, 13px); font-weight: 400; line-height: 20px; }
.history-row.selected { background: var(--brand-bg); }
.history-actions { display: flex; flex: none; padding-inline: 4px; }
.history-action { width: 26px; height: 28px; padding: 0; color: var(--text-3); border-radius: 5px; }
.history-item:focus-visible, .history-action:focus-visible { outline: 2px solid var(--brand); outline-offset: -2px; }
.history-item:disabled { opacity: .55; cursor: default; }
.history-empty { color: var(--text-3); font-size: 12px; text-align: center; padding: 24px 10px; margin: 0; }
@media (hover: hover) and (pointer: fine) {
  .history-actions { opacity: 0; }
  .history-row:hover .history-actions, .history-row:focus-within .history-actions { opacity: 1; }
  .history-row:not(.selected):hover { background: var(--g3); }
}
@media (pointer: coarse) {
  .history-create, .history-refresh { height: 44px; }
  .history-refresh { width: 44px; }
  .history-action { width: 44px; height: 44px; }
}
</style>
