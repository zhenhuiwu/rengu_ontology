<script setup lang="ts">
import { computed, onScopeDispose, ref, shallowRef, watch } from 'vue';
import { currentApiContext } from '@/api/http';
import { drillMetric, type MetricDrillResult, type MetricDrillTarget } from '@/api/metricsQuery';
import AppPagination from '@/components/AppPagination.vue';
import ObjRef from '@/components/ObjRef.vue';
import OverlayShell from '@/components/layout/OverlayShell.vue';
import { useReadonly } from '@/composables/useReadonly';
import { useAuthStore } from '@/stores/auth';
import { formatTableValue } from '@/utils/dateTime';
import MetricDrillActions from './MetricDrillActions.vue';

const props = defineProps<{ target: MetricDrillTarget; title: string; readonly?: boolean }>();
const emit = defineEmits<{ close: []; refresh: [] }>();
const auth = useAuthStore();
const { readonly } = useReadonly();
const context = computed(() => JSON.stringify([currentApiContext(), auth.user?.code]));
const component = ref(''), page = ref(1), size = ref(20);
const result = shallowRef<MetricDrillResult>();
const components = shallowRef<MetricDrillResult['components']>([]);
const selected = ref<string[]>([]);
const loading = ref(false), issue = ref('');
let controller: AbortController | undefined;

const active = computed(() => component.value || result.value?.component || props.target.component);
const blockActions = computed(() => readonly.value || !!props.readonly || !!props.target.executionId || result.value?.historical === true);
const partOptions = computed(() => components.value.map(({ id, label }) => ({ value: id, label })));
const rowScope = computed(() => [props.target.row.date, ...Object.values(props.target.row.dimensions ?? {})]
  .map(value => formatTableValue(value) ?? '空值').filter(value => value !== '').join(' · '));
const selection = computed(() => blockActions.value || !result.value?.objectType ? undefined : {
  selectedRowKeys: selected.value,
  preserveSelectedRowKeys: true,
  onChange: (keys: (string | number)[]) => { selected.value = keys.map(String); },
  getCheckboxProps: () => ({ disabled: loading.value }),
});
const columns = computed(() => [
  { title: '对象', key: '__drill_object', dataIndex: 'title' },
  ...(result.value?.columns.map(column => ({ ...column, dataIndex: column.key })) ?? []),
]);
const actionQuery = computed(() => ({
  query: props.target.query, row: props.target.row, executionId: props.target.executionId, component: active.value,
}));

async function load() {
  controller?.abort();
  const request = new AbortController();
  controller = request;
  loading.value = true;
  issue.value = '';
  try {
    const response = await drillMetric({ ...props.target, component: active.value }, page.value, size.value, request.signal);
    if (request.signal.aborted) return;
    result.value = response;
    components.value = response.components;
    if (page.value !== response.page) page.value = response.page;
  } catch (error) {
    if (request.signal.aborted) return;
    result.value = undefined;
    selected.value = [];
    issue.value = error instanceof Error ? error.message : '下钻查询失败';
  } finally {
    if (controller === request) loading.value = false;
  }
}
function selectComponent(id: unknown) {
  if (typeof id !== 'string' || active.value === id) return;
  selected.value = [];
  result.value = undefined;
  page.value = 1;
  component.value = id;
}
function refresh() { void load(); emit('refresh'); }
watch([context, () => props.target], () => {
  controller?.abort();
  selected.value = [];
  result.value = undefined;
  components.value = [];
  component.value = '';
  page.value = 1;
}, { flush: 'sync' });
watch(size, () => { page.value = 1; }, { flush: 'sync' });
watch([context, () => props.target, component, page, size], () => void load(), { immediate: true });
onScopeDispose(() => controller?.abort());
</script>

<template>
  <OverlayShell :open="true" kind="drawer" :title="title" width="min(1060px, 100vw)" :z-index="1040" @close="emit('close')">
    <div class="metric-drill">
      <div v-if="partOptions.length > 1 || result" class="md-toolbar">
        <a-segmented v-if="partOptions.length > 1" :value="active" :options="partOptions" @update:value="selectComponent" />
        <span v-else>{{ partOptions[0]?.label }}</span>
        <span v-if="result" class="t-12 c-3 num">{{ [result.metricVersion, rowScope].filter(Boolean).join(' · ') }}</span>
      </div>
      <a-alert v-if="issue" type="error" :message="issue" show-icon>
        <template #action><a-button size="small" @click="load">重试</a-button></template>
      </a-alert>
      <a-spin v-else-if="!result && loading" class="md-spin" />
      <template v-else-if="result">
        <a-table size="small" row-key="id" :columns="columns" :data-source="result.items" :loading="loading"
          :row-selection="selection" :pagination="false" :scroll="{ x: 'max-content' }" :locale="{ emptyText: '没有贡献对象' }">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === '__drill_object'">
              <ObjRef v-if="!result.historical && result.objectType" :kind="result.objectType" :id="record.id">{{ record.title || record.id }}</ObjRef>
              <span v-else>{{ record.title || record.id }}</span>
            </template>
            <template v-else>{{ formatTableValue(record.values[column.key], column.type) ?? '—' }}</template>
          </template>
        </a-table>
        <AppPagination v-model:page="page" v-model:size="size" :total="result.total" :empty="false" unit="个贡献对象" />
        <MetricDrillActions v-if="result.objectType && result.component" :metric-id="target.metricId" :drill="actionQuery" :object-type="result.objectType"
          :ids="loading ? [] : selected" :readonly="blockActions" @refresh="refresh" />
      </template>
    </div>
  </OverlayShell>
</template>

<style scoped>
.metric-drill { display: grid; align-content: start; gap: 12px; min-width: 0; }
.md-toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; min-width: 0; }
.md-toolbar :deep(.ant-segmented) { max-width: 100%; overflow-x: auto; }
.md-toolbar > :last-child { margin-inline-start: auto; }
.md-spin { justify-self: center; margin-block: 20px; }
</style>
