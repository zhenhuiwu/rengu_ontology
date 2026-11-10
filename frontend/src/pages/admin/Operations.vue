<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import AppPagination from '@/components/AppPagination.vue';
import { currentApiContext, isApiError } from '@/api/http';
import {
  getOperationsSummary, getOperationsTasks, getOperationsHistory, recoverPeriodicTasks,
  type OperationsSummary, type OperationsTask, type OperationsSample, type OperationsProcess, type OperationsTiming, type OperationsQueue,
} from '@/api/operations';
import { useReadonly } from '@/composables/useReadonly';
import { useAdaptivePageSize, type PageSizeMode } from '@/composables/useAdaptivePageSize';
import { useConfirmStore } from '@/stores/confirm';
import { formatDateTime } from '@/utils/dateTime';

const route = useRoute(), router = useRouter();
const { readonly, reason } = useReadonly();
const context = () => JSON.stringify({ api: currentApiContext(), ver: route.query.ver, previewAs: route.query.previewAs });
const queryText = (key: string) => typeof route.query[key] === 'string' ? route.query[key] as string : '';
const explicitReadonly = computed(() => [route.query.ver, route.query.previewAs].flat().some(value => typeof value === 'string' && value.length > 0));
const setQuery = (patch: Record<string, string | undefined>) => router.replace({ query: { ...route.query, ...patch } });
const tab = computed(() => ['tasks', 'queues', 'processes', 'history'].includes(queryText('opsTab')) ? queryText('opsTab') : 'tasks');
const positive = (key: string, fallback: number) => {
  const text = queryText(key), value = /^\d+$/.test(text) ? Number(text) : NaN;
  return Number.isSafeInteger(value) && value > 0 ? value : fallback;
};
const page = computed({ get: () => positive('opsPage', 1), set: value => { void setQuery({ opsPage: value > 1 ? String(value) : undefined }); } });
const viewport = ref<HTMLElement>();
const explicitSize = computed(() => Math.min(positive('opsSize', 0), 100));
const { size, mode, ready } = useAdaptivePageSize({ container: viewport, rowHeight: 64, reserve: 56, min: 5, max: 50, initialSize: explicitSize.value || 10 });
watch(explicitSize, value => { mode.value = value || 'auto'; }, { immediate: true, flush: 'sync' });
async function changeMode(value?: PageSizeMode) {
  if (value === undefined || value === mode.value) return;
  try { await setQuery({ opsSize: typeof value === 'number' ? String(value) : undefined, opsPage: undefined }); }
  catch (error) { message.error(error instanceof Error ? error.message : '分页设置失败'); }
}
const queue = computed(() => queryText('opsQueue'));
const state = computed(() => queryText('opsState'));
const processId = computed(() => queryText('opsProcess'));
const queueHealthFilter = ref<'all' | 'attention'>('all');
const summary = ref<OperationsSummary | null>(null);
const tasks = ref<OperationsTask[]>([]), history = ref<OperationsSample[]>([]), total = ref(0);
const summaryError = ref(''), listError = ref(''), listObservedAt = ref('');
const loading = ref(!ready.value), refreshing = ref(false), autoRefresh = ref(true), recovering = ref(false);
const detail = ref<OperationsProcess | OperationsSample | null>(null);
const detailObservedAt = ref('');
const poolRows = computed(() => (['main', 'qa_readonly'] as const).flatMap(name => {
  const pool = detail.value?.pools[name];
  return pool ? [{ name, ...pool }] : [];
}));
const observedNumber = (value: number | null | undefined) => value == null || !Number.isFinite(value) ? '未观测' : value.toLocaleString('zh-CN', { maximumFractionDigits: 2 });
const p95Text = (row: OperationsTiming) => row.p95UpperMs === null ? '>60,000' : observedNumber(row.p95UpperMs);
const workerText = (row: Pick<OperationsQueue, 'workersObserved' | 'liveWorkers'>) => row.workersObserved === false || row.liveWorkers == null ? '心跳未观测' : `登记在线 ${observedNumber(row.liveWorkers)}`;
const queueSnapshot = computed(() => detail.value?.metrics.queueSnapshot);
const snapshotQueues = computed(() => queueSnapshot.value?.available ? queueSnapshot.value.queues ?? [] : []);
const queueSummary = computed(() => {
  const list = summary.value?.queues ?? [];
  let pending = 0, running = 0, due = 0, stalled = 0, failed = 0, succeeded = 0, attention = 0, errorQueues = 0;
  for (const item of list) {
    pending += item.pending || 0;
    running += item.running || 0;
    due += item.due || 0;
    stalled += item.stalled || 0;
    failed += item.failed || 0;
    succeeded += item.succeeded || 0;
    if ((item.health !== 'ok' && item.health !== 'idle') || item.failed > 0 || item.stalled > 0) attention++;
    if (item.health === 'no_worker' || item.health === 'stalled' || item.failed > 0) errorQueues++;
  }
  return { total: list.length, pending, running, due, stalled, failed, succeeded, attention, errorQueues };
});
const filteredQueues = computed(() => {
  const list = summary.value?.queues ?? [];
  return queueHealthFilter.value === 'attention'
    ? list.filter(item => (item.health !== 'ok' && item.health !== 'idle') || item.failed > 0 || item.stalled > 0)
    : list;
});
const taskStates = ['todo', 'doing', 'succeeded', 'failed', 'cancelled', 'aborting', 'aborted'];
const stateLabels: Record<string, string> = { todo: '等待', doing: '执行中', succeeded: '完成', failed: '失败', cancelled: '已取消', aborting: '取消中', aborted: '已终止' };
const healthLabels: Record<string, string> = { idle: '空闲', ok: '运行中', backlog: '有积压', no_worker: '未观测到在线进程', stalled: '处理停滞', unobserved: '心跳未观测' };
const healthTone = (health: string) => health === 'ok' || health === 'idle' ? 'c-2' : health === 'no_worker' || health === 'stalled' ? 'c-error' : 'c-warning';
const time = (value: string | null | undefined) => value ? formatDateTime(value) : '未观测';
const errorText = (error: unknown) => isApiError(error) ? `${error.message}（${error.code}${error.requestId ? ` · ${error.requestId}` : ''}）` : error instanceof Error ? error.message : '请求失败';
const canRecover = computed(() => !!summary.value?.canRecover && !readonly.value && !explicitReadonly.value && !summaryError.value && !refreshing.value && !recovering.value);
const queueOptions = computed(() => (summary.value?.queues ?? []).map(item => ({ value: item.queue, label: item.queue })));
const processOptions = computed(() => (summary.value?.processes ?? []).map(item => ({ value: item.id, label: `${item.kind} · ${item.id.slice(0, 8)}` })));
const requestKey = computed(() => JSON.stringify([context(), tab.value, page.value, size.value, queue.value, state.value, processId.value]));
let sequence = 0, disposed = false, loadedContext = '', activeKey = '';
let controller: AbortController | undefined, recoveryController: AbortController | undefined;
let timer: ReturnType<typeof setTimeout> | undefined;
function schedule() {
  clearTimeout(timer);
  if (!disposed && autoRefresh.value && !document.hidden) timer = setTimeout(() => { void refresh(true); }, 10000);
}
async function refresh(poll = false) {
  if (disposed || (!ready.value && tab.value !== 'processes' && tab.value !== 'queues') || (poll && document.hidden) || (recovering.value && loadedContext === context()) || (refreshing.value && activeKey === requestKey.value)) return;
  clearTimeout(timer);
  controller?.abort();
  controller = new AbortController();
  const signal = controller.signal, n = ++sequence, key = context(), view = tab.value;
  const current = () => !disposed && !signal.aborted && n === sequence && key === context();
  const changed = activeKey !== requestKey.value;
  activeKey = requestKey.value;
  if (loadedContext !== key) {
    loadedContext = key; summary.value = null; detail.value = null; summaryError.value = '';
    recoveryController?.abort(); recovering.value = false;
  }
  if (changed) { tasks.value = []; history.value = []; total.value = 0; listObservedAt.value = ''; listError.value = ''; detail.value = null; }
  loading.value = !poll && changed; refreshing.value = true;
  const summaryRequest = async () => {
    try {
      const result = await getOperationsSummary(signal);
      if (current()) { summary.value = result; summaryError.value = ''; }
    } catch (error) { if (current()) summaryError.value = errorText(error); }
  };
  const listRequest = async () => {
    if (view === 'processes' || view === 'queues') return;
    try {
      const result = view === 'history'
        ? await getOperationsHistory({ page: page.value, size: size.value, processId: processId.value || undefined }, signal)
        : await getOperationsTasks({ page: page.value, size: size.value, queue: queue.value || undefined, state: state.value || undefined }, signal);
      if (!current()) return;
      if (view === 'history') history.value = result.items as OperationsSample[];
      else tasks.value = result.items as OperationsTask[];
      total.value = result.total; listError.value = ''; listObservedAt.value = new Date().toISOString();
      if (result.page !== page.value) page.value = result.page;
    } catch (error) { if (current()) listError.value = errorText(error); }
  };
  await Promise.all([summaryRequest(), listRequest()]);
  if (current()) { loading.value = false; refreshing.value = false; schedule(); }
}
watch([requestKey, ready], () => { void refresh(); }, { immediate: true });
watch(autoRefresh, schedule);
function onVisibility() {
  clearTimeout(timer);
  if (!document.hidden && autoRefresh.value) void refresh(true);
}
document.addEventListener('visibilitychange', onVisibility);
onScopeDispose(() => {
  disposed = true; ++sequence; clearTimeout(timer); controller?.abort(); recoveryController?.abort();
  document.removeEventListener('visibilitychange', onVisibility);
});
async function recover() {
  if (!canRecover.value) return;
  const key = context();
  const accepted = await useConfirmStore().ask({
    title: '恢复周期调度', target: '平台周期任务', okText: '确认恢复',
    impact: '仅收拢已失联的周期调度记录，交由正常调度重新接续。结果未知的业务执行须按原运行核对，业务事件与动作不会在此重放。',
  });
  if (!accepted || disposed || key !== context() || !canRecover.value) return;
  clearTimeout(timer); recovering.value = true;
  recoveryController = new AbortController();
  try {
    const result = await recoverPeriodicTasks(recoveryController.signal);
    if (!disposed && key === context()) message.success(`已收拢 ${result.retired} 条周期调度记录`);
  } catch (error) {
    if (!disposed && key === context() && !recoveryController.signal.aborted) message.error(errorText(error));
  } finally {
    if (!disposed && key === context()) { recovering.value = false; await refresh(); }
  }
}
function changeTab(value: string | number) { void setQuery({ opsTab: value === 'tasks' ? undefined : String(value), opsPage: undefined }); }
function filter(key: string, value: string | undefined) { void setQuery({ [key]: value, opsPage: undefined }); }
function openQueueTasks(targetQueue: string) { void setQuery({ opsTab: undefined, opsQueue: targetQueue || undefined, opsPage: undefined }); }
function showDetail(record: OperationsProcess | OperationsSample) {
  detail.value = record;
  detailObservedAt.value = 'observedAt' in record ? record.observedAt : summary.value?.observedAt ?? '';
}
function fitColumns<T extends { width?: number | string }>(cols: readonly T[]): T[] {
  const weights = cols.map(col => (typeof col.width === 'number' && col.width > 0 ? col.width : 160));
  const sum = weights.reduce((total, item) => total + item, 0) || 1;
  let used = 0;
  return cols.map((col, index) => {
    const pct = index === cols.length - 1 ? Math.round((100 - used) * 10) / 10 : Math.round((weights[index] / sum) * 1000) / 10;
    used += pct;
    return { ...col, width: `${pct}%` };
  });
}
const taskColumns = fitColumns([
  { title: '任务 / 编号', key: 'task', width: 250 }, { title: '队列', key: 'queue', width: 165 },
  { title: '状态', key: 'state', width: 80 }, { title: '计划时间', key: 'scheduledAt', width: 165 },
  { title: '开始 / 完成', key: 'execution', width: 165 }, { title: '尝试 / 工作进程', key: 'attempts', width: 145 },
]);
const queueColumns = fitColumns([
  { title: '队列', key: 'queue', width: 184 }, { title: '健康状态', key: 'health', width: 140 },
  { title: '待处理', key: 'pending', width: 82 }, { title: '运行', key: 'running', width: 64 },
  { title: '到期', key: 'due', width: 64 }, { title: '停滞', key: 'stalled', width: 64 },
  { title: '24h 失败', key: 'failed', width: 102 }, { title: '24h 完成', key: 'succeeded', width: 102 },
  { title: '在线进程', key: 'workers', width: 106 }, { title: '最久等待', key: 'oldestPendingSeconds', width: 92 },
  { title: '操作', key: 'op', width: 92 },
]);
const processColumns = fitColumns([
  { title: '进程', key: 'process', width: 220 }, { title: '队列 / 并发', key: 'queues', width: 250 },
  { title: '在线观测', key: 'live', width: 96 }, { title: '最近心跳', key: 'heartbeatAt', width: 165 },
  { title: '启动 / 停止', key: 'lifecycle', width: 165 }, { title: '详情', key: 'detail', width: 80 },
]);
const historyColumns = fitColumns([
  { title: '采样时间', key: 'observedAt', width: 180 }, { title: '进程', key: 'processId', width: 310 },
  { title: '类型', dataIndex: 'kind', key: 'kind', width: 140 }, { title: '采样编号', dataIndex: 'id', key: 'id', width: 100 },
  { title: '详情', key: 'detail', width: 100 },
]);
const timingColumns = fitColumns([
  { title: '名称', dataIndex: 'name', key: 'name', width: 240 },
  { title: '次数', dataIndex: 'count', key: 'count', width: 75 },
  { title: '错误', dataIndex: 'errors', key: 'errors', width: 75 },
  { title: '均值 ms', key: 'meanMs', width: 90 },
  { title: 'P95 上界 ms', key: 'p95UpperMs', width: 105 },
  { title: '最大 ms', key: 'maxMs', width: 90 },
]);
const httpColumns = fitColumns([
  { title: '名称', dataIndex: 'name', key: 'name', width: 220 },
  { title: '次数', dataIndex: 'count', key: 'count', width: 70 },
  { title: '错误', dataIndex: 'errors', key: 'errors', width: 70 },
  { title: '均值 ms', key: 'meanMs', width: 85 },
  { title: 'P95 上界 ms', key: 'p95UpperMs', width: 100 },
  { title: '最大 ms', key: 'maxMs', width: 85 },
  { title: '首字节均值 ms', key: 'meanFirstByteMs', width: 115 },
  { title: 'DB 次数', key: 'dbQueries', width: 85 },
  { title: 'DB 总耗时 ms', key: 'dbMs', width: 115 },
]);
const poolColumns = fitColumns([
  { title: '连接池', dataIndex: 'name', key: 'name', width: 170 },
  { title: '初始化', key: 'initialized', width: 100 }, { title: '使用中', key: 'checkedOut', width: 100 },
  { title: '配置容量', dataIndex: 'capacity', key: 'capacity', width: 100 },
  { title: '常驻 / 溢出', key: 'sizes', width: 130 },
  { title: '等待超时（秒）', dataIndex: 'timeoutSeconds', key: 'timeoutSeconds', width: 140 },
]);
const queueSnapshotColumns = fitColumns([
  { title: '队列', dataIndex: 'queue', key: 'queue', width: 180 },
  { title: '待处理', key: 'pending', width: 75 }, { title: '运行', key: 'running', width: 75 },
  { title: '到期', key: 'due', width: 75 }, { title: '停滞', key: 'stalled', width: 75 },
  { title: '失败（24h）', key: 'failed', width: 105 }, { title: '完成（24h）', key: 'succeeded', width: 105 },
  { title: '最久等待（秒）', key: 'oldestPendingSeconds', width: 115 },
  { title: '最近终态时间', key: 'lastCompletedAt', width: 165 },
]);
</script>

