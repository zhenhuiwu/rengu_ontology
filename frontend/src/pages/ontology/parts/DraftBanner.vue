<script setup lang="ts">
/** 草稿视图顶部提示条：展示当前草稿变更单，并提供“撤销修改”与“处理修改”胶囊按钮。 */
import type { DraftCR } from '@/mock/releases';
import { useRoute, useRouter } from 'vue-router';
defineProps<{ draft: DraftCR }>();
defineEmits<{ submit: []; discard: [] }>();
const route = useRoute();
const router = useRouter();
const back = () => router.push(String(route.query.back));
</script>

<template>
  <div class="db t-12">
    <div class="db-left">
      <span class="db-dot" aria-hidden="true" />
      <span class="db-title">草稿预览 · {{ draft.id }}</span>
      <button v-if="route.query.back" type="button" class="db-btn ghost" @click="back">返回</button>
    </div>
    <div class="db-actions">
      <button type="button" class="db-btn ghost" @click="$emit('discard')">撤销修改</button>
      <router-link class="db-btn primary" :to="{ path: '/build/ontology/releases', query: { ...route.query, cr: draft.id } }">处理修改 →</router-link>
    </div>
  </div>
</template>

<style scoped>
.db {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 36px;
  padding: 5px 20px;
  background: var(--soft-chip-bg);
  border-bottom: 1px solid var(--divider-subtle);
}
.db-left, .db-actions { display: flex; align-items: center; gap: 8px; }
.db-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--warning); flex: none; }
.db-title { font-size: 12px; font-weight: 500; color: var(--text-2); }
.db-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 24px;
  padding: 0 10px;
  border-radius: 6px;
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  line-height: 1;
  text-decoration: none;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease, border-color 0.15s ease;
}
.db-btn.ghost {
  border: 1px solid var(--divider-subtle);
  background: var(--surface-panel);
  color: var(--text-2);
}
.db-btn.ghost:hover { color: var(--text-1); border-color: var(--brand); }
.db-btn.primary {
  border: 1px solid transparent;
  background: var(--brand-chip-bg);
  color: var(--brand-chip-text);
}
.db-btn.primary:hover { filter: brightness(1.06); }
.db-btn:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
</style>
