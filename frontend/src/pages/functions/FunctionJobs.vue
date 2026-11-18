<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { currentApiContext, type RequestOptions } from '@/api/http';
import { reviewFunctionJobNotAccepted, controlFunctionJob, getFunctionJob, listFunctionJobs, type FunctionJob, type FunctionJobOperation } from '@/api/functions';
import { useReadonly } from '@/composables/useReadonly';
import { useAuthStore } from '@/stores/auth';
import { useAppStore } from '@/stores/app';
import AppPagination from '@/components/AppPagination.vue';
import RuntimeLineage from '@/pages/ontology/Lineage.vue';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';

const auth=useAuthStore(),reviewNote=ref(''),reviewChecked=ref(false);
const app=useAppStore();
const props = defineProps<{ functionId?: string; jobId?: string; refreshKey?: string; drawerZIndex?: number }>();
const emit = defineEmits<{ select: [id: string] }>();
const { readonly, reason } = useReadonly();
const rows = ref<FunctionJob[]>([]), total = ref(0), page = ref(1), status = ref('');
const tableEl = ref<HTMLElement | null>(null);
const { size: pageSize } = useAdaptivePageSize({ container: tableEl, rowHeight: 58, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 50, onSizeChange: () => { page.value = 1; } });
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
    const result = await listFunctionJobs(id, { page: page.value, size: pageSize.value, status: status.value }, c.options);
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
async function confirmNotAccepted(){
  if(!job.value || !reviewChecked.value || reviewNote.value.trim().length<20 || readonly.value || busy.value)return;
  const c=capture(),id=job.value.id;busy.value=true;detailError.value='';stopPoll();
  try{const result=await reviewFunctionJobNotAccepted(job.value,reviewNote.value,c.options);if(c.current()&&props.jobId===id){job.value=result;reviewNote.value='';reviewChecked.value=false;}}
  catch(e){if(c.current())detailError.value=e instanceof Error?e.message:'核对未保存';}
  finally{if(c.current())busy.value=false;}
}
const can = (operation: FunctionJobOperation) => job.value?.allowedOperations.includes(operation);
const progress = computed(() => typeof job.value?.progress === 'number' ? job.value.progress : undefined);
watch(() => JSON.stringify([context(), props.functionId, status.value]), () => { listSeq++; rows.value = []; total.value = 0; page.value = 1; }, { flush: 'sync' });
watch(() => JSON.stringify([context(), props.functionId, status.value, page.value, pageSize.value, props.refreshKey]), () => { void loadList(); }, { immediate: true });
watch(() => JSON.stringify([context(), props.functionId, props.jobId]), () => {
  stopPoll(); detailSeq++; operationSeq++; busy.value = false; detailLoading.value = false; job.value = undefined; detailError.value = ''; lineage.value = false;reviewNote.value='';reviewChecked.value=false;
  if (props.jobId) void loadDetail(); else schedule();
}, { immediate: true, flush: 'sync' });
onBeforeUnmount(() => { alive = false; listSeq++; detailSeq++; operationSeq++; stopPoll(); });
const columns = fitColumns([{ title: '任务编号', key: 'id', width: 200 }, { title: '部署目标', key: 'target', width: 185 }, { title: '版本与资源', key: 'revision', width: 195 }, { title: '状态 / 进度', key: 'status', width: 140 }, { title: '开始时间', dataIndex: 'startedAt', width: 168 }, { title: '任务期限', dataIndex: 'deadlineAt', width: 168 }]).map(column => ({ ...column, ellipsis: true }));
</script>

