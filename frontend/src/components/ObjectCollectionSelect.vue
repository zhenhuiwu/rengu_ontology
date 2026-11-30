<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { apiClient } from '@/api/http';
import { definitionContext } from '@/api/definitionForms';

interface Choice { id: string; name: string; objectType: string; lockVersion: number }
const props = defineProps<{ objectType?: string; modelValue?: { id: string; version: number } | null; disabled?: boolean; placeholder?: string }>();
const emit = defineEmits<{ 'update:modelValue': [value: { id: string; version: number } | null] }>();
const api = apiClient('static');
const items = ref<Choice[]>([]), selected = ref<Choice>(), loading = ref(false), error = ref('');
const page = ref(1), total = ref(0), query = ref('');
let sequence = 0, timer: ReturnType<typeof setTimeout> | undefined;
const options = computed(() => [...new Map([...(selected.value ? [selected.value] : []), ...items.value].map(row => [row.id, { value: row.id, label: row.name }])).values()]);
async function load(next = 1) {
  const request = ++sequence, context = definitionContext();
  loading.value = true; error.value = '';
  try {
    const result = await api.get<{ items: Choice[]; total: number }>('/collections', {
      ...context.options, query: { ...context.options.query, objectType: props.objectType, kw: query.value, page: next, size: 20 },
    });
    if (request !== sequence || context.key !== definitionContext().key) return;
    items.value = next === 1 ? result.items : [...items.value, ...result.items]; total.value = result.total; page.value = next;
  } catch (cause) { if (request === sequence) error.value = cause instanceof Error ? cause.message : String(cause); }
  finally { if (request === sequence) loading.value = false; }
}
function search(text: string) { query.value = text; clearTimeout(timer); timer = setTimeout(() => load(), 250); }
function change(id?: string) {
  if (!id) { selected.value = undefined; emit('update:modelValue', null); return; }
  const item = items.value.find(row => row.id === id) ?? selected.value;
  if (item?.id === id) { selected.value = item; emit('update:modelValue', { id, version: item.lockVersion }); }
}
watch(() => [props.objectType, props.modelValue?.id, definitionContext().key], async () => {
  clearTimeout(timer); ++sequence; items.value = []; selected.value = undefined; query.value = ''; error.value = '';
  const id = props.modelValue?.id, context = definitionContext(), request = sequence;
  if (id) try {
    const result = await api.get<Choice>(`/collections/${encodeURIComponent(id)}`, context.options);
    if (request !== sequence || context.key !== definitionContext().key) return;
    selected.value = result;
    if (result.lockVersion !== props.modelValue?.version) error.value = '集合已修改，请重新选择';
  } catch (cause) { if (request === sequence) error.value = cause instanceof Error ? cause.message : String(cause); }
}, { immediate: true });
onBeforeUnmount(() => { ++sequence; clearTimeout(timer); });
</script>

<template>
  <div>
    <a-select :value="modelValue?.id" :disabled="disabled" :options="options" :loading="loading" allow-clear show-search :filter-option="false" :placeholder="placeholder ?? '全部对象'" class="ui-full"
      @dropdown-visible-change="(open: boolean) => open && load()" @search="search" @change="change"
      @popup-scroll="(event: Event) => { const el = event.target as HTMLElement; if (!loading && items.length < total && el.scrollTop + el.clientHeight >= el.scrollHeight - 24) load(page + 1); }" />
    <div v-if="error" role="alert" class="collection-error">{{ error }}</div>
  </div>
</template>

<style scoped>
.collection-error { margin-top: 6px; color: var(--error); font-size: var(--fs-12); }
</style>
