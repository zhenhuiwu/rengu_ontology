<script setup lang="ts">
/**
 * 第 2 级详情页（Stripe / Attio 紧凑双层层次卡片 + 切换为左侧选择双模式）：
 *   Popover 模式：上卡（.dp-hero-card）紧凑展示切换器/状态/操作/单行摘要，下卡（.dp-body-card）承载页签与表格；
 *   Sidebar 模式：左侧固定实体选择卡（.dp-side-card），右侧紧凑详情主卡 + 表格区。
 */
import { LeftOutlined } from '@ant-design/icons-vue';
import EntityGlyph from '@/components/EntityGlyph.vue';
import { detailNavMode } from './EntitySwitcher.vue';

export interface DetailTab { key: string; label: string; count?: number }

defineProps<{
  title?: string;
  backLabel?: string;
  tabs?: DetailTab[];
  seed?: string;
}>();
const tab = defineModel<string>('tab');
const emit = defineEmits<{ back: [] }>();
</script>

<template>
  <section class="dp" :class="{ 'dp-has-side': detailNavMode === 'sidebar' && !!$slots.switcher }">
    <aside v-if="detailNavMode === 'sidebar' && $slots.switcher" class="dp-card dp-side-card">
      <slot name="switcher" />
    </aside>

    <div class="dp-main-col">
      <header class="dp-card dp-hero-card">
        <div v-if="$slots.banner" class="dp-banner">
          <slot name="banner" />
        </div>
        <div class="dp-hero-inner">
          <div class="dp-row">
            <div class="dp-identity">
              <button v-if="backLabel && !$slots.switcher" type="button" class="dp-back" @click="emit('back')">
                <LeftOutlined aria-hidden="true" />{{ backLabel }}
              </button>
              <template v-if="detailNavMode === 'popover' && $slots.switcher">
                <slot name="switcher" />
              </template>
              <template v-else>
                <span class="dp-hero-icon" aria-hidden="true">
                  <EntityGlyph :seed="seed || title || 'detail'" :size="16" />
                </span>
                <h2 class="dp-title" :title="title">{{ title }}</h2>
              </template>
              <slot name="status" />
            </div>
            <div v-if="$slots.actions" class="dp-actions"><slot name="actions" /></div>
          </div>
          <div v-if="$slots.description" class="dp-desc"><slot name="description" /></div>
          <div v-if="$slots.meta" class="dp-meta"><slot name="meta" /></div>
        </div>
      </header>

      <div class="dp-card dp-body-card">
        <div v-if="tabs?.length || $slots.toolbar" class="dp-tabs-row">
          <nav v-if="tabs?.length" class="dp-tabs" role="tablist">
            <button
              v-for="item in tabs"
              :key="item.key"
              type="button"
              role="tab"
              class="dp-tab"
              :class="{ active: tab === item.key }"
              :aria-selected="tab === item.key"
              @click="tab = item.key"
            >
              <span>{{ item.label }}</span>
              <span v-if="item.count !== undefined" class="dp-count num">{{ item.count }}</span>
            </button>
          </nav>
          <div v-if="$slots.toolbar" class="dp-toolbar"><slot name="toolbar" /></div>
        </div>
        <div class="dp-body"><slot /></div>
        <footer v-if="$slots.footer" class="dp-foot"><slot name="footer" /></footer>
      </div>
    </div>
  </section>
</template>

