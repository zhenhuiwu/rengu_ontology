<script setup lang="ts">
/**
 * 第 2 级详情页：返回列表、名称与状态、常驻操作（不超过 2 个 + 更多菜单）、一级页签。
 * 插槽：status（名称右侧状态）、meta（名称下方的一行事实信息）、actions、toolbar（页签行右侧，放子表搜索与新增）、default、footer。
 */
import { LeftOutlined } from '@ant-design/icons-vue';

export interface DetailTab { key: string; label: string; count?: number }
defineProps<{ title: string; backLabel: string; tabs?: DetailTab[] }>();
const tab = defineModel<string>('tab');
const emit = defineEmits<{ back: [] }>();
</script>

<template>
  <section class="dp">
    <header class="dp-head">
      <div class="dp-row">
        <div class="dp-identity">
          <button type="button" class="dp-back" @click="emit('back')"><LeftOutlined aria-hidden="true" />{{ backLabel }}</button>
          <h2 class="dp-title" :title="title">{{ title }}</h2>
          <slot name="status" />
        </div>
        <div v-if="$slots.actions" class="dp-actions"><slot name="actions" /></div>
      </div>
      <div v-if="$slots.meta" class="dp-meta"><slot name="meta" /></div>
      <div v-if="tabs?.length || $slots.toolbar" class="dp-tabs-row">
        <nav v-if="tabs?.length" class="dp-tabs" role="tablist">
          <button v-for="item in tabs" :key="item.key" type="button" role="tab" class="dp-tab" :class="{ active: tab === item.key }"
            :aria-selected="tab === item.key" @click="tab = item.key">
            {{ item.label }}<span v-if="item.count !== undefined" class="dp-count">{{ item.count }}</span>
          </button>
        </nav>
        <div v-if="$slots.toolbar" class="dp-toolbar"><slot name="toolbar" /></div>
      </div>
    </header>
    <div class="dp-body"><slot /></div>
    <footer v-if="$slots.footer" class="dp-foot"><slot name="footer" /></footer>
  </section>
</template>

<style scoped>
.dp { flex: 1; min-width: 0; min-height: 0; display: flex; flex-direction: column; background: var(--surface-panel); border: var(--border); border-radius: var(--radius-panel); }
.dp-head { flex: none; padding: 14px 24px 0; border-bottom: var(--border); }
.dp-row { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px 24px; }
.dp-identity { display: flex; align-items: center; gap: 12px; min-width: 0; }
.dp-back { display: inline-flex; align-items: center; gap: 4px; flex: none; padding: 0; border: 0; background: transparent; color: var(--text-3); font: inherit; font-size: var(--font-secondary); cursor: pointer; }
.dp-back:hover { color: var(--text-1); }
.dp-back:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; border-radius: 2px; }
.dp-back :deep(.anticon) { font-size: 11px; }
.dp-title { margin: 0; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: var(--font-page); line-height: var(--line-page); font-weight: 600; color: var(--text-1); }
.dp-actions { display: flex; align-items: center; gap: 8px; margin-left: auto; }
.dp-meta { margin-top: 4px; color: var(--text-3); font-size: var(--font-secondary); line-height: var(--line-body); }
.dp-tabs-row { display: flex; align-items: flex-end; justify-content: space-between; flex-wrap: wrap; gap: 8px 16px; margin-top: 10px; }
.dp-tabs { display: flex; align-items: flex-end; gap: 24px; min-width: 0; overflow-x: auto; }
.dp-tab { position: relative; flex: none; padding: 8px 0 10px; border: 0; background: transparent; color: var(--text-2); font: inherit; cursor: pointer; }
.dp-tab:hover { color: var(--text-1); }
.dp-tab.active { color: var(--brand); font-weight: 500; }
.dp-tab.active::after { content: ''; position: absolute; left: 0; right: 0; bottom: -1px; height: 2px; background: var(--brand); }
.dp-tab:focus-visible { outline: 2px solid var(--brand); outline-offset: -2px; }
.dp-count { margin-left: 4px; color: var(--text-3); font-size: var(--font-caption); font-weight: 400; }
.dp-toolbar { display: flex; align-items: center; gap: 8px; padding-bottom: 8px; margin-left: auto; }
.dp-body { flex: 1; min-height: 0; min-width: 0; overflow: auto; }
.dp-body :deep(.ant-table-thead > tr > th) { position: sticky; top: 0; z-index: 2; }
.dp-foot { flex: none; padding: 4px 24px; border-top: var(--border); }
@media (max-width: 900px) { .dp-head { padding: 12px 16px 0; } .dp-foot { padding: 4px 16px; } }
</style>
