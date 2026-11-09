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
const tab = computed(() => ['tasks', 'processes', 'history'].includes(queryText('opsTab')) ? queryText('opsTab') : 'tasks');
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
  if (disposed || (!ready.value && tab.value !== 'processes') || (poll && document.hidden) || (recovering.value && loadedContext === context()) || (refreshing.value && activeKey === requestKey.value)) return;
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
    if (view === 'processes') return;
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
function showDetail(record: OperationsProcess | OperationsSample) {
  detail.value = record;
  detailObservedAt.value = 'observedAt' in record ? record.observedAt : summary.value?.observedAt ?? '';
}
const taskColumns = [
  { title: '任务 / 编号', key: 'task', width: 260 }, { title: '队列', dataIndex: 'queue', key: 'queue', width: 150 },
  { title: '状态', key: 'state', width: 95 }, { title: '计划时间', key: 'scheduledAt', width: 170 },
  { title: '开始 / 完成', key: 'execution', width: 175 }, { title: '尝试 / 工作进程', key: 'attempts', width: 145 },
];
const processColumns = [
  { title: '进程', key: 'process', width: 290 }, { title: '队列 / 并发', key: 'queues', width: 330 },
  { title: '在线观测', key: 'live', width: 110 }, { title: '最近心跳', key: 'heartbeatAt', width: 180 },
  { title: '启动 / 停止', key: 'lifecycle', width: 180 }, { title: '详情', key: 'detail', width: 90 },
];
const historyColumns = [
  { title: '采样时间', key: 'observedAt', width: 180 }, { title: '进程', dataIndex: 'processId', key: 'processId', width: 310 },
  { title: '类型', dataIndex: 'kind', key: 'kind', width: 150 }, { title: '采样编号', dataIndex: 'id', key: 'id', width: 100 },
  { title: '详情', key: 'detail', width: 100 },
];
const timingColumns = [
  { title: '名称', dataIndex: 'name', key: 'name', width: 240 },
  { title: '次数', dataIndex: 'count', key: 'count', width: 75 },
  { title: '错误', dataIndex: 'errors', key: 'errors', width: 75 },
  { title: '均值 ms', key: 'meanMs', width: 90 },
  { title: 'P95 上界 ms', key: 'p95UpperMs', width: 105 },
  { title: '最大 ms', key: 'maxMs', width: 90 },
];
const httpColumns = [
  ...timingColumns, { title: '首字节均值 ms', key: 'meanFirstByteMs', width: 120 },
  { title: 'DB 次数', key: 'dbQueries', width: 90 }, { title: 'DB 总耗时 ms', key: 'dbMs', width: 120 },
];
const poolColumns = [
  { title: '连接池', dataIndex: 'name', key: 'name', width: 170 },
  { title: '初始化', key: 'initialized', width: 100 }, { title: '使用中', key: 'checkedOut', width: 100 },
  { title: '配置容量', dataIndex: 'capacity', key: 'capacity', width: 100 },
  { title: '常驻 / 溢出', key: 'sizes', width: 130 },
  { title: '等待超时（秒）', dataIndex: 'timeoutSeconds', key: 'timeoutSeconds', width: 140 },
];
const queueSnapshotColumns = [
  { title: '队列', dataIndex: 'queue', key: 'queue', width: 180 },
  { title: '待处理', key: 'pending', width: 80 }, { title: '运行', key: 'running', width: 80 },
  { title: '到期', key: 'due', width: 80 }, { title: '停滞', key: 'stalled', width: 80 },
  { title: '失败任务（24h）', key: 'failed', width: 130 }, { title: '完成任务（24h）', key: 'succeeded', width: 130 },
  { title: '最久等待（秒）', key: 'oldestPendingSeconds', width: 130 },
  { title: '最近终态时间', key: 'lastCompletedAt', width: 180 },
];
</script>

