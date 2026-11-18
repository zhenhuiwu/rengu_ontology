<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import { currentApiContext } from '@/api/http';
import { qaRequestOptions } from '@/api/qa';
import { createEvalQuestion, getEvalExpectation, getEvalExpectationMeta, saveEvalExpectation, type EvalMeta, type EvalPredicate, type ExpectedPlan, type EvalExpectation, type EvalScenarioTurn } from '@/api/qaEvaluation';
import { confirmDiscard, useUnsavedGuard } from '@/composables/useUnsavedGuard';
import AutomationValueEditor from '../parts/AutomationValueEditor.vue';
import OverlayShell from '@/components/layout/OverlayShell.vue';

const props = defineProps<{ open: boolean; id: string; readonly: boolean; inline?: boolean }>();
const emit = defineEmits<{ close: []; saved: [] }>();
const context = () => JSON.stringify(currentApiContext());
const boundContext = ref(''), original = ref(''), base = ref(''), question = ref('');
const group = ref<string>();
const creating = computed(() => props.id === '__new__');
const loading = ref(false), saving = ref(false), error = ref(''), legacy = ref('');
const meta = ref<EvalMeta>({ metrics: [], dims: [], groups: [], actions: [] });
const form = reactive({ kind: 'metric', metric: '', dims: [] as string[], timeMode: 'all', timeField: '', start: '', end: '', filters: [] as EvalPredicate[], filterMode: 'exact' as 'exact' | 'contains', action: '', objKind: '', objId: '', params: {} as Record<string, unknown>, scenario: [] as {question: string; expectedText: string; legacy?: boolean}[], resultText: '', expectedSql: '', responseText: '' });
const text = () => JSON.stringify({ form, question: question.value, group: group.value });
const dirty = computed(() => props.open && !!original.value && original.value !== text());
useUnsavedGuard(dirty);
const blocked = computed(() => props.readonly || loading.value || saving.value || boundContext.value !== context());
const action = computed(() => meta.value.actions.find(a => a.id === form.action));
const operators = ['=', '!=', '>', '>=', '<', '<=', 'in', 'not in', 'is null', 'is not null'];
const unary = (op: string) => op === 'is null' || op === 'is not null';
const paramType = (type: string) => type === '整数' ? 'integer' : ['金额', '百分比', '小数', '数值'].includes(type) ? 'number' : type === '布尔' ? 'boolean' : type.includes('列表') ? 'array' : 'string';
const initial = (type: string) => type === 'integer' || type === 'number' ? 0 : type === 'boolean' ? false : type === 'array' ? [] : '';
const issues = computed(() => {
  const errors: string[] = [];
  if (creating.value && !question.value.trim()) errors.push('请输入题目');
  if (form.kind === 'metric') {
    if (!form.metric) errors.push('请选择当前目录指标');
    if (form.timeMode === 'range' && ((!form.start && !form.end) || (form.start && !Number.isFinite(Date.parse(form.start))) || (form.end && !Number.isFinite(Date.parse(form.end))) || (form.start && form.end && Date.parse(form.start) >= Date.parse(form.end)))) errors.push('填写有效时间边界，起始须早于结束（左闭右开）');
    if (form.filters.some(p => !p.field.trim())) errors.push('请填写每条过滤的精确字段');
    if (form.filters.some(p => ['in', 'not in'].includes(p.op) && (!Array.isArray(p.value) || !p.value.length))) errors.push('IN / NOT IN 需要非空值数组');
  } else if (form.kind === 'action') {
    if (!action.value || !form.objKind || !form.objId.trim()) errors.push('请选择动作并填写真实对象编号');
    if (action.value?.params.some(p => p.required && !(p.api in form.params))) errors.push('请填写全部必填参数');
  }
  if (form.scenario.some(s => !s.question.trim() || s.question.length > 500)) errors.push('续问每条须为 1–500 字');
  if (form.scenario.some(s => !s.legacy && !s.expectedText.trim())) errors.push('请填写续问的完整期望 JSON');
  if (form.kind === 'response' && !form.responseText.trim()) errors.push('请输入响应合同');
  for (const [label, value] of [['结果', form.kind === 'metric' ? form.resultText : ''], ['响应', form.kind === 'response' ? form.responseText : ''], ...form.scenario.map((s, i) => [`第 ${i + 2} 轮期望`, s.expectedText])]) {
    if (!value.trim()) continue;
    try { const parsed = JSON.parse(value); if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) errors.push(label + '须为 JSON 对象'); } catch { errors.push(label + ' JSON 格式无效'); }
  }
  return errors;
});
let seq = 0;
onBeforeUnmount(() => { ++seq; });
const valid = (n: number, key: string, id: string) => n === seq && key === context() && props.open && props.id === id;
async function load() {
  const n = ++seq, key = context(), id = props.id;
  loading.value = true; error.value = ''; original.value = ''; boundContext.value = key;
  try {
    const [record, directory] = await Promise.all([creating.value ? Promise.resolve<EvalExpectation>({ id, question: '', expectedPlan: null, baseDigest: '' }) : getEvalExpectation(id, qaRequestOptions()), getEvalExpectationMeta(qaRequestOptions())]);
    if (!valid(n, key, id)) return;
    const p = record.expectedPlan ?? {}, time = p.timeRange as ExpectedPlan['timeRange'];
    meta.value = directory; question.value = record.question; group.value = record.group || undefined; base.value = record.baseDigest;
    Object.assign(form, { kind: p.allowClarify || p.refuse ? 'response' : p.action ? 'action' : 'metric', metric: String(p.metric ?? ''), dims: Array.isArray(p.dims) ? [...p.dims] : [],
      timeMode: time?.start || time?.end ? 'range' : 'all', timeField: time?.field ?? '', start: time?.start ?? '', end: time?.end ?? '',
      filters: Array.isArray(p.filters) ? structuredClone(p.filters) : [], filterMode: p.filterMode === 'contains' ? 'contains' : 'exact',
      action: String(p.action ?? ''), objKind: (p.target as ExpectedPlan['target'])?.objKind ?? '', objId: (p.target as ExpectedPlan['target'])?.objId ?? '',
      params: p.params && typeof p.params === 'object' && !Array.isArray(p.params) ? structuredClone(p.params) : {},
      scenario: Array.isArray(p.scenario) ? p.scenario.map((s: string | EvalScenarioTurn, index: number) => typeof s === 'string'
        ? {question:s,expectedText:'',legacy:true}
        : {question:s.question,expectedText:record.scenarioExpectedJson?.[index] ?? (typeof s.expectedPlan === 'string' ? s.expectedPlan : JSON.stringify(s.expectedPlan,null,2))}) : [],
      resultText: record.resultJson ?? (p.result ? JSON.stringify(p.result,null,2) : ''), expectedSql: String(p.expectedSql || ''), responseText: p.allowClarify ? JSON.stringify({allowClarify:p.allowClarify},null,2) : p.refuse ? JSON.stringify({refuse:p.refuse},null,2) : '' });
    if (form.kind === 'action' && action.value) {
      form.objKind ||= action.value.targetKind ?? '';
      for (const param of action.value.params) if (param.required && !(param.api in form.params)) form.params[param.api] = initial(paramType(param.type));
    }
    legacy.value = [p.schemaVersion !== 2 && p.time && `旧时间：${p.time}`, p.schemaVersion !== 2 && p.filter && `旧过滤：${p.filter}`, p.sort && `旧排序：${p.sort}（当前不可验证）`].filter(Boolean).join('；');
    original.value = text();
  } catch (e) { if (valid(n, key, id)) error.value = (e as Error).message; }
  finally { if (valid(n, key, id)) loading.value = false; }
}
watch(() => [props.open, props.id], () => { if (props.open && props.id) void load(); else { ++seq; original.value = ''; } }, { immediate: true });
watch(context, () => { ++seq; original.value = ''; saving.value = false; loading.value = false; meta.value = { metrics: [], dims: [], groups: [], actions: [] }; emit('close'); }, { flush: 'sync' });
async function close() { if (saving.value || (dirty.value && !(await confirmDiscard()))) return; emit('close'); }
async function reread() { if (!dirty.value || await confirmDiscard()) await load(); }
function chooseAction() {
  form.objKind = action.value?.targetKind ?? ''; form.objId = ''; form.params = {};
  for (const p of action.value?.params ?? []) if (p.required) form.params[p.api] = initial(paramType(p.type));
}
function setParam(api: string, enabled: boolean, type: string) { if (enabled) form.params[api] = initial(paramType(type)); else delete form.params[api]; }
function predicateOp(p: EvalPredicate) { if (unary(p.op)) p.value = null; else if (['in', 'not in'].includes(p.op) && !Array.isArray(p.value)) p.value = []; else if (p.value === null || Array.isArray(p.value)) p.value = ''; }
function payload(): ExpectedPlan {
  const timeRange = form.timeMode === 'range' || form.timeField.trim() ? { field: form.timeField.trim() || null, start: form.timeMode === 'range' ? form.start || null : null, end: form.timeMode === 'range' ? form.end || null : null } : null;
  return { schemaVersion: 2, metric: form.kind === 'metric' ? form.metric : null, dims: form.kind === 'metric' ? [...form.dims] : [], timeRange: form.kind === 'metric' ? timeRange : null,
    filters: form.kind === 'metric' ? form.filters.map(p => ({ field: p.field.trim(), op: p.op, value: unary(p.op) ? null : p.value })) : [], filterMode: form.kind === 'metric' ? form.filterMode : 'exact',
    action: form.kind === 'action' ? form.action : null, target: form.kind === 'action' ? { objKind: form.objKind, objId: form.objId.trim() } : null,
    params: form.kind === 'action' ? { ...form.params } : null,
    scenario: form.scenario.map(s => s.legacy && !s.expectedText.trim() ? s.question.trim() : {question:s.question.trim(),expectedPlan:s.expectedText}),
    result: form.kind === 'metric' && form.resultText.trim() ? form.resultText : null, expectedSql: form.kind === 'metric' ? form.expectedSql.trim() || null : null, ...(form.kind === 'response' ? JSON.parse(form.responseText || '{}') : {}) };
}
function addTurn() {
  try { form.scenario.push({ question: '', expectedText: JSON.stringify({ ...payload(), scenario: [] }, null, 2) }); }
  catch { message.error('请先修正已有 JSON 格式'); }
}
async function save() {
  if (blocked.value || issues.value.length) return;
  const n = seq, key = context(), id = props.id;
  saving.value = true; error.value = '';
  try { if (creating.value) await createEvalQuestion(question.value.trim(), group.value, payload(), qaRequestOptions()); else await saveEvalExpectation(id, payload(), base.value, qaRequestOptions()); if (valid(n, key, id)) { original.value = text(); message.success('评测期望已保存，最近结果为未运行'); emit('saved'); emit('close'); } }
  catch (e) { if (valid(n, key, id)) error.value = (e as Error).message; }
  finally { if (n === seq) saving.value = false; }
}
</script>

