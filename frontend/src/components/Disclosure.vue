<script setup lang="ts">
/** 折叠区，替代原生 <details>。默认收起，标题右侧可放补充信息。 */
import { RightOutlined } from '@ant-design/icons-vue';

defineProps<{ title: string }>();
const open = defineModel<boolean>('open', { default: false });
</script>

<template>
  <section class="dc" :class="{ open }">
    <button type="button" class="dc-head" :aria-expanded="open" @click="open = !open">
      <RightOutlined class="dc-chevron" aria-hidden="true" />
      <span class="dc-title">{{ title }}</span>
      <span class="dc-extra"><slot name="extra" /></span>
    </button>
    <div v-if="open" class="dc-body"><slot /></div>
  </section>
</template>

<style scoped>
.dc { border-top: 1px solid var(--line-subtle, var(--g5)); }
.dc-head { display: flex; align-items: center; gap: 8px; width: 100%; min-height: 36px; padding: 0; border: 0; background: transparent; color: var(--text-2); font: inherit; text-align: left; cursor: pointer; }
.dc-head:hover { color: var(--text-1); }
.dc-head:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; border-radius: 2px; }
.dc-chevron { flex: none; font-size: 10px; color: var(--text-3); transition: transform 0.15s ease; }
.open .dc-chevron { transform: rotate(90deg); }
.dc-title { min-width: 0; font-weight: 500; }
.dc-extra { margin-left: auto; color: var(--text-3); font-size: var(--font-secondary); }
.dc-body { padding: 4px 0 12px 18px; }
</style>
