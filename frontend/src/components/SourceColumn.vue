<script setup lang="ts">
/** 来源字段：有数据库列注释时显示“注释 + 灰色物理列名”，没有注释时只显示物理列名。 */
defineProps<{ name?: string | null; comment?: string | null }>();
</script>

<template>
  <span v-if="!name" class="sc-empty">—</span>
  <span v-else-if="comment && comment !== name" class="sc" :title="`${comment}（${name}）`">
    <span class="sc-comment">{{ comment }}</span><span class="sc-name">{{ name }}</span>
  </span>
  <span v-else class="sc-name sc-only" :title="name">{{ name }}</span>
</template>

<style scoped>
.sc { display: inline-flex; align-items: baseline; gap: 6px; min-width: 0; max-width: 100%; }
.sc-comment { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text-2); }
.sc-name { flex: none; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: var(--font-caption); color: var(--text-3); }
.sc-only { font-size: var(--font-secondary); color: var(--text-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sc-empty { color: var(--text-3); }
</style>