<template>
  <section class="panel operations" aria-label="运行与监控">
    <div class="operations-toolbar">
      <div class="operations-observation">
        <span class="t-20 fw-600 c-1">运行状态</span>
        <span class="t-12 c-3">采样于 {{ time(summary?.observedAt) }} · 北京时间</span>
      </div>
      <div class="operations-tools">
        <a-checkbox v-model:checked="autoRefresh">每 10 秒刷新</a-checkbox>
        <a-button :loading="refreshing" :disabled="recovering" @click="refresh()">刷新</a-button>
        <a-tooltip :title="reason || (explicitReadonly ? '链接指定版本或身份预览，只读' : summaryError ? '先刷新确认当前状态' : '需系统配置管理权限')">
          <a-button :disabled="!canRecover" :loading="recovering" @click="recover">恢复周期调度</a-button>
        </a-tooltip>
      </div>
    </div>
    <a-alert v-if="summaryError" type="error" show-icon message="平台状态刷新失败" :description="summaryError" />
    <a-alert v-if="summary && (!summary.schemaReady || summary.degraded.length)" type="warning" show-icon message="监控处于降级状态">
      <template #description>
        <div v-if="!summary.schemaReady">运行监控结构尚未就绪，部分状态未观测。</div>
        <div v-for="issue in summary.degraded" :key="issue.code">
          {{ issue.message }} <span class="t-12 c-3">{{ issue.code }}</span>
        </div>
      </template>
    </a-alert>
    <div v-if="summary" class="operations-context t-12 c-2">
      当前工作空间 {{ summary.currentWorkspace.name }} · {{ summary.currentWorkspace.workersPaused ? '后台任务已暂停' : '后台任务未暂停' }}
      <span class="c-3">队列与进程为平台范围观测</span>
    </div>
    <div v-if="!summary && !summaryError" class="operations-unobserved c-3">
      <a-spin size="small" /> 正在读取平台观测…
    </div>
    <div v-else-if="!summary" class="operations-unobserved c-3">尚无可用观测</div>
    <div v-if="summary" class="operations-queue-bar" :class="{ 'operations-stale': !!summaryError }">
      <div v-if="summary.queues.length" class="operations-queue-stats">
        <div class="operations-stat">
          <span class="t-12 c-3">队列</span>
          <span class="t-14 fw-600 num c-1">{{ queueSummary.total }}</span>
          <span v-if="queueSummary.attention" class="t-12" :class="queueSummary.errorQueues ? 'c-error' : 'c-warning'">需关注 {{ queueSummary.attention }}</span>
          <span v-else class="t-12 c-2">正常</span>
        </div>
        <div class="operations-stat">
          <span class="t-12 c-3">待处理</span>
          <span class="t-14 fw-600 num c-1">{{ observedNumber(queueSummary.pending) }}</span>
        </div>
        <div class="operations-stat">
          <span class="t-12 c-3">运行</span>
          <span class="t-14 fw-600 num c-1">{{ observedNumber(queueSummary.running) }}</span>
        </div>
        <div class="operations-stat">
          <span class="t-12 c-3">到期</span>
          <span class="t-14 fw-600 num c-1">{{ observedNumber(queueSummary.due) }}</span>
        </div>
        <div class="operations-stat">
          <span class="t-12 c-3">停滞</span>
          <span class="t-14 fw-600 num" :class="queueSummary.stalled ? 'c-warning' : 'c-2'">{{ observedNumber(queueSummary.stalled) }}</span>
        </div>
        <div class="operations-stat">
          <span class="t-12 c-3">失败（24h）</span>
          <span class="t-14 fw-600 num" :class="queueSummary.failed ? 'c-error' : 'c-2'">{{ observedNumber(queueSummary.failed) }}</span>
        </div>
        <div class="operations-stat">
          <span class="t-12 c-3">完成（24h）</span>
          <span class="t-14 fw-600 num c-2">{{ observedNumber(queueSummary.succeeded) }}</span>
        </div>
      </div>
      <div v-else class="t-12 c-3">尚无队列观测</div>
      <div v-if="tab !== 'queues' && summary.queues.length" class="operations-queue-actions">
        <button type="button" class="ui-text-btn t-12" @click="changeTab('queues')">查看全部队列明细</button>
      </div>
    </div>
    <div class="operations-list">
      <div class="operations-list-head">
        <a-tabs :active-key="tab" class="operations-tabs" @change="changeTab">
          <a-tab-pane key="tasks" tab="队列任务" />
          <a-tab-pane key="queues" tab="队列健康" />
          <a-tab-pane key="processes" tab="进程与连接池" />
          <a-tab-pane key="history" tab="监控历史" />
        </a-tabs>
        <div class="operations-filters">
          <template v-if="tab === 'tasks'">
            <a-select :value="queue || undefined" allow-clear placeholder="全部队列" aria-label="任务队列"
              :options="queueOptions" @change="(value: string | undefined) => filter('opsQueue', value)" />
            <a-select :value="state || undefined" allow-clear placeholder="全部状态" aria-label="任务状态"
              :options="taskStates.map(value => ({ value, label: stateLabels[value] }))" @change="(value: string | undefined) => filter('opsState', value)" />
          </template>
          <a-select v-else-if="tab === 'queues'" v-model:value="queueHealthFilter" aria-label="队列状态筛选"
            :options="[{ value: 'all', label: '全部队列' }, { value: 'attention', label: '仅异常或关注队列' }]" />
          <a-select v-else-if="tab === 'history'" :value="processId || undefined" allow-clear show-search option-filter-prop="label"
            placeholder="全部进程" aria-label="历史进程" :options="processOptions" @change="(value: string | undefined) => filter('opsProcess', value)" />
        </div>
      </div>
      <a-alert v-if="listError" type="error" show-icon
        :message="`列表刷新失败${listObservedAt ? `，保留 ${time(listObservedAt)} 读取的记录` : ''}`" :description="listError" />
      <div ref="viewport" class="operations-table paged-scroll">
        <a-table v-if="tab === 'tasks'" :columns="taskColumns" :data-source="tasks" :loading="loading" :pagination="false"
          row-key="id" size="middle" table-layout="fixed" :locale="{ emptyText: listError ? '任务记录未读取成功' : '当前筛选下暂无任务' }">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'task'">
              <div class="operations-ellipsis" :title="record.task">{{ record.task }}</div>
              <div class="t-12 c-3 num">#{{ record.id }}</div>
            </template>
            <div v-else-if="column.key === 'queue'" class="operations-ellipsis" :title="record.queue">{{ record.queue }}</div>
            <template v-else-if="column.key === 'state'">
              <span :class="record.state === 'failed' ? 'c-error' : 'c-2'">{{ stateLabels[record.state] || record.state }}</span>
            </template>
            <span v-else-if="column.key === 'scheduledAt'" class="t-12 num">{{ time(record.scheduledAt) }}</span>
            <template v-else-if="column.key === 'execution'">
              <div class="t-12 num">{{ time(record.startedAt) }}</div>
              <div class="t-12 c-3 num">{{ time(record.finishedAt) }}</div>
            </template>
            <div v-else-if="column.key === 'attempts'" class="operations-ellipsis num" :title="`${record.attempts} / ${record.workerId ?? '未分配'}`">{{ record.attempts }} / {{ record.workerId ?? '未分配' }}</div>
          </template>
        </a-table>
        <a-table v-else-if="tab === 'queues'" :columns="queueColumns" :data-source="filteredQueues"
          :loading="!summary && refreshing" :pagination="false" row-key="queue" size="middle" table-layout="fixed"
          :locale="{ emptyText: summaryError ? '队列状态未读取成功' : '当前筛选下暂无队列' }">
          <template #bodyCell="{ column, record }">
            <div v-if="column.key === 'queue'" class="operations-ellipsis fw-600 c-1" :title="record.queue">{{ record.queue }}</div>
            <span v-else-if="column.key === 'health'" class="t-12" :class="healthTone(record.health)">{{ healthLabels[record.health] || '未观测' }}</span>
            <span v-else-if="column.key === 'workers'" class="t-12 c-3">{{ workerText(record) }}</span>
            <span v-else-if="column.key === 'oldestPendingSeconds'" class="t-12 num c-3">{{ record.oldestPendingSeconds == null ? '未观测' : `${observedNumber(record.oldestPendingSeconds)} 秒` }}</span>
            <button v-else-if="column.key === 'op'" type="button" class="ui-text-btn" @click="openQueueTasks(record.queue)">查看任务</button>
            <span v-else class="num" :class="column.key === 'failed' && record.failed ? 'c-error' : ''">{{ observedNumber(record[column.key]) }}</span>
          </template>
        </a-table>
        <a-table v-else-if="tab === 'processes'" :columns="processColumns" :data-source="summary?.processes ?? []"
          :loading="!summary && refreshing" :pagination="false" row-key="id" size="middle" table-layout="fixed"
          :locale="{ emptyText: summaryError ? '进程状态未读取成功' : '尚无进程心跳' }">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'process'">
              <div>{{ record.kind }}</div>
              <div class="t-12 c-3 operations-ellipsis" :title="record.id">{{ record.id }}</div>
            </template>
            <template v-else-if="column.key === 'queues'">
              <div class="operations-ellipsis" :title="record.queues.join('、')">{{ record.queues.join('、') || '—' }}</div>
              <div class="t-12 c-3">并发 {{ record.concurrency }}</div>
            </template>
            <template v-else-if="column.key === 'live'">
              <span :class="record.live ? 'c-2' : 'c-warning'">{{ record.live ? '心跳有效' : record.heartbeatAt ? '已离线' : '未观测' }}</span>
            </template>
            <span v-else-if="column.key === 'heartbeatAt'" class="t-12 num">{{ time(record.heartbeatAt) }}</span>
            <template v-else-if="column.key === 'lifecycle'">
              <div class="t-12 num">{{ time(record.startedAt) }}</div>
              <div class="t-12 c-3 num">{{ record.stoppedAt ? time(record.stoppedAt) : '未报告停止' }}</div>
            </template>
            <a-button v-else-if="column.key === 'detail'" type="link" size="small" @click="showDetail(record)">指标</a-button>
          </template>
        </a-table>
        <a-table v-else :columns="historyColumns" :data-source="history" :loading="loading" :pagination="false"
          row-key="id" size="middle" table-layout="fixed" :locale="{ emptyText: listError ? '历史采样未读取成功' : '暂无历史采样' }">
          <template #bodyCell="{ column, record }">
            <span v-if="column.key === 'observedAt'" class="t-12 num">{{ time(record.observedAt) }}</span>
            <div v-else-if="column.key === 'processId'" class="operations-ellipsis" :title="record.processId">{{ record.processId }}</div>
            <a-button v-else-if="column.key === 'detail'" type="link" size="small" @click="showDetail(record)">查看采样</a-button>
          </template>
        </a-table>
      </div>
      <div v-if="tab === 'tasks' || tab === 'history'" class="operations-pagination">
        <AppPagination v-model:page="page" :size="size" :mode="mode" :total="total" :empty="false"
          @update:size="changeMode" @update:mode="changeMode" />
      </div>
      <div v-else-if="tab === 'queues'" class="operations-pagination t-12 c-3">
        平台队列共 {{ summary?.queues.length ?? 0 }} 个，采样于 {{ time(summary?.observedAt) }}；点击“查看任务”可按队列筛选。
      </div>
      <div v-else class="operations-pagination t-12 c-3">进程存活按最近心跳判断，采样于 {{ time(summary?.observedAt) }}。</div>
    </div>
    <a-drawer :open="!!detail" title="运行观测详情" width="min(1040px, 100vw)" @close="detail = null">
      <template v-if="detail">
        <a-descriptions :column="1" bordered size="small">
          <a-descriptions-item label="类型">{{ detail.kind }}</a-descriptions-item>
          <a-descriptions-item label="进程">{{ 'processId' in detail ? detail.processId : detail.id }}</a-descriptions-item>
          <a-descriptions-item label="采样时间">{{ time(detailObservedAt) }}</a-descriptions-item>
        </a-descriptions>
        <a-tabs default-active-key="metrics" class="operations-detail-tabs">
        <a-tab-pane key="queue" tab="队列快照">
        <div class="operations-detail-section">
          <span class="t-14 fw-600 c-1">分钟队列快照</span>
          <template v-if="queueSnapshot">
            <div class="t-12 c-3">观测于 {{ time(queueSnapshot.observedAt) }} · 失败与完成任务按最近 {{ queueSnapshot.countWindowHours }} 小时去重计数，其余为当时值。</div>
            <a-alert v-if="!queueSnapshot.available" type="warning" show-icon message="该分钟队列状态未观测"
              :description="queueSnapshot.code || '队列观测暂不可用'" />
            <a-table v-else :columns="queueSnapshotColumns" :data-source="snapshotQueues" row-key="queue" :pagination="false"
              size="small" table-layout="fixed" :locale="{ emptyText: '该分钟暂无队列记录' }">
              <template #bodyCell="{ column, record }">
                <div v-if="column.key === 'queue'" class="operations-ellipsis" :title="record.queue">{{ record.queue }}</div>
                <span v-else-if="column.key === 'lastCompletedAt'" class="t-12 num">{{ time(record.lastCompletedAt) }}</span>
                <span v-else class="num" :class="column.key === 'failed' && record.failed ? 'c-error' : ''">{{ observedNumber(record[column.key]) }}</span>
              </template>
            </a-table>
          </template>
          <div v-else class="t-12 c-3">该进程采样未包含队列观测。</div>
        </div>
        </a-tab-pane>
        <a-tab-pane key="metrics" tab="请求与数据库">
        <div class="operations-detail-section">
          <span class="t-14 fw-600 c-1">请求与数据库耗时</span>
          <div class="t-12 c-3">
            采样窗口 {{ observedNumber(detail.metrics.windowSeconds) }} 秒 · 进程运行 {{ observedNumber(detail.metrics.uptimeSeconds) }} 秒
            · 处理中请求 {{ observedNumber(detail.metrics.inFlight) }}
          </div>
          <div class="t-12 c-3">P95 上界使用固定延迟桶估算，超过 60 秒显示 &gt;60,000。各指标仅覆盖当前进程采样窗口。</div>
          <span class="t-14 fw-600 c-1">HTTP 请求</span>
          <a-table :columns="httpColumns" :data-source="detail.metrics.http ?? []" row-key="name" :pagination="false"
            size="small" table-layout="fixed" :locale="{ emptyText: '该采样没有 HTTP 耗时观测' }">
            <template #bodyCell="{ column, record }">
              <span v-if="column.key === 'name'" class="operations-metric-name">{{ record.name }}</span>
              <span v-else-if="column.key === 'p95UpperMs'" class="num">{{ p95Text(record) }}</span>
              <span v-else class="num" :class="column.key === 'errors' && record.errors ? 'c-error' : ''">{{ observedNumber(record[column.key]) }}</span>
            </template>
          </a-table>
          <span class="t-14 fw-600 c-1">数据库查询</span>
          <a-table :columns="timingColumns" :data-source="detail.metrics.db ?? []" row-key="name" :pagination="false"
            size="small" table-layout="fixed" :locale="{ emptyText: '该采样没有数据库耗时观测' }">
            <template #bodyCell="{ column, record }">
              <span v-if="column.key === 'name'" class="operations-metric-name">{{ record.name }}</span>
              <span v-else-if="column.key === 'p95UpperMs'" class="num">{{ p95Text(record) }}</span>
              <span v-else class="num" :class="column.key === 'errors' && record.errors ? 'c-error' : ''">{{ observedNumber(record[column.key]) }}</span>
            </template>
          </a-table>
        </div>
        </a-tab-pane>
        <a-tab-pane key="pools" tab="连接池">
        <div class="operations-detail-section">
          <span class="t-14 fw-600 c-1">连接池观测</span>
          <a-table :columns="poolColumns" :data-source="poolRows" row-key="name" :pagination="false" size="small"
            table-layout="fixed" :locale="{ emptyText: '该采样没有连接池观测' }">
            <template #bodyCell="{ column, record }">
              <span v-if="column.key === 'initialized'" :class="record.initialized ? 'c-2' : 'c-warning'">{{ record.initialized ? '已初始化' : '未初始化' }}</span>
              <span v-else-if="column.key === 'checkedOut'" class="num">{{ record.initialized ? observedNumber(record.checkedOut) : '未初始化' }}</span>
              <span v-else-if="column.key === 'sizes'" class="num">{{ record.poolSize }} / {{ record.maxOverflow }}</span>
            </template>
          </a-table>
          <div v-if="detail.pools.queue" class="t-12 c-3">队列连接池配置上限 {{ observedNumber(detail.pools.queue.maxSize) }}</div>
        </div>
        </a-tab-pane>
        </a-tabs>
      </template>
    </a-drawer>
  </section>
