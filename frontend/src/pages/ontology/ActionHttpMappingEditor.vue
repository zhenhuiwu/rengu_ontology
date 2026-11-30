<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import InfoTip from '@/components/InfoTip.vue';
import { definitionChoices, definitionContext, definitionProperties, type DefinitionOption, type DefinitionProperty } from '@/api/definitionForms';
import { getLifecycle, type LifecycleDto } from '@/api/dynamic';
import type { HttpLifecycleContract } from '@/api/integration';
const props = defineProps<{ modelValue: any; params: { api: string; name: string }[]; objectFields?: Array<string | { api: string; name: string }>; targetObject?: string }>();
const emit = defineEmits<{ 'update:modelValue': [value: any] }>();
const mapping = computed({ get: () => props.modelValue, set: value => emit('update:modelValue', value) });
const lifecycle = computed<HttpLifecycleContract | undefined>(() => mapping.value?.lifecycle);
const objects = ref<DefinitionOption[]>([]), properties = ref<DefinitionProperty[]>([]), plan = ref<LifecycleDto | null>(null);
const lifecycleError = ref(''), lifecycleBusy = ref(false);
let catalogSeq = 0, lifecycleSeq = 0;
watch(() => [definitionContext().key, !!lifecycle.value], async () => {
  const seq = ++catalogSeq;
  objects.value = [];
  if (!lifecycle.value) return;
  try {
    const choices = await definitionChoices('object');
    if (seq === catalogSeq) objects.value = choices.objects.filter(item => item.status === '已发布');
  } catch (error) { if (seq === catalogSeq) lifecycleError.value = error instanceof Error ? error.message : String(error); }
}, { immediate: true });
watch(() => [definitionContext().key, lifecycle.value?.objectType], async () => {
  const seq = ++lifecycleSeq, id = lifecycle.value?.objectType;
  plan.value = null; properties.value = []; lifecycleError.value = ''; lifecycleBusy.value = false;
  if (!id) return;
  lifecycleBusy.value = true;
  try {
    const [current, fields] = await Promise.all([getLifecycle(id), definitionProperties(id)]);
    if (seq !== lifecycleSeq) return;
    plan.value = current; properties.value = fields.filter(field => !field.sensitive && field.visibility !== 'hidden');
    if (!current?.version) lifecycleError.value = '该对象尚未保存可执行生命周期';
    else if (lifecycle.value?.objectType === id && !lifecycle.value.lifecycleVersion) lifecycle.value.lifecycleVersion = current.version;
  } catch (error) { if (seq === lifecycleSeq) lifecycleError.value = error instanceof Error ? error.message : String(error); }
  finally { if (seq === lifecycleSeq) lifecycleBusy.value = false; }
}, { immediate: true });
onBeforeUnmount(() => { ++catalogSeq; ++lifecycleSeq; });
const lifecycleIssue = computed(() => {
  const contract = lifecycle.value;
  if (!contract) return '';
  const target = contract.to, concurrency = contract.concurrency;
  if (lifecycleBusy.value) return '正在读取生命周期';
  if (lifecycleError.value) return lifecycleError.value;
  if (!contract.objectType || !plan.value?.version) return '请选择有生命周期的对象';
  if (props.targetObject && contract.objectType !== props.targetObject) return '生命周期对象须与动作目标一致';
  if (contract.lifecycleVersion !== plan.value.version) return '生命周期定义已更新，请核对迁移后采用当前定义';
  if ('value' in target && !plan.value.states.some(state => state.key === target.value)) return '请选择已定义的目标状态';
  if ('param' in target && !props.params.some(param => param.api === target.param)) return '请选择已声明的状态参数';
  if (concurrency.mode === 'etag' && !properties.value.some(field => field.api === concurrency.versionProperty && ['integer', 'int', 'string'].includes(field.type))) return '请选择公开的整数或文本版本属性';
  return '';
});
function enableLifecycle(on: boolean) {
  if (on) mapping.value.lifecycle = { v: 1, objectType: props.targetObject || '', lifecycleVersion: 0, to: { value: '' }, concurrency: { mode: 'state' } };
  else delete mapping.value.lifecycle;
}
function selectLifecycleObject(id: string) {
  if (lifecycle.value) Object.assign(lifecycle.value, { objectType: id, lifecycleVersion: 0, to: { value: '' }, concurrency: { mode: 'state' } });
}
function setConcurrency(mode: 'state' | 'etag') {
  if (lifecycle.value) lifecycle.value.concurrency = mode === 'state' ? { mode } : { mode, versionProperty: '' };
}
const sources = computed(() => [
  ...[['ontologyId', '本体编号'], ['actionRunId', '动作记录编号'], ['actionType', '动作类型'], ['typeVersion', '动作定义标识'], ['idemKey', '幂等键'], ['objKind', '对象类型'], ['objId', '对象编号']].map(([value, label]) => ({ value, label })),
  { value: '__fixed', label: '固定值' },
  ...(props.objectFields ?? []).map(v => typeof v === 'string'
    ? { value: `object.${v}`, label: `对象属性：${v}` }
    : { value: `object.${v.api}`, label: `对象属性：${v.name}` }),
  ...props.params.map(p => ({ value: `params.${p.api}`, label: `参数：${p.name}` })),
]);
function enable(on: boolean) {
  mapping.value = on ? { request: [{ target: '', source: 'objId' }], response: { status: '', receiptId: '', reason: '', code: '', success: 'SUCCESS', failed: 'FAILED', unknown: 'UNKNOWN' } } : null;
}
function validate(): boolean {
  if (!mapping.value) return true;
  if (lifecycleIssue.value) return false;
  const { request, response } = mapping.value;
  const key = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/;
  return request.length > 0 && request.length <= 32 && new Set(request.map((r: any) => r.target)).size === request.length && request.every((r: any) => key.test(r.target) && r.target !== 'renguLifecycle' && (Object.prototype.hasOwnProperty.call(r, 'value') ? (r.value === null || typeof r.value === 'boolean' || (typeof r.value === 'number' && Number.isFinite(r.value) && Math.abs(r.value) <= Number.MAX_SAFE_INTEGER) || (typeof r.value === 'string' && r.value.length <= 512 && !/[\x00-\x1f\x7f]/.test(r.value))) : sources.value.some(s => s.value === r.source && s.value !== '__fixed'))) && key.test(response.status) && key.test(response.receiptId) && (!response.reason || key.test(response.reason)) && (!response.code || key.test(response.code)) && ['success', 'failed', 'unknown'].every(k => typeof response[k] === 'string' && !!response[k] && response[k].length <= 64 && !/[\x00-\x1f\x7f]/.test(response[k])) && new Set([response.success, response.failed, response.unknown]).size === 3;
}
function selectSource(row: any, source: string) { if (source === '__fixed') { delete row.source; row.value = ''; } else { delete row.value; row.source = source; } }
function fixedType(row: any) { return row.value === null ? 'null' : typeof row.value; }
function setFixedType(row: any, type: string) { row.value = type === 'null' ? null : type === 'boolean' ? false : type === 'number' ? 0 : ''; }
defineExpose({ validate });
</script>
<template>
  <section class="http-map">
    <div class="heading"><span><strong>HTTP 字段映射</strong><InfoTip text="关闭时使用平台标准请求与响应。支持已授权 HTTP/HTTPS 接口的顶层 JSON 字段，实际地址由受控执行通道配置，对账仍使用标准接口。" /></span><a-switch :checked="!!mapping" @change="enable" /></div>
    <template v-if="mapping">
      <div class="heading"><b>请求字段</b><a-button size="small" :disabled="mapping.request.length >= 32" @click="mapping.request.push({ target: '', source: 'objId' })">添加</a-button></div>
      <div v-for="(row, i) in mapping.request" :key="i" class="row">
        <a-input v-model:value="row.target" class="request-target" placeholder="外部字段名" />
        <a-select class="request-source" :value="Object.prototype.hasOwnProperty.call(row, 'value') ? '__fixed' : row.source" :options="sources" @change="(v: string) => selectSource(row, v)" />
        <div v-if="Object.prototype.hasOwnProperty.call(row, 'value')" class="fixed-value">
          <a-select class="fixed-type" :value="fixedType(row)" :options="[{value:'string',label:'文本'},{value:'number',label:'数字'},{value:'boolean',label:'布尔'},{value:'null',label:'空值'}]" @change="(v: string) => setFixedType(row, v)" />
          <a-input v-if="fixedType(row) === 'string'" v-model:value="row.value" :maxlength="512" placeholder="固定文本（不要填密钥）" />
          <a-input-number v-else-if="fixedType(row) === 'number'" v-model:value="row.value" />
          <a-switch v-else-if="fixedType(row) === 'boolean'" v-model:checked="row.value" />
        </div>
        <a-button class="request-remove" danger size="small" @click="mapping.request.splice(i, 1)">删除</a-button>
      </div>
      <div class="heading"><span><b>响应字段</b><InfoTip text="响应字段名和请求字段名仅支持字母、数字、下划线，且以字母或下划线开头。成功响应必须包含非空回执。" /></span></div>
      <div class="grid"><label>状态字段 <a-input v-model:value="mapping.response.status" placeholder="必填" /></label><label>回执字段 <a-input v-model:value="mapping.response.receiptId" placeholder="必填" /></label><label>原因字段 <a-input v-model:value="mapping.response.reason" placeholder="可选" /></label><label>返回码字段 <a-input v-model:value="mapping.response.code" placeholder="可选" /></label><label>成功值 <a-input v-model:value="mapping.response.success" /></label><label>失败值 <a-input v-model:value="mapping.response.failed" /></label><label>未知值 <a-input v-model:value="mapping.response.unknown" /></label></div>
      <section class="lifecycle-map">
        <div class="heading"><strong>生命周期条件执行</strong><a-switch aria-label="生命周期条件执行" :checked="!!lifecycle" @change="enableLifecycle" /></div>
        <template v-if="lifecycle">
          <div class="grid">
            <label>目标对象<a-select aria-label="生命周期目标对象" :value="lifecycle.objectType" :options="objects.map(item => ({value:item.id,label:item.name}))" :disabled="!!targetObject" show-search option-filter-prop="label" @change="selectLifecycleObject" /></label>
            <label>生命周期绑定<div class="version-control"><a-input :value="lifecycle.lifecycleVersion ? '已绑定生命周期定义' : '未选择'" disabled /><a-button v-if="plan?.version && plan.version !== lifecycle.lifecycleVersion" @click="lifecycle.lifecycleVersion = plan.version">采用当前定义</a-button></div></label>
            <label>目标状态来源<a-select aria-label="目标状态来源" :value="'param' in lifecycle.to ? 'param' : 'value'" :options="[{value:'value',label:'固定状态'},{value:'param',label:'动作参数'}]" @change="(kind: string) => lifecycle!.to = kind === 'param' ? {param:''} : {value:''}" /></label>
            <label v-if="'value' in lifecycle.to">目标状态<a-select v-model:value="lifecycle.to.value" aria-label="生命周期目标状态" :options="plan?.states.map(state => ({value:state.key,label:state.name})) ?? []" /></label>
            <label v-else>状态参数<a-select v-model:value="lifecycle.to.param" aria-label="生命周期状态参数" :options="params.map(param => ({value:param.api,label:param.name}))" /></label>
            <label>并发校验<a-select aria-label="生命周期并发校验" :value="lifecycle.concurrency.mode" :options="[{value:'state',label:'期望状态条件'},{value:'etag',label:'强版本 If-Match'}]" @change="setConcurrency" /></label>
            <label v-if="lifecycle.concurrency.mode === 'etag'">版本属性<a-select v-model:value="lifecycle.concurrency.versionProperty" aria-label="生命周期版本属性" :options="properties.filter(field => ['integer','int','string'].includes(field.type)).map(field => ({value:field.api,label:field.name}))" /></label>
          </div>
          <a-alert v-if="lifecycleIssue" class="lifecycle-issue" :type="lifecycleBusy ? 'info' : 'warning'" :message="lifecycleIssue" show-icon />
        </template>
      </section>
    </template>
  </section>
</template>
<style scoped>
.http-map { border-top: var(--border); padding-top: 14px; }
.heading { display: flex; justify-content: space-between; align-items: center; margin: 8px 0; }
.row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 8px 0; }
.request-target { flex: 1 1 200px; min-width: 0; }
.request-source { flex: 1 1 180px; min-width: 0; }
.fixed-value { display: flex; flex: 2 1 280px; align-items: center; gap: 8px; min-width: 0; }
.fixed-type { flex: 0 0 96px; }
.fixed-value > .ant-input, .fixed-value :deep(.ant-input-number) { flex: 1; min-width: 0; width: auto; }
.request-remove { flex: none; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px; }
.grid label { display: grid; min-width: 0; gap: 4px; }
.lifecycle-map { margin-top: 20px; border-top: var(--border); padding-top: 8px; }
.grid :deep(.ant-select) { width: 100%; }
.version-control { display: flex; gap: 8px; }
.version-control .ant-input { min-width: 0; }
.lifecycle-issue { margin-top: 12px; }
@media (max-width: 760px) { .grid { grid-template-columns: 1fr; } }
</style>