<template>
  <div v-if="lineage && job && job.invocationId" class="job-lineage-wrap">
    <div class="lineage-bar">
      <button type="button" class="lineage-back" @click="lineage = false">← 返回任务详情</button>
      <span class="lineage-title">运行血缘 · <span class="num">{{ job.id }}</span></span>
    </div>
    <div class="job-lineage"><RuntimeLineage :runtime-root="{ kind: 'function', runId: job.invocationId || '' }" /></div>
  </div>
  <div v-if="functionId" v-show="!(lineage && job && job.invocationId)" class="function-jobs">
    <div class="job-toolbar"><a-select v-model:value="status" aria-label="任务状态" class="job-status" :options="[{value:'',label:'全部状态'}, ...Object.entries(labels).map(([value,label]) => ({value,label}))]" /><a-button :loading="loading" @click="loadList">刷新</a-button></div>
    <a-alert v-if="error" type="error" :message="error" show-icon />
    <div ref="tableEl" class="job-table paged-scroll"><a-table size="middle" row-key="id" :loading="loading" :data-source="rows" :columns="columns" :pagination="false" table-layout="fixed"><template #bodyCell="{column,record}">
      <a-button v-if="column.key==='id'" type="link" class="job-link num" :title="record.id" @click="emit('select',record.id)">{{record.id}}</a-button>
      <span v-else-if="column.key==='target'" class="job-ellipsis" :title="record.targetKey">{{record.targetKey}}</span>
      <span v-else-if="column.key==='revision'" class="t-12 c-3 job-ellipsis" :title="[record.revision,...record.resourceLabels].join(' · ')">{{[record.revision,...record.resourceLabels].join(' · ') || '—'}}</span>
      <span v-else-if="column.key==='status'" class="job-status-inline"><a-tag :color="color(record.status)">{{labels[record.status]}}</a-tag><span v-if="record.progress!=null" class="t-12 num c-2">{{record.progress}}%</span></span>
    </template></a-table></div>
    <AppPagination v-model:page="page" v-model:size="pageSize" :total="total" :empty="false" unit="个任务" />
  </div>
  <a-drawer :open="!!jobId && !(lineage && job && job.invocationId)" title="异步函数任务" :z-index="props.drawerZIndex ?? 1000" :width="'min(720px, 100vw)'" @close="emit('select','')">
    <div class="job-detail">
      <a-spin v-if="detailLoading" /><a-alert v-if="detailError" type="error" :message="detailError" show-icon />
      <template v-if="job">
        <div class="job-toolbar"><a-tag :color="color(job.status)">{{labels[job.status]}}</a-tag><a-button :disabled="busy" @click="loadDetail()">刷新状态</a-button></div>
        <a-progress v-if="progress!==undefined" :percent="progress" :status="job.status==='failed'?'exception':job.status==='succeeded'?'success':'normal'" />
        <a-alert v-if="job.status==='unknown'" type="warning" message="结果未知" description="请查询原任务并核对受理记录。原提交不会自动重发。" show-icon />
        <a-alert v-if="job.status==='cancel_requested'" type="warning" message="取消待确认" description="取消意图已保存，正在等待远程服务确认。" show-icon />
        <a-alert v-if="job.errorCode||job.errorMessage" type="error" :message="job.errorCode||'任务执行异常'" :description="job.errorMessage" show-icon />
        <section class="job-section">
          <h4 class="t-14">任务信息</h4>
          <a-descriptions :column="{xs:1,sm:2}" size="small">
            <a-descriptions-item label="任务编号" :span="2"><span class="job-value num">{{job.id}}</span></a-descriptions-item>
            <a-descriptions-item label="函数"><span class="job-value">{{job.functionId}}</span></a-descriptions-item>
            <a-descriptions-item label="函数版本">{{job.version}}</a-descriptions-item>
            <a-descriptions-item label="开始时间">{{job.startedAt}}</a-descriptions-item>
            <a-descriptions-item label="完成时间">{{job.finishedAt||'—'}}</a-descriptions-item>
            <a-descriptions-item label="任务期限" :span="2">{{job.deadlineAt}}</a-descriptions-item>
          </a-descriptions>
        </section>
        <section class="job-section">
          <h4 class="t-14">部署与受理</h4>
          <a-descriptions :column="{xs:1,sm:2}" size="small">
            <a-descriptions-item label="部署目标"><span class="job-value">{{job.targetKey}}</span></a-descriptions-item>
            <a-descriptions-item label="部署版本"><span class="job-value">{{job.revision}}</span></a-descriptions-item>
            <a-descriptions-item v-if="job.resourceLabels.length" label="资源标签" :span="2"><div class="job-labels"><a-tag v-for="label in job.resourceLabels" :key="label">{{label}}</a-tag></div></a-descriptions-item>
            <a-descriptions-item label="远程任务" :span="2"><span class="job-value num">{{job.remoteJobId||'尚未取得远程编号'}}</span></a-descriptions-item>
          </a-descriptions>
        </section>
        <a-space wrap class="job-actions"><a-tooltip :title="reason"><a-button v-if="can('query')" :disabled="readonly||busy" :loading="busy" @click="operate('query')">查询原远程任务</a-button></a-tooltip><a-popconfirm v-if="can('cancel')" title="向原远程任务请求取消，并等待服务确认？" @confirm="operate('cancel')"><a-button danger :disabled="readonly||busy">请求取消</a-button></a-popconfirm><a-popconfirm v-if="can('resume')" title="服务端已证明任务从未外发，恢复原任务派发？" @confirm="operate('resume')"><a-button :disabled="readonly||busy">恢复原任务</a-button></a-popconfirm><a-button v-if="job.invocationId" @click="lineage=true">运行血缘</a-button></a-space>
        <section v-if="job.status==='unknown' && job.controlEvidence?.lastQuery?.status==='not_found' && !job.remoteJobId && (app.workspace?.role==='owner'||auth.user?.functionPermissions?.functions==='manage')" class="job-section"><h4 class="t-14">登记未受理核对</h4><p>仅收到“未找到”不能证明未执行。请先在计算服务端核对原请求，再登记依据；原任务和查询回执保留。</p><a-textarea v-model:value="reviewNote" :rows="3" :maxlength="2000" :disabled="readonly||busy" placeholder="说明核对的服务记录与依据，不要填写凭据" /><a-checkbox v-model:checked="reviewChecked" :disabled="readonly||busy">我已在服务端确认原请求未被受理</a-checkbox><a-button :disabled="readonly||busy||!reviewChecked||reviewNote.trim().length<20" :loading="busy" @click="confirmNotAccepted">保存核对结果，终结原请求</a-button></section><section v-if="job.controlEvidence?.review" class="job-section"><h4 class="t-14">人工核对记录</h4><p>{{job.controlEvidence.review.note}}</p><small>{{job.controlEvidence.review.by}} · {{job.controlEvidence.review.at}}</small></section><a-alert v-if="job.resultUnavailable" type="warning" message="结果暂不可读取" :description="job.resultUnavailable" show-icon />
        <section v-if="job.status==='succeeded'&&!job.resultUnavailable" class="job-section"><h4 class="t-14">计算结果</h4><pre class="t-12">{{JSON.stringify(job.result,null,2)}}</pre></section>
      </template>
    </div>
  </a-drawer>
