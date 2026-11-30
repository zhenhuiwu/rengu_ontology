<script setup lang="ts">
/** 输入框。下方“范围”“口径”是整个会话共用的（v-model 由工作台持有），中途修改会在对话里插入系统提示 */
import { ref, shallowRef, computed, nextTick, watch, onBeforeUnmount } from 'vue';
import { CloseOutlined, EditOutlined, SendOutlined } from '@ant-design/icons-vue';
import { useQaSession } from '../useQaSession';
import { useScopeCaliber } from '../qaScope';
import { useReadonly } from '@/composables/useReadonly';
import { usePreview } from '@/composables/usePreview';
import { currentApiContext } from '@/api/http';
import { fetchFullOntologyGraph, isOverviewReal, mockFullOntologyGraph } from '@/api/overview';
import { useAppStore } from '@/stores/app';

export interface ComposerCorrectionChip {
  stepId: string;
  stepTitle: string;
  originalSummary: string;
  turnId?: string;
  originalInputs?: string;
}

interface MentionItem {
  id: string;
  kind: 'object' | 'metric' | 'function' | 'action';
  kindLabel: string;
  name: string;
  searchKey: string;
}

const mentionCatalogCache = new Map<string, MentionItem[]>();

/** 历史版本只读：全部置灰。历史版本里“不含税”口径尚未发布（v2026.10.3 才改），口径框显示“按该版本默认”，不显示当前版本的口径 */
const { readonly, reason } = useReadonly();
/** 预览期间也只读，但口径框照常显示当前口径（不是历史版本） */
const { active: previewing } = usePreview();
const app = useAppStore();
const HIST_CALIBER = [{ value: '__ver', label: '口径：按该版本默认' }];
const scope = defineModel<string>('scope', { required: true });
const caliber = defineModel<string>('caliber', { required: true });
const props = defineProps<{
  control?: {
    draft: string;
    busy: boolean;
    disabled: boolean;
    blocked?: boolean;
    hint?: string;
    placeholder?: string;
    stoppable?: boolean;
  };
  pendingCorrection?: ComposerCorrectionChip | null;
  stoppable?: boolean;
}>();
const emit = defineEmits<{
  'update:draft': [value: string];
  submit: [];
  cancel: [];
  stop: [];
  'clear-correction': [];
}>();
const { draft, send, real, sending, loading, creating, updatingScope, needsSync, activeId, detail, questionLength: legacyLength, questionLimit } = useQaSession();
const text = computed({
  get: () => props.control?.draft ?? draft.value,
  set: (value: string) => { if (props.control) emit('update:draft', value); else draft.value = value; },
});
const questionLength = computed(() => props.control ? Array.from(text.value.trim()).length : legacyLength.value);
/* 范围 = 组织层级维度取值，口径 = 指标 variants（没有就隐藏口径框），见 ../qaScope.ts；会话里存的值不在选项里时补上，免得显示成空 */
const sc = useScopeCaliber();
const withCur = (opts: { value: string; label: string }[], v: string, pre: string) =>
  (!v || opts.some((o) => o.value === v) ? opts : [...opts, { value: v, label: `${pre}：${v}` }]);
const scopeOpts = computed(() => withCur(sc.scopeOpts.value, scope.value, '范围'));
const caliberOpts = computed(() => withCur(sc.caliberOpts.value, caliber.value, '口径'));
const input = ref<{ focus: () => void; $el?: HTMLElement }>();
const composerBox = ref<HTMLElement>();

function getTextareaEl(): HTMLTextAreaElement | null {
  const el = input.value?.$el ?? composerBox.value;
  if (!el) return null;
  if (el instanceof HTMLTextAreaElement) return el;
  return el.querySelector('textarea');
}

function focusInput() {
  input.value?.focus();
}

defineExpose({ focus: focusInput });

