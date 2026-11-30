<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue';
import { currentApiContext } from '@/api/http';
import { getSourceSyncHealth, probeSourceRead, type SourceSyncHealth } from '@/api/sourceSync';
import { useReadonly } from '@/composables/useReadonly';
import { formatDateTime } from '@/utils/dateTime';
import { fitColumns } from '@/tableColumns';

const props = defineProps<{ objectId: string; workersPaused?: boolean }>();
const open = defineModel<boolean>('open', { default: false });
const emit = defineEmits<{ action: [action: SourceSyncHealth['actions'][number], health: SourceSyncHealth] }>();
const { readonly } = useReadonly();
const health = ref<SourceSyncHealth>(), loading = ref(false), error = ref(''), probing = ref(false);
const probe = ref<Awaited<ReturnType<typeof probeSourceRead>>>(), probeError = ref('');
const context = () => JSON.stringify(currentApiContext());
const labels = { ready: '读取就绪', partial: '部分镜像可读', blocked: '读取未就绪' };
const colors = { ready: 'success', partial: 'warning', blocked: 'error' };
const syncLabels: Record<string, string> = { not_installed: '未配置', installed: '待启用', snapshot: '建立基线', catching_up: '追赶增量', streaming: '持续同步', paused: '已暂停', reconnecting: '正在重连', failed: '同步失败' };
const factLabels = { snapshot: '镜像快照', committed_row_images: '已提交的逐行前后值', current_row_refresh: '变更通知后读取当前行', native: '原生查询' };
const observation = computed(() => health.value?.cdc.positionObservation);
const observationText = computed(() => {
  const state = observation.value?.state;
  if (health.value?.cdc.captureMode === 'trigger') return state === 'caught_up' ? '该次观测没有待处理变更' : state === 'behind' ? '该次观测仍有待处理变更' : '尚未测得源队列状态';
  return state === 'caught_up' ? '已追至该次观测水位' : state === 'behind' ? '尚未追至该次观测水位' : '尚未测得，不能确认已追平';
});
const time = (value?: string | null) => value ? formatDateTime(value) : '—';
const position = (value?: { file: string; position: number } | null) => value ? `${value.file} : ${value.position}` : '未测得';
let sequence = 0, disposed = false, loadKey = '';
watch(() => [open.value, props.objectId, context()], () => {
  if (open.value && props.objectId) void load();
  else { ++sequence; health.value = undefined; loading.value = false; probing.value = false; }
}, { immediate: true });
onScopeDispose(() => { disposed = true; ++sequence; });
async function load() {
  if (disposed || !open.value || !props.objectId) return;
  const requestKey = JSON.stringify([context(), props.objectId]);
  if (loading.value && requestKey === loadKey) return;
  const n = ++sequence, key = context(), id = props.objectId;
  loadKey = requestKey;
  const current = () => !disposed && n === sequence && key === context() && id === props.objectId && open.value;
  health.value = undefined; error.value = ''; probe.value = undefined; probeError.value = ''; loading.value = true; probing.value = false;
  try { const result = await getSourceSyncHealth(id); if (current()) health.value = result; }
  catch (e) { if (current()) error.value = e instanceof Error ? e.message : '诊断加载失败'; }
  finally { if (n === sequence) loading.value = false; }
}
async function readCheck() {
  if (disposed || !open.value || health.value?.objectId !== props.objectId || !health.value?.binding.version || health.value.readState === 'blocked' || probing.value || readonly.value) return;
  const n = sequence, key = context(), id = props.objectId, version = health.value.binding.version;
  const current = () => !disposed && n === sequence && key === context() && id === props.objectId && open.value;
  probing.value = true; probe.value = undefined; probeError.value = '';
  try { const result = await probeSourceRead(id, version); if (current()) probe.value = result; }
  catch (e) { if (current()) probeError.value = e instanceof Error ? e.message : '读取检查失败'; }
  finally { if (n === sequence) probing.value = false; }
}
function act(action: SourceSyncHealth['actions'][number]) {
  if (disposed || !open.value || !health.value || health.value.objectId !== props.objectId || (!['history', 'open_object'].includes(action) && readonly.value)) return;
  if (props.workersPaused && ['restart_mirror', 'resume_mirror'].includes(action)) return;
  const current = health.value; open.value = false; emit('action', action, current);
}
</script>
<template>
  <a-drawer v-model:open="open" title="同步诊断" :width="'min(760px, 100vw)'" :body-style="{ padding: 0, overflowY: 'auto' }">
    <div class="health-drawer">
      <a-alert v-if="error" type="error" :message="error" show-icon><template #action><a-button size="small" @click="load">重试</a-button></template></a-alert>
      <a-skeleton v-if="loading" active :paragraph="{ rows: 8 }" />
      <template v-else-if="health">
        <header class="health-title"><div><h2>{{ health.name }}</h2></div><a-tag :color="colors[health.readState]">{{ labels[health.readState] }}</a-tag></header>
        <div class="health-chain" aria-label="数据读取链路"><span>{{ health.source.schema && health.source.table ? `${health.source.schema}.${health.source.table}` : '未绑定源表' }}</span><span aria-hidden="true">→</span><span>读取授权 {{ health.binding.version ? `v${health.binding.version}` : '未配置' }}</span><span aria-hidden="true">→</span><span>{{ health.mirror.complete ? '完整镜像' : '镜像待就绪' }}</span><span aria-hidden="true">→</span><span>{{ labels[health.readState] }}</span></div>
        <section v-if="health.issues.length" aria-label="诊断问题"><h3>需要处理</h3><div v-for="issue in health.issues" :key="issue.code" class="health-issue"><a-tag :color="issue.blocksRead ? 'error' : 'warning'">{{ issue.blocksRead ? '阻止读取' : '同步异常' }}</a-tag><div><div>{{ issue.message }}</div><small class="health-muted">{{ issue.code }}</small></div></div></section>
        <section><h3>数据状态</h3><a-descriptions :column="2" size="small" class="health-description">
          <a-descriptions-item label="读取范围">{{ health.readState === 'partial' ? '已提交的部分镜像' : health.readState === 'ready' ? '完整镜像' : '暂不可查询' }}</a-descriptions-item>
          <a-descriptions-item label="事实语义">{{ factLabels[health.factMode] }}</a-descriptions-item>
          <a-descriptions-item label="最近核验">{{ time(health.mirror.dataCheckedAt) }}</a-descriptions-item>
          <a-descriptions-item label="镜像写入">{{ time(health.mirror.dataUpdatedAt) }}</a-descriptions-item>
          <a-descriptions-item label="基线发布">{{ time(health.mirror.dataPublishedAt) }}</a-descriptions-item>
          <a-descriptions-item label="基线扫描">{{ health.mirror.processed }} 行</a-descriptions-item>
          <a-descriptions-item label="增量状态">{{ health.binding.declaredUniqueKey ? '视图仅支持镜像' : syncLabels[health.cdc.phase] || health.cdc.phase }}</a-descriptions-item>
          <a-descriptions-item label="冲突策略">{{ health.overlay?.editable ? '用户编辑优先' : '源系统优先' }}</a-descriptions-item>
          <a-descriptions-item label="采集心跳">{{ time(health.cdc.heartbeatAt) }}</a-descriptions-item>
          <a-descriptions-item label="最近应用">{{ time(health.cdc.lastAppliedAt) }}</a-descriptions-item>
          <a-descriptions-item label="待处理变更">{{ health.cdc.pendingCount ?? '未测得' }}</a-descriptions-item>
          <a-descriptions-item v-if="health.overlay?.editable" label="本地覆盖行数">修改 {{ health.overlay.editedRows }} · 新建 {{ health.overlay.createdRows }} · 删除 {{ health.overlay.deletedRows }}</a-descriptions-item>
        </a-descriptions></section>
        <section v-if="health.overlay?.recentConflicts?.length" aria-label="同字段冲突记录">
          <h3>同字段冲突记录</h3>
          <a-table size="small" :pagination="false" table-layout="fixed" :row-key="(r: { field: string; runId: string | null; editedAt: string | null }) => `${r.field}-${r.runId || ''}-${r.editedAt || ''}`" :data-source="health.overlay.recentConflicts" :columns="fitColumns([{ title: '冲突属性', dataIndex: 'name', key: 'name' }, { title: '来源动作', key: 'runId', width: 150 }, { title: '编辑时间', key: 'editedAt', width: 165 }]).map(column => ({ ...column, ellipsis: true }))">
            <template #bodyCell="{ column, record }">
              <span v-if="column.key === 'runId'" class="num">{{ record.runId || '—' }}</span>
              <span v-else-if="column.key === 'editedAt'" class="num">{{ time(record.editedAt) }}</span>
            </template>
          </a-table>
        </section>
        <section v-if="health.cdc.installed"><h3>{{ health.cdc.captureMode === 'trigger' ? '源队列观测' : '消费水位' }}</h3><a-descriptions :column="1" size="small" class="health-description">
          <a-descriptions-item label="授权／订阅版本">{{ health.binding.version ?? '—' }} ／ {{ health.cdc.subscriptionVersion ?? '—' }}</a-descriptions-item>
          <a-descriptions-item label="水位观测时间">{{ time(observation?.observedAt) }}</a-descriptions-item>
          <a-descriptions-item label="观测结果">{{ observationText }}</a-descriptions-item>
          <template v-if="health.cdc.captureMode === 'binlog'"><a-descriptions-item label="源观测位置">{{ position(health.cdc.observedSourcePosition) }}</a-descriptions-item><a-descriptions-item label="已提交游标">{{ position(health.cdc.sourceCommitPosition) }}</a-descriptions-item></template>
        </a-descriptions></section>
        <section><h3>字段绑定</h3><a-table size="small" :pagination="{ pageSize: 4, showSizeChanger: false, hideOnSinglePage: true }" table-layout="fixed" row-key="api" :data-source="health.binding.fields" :columns="fitColumns([{ title: '对象属性', key: 'name', dataIndex: 'name' }, { title: '源字段', dataIndex: 'source' }, { title: '类型', dataIndex: 'type', width: 100 }]).map(column => ({ ...column, ellipsis: true }))"><template #bodyCell="{ column, record }"><template v-if="column.key === 'name'">{{ record.name }} <a-tag v-if="record.primary">主键</a-tag><a-tag v-else-if="record.writable" color="blue">可编辑</a-tag></template></template></a-table></section>
        <section><div class="health-check"><h3>读取检查</h3><a-button :loading="probing" :disabled="readonly || health.readState === 'blocked' || !health.binding.version" @click="readCheck">检查对象读取</a-button></div><a-alert v-if="probeError" type="error" :message="probeError" show-icon /><a-alert v-else-if="probe" type="success" :message="probe.message" :description="time(probe.checkedAt)" show-icon /></section>
        <footer class="health-actions"><a-button @click="load">刷新诊断</a-button><a-button v-if="health.actions.includes('history')" @click="act('history')">同步记录</a-button><a-button @click="act('open_object')">对象定义</a-button><a-button :disabled="readonly" @click="act('configure_binding')">读取授权</a-button><a-button v-if="health.actions.includes('configure_cdc')" :disabled="readonly" @click="act('configure_cdc')">配置 CDC</a-button><a-button v-if="health.actions.includes('resume_mirror')" type="primary" :disabled="readonly || workersPaused" @click="act('resume_mirror')">继续同步</a-button><a-button v-else-if="health.actions.includes('restart_mirror')" type="primary" :disabled="readonly || workersPaused" @click="act('restart_mirror')">{{ health.mirror.complete ? '更新镜像' : '建立镜像' }}</a-button></footer>
      </template>
    </div>
  </a-drawer>
