<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { currentApiContext } from '@/api/http';
import * as api from '@/api/conditions';
const model = defineModel<string>('value', { required: true });
const props = defineProps<{ objectType?: string | null; disabled?: boolean }>();
const emit = defineEmits<{ selected: [row: api.BusinessCondition] }>();
const rows = ref<api.BusinessCondition[]>([]),
  cursor = ref<number | null>(null),
  query = ref(''),
  loading = ref(false),
  error = ref('');
let seq = 0,
  timer: ReturnType<typeof setTimeout> | undefined;
const selected = computed(() => {
  try {
    const data = JSON.parse(model.value);
    return data?.v === 2 &&
      typeof data.condition?.id === 'string' &&
      Number.isInteger(data.condition.version) &&
      data.condition.version > 0
      ? (data.condition as { id: string; version: number })
      : undefined;
  } catch {
    return undefined;
  }
});
const current = computed(() => rows.value.find((r) => r.id === selected.value?.id));
async function load(more = false) {
  const request = ++seq;
  rows.value = more ? rows.value : [];
  if (!props.objectType) {
    cursor.value = null;
    loading.value = false;
    error.value = '';
    return;
  }
  loading.value = true;
  error.value = '';
  try {
    const result = await api.list(query.value, more ? cursor.value || 0 : 0, props.objectType);
    if (request === seq) {
      rows.value = more ? [...rows.value, ...result.items] : result.items;
      cursor.value = result.nextAfter;
    }
  } catch (e) {
    if (request === seq) error.value = e instanceof Error ? e.message : '条件读取失败';
  } finally {
    if (request === seq) loading.value = false;
  }
}
function search(value: string) {
  query.value = value;
  clearTimeout(timer);
  timer = setTimeout(() => load(), 250);
}
function choose(id: string) {
  const row = rows.value.find((r) => r.id === id);
  if (!row || !row.publishedVersion || !row.enabled) return;
  model.value = JSON.stringify({ v: 2, condition: { id: row.id, version: row.publishedVersion } });
  emit('selected', row);
}
watch(
  () => JSON.stringify([props.objectType, currentApiContext()]),
  () => {
    clearTimeout(timer);
    query.value = '';
    cursor.value = null;
    void load();
  },
  { immediate: true },
);
onBeforeUnmount(() => {
  seq++;
  clearTimeout(timer);
});
</script>
<template>
  <div class="condition-reference">
    <a-select
      :value="selected?.id"
      show-search
      :filter-option="false"
      :loading="loading"
      :disabled="disabled || !objectType"
    :options="
        rows
          .filter((r) => r.publishedVersion)
          .map((r) => ({ value: r.id, label: r.inlineBinding===false ? `${r.name}（用于目标核验）` : r.name, disabled: !r.enabled || r.inlineBinding===false }))
      "
      placeholder="选择已发布业务条件"
      aria-label="选择已发布业务条件"
      @search="search"
      @change="choose"
    />
    <a-tag v-if="selected">固定版本 {{ selected.version }}</a-tag>
    <a-button
      v-if="current && selected && current.publishedVersion !== selected.version"
      :disabled="disabled"
      size="small"
      @click="choose(current.id)"
    >
      改用版本 {{ current.publishedVersion }}
    </a-button>
    <a-button
      v-if="cursor"
      :disabled="disabled"
      :loading="loading"
      type="link"
      size="small"
      @click="load(true)"
    >
      读取更多条件
    </a-button>
    <small v-if="error" role="alert">{{ error }}</small>
    <small v-if="!objectType">请先选择适用对象类型。</small>
  </div>
</template>
<style scoped>
.condition-reference {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  align-items: center;
}
.condition-reference > .ant-select {
  min-width: 220px;
  flex: 1;
}
.condition-reference small {
  width: 100%;
  color: var(--text-3);
}
</style>
