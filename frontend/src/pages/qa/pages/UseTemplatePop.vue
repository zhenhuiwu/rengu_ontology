<script setup lang="ts">
/** “用此模板新建”：列表行弹出单层弹窗，模板抽屉内原地内联展开（零嵌套弹窗）。 */
import { computed, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import OverlayShell from '@/components/layout/OverlayShell.vue';
import { qaReal } from '@/api/qa';
import * as pagesApi from '@/api/qaPages';
import { currentApiContext } from '@/api/http';
import { confirmDiscard, useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { PAGE_SCOPES, type QaTemplate, type TplCreate } from '@/mock/qa-pages';

const props = withDefaults(
  defineProps<{
    tpl: QaTemplate;
    disabled?: boolean;
    reason?: string;
    size?: 'small' | 'middle';
    primary?: boolean;
    inline?: boolean;
  }>(),
  { inline: false },
);
const emit = defineEmits<{ create: [TplCreate]; created: [string]; close: [] }>();
const real = qaReal();
const open = ref(props.inline);
const name = ref('');
const scope = ref('华东大区');
const caliber = ref('不含税');
const refresh = ref('每天 08:00');
const saving = ref(false);
const initial = ref('');
const initialScope = ref('华东大区');
const initialCaliber = ref('不含税');
const initialRefresh = ref('每天 08:00');
useUnsavedGuard(
  () =>
    (props.inline || open.value) &&
    (name.value !== initial.value ||
      (!real && (scope.value !== initialScope.value || caliber.value !== initialCaliber.value || refresh.value !== initialRefresh.value))),
);
const blocked = computed(() => props.disabled || saving.value || (real && !pagesApi.templateAccess(props.tpl).canCreate));
const blockedReason = computed(() => props.reason || (real ? pagesApi.templateAccess(props.tpl).unavailableReason : ''));

function seedDefaults() {
  name.value = real ? props.tpl.name : `${props.tpl.name}（华东）`;
  initial.value = name.value;
  initialScope.value = scope.value;
  initialCaliber.value = caliber.value;
  initialRefresh.value = refresh.value;
}
watch(
  [open, () => props.tpl.id],
  ([o]) => {
    if ((props.inline || o) && !name.value) seedDefaults();
  },
  { immediate: true },
);
async function cancel() {
  if (saving.value) return;
  if (
    (name.value !== initial.value ||
      (!real && (scope.value !== initialScope.value || caliber.value !== initialCaliber.value || refresh.value !== initialRefresh.value))) &&
    !(await confirmDiscard())
  ) {
    return;
  }
  open.value = false;
  name.value = '';
  emit('close');
}
async function ok() {
  if (blocked.value || !name.value.trim()) return;
  if (!real) {
    emit('create', { tpl: props.tpl, name: name.value.trim(), scope: scope.value, caliber: caliber.value, refresh: refresh.value });
    open.value = false;
    return;
  }
  const context = JSON.stringify(currentApiContext());
  saving.value = true;
  try {
    const page = await pagesApi.createPage({ name: name.value.trim(), template: { id: props.tpl.id } });
    if (context !== JSON.stringify(currentApiContext())) return;
    open.value = false;
    name.value = '';
    emit('created', page.id);
    message.success(pagesApi.access(page).pageType === 'workshop' ? '操作页已创建' : '已按原卡片条件新建页面');
  } catch (error) {
    if (context === JSON.stringify(currentApiContext())) {
      message.error(error instanceof Error ? error.message : '新建失败，输入已保留');
    }
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <a-tooltip v-if="!inline" :title="blockedReason">
    <a-button :size="size ?? 'small'" :type="primary ? 'primary' : 'link'" :disabled="blocked" @click="open = true">用此模板新建</a-button>
  </a-tooltip>
  <div v-if="inline || open" :class="{ 'utp-inline': inline }">
    <OverlayShell
      :inline="inline"
      kind="modal"
      :open="inline || open"
      :title="`用此模板新建 · ${tpl.name}`"
      width="min(520px, 94vw)"
      ok-text="新建"
      cancel-text="取消"
      :confirm-loading="saving"
      :closable="!saving"
      :mask-closable="false"
      :keyboard="!saving"
      :cancel-disabled="saving"
      :ok-disabled="blocked || !name.trim()"
      @ok="ok"
      @cancel="cancel"
    >
      <a-form layout="vertical" :disabled="blocked">
        <a-form-item label="页面名称" required><a-input v-model:value="name" :maxlength="30" @press-enter="ok" /></a-form-item>
        <template v-if="real">
          <a-form-item v-if="pagesApi.templateAccess(tpl).pageType === 'workshop'" label="页面类型"><span>操作页</span></a-form-item>
          <a-form-item v-else label="取数条件"><span class="c-2">保留原卡片条件，按当前数据权限读取</span></a-form-item>
          <a-form-item label="刷新"><span>手动刷新</span></a-form-item>
        </template>
        <template v-else>
          <a-form-item label="范围"><a-select v-model:value="scope" :options="PAGE_SCOPES.map((s) => ({ value: s, label: s }))" /></a-form-item>
          <a-form-item label="口径"><a-radio-group v-model:value="caliber"><a-radio value="不含税">不含税</a-radio><a-radio value="含税">含税</a-radio></a-radio-group></a-form-item>
          <a-form-item label="刷新"><a-select v-model:value="refresh" :options="['每小时整点', '每天 08:00', '每周一 08:00', '手动刷新'].map((s) => ({ value: s, label: s }))" /></a-form-item>
        </template>
        <div v-if="pagesApi.templateAccess(tpl).pageType !== 'workshop' || tpl.cards.length" class="t-12 c-3">将生成 {{ tpl.cards.length }} 张卡片。</div>
      </a-form>
    </OverlayShell>
  </div>
</template>

<style scoped>
.utp-inline {
  padding: 12px 14px;
  border: 1px solid var(--brand-border-soft);
  border-radius: var(--radius-panel);
  background: var(--surface-subtle);
}
</style>
