<script setup lang="ts">
/** 折叠区，替代原生 <details>。默认收起，支持 title/defaultOpen/v-model:open 及 #title/#extra 插槽。 */
import { computed, ref, watch } from 'vue';
import { RightOutlined } from '@ant-design/icons-vue';

const props = defineProps<{ title?: string; defaultOpen?: boolean; keepMounted?: boolean }>();
const modelOpen = defineModel<boolean | undefined>('open', { default: undefined });
const innerOpen = ref(Boolean(props.defaultOpen));
watch(() => props.defaultOpen, v => { if (v !== undefined) innerOpen.value = v; });
const isOpen = computed(() => (modelOpen.value !== undefined ? modelOpen.value : innerOpen.value));
function toggle() {
  if (modelOpen.value !== undefined) modelOpen.value = !modelOpen.value;
  else innerOpen.value = !innerOpen.value;
}
</script>

<template>
  <section class="dc" :class="{ open: isOpen }">
    <button type="button" class="dc-head" :aria-expanded="isOpen" @click="toggle">
      <RightOutlined class="dc-chevron" aria-hidden="true" />
      <span class="dc-title"><slot name="title">{{ title }}</slot></span>
      <span v-if="$slots.extra" class="dc-extra"><slot name="extra" /></span>
    </button>
    <div v-if="keepMounted || isOpen" v-show="isOpen" class="dc-body"><slot /></div>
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
.dc-body { padding: 4px 0 12px 16px; }
</style>
