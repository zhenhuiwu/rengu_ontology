<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { currentApiContext } from '@/api/http';
import { exploreSearch } from '@/api/qaObjects';

const props = defineProps<{ objectType?: string; value?: string | string[]; multiple?: boolean; disabled?: boolean; placeholder?: string; extraOptions?: Choice[] }>();
const emit = defineEmits<{ 'update:value': [value?: string | string[]] }>();
type Choice = { value: string; label: string };
const choices = ref<Choice[]>([]), selected = ref<Choice[]>([]);
const query = ref(''), page = ref(1), total = ref(0), loading = ref(false), error = ref('');
const options = computed(() => {
  const extras = (props.extraOptions ?? []).filter(item =>
    item.label.includes(query.value) || (Array.isArray(props.value) ? props.value.includes(item.value) : props.value === item.value));
  return [...new Map([...selected.value, ...extras, ...choices.value].map(option => [option.value, option])).values()];
});
const scope = computed(() => JSON.stringify([currentApiContext(), props.objectType]));
let controller: AbortController | undefined, timer: ReturnType<typeof setTimeout> | undefined;

function stop() {
  clearTimeout(timer);
  controller?.abort();
  loading.value = false;
}

async function load(next = 1) {
  if (!props.objectType || props.disabled) return;
  stop();
  const request = new AbortController();
  controller = request;
  loading.value = true; error.value = '';
  try {
    const result = await exploreSearch(props.objectType, { kw: query.value.trim(), page: next, size: 25, withFacets: false }, request.signal);
    if (request.signal.aborted) return;
    const rows = result.items.map(({ id, title }) => ({ value: id, label: title && title !== id ? `${title}（${id}）` : id }));
    choices.value = next === 1 ? rows : [...choices.value, ...rows];
    total.value = result.total; page.value = result.page;
    if (!result.bound) error.value = '引用对象未绑定数据';
  } catch (cause) {
    if (!request.signal.aborted) error.value = cause instanceof Error ? cause.message : '无法读取引用对象';
  } finally {
    if (!request.signal.aborted) loading.value = false;
  }
}

function search(text: string) {
  stop();
  query.value = text;
  choices.value = []; total.value = 0;
  timer = setTimeout(load, 220);
}

function toggle(open: boolean) {
  if (open) void load();
  else {
    stop();
    query.value = '';
  }
}

function more(event: Event) {
  const el = event.target as HTMLElement;
  if (!loading.value && choices.value.length < total.value && el.scrollTop + el.clientHeight >= el.scrollHeight - 24) {
    void load(page.value + 1);
  }
}

function change(value?: string | string[]) {
  const ids = Array.isArray(value) ? value : value ? [value] : [];
  selected.value = options.value.filter(choice => ids.includes(choice.value));
  emit('update:value', value);
}

watch(scope, () => {
  stop(); choices.value = []; selected.value = []; query.value = ''; total.value = 0; error.value = '';
}, { flush: 'sync' });
onBeforeUnmount(stop);
</script>

<template>
  <a-select :value="value" :mode="multiple ? 'multiple' : undefined" :disabled="disabled || !objectType"
    :options="options" :loading="loading" :filter-option="false" :search-value="query" show-search allow-clear
    :placeholder="placeholder ?? (objectType ? '选择引用对象' : '引用对象不可用')"
    :not-found-content="loading ? '正在读取…' : error || '没有匹配的对象'"
    @dropdown-visible-change="toggle" @search="search" @popup-scroll="more" @update:value="change" />
</template>
