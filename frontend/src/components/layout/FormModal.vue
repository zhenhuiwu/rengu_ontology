<script setup lang="ts">
/**
 * 全站统一的居中表单与配置弹窗容器（标准档 / 宽档）：
 *   - size="standard"：常规新建、编辑、配置表单（min(640px, 94vw)）
 *   - size="wide"：多分区定义建模、参数/属性表格、编排配置（min(1040px, 94vw)）
 *   - size="workspace"：同时显示画布和属性面板（min(1480px, 96vw)）
 *   - 只读详情统一使用右侧抽屉（a-drawer）；仅函数代码调试台保留 SubPage。
 */
import { computed, getCurrentInstance } from 'vue';

const props = withDefaults(defineProps<{
  open: boolean;
  title: string;
  size?: 'standard' | 'wide' | 'workspace';
  dirty?: boolean;
  saving?: boolean;
  canSave?: boolean;
  saveText?: string;
  cancelText?: string;
  readonly?: boolean;
  zIndex?: number;
  destroyOnClose?: boolean;
}>(), {
  size: 'standard',
  dirty: false,
  saving: false,
  canSave: true,
  saveText: '保存',
  cancelText: '取消',
  readonly: false,
  zIndex: undefined,
  destroyOnClose: false,
});

const emit = defineEmits<{
  back: [];
  cancel: [];
  save: [];
}>();

const widths = { standard: 'min(640px, 94vw)', wide: 'min(1040px, 94vw)', workspace: 'min(1480px, 96vw)' };
const modalWidth = computed(() => widths[props.size]);

const instance = getCurrentInstance();

function handleCancel() {
  if (props.saving) return;
  const vnodeProps = instance?.vnode.props;
  const hasCancel = Boolean(vnodeProps?.onCancel);
  const hasBack = Boolean(vnodeProps?.onBack);
  if (hasCancel) emit('cancel');
  else if (hasBack) emit('back');
  else emit('cancel');
}
</script>

<template>
  <a-modal
    :open="open"
    centered
    :width="modalWidth"
    :z-index="zIndex"
    :closable="!saving"
    :mask-closable="!dirty && !saving"
    :keyboard="!saving"
    :destroy-on-close="destroyOnClose"
    :body-style="{ maxHeight: 'min(74vh, 760px)', overflowY: 'auto', overflowX: 'hidden' }"
    @cancel="handleCancel"
  >
    <template #title>
      <div class="fm-head">
        <span class="fm-title" :title="title">{{ title }}</span>
        <span v-if="dirty && !readonly" class="fm-dirty">有未保存的修改</span>
      </div>
    </template>

    <div class="fm-body">
      <slot />
    </div>

    <template #footer>
      <div class="fm-foot">
        <div v-if="$slots.actions" class="fm-extra">
          <slot name="actions" />
        </div>
        <div class="fm-btns">
          <template v-if="readonly">
            <a-button @click="handleCancel">关闭</a-button>
          </template>
          <template v-else>
            <a-button :disabled="saving" @click="handleCancel">{{ cancelText }}</a-button>
            <a-button type="primary" :loading="saving" :disabled="!canSave" @click="emit('save')">{{ saveText }}</a-button>
          </template>
        </div>
      </div>
    </template>
  </a-modal>
</template>

<style scoped>
.fm-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 10px;
  padding-right: 28px;
  min-width: 0;
}
.fm-title {
  font-size: var(--font-section);
  line-height: var(--line-section);
  font-weight: 600;
  color: var(--text-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.fm-dirty {
  flex: none;
  display: inline-flex;
  align-items: center;
  height: 22px;
  padding: 0 8px;
  border-radius: 999px;
  background: var(--warning-chip-bg);
  color: var(--warning);
  font-size: var(--font-caption);
  font-weight: 500;
}
.fm-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}
.fm-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding-top: 4px;
}
.fm-extra {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.fm-btns {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
}
</style>
