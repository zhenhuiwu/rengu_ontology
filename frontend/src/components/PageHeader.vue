<script setup lang="ts">
import { computed } from 'vue';
const props = defineProps<{ crumbs: { title: string; to?: string }[]; title: string }>();
const ancestors = computed(() => props.crumbs.slice(-1)[0]?.title === props.title ? props.crumbs.slice(0, -1) : props.crumbs);
</script>

<template>
  <header class="ph">
    <nav class="ph-trail" aria-label="当前位置">
      <template v-for="c in ancestors" :key="c.title">
        <router-link v-if="c.to" :to="c.to" class="ph-crumb">{{ c.title }}</router-link>
        <span v-else class="ph-crumb">{{ c.title }}</span>
        <span class="ph-separator" aria-hidden="true">/</span>
      </template>
      <h1 class="ph-title" :title="title">{{ title }}</h1>
    </nav>
    <div class="ph-extra"><slot name="extra" /></div>
  </header>
</template>

<style scoped>
.ph { flex: none; display: flex; align-items: center; justify-content: space-between; gap: 12px 20px; min-height: 44px; padding: 6px 20px; box-sizing: border-box; background: var(--surface-panel,var(--g1)); border-bottom: 1px solid var(--line-subtle,var(--g5)); }
.ph-trail { display: flex; align-items: center; gap: 8px; min-width: 0; font-size: var(--font-body); line-height: var(--line-body); }
.ph-crumb { flex: none; color: var(--text-3); }
a.ph-crumb:hover { color: var(--text-1); }
.ph-separator { flex: none; color: var(--g6); }
.ph-title { margin: 0; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text-1); font-size: var(--font-body); line-height: var(--line-body); font-weight: 600; }
.ph-extra { display: flex; gap: 8px; align-items: center; justify-content: flex-end; flex-wrap: wrap; min-width: 0; max-width: 100%; margin-left: auto; }
@media (max-width:1200px) { .ph {padding-inline:16px;gap:12px;} }
@media (max-width:700px) { .ph {padding:6px 12px;flex-wrap:wrap;gap:8px;} .ph-crumb,.ph-separator{display:none;} .ph-extra{gap:4px;} }
</style>
