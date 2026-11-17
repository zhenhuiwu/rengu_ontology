<script setup lang="ts">
/** 草稿视图顶部常驻提示条，高度用 --banner-h。草稿按规范用灰色（中性底 + 正文色），不用橙色。 */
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
    <span class="db-sp" />
    <button v-if="route.query.back" type="button" class="ui-text-btn" @click="back">返回</button>
    <router-link :to="{ path: '/build/ontology/releases', query: { ...route.query, cr: draft.id } }">处理修改</router-link>
    <button type="button" class="ui-text-btn c-3" @click="$emit('discard')">撤销修改</button>
  </div>
</template>

<style scoped>
.db { display: flex; align-items: center; gap: 12px; height: var(--banner-h); padding: 0 16px; background: var(--g3); border-bottom: var(--border); flex: none; }
.db-sp { flex: 1; }
</style>
