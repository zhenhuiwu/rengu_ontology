<script setup lang="ts">
/**
 * 第 1 级目录页（Stripe / Attio 层次卡片容器）：
 *   若标题与当前顶部面包屑标题一致则省略重复大标题，仅保留清爽筛选栏、主操作、表格区与底部分页。
 */
import { computed } from 'vue';
import { useRoute } from 'vue-router';
import { PAGES } from '@/nav';

const props = defineProps<{ title?: string }>();
const route = useRoute();
const showHeading = computed(() => {
  if (!props.title) return false;
  const routeTitle = (typeof route?.meta?.title === 'string' ? route.meta.title : '')
    || PAGES.find((p) => p.key === route?.meta?.navKey)?.title
    || '';
  return !routeTitle || routeTitle !== props.title;
});
</script>

<template>
  <section class="cp">
    <header v-if="showHeading || $slots.filters || $slots.actions" class="cp-head">
      <h2 v-if="showHeading" class="cp-title">{{ title }}</h2>
      <div class="cp-tools" :class="{ full: !showHeading }">
        <div class="cp-filters"><slot name="filters" /></div>
        <div v-if="$slots.actions" class="cp-actions"><slot name="actions" /></div>
      </div>
    </header>
    <div class="cp-body"><slot /></div>
    <footer v-if="$slots.footer" class="cp-foot"><slot name="footer" /></footer>
  </section>
</template>

<style scoped>
.cp {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: var(--surface-panel);
  border: var(--card-border);
  border-radius: var(--radius-panel);
  box-shadow: var(--card-shadow);
  overflow: hidden;
}
.cp-head {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px 24px;
  padding: 14px 24px;
  border-bottom: 1px solid var(--divider-subtle);
}
.cp-title {
  margin: 0;
  font-size: var(--font-page);
  line-height: var(--line-page);
  font-weight: 600;
  color: var(--text-1);
}
.cp-tools { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; margin-left: auto; min-width: 0; }
.cp-tools.full { flex: 1; margin-left: 0; justify-content: space-between; }
.cp-filters { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; min-width: 0; }
.cp-actions { display: flex; align-items: center; gap: 8px; margin-left: auto; }
.cp-tools :deep(.ant-btn) { height: 32px; padding-inline: 14px; border-radius: 7px; font-size: 13px; }
.cp-tools :deep(.ant-input-affix-wrapper),
.cp-tools :deep(.ant-select-selector) { height: 32px !important; border-radius: 7px !important; }
.cp-tools :deep(.ant-input-search .ant-input-affix-wrapper) { border-start-end-radius: 0 !important; border-end-end-radius: 0 !important; }
.cp-tools :deep(.ant-input-search .ant-input-search-button) { height: 32px; padding-inline: 10px; border-start-start-radius: 0 !important; border-end-start-radius: 0 !important; }
.cp-tools :deep(.ant-select-selection-item),
.cp-tools :deep(.ant-select-selection-placeholder) { line-height: 30px !important; }
.cp-body { flex: 1; min-height: 0; min-width: 0; display: flex; flex-direction: column; overflow: auto; }
.cp-body :deep(.ant-table-wrapper) { padding: 0 8px; }
.cp-body :deep(.ant-table-thead > tr > th) { position: sticky; top: 0; z-index: 2; padding: 10px 16px; }
.cp-body :deep(.ant-table-tbody > tr > td) { padding: 12px 16px; }
.cp-foot { flex: none; padding: 6px 24px; border-top: 1px solid var(--divider-subtle); }
@media (max-width: 900px) {
  .cp-head { padding: 12px 16px; }
  .cp-foot { padding: 6px 16px; }
}
</style>
