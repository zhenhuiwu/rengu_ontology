<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import { useRoute, useRouter } from 'vue-router';
import AppPagination from '@/components/AppPagination.vue';
import { fitColumns } from '@/tableColumns';
import { currentApiContext } from '@/api/http';
import { cancelObjectMirror, getObjectMirror, startObjectMirror } from '@/api/datasources';
import { listSourceSync, type SourceSyncHealth } from '@/api/sourceSync';
import { useAdaptivePageSize, type PageSizeMode } from '@/composables/useAdaptivePageSize';
import { usePolling } from '@/composables/usePolling';
import { useReadonly } from '@/composables/useReadonly';
import { useConfirmStore } from '@/stores/confirm';
import { useAppStore } from '@/stores/app';
import SourceSyncHealthDrawer from './SourceSyncHealthDrawer.vue';
import { formatDateTime } from '@/utils/dateTime';

const props = defineProps<{ datasourceId: string; schedulerActive?: boolean }>();
const emit = defineEmits<{ configureCdc: [id: string, name: string]; configureBinding: [id: string]; history: [id: string] }>();
const { readonly } = useReadonly();
const app = useAppStore();
const workersPaused = computed(() => app.workspace?.workersPaused === true);
const route = useRoute(), router = useRouter();
const numberQuery = (key: string, fallback: number, max = Number.MAX_SAFE_INTEGER) => {
  const raw = route.query[key]; const value = typeof raw === 'string' && /^\d+$/.test(raw) ? Number(raw) : NaN;
  return Number.isSafeInteger(value) && value >= 1 && value <= max ? value : fallback;
};
const setQuery = (patch: Record<string, string | undefined>) => router.replace({ query: { ...route.query, ...patch } });
const page = computed({ get: () => numberQuery('syncPage', 1), set: value => { void setQuery({ syncPage: value > 1 ? String(value) : undefined }); } });
const query = computed(() => typeof route.query.syncQuery === 'string' ? route.query.syncQuery : '');
const viewport = ref<HTMLElement>(), total = ref(0), keyword = ref(query.value);
const initialSize = numberQuery('syncSize', 0, 200);
const { size, mode, ready } = useAdaptivePageSize({ container: viewport, rowHeight: 56, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 48, min: 5, max: 50, initialSize: initialSize || 10 });
if (initialSize) { size.value = initialSize; mode.value = initialSize; }
const rows = ref<SourceSyncHealth[]>([]), loading = ref(!ready.value), refreshing = ref(false), error = ref('');
const queryPending = ref(false);
const selectedId = ref(''), drawer = ref(false), busyId = ref(''), batchSize = ref(100);
const context = () => JSON.stringify(currentApiContext());
const labels: Record<SourceSyncHealth['readState'], string> = { ready: '读取就绪', partial: '部分可读', blocked: '未就绪' };
const colors: Record<SourceSyncHealth['readState'], 'success' | 'warning' | 'error'> = { ready: 'success', partial: 'warning', blocked: 'error' };
function readStatusColor(row: SourceSyncHealth) { return colors[row.readState]; }
function readStatusLabel(row: SourceSyncHealth) { return labels[row.readState]; }
const phases: Record<string, string> = { not_installed: '未启用 CDC', installed: '待启用', snapshot: '建立基线', catching_up: '追赶增量', streaming: '持续同步', paused: '已暂停', reconnecting: '正在重连', failed: '同步失败' };
function observationText(row: SourceSyncHealth) {
  if (!row.cdc.installed) return '按镜像快照读取';
  const state = row.cdc.positionObservation?.state;
  if (row.cdc.captureMode === 'trigger') return state === 'caught_up' ? '观测时无待处理变更' : state === 'behind' ? '观测时有待处理变更' : '队列状态未测得';
  return state === 'caught_up' ? '已追至观测水位' : state === 'behind' ? '尚有日志待追赶' : '增量水位未测得';
}
function overlayText(row: SourceSyncHealth) {
  const ov = row.overlay;
  if (!ov?.editable) return '';
  if (ov.conflictRows > 0) return `冲突 ${ov.conflictRows}`;
  const total = ov.editedRows + ov.createdRows + ov.deletedRows;
  return total > 0 ? `本地覆盖 ${total}` : '用户编辑优先';
}
const time = (value?: string | null) => value ? formatDateTime(value) : '—';
const hasActive = computed(() => rows.value.some(row => row.cdc.enabled || ['running', 'queued'].includes(row.mirror.status)));
let sequence = 0, querySequence = 0, disposed = false, loadKey = '', polling: number | undefined, searchTimer: ReturnType<typeof setTimeout> | undefined;
async function changeMode(value?: PageSizeMode) {
  if (value === undefined || value === mode.value) return;
  const request = ++querySequence, key = context(), id = props.datasourceId;
  queryPending.value = true;
  try {
    await setQuery({ syncSize: typeof value === 'number' ? String(value) : undefined, syncPage: undefined });
  } catch (cause) {
    if (!disposed && request === querySequence && key === context() && id === props.datasourceId) message.error(cause instanceof Error ? cause.message : '分页设置失败');
  } finally { if (request === querySequence) queryPending.value = false; }
}
watch([() => route.query.syncSize, queryPending], () => {
  if (!queryPending.value) mode.value = numberQuery('syncSize', 0, 200) || 'auto';
}, { flush: 'sync' });
watch(keyword, () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => { const next = keyword.value.trim(); if (next !== query.value) void setQuery({ syncQuery: next || undefined, syncPage: undefined }); }, 250); });
watch(query, value => { keyword.value = value; });
watch([context, () => props.datasourceId], async () => {
  ++sequence; const request = ++querySequence;
  polling = undefined; busyId.value = ''; rows.value = []; total.value = 0; drawer.value = false; error.value = ''; queryPending.value = true;
  try { if (page.value !== 1) await setQuery({ syncPage: undefined }); }
  catch (cause) { if (!disposed && request === querySequence) message.error(cause instanceof Error ? cause.message : '分页设置失败'); }
  finally { if (request === querySequence) queryPending.value = false; }
});
watch([context, () => props.datasourceId, page, size, query, ready, queryPending], () => { void load(); }, { immediate: true });
async function load(poll = false) {
  if (disposed || !ready.value || queryPending.value || (poll && (polling || loading.value || busyId.value))) return;
  const requestKey = JSON.stringify([context(), props.datasourceId, page.value, size.value, query.value]);
  if (!poll && loading.value && requestKey === loadKey) return;
  const n = ++sequence, key = context(), id = props.datasourceId;
  if (!id) return;
  if (poll) { polling = n; refreshing.value = true; } else { loadKey = requestKey; loading.value = true; rows.value = []; error.value = ''; }
  try {
    const result = await listSourceSync(id, { page: page.value, size: size.value, kw: query.value || undefined });
    if (disposed || n !== sequence || key !== context() || id !== props.datasourceId) return;
    rows.value = result.items; total.value = result.total; error.value = '';
    if (page.value !== result.page) page.value = result.page;
  } catch (e) { if (n === sequence && key === context()) error.value = e instanceof Error ? e.message : '同步状态加载失败'; }
  finally { if (n === sequence) { loading.value = false; refreshing.value = false; } if (polling === n) polling = undefined; }
}
usePolling(
  () => load(true),
  {
    intervalMs: 4000,
    enabled: () => hasActive.value && ready.value && !queryPending.value,
    resetKey: () => `${context()}:${props.datasourceId}:${page.value}:${size.value}:${query.value}`,
  },
);
onScopeDispose(() => { disposed = true; ++sequence; ++querySequence; clearTimeout(searchTimer); });
function refresh() { loadKey = ''; return load(); }
function diagnose(row: SourceSyncHealth) { selectedId.value = row.objectId; drawer.value = true; }
async function act(action: SourceSyncHealth['actions'][number], row: SourceSyncHealth) {
  if (action === 'history') { emit('history', row.objectId); return; }
  if (action === 'open_object') { await router.push({ path: '/build/ontology/object-types', query: { ontology: route.query.ontology, type: row.objectId } }); return; }
  if (readonly.value || busyId.value) return;
  if (action === 'configure_binding') { emit('configureBinding', row.objectId); return; }
  if (action === 'configure_cdc') { emit('configureCdc', row.objectId, row.name); return; }
  if (workersPaused.value && action !== 'cancel_mirror') { message.error('当前本体后台任务已暂停，请先启用本体自动化'); return; }
  const key = context(), ds = props.datasourceId;
  const current = () => !disposed && key === context() && ds === props.datasourceId;
  if (action !== 'cancel_mirror' && action !== 'resume_mirror') {
    const accepted = await useConfirmStore().ask({ title: '重新同步对象镜像', target: row.name,
      impact: '保留已有对象定义和源库数据；重新核对已授权字段，完成整轮扫描后更新镜像。原 CDC 基线如存在，须在配置 CDC 中重新确认。', okText: '开始同步' });
    if (!accepted || !current() || readonly.value || workersPaused.value) return;
  }
  busyId.value = row.objectId;
  try {
    const state = await getObjectMirror(row.objectId);
    if (!current() || readonly.value) return;
    if (workersPaused.value && action !== 'cancel_mirror') throw new Error('当前本体后台任务已暂停，请先启用本体自动化');
    if (action === 'cancel_mirror') await cancelObjectMirror(row.objectId);
    else {
      if (action === 'resume_mirror' && !state.resumable) throw new Error('同步状态已变化，请刷新诊断后选择恢复方式');
      await startObjectMirror(row.objectId, { maxRows: batchSize.value, restart: action === 'restart_mirror' });
    }
    if (current()) { message.success(action === 'cancel_mirror' ? '已请求停止同步，保留已提交数据' : '同步任务已提交'); await refresh(); }
  } catch (e) { if (current()) message.error(e instanceof Error ? e.message : '同步操作失败'); }
  finally { if (current()) busyId.value = ''; }
}
defineExpose({ refresh });
</script>
<template>
  <section class="source-sync" aria-label="对象同步">
    <div class="sync-toolbar"><div class="sync-heading"><strong>对象同步</strong></div><div class="sync-tools"><a-input-search v-model:value="keyword" placeholder="搜索对象或表名" allow-clear class="sync-search" /><a-tooltip title="每个任务的单批行数"><a-input-number v-model:value="batchSize" aria-label="每批同步行数" :min="1" :max="1000" /></a-tooltip><a-button :loading="refreshing || loading" @click="load()">刷新</a-button></div></div>
    <a-alert v-if="error" type="error" :message="error" show-icon><template #action><a-button size="small" @click="load()">重试</a-button></template></a-alert>
    <div ref="viewport" class="sync-viewport"><a-table size="small" :loading="loading" :pagination="false" :data-source="rows" row-key="objectId" table-layout="fixed" :columns="fitColumns([{ title: '对象', key: 'object', width: 145 }, { title: '来源表', key: 'sourceTable', width: 165 }, { title: '读取状态', key: 'read', width: 170 }, { title: '增量捕获', key: 'cdc', width: 175 }, { title: '最近核验', key: 'checkedAt', width: 152 }, { title: '镜像写入', key: 'updatedAt', width: 152 }, { title: '操作', key: 'action', width: 220 }]).map(column => ({ ...column, ellipsis: true }))"><template #bodyCell="{ column, record }">
      <button v-if="column.key === 'object'" type="button" class="sync-name" :title="record.name" @click="diagnose(record)">{{ record.name }}</button>
      <span v-else-if="column.key === 'sourceTable'" class="sync-muted sync-ellipsis num" :title="record.source.objectTable || record.objectId">{{ record.source.objectTable || record.objectId }}</span>
      <span v-else-if="column.key === 'read'" class="sync-inline" :title="record.issues[0]?.message || overlayText(record)"><a-badge :status="readStatusColor(record)" :text="readStatusLabel(record)" /><a-tag v-if="record.overlay?.editable" :color="record.overlay.conflictRows > 0 ? 'warning' : 'blue'" class="sync-overlay-tag">{{ overlayText(record) }}</a-tag><span v-if="record.issues.length" class="sync-muted sync-ellipsis">· {{ record.issues[0].message }}</span></span>
      <span v-else-if="column.key === 'cdc'" class="sync-inline" :title="observationText(record)"><span>{{ record.binding.declaredUniqueKey ? '视图镜像' : phases[record.cdc.phase] || record.cdc.phase }}</span><span class="sync-muted sync-ellipsis">· {{ observationText(record) }}</span></span>
      <span v-else-if="column.key === 'checkedAt'" class="num">{{ time(record.mirror.dataCheckedAt) }}</span>
      <span v-else-if="column.key === 'updatedAt'" class="sync-muted num">{{ time(record.mirror.dataUpdatedAt) }}</span>
      <template v-else-if="column.key === 'action'"><div class="sync-row-actions"><a-button type="link" @click="diagnose(record)">诊断</a-button><a-button v-if="record.actions.includes('configure_cdc')" type="link" :disabled="readonly" @click="act('configure_cdc', record)">CDC</a-button><a-button v-if="record.actions.includes('resume_mirror')" type="link" :loading="busyId === record.objectId" :disabled="readonly || !!busyId || workersPaused" @click="act('resume_mirror', record)">继续同步</a-button><a-button v-else-if="record.actions.includes('restart_mirror')" type="link" :loading="busyId === record.objectId" :disabled="readonly || !!busyId || workersPaused" @click="act('restart_mirror', record)">{{ record.mirror.complete ? '更新镜像' : '建立镜像' }}</a-button><a-button v-else-if="record.actions.includes('cancel_mirror')" type="link" :disabled="readonly || !!busyId" @click="act('cancel_mirror', record)">停止同步</a-button></div></template>
    </template></a-table></div>
    <AppPagination v-model:page="page" :size="size" :mode="mode" @update:size="changeMode" @update:mode="changeMode" :total="total" :empty="false" unit="个对象" class="sync-pagination" />
    <SourceSyncHealthDrawer v-if="selectedId" v-model:open="drawer" :object-id="selectedId" :workers-paused="workersPaused" @action="act" />
  </section>