const tooLong = computed(() => questionLength.value > questionLimit);
const inputDisabled = computed(() => readonly.value || (props.control ? props.control.disabled : (real && (loading.value || creating.value || !activeId.value || detail.value?.id !== activeId.value))));
const contextBusy = computed(() => inputDisabled.value || (props.control ? props.control.busy || props.control.blocked : (real && (sending.value || updatingScope.value || needsSync.value))));
const canSend = computed(() => !contextBusy.value && !!text.value.trim() && !tooLong.value);
const isStoppable = computed(() => !readonly.value && Boolean(props.stoppable ?? props.control?.stoppable));
const sendTip = computed(() => reason.value || (tooLong.value ? `问题最多支持 ${questionLimit} 个字符，请精简后发送` : props.control ? props.control.hint || (props.control.busy ? '正在处理原消息' : !text.value.trim() ? '先输入问题或目标' : '') : real && needsSync.value ? '请先同步会话' : real && sending.value ? '正在查询上一问' : real && updatingScope.value ? '正在保存范围口径' : real && (loading.value || creating.value) ? '正在准备会话' : real && !activeId.value ? '请先新建或选择会话' : real && !detail.value ? '请先重新加载会话' : text.value.trim() ? '' : '先输入问题'));

/* ── @ 语义快捷提及（IME 安全） ── */
const composing = shallowRef(false);
const mentionOpen = shallowRef(false);
const mentionQuery = shallowRef('');
const mentionRange = shallowRef<{ start: number; end: number } | null>(null);
const mentionIndex = shallowRef(0);
const catalogItems = ref<MentionItem[]>([]);
const catalogLoading = shallowRef(false);
let catalogSeq = 0;
let alive = true;

onBeforeUnmount(() => {
  alive = false;
  catalogSeq++;
});

const catalogKey = computed(() => {
  const ctx = currentApiContext();
  return `${ctx.ontologyId ?? ''}|${ctx.ver ?? ''}|${ctx.previewAs ?? ''}|${app.workspaceEpoch}`;
});

async function ensureCatalogLoaded() {
  const key = catalogKey.value;
  const cached = mentionCatalogCache.get(key);
  if (cached) {
    catalogItems.value = cached;
    return;
  }
  if (catalogLoading.value) return;
  const my = ++catalogSeq;
  catalogLoading.value = true;
  try {
    const graph = isOverviewReal() && app.ontologyId ? await fetchFullOntologyGraph() : mockFullOntologyGraph();
    if (!alive || my !== catalogSeq) return;
    const list: MentionItem[] = [];
    const seen = new Set<string>();
    const add = (kind: MentionItem['kind'], kindLabel: string, id: string, name: string, extra = '') => {
      const clean = name.trim();
      if (!clean) return;
      const k = `${kind}:${clean}`;
      if (seen.has(k)) return;
      seen.add(k);
      list.push({ id, kind, kindLabel, name: clean, searchKey: `${clean} ${id} ${extra}`.toLowerCase() });
    };
    for (const obj of graph.objects ?? []) {
      add('object', '对象', obj.id, obj.name, obj.api || '');
    }
    for (const cap of graph.capabilityNodes ?? []) {
      if (cap.kind === 'metric') add('metric', '指标', cap.rawId || cap.id, cap.name, cap.subtitle || '');
      else if (cap.kind === 'function') add('function', '函数', cap.rawId || cap.id, cap.name, cap.subtitle || '');
      else if (cap.kind === 'action') add('action', '动作', cap.rawId || cap.id, cap.name, cap.subtitle || '');
    }
    mentionCatalogCache.set(key, list);
    catalogItems.value = list;
  } catch {
    /* Catalog unavailable — silently keep mention menu closed */
  } finally {
    if (alive && my === catalogSeq) catalogLoading.value = false;
  }
}

watch(catalogKey, () => {
  mentionOpen.value = false;
  const cached = mentionCatalogCache.get(catalogKey.value);
  catalogItems.value = cached ?? [];
});

const filteredMentions = computed(() => {
  const q = mentionQuery.value.trim().toLowerCase();
  const list = catalogItems.value;
  if (!q) return list.slice(0, 12);
  return list.filter(item => item.searchKey.includes(q)).slice(0, 12);
});

