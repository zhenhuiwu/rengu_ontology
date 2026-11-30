<script setup lang="ts">
/** 分组页签：组标题 + 页签平铺在一行（不折叠，常用页签一次点击可达）。v-model 绑定当前页签 key。 */
defineProps<{ groups: { key: string; title: string; tabs: { key: string; title: string }[] }[] }>();
const model = defineModel<string>({ required: true });
</script>

<template>
  <div class="gt">
    <div v-for="g in groups" :key="g.key" class="gt-group">
      <span class="t-12 c-3 gt-label">{{ g.title }}</span>
      <button
        v-for="t in g.tabs" :key="t.key" type="button"
        class="t-14 gt-tab" :class="{ active: model === t.key }"
        @click="model = t.key"
      >{{ t.title }}</button>
    </div>
  </div>
</template>

<style scoped>
.gt { display: flex; flex-wrap: wrap; align-items: stretch; row-gap: 2px; min-height: 40px; border-bottom: var(--border); padding: 0 12px; flex: none; background: var(--surface-panel); }
.gt-group { display: flex; flex-wrap: wrap; align-items: stretch; }
.gt-group + .gt-group { margin-left: 12px; padding-left: 12px; border-left: 1px solid var(--line-subtle); }
.gt-label { align-self: center; margin-right: 8px; white-space: nowrap; flex: none; }
.gt-tab { min-height: 38px; flex: none; white-space: nowrap; background: none; border: 0; border-bottom: 2px solid transparent; margin: 0 6px; padding: 0 6px; color: var(--text-2); cursor: pointer; font-family: inherit; font-size: var(--font-body); }
.gt-tab:focus-visible { outline: 2px solid var(--brand); outline-offset: -2px; border-radius: 4px; }
.gt-tab:hover { color: var(--brand-text); }
.gt-tab.active { color: var(--brand-text); border-bottom-color: var(--brand); }
</style>