</template>
<style scoped>
.health-drawer { padding: var(--detail-body-padding); min-width: 0; color: var(--g10); }
.health-title, .health-check { display: flex; align-items: center; justify-content: space-between; gap: 16px; }
.health-title h2 { margin: 0 0 var(--space-1); font-size: var(--font-page); line-height: 26px; overflow-wrap: anywhere; }
.health-muted { color: var(--g8); overflow-wrap: anywhere; }
.health-chain { display: flex; flex-wrap: wrap; gap: var(--space-2); align-items: center; margin: var(--space-4) 0; padding: var(--space-3) 0; border-block: var(--border); font-size: var(--font-caption); overflow-wrap: anywhere; }
section { margin-top: var(--space-4); min-width: 0; }
h3 { margin: 0 0 var(--space-3); font-size: var(--font-section); line-height: 22px; font-weight: var(--fw-strong); }
.health-issue { display: flex; align-items: flex-start; gap: 8px; padding: 12px 0; border-bottom: var(--border); overflow-wrap: anywhere; }
.health-issue :deep(.ant-tag) { flex: none; }
.health-description :deep(.ant-descriptions-view > table) { width: 100%; table-layout: fixed; }
.health-description :deep(.ant-descriptions-item-content) { overflow-wrap: anywhere; }
.health-check { margin-bottom: 12px; }
.health-check h3 { margin: 0; }
.health-actions { display: flex; flex-wrap: wrap; gap: var(--space-2); padding-top: var(--space-4); }
</style>
