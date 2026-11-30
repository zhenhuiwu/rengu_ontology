<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import {
  CheckOutlined,
  CopyOutlined,
  DislikeFilled,
  DislikeOutlined,
  LikeFilled,
  LikeOutlined,
} from '@ant-design/icons-vue';
import * as qaApi from '@/api/qa';
import { errText } from '../useQaSession';

const props = defineProps<{
  turnId: string;
  question?: string;
  text: string;
  vote?: qaApi.QaVote;
  readonly?: boolean;
  busy?: boolean;
  latest?: boolean;
  table?: qaApi.QaChainTable;
  nextPage?: number | null;
  sourceLabel?: string;
}>();
const emit = defineEmits<{ followup: [question: string]; voted: [vote: qaApi.QaVote] }>();

const copied = ref(false);
let copyTimer: ReturnType<typeof setTimeout> | undefined;
onBeforeUnmount(() => { if (copyTimer) clearTimeout(copyTimer); });
const currentVote = ref<qaApi.QaVote>(props.vote ?? '');
const voting = ref(false);
const feedbackOpen = ref(false);
const feedbackKind = ref<'cert' | 'synonym'>('cert');
const feedbackReason = ref('');

watch(() => props.vote, (val) => { currentVote.value = val ?? ''; });

async function onCopy() {
  if (!props.text?.trim()) return;
  try {
    await navigator.clipboard.writeText(props.text.trim());
    copied.value = true;
    if (copyTimer) clearTimeout(copyTimer);
    copyTimer = setTimeout(() => { copied.value = false; }, 1600);
  } catch {
    message.info('浏览器不允许自动复制，请手动选中复制');
  }
}

async function submitVote(next: qaApi.QaVote, extra?: { reason?: string; fixKind?: 'synonym' | 'cert' }) {
  if (props.readonly || voting.value || !props.turnId) return;
  voting.value = true;
  try {
    const res = await qaApi.voteTurn(props.turnId, next, extra);
    currentVote.value = res.vote;
    emit('voted', res.vote);
    feedbackOpen.value = false;
    if (next === 'up') message.success('已标记回答正确');
    else if (next === 'down') message.info('已记录反馈至问数调优');
  } catch (e) {
    message.error(`提交反馈失败：${errText(e)}`);
  } finally {
    voting.value = false;
  }
}

function onLike() {
  void submitVote(currentVote.value === 'up' ? '' : 'up');
}

function onFeedbackOpenChange(nextOpen: boolean) {
  if (!nextOpen) {
    feedbackOpen.value = false;
    return;
  }
  if (props.readonly || voting.value) return;
  if (currentVote.value === 'down') {
    feedbackOpen.value = false;
    void submitVote('');
    return;
  }
  feedbackReason.value = '';
  feedbackKind.value = 'cert';
  feedbackOpen.value = true;
}

function onConfirmDown() {
  void submitVote('down', {
    reason: feedbackReason.value.trim() || undefined,
    fixKind: feedbackKind.value,
  });
}

const followups = computed<string[]>(() => {
  if (!props.latest || props.readonly) return [];
  const prevQ = (props.question ?? '').trim();
  const alreadySorted = /排序|从高到低|从低到高|倒序|正序|top\s*\d+|前\s*\d+/i.test(prevQ);
  const alreadyDetail = /明细|详细列表|逐条/.test(prevQ);
  const items: string[] = [];
  const add = (q: string) => {
    if (q && q !== prevQ && !items.includes(q) && items.length < 3) items.push(q);
  };
  if (props.nextPage) {
    add(`继续查看第 ${props.nextPage} 页数据`);
  }
  const tbl = props.table;
  if (tbl && tbl.items.length >= 2) {
    const numCol = tbl.columns.find((c) => c.align === 'right' || /^(number|integer|decimal|numeric|float|double)$/i.test(c.dataType ?? ''));
    const dimCol = tbl.columns.find((c) => c !== numCol && !c.key.startsWith('_'));
    if (numCol && !alreadySorted) add(`按${numCol.title}从高到低排序`);
    if (dimCol && numCol && !alreadyDetail) add(`查看${numCol.title}最高的${dimCol.title}明细`);
    if (dimCol && numCol && alreadySorted) add(`查看${numCol.title}最低的${dimCol.title}分布`);
  } else if (props.sourceLabel && !alreadyDetail) {
    const objMatch = props.sourceLabel.match(/对象「([^」]{1,24})」/);
    if (objMatch) add(`查看${objMatch[1]}的明细列表`);
  }
  return items;
});
</script>

