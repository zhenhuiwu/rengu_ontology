<script setup lang="ts">
import DefinitionCodeInput from '@/components/DefinitionCodeInput.vue';
import Disclosure from '@/components/Disclosure.vue';
import StatusDot, { type StatusTone } from '@/components/StatusDot.vue';
import SubPage from '@/components/layout/SubPage.vue';
import { createDefinitionCode } from '@/utils/definitionCode';

import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import { currentApiContext } from '@/api/http';
import { useReadonly } from '@/composables/useReadonly';
import { useAppStore } from '@/stores/app';
import { confirmDiscard, useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { reviewFields } from '@/pages/ops/actionReview';
import { listAutomations, getAutomation, getAutomationMeta, createAutomation, saveAutomation, listAutomationRuns, getAutomationRun, startAutomation, controlAutomationRun, automationActionControl, type AutomationDefinition, type AutomationSummary, type AutomationPlan, type AutomationStep, type AutomationBinding, type AutomationActionCall, type AutomationMeta, type AutomationRunSummary, type AutomationRun, type AutomationStepRun, type AutomationParam } from '@/api/automations';
import type { FunctionSchema } from '@/api/functions';
import AppPagination from '@/components/AppPagination.vue';
import Lineage from '../Lineage.vue';
import FunctionJobs from '@/pages/functions/FunctionJobs.vue';
import AutomationBindingEditor from './AutomationBindingEditor.vue';
import AutomationValueEditor from './AutomationValueEditor.vue';
import AutomationGroupEditor from './AutomationGroupEditor.vue';
import { flowStates, initialValue, literal, newStep, planErrors, requiredPreviousSteps, valueTypes } from './automationPlan';

const open = defineModel<boolean>('open', { required: true });
const props = defineProps<{ runId?: string; collectionTarget?: { id: string; name: string; version: number } }>();
const { readonly } = useReadonly();
const app = useAppStore();
const executionPaused = computed(() => app.workspace?.workersPaused === true);
const pauseMessage = '当前本体自动化已暂停；启用后才能发起或继续流程';
const TYPE_DISPLAY: Record<string, string> = {
  string: '文本', text: '文本', long_text: '长文本', int: '整数', integer: '整数',
  float: '小数', decimal: '小数', number: '小数', boolean: '是/否', bool: '是/否',
  date: '日期', timestamp: '日期时间', datetime: '日期时间', enum: '枚举选项',
  array: '列表', object: '对象', json: '结构数据',
};
const formatType = (raw?: string) => (raw ? (TYPE_DISPLAY[raw] ?? raw) : '—');

const tab = ref('definition'), kw = ref(''), page = ref(1), total = ref(0), listLoading = ref(false);
const definitions = ref<AutomationSummary[]>([]), selected = ref<AutomationDefinition | null>(null);
const emptyMeta = (): AutomationMeta => ({ objects: [], actions: [], functions: [] });
const meta = ref<AutomationMeta>(emptyMeta()), metaError = ref('');
const error = ref(''), busy = ref(false), loading = ref(false), creating = ref(false);
const form = reactive({ code: '', name: '', enabled: false, definition: { inputs: [], steps: [], failure: 'stop', validitySeconds: 3600 } as AutomationPlan });
const original = ref(''), boundContext = ref('');
const formText = () => JSON.stringify(form);
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value));
const dirty = computed(() => open.value && !!original.value && formText() !== original.value);
useUnsavedGuard(dirty);
const context = () => JSON.stringify(currentApiContext());
const blocked = computed(() => readonly.value || busy.value || loading.value || boundContext.value !== context());
const issues = computed(() => {
  if (!creating.value && !selected.value) return [];
  const errors = planErrors(form.definition);
  if (!form.name.trim()) errors.unshift('请填写流程名称');
  if (!/^[A-Za-z][A-Za-z0-9_-]{0,47}$/.test(form.code)) errors.unshift('流程编码须以英文字母开头，仅含字母、数字、下划线或连字符，最多48字');
  return errors;
});
let seq = 0, listSeq = 0, runSeq = 0, metaSeq = 0, disposed = false, poll: ReturnType<typeof setTimeout> | undefined;
const visible = (key: string) => !disposed && open.value && key === context();
const active = (request: number, key: string) => visible(key) && request === seq;
function stopPoll() { if (poll) clearTimeout(poll); poll = undefined; }
onBeforeUnmount(() => { disposed = true; seq++; listSeq++; runSeq++; metaSeq++; detailSeq++; stopPoll(); });

async function close() {
  if (busy.value || (dirty.value && !(await confirmDiscard()))) return;
  if (selected.value) fill(selected.value); else { creating.value = false; original.value = ''; }
  open.value = false;
}
function cancelEdit() {
  if (busy.value) return;
  if (creating.value) {
    if (definitions.value.length) void select(definitions.value[0].id, true);
    else { creating.value = false; original.value = ''; }
    return;
  }
  if (selected.value) fill(selected.value);
}

