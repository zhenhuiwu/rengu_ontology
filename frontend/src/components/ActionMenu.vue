<script setup lang="ts">
/** 页头和表格行的「•••」更多操作菜单。危险操作放在最后并标红。 */
import { EllipsisOutlined } from '@ant-design/icons-vue';

export interface ActionMenuItem { key: string; label: string; danger?: boolean; disabled?: boolean; tip?: string }
defineProps<{ items: ActionMenuItem[]; label?: string; disabled?: boolean }>();
const emit = defineEmits<{ select: [key: string] }>();
function onMenuClick(info: { key: string | number }) {
  emit('select', String(info.key));
}
</script>

<template>
  <a-dropdown :trigger="['click']" :disabled="disabled || !items.length" placement="bottomRight">
    <a-button class="am-trigger" :aria-label="label || '更多操作'" :title="label || '更多操作'"><EllipsisOutlined /></a-button>
    <template #overlay>
      <a-menu @click="onMenuClick">
        <a-menu-item v-for="item in items" :key="item.key" :disabled="item.disabled" :danger="item.danger" :title="item.disabled ? item.tip : undefined">
          {{ item.label }}
        </a-menu-item>
      </a-menu>
    </template>
  </a-dropdown>
</template>

<style scoped>
.am-trigger { padding-inline: 8px; border-radius: 7px; }
</style>
