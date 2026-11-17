<script setup lang="ts">
/**
 * 确定性 6 态几何线性图标：基于 seed 字符串哈希选择图标，不针对具体业务域编码。
 */
import { computed } from 'vue';

const props = withDefaults(defineProps<{
  seed?: string;
  size?: number;
}>(), {
  seed: 'ontology',
  size: 16,
});

const slot = computed(() => {
  const s = props.seed || 'ontology';
  let hash = 0;
  for (let i = 0; i < s.length; i += 1) {
    hash = (hash * 31 + s.charCodeAt(i)) >>> 0;
  }
  return hash % 6;
});
</script>

<template>
  <svg
    :width="size"
    :height="size"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.75"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
  >
    <template v-if="slot === 0">
      <path d="M12 3l8 4.5v9L12 21l-8-4.5v-9L12 3z" />
      <path d="M12 12l8-4.5M12 12v9M12 12L4 7.5" />
    </template>
    <template v-else-if="slot === 1">
      <path d="M12 3L3 8l9 5 9-5-9-5z" />
      <path d="M3 13l9 5 9-5" />
      <path d="M3 17.5l9 4 9-4" />
    </template>
    <template v-else-if="slot === 2">
      <circle cx="6" cy="7" r="3" />
      <circle cx="18" cy="7" r="3" />
      <circle cx="12" cy="18" r="3" />
      <path d="M8.7 8.5h6.6M7.4 9.6l3.2 5.9M16.6 9.6l-3.2 5.9" />
    </template>
    <template v-else-if="slot === 3">
      <rect x="4" y="4" width="7" height="7" rx="1.5" />
      <rect x="13" y="4" width="7" height="7" rx="1.5" />
      <rect x="4" y="13" width="7" height="7" rx="1.5" />
      <rect x="13" y="13" width="7" height="7" rx="1.5" />
    </template>
    <template v-else-if="slot === 4">
      <path d="M12 3l8 16H4L12 3z" />
      <path d="M12 3v16" />
    </template>
    <template v-else>
      <rect x="4" y="4" width="16" height="6" rx="2" />
      <rect x="4" y="14" width="16" height="6" rx="2" />
      <path d="M8 7h.01M8 17h.01" />
    </template>
  </svg>
</template>