async function loadList() {
  const request = ++listSeq, key = context(); listLoading.value = true;
  try {
    const result = await listAutomations({ page: page.value, size: 20, kw: kw.value.trim() });
    if (!visible(key) || request !== listSeq) return;
    definitions.value = result.items; total.value = result.total; page.value = result.page;
  } catch (cause) { if (visible(key) && request === listSeq) error.value = (cause as Error).message; }
  finally { if (request === listSeq) listLoading.value = false; }
}
async function loadMeta() {
  const request = ++metaSeq, key = context(); metaError.value = '';
  try { const result = await getAutomationMeta(); if (visible(key) && request === metaSeq) meta.value = { ...emptyMeta(), ...result }; }
  catch (cause) { if (visible(key) && request === metaSeq) metaError.value = (cause as Error).message; }
}
function fill(value: AutomationDefinition) {
  selected.value = value; creating.value = false;
  Object.assign(form, { code: value.id, name: value.name, enabled: value.enabled, definition: clone(value.definition) });
  original.value = formText(); boundContext.value = context();
}
async function select(id: string, force = false) {
  if (busy.value || (!force && dirty.value && !(await confirmDiscard()))) return;
  const request = ++seq, key = context(); detailSeq++; runSeq++; loading.value = true; error.value = ''; stopPoll();
  try { const value = await getAutomation(id); if (active(request, key)) { fill(value); run.value = null; runPage.value = 1; await loadRuns(); } }
  catch (cause) { if (active(request, key)) error.value = (cause as Error).message; }
  finally { if (request === seq) loading.value = false; }
}
async function create() {
  if (blocked.value || (dirty.value && !(await confirmDiscard()))) return;
  ++seq; detailSeq++; runSeq++; stopPoll(); selected.value = null; creating.value = true; tab.value = 'definition'; run.value = null; error.value = '';
  const definition: AutomationPlan = { inputs: [{ api: 'objectId', name: '目标对象编号', type: 'string', required: true }], steps: [], failure: 'stop', validitySeconds: 3600 };
  definition.steps.push(newStep([]));
  if (props.collectionTarget) {
    definition.inputs = [];
    const step = definition.steps[0]; changeKind(step, 'foreach');
    step.name = '逐项处理'; step.collection = { id: props.collectionTarget.id, version: props.collectionTarget.version }; step.items = null;
  }
  Object.assign(form, { code: createDefinitionCode('flow'), name: '', enabled: false, definition }); original.value = formText(); boundContext.value = context();
  if (props.collectionTarget) form.name = `${props.collectionTarget.name}批量流程`;
}
async function save() {
  if (blocked.value || !dirty.value || issues.value.length) return;
  const request = ++seq, key = context(), before = formText(); busy.value = true; error.value = '';
  try {
    const body = { name: form.name.trim(), enabled: form.enabled, definition: clone(form.definition) };
    const result = creating.value ? await createAutomation({ code: form.code, ...body }) : await saveAutomation(selected.value!.id, { ...body, lockVersion: selected.value!.lockVersion });
    if (!active(request, key) || formText() !== before) return;
    fill(result); await loadList(); if (active(request, key)) message.success('流程已保存');
  } catch (cause) { if (active(request, key)) error.value = `${(cause as Error).message}；当前输入已保留`; }
  finally { if (request === seq) busy.value = false; }
}
function addInput() {
  let n = form.definition.inputs.length + 1;
  while (form.definition.inputs.some(input => input.api === `input_${n}`)) n++;
  form.definition.inputs.push({ api: `input_${n}`, name: `输入 ${n}`, type: 'string', required: true });
}
function changeKind(step: AutomationStep, kind: AutomationStep['kind']) {
  step.kind = kind; step.target = ''; step.version = ''; step.params = {}; step.compensation = null;
  step.objectId = kind === 'action' ? literal() : null;
  step.condition = kind === 'branch' ? { left: literal(), op: 'eq', right: literal() } : null;
  step.otherwise = kind === 'branch' ? '__end__' : null;
  step.calls = ['parallel', 'foreach', 'repeat'].includes(kind) ? [{ target: '', version: 1, inputs: {} }] : [];
  step.items = kind === 'foreach' ? literal([]) : null; step.collection = null;
  step.repeatCount = 1; step.concurrency = kind === 'parallel' ? 4 : 1;
}
const inputPaths = computed(() => form.definition.inputs.map(input => ({ value: input.api, label: input.name })));
const contextPaths = computed(() => {
  const paths = meta.value.contextPaths ?? ['objectId', 'objectKind', 'eventId', 'ruleId', 'ruleVersion', 'alertId', 'payload'].map(value => ({
    value,
    label: ({ objectId: '触发对象编号', objectKind: '触发对象类型', eventId: '触发事件编号', ruleId: '触发规则编号', ruleVersion: '触发规则定义标识', alertId: '触发告警编号', payload: '触发事件载荷（对象）' } as Record<string, string>)[value],
  }));
  return paths.map(path => (path.value === 'ruleVersion' ? { ...path, label: '触发规则定义标识' } : path));
});
function schemaPaths(schema: FunctionSchema | null | undefined, root: string, depth = 0): { value: string; label: string }[] {
  if (!schema || depth >= 7) return [];
  return Object.entries(schema.properties ?? {}).flatMap(([key, child]) => [{ value: `${root}.${key}`, label: `${root}.${key}` }, ...schemaPaths(child, `${root}.${key}`, depth + 1)]);
}
function stepPaths(index: number, compensation = false) {
  const required = requiredPreviousSteps(form.definition).get(form.definition.steps[index].id) ?? new Set<string>();
  return form.definition.steps.slice(0, index + (compensation ? 1 : 0)).filter(step => required.has(step.id)).flatMap(step => {
    const roots = [{ value: step.id, label: `${step.name} · 全部结果` }];
    if (step.kind === 'function') {
      const fn = meta.value.functions.find(item => item.id === step.target && item.version === step.version);
      return [...roots, { value: `${step.id}.output`, label: `${step.name} · 函数输出` }, ...schemaPaths(fn?.outputSchema, `${step.id}.output`).map(item => ({ ...item, label: `${step.name} · ${item.value}` }))];
    }
    return [...roots, ...(step.kind === 'branch' ? ['matched'] : step.calls?.length ? ['outputs', 'children', 'total', 'completed'] : ['status', 'runId', 'receiptId', 'params']).map(key => ({ value: `${step.id}.${key}`, label: `${step.name} · ${key}` }))];
  });
}
function targetValue(call: Pick<AutomationActionCall, 'target' | 'version'> | AutomationStep) { return JSON.stringify([call.target ?? '', call.version ?? '']); }
function targetOptions(kind: string, call: Pick<AutomationActionCall, 'target' | 'version'> | AutomationStep) {
  const available = kind === 'function' ? meta.value.functions.filter(item => !!item.version) : meta.value.actions;
  const options = available.map(item => ({
    value: JSON.stringify([item.id, item.version]),
    label: `${('title' in item && item.title) || item.name}${'runtimeMode' in item && item.runtimeMode === 'remote_job' ? ' · 异步任务' : ''}${'resourceLabels' in item && item.resourceLabels?.length ? ' · ' + item.resourceLabels.join(' / ') : ''}`,
  }));
  return call.target && !options.some(item => item.value === targetValue(call)) ? [{ value: targetValue(call), label: `${call.target}（已保存绑定）` }, ...options] : options;
}
function parameters(kind: string, call: Pick<AutomationActionCall, 'target' | 'version' | 'params'> | AutomationStep): (AutomationParam & { key: string })[] {
  const target = kind === 'function' ? meta.value.functions.find(item => item.id === call.target && item.version === call.version) : meta.value.actions.find(item => item.id === call.target && item.version === call.version);
  const declared = target ? ('inputs' in target ? target.inputs : target.params) : [];
  const rows = declared.map(param => ({ ...param, key: kind === 'function' ? param.name : param.api || param.name }));
  return [...rows, ...Object.keys(call.params).filter(key => !rows.some(row => row.key === key)).map(key => ({ key, name: key, type: '原绑定' }))];
}
function chooseTarget(kind: string, call: AutomationStep | AutomationActionCall, value: string) {
  const available = kind === 'function' ? meta.value.functions : meta.value.actions;
  const item = available.find(row => JSON.stringify([row.id, row.version]) === value);
  if (!item?.version) return;
  call.target = item.id; call.version = item.version; call.params = {};
  for (const param of parameters(kind, call)) call.params[param.key] = form.definition.inputs.some(input => input.api === param.key) ? { source: 'input', path: param.key } : literal(initialValue(param.type));
  if (kind === 'action' && (!call.objectId || (call.objectId.source === 'literal' && call.objectId.value === ''))) call.objectId = form.definition.inputs.some(input => input.api === 'objectId') ? { source: 'input', path: 'objectId' } : literal();
}
function chooseCompensationTarget(step: AutomationStep, value: string) {
  if (step.compensation) chooseTarget('action', step.compensation, value);
}
function toggleParam(call: AutomationStep | AutomationActionCall, key: string, type: string, checked: boolean) {
  if (checked) call.params[key] = literal(initialValue(type)); else delete call.params[key];
}
function toggleCompensationParam(step: AutomationStep, key: string, type: string, checked: boolean) {
  if (step.compensation) toggleParam(step.compensation, key, type, checked);
}
function nextOptions(index: number) {
  return [{ value: '', label: '按顺序进入下一步' }, { value: '__end__', label: '结束流程' }, ...form.definition.steps.slice(index + 1).map(step => ({ value: step.id, label: step.name || `步骤 ${index + 2}` }))];
}
function compensation(step: AutomationStep, checked: boolean) {
  step.compensation = checked ? { target: '', version: '', objectId: step.objectId ? clone(step.objectId) : literal(), params: {} } : null;
}