<template>
  <section class="operations" aria-label="运行与监控">
    <div class="operations-toolbar">
      <div class="operations-observation">
        <strong class="t-14">平台运行观测</strong>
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
    <div v-if="summary" class="operations-queues" :class="{ 'operations-stale': !!summaryError }">
      <div v-for="item in summary.queues" :key="item.queue" class="operations-queue">
        <div class="operations-queue-head">
          <strong class="t-14">{{ item.queue }}</strong>
          <span class="t-12" :class="healthTone(item.health)">{{ healthLabels[item.health] || '未观测' }}</span>
        </div>
        <div class="operations-queue-counts t-12">
          <span>待处理 <b class="num c-1">{{ item.pending }}</b></span>
          <span>运行 <b class="num c-1">{{ item.running }}</b></span>
          <span>失败任务（24h） <b class="num" :class="item.failed ? 'c-error' : 'c-2'">{{ observedNumber(item.failed) }}</b></span>
        </div>
        <div class="t-12 c-3">
          到期 {{ observedNumber(item.due) }} · {{ workerText(item) }} · 最久等待 {{ item.oldestPendingSeconds == null ? '未观测' : `${observedNumber(item.oldestPendingSeconds)} 秒` }}
        </div>
      </div>
      <div v-if="!summary.queues.length" class="t-12 c-3">尚无队列观测</div>
    </div>
    <div class="operations-list">
      <div class="operations-list-head">
        <a-tabs :active-key="tab" @change="changeTab">
          <a-tab-pane key="tasks" tab="队列任务" />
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
          <a-select v-else-if="tab === 'history'" :value="processId || undefined" allow-clear show-search option-filter-prop="label"
            placeholder="全部进程" aria-label="历史进程" :options="processOptions" @change="(value: string | undefined) => filter('opsProcess', value)" />
        </div>
      </div>
      <a-alert v-if="listError" type="error" show-icon
        :message="`列表刷新失败${listObservedAt ? `，保留 ${time(listObservedAt)} 读取的记录` : ''}`" :description="listError" />
      <div ref="viewport" class="operations-table paged-scroll">
        <a-table v-if="tab === 'tasks'" :columns="taskColumns" :data-source="tasks" :loading="loading" :pagination="false"
          row-key="id" size="middle" :scroll="{ x: 1050 }" :locale="{ emptyText: listError ? '任务记录未读取成功' : '当前筛选下暂无任务' }">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'task'">
              <div class="operations-ellipsis" :title="record.task">{{ record.task }}</div>
              <div class="t-12 c-3 num">#{{ record.id }}</div>
            </template>
            <template v-else-if="column.key === 'state'">
              <span :class="record.state === 'failed' ? 'c-error' : 'c-2'">{{ stateLabels[record.state] || record.state }}</span>
            </template>
            <span v-else-if="column.key === 'scheduledAt'" class="t-12 num">{{ time(record.scheduledAt) }}</span>
            <template v-else-if="column.key === 'execution'">
              <div class="t-12 num">{{ time(record.startedAt) }}</div>
              <div class="t-12 c-3 num">{{ time(record.finishedAt) }}</div>
            </template>
            <span v-else-if="column.key === 'attempts'" class="num">{{ record.attempts }} / {{ record.workerId ?? '未分配' }}</span>
          </template>
        </a-table>
        <a-table v-else-if="tab === 'processes'" :columns="processColumns" :data-source="summary?.processes ?? []"
          :loading="!summary && refreshing" :pagination="false" row-key="id" size="middle" :scroll="{ x: 1050 }"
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
            <a-button v-else-if="column.key === 'detail'" type="link" @click="showDetail(record)">指标</a-button>
          </template>
        </a-table>
        <a-table v-else :columns="historyColumns" :data-source="history" :loading="loading" :pagination="false"
          row-key="id" size="middle" :scroll="{ x: 850 }" :locale="{ emptyText: listError ? '历史采样未读取成功' : '暂无历史采样' }">
          <template #bodyCell="{ column, record }">
            <span v-if="column.key === 'observedAt'" class="t-12 num">{{ time(record.observedAt) }}</span>
            <a-button v-else-if="column.key === 'detail'" type="link" @click="showDetail(record)">查看采样</a-button>
          </template>
        </a-table>
      </div>
      <div v-if="tab !== 'processes'" class="operations-pagination">
        <AppPagination v-model:page="page" :size="size" :mode="mode" :total="total" :empty="false"
          @update:size="changeMode" @update:mode="changeMode" />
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
        <div class="operations-detail-section">
          <strong class="t-14">分钟队列快照</strong>
          <template v-if="queueSnapshot">
            <div class="t-12 c-3">观测于 {{ time(queueSnapshot.observedAt) }} · 失败与完成任务按最近 {{ queueSnapshot.countWindowHours }} 小时去重计数，其余为当时值。</div>
            <a-alert v-if="!queueSnapshot.available" type="warning" show-icon message="该分钟队列状态未观测"
              :description="queueSnapshot.code || '队列观测暂不可用'" />
            <a-table v-else :columns="queueSnapshotColumns" :data-source="snapshotQueues" row-key="queue" :pagination="false"
              size="small" :scroll="{ x: 1070 }" :locale="{ emptyText: '该分钟暂无队列记录' }">
              <template #bodyCell="{ column, record }">
                <span v-if="column.key === 'queue'">{{ record.queue }}</span>
                <span v-else-if="column.key === 'lastCompletedAt'" class="t-12 num">{{ time(record.lastCompletedAt) }}</span>
                <span v-else class="num" :class="column.key === 'failed' && record.failed ? 'c-error' : ''">{{ observedNumber(record[column.key]) }}</span>
              </template>
            </a-table>
          </template>
          <div v-else class="t-12 c-3">该进程采样未包含队列观测。</div>
        </div>
        <div class="operations-detail-section">
          <strong class="t-14">请求与数据库耗时</strong>
          <div class="t-12 c-3">
            采样窗口 {{ observedNumber(detail.metrics.windowSeconds) }} 秒 · 进程运行 {{ observedNumber(detail.metrics.uptimeSeconds) }} 秒
            · 处理中请求 {{ observedNumber(detail.metrics.inFlight) }}
          </div>
          <div class="t-12 c-3">P95 上界使用固定延迟桶估算，超过 60 秒显示 &gt;60,000。各指标仅覆盖当前进程采样窗口。</div>
          <strong class="t-14">HTTP 请求</strong>
          <a-table :columns="httpColumns" :data-source="detail.metrics.http ?? []" row-key="name" :pagination="false"
            size="small" :scroll="{ x: 1100 }" :locale="{ emptyText: '该采样没有 HTTP 耗时观测' }">
            <template #bodyCell="{ column, record }">
              <span v-if="column.key === 'name'" class="operations-metric-name">{{ record.name }}</span>
              <span v-else-if="column.key === 'p95UpperMs'" class="num">{{ p95Text(record) }}</span>
              <span v-else class="num" :class="column.key === 'errors' && record.errors ? 'c-error' : ''">{{ observedNumber(record[column.key]) }}</span>
            </template>
          </a-table>
          <strong class="t-14">数据库查询</strong>
          <a-table :columns="timingColumns" :data-source="detail.metrics.db ?? []" row-key="name" :pagination="false"
            size="small" :scroll="{ x: 675 }" :locale="{ emptyText: '该采样没有数据库耗时观测' }">
            <template #bodyCell="{ column, record }">
              <span v-if="column.key === 'name'">{{ record.name }}</span>
              <span v-else-if="column.key === 'p95UpperMs'" class="num">{{ p95Text(record) }}</span>
              <span v-else class="num" :class="column.key === 'errors' && record.errors ? 'c-error' : ''">{{ observedNumber(record[column.key]) }}</span>
            </template>
          </a-table>
        </div>
        <div class="operations-detail-section">
          <strong class="t-14">连接池观测</strong>
          <a-table :columns="poolColumns" :data-source="poolRows" row-key="name" :pagination="false" size="small"
            :scroll="{ x: 740 }" :locale="{ emptyText: '该采样没有连接池观测' }">
            <template #bodyCell="{ column, record }">
              <span v-if="column.key === 'initialized'" :class="record.initialized ? 'c-2' : 'c-warning'">{{ record.initialized ? '已初始化' : '未初始化' }}</span>
              <span v-else-if="column.key === 'checkedOut'" class="num">{{ record.initialized ? observedNumber(record.checkedOut) : '未初始化' }}</span>
              <span v-else-if="column.key === 'sizes'" class="num">{{ record.poolSize }} / {{ record.maxOverflow }}</span>
            </template>
          </a-table>
          <div v-if="detail.pools.queue" class="t-12 c-3">队列连接池配置上限 {{ observedNumber(detail.pools.queue.maxSize) }}</div>
        </div>
      </template>
    </a-drawer>
  </section>
