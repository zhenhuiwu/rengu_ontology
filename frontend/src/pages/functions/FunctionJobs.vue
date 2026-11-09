<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { currentApiContext, type RequestOptions } from '@/api/http';
import { controlFunctionJob, getFunctionJob, listFunctionJobs, type FunctionJob, type FunctionJobOperation } from '@/api/functions';
import { useReadonly } from '@/composables/useReadonly';
import AppPagination from '@/components/AppPagination.vue';
import RuntimeLineage from '@/pages/ontology/Lineage.vue';

const props = defineProps<{ functionId?: string; jobId?: string; refreshKey?: string }>();
const emit = defineEmits<{ select: [id: string] }>();
const { readonly, reason } = useReadonly();
const rows = ref<FunctionJob[]>([]), total = ref(0), page = ref(1), status = ref('');
const loading = ref(false), detailLoading = ref(false), busy = ref(false), error = ref(''), detailError = ref('');
const job = ref<FunctionJob>(), lineage = ref(false);
const labels: Record<string, string> = { queued: '排队中', submitting: '提交中', running: '运行中', cancel_requested: '取消待确认', succeeded: '成功', failed: '失败', cancelled: '已取消', unknown: '结果未知' };
const color = (value: string) => value === 'succeeded' ? 'success' : value === 'failed' ? 'error' : ['unknown', 'cancel_requested'].includes(value) ? 'warning' : ['running', 'submitting', 'queued'].includes(value) ? 'processing' : 'default';
const active = (value: FunctionJob) => ['queued', 'submitting', 'running', 'cancel_requested'].includes(value.status);
const context = () => JSON.stringify(currentApiContext());
let alive = true, listSeq = 0, detailSeq = 0, operationSeq = 0, timer: ReturnType<typeof setTimeout> | undefined;
function capture() {
  const ctx = { ...currentApiContext() }, key = context();
  const options: RequestOptions = { readonlyParams: false, query: { ver: ctx.ver, previewAs: ctx.previewAs }, headers: { 'X-Ontology-Id': ctx.ontologyId ?? '' } };
  return { options, current: () => alive && key === context() };
}
function stopPoll() { clearTimeout(timer); timer = undefined; }
function schedule() {
  stopPoll();
  if (busy.value || error.value || detailError.value || !(job.value && active(job.value) || rows.value.some(active))) return;
  const key = context();
  timer = setTimeout(() => { if (alive && key === context()) { void loadList(); if (job.value && active(job.value)) void loadDetail(true); } }, 3000);
}
async function loadList() {
  if (!props.functionId) return;
  const c = capture(), id = props.functionId, seq = ++listSeq;
  loading.value = true; error.value = '';
  try {
    const result = await listFunctionJobs(id, { page: page.value, size: 10, status: status.value }, c.options);
    if (!c.current() || seq !== listSeq || id !== props.functionId) return;
    rows.value = result.items; total.value = result.total; page.value = result.page;
  } catch (cause) { if (c.current() && seq === listSeq) error.value = (cause as Error).message; }
  finally { if (c.current() && seq === listSeq) { loading.value = false; schedule(); } }
}
async function loadDetail(quiet = false) {
  if (!props.jobId) return;
  const c = capture(), id = props.jobId, fn = props.functionId, seq = ++detailSeq;
  if (!quiet) detailLoading.value = true;
  detailError.value = '';
  try {
    const result = await getFunctionJob(id, c.options);
    if (!c.current() || seq !== detailSeq || id !== props.jobId || fn !== props.functionId) return;
    if (fn && result.functionId !== fn) throw new Error('该任务不属于当前函数');
    job.value = result;
  } catch (cause) { if (c.current() && seq === detailSeq) detailError.value = (cause as Error).message; }
  finally { if (c.current() && seq === detailSeq) { detailLoading.value = false; schedule(); } }
}
async function operate(operation: FunctionJobOperation) {
  if (readonly.value || busy.value || !job.value?.allowedOperations.includes(operation)) return;
  const c = capture(), id = job.value.id, fn = props.functionId, seq = ++operationSeq;
  busy.value = true; detailLoading.value = false; detailError.value = ''; stopPoll(); detailSeq++;
  try {
    const result = await controlFunctionJob(id, operation, c.options);
    if (!c.current() || seq !== operationSeq || id !== props.jobId || fn !== props.functionId) return;
    job.value = result; void loadList();
  } catch (cause) { if (c.current() && seq === operationSeq && id === props.jobId) detailError.value = (cause as Error).message; }
  finally { if (c.current() && seq === operationSeq) { busy.value = false; schedule(); } }
}
const can = (operation: FunctionJobOperation) => job.value?.allowedOperations.includes(operation);
const progress = computed(() => typeof job.value?.progress === 'number' ? job.value.progress : undefined);
watch(() => JSON.stringify([context(), props.functionId, status.value]), () => { listSeq++; rows.value = []; total.value = 0; page.value = 1; }, { flush: 'sync' });
watch(() => JSON.stringify([context(), props.functionId, status.value, page.value, props.refreshKey]), () => { void loadList(); }, { immediate: true });
watch(() => JSON.stringify([context(), props.functionId, props.jobId]), () => {
  stopPoll(); detailSeq++; operationSeq++; busy.value = false; detailLoading.value = false; job.value = undefined; detailError.value = ''; lineage.value = false;
  if (props.jobId) void loadDetail(); else schedule();
}, { immediate: true, flush: 'sync' });
onBeforeUnmount(() => { alive = false; listSeq++; detailSeq++; operationSeq++; stopPoll(); });
const columns = [{ title: '任务编号', key: 'id', dataIndex: 'id', width: 210 }, { title: '部署目标', key: 'target', width: 210 }, { title: '状态 / 进度', key: 'status', width: 170 }, { title: '开始时间', dataIndex: 'startedAt', width: 172 }, { title: '任务期限', dataIndex: 'deadlineAt', width: 172 }];
</script>