type RunDetail = Omit<AutomationRun, 'inputs' | 'definition'> & {
  inputs: Record<string, unknown> | null;
  definition: AutomationPlan | null;
  valuesUnavailable?: string | null;
  expiresAt?: string | null;
  expiredCompensation?: { available: boolean; reason: string };
  compensationRecovery?: { state: 'expired'; expiresAt: string | null };
};
function childRuns(step: AutomationStepRun): { id: string; name: string; state: string }[] {
  if (!['parallel', 'foreach', 'repeat'].includes(step.kind) || !step.result || typeof step.result !== 'object') return [];
  const value = (step.result as { children?: unknown }).children;
  return Array.isArray(value) ? value.filter(item => item && typeof item.id === 'string') : [];
}
const runs = ref<AutomationRunSummary[]>([]), runPage = ref(1), runTotal = ref(0), run = ref<RunDetail | null>(null), runsLoading = ref(false), runLoading = ref(false);
const runLocked = computed(() => blocked.value || runLoading.value);
const runView = ref<'details' | 'lineage'>('details');
const selectedJobId = ref('');
const runNotice = computed(() => {
  if (!run.value?.errorMessage) return null;
  const historicalExpiry = run.value.errorCode === 'AUTOMATION_EXPIRED' && run.value.phase === 'compensation';
  return {
    type: historicalExpiry ? 'info' as const : run.value.state === 'expired' ? 'warning' as const : 'error' as const,
    message: historicalExpiry ? `已过期步骤的历史记录：${run.value.errorMessage}` : run.value.errorMessage,
  };
});
function syncRunSummary(detail: RunDetail | null) {
  if (!detail) return;
  runs.value = runs.value.map(item => (item.id === detail.id ? { ...item, state: detail.state, phase: detail.phase, cursor: detail.cursor, finishedAt: detail.finishedAt, errorCode: detail.errorCode, errorMessage: detail.errorMessage } : item));
}
async function loadRuns() {
  if (!selected.value) { runs.value = []; runTotal.value = 0; return; }
  const key = context(), id = selected.value.id, request = ++runSeq, detailAtStart = detailApplied; runsLoading.value = true;
  try {
    const result = await listAutomationRuns({ page: runPage.value, size: 20, automationId: id });
    if (visible(key) && id === selected.value?.id && request === runSeq) {
      runs.value = result.items; if (detailAtStart !== detailApplied) syncRunSummary(run.value); runTotal.value = result.total; runPage.value = result.page;
    }
  } catch (cause) { if (visible(key) && request === runSeq) error.value = (cause as Error).message; }
  finally { if (request === runSeq) runsLoading.value = false; }
}
let detailSeq = 0, detailApplied = 0;
async function loadRun(id: string, quiet = false) {
  const switching = run.value?.id !== id;
  if (switching) { runView.value = 'details'; run.value = null; }
  const key = context(), owner = selected.value?.id, request = ++detailSeq; stopPoll(); if (!quiet) { runLoading.value = true; error.value = ''; }
  try {
    const result = await getAutomationRun(id);
    if (!visible(key) || request !== detailSeq || owner !== selected.value?.id || result.id !== id) return;
    run.value = result; detailApplied++; syncRunSummary(result);
    if (['running', 'compensating', 'waiting_children', 'waiting_action', 'waiting_confirmation', 'waiting_function', 'cancel_requested'].includes(result.state)) {
      poll = setTimeout(() => { if (visible(key) && !busy.value && run.value?.id === id) void loadRun(id, true); }, 2500);
    }
  } catch (cause) { if (visible(key) && request === detailSeq) error.value = (cause as Error).message; }
  finally { if (request === detailSeq) runLoading.value = false; }
}
const startOpen = ref(false), runInputs = ref<Record<string, unknown>>({});
let startKey = '', startIntent = '';
function launch() {
  if (blocked.value || dirty.value || !selected.value?.enabled) return;
  if (executionPaused.value) { error.value = pauseMessage; return; }
  runInputs.value = Object.fromEntries(selected.value.definition.inputs.filter(input => input.required).map(input => [input.api, initialValue(input.type)]));
  startOpen.value = true;
}
function toggleInput(api: string, type: string, checked: boolean) {
  if (checked) runInputs.value[api] = initialValue(type); else delete runInputs.value[api];
}
async function start() {
  if (blocked.value || !selected.value) return;
  if (executionPaused.value) { error.value = pauseMessage; return; }
  const request = ++seq, id = selected.value.id, version = selected.value.version, key = context();
  const intent = JSON.stringify([id, version, runInputs.value]);
  if (intent !== startIntent) { startKey = crypto.randomUUID(); startIntent = intent; }
  busy.value = true; error.value = '';
  try {
    const result = await startAutomation(id, version, clone(runInputs.value), startKey);
    if (!active(request, key) || id !== selected.value?.id) return;
    startOpen.value = false; tab.value = 'runs'; runPage.value = 1; await Promise.all([loadRuns(), loadRun(result.id)]);
    if (active(request, key)) { startIntent = ''; startKey = ''; }
  } catch (cause) { if (active(request, key)) error.value = `${(cause as Error).message}；输入和本次幂等键已保留，再次提交相同输入会查询同一次发起结果`; }
  finally { if (request === seq) busy.value = false; }
}
const activeStep = (step: AutomationStepRun) => !!run.value && run.value.cursor === step.id && run.value.phase === step.phase;
const hasInput = (api: string) => Object.prototype.hasOwnProperty.call(runInputs.value, api);
const canResume = computed(() => {
  if (!run.value) return false;
  if (['blocked_access', 'running', 'compensating', 'waiting_children', 'waiting_action', 'waiting_function'].includes(run.value.state) || run.value.errorCode === 'AUTOMATION_CHILD_FAILED') return true;
  const action = run.value.steps.find(activeStep)?.action;
  return ['blocked_unknown', 'blocked_effects'].includes(run.value.state) && !!action && ['成功', '失败', '已撤回', '已对账'].includes(action.status) && !['pending', 'failed'].includes(action.localEffectsState ?? '');
});
const canCompensate = computed(() => run.value?.phase === 'forward' && (
  run.value.state === 'failed' || (run.value.state === 'expired' && run.value.expiredCompensation?.available === true)
));
async function runOperation(operation: 'resume' | 'retry-step' | 'compensate' | 'cancel', step?: AutomationStepRun, action?: 'confirm-action' | 'query-action' | 'restore-effects') {
  if (runLocked.value || !run.value || (step && !activeStep(step))) return;
  if (executionPaused.value && operation !== 'cancel' && action !== 'query-action' && action !== 'restore-effects') { error.value = pauseMessage; return; }
  const request = ++seq, id = run.value.id, key = context(); busy.value = true; error.value = ''; stopPoll();
  try {
    if (action && step) await automationActionControl(id, action, step.id, step.phase);
    else await controlAutomationRun(id, operation);
    if (!active(request, key) || id !== run.value?.id) return;
    await Promise.all([loadRun(id), loadRuns()]);
  } catch (cause) { if (active(request, key)) error.value = (cause as Error).message; }
  finally { if (request === seq) busy.value = false; }
}
function show(value: unknown): string {
  if (value == null) return '—';
  if (Array.isArray(value)) return value.map(show).join('、');
  if (typeof value === 'object') return Object.entries(value).map(([key, item]) => `${key}：${show(item)}`).join('；');
  return String(value);
}
const stateTone = (state: string): StatusTone => (
  ['succeeded', 'compensated'].includes(state) ? 'normal'
    : ['failed', 'blocked_unknown', 'compensation_incomplete'].includes(state) ? 'error'
      : ['running', 'compensating'].includes(state) ? 'running' : 'warning'
);
watch([kw, page], () => { if (open.value) void loadList(); });
watch(kw, () => { page.value = 1; });
watch(runPage, () => { if (open.value) void loadRuns(); });
watch(open, async value => {
  if (!value) { selectedJobId.value = ''; seq++; listSeq++; runSeq++; metaSeq++; detailSeq++; stopPoll(); startOpen.value = false; busy.value = false; loading.value = false; runLoading.value = false; listLoading.value = false; runsLoading.value = false; return; }
  const request = seq, key = context();
  boundContext.value = context(); error.value = ''; meta.value = emptyMeta();
  const runId = props.runId || run.value?.id; run.value = null; if (props.runId) tab.value = 'runs';
  await Promise.all([loadMeta(), ...(props.runId ? [loadRun(props.runId)] : [loadList(), loadRuns(), ...(runId ? [loadRun(runId)] : [])])]);
  if (active(request, key) && props.runId) return;
  if (active(request, key) && props.collectionTarget) { await create(); return; }
  if (active(request, key) && definitions.value.length && !selected.value && !creating.value) await select(definitions.value[0].id, true);
}, { immediate: true });
watch(context, () => {
  selectedJobId.value = ''; seq++; listSeq++; runSeq++; metaSeq++; detailSeq++; stopPoll();
  selected.value = null; creating.value = false; original.value = ''; run.value = null; runs.value = []; runTotal.value = 0; runPage.value = 1;
  startOpen.value = false; runInputs.value = {}; definitions.value = []; meta.value = emptyMeta(); metaError.value = '';
  busy.value = false; loading.value = false; runLoading.value = false; listLoading.value = false; runsLoading.value = false;
  error.value = '当前本体或版本已切换；请关闭后重新打开流程编排。';
});
</script>