watch(filteredMentions, (items) => {
  if (mentionIndex.value >= items.length) mentionIndex.value = 0;
});

function closeMention() {
  mentionOpen.value = false;
  mentionRange.value = null;
  mentionQuery.value = '';
  mentionIndex.value = 0;
}

function updateMentionState() {
  if (composing.value || inputDisabled.value) return;
  const ta = getTextareaEl();
  if (!ta) return;
  const liveValue = typeof ta.value === 'string' ? ta.value : text.value;
  const caret = ta.selectionStart ?? liveValue.length;
  const before = liveValue.slice(0, caret);
  const match = /(?:^|[\s，。、；：！？(（])@([^\s@]{0,24})$/.exec(before);
  if (!match) {
    if (mentionOpen.value) closeMention();
    return;
  }
  const atOffset = before.lastIndexOf('@');
  mentionRange.value = { start: atOffset, end: caret };
  mentionQuery.value = match[1] ?? '';
  mentionIndex.value = 0;
  mentionOpen.value = true;
  void ensureCatalogLoaded();
}

function selectMention(item: MentionItem) {
  const range = mentionRange.value;
  if (!range) return;
  const ta = getTextareaEl();
  const current = ta && typeof ta.value === 'string' ? ta.value : text.value;
  const insertion = `${item.name} `;
  const nextText = current.slice(0, range.start) + insertion + current.slice(range.end);
  const nextCaret = range.start + insertion.length;
  text.value = nextText;
  closeMention();
  void nextTick(() => {
    const el = getTextareaEl();
    if (el) {
      el.focus();
      el.setSelectionRange(nextCaret, nextCaret);
    }
  });
}

function onCompositionStart() {
  composing.value = true;
}

function onCompositionEnd() {
  composing.value = false;
  void nextTick(updateMentionState);
}

function onTextareaInput() {
  if (!composing.value) {
    updateMentionState();
    void nextTick(updateMentionState);
  }
}

function onTextareaBlur() {
  // Delay slightly so mousedown/click on popover item completes cleanly.
  setTimeout(() => {
    if (alive) closeMention();
  }, 120);
}

watch(
  () => props.pendingCorrection,
  (nextVal) => {
    if (nextVal) {
      void nextTick(focusInput);
    }
  },
);

function onSend() {
  if (mentionOpen.value) closeMention();
  if (canSend.value) {
    if (props.control) emit('submit');
    else send();
  }
}

/** Enter 发送，Shift + Enter 换行，Esc 关闭提及/取消纠偏或调整态；输入法组字中不拦截 */
function onKey(e: KeyboardEvent) {
  if (composing.value || e.isComposing || e.keyCode === 229) return;
  if (mentionOpen.value && filteredMentions.value.length > 0) {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      mentionIndex.value = (mentionIndex.value + 1) % filteredMentions.value.length;
      return;
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault();
      mentionIndex.value = (mentionIndex.value - 1 + filteredMentions.value.length) % filteredMentions.value.length;
      return;
    }
    if (e.key === 'Enter' || e.key === 'Tab') {
      e.preventDefault();
      const chosen = filteredMentions.value[mentionIndex.value] ?? filteredMentions.value[0];
      if (chosen) selectMention(chosen);
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      closeMention();
      return;
    }
  }
  if (e.key === 'Escape') {
    if (mentionOpen.value) { closeMention(); return; }
    if (isStoppable.value) { e.preventDefault(); emit('stop'); return; }
    if (props.pendingCorrection) { emit('clear-correction'); return; }
    emit('cancel');
    return;
  }
  if (e.key !== 'Enter' || e.shiftKey) return;
  e.preventDefault();
  onSend();
}
</script>

