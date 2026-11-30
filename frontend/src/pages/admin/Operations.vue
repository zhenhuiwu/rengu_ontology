<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import AppPagination from '@/components/AppPagination.vue';
import OperationsChangeTimeline from './OperationsChangeTimeline.vue';
import { currentApiContext, isApiError } from '@/api/http';
import {
  getOperationsSummary, getOperationsTasks, getOperationsHistory, getOperationsChanges, recoverPeriodicTasks, type OperationsChange,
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
const tab = computed(() => ['tasks', 'queues', 'processes', 'history', 'changes'].includes(queryText('opsTab')) ? queryText('opsTab') : 'tasks');
const positive = (key: string, fallback: number) => {
  const text = queryText(key), value = /^\d+$/.test(text) ? Number(text) : NaN;
  return Number.isSafeInteger(value) && value > 0 ? value : fallback;
};
const page = computed({ get: () => positive('opsPage', 1), set: value => { void setQuery({ opsPage: value > 1 ? String(value) : undefined }); } });
const viewport = ref<HTMLElement>();
const explicitSize = computed(() => Math.min(positive('opsSize', 0), 100));
const { size, mode, ready } = useAdaptivePageSize({ container: viewport, rowHeight: 64, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 50, initialSize: explicitSize.value || 10 });
watch(explicitSize, value => { mode.value = value || 'auto'; }, { immediate: true, flush: 'sync' });
async function changeMode(value?: PageSizeMode) {
  if (value === undefined || value === mode.value) return;
  try { await setQuery({ opsSize: typeof value === 'number' ? String(value) : undefined, opsPage: undefined }); }
  catch (error) { message.error(error instanceof Error ? error.message : '分页设置失败'); }
}
const queue = computed(() => queryText('opsQueue'));
const state = computed(() => queryText('opsState'));
const processId = computed(() => queryText('opsProcess'));
const objectType = computed(() => queryText('opsObject'));
const objectSearch = ref(objectType.value);
const objectOptions = ref<string[]>([]);
watch(objectType, code => { objectSearch.value = code; });
const queueHealthFilter = ref<'all' | 'attention'>('all');
const summary = ref<OperationsSummary | null>(null);
const tasks = ref<OperationsTask[]>([]), history = ref<OperationsSample[]>([]), total = ref(0);
const changes = ref<OperationsChange[]>([]);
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
watch([queueHealthFilter, size], () => { if (['queues', 'processes'].includes(tab.value) && page.value > 1) page.value = 1; });
const taskStates = ['todo', 'doing', 'succeeded', 'failed', 'cancelled', 'aborting', 'aborted'];
const stateLabels: Record<string, string> = { todo: '等待', doing: '执行中', succeeded: '完成', failed: '失败', cancelled: '已取消', aborting: '取消中', aborted: '已终止' };
const healthLabels: Record<string, string> = { idle: '空闲', ok: '运行中', backlog: '有积压', no_worker: '未观测到在线进程', stalled: '处理停滞', unobserved: '心跳未观测' };
const healthTone = (health: string) => health === 'ok' || health === 'idle' ? 'c-2' : health === 'no_worker' || health === 'stalled' ? 'c-error' : 'c-warning';
const time = (value: string | null | undefined) => value ? formatDateTime(value) : '未观测';
const errorText = (error: unknown) => isApiError(error) ? `${error.message}（${error.code}${error.requestId ? ` · ${error.requestId}` : ''}）` : error instanceof Error ? error.message : '请求失败';
const canRecover = computed(() => !!summary.value?.canRecover && !readonly.value && !explicitReadonly.value && !summaryError.value && !refreshing.value && !recovering.value);
const queueOptions = computed(() => (summary.value?.queues ?? []).map(item => ({ value: item.queue, label: item.queue })));
const processOptions = computed(() => (summary.value?.processes ?? []).map(item => ({ value: item.id, label: `${item.kind} · ${item.id.slice(0, 8)}` })));
const requestKey = computed(() => JSON.stringify([context(), tab.value, page.value, size.value, queue.value, state.value, processId.value, objectType.value]));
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
    objectOptions.value = []; objectSearch.value = objectType.value;
    recoveryController?.abort(); recovering.value = false;
  }
  if (changed) { tasks.value = []; history.value = []; changes.value = []; total.value = 0; listObservedAt.value = ''; listError.value = ''; detail.value = null; }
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
      const result = view === 'changes'
        ? await getOperationsChanges({ page: page.value, size: size.value, objectType: objectType.value || undefined }, signal)
        : view === 'history'
        ? await getOperationsHistory({ page: page.value, size: size.value, processId: processId.value || undefined }, signal)
        : await getOperationsTasks({ page: page.value, size: size.value, queue: queue.value || undefined, state: state.value || undefined }, signal);
      if (!current()) return;
      if (view === 'changes') {
        changes.value = result.items as OperationsChange[];
        objectOptions.value = 'objectTypes' in result ? result.objectTypes : [...new Set(changes.value.map(row => row.objectType))].sort();
      } else if (view === 'history') history.value = result.items as OperationsSample[];
      else tasks.value = result.items as OperationsTask[];
      total.value = result.total; listError.value = ''; listObservedAt.value = new Date().toISOString();
      if (result.page !== page.value) page.value = result.page;
    } catch (error) { if (current()) listError.value = errorText(error); }
  };
  await Promise.all([summaryRequest(), listRequest()]);
  if (current()) { loading.value = false; refreshing.value = false; schedule(); }
}
watch(() => currentApiContext().ontologyId, () => {
  if (tab.value === 'changes') void setQuery({ opsObject: undefined, opsPage: undefined });
});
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
const filterOpt = (key: string) => (value: unknown) => filter(key, typeof value === 'string' ? value : undefined);
function selectObject(value = objectSearch.value) { filter('opsObject', value.trim() || undefined); }
function chooseObject(value: unknown) { if (typeof value === 'string') selectObject(value); }
function openQueueTasks(targetQueue: string) { void setQuery({ opsTab: undefined, opsQueue: targetQueue || undefined, opsPage: undefined }); }
function showQueueAttention() { queueHealthFilter.value = 'attention'; changeTab('queues'); }
function showTaskState(value: string) { void setQuery({ opsTab: undefined, opsState: value, opsQueue: undefined, opsPage: undefined }); }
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
  { title: '编号', key: 'id', width: 86 }, { title: '任务', key: 'task', width: 168 },
  { title: '队列', key: 'queue', width: 112 }, { title: '状态', key: 'state', width: 76 },
  { title: '计划时间', key: 'scheduledAt', width: 132 }, { title: '开始时间', key: 'startedAt', width: 178 },
  { title: '完成时间', key: 'finishedAt', width: 178 }, { title: '尝试次数', key: 'attempts', width: 92 },
  { title: '工作进程', key: 'workerId', width: 96 },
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
  { title: '类型', dataIndex: 'kind', key: 'kind', width: 68 }, { title: '进程编号', key: 'process', width: 148 },
  { title: '监听队列', key: 'queues', width: 136 }, { title: '并发', key: 'concurrency', width: 60 },
  { title: '在线观测', key: 'live', width: 96 }, { title: '最近心跳', key: 'heartbeatAt', width: 178 },
  { title: '启动时间', key: 'startedAt', width: 178 }, { title: '停止时间', key: 'stoppedAt', width: 136 },
  { title: '详情', key: 'detail', width: 72 },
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
  <section class="panel admin-workspace operations" aria-label="运行与监控">
    <header class="admin-toolbar operations-toolbar">
      <div class="operations-observation">
        <span class="operations-section-title fw-600 c-1">{{ tab === 'changes' ? '本体变更时序' : '平台运行概况' }}</span>
        <span v-if="tab === 'changes'" class="t-12 c-3">{{ summary?.currentWorkspace.name || currentApiContext().ontologyId }} · 北京时间</span>
        <span v-else class="t-12 c-3">采样于 {{ time(summary?.observedAt) }} · 北京时间</span>
      </div>
      <div class="operations-tools">
        <a-checkbox v-model:checked="autoRefresh">每 10 秒刷新</a-checkbox>
        <a-button :loading="refreshing" :disabled="recovering" @click="refresh()">刷新</a-button>
        <a-dropdown v-if="tab !== 'changes'" :trigger="['click']"><a-button :loading="recovering">调度操作</a-button><template #overlay><a-menu><a-menu-item :disabled="!canRecover" @click="recover"><a-tooltip :title="reason || (explicitReadonly ? '链接指定版本或身份预览，只读' : summaryError ? '先刷新确认当前状态' : !summary?.canRecover ? '需系统配置管理权限' : '')">恢复周期调度</a-tooltip></a-menu-item></a-menu></template></a-dropdown>
      </div>
    </header>
    <a-alert v-if="tab !== 'changes' && summaryError" type="error" show-icon message="平台状态刷新失败" :description="summaryError" />
    <a-alert v-if="tab !== 'changes' && summary && (!summary.schemaReady || summary.degraded.length)" type="warning" show-icon message="监控处于降级状态">
      <template #description>
        <div v-if="!summary.schemaReady">运行监控结构尚未就绪，部分状态未观测。</div>
        <div v-for="issue in summary.degraded" :key="issue.code">
          {{ issue.message }} <span class="t-12 c-3">{{ issue.code }}</span>
        </div>
      </template>
    </a-alert>
    <div v-if="tab !== 'changes' && !summary && !summaryError" class="operations-unobserved c-3">
      <a-spin size="small" /> 正在读取平台观测…
    </div>
    <div v-else-if="tab !== 'changes' && !summary" class="operations-unobserved c-3">尚无可用观测</div>
    <div v-if="summary && tab !== 'changes'" class="operations-queue-bar" :class="{ 'operations-stale': !!summaryError }">
      <div v-if="summary.queues.length" class="operations-queue-stats">
        <button type="button" class="operations-stat" @click="showQueueAttention">
          <span class="t-12 c-3">需关注队列</span>
          <span class="num" :class="queueSummary.attention ? queueSummary.errorQueues ? 'c-error' : 'c-warning' : 'c-1'">{{ queueSummary.attention }}</span>
          <span class="t-12 c-3">共 {{ queueSummary.total }} 个队列</span>
        </button>
        <button type="button" class="operations-stat" @click="showTaskState('todo')">
          <span class="t-12 c-3">待处理</span>
          <span class="num c-1">{{ observedNumber(queueSummary.pending) }}</span>
          <span class="t-12 c-3">已到期 {{ observedNumber(queueSummary.due) }}</span>
        </button>
        <button type="button" class="operations-stat" @click="showTaskState('doing')">
          <span class="t-12 c-3">执行中</span>
          <span class="num c-1">{{ observedNumber(queueSummary.running) }}</span>
          <span class="t-12 c-3">停滞 {{ observedNumber(queueSummary.stalled) }}</span>
        </button>
        <button type="button" class="operations-stat" title="查看全部失败任务" @click="showTaskState('failed')">
          <span class="t-12 c-3">失败任务</span>
          <span class="num" :class="queueSummary.failed ? 'c-error' : 'c-1'">{{ observedNumber(queueSummary.failed) }}</span>
          <span class="t-12 c-3">最近 24 小时</span>
        </button>
      </div>
      <div v-else class="t-12 c-3">尚无队列观测</div>
      <div v-if="summary.queues.length" class="operations-queue-actions">
        <span class="t-12 c-3">最近 24 小时完成 {{ observedNumber(queueSummary.succeeded) }} 项任务</span>
        <button v-if="tab !== 'queues'" type="button" class="ui-text-btn t-12" @click="queueHealthFilter = 'all'; changeTab('queues')">查看全部队列</button>
      </div>
    </div>
    <div class="operations-list">
      <div class="operations-list-head">
        <a-tabs :active-key="tab" :animated="false" class="operations-tabs" @change="changeTab">
          <a-tab-pane key="tasks" tab="队列任务" />
          <a-tab-pane key="changes" tab="变更时序" />
          <a-tab-pane key="queues" tab="队列健康" />
          <a-tab-pane key="processes" tab="进程与连接池" />
          <a-tab-pane key="history" tab="监控历史" />
        </a-tabs>
        <div class="operations-filters">
          <form v-if="tab === 'changes'" class="operations-change-filter" @submit.prevent="selectObject()">
            <a-auto-complete v-model:value="objectSearch" allow-clear placeholder="全部对象类型" aria-label="按对象类型编码筛选"
              :options="objectOptions.map(value => ({ value }))" :filter-option="true"
              @select="chooseObject" @clear="selectObject('')" />
            <a-button html-type="submit">筛选</a-button>
          </form>
          <template v-if="tab === 'tasks'">
            <a-select :value="queue || undefined" allow-clear placeholder="全部队列" aria-label="任务队列"
              :options="queueOptions" @change="filterOpt('opsQueue')" />
            <a-select :value="state || undefined" allow-clear placeholder="全部状态" aria-label="任务状态"
              :options="taskStates.map(value => ({ value, label: stateLabels[value] }))" @change="filterOpt('opsState')" />
          </template>
          <a-select v-else-if="tab === 'queues'" v-model:value="queueHealthFilter" aria-label="队列状态筛选"
            :options="[{ value: 'all', label: '全部队列' }, { value: 'attention', label: '仅异常或关注队列' }]" />
          <a-select v-else-if="tab === 'history'" :value="processId || undefined" allow-clear show-search option-filter-prop="label"
            placeholder="全部进程" aria-label="历史进程" :options="processOptions" @change="filterOpt('opsProcess')" />
        </div>
      </div>
      <a-alert v-if="listError" type="error" show-icon
        :message="`列表刷新失败${listObservedAt ? `，保留 ${time(listObservedAt)} 读取的记录` : ''}`" :description="listError" />
      <div ref="viewport" class="operations-table paged-scroll">
        <OperationsChangeTimeline v-if="tab === 'changes'" :rows="changes" :loading="loading" :error="listError" />
        <a-table v-else-if="tab === 'tasks'" :columns="taskColumns" :data-source="tasks" :loading="loading" :pagination="false"
          row-key="id" size="small" table-layout="fixed" :locale="{ emptyText: listError ? '任务记录未读取成功' : '当前筛选下暂无任务' }">
          <template #bodyCell="{ column, record }">
            <span v-if="column.key === 'id'" class="t-12 c-3 num">#{{ record.id }}</span>
            <div v-else-if="column.key === 'task'" class="operations-ellipsis" :title="record.task">{{ record.task }}</div>
            <div v-else-if="column.key === 'queue'" class="operations-ellipsis" :title="record.queue">{{ record.queue }}</div>
            <span v-else-if="column.key === 'state'" :class="record.state === 'failed' ? 'c-error' : 'c-2'">{{ stateLabels[record.state] || record.state }}</span>
            <span v-else-if="column.key === 'scheduledAt'" class="t-12 num">{{ time(record.scheduledAt) }}</span>
            <span v-else-if="column.key === 'startedAt'" class="t-12 num">{{ time(record.startedAt) }}</span>
            <span v-else-if="column.key === 'finishedAt'" class="t-12 c-3 num">{{ time(record.finishedAt) }}</span>
            <span v-else-if="column.key === 'attempts'" class="num">{{ record.attempts }}</span>
            <div v-else-if="column.key === 'workerId'" class="operations-ellipsis num c-2" :title="String(record.workerId ?? '未分配')">{{ record.workerId ?? '未分配' }}</div>
          </template>
        </a-table>
        <a-table v-else-if="tab === 'queues'" :columns="queueColumns" :data-source="filteredQueues.slice((page - 1) * size, page * size)"
          :loading="!summary && refreshing" :pagination="false" row-key="queue" size="small" table-layout="fixed"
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
        <a-table v-else-if="tab === 'processes'" :columns="processColumns" :data-source="(summary?.processes ?? []).slice((page - 1) * size, page * size)"
          :loading="!summary && refreshing" :pagination="false" row-key="id" size="small" table-layout="fixed"
          :locale="{ emptyText: summaryError ? '进程状态未读取成功' : '尚无进程心跳' }">
          <template #bodyCell="{ column, record }">
            <div v-if="column.key === 'process'" class="operations-ellipsis num c-2" :title="record.id">{{ record.id }}</div>
            <div v-else-if="column.key === 'queues'" class="operations-ellipsis" :title="record.queues.join('、')">{{ record.queues.join('、') || '—' }}</div>
            <span v-else-if="column.key === 'concurrency'" class="num">{{ record.concurrency }}</span>
            <span v-else-if="column.key === 'live'" :class="record.live ? 'c-2' : 'c-warning'">{{ record.live ? '心跳有效' : record.heartbeatAt ? '已离线' : '未观测' }}</span>
            <span v-else-if="column.key === 'heartbeatAt'" class="t-12 num">{{ time(record.heartbeatAt) }}</span>
            <span v-else-if="column.key === 'startedAt'" class="t-12 num">{{ time(record.startedAt) }}</span>
            <span v-else-if="column.key === 'stoppedAt'" class="t-12 c-3 num">{{ record.stoppedAt ? time(record.stoppedAt) : '未报告停止' }}</span>
            <button v-else-if="column.key === 'detail'" type="button" class="ui-text-btn" @click="showDetail(record)">指标</button>
          </template>
        </a-table>
        <a-table v-else :columns="historyColumns" :data-source="history" :loading="loading" :pagination="false"
          row-key="id" size="small" table-layout="fixed" :locale="{ emptyText: listError ? '历史采样未读取成功' : '暂无历史采样' }">
          <template #bodyCell="{ column, record }">
            <span v-if="column.key === 'observedAt'" class="t-12 num">{{ time(record.observedAt) }}</span>
            <div v-else-if="column.key === 'processId'" class="operations-ellipsis" :title="record.processId">{{ record.processId }}</div>
            <button v-else-if="column.key === 'detail'" type="button" class="ui-text-btn" @click="showDetail(record)">查看采样</button>
          </template>
        </a-table>
      </div>
      <div v-if="tab === 'tasks' || tab === 'history' || tab === 'changes'" class="operations-pagination">
        <AppPagination v-model:page="page" :size="size" :mode="mode" :total="total" :empty="false"
          @update:size="changeMode" @update:mode="changeMode" />
      </div>
      <div v-else class="operations-pagination"><AppPagination v-model:page="page" :size="size" :mode="mode" :total="tab === 'queues' ? filteredQueues.length : summary?.processes.length ?? 0" :empty="false" @update:size="changeMode" @update:mode="changeMode" /></div>
    </div>
  </section>
  <a-drawer :open="!!detail" :width="'min(840px, 100vw)'" title="运行观测详情" @close="detail = null">
    <div class="operations-drawer-wrap">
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
              <span v-if="column.key === 'name'" class="operations-metric-name" :title="record.name">{{ record.name }}</span>
              <span v-else-if="column.key === 'p95UpperMs'" class="num">{{ p95Text(record) }}</span>
              <span v-else class="num" :class="column.key === 'errors' && record.errors ? 'c-error' : ''">{{ observedNumber(record[column.key]) }}</span>
            </template>
          </a-table>
          <span class="t-14 fw-600 c-1">数据库查询</span>
          <a-table :columns="timingColumns" :data-source="detail.metrics.db ?? []" row-key="name" :pagination="false"
            size="small" table-layout="fixed" :locale="{ emptyText: '该采样没有数据库耗时观测' }">
            <template #bodyCell="{ column, record }">
              <span v-if="column.key === 'name'" class="operations-metric-name" :title="record.name">{{ record.name }}</span>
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
    </div>
  </a-drawer>
