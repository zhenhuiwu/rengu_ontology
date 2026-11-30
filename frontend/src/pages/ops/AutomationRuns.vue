<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { listAutomationRuns, type AutomationRunSummary } from '@/api/automations';
import { apiClient, currentApiContext } from '@/api/http';
import AppPagination from '@/components/AppPagination.vue';
import StatusDot from '@/components/StatusDot.vue';
import { usePagedQuery } from '@/composables/usePagedQuery';
import { usePolling } from '@/composables/usePolling';
import AutomationDrawer from '@/pages/ontology/parts/AutomationDrawer.vue';
import { flowStates, flowTone } from '@/pages/ontology/parts/automationPlan';

const route = useRoute(), router = useRouter();
const live = apiClient('dynamic').isReal();
const scope = computed(() => JSON.stringify(currentApiContext()));
const selected = computed(() => typeof route.query.run === 'string' ? route.query.run : '');
const state = computed({
  get: () => {
    if (route.query.scope === 'all') return 'all';
    if (route.query.scope === 'confirm') return 'waiting_confirmation';
    return 'waiting_approval';
  },
  set: value => {
    const scopeParam = value === 'all' ? 'all' : value === 'waiting_confirmation' ? 'confirm' : undefined;
    void router.replace({ query: { ...route.query, scope: scopeParam, run: undefined, page: undefined } });
  },
});
const open = computed({
  get: () => !!selected.value,
  set: value => { if (!value) void router.replace({ query: { ...route.query, run: undefined } }); },
});
const pq = usePagedQuery({ defaultSize: 20, filters: [state] });
const page = pq.page, size = pq.size;
const rows = ref<AutomationRunSummary[]>([]), total = ref(0), loading = ref(false), error = ref('');
const columns = [
  { key: 'run', title: '运行编号', width: '150px' },
  { key: 'name', title: '流程', dataIndex: 'name' },
  { key: 'state', title: '状态', width: '160px' },
  { key: 'startedAt', title: '启动时间', dataIndex: 'startedAt', width: '180px' },
];
let request = 0, refreshing = false;

async function load(background = false) {
  if (!live || background && refreshing) return;
  const token = ++request, key = scope.value;
  refreshing = true;
  if (!background) {
    loading.value = true;
    rows.value = [];
    total.value = 0;
    error.value = '';
  }
  try {
    const result = await listAutomationRuns({
      page: page.value,
      size: size.value,
      ...(state.value === 'all'
        ? {}
        : state.value === 'waiting_confirmation'
          ? { state: 'waiting_confirmation' }
          : { state: state.value, assignedToMe: true }),
    });
    if (token !== request || key !== scope.value) return;
    rows.value = result.items;
    total.value = result.total;
    if (page.value !== result.page) page.value = result.page;
    error.value = '';
  } catch (cause) {
    if (token !== request || key !== scope.value) return;
    rows.value = [];
    total.value = 0;
    error.value = cause instanceof Error ? cause.message : String(cause);
  } finally {
    if (token === request) { loading.value = false; refreshing = false; }
  }
}
watch([scope, state, page, size], () => { void load(); }, { immediate: true });
usePolling(
  () => load(true),
  {
    intervalMs: 10_000,
    enabled: () => live,
    resetKey: () => `${scope.value}:${state.value}:${page.value}:${size.value}`,
  },
);
onScopeDispose(() => { request++; });
</script>

<template>
  <section class="panel saga-inbox" aria-label="流程运行">
    <div class="panel-head saga-inbox-head">
      <a-radio-group v-model:value="state" size="small" button-style="solid" aria-label="运行状态筛选">
        <a-radio-button value="waiting_approval">我的待审批</a-radio-button>
        <a-radio-button value="waiting_confirmation">待人工确认</a-radio-button>
        <a-radio-button value="all">全部运行</a-radio-button>
      </a-radio-group>
      <a-button size="small" :disabled="!live" :loading="loading" @click="load()">刷新</a-button>
    </div>
    <a-alert v-if="error || !live" type="error" show-icon :message="error || '流程运行接口尚未启用'" />
    <div v-else class="saga-table paged-scroll">
      <a-table :columns="columns" :data-source="rows" :loading="loading" row-key="id" size="middle"
        :pagination="false" :scroll="{ x: 560 }" :locale="{ emptyText: state === 'all' ? '暂无运行' : state === 'waiting_confirmation' ? '暂无待人工确认流程' : '暂无待审批流程' }">
        <template #bodyCell="{ column, record }">
          <router-link v-if="column.key === 'run'" class="num" :to="{ query: { ...route.query, run: record.id } }">
            {{ record.id }}
          </router-link>
          <StatusDot v-else-if="column.key === 'state'" :tone="flowTone(record.state)" :text="flowStates[record.state] ?? record.state" />
        </template>
      </a-table>
    </div>
    <div v-if="live" class="saga-pager">
      <AppPagination v-model:page="page" v-model:size="size" variant="full"
        :default-size="pq.defaultSize" :total="total" unit="次运行" :empty="false" />
    </div>
  </section>
  <AutomationDrawer v-if="selected && live" :key="`${scope}:${selected}`" v-model:open="open" :run-id="selected" />
</template>

<style scoped>
.saga-inbox { flex: 1; min-width: 0; min-height: 0; overflow: hidden; }
.saga-inbox-head { justify-content: space-between; }
.saga-inbox :deep(.ant-alert) { flex: none; margin: 16px; }
.saga-table { flex: 1; min-width: 0; min-height: 0; padding: 0 16px; }
.saga-pager { flex: none; padding: 6px 20px; border-top: 1px solid var(--divider-subtle); }
</style>