<template>
  <div ref="composerBox" class="qa-composer">
    <div class="qa-cp-input">
      <!-- @ Quick-Mention Popover -->
      <div
        v-if="mentionOpen && (filteredMentions.length > 0 || catalogLoading)"
        class="qa-mention-popover"
        role="listbox"
        aria-label="提及本体对象或能力"
      >
        <div v-if="catalogLoading && !filteredMentions.length" class="qa-mention-empty">正在读取本体目录…</div>
        <button
          v-for="(item, idx) in filteredMentions"
          :key="`${item.kind}:${item.id}`"
          type="button"
          role="option"
          class="qa-mention-item"
          :class="{ active: idx === mentionIndex }"
          :aria-selected="idx === mentionIndex"
          @mousedown.prevent="selectMention(item)"
          @mouseenter="mentionIndex = idx"
        >
          <span class="qa-mention-kind" :class="`kind-${item.kind}`">{{ item.kindLabel }}</span>
          <span class="qa-mention-name">{{ item.name }}</span>
        </button>
      </div>

      <!-- Steerable Correction Chip -->
      <div v-if="pendingCorrection" class="qa-correction-chip" role="status">
        <EditOutlined class="qa-correction-icon" aria-hidden="true" />
        <span class="qa-correction-label" :title="pendingCorrection.originalSummary">
          正在纠正步骤：<strong>{{ pendingCorrection.stepTitle }}</strong>
        </span>
        <button
          type="button"
          class="qa-correction-close"
          aria-label="取消纠偏"
          title="取消纠偏"
          @click="emit('clear-correction')"
        >
          <CloseOutlined />
        </button>
      </div>

      <a-textarea
        ref="input"
        v-model:value="text"
        :disabled="inputDisabled"
        :title="reason || undefined"
        :aria-label="control ? '你想了解什么，或需要我帮你处理什么？' : '输入问题'"
        :bordered="false"
        :auto-size="{ minRows: 1, maxRows: 6 }"
        :placeholder="pendingCorrection ? `说明如何纠正「${pendingCorrection.stepTitle}」…` : (control?.placeholder || (control ? '发消息，或键入 @ 提及对象与指标…' : '输入问题，或描述要执行的动作和目标；Enter 发送'))"
        @keydown="onKey"
        @input="onTextareaInput"
        @click="onTextareaInput"
        @blur="onTextareaBlur"
        @compositionstart="onCompositionStart"
        @compositionend="onCompositionEnd"
      />
      <div class="qa-cp-bar">
        <a-space v-if="!control" :size="8">
          <a-select v-if="scopeOpts.length" v-model:value="scope" :title="reason || '本会话共用，修改后从下一问开始生效'" :disabled="contextBusy" size="small" class="qa-cp-sel" :options="scopeOpts" />
          <a-select v-if="readonly && !previewing" value="__ver" :title="reason" disabled size="small" class="qa-cp-sel qa-cp-sel-wide" :options="HIST_CALIBER" />
          <a-select v-else-if="sc.showCaliber.value" v-model:value="caliber" :title="reason || '本会话共用，修改后从下一问开始生效'" :disabled="contextBusy" size="small" class="qa-cp-sel" :options="caliberOpts" />
        </a-space>
        <slot name="controls" />
        <a-space :size="8" class="qa-cp-actions">
          <span v-if="questionLength >= 400" class="t-12" :class="tooLong ? 'c-error' : 'c-3'" :role="tooLong ? 'alert' : undefined">{{ questionLength }}/{{ questionLimit }}<template v-if="tooLong">，请精简后发送</template></span>
          <a-tooltip v-if="isStoppable && !text.trim()" title="停止当前处理">
            <a-button class="qa-cp-stop" aria-label="停止当前处理" @click="emit('stop')">
              <span class="qa-stop-square" aria-hidden="true" />
              <template v-if="!control">停止</template>
            </a-button>
          </a-tooltip>
          <template v-else>
            <a-tooltip v-if="isStoppable" title="停止当前处理">
              <a-button class="qa-cp-stop-inline" aria-label="停止当前处理" @click="emit('stop')">
                <span class="qa-stop-square" aria-hidden="true" />
              </a-button>
            </a-tooltip>
            <a-tooltip :title="sendTip || undefined">
              <a-button type="primary" class="qa-cp-send" aria-label="发送消息" :disabled="!canSend" @click="onSend">
                <template #icon><SendOutlined /></template>
                <template v-if="!control">发送</template>
              </a-button>
            </a-tooltip>
          </template>
        </a-space>
      </div>
    </div>
  </div>
