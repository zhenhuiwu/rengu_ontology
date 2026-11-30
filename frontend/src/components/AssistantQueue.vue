<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { DeleteOutlined, EditOutlined, LoadingOutlined } from '@ant-design/icons-vue';
import type { QueuedMessage } from '@/api/assistantQueue';
import { assistantProgress, changeQueuedMessage } from '@/api/assistantQueue';
const props = defineProps<{ items: QueuedMessage[]; error?: string; uncertain?: boolean; disabled?: boolean; more?: boolean; hideRunning?: boolean }>();
const emit = defineEmits<{ change: [item: QueuedMessage, operation: 'edit' | 'cancel' | 'retry', message?: string]; updated: []; recover: []; retry: []; more: [] }>();
const waiting = computed(() => props.items.filter(item => item.editable || item.state === 'failed'));
const current = computed(() => props.hideRunning ? undefined : props.items.find(item => ['running', 'waiting'].includes(item.state) && !item.editable));
const currentStep = computed(() => current.value?.progress?.slice(-1)[0]?.label || '');
const page = ref(1);
const visibleWaiting = computed(() => waiting.value.slice((page.value - 1) * 3, page.value * 3));
const progressItem = ref<QueuedMessage | null>(null), progressRows = ref<{ id: number; label: string }[]>([]);
const progressNext = ref<number | null>(null), progressBusy = ref(false), progressError = ref('');
const cursors = ref([0]);
let progressRequest = 0;
async function readProgress(item: QueuedMessage, after = 0, direction: 'open' | 'next' | 'previous' = 'open') {
  const request = ++progressRequest;
  progressItem.value = item; progressBusy.value = true; progressError.value = ''; progressRows.value = [];
  try {
    const result = await assistantProgress(item.id, after);
    if (request !== progressRequest || progressItem.value?.id !== item.id) return;
    if (direction === 'next') cursors.value.push(after);
    else if (direction === 'previous') cursors.value.pop();
    else cursors.value = [0];
    progressRows.value = result.items; progressNext.value = result.nextAfter;
  } catch (cause) { if (request === progressRequest) progressError.value = cause instanceof Error ? cause.message : '无法读取进展'; }
  finally { if (request === progressRequest) progressBusy.value = false; }
}
async function previousProgress() {
  if (!progressItem.value || cursors.value.length < 2) return;
  const previous = cursors.value[cursors.value.length - 2];
  await readProgress(progressItem.value, previous, 'previous');
}
watch(() => waiting.value.length, length => { page.value = Math.min(page.value, Math.max(1, Math.ceil(length / 3))); });
watch(() => props.items, items => { if (progressItem.value && !items.some(item => item.id === progressItem.value?.id)) { progressRequest++; progressItem.value = null; } });
const editing = ref<QueuedMessage | null>(null), text = ref(''), editBusy = ref(false), editError = ref('');
watch(() => props.items, items => { if (editing.value && !items.some(item => item.id === editing.value?.id)) editing.value = null; });
function edit(item: QueuedMessage) { editing.value = item; text.value = item.message; editError.value = ''; }
async function save() {
  const item = editing.value;
  if (!item || !text.value.trim() || editBusy.value || props.disabled) return;
  editBusy.value = true; editError.value = '';
  try { await changeQueuedMessage(item, 'edit', text.value.trim()); if (editing.value?.id === item.id) editing.value = null; emit('updated'); }
  catch (cause) { if (editing.value?.id === item.id) editError.value = cause instanceof Error ? cause.message : '修改尚未保存，请核对当前状态'; }
  finally { editBusy.value = false; }
}
</script>
<template>
  <section v-if="current || waiting.length || error || uncertain" class="assistant-queue" aria-label="消息队列">
    <div v-if="current" class="aq-card aq-running" role="status">
      <div class="aq-status-row">
        <LoadingOutlined v-if="current.state === 'running'" spin class="aq-spin" />
        <span class="aq-status-label">{{ currentStep || '正在处理' }}</span>
        <span class="aq-status-msg" :title="current.message">{{ current.message }}</span>
        <a-button type="link" size="small" class="aq-link" @click="readProgress(current)">查看进度</a-button>
      </div>
      <p v-if="current.error" class="aq-inline-error">{{ current.error }}</p>
    </div>
    <div v-if="waiting.length" class="aq-card aq-waiting">
      <div class="aq-card-head">
        <span>待处理</span>
        <span class="aq-count">{{ waiting.length }}</span>
      </div>
      <div v-for="item in visibleWaiting" :key="item.id" class="queued-row">
        <span :title="item.message">{{ item.message }}</span>
        <a-button v-if="item.editable" type="text" size="small" class="aq-icon-btn" aria-label="编辑排队消息" :disabled="disabled" @click="edit(item)"><EditOutlined /></a-button>
        <a-button v-if="item.state === 'failed'" type="link" size="small" class="aq-link" :disabled="disabled" @click="emit('change', item, 'retry')">重试</a-button>
        <a-button type="text" size="small" class="aq-icon-btn" aria-label="删除排队消息" :disabled="disabled" @click="emit('change', item, 'cancel')"><DeleteOutlined /></a-button>
        <p v-if="item.error" class="aq-inline-error">{{ item.error }}</p>
      </div>
      <a-pagination v-if="waiting.length > 3" v-model:current="page" :total="waiting.length" :page-size="3" simple size="small" class="aq-pager" />
    </div>
    <div v-if="error || uncertain" class="aq-card aq-alert">
      <p v-if="error" class="aq-inline-error" role="alert">{{ error }}</p>
      <a-space v-if="uncertain" :size="8">
        <a-button size="small" @click="emit('recover')">核对原消息</a-button>
        <a-button size="small" type="primary" @click="emit('retry')">重试原提交</a-button>
      </a-space>
    </div>
    <a-modal :open="!!progressItem" title="处理进度" :footer="null" @cancel="progressRequest++; progressItem = null">
      <a-spin v-if="progressBusy" /><ol v-else class="aq-progress-list"><li v-for="event in progressRows" :key="event.id">{{ event.label }}</li></ol>
      <p v-if="progressError" class="aq-inline-error" role="alert">{{ progressError }}</p>
      <a-space><a-button :disabled="progressBusy || cursors.length < 2" @click="previousProgress">上一页</a-button><a-button :disabled="progressBusy || progressNext === null" @click="progressItem && readProgress(progressItem, progressNext || 0, 'next')">下一页</a-button></a-space>
    </a-modal>
    <a-modal :open="!!editing" title="编辑排队消息" :confirm-loading="editBusy" :ok-button-props="{ disabled: !text.trim() || disabled }" @ok="save" @cancel="editing = null">
      <a-textarea v-model:value="text" :maxlength="editing?.channel === 'qa' ? 500 : 4000" :auto-size="{ minRows: 3, maxRows: 8 }" aria-label="排队消息内容" />
      <p v-if="editError" class="aq-inline-error" role="alert">{{ editError }}</p>
    </a-modal>
  </section>
