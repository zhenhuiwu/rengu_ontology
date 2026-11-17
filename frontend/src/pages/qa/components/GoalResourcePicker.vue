<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue';
import * as goals from '@/api/goals';
const model = defineModel<string[]>({ required: true });
const props = defineProps<{ kind: string; disabled?: boolean; placeholder?: string; single?: boolean; extras?: { id: string; name: string }[] }>();
const rows = ref<goals.Candidate[]>([]), cursor = ref<string | null>(), query = ref(''), loading = ref(false), error = ref('');
let seq = 0, timer: ReturnType<typeof setTimeout> | undefined;
async function load(more = false) {
  const current = ++seq; loading.value = true; error.value='';
  try { const result = await goals.resources(props.kind,query.value,more ? cursor.value || undefined : undefined);
    if(current===seq) { rows.value=more ? [...rows.value,...result.items] : result.items; cursor.value=result.nextCursor; }
  } catch(e) { if(current===seq) error.value=e instanceof Error ? e.message : '能力读取失败'; }
  finally { if(current===seq) loading.value=false; }
}
function search(value: string) { query.value=value; clearTimeout(timer); timer=setTimeout(() => load(),250); }
watch(() => props.kind, () => { rows.value=[]; cursor.value=null; void load(); }, { immediate:true });
onBeforeUnmount(() => { seq++; clearTimeout(timer); });
</script>
<template><div><a-select :value="model" mode="multiple" show-search :filter-option="false" :loading="loading" :disabled="disabled" :placeholder="placeholder || '搜索已授权能力'" style="width:100%" :options="[...(extras || []),...rows].map(r => ({ value:r.id, label:r.name }))" @search="search" @change="(v: string[]) => model = single ? v.slice(-1) : v" /><a-button v-if="cursor" type="link" size="small" :loading="loading" :disabled="disabled" @click="load(true)">读取更多候选</a-button><small v-if="error" role="alert">{{ error }}</small></div></template>
