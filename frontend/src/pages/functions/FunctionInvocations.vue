<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue';
import { LeftOutlined } from '@ant-design/icons-vue';
import { currentApiContext, type RequestOptions } from '@/api/http';
import { functionInvocations, type FunctionInvocation } from '@/api/functions';
import AppPagination from '@/components/AppPagination.vue';
import Disclosure from '@/components/Disclosure.vue';
import StatusDot from '@/components/StatusDot.vue';
import RuntimeLineage from '@/pages/ontology/Lineage.vue';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';

const props = defineProps<{ functionId: string; refreshKey?: string }>();
const rows = ref<FunctionInvocation[]>([]), total = ref(0), page = ref(1), loading = ref(false), error = ref('');
const kind = ref(''), status = ref(''), selected = ref<FunctionInvocation>();
const runtimeRecord = ref<FunctionInvocation>();
const tableEl = ref<HTMLElement | null>(null);
const { size: pageSize } = useAdaptivePageSize({ container: tableEl, rowHeight: 58, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 50, onSizeChange: () => { page.value = 1; } });
let sequence = 0, alive = true;
onBeforeUnmount(() => { alive = false; sequence++; });
const context = () => JSON.stringify(currentApiContext());
const labels: Record<string, string> = { api: '机器调用', action: '动作', rule: '规则', automation: '自动化', test: '测试', trial: '试跑 / 预检', internal: '内部调用', running: '执行中', succeeded: '成功', failed: '失败', unknown: '结果未知' };
const tones: Record<string, 'running' | 'normal' | 'error' | 'warning'> = { running: 'running', succeeded: 'normal', failed: 'error', unknown: 'warning' };
watch(() => [props.functionId, context(), kind.value, status.value], () => { page.value = 1; selected.value = undefined; runtimeRecord.value = undefined; total.value = 0; });
watch(() => JSON.stringify([props.functionId, props.refreshKey, context(), kind.value, status.value, page.value, pageSize.value]), () => { void load(); }, { immediate: true });
async function load() {
  const request = ++sequence, ctx = { ...currentApiContext() }, key = JSON.stringify(ctx), id = props.functionId;
  loading.value = true; error.value = ''; rows.value = [];
  const options: RequestOptions = { readonlyParams: false, query: { ver: ctx.ver, previewAs: ctx.previewAs }, headers: { 'X-Ontology-Id': ctx.ontologyId ?? '' } };
  try {
    const result = await functionInvocations(id, { page: page.value, size: pageSize.value, kind: kind.value, status: status.value }, options);
    if (!alive || request !== sequence || key !== context() || id !== props.functionId) return;
    rows.value = result.items; total.value = result.total; page.value = result.page;
  } catch (e) { if (alive && request === sequence && key === context()) { error.value = e instanceof Error ? e.message : '调用记录读取失败'; total.value = 0; } }
  finally { if (alive && request === sequence) loading.value = false; }
}
const columns = fitColumns([{ title: '调用编号', key: 'id', width: 185 }, { title: '运行模式', key: 'mode', width: 112 }, { title: '来源', key: 'origin', width: 100 }, { title: '关联标识', key: 'originRef', width: 150 }, { title: '开始时间', dataIndex: 'startedAt', width: 168 }, { title: '状态', key: 'status', width: 100 }, { title: '次数', key: 'count', width: 88 }, { title: '耗时', key: 'elapsed', width: 92 }, { title: '结果', key: 'result', width: 170 }]).map(column => ({ ...column, ellipsis: true }));
</script>
<template>
  <div v-if="runtimeRecord" class="invocation-lineage-wrap">
    <div class="lineage-bar">
      <button type="button" class="lineage-back" @click="runtimeRecord = undefined"><LeftOutlined aria-hidden="true" />返回调用记录</button>
      <span class="lineage-title">运行血缘 · <span class="num">{{ runtimeRecord.id }}</span></span>
    </div>
    <div class="invocation-lineage"><RuntimeLineage :runtime-root="{ kind: 'function', runId: runtimeRecord.id }" /></div>
  </div>
  <div v-show="!runtimeRecord" class="function-invocations">
    <div class="invocation-toolbar">
      <div class="invocation-filters">
        <a-select v-model:value="kind" aria-label="调用来源" class="invocation-kind" :options="[{value:'',label:'全部来源'}, ...['api','action','rule','automation','test','trial','internal'].map(value => ({value,label:labels[value]}))]" />
        <a-select v-model:value="status" aria-label="调用状态" class="invocation-status" :options="[{value:'',label:'全部状态'}, ...['running','succeeded','failed','unknown'].map(value => ({value,label:labels[value]}))]" />
      </div>
      <a-button :loading="loading" @click="load">刷新</a-button>
    </div>
    <a-alert v-if="error" type="error" show-icon :message="error" />
    <div ref="tableEl" class="invocation-table paged-scroll"><a-table size="middle" row-key="id" :loading="loading" :columns="columns" :data-source="rows" :pagination="false" table-layout="fixed">
      <template #bodyCell="{column,record}">
        <a-button v-if="column.key === 'id'" type="link" class="record-link num" :title="record.id" @click="selected = record">{{ record.id }}</a-button>
        <span v-else-if="column.key === 'mode'" class="t-12 c-2">{{ record.runtimeMode === 'remote_job' ? '远程异步任务' : record.runtimeMode === 'remote_http' ? '受控远程' : '本地计算' }}</span>
        <span v-else-if="column.key === 'origin'">{{ labels[record.kind] ?? record.kind }}</span>
        <span v-else-if="column.key === 'originRef'" class="t-12 num c-3 record-ellipsis" :title="record.origin.runId || record.origin.ruleId || record.origin.actionId">{{ record.origin.runId || record.origin.ruleId || record.origin.actionId || '独立调用' }}</span>
        <StatusDot v-else-if="column.key === 'status'" :tone="tones[record.status] ?? 'normal'" :text="labels[record.status]" />
        <span v-else-if="column.key === 'count'" class="num">{{ record.countFinal ? '' : '至少 ' }}{{ record.callCount }} 次</span>
        <span v-else-if="column.key === 'elapsed'" class="t-12 num c-2">{{ record.elapsedMs === null ? '—' : `${record.elapsedMs} ms` }}</span>
        <span v-else-if="column.key === 'result'" class="record-ellipsis" :title="record.errorCode || undefined" :class="{'c-error':record.errorCode}">{{ record.errorCode || (record.status === 'succeeded' ? `${record.successCount} 次成功` : '尚无完成证据') }}</span>
      </template>
    </a-table></div>
    <AppPagination v-model:page="page" v-model:size="pageSize" :total="total" :empty="false" unit="条记录" />
    <a-drawer :open="!!selected && !runtimeRecord" title="函数调用记录" :z-index="1000" :width="'min(720px, 100vw)'" @close="selected = undefined">
      <div v-if="selected" class="invocation-detail">
        <div class="detail-heading"><StatusDot :tone="tones[selected.status] ?? 'normal'" :text="labels[selected.status]" /><a-button @click="runtimeRecord = selected">查看运行血缘</a-button></div>
        <a-alert v-if="selected.status === 'unknown'" type="warning" show-icon message="结果未知" description="请核对原调用及受理记录，确认最终状态后再进行后续操作。" />
        <a-alert v-if="selected.errorCode" type="error" show-icon :message="selected.errorCode" />
        <section class="detail-section">
          <h4 class="t-14">调用信息</h4>
          <a-descriptions :column="{xs:1,sm:2}" size="small">
            <a-descriptions-item label="调用编号" :span="2"><span class="detail-value num">{{ selected.id }}</span></a-descriptions-item>
            <a-descriptions-item label="函数"><span class="detail-value">{{ selected.functionId }}</span></a-descriptions-item>
            <a-descriptions-item label="版本">{{ selected.version }}</a-descriptions-item>
            <a-descriptions-item label="开始时间">{{ selected.startedAt }}</a-descriptions-item>
            <a-descriptions-item label="完成时间">{{ selected.finishedAt || '—' }}</a-descriptions-item>
            <a-descriptions-item label="调用来源">{{ labels[selected.kind] ?? selected.kind }}</a-descriptions-item>
            <a-descriptions-item label="耗时">{{ selected.elapsedMs === null ? '—' : `${selected.elapsedMs} ms` }}</a-descriptions-item>
            <a-descriptions-item label="调用次数" :span="2">{{ selected.countFinal ? '' : '至少 ' }}{{ selected.callCount }} 次 · 成功 {{ selected.successCount }} · 失败 {{ selected.failureCount }}</a-descriptions-item>
          </a-descriptions>
        </section>
        <section class="detail-section"><h4 class="t-14">调用来源</h4><pre class="t-12">{{ JSON.stringify(selected.origin, null, 2) }}</pre></section>
        <section class="detail-section"><h4 class="t-14">输入摘要</h4><pre class="t-12">{{ JSON.stringify(selected.inputSummary, null, 2) }}</pre></section>
        <section class="detail-section"><h4 class="t-14">结果摘要</h4><pre class="t-12">{{ JSON.stringify(selected.resultSummary, null, 2) }}</pre></section>
        <Disclosure title="统计口径与限制">
          <p class="record-note-p">规则批量按函数调用合同及同一来源合并记录，显示实际尝试与完成次数，整轮上限 40,004 次。测试与预检不计生产统计。</p>
        </Disclosure>
      </div>
    </a-drawer>
  </div>