</template>
<style scoped>
.assistant-queue { display: flex; flex-direction: column; gap: 8px; padding: 0 0 8px; min-width: 0; font-size: var(--font-caption, 12px); color: var(--text-2); }
.aq-card { padding: 8px 12px; border-radius: 10px; background: var(--surface-subtle, var(--g2)); border: 1px solid var(--divider-subtle, var(--g5)); }
.aq-alert { border-color: var(--warning-border); display: flex; flex-direction: column; gap: 8px; }
.aq-status-row { display: flex; align-items: center; gap: 8px; min-width: 0; }
.aq-spin { flex: none; color: var(--brand-chip-text, var(--brand)); font-size: 13px; }
.aq-status-label { flex: none; color: var(--text-1); font-weight: 500; }
.aq-status-msg { flex: 1; min-width: 0; color: var(--text-3); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.aq-link { flex: none; height: auto; padding: 0 4px; font-size: var(--font-caption, 12px); }
.aq-card-head { display: flex; align-items: center; gap: 8px; margin-bottom: 4px; font-weight: 500; color: var(--text-2); }
.aq-count { display: inline-flex; align-items: center; justify-content: center; min-width: 18px; height: 18px; padding: 0 6px; border-radius: 999px; background: var(--brand-chip-bg); color: var(--brand-chip-text); font-size: 11px; font-weight: 600; }
.queued-row { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; min-width: 0; padding: 4px 0; }
.queued-row > span { flex: 1; min-width: 0; color: var(--text-1); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.aq-icon-btn { width: 24px; height: 24px; padding: 0; color: var(--text-3); border-radius: 5px; }
.aq-icon-btn:hover { color: var(--text-1); background: var(--soft-chip-bg); }
.aq-inline-error { flex-basis: 100%; margin: 4px 0 0; color: var(--error); overflow-wrap: anywhere; }
.aq-pager { margin-top: 8px; }
.aq-progress-list { margin: 8px 0 16px; padding-left: 20px; line-height: 1.8; color: var(--text-1); }
</style>
