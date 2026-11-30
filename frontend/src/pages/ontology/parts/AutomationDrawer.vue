<script setup lang="ts">
import StatusDot from '@/components/StatusDot.vue';
import FormModal from '@/components/layout/FormModal.vue';
import { createDefinitionCode } from '@/utils/definitionCode';

import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { message } from 'ant-design-vue';
import { currentApiContext, isApiError } from '@/api/http';
import { useReadonly } from '@/composables/useReadonly';
import { useAppStore } from '@/stores/app';
import { usePreviewStore } from '@/stores/preview';
import { confirmDiscard, useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { listAutomations, getAutomation, getAutomationMeta, createAutomation, saveAutomation, listAutomationRuns, getAutomationRun, startAutomation, controlAutomationRun, automationActionControl, decideAutomationApproval, type AutomationDefinition, type AutomationSummary, type AutomationPlan, type AutomationStep, type AutomationBinding, type AutomationActionCall, type AutomationMeta, type AutomationRunSummary, type AutomationRun, type AutomationStepRun, type AutomationParam, type AutomationApprovalDecision } from '@/api/automations';
import type { FunctionSchema } from '@/api/functions';
import { queryExtSystems } from '@/api/integration';
import { isConnectorsReal, listAllFetchOperations, listConnectorOperations, type ExtOperation } from '@/api/connectors';
import AppPagination from '@/components/AppPagination.vue';
import Lineage from '../Lineage.vue';
import FunctionJobs from '@/pages/functions/FunctionJobs.vue';
import AutomationBindingEditor from './AutomationBindingEditor.vue';
import AutomationValueEditor from './AutomationValueEditor.vue';
import AutomationGroupEditor from './AutomationGroupEditor.vue';
import AutomationCanvas from './AutomationCanvas.vue';
import AutomationRunStep from './AutomationRunStep.vue';
import WorkshopObjectSelect from '@/pages/qa/pages/WorkshopObjectSelect.vue';
import { qaReal } from '@/api/qa';
import { flowStates, flowTone as stateTone, showFlowValue as show, initialValue, literal, newStep, planErrors, requiredPreviousSteps, stepKinds, valueTypes } from './automationPlan';

const open = defineModel<boolean>('open', { required: true });
const props = defineProps<{ runId?: string; automationId?: string; triggerLabel?: string; collectionTarget?: { id: string; name: string; version: number } }>();
const { readonly } = useReadonly();
const app = useAppStore();
const preview = usePreviewStore();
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
const selectedStepId = ref('');
const inspectedSteps = computed(() => form.definition.steps.flatMap((step, index) => step.id === selectedStepId.value ? [{ step, index }] : []));
const approverOptions = computed(() => (meta.value.approvers ?? []).map(person => ({ value: person.id, label: person.name })));
const definitionTrigger = computed(() => form.code === props.automationId ? props.triggerLabel : undefined);
function aiStepIds(definition: AutomationPlan | null) {
  return definition?.steps.flatMap(step => step.kind === 'function'
    && meta.value.functions.some(item => item.id === step.target && item.version === step.version && item.runtimeMode === 'llm') ? [step.id] : []) ?? [];
}
watch(() => form.definition.steps.map(step => step.id), ids => {
  if (!ids.includes(selectedStepId.value)) selectedStepId.value = ids[0] ?? '';
}, { immediate: true, flush: 'sync' });
const original = ref(''), boundContext = ref('');
const formText = () => JSON.stringify(form);
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value));
const dirty = computed(() => open.value && !!original.value && (formText() !== original.value || !!draftConnectorParamKey.value.trim()));
useUnsavedGuard(dirty);
const context = () => JSON.stringify(currentApiContext());
const blocked = computed(() => readonly.value || busy.value || loading.value || boundContext.value !== context());
const issues = computed(() => {
  if (!creating.value && !selected.value) return [];
  const errors = planErrors(form.definition);
  if (!form.name.trim()) errors.unshift('请填写流程名称');
  return errors;
});
let seq = 0, listSeq = 0, runSeq = 0, metaSeq = 0, connSeq = 0, disposed = false, poll: ReturnType<typeof setTimeout> | undefined;
const visible = (key: string) => !disposed && open.value && key === context();
const active = (request: number, key: string) => visible(key) && request === seq;
function stopPoll() { if (poll) clearTimeout(poll); poll = undefined; }
onBeforeUnmount(() => { disposed = true; seq++; listSeq++; runSeq++; metaSeq++; connSeq++; detailSeq++; stopPoll(); });

const connectorSystems = ref<{ id: string; name: string }[]>([]);
const connectorOps = ref<ExtOperation[]>([]);
const connectorLoading = ref(false);
const draftSysByStep = reactive<Record<string, string>>({});
const draftConnectorParamKey = ref('');