</template>

<style scoped>
.qa-composer { flex: none; padding: 12px 20px; background: var(--surface-panel, var(--g1)); border-top: var(--border); }
.qa-cp-input { position: relative; border: 1px solid var(--line-strong, var(--g6)); border-radius: 8px; padding: 12px; }
.qa-cp-input:focus-within { border-color: var(--brand); outline: 1px solid var(--brand); }
.qa-cp-input :deep(textarea) { padding: 0; color: var(--text-1); font-size: var(--font-body, 14px); font-weight: 400; line-height: 24px; }
.qa-cp-input :deep(textarea::placeholder) { color: var(--text-3); opacity: 0.85; }
.qa-cp-bar { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
.qa-cp-actions { margin-left: auto; }
.qa-cp-sel { width: 150px; }
.qa-cp-sel-wide { width: 180px; }

/* Steerable correction chip */
.qa-correction-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  margin-bottom: 8px;
  padding: 4px 8px 4px 10px;
  border-radius: 8px;
  background: var(--brand-chip-bg);
  border: 1px solid var(--brand-border-soft);
  color: var(--brand-chip-text, var(--brand));
  font-size: var(--font-caption, 12px);
  line-height: 18px;
}

.qa-correction-icon { flex: none; font-size: 12px; }

.qa-correction-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.qa-correction-label strong {
  color: var(--text-1);
  font-weight: 600;
}

.qa-correction-close {
  display: inline-grid;
  place-items: center;
  width: 18px;
  height: 18px;
  flex: none;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--text-3);
  font-size: 12px;
  cursor: pointer;
}

.qa-correction-close:hover {
  background: var(--soft-chip-bg);
  color: var(--text-1);
}

/* @ mention popover */
.qa-mention-popover {
  position: absolute;
  left: 0;
  bottom: calc(100% + 6px);
  z-index: var(--z-l2, 1050);
  width: min(340px, 100%);
  max-height: 248px;
  overflow-y: auto;
  padding: 6px;
  border-radius: 10px;
  border: 1px solid var(--line-subtle, var(--g5));
  background: var(--surface-panel, var(--g1));
  box-shadow: var(--overlay-shadow);
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.qa-mention-empty {
  padding: 8px 10px;
  color: var(--text-3);
  font-size: var(--font-caption, 12px);
}

.qa-mention-item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 6px 8px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text-1);
  font: inherit;
  font-size: var(--font-secondary, 13px);
  text-align: left;
  cursor: pointer;
}

.qa-mention-item.active,
.qa-mention-item:hover {
  background: var(--brand-chip-bg);
}

.qa-mention-kind {
  flex: none;
  padding: 0 6px;
  border-radius: 5px;
  background: var(--soft-chip-bg);
  color: var(--text-2);
  font-size: var(--font-caption, 12px);
  line-height: 18px;
}

.qa-mention-kind.kind-object { background: var(--brand-chip-bg); color: var(--brand-chip-text, var(--brand)); }
.qa-mention-kind.kind-metric { background: var(--success-bg); color: var(--success); }
.qa-mention-kind.kind-action { background: var(--warning-chip-bg); color: var(--warning); }

.qa-mention-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* Stop action */
.qa-cp-stop,
.qa-cp-stop-inline {
  display: inline-grid;
  place-items: center;
  width: 34px;
  height: 34px;
  padding: 0;
  border-radius: 10px;
  border-color: var(--error-border);
  background: var(--error-chip-bg);
  color: var(--error);
}

.qa-cp-stop:hover,
.qa-cp-stop-inline:hover {
  border-color: var(--error);
  color: var(--error);
}

.qa-stop-square {
  display: inline-block;
  width: 10px;
  height: 10px;
  border-radius: 2px;
  background: currentColor;
}

@media (max-width: 1200px) { .qa-composer { padding: 12px 16px; } }
</style>