</template>

<style scoped>
.operations { display: flex; flex-direction: column; flex: 1; min-width: 0; min-height: 0; }
.operations-section-title { font-size: var(--font-section); line-height: 22px; }
.operations-toolbar, .operations-observation, .operations-tools, .operations-context, .operations-list-head, .operations-filters { display: flex; align-items: center; gap: 8px 16px; }
.operations-toolbar, .operations-list-head { justify-content: space-between; flex: none; flex-wrap: wrap; }
.operations-toolbar { padding: var(--detail-header-padding); border-bottom: var(--border); }
.operations > .ant-alert { margin: var(--space-3) var(--detail-inline-padding) 0; }
.operations-observation { align-items: flex-start; flex-direction: column; gap: 4px; }
.operations-tools { flex-wrap: wrap; }
.operations-context { flex: none; flex-wrap: wrap; padding: var(--space-3) var(--detail-inline-padding) 0; }
.operations-unobserved { padding: 16px; display: flex; gap: 8px; align-items: center; }
.operations-queue-bar { flex: none; display: flex; flex-direction: column; gap: var(--space-3); padding: var(--space-4) var(--detail-inline-padding); border-bottom: var(--border); }
.operations-queue-stats { display: grid; grid-template-columns: repeat(4,minmax(0,1fr)); gap: var(--space-3); min-width: 0; }
.operations-stat { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: 4px var(--space-3); padding: 10px var(--space-3); border: var(--border); border-radius: var(--radius); background: var(--surface-subtle); cursor: pointer; text-align: left; }
.operations-stat > span:last-child { grid-column: 1 / -1; }
.operations-stat:hover { border-color: var(--brand); }.operations-stat:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
.operations-stat > .num { font-size:var(--fs-kpi); line-height:1.2; font-weight:500; }
.operations-queue-actions { display: flex; flex-wrap: wrap; justify-content:space-between; align-items: center; gap: 12px; flex: none; }
.operations-stale { opacity: .7; }
.operations-list { display: flex; flex-direction: column; flex: 1; min-height: 0; min-width: 0; padding: 0 var(--detail-inline-padding); }
.operations-list-head { gap: 4px 16px; }
.operations-tabs { flex: 1; min-width: 0; }
.operations-list-head :deep(.ant-tabs-nav) { margin-bottom: 8px; }
.operations-filters { flex-wrap: wrap; padding-bottom: 8px; }
.operations-change-filter { display: flex; align-items: center; gap: var(--space-2); }
.operations-filters :deep(.ant-select) { width: 180px; }
.operations-table { flex: 1; min-width: 0; min-height: 0; overflow: auto; }
.operations-pagination { flex: none; min-height: 40px; padding-top: 8px; border-top: 1px solid var(--divider-subtle); }
.operations-ellipsis { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.operations-detail-tabs { margin-top:24px; }
.operations-detail-section { display: flex; flex-direction: column; gap: 16px; }
.operations-sub-wrap { padding: var(--detail-body-padding); }
.operations-metric-name { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
@media (max-width: 1200px) { .operations-toolbar { align-items: flex-start; } }
@media (max-width: 760px) { .operations-queue-stats { grid-template-columns:repeat(2,minmax(0,1fr)); }.operations-filters :deep(.ant-select) { width: 150px; } }
</style>
