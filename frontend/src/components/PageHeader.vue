<script setup lang="ts">
/** 页面头：面包屑 + 页面标题（20/600）+ 右侧操作区（slot #extra）。由 AppLayout 统一渲染，页面一般不需要直接用。 */
defineProps<{ crumbs: { title: string; to?: string }[]; title: string }>();
</script>

<template>
  <div class="ph">
    <div class="ph-left">
      <a-breadcrumb v-if="crumbs.length" class="ph-crumb">
        <a-breadcrumb-item v-for="c in crumbs" :key="c.title">
          <router-link v-if="c.to" :to="c.to">{{ c.title }}</router-link>
          <span v-else>{{ c.title }}</span>
        </a-breadcrumb-item>
      </a-breadcrumb>
      <h1 class="t-20 fw-600 c-1 ph-title" :class="{ 'ph-title-solo': !crumbs.length }">{{ title }}</h1>
    </div>
    <div class="ph-extra"><slot name="extra" /></div>
  </div>
</template>

<style scoped>
.ph { flex: none; display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 16px 24px; padding: 16px 24px; background: var(--g1); border-bottom: var(--border); }
.ph-left { min-width: 0; }
.ph-crumb { font-size: var(--fs-12); }
.ph-title { margin: 6px 0 0; overflow-wrap: anywhere; }
.ph-title-solo { margin: 0; }
.ph-extra { display: flex; gap: 8px; align-items: center; justify-content: flex-end; flex-wrap: wrap; min-width: 0; max-width: 100%; margin-left: auto; }
@media (max-width: 1200px) { .ph { padding: 12px 16px; gap: 12px; } }
</style>
