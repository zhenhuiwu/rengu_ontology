<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { DeleteOutlined, EditOutlined, LoadingOutlined } from '@ant-design/icons-vue';
import type { QueuedMessage } from '@/api/assistantQueue';
import { assistantProgress, changeQueuedMessage } from '@/api/assistantQueue';
import Disclosure from '@/components/Disclosure.vue';
const props = defineProps<{ items: QueuedMessage[]; error?: string; uncertain?: boolean; disabled?: boolean; more?: boolean }>();
const emit = defineEmits<{ change: [item: QueuedMessage, operation: 'edit' | 'cancel' | 'retry', message?: string]; updated: []; recover: []; retry: []; more: [] }>();
const waiting = computed(() => props.items.filter(item => item.editable || item.state === 'failed'));
const current = computed(() => props.items.find(item => ['running', 'waiting'].includes(item.state) && !item.editable));
const recent = computed(() => props.items.filter(item => item.state === 'completed').slice(-1)[0]);
const shown = computed(() => current.value || recent.value);
const page = ref(1);
const visibleWaiting = computed(() => waiting.value.slice((page.value - 1) * 3, page.value * 3));
const earlier = computed(() => props.items.filter(item => item.state === 'completed' && item.id !== shown.value?.id).reverse());
const historyPage = ref(1);
const visibleHistory = computed(() => earlier.value.slice((historyPage.value - 1) * 3, historyPage.value * 3));
const historyOpen = ref(false);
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
watch(() => earlier.value.length, length => { historyPage.value = Math.min(historyPage.value, Math.max(1, Math.ceil(length / 3))); });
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
  <section v-if="items.length || error || uncertain" class="assistant-queue" aria-label="处理过程与消息队列">
    <Disclosure v-if="shown" :key="shown.id" :default-open="!!current">
      <template #title><LoadingOutlined v-if="current?.state === 'running'" spin /> {{ current ? '正在处理' : '处理过程' }}</template>
      <template #extra><span class="queued-summary-msg" :title="shown.message">{{ shown.message }}</span></template>
      <p class="queued-message">{{ shown.message }}</p>
      <ol><li v-for="event in shown.progress?.slice(-4)" :key="event.id">{{ event.label }}</li></ol>
      <a-button type="link" size="small" @click="readProgress(shown)">完整过程</a-button>
      <p v-if="current?.error" role="status">{{ current.error }}</p>
    </Disclosure>
    <Disclosure v-if="waiting.length" default-open :title="`待处理 ${waiting.length}`">
      <div v-for="item in visibleWaiting" :key="item.id" class="queued-row">
        <span :title="item.message">{{ item.message }}</span>
        <a-button v-if="item.editable" type="text" size="small" aria-label="编辑排队消息" :disabled="disabled" @click="edit(item)"><EditOutlined /></a-button>
        <a-button v-if="item.state === 'failed'" type="link" size="small" :disabled="disabled" @click="emit('change', item, 'retry')">重试</a-button>
        <a-button type="text" size="small" aria-label="删除排队消息" :disabled="disabled" @click="emit('change', item, 'cancel')"><DeleteOutlined /></a-button>
        <p v-if="item.error">{{ item.error }}</p>
      </div>
      <a-pagination v-if="waiting.length > 3" v-model:current="page" :total="waiting.length" :page-size="3" simple size="small" />
    </Disclosure>
    <Disclosure v-if="earlier.length" v-model:open="historyOpen" title="此前的处理过程">
      <div v-for="item in visibleHistory" :key="item.id" class="queued-row"><span :title="item.message">{{ item.message }}</span><a-button type="link" size="small" @click="readProgress(item)">查看</a-button></div>
      <a-pagination v-if="earlier.length > 3" v-model:current="historyPage" :total="earlier.length" :page-size="3" simple size="small" />
    </Disclosure>
    <p v-if="error" role="alert">{{ error }}</p>
    <a-space v-if="uncertain"><a-button size="small" @click="emit('recover')">核对原消息</a-button><a-button size="small" @click="emit('retry')">重试原提交</a-button></a-space>
    <a-button v-if="more" type="link" size="small" @click="historyOpen = true; emit('more')">更早的处理记录</a-button>
    <a-modal :open="!!progressItem" title="处理过程" :footer="null" @cancel="progressRequest++; progressItem = null">
      <a-spin v-if="progressBusy" /><ol v-else><li v-for="event in progressRows" :key="event.id">{{ event.label }}</li></ol>
      <p v-if="progressError" role="alert">{{ progressError }}</p>
      <a-space><a-button :disabled="progressBusy || cursors.length < 2" @click="previousProgress">上一页</a-button><a-button :disabled="progressBusy || progressNext === null" @click="progressItem && readProgress(progressItem, progressNext || 0, 'next')">下一页</a-button></a-space>
    </a-modal>
    <a-modal :open="!!editing" title="编辑排队消息" :confirm-loading="editBusy" :ok-button-props="{ disabled: !text.trim() || disabled }" @ok="save" @cancel="editing = null">
      <a-textarea v-model:value="text" :maxlength="editing?.channel === 'qa' ? 500 : 4000" :auto-size="{ minRows: 3, maxRows: 8 }" aria-label="排队消息内容" />
      <p v-if="editError" role="alert">{{ editError }}</p>
    </a-modal>
  </section>
</template>
<style scoped>
.assistant-queue{font-size:var(--font-caption,12px);color:var(--text-3);padding:8px 0;min-width:0}
.queued-summary-msg,.queued-row>span{display:inline-block;max-width:180px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;vertical-align:bottom}
.queued-row>span{max-width:none;flex:1}
ol{margin:8px 0;padding-left:22px;line-height:1.8}.queued-row{display:flex;align-items:center;flex-wrap:wrap;gap:4px;min-width:0;padding:3px 0}.queued-row p{flex-basis:100%;margin:0;color:var(--error)}p{margin:5px 0;overflow-wrap:anywhere}
.queued-message{white-space:pre-wrap;color:var(--text-2);line-height:1.7}
</style>
