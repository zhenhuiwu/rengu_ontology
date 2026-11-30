<script setup lang="ts">
/**
 * 将弹窗/抽屉包装为可内嵌 SubPage 的统一容器，避免嵌套弹窗与超宽遮罩。
 * inline=true 时平铺展示正文和底部操作条；inline=false 时退回受限宽度的 Modal/Drawer。
 */
withDefaults(defineProps<{
  inline?: boolean;
  kind?: 'modal' | 'drawer';
  open: boolean;
  title?: string;
  width?: string;
  zIndex?: number;
  closable?: boolean;
  maskClosable?: boolean;
  keyboard?: boolean;
  bodyStyle?: Record<string, string>;
  footer?: null | undefined;
  okText?: string;
  cancelText?: string;
  confirmLoading?: boolean;
  okDisabled?: boolean;
  cancelDisabled?: boolean;
}>(), {
  inline: false,
  kind: 'modal',
  title: '',
  width: 'min(760px, 94vw)',
  closable: true,
  maskClosable: true,
  keyboard: true,
  footer: undefined,
  okText: '确定',
  cancelText: '取消',
  confirmLoading: false,
  okDisabled: false,
  cancelDisabled: false,
});

const emit = defineEmits<{
  'update:open': [boolean];
  ok: [];
  cancel: [];
  close: [];
}>();

function onCancel() {
  emit('update:open', false);
  emit('cancel');
}

function onClose() {
  emit('update:open', false);
  emit('close');
}
</script>

<template>
  <div v-if="inline" class="os-inline">
    <div class="os-body"><slot /></div>
    <div v-if="$slots.footer || (kind === 'modal' && footer !== null)" class="os-foot">
      <slot name="footer">
        <a-button :disabled="cancelDisabled" @click="onCancel">{{ cancelText }}</a-button>
        <a-button type="primary" :loading="confirmLoading" :disabled="okDisabled" @click="emit('ok')">{{ okText }}</a-button>
      </slot>
    </div>
  </div>
  <a-drawer
    v-else-if="kind === 'drawer'"
    :open="open"
    :title="title"
    :z-index="zIndex"
    :width="width"
    :closable="closable"
    :mask-closable="maskClosable"
    :keyboard="keyboard"
    :body-style="bodyStyle"
    @update:open="emit('update:open', $event)"
    @close="onClose"
  >
    <slot />
    <template v-if="$slots.footer" #footer><slot name="footer" /></template>
  </a-drawer>
  <a-modal
    v-else
    :open="open"
    centered
    :title="title"
    :z-index="zIndex"
    :width="width"
    :closable="closable"
    :mask-closable="maskClosable"
    :keyboard="keyboard"
    :body-style="bodyStyle ?? { maxHeight: 'min(74vh, 760px)', overflowY: 'auto' }"
    :footer="$slots.footer ? undefined : footer"
    :ok-text="okText"
    :cancel-text="cancelText"
    :confirm-loading="confirmLoading"
    :ok-button-props="{ disabled: okDisabled }"
    :cancel-button-props="{ disabled: cancelDisabled }"
    @update:open="emit('update:open', $event)"
    @ok="emit('ok')"
    @cancel="onCancel"
  >
    <slot />
    <template v-if="$slots.footer" #footer><slot name="footer" /></template>
  </a-modal>
</template>

<style scoped>
.os-inline {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-width: 0;
  min-height: 0;
  gap: 16px;
}
.os-body {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-width: 0;
  min-height: 0;
}
.os-foot {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  padding-top: 14px;
  border-top: 1px solid var(--divider-subtle);
  flex: none;
}
</style>