</template>
<style scoped>
.source-sync { display: flex; flex-direction: column; flex: 1; min-height: 0; min-width: 0; height: 100%; }
.sync-toolbar, .sync-heading, .sync-tools { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; }
.sync-toolbar { justify-content: space-between; padding-bottom: 16px; flex: none; }
.sync-tools { margin-left: auto; }
.sync-search { width: 240px; max-width: 100%; }
.sync-tools :deep(.ant-input-number) { width: 88px; }
.sync-heading strong { font-size: var(--font-section); line-height: 22px; }
.sync-muted { color: var(--g8); font-size: var(--fs-12); }
.sync-viewport { flex: 1; min-height: 0; min-width: 0; overflow: auto; }
.sync-name { display:block; max-width:100%; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; border: 0; background: transparent; padding: 0; color: var(--blue); cursor: pointer; font: inherit; text-align: left; }
.sync-name:hover { text-decoration: underline; }
.sync-name:focus-visible { outline: 2px solid var(--blue); outline-offset: 4px; }
.sync-inline { display: flex; align-items: center; gap: 4px; min-width: 0; white-space: nowrap; overflow: hidden; }
.sync-inline > :first-child { flex: none; }
.sync-overlay-tag { flex: none; margin: 0; font-size: 12px; line-height: 18px; padding-inline: 5px; }
.sync-ellipsis { display:block; max-width:100%; min-width:0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sync-row-actions { display: flex; flex-wrap: nowrap; white-space: nowrap; gap: 0 4px; }
.sync-row-actions :deep(.ant-btn) { padding: 0 4px; }
.sync-pagination { flex: none; padding: 12px 0 0; }
</style>