<template>
  <SubPage v-if="open" :title="props.runId ? '流程运行详情' : '自动化编排'"
    :back-label="props.runId ? '返回详情' : '返回上一页'"
    :dirty="dirty" :saving="busy" :can-save="!blocked && dirty && !issues.length && !metaError"
    :readonly="!!props.runId || readonly || tab === 'runs'" save-text="保存流程"
    @back="close" @cancel="cancelEdit" @save="save">
    <template v-if="!props.runId" #actions>
      <a-button :disabled="busy || loading" @click="loadList(); loadMeta()">刷新目录</a-button>
      <a-button :disabled="blocked" @click="create">新建流程</a-button>
      <a-button v-if="selected && !creating" :disabled="blocked || dirty || !selected.enabled || executionPaused" @click="launch">运行当前流程</a-button>
    </template>

    <div class="flow-sub-wrap">
      <a-alert v-if="error || metaError" type="error" :message="error || metaError" show-icon class="flow-alert" />
      <div class="flow-layout" :class="{ 'flow-standalone': props.runId }">
        <aside v-if="!props.runId" class="flow-list">
          <a-input-search v-model:value="kw" placeholder="搜索流程名称..." allow-clear :disabled="busy" />
          <a-spin :spinning="listLoading">
            <div class="flow-list-items">
              <button v-for="item in definitions" :key="item.id" type="button" class="flow-list-item"
                :class="{ selected: selected?.id === item.id && !creating }" :disabled="busy" @click="select(item.id)">
                <strong>{{ item.name }}</strong>
                <span class="flow-list-meta">
                  <span>{{ item.stepCount }} 步</span>
                  <StatusDot :tone="item.enabled ? 'normal' : 'draft'" :text="item.enabled ? '已启用' : '已停用'" />
                </span>
              </button>
              <a-empty v-if="!definitions.length && !listLoading" description="暂无流程" />
            </div>
          </a-spin>
          <AppPagination v-model:page="page" :size="20" :total="total" variant="simple" unit="个流程" :empty="false" />
        </aside>

        <div class="flow-main">
          <template v-if="creating || selected || props.runId">
            <div v-if="!props.runId" class="flow-heading">
              <strong>{{ creating ? '新建流程' : selected?.name }}</strong>
              <StatusDot v-if="selected" :tone="selected.enabled ? 'normal' : 'draft'" :text="selected.enabled ? '已启用' : '已停用'" />
            </div>
            <a-tabs v-if="!props.runId" v-model:active-key="tab" class="flow-tabs">
              <a-tab-pane key="definition" tab="步骤定义" />
              <a-tab-pane key="runs" tab="运行记录" :disabled="!selected" />
            </a-tabs>

            <div v-if="tab === 'definition'" class="flow-editor">
              <a-spin v-if="loading" />
              <fieldset :disabled="blocked" class="flow-fields">
                <div class="flow-form-grid">
                  <label>流程名称<a-input v-model:value="form.name" :disabled="blocked" :maxlength="120" /></label>
                  <label>失败处理<a-select v-model:value="form.definition.failure" :disabled="blocked" :options="[{ value: 'stop', label: '停止并保留现场' }, { value: 'compensate', label: '执行已配置补偿' }]" /></label>
                  <label>运行有效期（秒，0 为不限）<a-input-number v-model:value="form.definition.validitySeconds" :min="0" :max="604800" :precision="0" :disabled="blocked" /></label>
                  <label class="flow-switch-field">保存后启用<a-switch v-model:checked="form.enabled" :disabled="blocked" /></label>
                </div>

                <Disclosure title="调用标识（高级）">
                  <template #extra><span class="num">{{ form.code || '自动生成' }}</span></template>
                  <div class="flow-code-wrap">
                    <span class="flow-code-label">流程编码</span>
                    <DefinitionCodeInput v-model:value="form.code" :disabled="blocked || !creating" :maxlength="48" />
                  </div>
                </Disclosure>

                <section class="flow-section">
                  <header>
                    <strong>流程输入</strong>
                    <a-button size="small" :disabled="blocked || form.definition.inputs.length >= 40" @click="addInput">添加输入</a-button>
                  </header>
                  <div v-for="(input, index) in form.definition.inputs" :key="index" class="flow-input-row">
                    <a-input v-model:value="input.name" placeholder="名称" aria-label="输入名称" :disabled="blocked" :maxlength="80" />
                    <a-input v-model:value="input.api" placeholder="编码" aria-label="输入编码" :disabled="blocked" :maxlength="40" />
                    <a-select v-model:value="input.type" :options="valueTypes" :disabled="blocked" aria-label="输入类型" />
                    <a-checkbox v-model:checked="input.required" :disabled="blocked">必填</a-checkbox>
                    <a-button size="small" :disabled="blocked" @click="form.definition.inputs.splice(index, 1)">移除</a-button>
                  </div>
                </section>

                <div class="flow-step-list">
                  <article v-for="(step, index) in form.definition.steps" :key="step.id" class="flow-step">
                    <header class="flow-step-head">
                      <span class="flow-index">{{ index + 1 }}</span>
                      <a-input v-model:value="step.name" :disabled="blocked" :maxlength="120" aria-label="步骤名称" />
                      <a-select :value="step.kind" :options="[{ value: 'action', label: '业务动作' }, { value: 'function', label: '纯计算函数' }, { value: 'branch', label: '条件分支' }, { value: 'parallel', label: '并行汇合' }, { value: 'foreach', label: '集合逐项' }, { value: 'repeat', label: '有限循环' }]" :disabled="blocked" aria-label="步骤类型" @change="changeKind(step, $event)" />
                      <a-button :disabled="blocked" size="small" @click="form.definition.steps.splice(index, 1)">移除</a-button>
                    </header>

                    <template v-if="['action', 'function'].includes(step.kind)">
                      <label class="flow-field-label">{{ step.kind === 'action' ? '动作' : '函数' }}
                        <a-select :value="step.target ? targetValue(step) : undefined" :options="targetOptions(step.kind, step)" :disabled="blocked" show-search option-filter-prop="label" placeholder="从当前本体能力目录选择" @change="chooseTarget(step.kind, step, $event)" />
                      </label>
                      <div v-if="step.kind === 'action' && step.objectId" class="flow-map">
                        <label>目标对象编号</label>
                        <AutomationBindingEditor v-model="step.objectId" :inputs="inputPaths" :steps="stepPaths(index)" :context="contextPaths" :allow-subpath="true" :disabled="blocked" />
                      </div>
                      <div v-for="param in parameters(step.kind, step)" :key="param.key" class="flow-map">
                        <label>
                          <a-checkbox :checked="!!step.params[param.key]" :disabled="blocked || !!param.required" @change="toggleParam(step, param.key, param.type, $event.target.checked)">{{ param.name }}</a-checkbox>
                          <small>{{ formatType(param.type) }}{{ param.required ? ' · 必填' : '' }}</small>
                        </label>
                        <AutomationBindingEditor v-if="step.params[param.key]" v-model="step.params[param.key]" :inputs="inputPaths" :steps="stepPaths(index)" :context="contextPaths" :allow-subpath="true" :disabled="blocked" />
                      </div>
                    </template>

                    <template v-else-if="step.condition">
                      <div class="flow-map"><label>条件左值</label><AutomationBindingEditor v-model="step.condition.left" :inputs="inputPaths" :steps="stepPaths(index)" :context="contextPaths" :allow-subpath="true" :disabled="blocked" /></div>
                      <div class="flow-map"><label>比较方式</label><a-select v-model:value="step.condition.op" :options="[{ value: 'eq', label: '等于' }, { value: 'ne', label: '不等于' }, { value: 'gt', label: '大于' }, { value: 'gte', label: '大于等于' }, { value: 'lt', label: '小于' }, { value: 'lte', label: '小于等于' }, { value: 'in', label: '属于列表' }, { value: 'notIn', label: '不属于列表' }, { value: 'isNull', label: '为空' }, { value: 'notNull', label: '不为空' }]" :disabled="blocked" /></div>
                      <div v-if="!['isNull', 'notNull'].includes(step.condition.op) && step.condition.right" class="flow-map"><label>条件右值</label><AutomationBindingEditor v-model="step.condition.right" :inputs="inputPaths" :steps="stepPaths(index)" :context="contextPaths" :allow-subpath="true" :disabled="blocked" /></div>
                    </template>

                    <AutomationGroupEditor v-if="['parallel', 'foreach', 'repeat'].includes(step.kind)" v-model="form.definition.steps[index]" :owner="form.code" :inputs="inputPaths" :steps="stepPaths(index)" :context="contextPaths" :disabled="blocked" />
                    <div class="flow-map"><label>{{ step.kind === 'branch' ? '满足条件时' : '完成后' }}</label><a-select :value="step.next || ''" :options="nextOptions(index)" :disabled="blocked" @change="step.next = $event || null" /></div>
                    <div v-if="step.kind === 'branch'" class="flow-map"><label>不满足条件时</label><a-select :value="step.otherwise || '__end__'" :options="nextOptions(index).filter(option => option.value)" :disabled="blocked" @change="step.otherwise = $event" /></div>

                    <template v-if="['action', 'function'].includes(step.kind)">
                      <div class="flow-compensation-head"><a-checkbox :checked="!!step.compensation" :disabled="blocked" @change="compensation(step, $event.target.checked)">配置显式补偿动作</a-checkbox></div>
                      <div v-if="step.compensation" class="flow-compensation">
                        <label class="flow-field-label">补偿动作<a-select :value="step.compensation.target ? targetValue(step.compensation) : undefined" :options="targetOptions('action', step.compensation)" :disabled="blocked" show-search option-filter-prop="label" placeholder="选择补偿动作" @change="chooseCompensationTarget(step, $event)" /></label>
                        <div class="flow-map"><label>补偿对象编号</label><AutomationBindingEditor v-model="step.compensation.objectId" :inputs="inputPaths" :steps="stepPaths(index, true)" :context="contextPaths" :allow-subpath="true" :disabled="blocked" /></div>
                        <div v-for="param in parameters('action', step.compensation)" :key="param.key" class="flow-map">
                          <label><a-checkbox :checked="!!step.compensation.params[param.key]" :disabled="blocked || !!param.required" @change="toggleCompensationParam(step, param.key, param.type, $event.target.checked)">{{ param.name }}</a-checkbox><small>{{ formatType(param.type) }}</small></label>
                          <AutomationBindingEditor v-if="step.compensation.params[param.key]" v-model="step.compensation.params[param.key]" :inputs="inputPaths" :steps="stepPaths(index, true)" :context="contextPaths" :allow-subpath="true" :disabled="blocked" />
                        </div>
                      </div>
                    </template>
                  </article>
                </div>
                <a-button block :disabled="blocked || form.definition.steps.length >= 32" @click="form.definition.steps.push(newStep(form.definition.steps))">+ 添加步骤</a-button>
              </fieldset>
              <ul v-if="issues.length" class="flow-issues"><li v-for="issue in issues" :key="issue">{{ issue }}</li></ul>
            </div>

            <div v-else class="flow-runs" :class="{ 'show-lineage': runView === 'lineage' && !!run }">
              <div v-if="!props.runId" v-show="runView !== 'lineage' || !run" class="flow-run-list">
                <div class="flow-run-toolbar">
                  <strong>运行记录</strong>
                  <a-button size="small" :loading="runsLoading" @click="loadRuns">刷新</a-button>
                </div>
                <button v-for="item in runs" :key="item.id" type="button" class="flow-run-item" :class="{ selected: run?.id === item.id }" :disabled="busy" @click="loadRun(item.id)">
                  <span class="num">{{ item.id }}</span>
                  <StatusDot :tone="stateTone(item.state)" :text="flowStates[item.state] || item.state" />
                  <small>{{ item.startedAt }}</small>
                </button>
                <AppPagination v-model:page="runPage" :size="20" :total="runTotal" variant="simple" unit="次运行" />
              </div>

              <div class="flow-run-detail" :class="{ 'lineage-active': runView === 'lineage' }">
                <a-spin v-if="runLoading" />
                <template v-if="run">
                  <div class="flow-run-toolbar">
                    <div class="flow-run-title">
                      <a-button v-if="run.origin?.parentRunId" type="link" @click="loadRun(run.origin.parentRunId)">返回父流程</a-button>
                      <strong>{{ run.name }}</strong>
                      <StatusDot :tone="stateTone(run.state)" :text="flowStates[run.state] || run.state" />
                    </div>
                    <a-space wrap>
                      <a-button :type="runView === 'details' ? 'primary' : 'default'" @click="runView = 'details'">运行详情</a-button>
                      <a-button :type="runView === 'lineage' ? 'primary' : 'default'" @click="runView = 'lineage'">运行血缘</a-button>
                      <a-button :disabled="busy" @click="loadRun(run.id)">刷新状态</a-button>
                      <a-button v-if="['waiting_children', 'waiting_action', 'waiting_function', 'waiting_confirmation', 'blocked_unknown', 'blocked_effects', 'blocked_access', 'running', 'compensating'].includes(run.state) || run.errorCode === 'AUTOMATION_CHILD_FAILED'" :disabled="runLocked || !canResume || executionPaused" @click="runOperation('resume')">继续流程</a-button>
                      <a-popconfirm v-if="['pending', 'running', 'waiting_children', 'compensating', 'waiting_function', 'waiting_action', 'waiting_confirmation', 'blocked_unknown', 'blocked_access', 'blocked_effects'].includes(run.state)" title="停止本次流程并请求取消正在运行的函数任务？" @confirm="runOperation('cancel')">
                        <a-button danger :disabled="runLocked">取消流程</a-button>
                      </a-popconfirm>
                      <a-popconfirm v-if="run.state === 'failed' && run.errorCode !== 'AUTOMATION_CHILD_FAILED'" title="使用同一次运行的已保存输入重试当前失败步骤？" @confirm="runOperation('retry-step')">
                        <a-button :disabled="runLocked || executionPaused">重试失败步骤</a-button>
                      </a-popconfirm>
                      <a-popconfirm v-if="canCompensate" :title="run.state === 'expired' ? '正向流程已过期，保持原期限，仅补偿已成功且配置补偿的步骤？' : '执行已配置的显式补偿动作？'" @confirm="runOperation('compensate')">
                        <a-button :disabled="runLocked || executionPaused">执行补偿</a-button>
                      </a-popconfirm>
                    </a-space>
                  </div>

                  <div v-if="runView==='lineage'" class="flow-runtime-lineage"><Lineage :key="run.id" :runtime-root="{kind:'automation',runId:run.id}" /></div>
                  <template v-else>
                    <a-alert v-if="run.valuesUnavailable" type="warning" :message="run.valuesUnavailable" show-icon />
                    <a-alert v-if="runNotice" :type="runNotice.type" :message="runNotice.message" show-icon />
                    <a-alert v-if="run.state === 'expired'" type="warning" :message="run.expiredCompensation?.reason || '正向流程已过期，不能继续执行'" show-icon />
                    <a-alert v-if="run.compensationRecovery" type="info" :message="`由已过期运行发起人工补偿 · 原有效期：${run.compensationRecovery.expiresAt || '不限'}；原正向流程不再继续`" show-icon />
                    <dl class="flow-record">
                      <dt>运行编号</dt><dd class="num">{{ run.id }}</dd>
                      <dt>正向有效期</dt><dd>{{ run.expiresAt || '不限' }}</dd>
                      <dt>输入</dt><dd>{{ show(run.inputs) }}</dd>
                    </dl>

                    <article v-for="step in run.steps" :key="`${step.phase}:${step.id}`" class="flow-run-step">
                      <header>
                        <strong>{{ step.name }}</strong>
                        <span>{{ step.phase === 'compensation' ? '补偿' : '正向' }} · 尝试 {{ step.attempts }}</span>
                        <StatusDot :tone="stateTone(step.state)" :text="flowStates[step.state] || step.state" />
                      </header>
                      <template v-if="['parallel', 'foreach', 'repeat'].includes(step.kind)">
                        <div v-if="childRuns(step).length" class="flow-child-runs">
                          <button v-for="(child, index) in childRuns(step)" :key="child.id" type="button" @click="loadRun(child.id)">
                            <span class="flow-child-index">{{ index + 1 }}</span>
                            <span><strong>{{ child.name }}</strong><small class="num">{{ child.id }}</small></span>
                            <StatusDot :tone="stateTone(child.state)" :text="flowStates[child.state] || child.state" />
                            <span>查看</span>
                          </button>
                        </div>
                        <Disclosure title="查看冻结输入与汇合结果">
                          <dl class="flow-record"><dt>实际入参</dt><dd>{{ show(step.inputs) }}</dd><dt>步骤结果</dt><dd>{{ show(step.result) }}</dd></dl>
                        </Disclosure>
                      </template>
                      <dl v-else class="flow-record"><dt>实际入参</dt><dd>{{ show(step.inputs) }}</dd><dt>步骤结果</dt><dd>{{ show(step.result) }}</dd></dl>
                      <a-button v-if="step.jobId" class="flow-job-btn" @click="selectedJobId = step.jobId">查看原函数任务 {{ step.jobId }}</a-button>
                      <p v-if="step.errorMessage" class="c-error">{{ step.errorMessage }}</p>
                      <div v-if="step.action" class="flow-action">
                        <div class="flow-action-title">
                          <strong>{{ step.action.action }}</strong>
                          <span>{{ step.action.status }}</span>
                        </div>
                        <dl class="flow-record">
                          <dt>对象</dt><dd>{{ step.action.objLabel || step.action.objId }}</dd>
                          <dt>参数</dt><dd>{{ step.action.params }}</dd>
                          <dt>原回执</dt><dd>{{ step.action.extRef || '尚无外部回执' }}</dd>
                          <template v-for="field in reviewFields(step.action)" :key="field.label"><dt>{{ field.label }}</dt><dd>{{ field.value }}</dd></template>
                        </dl>
                        <p v-if="step.action.unknownReason" class="c-error">{{ step.action.unknownReason }}</p>
                        <a-space v-if="activeStep(step)">
                          <a-popconfirm v-if="step.action.can?.confirm && step.action.status === '待确认'" title="已核对当前对象、参数及效果，确认执行？" @confirm="runOperation('resume', step, 'confirm-action')">
                            <a-button type="primary" :disabled="runLocked || executionPaused">确认执行此动作</a-button>
                          </a-popconfirm>
                          <a-button v-if="['blocked_unknown', 'waiting_action'].includes(step.state)" :disabled="runLocked" @click="runOperation('resume', step, 'query-action')">查询原回执</a-button>
                          <a-popconfirm v-if="step.action.can?.restoreLocalEffects" title="仅恢复该动作已完成外部回执对应的平台效果？" @confirm="runOperation('resume', step, 'restore-effects')">
                            <a-button :disabled="runLocked">恢复平台效果</a-button>
                          </a-popconfirm>
                          <a-button v-if="step.state === 'blocked_effects' && step.action.localEffectsState === 'applied'" :disabled="runLocked || executionPaused" @click="runOperation('resume')">平台效果已恢复，继续</a-button>
                        </a-space>
                      </div>
                      <Disclosure v-if="step.history?.length" title="步骤处置记录">
                        <ul><li v-for="(entry, index) in step.history" :key="index">{{ show(entry) }}</li></ul>
                      </Disclosure>
                    </article>
                  </template>
                </template>
                <a-empty v-else-if="!runLoading" description="选择一次运行查看步骤和回执" />
              </div>
            </div>
          </template>
          <a-empty v-else class="flow-empty" description="选择流程，或新建一个流程" />
        </div>
      </div>

      <a-modal :open="startOpen" title="运行流程" :z-index="1050" :width="'min(560px, 94vw)'" :body-style="{ maxHeight: '70vh', overflowY: 'auto' }" :confirm-loading="busy" :closable="!busy" :mask-closable="!busy" :keyboard="!busy" :ok-button-props="{ disabled: blocked || executionPaused }" ok-text="发起运行" @ok="start" @cancel="!busy && (startOpen = false)">
        <div v-if="selected" class="flow-launch">
          <strong>{{ selected.name }}</strong>
          <div v-for="input in selected.definition.inputs" :key="input.api" class="flow-launch-input">
            <label>
              <a-checkbox v-if="!input.required" :checked="hasInput(input.api)" :disabled="busy" @change="toggleInput(input.api, input.type, $event.target.checked)">填写</a-checkbox>
              {{ input.name }}
              <small v-if="input.required">必填</small>
            </label>
            <AutomationValueEditor v-if="input.required || hasInput(input.api)" v-model="runInputs[input.api]" :fixed-type="input.type" :disabled="busy" />
          </div>
          <a-alert v-if="error" type="error" :message="error" show-icon />
        </div>
      </a-modal>
    </div>
  </SubPage>
  <FunctionJobs v-if="open && selectedJobId" :job-id="selectedJobId" :drawer-z-index="1050" @select="selectedJobId = $event" />
