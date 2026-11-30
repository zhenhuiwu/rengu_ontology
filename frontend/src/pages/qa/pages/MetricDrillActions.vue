<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue';
import { currentApiContext } from '@/api/http';
import type { MetricDrillTarget } from '@/api/metricsQuery';
import { getMetricDrillActions, metricBatchTransport } from '@/api/workshopActions';
import WorkshopActions from './WorkshopActions.vue';

const props = defineProps<{
  metricId: string; drill: Omit<MetricDrillTarget, 'metricId'>; objectType: string; ids: string[]; readonly?: boolean;
}>();
const emit = defineEmits<{ refresh: [] }>();
const scope = computed(() => JSON.stringify([currentApiContext(), props.metricId, props.objectType]));
const key = computed(() => JSON.stringify([props.metricId, props.objectType, props.drill]));
const transport = computed(() => metricBatchTransport(props.metricId, props.drill));
const catalog = shallowRef<Awaited<ReturnType<typeof getMetricDrillActions>>>();
const form = ref<InstanceType<typeof WorkshopActions>>();
const error = ref('');
const attempt = ref(0);

watch([scope, () => props.readonly, attempt], async (_, __, onCleanup) => {
  catalog.value = undefined;
  error.value = '';
  if (props.readonly || !props.objectType) return;
  const request = new AbortController();
  onCleanup(() => request.abort());
  try {
    const result = await getMetricDrillActions(props.metricId, props.objectType, request.signal);
    if (!request.signal.aborted) catalog.value = result;
  } catch (cause) {
    if (!request.signal.aborted) error.value = cause instanceof Error ? cause.message : String(cause);
  }
}, { immediate: true });
</script>

<template>
  <template v-if="!readonly">
    <a-alert v-if="error" :message="error" type="warning" show-icon>
      <template #action><a-button size="small" @click="attempt++">重试</a-button></template>
    </a-alert>
    <a-space v-if="catalog?.actions.length" wrap>
      <a-button v-for="action in catalog.actions" :key="action.id" size="small"
        :disabled="!ids.length || !action.canExecute" @click="form?.open(action.id, ids)">
        {{ action.name }}
      </a-button>
    </a-space>
    <WorkshopActions v-if="catalog?.object" :key="key" ref="form" :page-id="key" :z-index="1060"
      :object-type="objectType" :object-name="catalog.object.name" :object-api="catalog.object.api"
      :primary-key="catalog.object.primaryKey" :objects="catalog.objects" :actions="catalog.actions"
      :transport="transport" @refresh="emit('refresh')" />
  </template>
</template>