</template>

<style scoped>
.operations { display: flex; flex-direction: column; flex: 1; min-width: 0; min-height: 0; gap: 20px; padding: 24px; }
.operations-toolbar, .operations-observation, .operations-tools, .operations-context, .operations-list-head, .operations-filters { display: flex; align-items: center; gap: 8px 16px; }
.operations-toolbar, .operations-list-head { justify-content: space-between; flex: none; flex-wrap: wrap; }
.operations-observation { align-items: flex-start; flex-direction: column; gap: 4px; }
.operations-tools { flex-wrap: wrap; }
.operations-context { flex: none; flex-wrap: wrap; }
.operations-unobserved { padding: 16px; display: flex; gap: 8px; align-items: center; }
.operations-queue-bar { flex: none; display: flex; flex-direction: column; gap: 12px; padding: 20px 0; border-top: var(--border); border-bottom: var(--border); }
.operations-queue-stats { display: grid; grid-template-columns: repeat(7,minmax(0,1fr)); gap: 16px; min-width: 0; }
.operations-stat { display: flex; flex-direction: column; gap: 8px; padding: 0 20px; border-right:var(--border); }
.operations-stat:first-child { padding-left:0; }.operations-stat:last-child { border-right:0; }
.operations-stat > .num { font-size:24px; line-height:1.2; font-weight:500; }
.operations-queue-actions { display: flex; justify-content:flex-end; align-items: center; gap: 12px; flex: none; }
.operations-stale { opacity: .7; }
.operations-list { display: flex; flex-direction: column; flex: 1; min-height: 0; min-width: 0; }
.operations-list-head { gap: 4px 16px; }
.operations-tabs { flex: 1; min-width: 0; }
.operations-list-head :deep(.ant-tabs-nav) { margin-bottom: 8px; }
.operations-filters { flex-wrap: wrap; padding-bottom: 8px; }
.operations-filters :deep(.ant-select) { width: 180px; }
.operations-table { min-width: 0; }
.operations-table :deep(.ant-table-tbody > tr > td) { height: 64px; }
.operations-pagination { flex: none; min-height: 40px; padding-top: 8px; }
.operations-ellipsis { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.operations-detail-tabs { margin-top:24px; }
.operations-detail-section { display: flex; flex-direction: column; gap: 16px; }
.operations-metric-name { overflow-wrap: anywhere; }
@media (max-width: 1200px) { .operations-toolbar { align-items: flex-start; } }
@media (max-width: 1100px) { .operations-queue-stats { grid-template-columns:repeat(4,minmax(0,1fr)); row-gap:24px; } }
@media (max-width: 760px) { .operations { padding: 12px; } .operations-filters :deep(.ant-select) { width: 150px; } }
</style>
