<script setup lang="ts">
/**
 * 第 1 级目录页：标题、筛选与主操作在同一行，下面是全宽表格和分页。
 * 插槽：filters（搜索与筛选）、actions（新建、导入）、default（表格）、footer（分页）。
 */
defineProps<{ title: string }>();
</script>

<template>
  <section class="cp">
    <header class="cp-head">
      <h2 class="cp-title">{{ title }}</h2>
      <div class="cp-tools">
        <slot name="filters" />
        <div v-if="$slots.actions" class="cp-actions"><slot name="actions" /></div>
      </div>
    </header>
    <div class="cp-body"><slot /></div>
    <footer v-if="$slots.footer" class="cp-foot"><slot name="footer" /></footer>
  </section>
</template>

<style scoped>
.cp { flex: 1; min-width: 0; min-height: 0; display: flex; flex-direction: column; background: var(--surface-panel); border: var(--border); border-radius: var(--radius-panel); }
.cp-head { flex: none; display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px 24px; padding: 14px 24px; border-bottom: var(--border); }
.cp-title { margin: 0; font-size: var(--font-page); line-height: var(--line-page); font-weight: 600; color: var(--text-1); }
.cp-tools { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-left: auto; min-width: 0; }
.cp-actions { display: flex; align-items: center; gap: 8px; }
.cp-body { flex: 1; min-height: 0; min-width: 0; overflow: auto; }
.cp-body :deep(.ant-table-thead > tr > th) { position: sticky; top: 0; z-index: 2; }
.cp-foot { flex: none; padding: 4px 24px; border-top: var(--border); }
@media (max-width: 900px) { .cp-head { padding: 12px 16px; } .cp-foot { padding: 4px 16px; } }
</style>