</template>

<style scoped>
.flow-sub-wrap { flex: 1; min-height: 0; display: flex; flex-direction: column; padding: 16px 24px 20px; }
.flow-alert { flex: 0 0 auto; margin-bottom: 12px; }
.flow-layout { display: grid; grid-template-columns: 248px minmax(0, 1fr); gap: 20px; flex: 1; min-height: 0; min-width: 0; }
.flow-layout.flow-standalone, .flow-standalone .flow-runs { grid-template-columns: minmax(0, 1fr); }
.flow-list { display: flex; flex-direction: column; gap: 12px; min-width: 0; min-height: 0; border-right: 1px solid var(--line-subtle, var(--g4)); padding-right: 16px; }
.flow-list > :deep(.ant-spin-nested-loading) { flex: 1; min-height: 0; overflow: auto; }
.flow-list-items { display: flex; flex-direction: column; }
.flow-list-item, .flow-run-item { border: 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); background: transparent; text-align: left; padding: 10px 8px; cursor: pointer; display: grid; gap: 4px; min-width: 0; color: var(--text-1); width: 100%; overflow-wrap: anywhere; }
.flow-list-item:hover, .flow-run-item:hover { background: var(--g2); }
.flow-list-item.selected, .flow-run-item.selected { background: var(--brand-bg); color: var(--text-1); }
.flow-list-meta { display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: var(--font-secondary); color: var(--text-3); }
.flow-main { min-width: 0; min-height: 0; display: flex; flex-direction: column; }
.flow-heading, .flow-run-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.flow-heading strong { font-size: var(--font-section); }
.flow-run-title { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.flow-tabs { flex: 0 0 auto; }
.flow-tabs :deep(.ant-tabs-content-holder) { display: none; }
.flow-editor { flex: 1; min-height: 0; overflow: auto; padding-right: 8px; padding-top: 8px; }
.flow-fields { border: 0; padding: 0; margin: 0; min-width: 0; display: grid; gap: 18px; }
.flow-form-grid { display: grid; grid-template-columns: minmax(200px, 1.4fr) minmax(160px, 1fr) minmax(160px, 1fr) 120px; gap: 14px; }
.flow-form-grid label, .flow-field-label { display: grid; gap: 6px; min-width: 0; font-size: var(--font-secondary); color: var(--text-3); }
.flow-switch-field { align-content: start; }
.flow-form-grid :deep(.ant-input-number) { width: 100%; }
.flow-code-wrap { display: flex; align-items: center; gap: 16px; max-width: 480px; }
.flow-code-label { flex: none; color: var(--text-3); }
.flow-section { border-top: 1px solid var(--line-subtle, var(--g4)); padding-top: 14px; display: grid; gap: 12px; }
.flow-section > header { display: flex; align-items: center; justify-content: space-between; }
.flow-input-row { display: grid; grid-template-columns: minmax(90px, 1fr) minmax(90px, 1fr) 110px 64px 56px; gap: 8px; align-items: center; }
.flow-step-list { display: grid; gap: 4px; border-top: 1px solid var(--line-subtle, var(--g4)); }
.flow-step { border-bottom: 1px solid var(--line-subtle, var(--g4)); padding: 16px 0; display: grid; gap: 14px; min-width: 0; }
.flow-step-head { display: flex; gap: 10px; align-items: center; min-width: 0; }
.flow-index { display: grid; place-items: center; flex: 0 0 24px; height: 24px; border-radius: 50%; background: var(--brand-bg); color: var(--brand); font-weight: 600; font-size: var(--font-secondary); }
.flow-step-head > :deep(.ant-input) { min-width: 80px; flex: 1; }
.flow-step-head > :deep(.ant-select) { width: 136px; flex: 0 0 136px; }
.flow-map { display: grid; grid-template-columns: 148px minmax(0, 1fr); gap: 12px; align-items: start; min-width: 0; }
.flow-map > label { font-size: var(--font-secondary); color: var(--text-2); padding-top: 5px; overflow-wrap: anywhere; }
.flow-map small { display: block; font-size: var(--font-caption); color: var(--text-3); margin-top: 4px; }
.flow-compensation-head { border-top: 1px solid var(--line-subtle, var(--g4)); padding-top: 12px; }
.flow-compensation { border-left: 2px solid var(--g5); padding-left: 14px; display: grid; gap: 12px; min-width: 0; }
.flow-issues { color: var(--error); font-size: var(--font-secondary); padding-left: 20px; margin: 12px 0; }
.flow-runs { display: grid; grid-template-columns: 240px minmax(0, 1fr); gap: 18px; flex: 1; min-width: 0; min-height: 0; padding-top: 8px; }
.flow-run-list, .flow-run-detail { min-width: 0; min-height: 0; overflow: auto; display: flex; flex-direction: column; gap: 12px; }
.flow-run-item small { font-size: var(--font-caption); color: var(--text-3); }
.flow-run-step { border-top: 1px solid var(--line-subtle, var(--g4)); padding: 14px 0; display: grid; gap: 12px; }
.flow-run-step > header { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
.flow-run-step > header > span { font-size: var(--font-secondary); color: var(--text-3); }
.flow-record { margin: 0; display: grid; grid-template-columns: 90px minmax(0, 1fr); gap: 6px 12px; font-size: var(--font-secondary); }
.flow-record dt { color: var(--text-3); }
.flow-record dd { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.flow-action { background: var(--g2); padding: 12px 14px; border-radius: var(--radius); display: grid; gap: 10px; }
.flow-action-title { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; }
.flow-action-title span { color: var(--text-3); font-size: var(--font-secondary); }
.flow-job-btn { justify-self: start; }
.flow-runs.show-lineage { grid-template-columns:minmax(0,1fr); }
.flow-run-detail.lineage-active { overflow: hidden; }
.flow-runtime-lineage { display: flex; flex: 1; min-height: 0; min-width: 0; }
.flow-empty { margin: auto; }
.flow-launch { display: grid; gap: 16px; }
.flow-launch-input { display: grid; gap: 8px; }
.flow-launch-input label { display: flex; align-items: center; gap: 8px; }
.flow-launch-input small { font-size: var(--font-caption); color: var(--text-3); }
button:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
@media (max-width: 1000px) {
  .flow-layout { grid-template-columns: 200px minmax(0, 1fr); gap: 12px; }
  .flow-runs { grid-template-columns: 1fr; }
  .flow-run-list { max-height: 200px; flex: 0 0 auto; }
  .flow-form-grid { grid-template-columns: 1fr 1fr; }
  .flow-map { grid-template-columns: 1fr; }
  .flow-step-head { flex-wrap: wrap; }
  .flow-input-row { grid-template-columns: 1fr 1fr; }
}
@media (max-width: 650px) {
  .flow-sub-wrap { padding: 12px 16px; }
  .flow-layout { grid-template-columns: 1fr; }
  .flow-list { max-height: 180px; border-right: 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); padding-right: 0; padding-bottom: 12px; }
  .flow-form-grid { grid-template-columns: 1fr; }
  .flow-record { grid-template-columns: 76px minmax(0, 1fr); }
}
.flow-child-runs { display: grid; gap: 8px; }
.flow-child-runs > button { display: flex; align-items: center; gap: 14px; width: 100%; padding: 10px 12px; background: var(--g1); color: inherit; border: var(--border); border-radius: var(--radius); text-align: left; cursor: pointer; }
.flow-child-runs > button:hover { border-color: var(--brand); }
.flow-child-runs > button > span:nth-child(2) { display: grid; gap: 4px; flex: 1; min-width: 0; }
.flow-child-runs small { font-size: var(--font-caption); color: var(--text-3); overflow-wrap: anywhere; }
.flow-child-index { color: var(--text-3); min-width: 20px; }
</style>
