<script setup lang="ts">
/**
 * 统一状态显示微胶囊：圆点 + 文字，柔和轻底色。
 * normal 已发布/正常；draft 草稿；warning 需关注；error 失败；running 进行中。
 */
export type StatusTone = 'normal' | 'draft' | 'warning' | 'error' | 'running';

withDefaults(defineProps<{ tone?: StatusTone; text: string }>(), { tone: 'normal' });
</script>

<template>
  <span class="sd" :class="`sd-${tone}`"><span class="sd-dot" aria-hidden="true" />{{ text }}</span>
</template>

<style scoped>
.sd {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 22px;
  padding: 0 9px;
  border-radius: 999px;
  background: var(--soft-chip-bg);
  font-size: var(--font-caption);
  font-weight: 500;
  line-height: 1;
  color: var(--text-2);
  white-space: nowrap;
}
.sd-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--success); flex: none; }
.sd-draft, .sd-warning { background: rgba(212, 107, 8, 0.1); color: var(--warning); }
.sd-draft .sd-dot, .sd-warning .sd-dot { background: var(--warning); }
.sd-error { background: rgba(207, 19, 34, 0.1); color: var(--error); }
.sd-error .sd-dot { background: var(--error); }
.sd-running { background: var(--brand-chip-bg); color: var(--brand-chip-text); }
.sd-running .sd-dot { background: var(--brand); }
html[data-chrome="navy"] .sd-draft,
html[data-chrome="navy"] .sd-warning { background: rgba(251, 191, 36, 0.14); color: #fcd34d; }
html[data-chrome="navy"] .sd-error { background: rgba(248, 113, 113, 0.15); color: #fca5a5; }
</style>
