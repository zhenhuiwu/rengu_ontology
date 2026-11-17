<script setup lang="ts">
/** 输入框。下方“范围”“口径”是整个会话共用的（v-model 由工作台持有），中途修改会在对话里插入系统提示 */
import { ref, computed } from 'vue';
import { useQaSession } from '../useQaSession';
import { SendOutlined } from '@ant-design/icons-vue';
import { useScopeCaliber } from '../qaScope';
import { useReadonly } from '@/composables/useReadonly';
import { usePreview } from '@/composables/usePreview';
/** 历史版本只读：全部置灰。历史版本里“不含税”口径尚未发布（v2026.10.3 才改），口径框显示“按该版本默认”，不显示当前版本的口径 */
const { readonly, reason } = useReadonly();
/** 预览期间也只读，但口径框照常显示当前口径（不是历史版本） */
const { active: previewing } = usePreview();
const HIST_CALIBER = [{ value: '__ver', label: '口径：按该版本默认' }];
const scope = defineModel<string>('scope', { required: true });
const caliber = defineModel<string>('caliber', { required: true });
const props = defineProps<{ control?: { draft: string; busy: boolean; disabled: boolean; blocked?: boolean; hint?: string; placeholder?: string } }>();
const emit = defineEmits<{ 'update:draft': [value: string]; submit: [] }>();
const { draft, send, real, sending, loading, creating, updatingScope, needsSync, activeId, detail, questionLength: legacyLength, questionLimit } = useQaSession();
const text = computed({ get: () => props.control?.draft ?? draft.value,
  set: (value: string) => { if (props.control) emit('update:draft', value); else draft.value = value; } });
const questionLength = computed(() => props.control ? Array.from(text.value.trim()).length : legacyLength.value);
/* 范围 = 组织层级维度取值，口径 = 指标 variants（没有就隐藏口径框），见 ../qaScope.ts；会话里存的值不在选项里时补上，免得显示成空 */
const sc = useScopeCaliber();
const withCur = (opts: { value: string; label: string }[], v: string, pre: string) =>
  (!v || opts.some((o) => o.value === v) ? opts : [...opts, { value: v, label: `${pre}：${v}` }]);
const scopeOpts = computed(() => withCur(sc.scopeOpts.value, scope.value, '范围'));
const caliberOpts = computed(() => withCur(sc.caliberOpts.value, caliber.value, '口径'));
const input = ref<{ focus: () => void }>();
defineExpose({ focus: () => input.value?.focus() });
const tooLong = computed(() => questionLength.value > questionLimit);
const inputDisabled = computed(() => readonly.value || (props.control ? props.control.disabled : (real && (loading.value || creating.value || !activeId.value || detail.value?.id !== activeId.value))));
const contextBusy = computed(() => inputDisabled.value || (props.control ? props.control.busy || props.control.blocked : (real && (sending.value || updatingScope.value || needsSync.value))));
const canSend = computed(() => !contextBusy.value && !!text.value.trim() && !tooLong.value);
const sendTip = computed(() => reason.value || (tooLong.value ? `问题最多支持 ${questionLimit} 个字符，请精简后发送` : props.control ? props.control.hint || (props.control.busy ? '正在处理原消息' : !text.value.trim() ? '先输入问题或目标' : '') : real && needsSync.value ? '请先同步会话' : real && sending.value ? '正在查询上一问' : real && updatingScope.value ? '正在保存范围口径' : real && (loading.value || creating.value) ? '正在准备会话' : real && !activeId.value ? '请先新建或选择会话' : real && !detail.value ? '请先重新加载会话' : text.value.trim() ? '' : '先输入问题'));
function onSend() { if (canSend.value) { if (props.control) emit('submit'); else send(); } }
/** Enter 发送，Shift + Enter 换行；输入法组字中不发送 */
function onKey(e: KeyboardEvent) {
  if (e.key !== 'Enter' || e.shiftKey || e.isComposing || e.keyCode === 229) return;
  e.preventDefault(); onSend();
}
</script>

<template>
  <div class="qa-composer">
    <div class="qa-cp-input">
      <a-textarea ref="input" v-model:value="text" @keydown="onKey" :disabled="inputDisabled" :title="reason || undefined" :aria-label="control ? '你想了解什么，或需要我帮你处理什么？' : '输入问题'" :bordered="false" :auto-size="{ minRows: 1, maxRows: 6 }" :placeholder="control?.placeholder || (control ? '发消息，或描述需要处理的事项…' : '输入问题，或描述要执行的动作和目标；Enter 发送')" />
      <div class="qa-cp-bar">
        <a-space v-if="!control" :size="8">
            <a-select v-if="scopeOpts.length" v-model:value="scope" :title="reason || '本会话共用，修改后从下一问开始生效'" :disabled="contextBusy" size="small" class="qa-cp-sel" :options="scopeOpts" />
            <a-select v-if="readonly && !previewing" value="__ver" :title="reason" disabled size="small" class="qa-cp-sel qa-cp-sel-wide" :options="HIST_CALIBER" />
            <a-select v-else-if="sc.showCaliber.value" v-model:value="caliber" :title="reason || '本会话共用，修改后从下一问开始生效'" :disabled="contextBusy" size="small" class="qa-cp-sel" :options="caliberOpts" />
        </a-space>
        <slot name="controls" />
        <a-space :size="8" class="qa-cp-actions"><span v-if="questionLength >= 400" class="t-12" :class="tooLong ? 'c-error' : 'c-3'" :role="tooLong ? 'alert' : undefined">{{ questionLength }}/{{ questionLimit }}<template v-if="tooLong">，请精简后发送</template></span><a-tooltip :title="sendTip || undefined"><a-button type="primary" class="qa-cp-send" aria-label="发送消息" :disabled="!canSend" @click="onSend"><template #icon><SendOutlined /></template><template v-if="!control">发送</template></a-button></a-tooltip></a-space>
      </div>
    </div>
  </div>
</template>

<style scoped>
.qa-composer { flex: none; padding: 12px 20px; background: var(--surface-panel, var(--g1)); border-top: var(--border); }
.qa-cp-input { border: 1px solid var(--line-strong, var(--g6)); border-radius: 8px; padding: 10px 12px; }
.qa-cp-input:focus-within { border-color: var(--brand); outline: 1px solid var(--brand); }
.qa-cp-input :deep(textarea) { padding: 0; font-size: var(--font-body, 13px); font-weight: 400; line-height: 22px; }
.qa-cp-bar { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
.qa-cp-actions { margin-left: auto; }
.qa-cp-sel { width: 150px; }
.qa-cp-sel-wide { width: 180px; }
@media (max-width: 1200px) { .qa-composer { padding: 12px 16px; } }
</style>