<template>
  <OverlayShell kind="drawer" :inline="inline" :open="open" width="min(840px, 100vw)" :title="creating ? '新增人工评测用例' : `${id} · 配置评测期望`" :closable="!saving" :mask-closable="!saving" :keyboard="!saving" @close="close">
    <a-spin :spinning="loading">
      <div class="eval-editor">
        <template v-if="creating"><label>题目<a-textarea v-model:value="question" :maxlength="2000" :disabled="blocked" :auto-size="{minRows:2,maxRows:4}" /></label><label>分类（可留空）<a-select v-model:value="group" allow-clear :disabled="blocked" :options="meta.groups.map(value => ({value}))" /></label></template>
        <p v-else class="c-1">{{ question }}</p>
        <p v-if="legacy" class="t-12 c-2">{{ legacy }}。请人工核对下方结构化条件，保存后才采用新评分。</p>
        <a-radio-group v-model:value="form.kind" :disabled="blocked"><a-radio-button value="metric">指标查询</a-radio-button><a-radio-button value="action">动作建议</a-radio-button><a-radio-button value="response">澄清 / 拒答</a-radio-button></a-radio-group>
        <template v-if="form.kind === 'metric'">
          <label>指标<a-select v-model:value="form.metric" show-search option-filter-prop="label" :disabled="blocked" :options="meta.metrics.map(m => ({ value: m.key, label: `${m.name} · ${m.code}` }))" /></label>
          <label>维度<a-select v-model:value="form.dims" mode="tags" :disabled="blocked" :options="meta.dims.map(value => ({ value }))" placeholder="不选为汇总；指标层可用目录维度名" /></label>
          <div class="eval-section"><span class="t-14 fw-600 c-1">时间范围</span><a-radio-group v-model:value="form.timeMode" :disabled="blocked"><a-radio value="all">不限时间</a-radio><a-radio value="range">指定范围</a-radio></a-radio-group></div>
          <div v-if="form.timeMode === 'range'" class="eval-row"><label>起始（含，可留空）<a-input v-model:value="form.start" :disabled="blocked" placeholder="YYYY-MM-DD 或 ISO 时间" /></label><label>结束（不含，可留空）<a-input v-model:value="form.end" :disabled="blocked" placeholder="YYYY-MM-DD 或 ISO 时间" /></label></div>
          <label>SQL 时间字段（指标计划留空）<a-input v-model:value="form.timeField" :disabled="blocked" placeholder="SQL 路径须填精确列名；复杂 SQL 会标为不可判定" /></label>
          <div class="eval-section"><span class="t-14 fw-600 c-1">过滤条件</span><a-select v-model:value="form.filterMode" :disabled="blocked" :options="[{value:'exact',label:'精确集合（发现多余条件也失败）'},{value:'contains',label:'至少包含以下条件'}]" /></div>
          <div v-for="(p, index) in form.filters" :key="index" class="eval-filter"><a-input v-model:value="p.field" :disabled="blocked" placeholder="指标层维度引用 / SQL 精确字段" aria-label="过滤字段" /><a-select v-model:value="p.op" :disabled="blocked" :options="operators.map(value => ({value}))" aria-label="比较操作符" @change="predicateOp(p)" /><AutomationValueEditor v-if="!unary(p.op)" v-model="p.value" :disabled="blocked" :fixed-type="['in','not in'].includes(p.op) ? 'array' : undefined" /><a-button :disabled="blocked" @click="form.filters.splice(index, 1)">移除</a-button></div>
          <div class="eval-section"><span v-if="!form.filters.length" class="c-3 t-12">已明确声明无业务过滤条件</span><a-button :disabled="blocked || form.filters.length >= 40" @click="form.filters.push({field:'',op:'=',value:''})">添加过滤</a-button></div>
        </template>
        <template v-else-if="form.kind === 'action'">
          <label>动作<a-select v-model:value="form.action" show-search option-filter-prop="label" :disabled="blocked" :options="meta.actions.map(a => ({value:a.id,label:`${a.name} · ${a.id}`}))" @change="chooseAction" /></label>
          <div class="eval-row"><label>目标对象类型<a-input :value="form.objKind" disabled placeholder="选择动作后按能力目录确定" /></label><label>真实对象编号<a-input v-model:value="form.objId" :disabled="blocked" /></label></div>
          <span class="t-14 fw-600 c-1">完整类型化参数</span>
          <div v-for="p in action?.params ?? []" :key="p.api" class="eval-param"><a-checkbox :checked="p.api in form.params" :disabled="blocked || p.required" @change="setParam(p.api, $event.target.checked, p.type)">{{ p.name }} · {{ p.api }}{{ p.required ? '（必填）' : '' }}</a-checkbox><AutomationValueEditor v-if="p.api in form.params" v-model="form.params[p.api]" :fixed-type="paramType(p.type)" :disabled="blocked" /></div>
          <div v-for="key in Object.keys(form.params).filter(key => !action?.params.some(p => p.api === key))" :key="key" class="eval-param"><span>目录外旧参数：{{ key }}</span><AutomationValueEditor v-model="form.params[key]" :disabled="blocked" /><a-button :disabled="blocked" @click="delete form.params[key]">移除</a-button></div>
          <p v-if="action && !action.params.length" class="t-12 c-3">该动作无参数；以空对象严格核对。</p>
        </template>
        <label v-if="form.kind === 'response'">响应合同 JSON<a-textarea v-model:value="form.responseText" :disabled="blocked" :auto-size="{ minRows: 4, maxRows: 10 }" placeholder='{"allowClarify":{"term":"待补充字段","options":["选项一","选项二"]}}' /></label>
        <template v-if="form.kind === 'metric'">
          <label>类型化结果期望 JSON（可选）<a-textarea v-model:value="form.resultText" :disabled="blocked" :auto-size="{ minRows: 4, maxRows: 12 }" placeholder='{"rows":[{"c0":10}],"mode":"ordered","absoluteTolerance":0.01,"relativeTolerance":0,"order":[{"field":"c0","direction":"desc"}]}' /></label>
          <p class="t-12 c-3">结果字段使用实际返回列键，例如 c0。rows 核对行数、类型和数值，set 模式按多重集合比较。聚合值使用单行结果。</p>
          <label>复杂查询固定 SQL 期望（可选，须配置结果期望）<a-textarea v-model:value="form.expectedSql" :disabled="blocked" :auto-size="{ minRows: 3, maxRows: 8 }" placeholder="比较实际执行 SQL 的结构" /></label>
        </template>
        <div class="eval-section"><span class="t-14 fw-600 c-1">同会话多轮场景</span><span class="t-12 c-3">以上配置为首轮。每条续问沿用同一真实隔离会话，分别核对完整期望。</span></div>
        <div v-for="(turn, index) in form.scenario" :key="index" class="eval-editor">
          <div class="eval-row"><a-input v-model:value="turn.question" :disabled="blocked" :maxlength="500" :placeholder="`第 ${index + 2} 轮续问`" /><a-button :disabled="blocked" @click="form.scenario.splice(index, 1)">移除</a-button></div>
          <label>本轮完整期望 JSON<a-textarea v-model:value="turn.expectedText" :disabled="blocked" :auto-size="{ minRows: 5, maxRows: 14 }" /></label>
        </div>
        <a-button :disabled="blocked || form.scenario.length >= 10" @click="addTurn">添加续问轮次</a-button>
        <p v-for="issue in issues" :key="issue" class="eval-error t-12">{{ issue }}</p>
        <p v-if="error" class="eval-error">{{ error }} <button type="button" class="ui-text-btn" @click="reread">重新读取期望</button></p>
      </div>
    </a-spin>
    <template #footer><div class="eval-footer"><a-button :disabled="saving" @click="close">取消</a-button><a-button type="primary" :loading="saving" :disabled="blocked || !!issues.length || !original" @click="save">保存期望</a-button></div></template>
  </OverlayShell>