</template>

<style scoped>
.function-jobs, .job-lineage-wrap { flex:1;min-width:0;min-height:0;display:flex;flex-direction:column;gap:16px; }
.lineage-bar { flex:none;display:flex;align-items:center;gap:12px;padding-bottom:10px;border-bottom:1px solid var(--line-subtle, var(--g4)); }
.lineage-back { padding:0;border:0;background:transparent;color:var(--text-3);font:inherit;cursor:pointer; }
.lineage-back:hover { color:var(--text-1); }
.lineage-title { font-weight:600;color:var(--text-1); }
.job-toolbar { display:flex;flex:none;justify-content:space-between;align-items:center;gap:16px; }
.job-toolbar :deep(.ant-tag) { margin:0; }
.job-table :deep(.ant-table-thead > tr > th) { color:var(--g8);font-weight:400; }
.job-link { display:block;max-width:100%;height:auto;padding:0;text-align:left; }
.job-link :deep(span),.job-ellipsis { display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap; }
.job-link :deep(span) { max-width:100%; }
.job-cell { min-width:0;line-height:22px; }
.job-cell small { margin-top:2px; }
.job-status { width:152px; }
.job-detail { display:flex;flex-direction:column;gap:var(--space-4); }
.job-section h4 { margin:0 0 var(--space-3);font-size:var(--font-section);line-height:22px;font-weight:var(--fw-strong); }
.job-section :deep(.ant-descriptions-item-label) { color:var(--g8); }
.job-value { overflow-wrap:anywhere; }
.job-labels { display:flex;flex-wrap:wrap;gap:6px; }
.job-labels :deep(.ant-tag) { margin:0;max-width:100%;white-space:normal;overflow-wrap:anywhere; }
.job-actions { padding-top:16px;border-top:var(--border); }
.job-status-inline { display:inline-flex;align-items:center;gap:6px;white-space:nowrap; }
.job-status-inline :deep(.ant-tag) { margin:0; }
.job-section small { display:block;color:var(--g8); }
pre { margin:0;max-height:360px;overflow:auto;background:var(--g2);border:var(--border);border-radius:var(--radius);padding:16px;white-space:pre-wrap;overflow-wrap:anywhere; }
.job-lineage { flex:1;min-height:420px;display:flex; }
</style>