<template>
  <div v-if="functionId" class="function-jobs">
    <div class="job-toolbar"><a-select v-model:value="status" aria-label="任务状态" style="width:160px" :options="[{value:'',label:'全部状态'}, ...Object.entries(labels).map(([value,label]) => ({value,label}))]" /><a-button :loading="loading" @click="loadList">刷新任务</a-button></div>
    <a-alert v-if="error" type="error" :message="error" show-icon />
    <div class="job-table"><a-table size="small" row-key="id" :loading="loading" :data-source="rows" :columns="columns" :pagination="false" :scroll="{x:950}"><template #bodyCell="{column,record}">
      <a-button v-if="column.key==='id'" type="link" size="small" @click="emit('select',record.id)">{{record.id}}</a-button>
      <span v-else-if="column.key==='target'">{{record.targetKey}}<small>{{record.revision}} <template v-for="label in record.resourceLabels" :key="label"> · {{label}}</template></small></span>
      <span v-else-if="column.key==='status'"><a-tag :color="color(record.status)">{{labels[record.status]}}</a-tag><small v-if="record.progress!=null">{{record.progress}}%</small></span>
    </template></a-table></div>
    <AppPagination v-model:page="page" variant="simple" :total="total" :size="10" unit="个任务" />
  </div>
  <a-drawer :open="!!jobId" title="异步函数任务" :width="720" @close="emit('select','')">
    <a-spin v-if="detailLoading" /><a-alert v-if="detailError" type="error" :message="detailError" show-icon />
    <template v-if="job">
      <div class="job-toolbar"><a-tag :color="color(job.status)">{{labels[job.status]}}</a-tag><a-button :disabled="busy" @click="loadDetail()">刷新平台状态</a-button></div>
      <a-progress v-if="progress!==undefined" :percent="progress" :status="job.status==='failed'?'exception':job.status==='succeeded'?'success':'normal'" />
      <a-descriptions :column="1" size="small" bordered><a-descriptions-item label="任务编号">{{job.id}}</a-descriptions-item><a-descriptions-item label="函数">{{job.functionId}}</a-descriptions-item><a-descriptions-item label="部署目标">{{job.targetKey}} · {{job.revision}}<a-tag v-for="label in job.resourceLabels" :key="label">{{label}}</a-tag></a-descriptions-item><a-descriptions-item label="远程任务">{{job.remoteJobId||'尚未取得远程编号'}}</a-descriptions-item><a-descriptions-item label="开始 / 完成">{{job.startedAt}} / {{job.finishedAt||'—'}}</a-descriptions-item><a-descriptions-item label="任务期限">{{job.deadlineAt}}</a-descriptions-item><a-descriptions-item v-if="job.errorCode" label="错误码">{{job.errorCode}}</a-descriptions-item></a-descriptions>
      <p v-if="job.errorMessage" class="c-error">{{job.errorMessage}}</p>
      <p v-if="job.status==='unknown'" class="t-12 c-2">结果未知，请查询原任务并核对受理记录。原提交不会自动重发。</p>
      <p v-if="job.status==='cancel_requested'" class="t-12 c-2">取消意图已保存，正在等待远程服务确认。</p>
      <a-space wrap class="job-actions"><a-tooltip :title="reason"><a-button v-if="can('query')" :disabled="readonly||busy" :loading="busy" @click="operate('query')">查询原远程任务</a-button></a-tooltip><a-popconfirm v-if="can('cancel')" title="向原远程任务请求取消，并等待服务确认？" @confirm="operate('cancel')"><a-button danger :disabled="readonly||busy">请求取消</a-button></a-popconfirm><a-popconfirm v-if="can('resume')" title="服务端已证明任务从未外发，恢复原任务派发？" @confirm="operate('resume')"><a-button :disabled="readonly||busy">恢复原任务</a-button></a-popconfirm><a-button v-if="job.invocationId" @click="lineage=true">运行血缘</a-button></a-space>
      <a-alert v-if="job.resultUnavailable" type="warning" message="结果暂不可读取" :description="job.resultUnavailable" show-icon />
      <template v-if="job.status==='succeeded'&&!job.resultUnavailable"><h4>计算结果</h4><pre>{{JSON.stringify(job.result,null,2)}}</pre></template>
    </template>
  </a-drawer>
  <a-drawer :open="lineage&&!!job" title="运行血缘" :width="1280" @close="lineage=false"><div v-if="job&&lineage" class="job-lineage"><RuntimeLineage :runtime-root="{kind:'function',runId:job.invocationId}" /></div></a-drawer>
</template>

<style scoped>
.function-jobs { flex:1;min-height:0;display:flex;flex-direction:column;gap:12px; }
.job-toolbar { display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:12px; }
.job-table { flex:1;min-height:0;overflow:auto; }
.job-actions { margin-top:16px; }
small { display:block;color:var(--g6);font-size:12px; }
pre { background:var(--g2);border:var(--border);border-radius:4px;padding:12px;white-space:pre-wrap;overflow-wrap:anywhere; }
.job-lineage { height:calc(100vh - 120px);display:flex; }
</style>