</template>

<style scoped>
.eval-editor { display: grid; gap: 16px; min-width: 0; }
.eval-editor p { margin: 0; }
.eval-editor > label, .eval-row > label { display: grid; gap: 8px; min-width: 0; font-size: var(--fs-12); color: var(--g9); }
.eval-editor label > :deep(.ant-select) { width: 100%; }
.eval-row, .eval-section, .eval-param, .eval-filter { display: flex; align-items: center; gap: 12px; min-width: 0; }
.eval-row > label, .eval-row > :deep(.ant-input) { flex: 1; }
.eval-section { justify-content: space-between; flex-wrap: wrap; }
.eval-section > :deep(.ant-select) { min-width: 270px; }
.eval-filter { align-items: flex-start; flex-wrap: wrap; padding: 12px; background: var(--g3); border-radius: var(--radius); }
.eval-filter > :deep(.ant-input) { width: 230px; }
.eval-filter > :deep(.ant-select) { width: 110px; }
.eval-param { padding: 12px 0; border-bottom: var(--border); }
.eval-param > :deep(.ant-checkbox-wrapper) { width: 260px; flex-shrink: 0; }
.eval-error { color: var(--error); }
.eval-footer { display: flex; justify-content: flex-end; gap: 8px; }
@media (max-width: 760px) { .eval-param, .eval-row { flex-wrap: wrap; } .eval-param > :deep(.ant-checkbox-wrapper) { width: 100%; } }
</style>