</template>
<style scoped>
.function-invocations, .invocation-lineage-wrap { flex:1; min-width:0; min-height:0; display:flex; flex-direction:column; gap:16px; }
.lineage-bar { flex:none; display:flex; align-items:center; gap:12px; padding-bottom:10px; border-bottom:1px solid var(--line-subtle, var(--g4)); }
.lineage-back { display:inline-flex; align-items:center; gap:4px; padding:0; border:0; background:transparent; color:var(--text-3); font:inherit; cursor:pointer; }
.lineage-back:hover { color:var(--text-1); }
.lineage-title { font-weight:600; color:var(--text-1); }
.invocation-toolbar { display:flex; flex:none; align-items:center; justify-content:space-between; gap:16px; }
.invocation-filters { display:flex; min-width:0; align-items:center; gap:12px; }
.invocation-kind { width:152px; }
.invocation-status { width:132px; }
.invocation-table :deep(.ant-table-thead > tr > th) { color:var(--g8); font-weight:400; }
.record-cell { min-width:0; line-height:22px; }
.record-link { display:block; max-width:100%; height:auto; padding:0; text-align:left; }
.record-link :deep(span), .record-ellipsis { display:block; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.record-link :deep(span) { max-width:100%; }
.record-cell small { margin-top:2px; }
.invocation-detail { display:flex; flex-direction:column; gap:var(--space-4); }
.detail-heading { display:flex; align-items:center; justify-content:space-between; gap:16px; }
.detail-section h4 { margin:0 0 var(--space-3); font-size:var(--font-section); line-height:22px; font-weight:var(--fw-strong); }
.detail-section :deep(.ant-descriptions-item-label) { color:var(--g8); }
.detail-value { overflow-wrap:anywhere; }
.record-note-p { margin:0; color:var(--text-3); font-size:var(--font-secondary); line-height:1.6; }
.invocation-lineage { flex:1; min-height:420px; display:flex; }
.detail-section small { display:block; color:var(--g8); }
pre { margin:0; max-height:320px; overflow:auto; background:var(--g2); border:var(--border); border-radius:var(--radius); padding:16px; overflow-wrap:anywhere; white-space:pre-wrap; }
@media (max-width:520px) { .invocation-filters { flex:1; gap:8px; } .invocation-kind,.invocation-status { width:auto; min-width:0; flex:1; } .invocation-toolbar { gap:8px; } }
</style>