<style scoped>
.dp {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.dp.dp-has-side {
  flex-direction: row;
  gap: 12px;
}
.dp-card {
  background: var(--surface-panel);
  border: var(--card-border);
  border-radius: var(--radius-panel);
  box-shadow: var(--card-shadow);
}
.dp-side-card {
  width: 244px;
  flex: none;
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}
.dp-main-col {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.dp-hero-card { flex: none; }
.dp-banner { border-radius: var(--radius-panel) var(--radius-panel) 0 0; overflow: hidden; }
.dp-hero-inner { padding: 12px 20px; }
.dp-row { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px 16px; }
.dp-identity { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 10px; min-width: 0; }
.dp-back {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: none;
  height: 28px;
  padding: 0 8px 0 4px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-3);
  font: inherit;
  font-size: var(--font-secondary);
  cursor: pointer;
}
.dp-back:hover { background: var(--soft-chip-bg); color: var(--text-1); }
.dp-back:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
.dp-back :deep(.anticon) { font-size: 11px; }
.dp-hero-icon {
  flex: none;
  width: 30px;
  height: 30px;
  border-radius: 8px;
  display: grid;
  place-items: center;
  background: var(--brand-chip-bg);
  color: var(--brand-chip-text);
}
.dp-title {
  margin: 0;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--font-page);
  line-height: var(--line-page);
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--text-1);
}
.dp-actions { display: flex; align-items: center; gap: 8px; margin-left: auto; }
.dp-actions :deep(.ant-btn),
.dp-toolbar :deep(.ant-btn) {
  height: 30px;
  padding-inline: 12px;
  border-radius: 7px;
  font-size: 13px;
}
.dp-actions :deep(.am-trigger) { width: 30px; padding-inline: 0; }
.dp-toolbar :deep(.ant-input-affix-wrapper),
.dp-toolbar :deep(.ant-select-selector) {
  height: 30px !important;
  border-radius: 7px !important;
}
.dp-toolbar :deep(.ant-input-search .ant-input-affix-wrapper) {
  border-start-end-radius: 0 !important;
  border-end-end-radius: 0 !important;
}
.dp-toolbar :deep(.ant-input-search .ant-input-search-button) {
  height: 30px;
  padding-inline: 10px;
  border-start-start-radius: 0 !important;
  border-end-start-radius: 0 !important;
}
.dp-toolbar :deep(.ant-select-selection-item),
.dp-toolbar :deep(.ant-select-selection-placeholder) {
  line-height: 28px !important;
}
.dp-desc {
  margin-top: 4px;
  font-size: 13px;
  line-height: 20px;
  color: var(--text-3);
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.dp-desc :deep(p) {
  margin: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.dp-meta {
  margin-top: 6px;
  padding-top: 0;
  border-top: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px 16px;
  color: var(--text-3);
  font-size: 12px;
  line-height: 20px;
}

.dp-body-card {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.dp-tabs-row {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px 14px;
  min-height: 42px;
  padding: 0 20px;
  border-bottom: 1px solid var(--divider-subtle);
}
.dp-tabs {
  display: flex;
  align-items: stretch;
  gap: 22px;
  min-width: 0;
  overflow-x: auto;
  overflow-y: hidden;
  scrollbar-width: none;
}
.dp-tabs::-webkit-scrollbar { display: none; }
.dp-tab {
  position: relative;
  flex: none;
  height: 42px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--text-2);
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font: inherit;
  font-size: 13px;
  cursor: pointer;
  white-space: nowrap;
  transition: color 0.15s ease;
}
.dp-tab:hover { color: var(--text-1); }
.dp-tab.active { color: var(--text-1); font-weight: 600; }
.dp-tab.active::after {
  content: '';
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 2px;
  border-radius: 2px 2px 0 0;
  background: var(--brand);
}
.dp-tab:focus-visible { outline: 2px solid var(--brand); outline-offset: -2px; }
.dp-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 17px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--soft-chip-bg);
  color: var(--text-3);
  font-size: 11px;
  font-weight: 500;
}
.dp-tab.active .dp-count { background: var(--brand-chip-bg); color: var(--brand-chip-text); }
.dp-toolbar { display: flex; align-items: center; gap: 8px; padding: 6px 0; margin-left: auto; }
.dp-body { flex: 1; min-height: 0; min-width: 0; display: flex; flex-direction: column; overflow: auto; }
.dp-body :deep(.ant-table-wrapper) { padding: 0 6px; }
.dp-body :deep(.ant-table-thead > tr > th) { position: sticky; top: 0; z-index: 2; padding: 8px 14px; }
.dp-body :deep(.ant-table-tbody > tr > td) { padding: 9px 14px; }
.dp-foot { flex: none; padding: 4px 20px; border-top: 1px solid var(--divider-subtle); }
@media (max-width: 1000px) {
  .dp.dp-has-side { flex-direction: column; }
  .dp-side-card { width: 100%; max-height: 240px; }
}
@media (max-width: 900px) {
  .dp-hero-inner { padding: 10px 14px; }
  .dp-tabs-row { padding: 0 14px; }
  .dp-foot { padding: 4px 14px; }
}
</style>
