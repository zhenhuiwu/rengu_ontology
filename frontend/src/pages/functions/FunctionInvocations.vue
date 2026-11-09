<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue';
import { currentApiContext, type RequestOptions } from '@/api/http';
import { functionInvocations, type FunctionInvocation } from '@/api/functions';
import AppPagination from '@/components/AppPagination.vue';
import RuntimeLineage from '@/pages/ontology/Lineage.vue';

const props = defineProps<{ functionId: string; refreshKey?: string }>();
const rows = ref<FunctionInvocation[]>([]), total = ref(0), page = ref(1), loading = ref(false), error = ref('');
const kind = ref(''), status = ref(''), selected = ref<FunctionInvocation>();
const runtimeRecord = ref<FunctionInvocation>();
const SIZE = 10;
let sequence = 0, alive = true;
onBeforeUnmount(() => { alive = false; sequence++; });
const context = () => JSON.stringify(currentApiContext());
const labels: Record<string, string> = { api: '机器调用', action: '动作', rule: '规则', automation: '自动化', test: '测试', trial: '试跑 / 预检', internal: '内部调用', running: '执行中', succeeded: '成功', failed: '失败', unknown: '结果未知' };
const colors = { running: 'processing', succeeded: 'success', failed: 'error', unknown: 'warning' };
watch(() => [props.functionId, context(), kind.value, status.value], () => { page.value = 1; selected.value = undefined; runtimeRecord.value = undefined; total.value = 0; });
watch(() => JSON.stringify([props.functionId, props.refreshKey, context(), kind.value, status.value, page.value]), () => { void load(); }, { immediate: true });
async function load() {
  const request = ++sequence, ctx = { ...currentApiContext() }, key = JSON.stringify(ctx), id = props.functionId;
  loading.value = true; error.value = ''; rows.value = [];
  const options: RequestOptions = { readonlyParams: false, query: { ver: ctx.ver, previewAs: ctx.previewAs }, headers: { 'X-Ontology-Id': ctx.ontologyId ?? '' } };
  try {
    const result = await functionInvocations(id, { page: page.value, size: SIZE, kind: kind.value, status: status.value }, options);
    if (!alive || request !== sequence || key !== context() || id !== props.functionId) return;
    rows.value = result.items; total.value = result.total; page.value = result.page;
  } catch (e) { if (alive && request === sequence && key === context()) { error.value = e instanceof Error ? e.message : '调用记录读取失败'; total.value = 0; } }
  finally { if (alive && request === sequence) loading.value = false; }
}
const columns = [{ title: '调用编号', dataIndex: 'id', key: 'id', width: 210, ellipsis: true }, { title: '执行方式', key: 'runtime', width: 150 }, { title: '来源', key: 'origin', width: 170 }, { title: '开始时间', dataIndex: 'startedAt', width: 172 }, { title: '状态', key: 'status', width: 96 }, { title: '次数 / 耗时', key: 'count', width: 130 }, { title: '结果', key: 'result', ellipsis: true }];
</script>
<template>
  <div class="function-invocations">
    <div class="invocation-toolbar"><a-space>
      <a-select v-model:value="kind" style="width:160px" :options="[{value:'',label:'全部来源'}, ...['api','action','rule','automation','test','trial','internal'].map(value => ({value,label:labels[value]}))]" />
      <a-select v-model:value="status" style="width:140px" :options="[{value:'',label:'全部状态'}, ...['running','succeeded','failed','unknown'].map(value => ({value,label:labels[value]}))]" />
    </a-space><a-button :loading="loading" @click="load">刷新</a-button></div>
    <a-alert v-if="error" type="error" show-icon :message="error" />
    <div class="invocation-table"><a-table size="small" row-key="id" :loading="loading" :columns="columns" :data-source="rows" :pagination="false" :scroll="{x:1000}">
      <template #bodyCell="{column,record}">
        <a v-if="column.key === 'id'" class="num" @click="selected = record">{{ record.id }}</a>
        <span v-else-if="column.key === 'runtime'">{{ record.runtimeMode === 'remote_job' ? '远程异步任务' : record.runtimeMode === 'remote_http' ? '受控远程' : '本地计算' }}</span>
        <span v-else-if="column.key === 'origin'">{{ labels[record.kind] ?? record.kind }}<small class="num">{{ record.origin.runId || record.origin.ruleId || record.origin.actionId || '独立调用' }}</small></span>
        <a-tag v-else-if="column.key === 'status'" :color="colors[record.status as keyof typeof colors]">{{ labels[record.status] }}</a-tag>
        <span v-else-if="column.key === 'count'">{{ record.countFinal ? '' : '至少 ' }}{{ record.callCount }} 次<small>{{ record.elapsedMs === null ? '—' : `${record.elapsedMs} ms` }}</small></span>
        <span v-else-if="column.key === 'result'">{{ record.errorCode || (record.status === 'succeeded' ? `${record.successCount} 次成功` : '尚无完成证据') }}</span>
      </template>
    </a-table></div>
    <p class="t-12 c-3">规则批量按函数调用合同及同一来源合并记录，显示实际尝试与完成次数，整轮上限 40,004 次。测试与预检不计生产统计。</p>
    <AppPagination v-model:page="page" variant="simple" :total="total" :size="SIZE" unit="条记录" />
    <a-drawer :open="!!selected" title="函数调用记录" :width="600" @close="selected = undefined"><template v-if="selected">
      <a-descriptions :column="1" bordered size="small"><a-descriptions-item label="编号">{{ selected.id }}</a-descriptions-item><a-descriptions-item label="函数">{{ selected.functionId }}</a-descriptions-item><a-descriptions-item label="状态">{{ labels[selected.status] }}</a-descriptions-item><a-descriptions-item label="开始 / 完成">{{ selected.startedAt }} / {{ selected.finishedAt || '—' }}</a-descriptions-item><a-descriptions-item label="实际次数">尝试 {{ selected.callCount }} · 成功 {{ selected.successCount }} · 失败 {{ selected.failureCount }}</a-descriptions-item><a-descriptions-item v-if="selected.errorCode" label="安全错误码">{{ selected.errorCode }}</a-descriptions-item></a-descriptions>
      <a-button style="margin-top:16px" @click="runtimeRecord = selected">查看运行血缘</a-button>
      <h4>调用来源</h4><pre>{{ JSON.stringify(selected.origin, null, 2) }}</pre><h4>输入结构摘要</h4><pre>{{ JSON.stringify(selected.inputSummary, null, 2) }}</pre><h4>结果结构摘要</h4><pre>{{ JSON.stringify(selected.resultSummary, null, 2) }}</pre>
    </template></a-drawer>
    <a-drawer :open="!!runtimeRecord" title="运行血缘" :width="1280" @close="runtimeRecord = undefined"><div v-if="runtimeRecord" style="height:calc(100vh - 120px);display:flex"><RuntimeLineage :runtime-root="{kind:'function',runId:runtimeRecord.id}" /></div></a-drawer>
  </div>
</template>
<style scoped>
.function-invocations { flex:1; min-height:0; display:flex; flex-direction:column; gap:12px; }
.invocation-toolbar { display:flex; justify-content:space-between; gap:12px; }
.invocation-table { flex:1; min-height:0; overflow:auto; }
small { display:block; color:var(--g6); font-size:12px; }
pre { background:var(--g2); border:var(--border); border-radius:4px; padding:12px; overflow-wrap:anywhere; white-space:pre-wrap; }
</style>
