<script setup lang="ts">
/**
 * 统一状态显示：圆点 + 文字。
 * normal 已发布/正常，不强调；draft 草稿；warning 需关注；error 失败；running 进行中。
 */
withDefaults(defineProps<{ tone?: 'normal' | 'draft' | 'warning' | 'error' | 'running'; text: string }>(), { tone: 'normal' });
</script>

<template>
  <span class="sd" :class="`sd-${tone}`"><span class="sd-dot" aria-hidden="true" />{{ text }}</span>
</template>

<style scoped>
.sd { display: inline-flex; align-items: center; gap: 6px; font-size: var(--font-secondary); color: var(--text-2); white-space: nowrap; }
.sd-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--g7); flex: none; }
.sd-draft, .sd-warning { color: var(--warning); }
.sd-draft .sd-dot, .sd-warning .sd-dot { background: var(--warning); }
.sd-error { color: var(--error); }
.sd-error .sd-dot { background: var(--error); }
.sd-running { color: var(--brand); }
.sd-running .sd-dot { background: var(--brand); }
</style>