<template>
  <div class="qa-turn-footer" :class="{ latest }">
    <div class="qa-turn-tools" role="toolbar" aria-label="回答操作">
      <a-tooltip :title="copied ? '已复制' : '复制'">
        <a-button type="text" size="small" class="qa-tool-btn" aria-label="复制回答" @click="onCopy">
          <CheckOutlined v-if="copied" />
          <CopyOutlined v-else />
        </a-button>
      </a-tooltip>
      <a-tooltip :title="currentVote === 'up' ? '取消赞' : '回答正确'">
        <a-button
          type="text"
          size="small"
          class="qa-tool-btn"
          :class="{ active: currentVote === 'up' }"
          aria-label="回答正确"
          :disabled="readonly || voting"
          @click="onLike"
        >
          <LikeFilled v-if="currentVote === 'up'" />
          <LikeOutlined v-else />
        </a-button>
      </a-tooltip>
      <a-popover :open="feedbackOpen" trigger="click" placement="bottomLeft" overlay-class-name="qa-fb-popover" @open-change="onFeedbackOpenChange">
        <template #content>
          <div class="qa-fb-form" @keydown.esc="feedbackOpen = false">
            <a-segmented
              v-model:value="feedbackKind"
              size="small"
              :options="[{ label: '口径/答案偏差', value: 'cert' }, { label: '业务词/同义词', value: 'synonym' }]"
            />
            <a-input
              v-model:value="feedbackReason"
              size="small"
              :maxlength="300"
              :placeholder="feedbackKind === 'synonym' ? '填写业务词（可用“黑话 -> 标准名”指定映射）' : '可选：补充期望口径或正确写法'"
              @press-enter="onConfirmDown"
            />
            <div class="qa-fb-actions">
              <a-button size="small" @click="feedbackOpen = false">取消</a-button>
              <a-button size="small" type="primary" :loading="voting" @click="onConfirmDown">提交反馈</a-button>
            </div>
          </div>
        </template>
        <a-tooltip :title="currentVote === 'down' ? '取消踩' : '回答有误'">
          <a-button
            type="text"
            size="small"
            class="qa-tool-btn"
            :class="{ active: currentVote === 'down' }"
            aria-label="回答有误"
            :disabled="readonly || voting"
          >
            <DislikeFilled v-if="currentVote === 'down'" />
            <DislikeOutlined v-else />
          </a-button>
        </a-tooltip>
      </a-popover>
    </div>

    <div v-if="followups.length" class="qa-followups" aria-label="继续追问">
      <button
        v-for="q in followups"
        :key="q"
        type="button"
        class="qa-followup-chip"
        :disabled="busy || readonly"
        @click="emit('followup', q)"
      >{{ q }}</button>
    </div>
  </div>
</template>

<style scoped>
.qa-turn-footer { display: flex; flex-direction: column; gap: 8px; margin: 0 0 16px 40px; }
.qa-turn-tools { display: inline-flex; align-items: center; gap: 4px; opacity: 0.62; transition: opacity 0.15s ease; }
.qa-turn-footer.latest .qa-turn-tools,
.qa-turn-footer:hover .qa-turn-tools,
.qa-turn-footer:focus-within .qa-turn-tools { opacity: 1; }
.qa-tool-btn { width: 26px; height: 26px; padding: 0; border-radius: 6px; color: var(--text-3); }
.qa-tool-btn:hover:not(:disabled) { color: var(--text-1); background: var(--soft-chip-bg); }
.qa-tool-btn.active { color: var(--brand-chip-text, var(--brand)); }
.qa-followups { display: flex; flex-wrap: wrap; gap: 8px; }
.qa-followup-chip { padding: 4px 12px; border-radius: 999px; border: 1px solid var(--divider-subtle, var(--g5)); background: var(--surface-subtle, var(--g2)); color: var(--text-2); font: inherit; font-size: var(--font-caption, 12px); line-height: 18px; cursor: pointer; transition: border-color 0.15s ease, color 0.15s ease, background-color 0.15s ease; }
.qa-followup-chip:hover:not(:disabled) { border-color: var(--brand); background: var(--brand-bg); color: var(--brand-chip-text, var(--brand)); }
.qa-followup-chip:disabled { background: var(--surface-subtle, var(--g2)); border-color: var(--divider-subtle, var(--g5)); color: var(--text-3); cursor: not-allowed; }
.qa-fb-form { display: flex; flex-direction: column; gap: 8px; width: 260px; }
.qa-fb-actions { display: flex; justify-content: flex-end; gap: 8px; }
</style>
