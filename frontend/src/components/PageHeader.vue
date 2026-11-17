<script setup lang="ts">
import { computed } from 'vue';
const props = defineProps<{ crumbs: { title: string; to?: string }[]; title: string }>();
const ancestors = computed(() => props.crumbs.slice(-1)[0]?.title === props.title ? props.crumbs.slice(0, -1) : props.crumbs);
</script>

<template>
  <header class="ph">
    <div class="ph-left">
      <a-breadcrumb v-if="ancestors.length" class="ph-crumb">
        <a-breadcrumb-item v-for="c in ancestors" :key="c.title">
          <router-link v-if="c.to" :to="c.to">{{ c.title }}</router-link>
          <span v-else>{{ c.title }}</span>
        </a-breadcrumb-item>
      </a-breadcrumb>
      <span v-if="ancestors.length" class="ph-separator" aria-hidden="true">/</span>
      <h1 class="ph-title" :title="title">{{ title }}</h1>
    </div>
    <div class="ph-extra"><slot name="extra" /></div>
  </header>
</template>

<style scoped>
.ph { flex: none; display: flex; align-items: center; justify-content: space-between; gap: 12px 20px; min-height: 52px; padding: 8px 20px; box-sizing: border-box; background: var(--surface-panel,var(--g1)); border-bottom: 1px solid var(--line-subtle,var(--g5)); }
.ph-left { display:flex;align-items:center;gap:12px;min-width:0; }
.ph-crumb { flex:none;font-size:var(--font-caption,12px);color:var(--text-3); }
.ph-separator { color:var(--g6);font-size:var(--font-body,13px); }
.ph-title { margin:0;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-1);font-size:var(--font-page,18px);font-weight:600;line-height:28px;letter-spacing:-.02em; }
.ph-extra { display: flex; gap: 8px; align-items: center; justify-content: flex-end; flex-wrap: wrap; min-width: 0; max-width: 100%; margin-left: auto; }
@media (max-width:1200px) { .ph {padding-inline:16px;gap:12px;} .ph-left{gap:10px;} }
@media (max-width:700px) { .ph {min-height:48px;padding:8px 12px;flex-wrap:wrap;gap:8px;} .ph-crumb,.ph-separator{display:none;} .ph-title{font-size:var(--font-section,14px);line-height:24px;} .ph-extra{gap:4px;} }
</style>
