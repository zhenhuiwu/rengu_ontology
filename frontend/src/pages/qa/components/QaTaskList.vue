<script setup lang="ts">
import type { ReadTask } from '@/api/qaTasks';
import AppPagination from '@/components/AppPagination.vue';

defineProps<{ rows: ReadTask[]; total: number; page: number; selected: string; loading: boolean; busy: boolean; pending: boolean; labels: Record<string, string>; hideTitle?: boolean }>();
const emit = defineEmits<{ select: [id: string]; create: []; page: [page: number] }>();
</script>

<template>
  <div class="task-list-content">
    <div class="task-list-head"><strong v-if="!hideTitle">我的任务</strong><a-button size="small" :disabled="busy || pending" @click="emit('create')">新建任务</a-button></div>
    <a-spin :spinning="loading" class="task-list-scroll"><ul><li v-for="item in rows" :key="item.id"><button type="button" :class="{ selected: selected === item.id }" :aria-pressed="selected === item.id" :title="`${item.goal}\n${labels[item.state] || item.state}`" :disabled="busy" @click="emit('select', item.id)"><strong>{{ item.goal }}</strong></button></li></ul><a-empty v-if="!rows.length && !loading" description="还没有任务，先交付一个目标" /></a-spin>
    <AppPagination :page="page" :size="10" :total="total" variant="simple" unit="项任务" :empty="false" @update:page="emit('page', $event)" />
  </div>
</template>

<style scoped>
.task-list-content { display: flex; flex-direction: column; gap: 12px; flex: 1; min-height: 0; }
.task-list-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.task-list-scroll { flex: 1; min-height: 0; overflow-y: auto; }
ul { list-style: none; margin: 0; padding: 0; }
li button { border: 0; background: transparent; color: var(--text-1); text-align: left; cursor: pointer; width: 100%; padding: 12px; border-radius: var(--radius); display: grid; gap: 6px; }
li button strong { display: block; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 400; }
li button:hover, li button.selected { background: var(--g3); }
li button:focus-visible { outline: 2px solid var(--brand); outline-offset: -2px; }
li button:disabled { cursor: not-allowed; opacity: .55; }
li button:active:not(:disabled) { transform: translateY(1px); }
</style>