</template>

<style scoped>
.operations { display: flex; flex-direction: column; flex: 1; min-width: 0; min-height: 0; gap: 12px; padding: 16px; }
.operations-toolbar, .operations-observation, .operations-tools, .operations-context, .operations-queue-head, .operations-queue-counts, .operations-list-head, .operations-filters { display: flex; align-items: center; gap: 8px 16px; }
.operations-toolbar, .operations-list-head { justify-content: space-between; flex: none; flex-wrap: wrap; }
.operations-observation { align-items: flex-start; flex-direction: column; gap: 4px; }
.operations-tools { flex-wrap: wrap; }
.operations-context { flex: none; flex-wrap: wrap; }
.operations-unobserved { padding: 16px; display: flex; gap: 8px; align-items: center; }
.operations-queues { flex: none; display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 8px 16px; }
.operations-queue { min-width: 0; padding: 8px 12px; border-left: 2px solid var(--g5); background: var(--g2); }
.operations-queue-head { justify-content: space-between; flex-wrap: wrap; gap: 4px; }
.operations-queue-counts { padding: 4px 0; flex-wrap: wrap; }
.operations-stale { opacity: .7; }
.operations-list { display: flex; flex-direction: column; flex: 1; min-height: 0; min-width: 0; }
.operations-list-head { gap: 4px 16px; }
.operations-list-head :deep(.ant-tabs-nav) { margin-bottom: 8px; }
.operations-filters { flex-wrap: wrap; padding-bottom: 8px; }
.operations-filters :deep(.ant-select) { width: 180px; }
.operations-table { min-width: 0; }
.operations-table :deep(.ant-table-tbody > tr > td) { height: 64px; }
.operations-pagination { flex: none; min-height: 40px; padding-top: 8px; }
.operations-ellipsis { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.operations-detail-section { display: flex; flex-direction: column; gap: 8px; padding-top: 24px; }
.operations-metric-name { overflow-wrap: anywhere; }
@media (max-width: 1200px) { .operations-toolbar { align-items: flex-start; } }
@media (max-width: 760px) { .operations { padding: 12px; } .operations-queues { grid-template-columns: repeat(2, minmax(0, 1fr)); } .operations-filters :deep(.ant-select) { width: 150px; } }
</style>