async function loadConnectorCatalog() {
  if (!isConnectorsReal()) {
    connectorSystems.value = [];
    connectorOps.value = [];
    return;
  }
  const request = ++connSeq, key = context();
  connectorLoading.value = true;
  try {
    const [sysRes, fetchRes] = await Promise.allSettled([
      queryExtSystems(1, 100),
      listAllFetchOperations(),
    ]);
    if (!visible(key) || request !== connSeq) return;
    const nonDbSystems = sysRes.status === 'fulfilled'
      ? sysRes.value.items.filter(s => !s.endpoint?.startsWith('database://')).map(s => ({ id: s.id, name: s.name }))
      : [];
    const opMap = new Map<string, ExtOperation>();
    if (fetchRes.status === 'fulfilled') {
      for (const op of fetchRes.value.items ?? []) {
        opMap.set(`${op.sysCode}.${op.code}`, op);
      }
    }
    if (nonDbSystems.length) {
      const perSys = await Promise.allSettled(nonDbSystems.map(s => listConnectorOperations(s.id)));
      if (!visible(key) || request !== connSeq) return;
      for (const res of perSys) {
        if (res.status !== 'fulfilled') continue;
        for (const op of res.value.items ?? []) {
          opMap.set(`${op.sysCode}.${op.code}`, op);
        }
      }
    }
    const sysMap = new Map(nonDbSystems.map(s => [s.id, s]));
    for (const op of opMap.values()) {
      if (!sysMap.has(op.sysCode)) sysMap.set(op.sysCode, { id: op.sysCode, name: op.sysCode });
    }
    connectorSystems.value = [...sysMap.values()];
    connectorOps.value = [...opMap.values()];
  } finally {
    if (request === connSeq) connectorLoading.value = false;
  }
}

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
  const definition: AutomationPlan = { inputs: [{ api: 'objectId', name: '目标对象编号', type: 'string', required: true }], steps: [], failure: 'compensate', validitySeconds: 3600 };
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
  commitDraftConnectorParam();
  if (blocked.value || !dirty.value || issues.value.length) return;
  if (creating.value && !/^[A-Za-z][A-Za-z0-9_-]{0,47}$/.test(form.code)) {
    form.code = createDefinitionCode('flow');
  }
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
function addStep() {
  const step = newStep(form.definition.steps);
  form.definition.steps.push(step);
  selectedStepId.value = step.id;
}
function connectStep(id: string, path: 'next' | 'otherwise', to: string) {
  if (blocked.value) return;
  const index = form.definition.steps.findIndex(item => item.id === id);
  const step = form.definition.steps[index];
  if (!step || (path === 'otherwise' && (step.kind !== 'branch' || !to))) return;
  if (to && to !== '__end__' && form.definition.steps.findIndex(item => item.id === to) <= index) return;
  step[path] = to || null;
}
function changeKind(step: AutomationStep, kind: AutomationStep['kind']) {
  step.kind = kind; step.target = ''; step.version = ''; step.params = {}; step.compensation = null;
  delete draftSysByStep[step.id];
  step.objectId = kind === 'action' ? literal() : null;
  step.condition = kind === 'branch' ? { left: literal(), op: 'eq', right: literal() } : null;
  step.otherwise = kind === 'branch' ? '__end__' : null;
  step.calls = ['parallel', 'foreach', 'repeat'].includes(kind) ? [{ target: '', version: 1, inputs: {} }] : [];
  step.items = kind === 'foreach' ? literal([]) : null; step.collection = null;
  step.repeatCount = 1; step.concurrency = kind === 'parallel' ? 4 : 1;
  step.approval = kind === 'approval' ? { assigneeId: '', timeoutSeconds: 300 } : null;
}
function connectorTargetParts(step: AutomationStep): { sysCode: string; opCode: string } {
  const raw = step.target ?? '';
  const dot = raw.indexOf('.');
  if (dot > 0) return { sysCode: raw.slice(0, dot), opCode: raw.slice(dot + 1) };
  return { sysCode: draftSysByStep[step.id] ?? '', opCode: '' };
}
function opsForStepKind(kind: AutomationStep['kind'], sysCode?: string): ExtOperation[] {
  return connectorOps.value.filter((op) => {
    const purposeOk = kind === 'emit' ? op.purpose === 'emit' : (op.purpose === 'fetch' || op.purpose === 'probe');
    return purposeOk && (!sysCode || op.sysCode === sysCode);
  });
}
function selectedConnectorOp(step: AutomationStep): ExtOperation | undefined {
  const { sysCode, opCode } = connectorTargetParts(step);
  if (!sysCode || !opCode) return undefined;
  return connectorOps.value.find((op) => op.sysCode === sysCode && op.code === opCode);
}
function connectorSystemOptions(step: AutomationStep) {
  const matchingSys = new Set(opsForStepKind(step.kind).map((op) => op.sysCode));
  const sorted = [...connectorSystems.value].sort((a, b) => (matchingSys.has(a.id) ? 0 : 1) - (matchingSys.has(b.id) ? 0 : 1));
  const options = sorted.map((s) => ({
    value: s.id,
    label: `${s.name}（${s.id}）${matchingSys.has(s.id) ? '' : ' · 暂无匹配操作'}`,
  }));
  const currentSys = connectorTargetParts(step).sysCode;
  if (currentSys && !options.some((o) => o.value === currentSys)) {
    options.unshift({ value: currentSys, label: `${currentSys}（已保存）` });
  }
  return options;
}
function connectorOpOptions(step: AutomationStep) {
  const { sysCode, opCode } = connectorTargetParts(step);
  const ops = sysCode ? opsForStepKind(step.kind, sysCode) : [];
  const options = ops.map((op) => ({
    value: op.code,
    label: `${op.name}（${op.code} · ${op.purpose}）`,
  }));
  if (opCode && !options.some((o) => o.value === opCode)) {
    options.unshift({ value: opCode, label: `${opCode}（已保存）` });
  }
  return options;
}
function initConnectorParamsFromOp(step: AutomationStep, op: ExtOperation | undefined) {
  const nextParams: Record<string, AutomationBinding> = {};
  const schema = op?.inputSchema as FunctionSchema | undefined;
  const props = schema?.properties ?? {};
  for (const [key, field] of Object.entries(props)) {
    if (form.definition.inputs.some((input) => input.api === key)) {
      nextParams[key] = { source: 'input', path: key };
    } else if (contextPaths.value.some((ctx) => ctx.value === key)) {
      nextParams[key] = { source: 'context', path: key };
    } else if (field?.enum?.length) {
      nextParams[key] = { source: 'literal', value: field.enum[0] };
    } else {
      nextParams[key] = literal(initialValue(field?.type ?? 'string'));
    }
  }
  step.params = nextParams;
}
function chooseConnectorSystem(step: AutomationStep, rawSys: unknown) {
  const sysCode = typeof rawSys === 'string' ? rawSys : '';
  draftSysByStep[step.id] = sysCode;
  const ops = sysCode ? opsForStepKind(step.kind, sysCode) : [];
  if (ops[0]) {
    step.target = `${sysCode}.${ops[0].code}`;
    initConnectorParamsFromOp(step, ops[0]);
  } else {
    step.target = '';
    step.params = {};
  }
}
function chooseConnectorOp(step: AutomationStep, rawOp: unknown) {
  const opCode = typeof rawOp === 'string' ? rawOp : '';
  const sysCode = connectorTargetParts(step).sysCode;
  if (!sysCode || !opCode) {
    step.target = '';
    step.params = {};
    return;
  }
  step.target = `${sysCode}.${opCode}`;
  const op = connectorOps.value.find((item) => item.sysCode === sysCode && item.code === opCode);
  initConnectorParamsFromOp(step, op);
}
function connectorParameters(step: AutomationStep): (TypedParam & { custom?: boolean })[] {
  const op = selectedConnectorOp(step);
  const schema = op?.inputSchema as FunctionSchema | undefined;
  const required = new Set(schema?.required ?? []);
  const declared = Object.entries(schema?.properties ?? {}).map(([key, field]) => ({
    key,
    name: field?.description ? `${key}（${field.description}）` : key,
    type: field?.type ?? 'string',
    required: required.has(key),
    enum: field?.enum ?? field?.items?.enum,
    literalType: field?.type,
    multiple: field?.type === 'array',
    custom: false,
  }));
  const extras = Object.keys(step.params)
    .filter((key) => !declared.some((row) => row.key === key))
    .map((key) => ({ key, name: key, type: '自定义入参', required: false, custom: true }));
  return [...declared, ...extras];
}
function addCustomConnectorParam(step: AutomationStep) {
  const key = draftConnectorParamKey.value.trim();
  if (!key) return;
  if (!step.params[key]) {
    step.params[key] = form.definition.inputs.some((input) => input.api === key)
      ? { source: 'input', path: key }
      : contextPaths.value.some((ctx) => ctx.value === key)
        ? { source: 'context', path: key }
        : literal('');
  }
  draftConnectorParamKey.value = '';
}
function commitDraftConnectorParam() {
  const current = inspectedSteps.value[0]?.step;
  if (current && ['fetch', 'emit'].includes(current.kind) && draftConnectorParamKey.value.trim()) {
    addCustomConnectorParam(current);
  }
}
function removeConnectorParam(step: AutomationStep, key: string) {
  delete step.params[key];
}
function setEscalation(step: AutomationStep, value: unknown) {
  if (step.approval) step.approval.escalateTo = typeof value === 'string' ? value : null;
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
const stepOutputFields: Partial<Record<AutomationStep['kind'], string[]>> = {
  branch: ['matched'],
  approval: ['decision', 'approved', 'decidedBy', 'decidedAt'],
  action: ['status', 'runId', 'receiptId', 'params'],
  fetch: ['data', 'ok', 'degraded', 'fromCache', 'protocol', 'fetchedAt', 'latencyMs'],
  emit: ['ok', 'published', 'idempotencyKey', 'data', 'protocol', 'latencyMs'],
};
function stepPaths(index: number, compensation = false) {
  const required = requiredPreviousSteps(form.definition).get(form.definition.steps[index].id) ?? new Set<string>();
  return form.definition.steps.slice(0, index + (compensation ? 1 : 0)).filter(step => required.has(step.id)).flatMap(step => {
    const roots = [{ value: step.id, label: `${step.name} · 全部结果` }];
    if (step.kind === 'function') {
      const fn = meta.value.functions.find(item => item.id === step.target && item.version === step.version);
      return [...roots, { value: `${step.id}.output`, label: `${step.name} · 函数输出` }, ...schemaPaths(fn?.outputSchema, `${step.id}.output`).map(item => ({ ...item, label: `${step.name} · ${item.value}` }))];
    }
    if (step.kind === 'fetch' || step.kind === 'emit') {
      const fields = stepOutputFields[step.kind] ?? ['data', 'ok'];
      const op = selectedConnectorOp(step);
      const seen = new Set<string>(fields.map(k => `${step.id}.${k}`));
      const extra: { value: string; label: string }[] = [];
      for (const item of schemaPaths(op?.outputSchema as FunctionSchema | undefined, `${step.id}.data`)) {
        if (!seen.has(item.value)) {
          seen.add(item.value);
          extra.push({ value: item.value, label: `${step.name} · ${item.value}` });
        }
      }
      if (op?.responseExtract && typeof op.responseExtract === 'object' && !Array.isArray(op.responseExtract)) {
        for (const key of Object.keys(op.responseExtract as Record<string, unknown>)) {
          const p = `${step.id}.data.${key}`;
          if (/^[A-Za-z0-9_]+$/.test(key) && !seen.has(p)) {
            seen.add(p);
            extra.push({ value: p, label: `${step.name} · ${p}` });
          }
        }
      }
      return [
        ...roots,
        ...fields.map(key => ({ value: `${step.id}.${key}`, label: `${step.name} · ${key}` })),
        ...extra,
      ];
    }
    const fields = stepOutputFields[step.kind] ?? ['outputs', 'children', 'total', 'completed'];
    return [...roots, ...fields.map(key => ({ value: `${step.id}.${key}`, label: `${step.name} · ${key}` }))];
  });
}
function targetValue(call: Pick<AutomationActionCall, 'target' | 'version'> | AutomationStep) { return JSON.stringify([call.target ?? '', call.version ?? '']); }
function targetOptions(kind: string, call: Pick<AutomationActionCall, 'target' | 'version'> | AutomationStep) {
  const available = kind === 'function' ? meta.value.functions.filter(item => !!item.version) : meta.value.actions;
  const options = available.map(item => ({
    value: JSON.stringify([item.id, item.version]),
    label: `${('title' in item && item.title) || item.name}${'runtimeMode' in item && item.runtimeMode === 'llm' ? ' · AI 语义函数' : 'runtimeMode' in item && item.runtimeMode === 'remote_job' ? ' · 异步任务' : ''}${'resourceLabels' in item && item.resourceLabels?.length ? ' · ' + item.resourceLabels.join(' / ') : ''}`,
  }));
  return call.target && !options.some(item => item.value === targetValue(call)) ? [{ value: targetValue(call), label: `${call.target}（已保存绑定）` }, ...options] : options;
}
function actionTarget(call: Pick<AutomationActionCall, 'target' | 'version'> | AutomationStep) {
  return meta.value.actions.find(item => item.id === call.target && item.version === call.version);
}
function objectRef(code: string | undefined) {
  if (!code) return undefined;
  return { type: meta.value.objects.find(item => [item.id, item.api, item.name].includes(code))?.id };
}
interface TypedParam extends AutomationParam {
  key: string;
  literalType?: string;
  multiple?: boolean;
  objectRef?: { type?: string };
}
function parameters(kind: string, call: Pick<AutomationActionCall, 'target' | 'version' | 'params'> | AutomationStep): TypedParam[] {
  const target = kind === 'function' ? meta.value.functions.find(item => item.id === call.target && item.version === call.version) : actionTarget(call);
  const declared = target ? ('inputs' in target ? target.inputs : target.params) : [];
  const rows = declared.map(param => {
    const key = kind === 'function' ? param.name : param.api || param.name;
    const schema = target && 'inputs' in target ? target.inputSchema?.properties?.[key] : undefined;
    const reference = /^对象引用(?:列表)?\s*·\s*(.+)$/.exec(param.type);
    return {
      ...param, key, enum: param.enum ?? schema?.enum ?? schema?.items?.enum,
      literalType: schema?.type ?? ({ 数值: 'number', 数字: 'number', 整数: 'integer', 是非: 'boolean', 布尔: 'boolean' } as Record<string, string>)[param.type]
        ?? valueTypes.find(item => item.value === param.type)?.value,
      objectRef: objectRef(param.objectType || reference?.[1]),
      multiple: schema?.type === 'array' || param.type.includes('列表'),
    };
  });
  return [...rows, ...Object.keys(call.params).filter(key => !rows.some(row => row.key === key)).map(key => ({ key, name: key, type: '原绑定' }))];
}
function initialParameter(param: TypedParam): AutomationBinding {
  if (param.objectRef || param.enum?.length) return { source: 'literal', value: param.multiple ? [] : undefined };
  return literal(initialValue(param.literalType ?? param.type));
}
function chooseTarget(kind: string, call: AutomationStep | AutomationActionCall, value: string) {
  const available = kind === 'function' ? meta.value.functions : meta.value.actions;
  const item = available.find(row => JSON.stringify([row.id, row.version]) === value);
  if (!item?.version) return;
  const previous = actionTarget(call)?.defaultObjectId;
  call.target = item.id; call.version = item.version; call.params = {};
  for (const param of parameters(kind, call)) call.params[param.key] = form.definition.inputs.some(input => input.api === param.key) ? { source: 'input', path: param.key } : initialParameter(param);
  if (kind === 'action') {
    const defaultId = actionTarget(call)?.defaultObjectId;
    if (defaultId) call.objectId = literal(defaultId);
    else if (!call.objectId || (call.objectId.source === 'literal' && (!call.objectId.value || call.objectId.value === previous))) {
      call.objectId = form.definition.inputs.some(input => input.api === 'objectId') ? { source: 'input', path: 'objectId' } : { source: 'literal' };
    }
  }
}
function chooseCompensationTarget(step: AutomationStep, value: string) {
  if (step.compensation) chooseTarget('action', step.compensation, value);
}
function toggleParam(call: AutomationStep | AutomationActionCall, param: TypedParam, checked: boolean) {
  if (checked) call.params[param.key] = initialParameter(param); else delete call.params[param.key];
}
function toggleCompensationParam(step: AutomationStep, param: TypedParam, checked: boolean) {
  if (step.compensation) toggleParam(step.compensation, param, checked);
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
const runs = ref<AutomationRunSummary[]>([]), runPage = ref(1), runTotal = ref(0), run = ref<RunDetail | null>(null), runsLoading = ref(false), runLoading = ref(false);
const runLocked = computed(() => blocked.value || runLoading.value);
const approvalLocked = computed(() => busy.value || loading.value || runLoading.value || boundContext.value !== context()
  || app.viewMode === 'history' || preview.active || !!app.workspaceError);
const runView = ref<'details' | 'lineage'>('details');
const runNode = ref<{ id: string; phase: AutomationStepRun['phase'] }>();
const runSteps = computed(() => {
  const steps = run.value?.steps ?? [], node = runNode.value;
  return node ? steps.filter(step => step.id === node.id && step.phase === node.phase) : steps;
});
const runTrigger = computed(() => {
  const origin = run.value?.origin;
  if (origin?.eventId) return `事件 · ${origin.eventId}`;
  if (origin?.ruleId) return `规则 · ${origin.ruleId}`;
  if (origin?.parentRunId) return '父流程触发';
  return origin?.kind === 'goal' ? '目标触发' : '手动触发';
});
function inspectRunStep(id: string, phase: AutomationStepRun['phase'] = 'forward') {
  runNode.value = { id, phase };
}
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
  if (switching) { runView.value = 'details'; runNode.value = undefined; run.value = null; }
  const key = context(), owner = selected.value?.id, request = ++detailSeq; stopPoll(); if (!quiet) { runLoading.value = true; error.value = ''; }
  try {
    const result = await getAutomationRun(id);
    if (!visible(key) || request !== detailSeq || owner !== selected.value?.id || result.id !== id) return;
    run.value = result; detailApplied++; syncRunSummary(result);
    if (['running', 'compensating', 'waiting_children', 'waiting_action', 'waiting_confirmation', 'waiting_approval', 'waiting_function', 'cancel_requested'].includes(result.state)) {
      poll = setTimeout(() => { if (visible(key) && !busy.value && run.value?.id === id) void loadRun(id, true); }, 2500);
    }
  } catch (cause) {
    if (visible(key) && request === detailSeq) {
      if (isApiError(cause) && [401, 403, 404].includes(cause.status)) {
        run.value = null;
        runNode.value = undefined;
      }
      error.value = (cause as Error).message;
    }
  }
  finally { if (request === detailSeq) runLoading.value = false; }
}
const startOpen = ref(false), runInputs = ref<Record<string, unknown>>({});
const hasInput = (api: string) => Object.prototype.hasOwnProperty.call(runInputs.value, api);
// A workflow input is an object selector only when all direct action-target uses
// agree on the same visible, version-pinned object type.
const launchObjectTypes = computed(() => {
  const result = new Map<string, string>();
  const plan = selected.value?.definition;
  const access = app.workspace?.functionPermissions;
  if (!plan || !qaReal() || (access && !['view','manage'].includes(access['object-search']))) return result;
  const candidates = new Map<string, Set<string | undefined>>();
  for (const step of plan.steps) {
    for (const call of [step.kind === 'action' ? step : undefined, step.compensation]) {
      const binding = call?.objectId;
      if (!call || binding?.source !== 'input' || !binding.path) continue;
      const types = candidates.get(binding.path) ?? new Set<string | undefined>();
      const target = actionTarget(call);
      const kind = !target?.defaultObjectId && target?.object;
      const matches = kind ? meta.value.objects.filter(obj => obj.id === kind) : [];
      types.add(matches.length === 1 ? matches[0].id : undefined);
      candidates.set(binding.path, types);
    }
  }
  for (const input of plan.inputs) {
    const types = candidates.get(input.api);
    if (!types || types.size !== 1 || !['string','integer','number'].includes(input.type)) continue;
    const [type] = types;
    if (type) result.set(input.api, type);
  }
  return result;
});
function selectLaunchObject(api: string, type: string, value?: string | string[]) {
  let id: string | number | undefined = typeof value === 'string' ? value : undefined;
  if (id !== undefined && type !== 'string') {
    const number = Number(id);
    if (!Number.isSafeInteger(number) || String(number) !== id) {
      runInputs.value[api] = undefined;
      message.error('该对象编号不能按此流程声明的数字类型传入');
      return;
    }
    id = number;
  }
  runInputs.value[api] = id;
}
const missingLaunchObject = computed(() => [...launchObjectTypes.value.keys()].some(
  key => hasInput(key) && (runInputs.value[key] == null || runInputs.value[key] === '')));
let startKey = '', startIntent = '';
function launch() {
  if (blocked.value || dirty.value || !selected.value?.enabled) return;
  if (executionPaused.value) { error.value = pauseMessage; return; }
  runInputs.value = Object.fromEntries(selected.value.definition.inputs.filter(input => input.required)
    .map(input => [input.api, launchObjectTypes.value.has(input.api) ? undefined : initialValue(input.type)]));
  startOpen.value = true;
}
function toggleInput(api: string, type: string, checked: boolean) {
  if (checked) runInputs.value[api] = launchObjectTypes.value.has(api) ? undefined : initialValue(type); else delete runInputs.value[api];
}
async function start() {
  if (blocked.value || !selected.value || missingLaunchObject.value) return;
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
const canResume = computed(() => {
  if (!run.value) return false;
  if (['blocked_access', 'running', 'compensating', 'waiting_children', 'waiting_action', 'waiting_function'].includes(run.value.state) || run.value.errorCode === 'AUTOMATION_CHILD_FAILED') return true;
  const action = run.value.steps.find(activeStep)?.action;
  return ['blocked_unknown', 'blocked_effects'].includes(run.value.state) && !!action && ['成功', '失败', '已撤回', '已对账'].includes(action.status) && !['pending', 'failed'].includes(action.localEffectsState ?? '');
});
const canCompensate = computed(() => run.value?.phase === 'forward' && (
  run.value.state === 'failed' || (run.value.state === 'expired' && run.value.expiredCompensation?.available === true)
));
const canRetry = computed(() => {
  const current = run.value;
  if (!current) return false;
  if (current.state === 'compensation_incomplete') return current.steps.some(step =>
    step.phase === 'compensation' && step.kind === 'action' && step.state === 'compensation_incomplete' && step.attempts < 3);
  return current.state === 'failed' && current.errorCode !== 'AUTOMATION_CHILD_FAILED'
    && !current.errorCode?.startsWith('AUTOMATION_APPROVAL_') && current.steps.find(activeStep)?.kind !== 'approval';
});
async function mutateRun(invoke: (id: string) => Promise<AutomationRun>, locked = runLocked.value) {
  if (locked || !run.value) return;
  const request = ++seq, id = run.value.id, key = context(); busy.value = true; error.value = ''; stopPoll();
  detailSeq++;
  try {
    await invoke(id);
    if (!active(request, key) || id !== run.value?.id) return;
    await Promise.all([loadRun(id), loadRuns()]);
  } catch (cause) {
    if (active(request, key) && id === run.value?.id) {
      await loadRun(id, true);
      if (active(request, key)) error.value = (cause as Error).message;
    }
  }
  finally { if (request === seq) busy.value = false; }
}
function runOperation(operation: 'resume' | 'retry-step' | 'compensate' | 'cancel', step?: AutomationStepRun, action?: 'confirm-action' | 'query-action' | 'restore-effects') {
  if (step && !activeStep(step)) return;
  if (executionPaused.value && operation !== 'cancel' && action !== 'query-action' && action !== 'restore-effects') { error.value = pauseMessage; return; }
  return mutateRun(id => action && step
    ? automationActionControl(id, action, step.id, step.phase)
    : controlAutomationRun(id, operation));
}
function runDecision(step: AutomationStepRun, decision: AutomationApprovalDecision, comment: string) {
  if (!activeStep(step) || !step.approval?.canDecide || executionPaused.value) return;
  return mutateRun(id => decideAutomationApproval(id, step.id, decision, comment || undefined), approvalLocked.value);
}
watch([kw, page], () => { if (open.value) void loadList(); });
watch(kw, () => { page.value = 1; });
watch(runPage, () => { if (open.value) void loadRuns(); });
watch(open, async value => {
  if (!value) { selectedJobId.value = ''; seq++; listSeq++; runSeq++; metaSeq++; connSeq++; detailSeq++; stopPoll(); startOpen.value = false; busy.value = false; loading.value = false; runLoading.value = false; listLoading.value = false; runsLoading.value = false; draftConnectorParamKey.value = ''; return; }
  const request = seq, key = context();
  boundContext.value = context(); error.value = ''; meta.value = emptyMeta();
  const runId = props.runId || run.value?.id; run.value = null; if (props.runId) tab.value = 'runs';
  await Promise.all([loadMeta(), loadConnectorCatalog(), ...(props.runId ? [loadRun(props.runId)] : [loadList(), loadRuns(), ...(runId ? [loadRun(runId)] : [])])]);
  if (active(request, key) && props.runId) return;
  if (active(request, key) && props.collectionTarget) { await create(); return; }
  if (active(request, key) && props.automationId) {
    if (selected.value?.id !== props.automationId) await select(props.automationId, true);
    return;
  }
  if (active(request, key) && definitions.value.length && !selected.value && !creating.value) await select(definitions.value[0].id, true);
}, { immediate: true });
watch(() => props.automationId, id => {
  if (open.value && !props.runId && id && id !== selected.value?.id) void select(id);
});
watch(() => props.runId, id => {
  if (open.value && id && id !== run.value?.id) void loadRun(id);
});
watch(selectedStepId, () => { draftConnectorParamKey.value = ''; });
watch(context, () => {
  selectedJobId.value = ''; seq++; listSeq++; runSeq++; metaSeq++; connSeq++; detailSeq++; stopPoll();
  selected.value = null; creating.value = false; original.value = ''; run.value = null; runs.value = []; runTotal.value = 0; runPage.value = 1;
  startOpen.value = false; runInputs.value = {}; definitions.value = []; meta.value = emptyMeta(); metaError.value = '';
  connectorSystems.value = []; connectorOps.value = []; draftConnectorParamKey.value = '';
  for (const k of Object.keys(draftSysByStep)) delete draftSysByStep[k];
  busy.value = false; loading.value = false; runLoading.value = false; listLoading.value = false; runsLoading.value = false;
  error.value = '当前本体或版本已切换；请关闭后重新打开流程编排。';
});
</script>

<template>
  <a-drawer v-if="props.runId" :open="open" title="流程运行详情" :width="'min(920px, 100vw)'" @close="close">
    <div class="flow-sub-wrap flow-drawer-wrap">
      <a-alert v-if="error || metaError" type="error" :message="error || metaError" show-icon class="flow-alert" />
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
            </a-space>
          </div>
          <div v-if="runView === 'lineage'" class="flow-runtime-lineage"><Lineage :key="run.id" :runtime-root="{ kind: 'automation', runId: run.id }" /></div>
          <template v-else>
            <a-alert v-if="run.valuesUnavailable" type="warning" :message="run.valuesUnavailable" show-icon />
            <a-alert v-if="runNotice" :type="runNotice.type" :message="runNotice.message" show-icon />
            <dl class="flow-record">
              <dt>运行编号</dt><dd class="num">{{ run.id }}</dd>
              <dt>正向有效期</dt><dd>{{ run.expiresAt || '不限' }}</dd>
              <dt>输入</dt><dd>{{ show(run.inputs) }}</dd>
            </dl>
            <AutomationCanvas v-if="run.definition" :key="run.id" :plan="run.definition" :run-steps="run.steps"
              :selected-id="runNode?.id ?? run.cursor ?? undefined" :selected-phase="runNode?.phase ?? run.phase"
              :ai-step-ids="aiStepIds(run.definition)" :trigger-label="runTrigger" @select="inspectRunStep" />
            <a-button v-if="runNode" size="small" class="flow-clear-inspection" @click="runNode = undefined">查看全部步骤</a-button>
            <a-empty v-if="runNode && !runSteps.length" description="此步骤尚无回执" />
            <AutomationRunStep v-for="step in runSteps" :key="`${step.phase}:${step.id}`"
              :step="step" :active="activeStep(step)" :locked="runLocked" :approval-locked="approvalLocked" :execution-paused="executionPaused" :approvers="meta.approvers"
              @decide="(decision, comment) => runDecision(step, decision, comment)"
              @action="runOperation('resume', step, $event)" @resume="runOperation('resume')" @job="selectedJobId = $event" @child="loadRun($event)" />
          </template>
        </template>
        <a-empty v-else-if="!runLoading" description="未找到运行记录" />
      </div>
    </div>
  </a-drawer>

  <!-- 自动化编排工作台：居中宽弹窗 -->
  <FormModal v-else :open="open" size="workspace" title="自动化编排"
    :dirty="dirty" :saving="busy" :can-save="!blocked && dirty && !issues.length && !metaError"
    :readonly="readonly || tab === 'runs'" save-text="保存流程"
    @cancel="close" @save="save">
    <template #actions>
      <a-button :disabled="busy || loading" @click="loadList(); loadMeta(); loadConnectorCatalog()">刷新目录</a-button>
      <a-button :disabled="blocked" @click="create">新建流程</a-button>
      <a-button v-if="dirty && !readonly && tab === 'definition'" :disabled="busy" @click="cancelEdit">还原修改</a-button>
      <a-button v-if="selected && !creating" :disabled="blocked || dirty || !selected.enabled || executionPaused" @click="launch">运行当前流程</a-button>
      <span v-if="!readonly && dirty && tab === 'definition' && issues.length" class="flow-save-issue" role="status">
        {{ issues[0] }}
        <a-popover v-if="issues.length > 1" trigger="click" placement="top">
          <template #content><ul class="flow-issues"><li v-for="issue in issues" :key="issue">{{ issue }}</li></ul></template>
          <a-button type="link" size="small">查看全部 {{ issues.length }} 项</a-button>
        </a-popover>
      </span>
    </template>

    <div class="flow-sub-wrap">
      <a-alert v-if="error || metaError" type="error" :message="error || metaError" show-icon class="flow-alert" />
      <div class="flow-layout">
        <aside class="flow-list">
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
          <template v-if="creating || selected">
            <div class="flow-heading">
              <strong>{{ creating ? '新建流程' : selected?.name }}</strong>
              <StatusDot v-if="selected" :tone="selected.enabled ? 'normal' : 'draft'" :text="selected.enabled ? '已启用' : '已停用'" />
            </div>
            <a-tabs v-model:active-key="tab" class="flow-tabs">
              <a-tab-pane key="definition" tab="流程画布" />
              <a-tab-pane key="runs" tab="运行记录" :disabled="!selected" />
            </a-tabs>

            <div v-if="tab === 'definition'" class="flow-editor">
              <a-spin v-if="loading" />
              <fieldset class="flow-fields">
                <div class="flow-form-grid">
                  <label>流程名称<a-input v-model:value="form.name" :disabled="blocked" :maxlength="120" /></label>
                  <label>失败处理<a-select v-model:value="form.definition.failure" :disabled="blocked" :options="[{ value: 'stop', label: '停止并保留现场' }, { value: 'compensate', label: '执行已配置补偿' }]" /></label>
                  <label>运行有效期（秒，0 为不限）<a-input-number v-model:value="form.definition.validitySeconds" :min="0" :max="604800" :precision="0" :disabled="blocked" /></label>
                  <label class="flow-switch-field">保存后启用<a-switch v-model:checked="form.enabled" :disabled="blocked" /></label>
                </div>

                <section class="flow-composer">
                  <div class="flow-graph">
                    <a-button class="flow-add-step" :disabled="blocked || form.definition.steps.length >= 32" @click="addStep">+ 添加步骤</a-button>
                    <AutomationCanvas :key="form.code" :plan="form.definition" :selected-id="selectedStepId"
                      :ai-step-ids="aiStepIds(form.definition)" :editable="!blocked" :trigger-label="definitionTrigger"
                      @select="selectedStepId = $event" @connect="connectStep" />
                  </div>
                  <article v-for="{ step, index } in inspectedSteps" :key="step.id" class="flow-step">
                    <header class="flow-step-head">
                      <span class="flow-index">{{ index + 1 }}</span>
                      <a-input v-model:value="step.name" :disabled="blocked" :maxlength="120" aria-label="步骤名称" />
                      <a-select :value="step.kind" :options="stepKinds" :disabled="blocked" aria-label="步骤类型" @change="changeKind(step, $event)" />
                      <a-button :disabled="blocked" size="small" @click="form.definition.steps.splice(index, 1)">移除</a-button>
                    </header>

                    <template v-if="['action', 'function'].includes(step.kind)">
                      <label class="flow-field-label">{{ step.kind === 'action' ? '动作' : '函数' }}
                        <a-select :value="step.target ? targetValue(step) : undefined" :options="targetOptions(step.kind, step)" :disabled="blocked" show-search option-filter-prop="label" placeholder="从当前本体能力目录选择" @change="chooseTarget(step.kind, step, $event)" />
                      </label>
                      <div v-if="step.kind === 'action' && step.objectId && !actionTarget(step)?.defaultObjectId" class="flow-map">
                        <label>目标对象编号</label>
                        <AutomationBindingEditor v-model="step.objectId" :inputs="inputPaths" :steps="stepPaths(index)" :context="contextPaths"
                          :object-ref="objectRef(actionTarget(step)?.object)" :allow-subpath="true" :disabled="blocked" />
                      </div>
                      <div v-for="param in parameters(step.kind, step)" :key="param.key" class="flow-map">
                        <label>
                          <a-checkbox :checked="!!step.params[param.key]" :disabled="blocked || !!param.required" @change="toggleParam(step, param, $event.target.checked)">{{ param.name }}</a-checkbox>
                          <small>{{ formatType(param.type) }}{{ param.required ? ' · 必填' : '' }}</small>
                        </label>
                        <AutomationBindingEditor v-if="step.params[param.key]" v-model="step.params[param.key]" :inputs="inputPaths" :steps="stepPaths(index)" :context="contextPaths"
                          :literal-type="param.literalType" :literal-choices="param.enum" :object-ref="param.objectRef"
                          :multiple="param.multiple" :allow-subpath="true" :disabled="blocked" />
                      </div>
                    </template>

                    <template v-else-if="['fetch', 'emit'].includes(step.kind)">
                      <label class="flow-field-label">外部系统
                        <a-select
                          :value="connectorTargetParts(step).sysCode || undefined"
                          :options="connectorSystemOptions(step)"
                          :loading="connectorLoading"
                          :disabled="blocked"
                          show-search
                          option-filter-prop="label"
                          placeholder="选择外部系统"
                          @change="chooseConnectorSystem(step, $event)"
                        />
                      </label>
                      <label class="flow-field-label">{{ step.kind === 'fetch' ? '信息获取操作（fetch / probe）' : '消息发送操作（emit）' }}
                        <a-select
                          :value="connectorTargetParts(step).opCode || undefined"
                          :options="connectorOpOptions(step)"
                          :loading="connectorLoading"
                          :disabled="blocked || !connectorTargetParts(step).sysCode"
                          show-search
                          option-filter-prop="label"
                          :placeholder="step.kind === 'fetch' ? '选择只读获取操作' : '选择消息投递操作'"
                          @change="chooseConnectorOp(step, $event)"
                        />
                      </label>
                      <div v-if="selectedConnectorOp(step)" class="flow-conn-meta">
                        <a-tag color="blue">{{ selectedConnectorOp(step)!.protocol }}</a-tag>
                        <span class="num t-12 c-3">{{ step.target }}</span>
                        <span v-if="selectedConnectorOp(step)!.description" class="t-12 c-3">{{ selectedConnectorOp(step)!.description }}</span>
                      </div>
                      <div v-for="param in connectorParameters(step)" :key="param.key" class="flow-map">
                        <div class="flow-conn-param-head">
                          <label>
                            <a-checkbox :checked="!!step.params[param.key]" :disabled="blocked || !!param.required" @change="toggleParam(step, param, $event.target.checked)">{{ param.name }}</a-checkbox>
                            <small>{{ formatType(param.type) }}{{ param.required ? ' · 必填' : '' }}</small>
                          </label>
                          <a-button v-if="param.custom" type="link" danger size="small" :disabled="blocked" @click="removeConnectorParam(step, param.key)">移除</a-button>
                        </div>
                        <AutomationBindingEditor
                          v-if="step.params[param.key]"
                          v-model="step.params[param.key]"
                          :inputs="inputPaths"
                          :steps="stepPaths(index)"
                          :context="contextPaths"
                          :literal-type="param.literalType"
                          :literal-choices="param.enum"
                          :multiple="param.multiple"
                          :allow-subpath="true"
                          :disabled="blocked"
                        />
                      </div>
                      <div class="flow-conn-custom">
                        <a-input
                          v-model:value="draftConnectorParamKey"
                          size="small"
                          class="num"
                          :disabled="blocked"
                          placeholder="新增入参键名，如 orderId"
                          @press-enter="addCustomConnectorParam(step)"
                        />
                        <a-button size="small" :disabled="blocked || !draftConnectorParamKey.trim()" @click="addCustomConnectorParam(step)">添加入参</a-button>
                      </div>
                    </template>

                    <template v-else-if="step.approval">
                      <label class="flow-field-label">审批人
                        <a-select v-model:value="step.approval.assigneeId" :options="approverOptions" :disabled="blocked"
                          show-search option-filter-prop="label" placeholder="选择本体成员" aria-label="审批人" />
                      </label>
                      <label class="flow-field-label">审批时限（秒）
                        <a-input-number v-model:value="step.approval.timeoutSeconds" :min="1" :max="604800" :precision="0"
                          :disabled="blocked" aria-label="审批时限（秒）" />
                      </label>
                      <label class="flow-field-label">超时转派
                        <a-select :value="step.approval.escalateTo || undefined" :options="approverOptions.filter(item => item.value !== step.approval?.assigneeId)"
                          :disabled="blocked" show-search allow-clear option-filter-prop="label" placeholder="未配置则按失败策略处理"
                          aria-label="超时转派" @change="setEscalation(step, $event)" />
                      </label>
                    </template>

                    <template v-else-if="step.condition">
                      <div class="flow-map"><label>条件左值</label><AutomationBindingEditor v-model="step.condition.left" :inputs="inputPaths" :steps="stepPaths(index)" :context="contextPaths" :allow-subpath="true" :disabled="blocked" /></div>
                      <div class="flow-map"><label>比较方式</label><a-select v-model:value="step.condition.op" :options="[{ value: 'eq', label: '等于' }, { value: 'ne', label: '不等于' }, { value: 'gt', label: '大于' }, { value: 'gte', label: '大于等于' }, { value: 'lt', label: '小于' }, { value: 'lte', label: '小于等于' }, { value: 'in', label: '属于列表' }, { value: 'notIn', label: '不属于列表' }, { value: 'isNull', label: '为空' }, { value: 'notNull', label: '不为空' }]" :disabled="blocked" /></div>
                      <div v-if="!['isNull', 'notNull'].includes(step.condition.op) && step.condition.right" class="flow-map"><label>条件右值</label><AutomationBindingEditor v-model="step.condition.right" :inputs="inputPaths" :steps="stepPaths(index)" :context="contextPaths" :allow-subpath="true" :disabled="blocked" /></div>
                    </template>

                    <AutomationGroupEditor v-if="['parallel', 'foreach', 'repeat'].includes(step.kind)" v-model="form.definition.steps[index]" :owner="form.code" :inputs="inputPaths" :steps="stepPaths(index)" :context="contextPaths" :disabled="blocked" />

                    <template v-if="['action', 'function'].includes(step.kind)">
                      <div class="flow-compensation-head"><a-checkbox :checked="!!step.compensation" :disabled="blocked" @change="compensation(step, $event.target.checked)">配置显式补偿动作</a-checkbox></div>
                      <div v-if="step.compensation" class="flow-compensation">
                        <label class="flow-field-label">补偿动作<a-select :value="step.compensation.target ? targetValue(step.compensation) : undefined" :options="targetOptions('action', step.compensation)" :disabled="blocked" :status="!step.compensation.target ? 'error' : undefined" show-search option-filter-prop="label" placeholder="选择补偿动作" @change="chooseCompensationTarget(step, $event)" /></label>
                        <div v-if="!actionTarget(step.compensation)?.defaultObjectId" class="flow-map">
                          <label>补偿对象编号</label><AutomationBindingEditor v-model="step.compensation.objectId" :inputs="inputPaths"
                            :steps="stepPaths(index, true)" :context="contextPaths" :object-ref="objectRef(actionTarget(step.compensation)?.object)"
                            :allow-subpath="true" :disabled="blocked" />
                        </div>
                        <div v-for="param in parameters('action', step.compensation)" :key="param.key" class="flow-map">
                          <label><a-checkbox :checked="!!step.compensation.params[param.key]" :disabled="blocked || !!param.required" @change="toggleCompensationParam(step, param, $event.target.checked)">{{ param.name }}</a-checkbox><small>{{ formatType(param.type) }}</small></label>
                          <AutomationBindingEditor v-if="step.compensation.params[param.key]" v-model="step.compensation.params[param.key]" :inputs="inputPaths" :steps="stepPaths(index, true)" :context="contextPaths"
                            :literal-type="param.literalType" :literal-choices="param.enum" :object-ref="param.objectRef"
                            :multiple="param.multiple" :allow-subpath="true" :disabled="blocked" />
                        </div>
                      </div>
                    </template>
                  </article>
                </section>
                <section class="flow-section">
                  <header>
                    <strong>流程输入</strong>
                    <a-button size="small" :disabled="blocked || form.definition.inputs.length >= 40" @click="addInput">添加输入</a-button>
                  </header>
                  <div v-for="(input, index) in form.definition.inputs" :key="index" class="flow-input-row">
                    <a-input v-model:value="input.name" placeholder="输入参数名称" aria-label="输入名称" :disabled="blocked" :maxlength="80" />
                    <a-select v-model:value="input.type" :options="valueTypes" :disabled="blocked" aria-label="输入类型" />
                    <a-checkbox v-model:checked="input.required" :disabled="blocked">必填</a-checkbox>
                    <a-button size="small" :disabled="blocked" @click="form.definition.inputs.splice(index, 1)">移除</a-button>
                  </div>
                </section>
              </fieldset>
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
                      <a-popconfirm v-if="['pending', 'running', 'waiting_children', 'compensating', 'waiting_function', 'waiting_action', 'waiting_confirmation', 'waiting_approval', 'blocked_unknown', 'blocked_access', 'blocked_effects'].includes(run.state)" title="停止本次流程并请求取消正在运行的函数任务？" @confirm="runOperation('cancel')">
                        <a-button danger :disabled="runLocked">取消流程</a-button>
                      </a-popconfirm>
                      <a-popconfirm v-if="canRetry" title="使用同一次运行的已保存输入重试已明确失败的步骤？" @confirm="runOperation('retry-step')">
                        <a-button :disabled="runLocked || executionPaused">{{ run.phase === 'compensation' ? '重试失败补偿' : '重试失败步骤' }}</a-button>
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

                    <AutomationCanvas v-if="run.definition" :key="run.id" :plan="run.definition" :run-steps="run.steps"
                      :selected-id="runNode?.id ?? run.cursor ?? undefined" :selected-phase="runNode?.phase ?? run.phase"
                      :ai-step-ids="aiStepIds(run.definition)" :trigger-label="runTrigger" @select="inspectRunStep" />
                    <a-button v-if="runNode" size="small" class="flow-clear-inspection" @click="runNode = undefined">查看全部步骤</a-button>
                    <a-empty v-if="runNode && !runSteps.length" description="此步骤尚无回执" />
                    <AutomationRunStep v-for="step in runSteps" :key="`${step.phase}:${step.id}`"
                      :step="step" :active="activeStep(step)" :locked="runLocked" :approval-locked="approvalLocked" :execution-paused="executionPaused" :approvers="meta.approvers"
                      @decide="(decision, comment) => runDecision(step, decision, comment)"
                      @action="runOperation('resume', step, $event)" @resume="runOperation('resume')" @job="selectedJobId = $event" @child="loadRun($event)" />
                  </template>
                </template>
                <a-empty v-else-if="!runLoading" description="选择一次运行查看步骤和回执" />
              </div>
            </div>
          </template>
          <a-empty v-else class="flow-empty" description="选择流程，或新建一个流程" />
        </div>
      </div>

      <a-modal :open="startOpen" centered title="运行流程" :z-index="1050" :width="'min(560px, 94vw)'" :body-style="{ maxHeight: '70vh', overflowY: 'auto' }" :confirm-loading="busy" :closable="!busy" :mask-closable="!busy" :keyboard="!busy" :ok-button-props="{ disabled: blocked || executionPaused || missingLaunchObject }" ok-text="发起运行" @ok="start" @cancel="!busy && (startOpen = false)">
        <div v-if="selected" class="flow-launch">
          <strong>{{ selected.name }}</strong>
          <div v-for="input in selected.definition.inputs" :key="input.api" class="flow-launch-input">
            <label>
              <a-checkbox v-if="!input.required" :checked="hasInput(input.api)" :disabled="busy" @change="toggleInput(input.api, input.type, $event.target.checked)">填写</a-checkbox>
              {{ input.name }}
              <small v-if="input.required">必填</small>
            </label>
            <template v-if="input.required || hasInput(input.api)">
              <WorkshopObjectSelect v-if="launchObjectTypes.has(input.api)" :object-type="launchObjectTypes.get(input.api)"
                :value="runInputs[input.api] == null ? undefined : String(runInputs[input.api])" :aria-label="input.name"
                :disabled="blocked" @update:value="selectLaunchObject(input.api, input.type, $event)" />
              <AutomationValueEditor v-else v-model="runInputs[input.api]" :fixed-type="input.type" :disabled="blocked" />
            </template>
          </div>
          <a-alert v-if="error" type="error" :message="error" show-icon />
        </div>
      </a-modal>
    </div>
  </FormModal>
  <FunctionJobs v-if="open && selectedJobId" :job-id="selectedJobId" :drawer-z-index="1050" @select="selectedJobId = $event" />
</template>

<style scoped>
.flow-sub-wrap { flex: 1; min-height: 0; display: flex; flex-direction: column; padding: 4px 2px 12px; }
.flow-drawer-wrap { padding: 4px 0 16px; }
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
.flow-input-row { display: grid; grid-template-columns: minmax(140px, 1fr) 128px 64px 56px; gap: 8px; align-items: center; }
.flow-composer { display: grid; grid-template-columns: minmax(0, 1fr) minmax(340px, 40%); align-items: start; gap: 14px; }
.flow-graph { display: grid; gap: 8px; min-width: 0; }
.flow-add-step { justify-self: start; }
.flow-save-issue { color: var(--error); font-size: var(--font-secondary); text-align: start; }
.flow-step { border: var(--border); background: var(--g1); border-radius: var(--radius); padding: 14px; display: grid; gap: 14px; min-width: 0; }
.flow-step-head { display: flex; gap: 10px; align-items: center; min-width: 0; }
.flow-index { display: grid; place-items: center; flex: 0 0 24px; height: 24px; border-radius: 50%; background: var(--brand-bg); color: var(--brand-text); font-weight: 600; font-size: var(--font-secondary); }
.flow-step-head > :deep(.ant-input) { min-width: 80px; flex: 1; }
.flow-step-head > :deep(.ant-select) { width: 124px; flex: 0 0 124px; }
.flow-map { display: grid; gap: 6px; align-items: start; min-width: 0; }
.flow-map > label { font-size: var(--font-secondary); color: var(--text-2); padding-top: 5px; overflow-wrap: anywhere; }
.flow-map small { display: block; font-size: var(--font-caption); color: var(--text-3); margin-top: 4px; }
.flow-conn-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding: 6px 10px; border-radius: var(--radius); background: var(--surface-subtle); }
.flow-conn-param-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; }
.flow-conn-param-head > label { font-size: var(--font-secondary); color: var(--text-2); padding-top: 5px; overflow-wrap: anywhere; }
.flow-conn-custom { display: flex; align-items: center; gap: 8px; }
.flow-compensation-head { border-top: 1px solid var(--line-subtle, var(--g4)); padding-top: 12px; }
.flow-compensation { border-left: 2px solid var(--g5); padding-left: 14px; display: grid; gap: 12px; min-width: 0; }
.flow-issues { color: var(--error); font-size: var(--font-secondary); padding-left: 20px; margin: 12px 0; }
.flow-runs { display: grid; grid-template-columns: 240px minmax(0, 1fr); gap: 18px; flex: 1; min-width: 0; min-height: 0; padding-top: 8px; }
.flow-run-list, .flow-run-detail { min-width: 0; min-height: 0; overflow: auto; display: flex; flex-direction: column; gap: 12px; }
.flow-run-item small { font-size: var(--font-caption); color: var(--text-3); }
.flow-clear-inspection { align-self: flex-start; }
.flow-record { margin: 0; display: grid; grid-template-columns: 90px minmax(0, 1fr); gap: 6px 12px; font-size: var(--font-secondary); }
.flow-record dt { color: var(--text-3); }
.flow-record dd { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.flow-runs.show-lineage { grid-template-columns:minmax(0,1fr); }
.flow-run-detail.lineage-active { overflow: hidden; }
.flow-runtime-lineage { display: flex; flex: 1; min-height: 520px; height: 58vh; min-width: 0; }
.flow-empty { margin: auto; }
.flow-launch { display: grid; gap: 16px; }
.flow-launch-input { display: grid; gap: 8px; }
.flow-launch-input label { display: flex; align-items: center; gap: 8px; }
.flow-launch-input small { font-size: var(--font-caption); color: var(--text-3); }
button:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
@media (max-width: 1140px) {
  .flow-composer { grid-template-columns: 1fr; }
}
@media (max-width: 1000px) {
  .flow-layout { grid-template-columns: 200px minmax(0, 1fr); gap: 12px; }
  .flow-runs { grid-template-columns: 1fr; }
  .flow-run-list { max-height: 200px; flex: 0 0 auto; }
  .flow-form-grid { grid-template-columns: 1fr 1fr; }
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
</style>
