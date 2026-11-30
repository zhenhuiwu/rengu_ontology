<script setup lang="ts">
import ActionMenu, { type ActionMenuItem } from '@/components/ActionMenu.vue';
import Disclosure from '@/components/Disclosure.vue';
import StatusDot from '@/components/StatusDot.vue';
import TypeBadge from '@/components/TypeBadge.vue';
import CatalogPage from '@/components/layout/CatalogPage.vue';
import DetailPage, { type DetailTab } from '@/components/layout/DetailPage.vue';
import EntitySwitcher, { type EntitySwitcherItem } from '@/components/layout/EntitySwitcher.vue';
import FormModal from '@/components/layout/FormModal.vue';
import SubPage from '@/components/layout/SubPage.vue';
import {
  ArrowDownOutlined,
  ArrowUpOutlined,
  DeleteOutlined,
  ExperimentOutlined,
  EyeOutlined,
  PlayCircleOutlined,
  PlusOutlined,
  UnorderedListOutlined,
} from '@ant-design/icons-vue';
import { createDefinitionCode, functionCodeName } from '@/utils/definitionCode';
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue';
import { useRoute, useRouter, type LocationQueryRaw } from 'vue-router';
import { message } from 'ant-design-vue';
import AppPagination from '@/components/AppPagination.vue';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';
import FunctionCodeEditor from './FunctionCodeEditor.vue';
import FunctionInput from './FunctionInput.vue';
import FunctionInvocations from './FunctionInvocations.vue';
import FunctionJobs from './FunctionJobs.vue';
import FunctionLlmEditor from './FunctionLlmEditor.vue';
import FunctionSdkHelper from './FunctionSdkHelper.vue';
import { useAssistantCurrentDefinition } from '@/composables/useAssistantDraft';
import { useDefinitionDelete } from '@/composables/useDefinitionDelete';
import { useReadonly } from '@/composables/useReadonly';
import { confirmDiscard, useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { currentApiContext, isApiError, type RequestOptions } from '@/api/http';
import { consumeAssistantPrefill, isAssistantPrefillCurrent } from '@/api/assistant';
import { invalidateStaticAfterWrite } from '@/api/static';
import {
  functionInvocations,
  submitFunctionJob,
  lookupFunctionJob,
  functionTargets,
  type FunctionInvocation,
  type RemoteFunctionTarget,
  type FunctionSchema,
} from '@/api/functions';
import {
  createExtendedFunction,
  createFnEvalCase,
  createFnEvalCaseFromInvocation,
  deleteFnEvalCase,
  dryRunFunctionEdits,
  getExtendedFunction,
  listExtendedFunctions,
  listFnEvalCases,
  listFnEvalRuns,
  listModels,
  listOntologyObjectTypesBrief,
  runFnEval,
  saveExtendedFunction,
  testExtendedFunction,
  type DryRunEditDiffItem,
  type DryRunEditsResult,
  type EvalAssertionKind,
  type ExtendedFunctionRow,
  type ExtendedFunctionSave,
  type ExtendedFunctionTestResponse,
  type ExtendedLlmFunctionSpec,
  type ExtendedRuntimeMode,
  type FnCapabilityKind,
  type FnEvalCase,
  type FnEvalRun,
  type FnExecutionProfile,
  type FunctionAgentTrace,
  type LogicFlowCondition,
  type LogicFlowStepKind,
  type LogicFlowStepPayload,
  type ModelEndpoint,
} from '@/api/modelsHub';
import { listAllFetchOperations, type ExtOperation } from '@/api/connectors';

const route = useRoute(), router = useRouter();
const { readonly, reason } = useReadonly();
let alive = true;
onBeforeUnmount(() => { alive = false; });
const q = (key: string) => typeof route.query[key] === 'string' ? route.query[key] as string : '';
const setQuery = (patch: Record<string, string | undefined>) => router.replace({ query: { ...route.query, ...patch } });
const pushQuery = (patch: Record<string, string | undefined>) => {
  const query: LocationQueryRaw = { ...route.query };
  for (const [key, value] of Object.entries(patch)) {
    if (value === undefined || value === '') delete query[key];
    else query[key] = value;
  }
  return router.push ? router.push({ query }) : router.replace({ query });
};
const context = () => JSON.stringify(currentApiContext());
function captured() {
  const ctx = { ...currentApiContext() }, key = context();
  const options: RequestOptions = { readonlyParams: false, query: { ver: ctx.ver, previewAs: ctx.previewAs }, headers: { 'X-Demo-As': ctx.demoAs ?? '', 'X-Ontology-Id': ctx.ontologyId ?? '' } };
  return { key, options, current: () => alive && key === context() };
}
const fail = (e: unknown) => isApiError(e) ? `${e.message}（${e.code}）` : e instanceof Error ? e.message : String(e);
const items = ref<ExtendedFunctionRow[]>([]), total = ref(0), lpage = ref(1), kw = ref(''), statusF = ref('全部');
const loading = ref(false), loadError = ref(''), fn = ref<ExtendedFunctionRow>(), detailError = ref('');
const detailContext = ref('');
const firstId = ref('');
const extraMounted = ref(false);
onMounted(() => {
  extraMounted.value = typeof document !== 'undefined' && !!document.getElementById('page-extra');
});
const listMode = computed(() => q('mode') === 'list');
const activeId = computed(() => q('fn') || (!listMode.value ? firstId.value : ''));
const returnId = computed(() => q('fn') || firstId.value);
const listEl = ref<HTMLElement | null>(null);
const { size: PAGE_SIZE } = useAdaptivePageSize({ container: listEl, rowHeight: 36, rowSelector: '.fn-item', reserve: 16, min: 5, max: 40, initialSize: 10, onSizeChange: () => { lpage.value = 1; } });
const listScope = ref('');

const DETAIL_TABS = ['def', 'io', 'evals', 'references'] as const;
const debugSubOpen = computed(() => !!activeId.value && (q('sub') === 'debug' || ['test', 'invocations', 'jobs'].includes(q('tab'))));
const debugView = computed<'debug' | 'jobs'>({
  get: () => ((q('tab') === 'jobs' || q('dview') === 'jobs') && fn.value?.runtimeMode === 'remote_job' ? 'jobs' : 'debug'),
  set: (v) => {
    void setQuery({
      sub: 'debug',
      tab: undefined,
      dview: v === 'jobs' ? 'jobs' : undefined,
      ...(v !== 'jobs' ? { job: undefined } : {}),
    });
  },
});
const tab = computed({
  get: () => {
    const raw = q('tab');
    if (raw === 'config') return 'io';
    return (DETAIL_TABS as readonly string[]).includes(raw) ? raw : 'def';
  },
  set: (v: string) => setQuery({ ...(activeId.value ? { fn: activeId.value } : {}), mode: undefined, sub: undefined, tab: v === 'def' ? undefined : v }),
});

const inputViewport = ref<HTMLElement | null>(null), schemaViewport = ref<HTMLElement | null>(null), referenceViewport = ref<HTMLElement | null>(null);
const inputPage = ref(1), schemaPage = ref(1), referencePage = ref(1), schemaSide = ref('input');
const { size: inputSize } = useAdaptivePageSize({ container: inputViewport, rowHeight: 38, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 100, onSizeChange: () => { inputPage.value = 1; } });
const { size: schemaSize } = useAdaptivePageSize({ container: schemaViewport, rowHeight: 38, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 100, onSizeChange: () => { schemaPage.value = 1; } });
const { size: referenceSize } = useAdaptivePageSize({ container: referenceViewport, rowHeight: 38, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 100, onSizeChange: () => { referencePage.value = 1; } });
watch(inputSize, () => { inputPage.value = 1; });
watch(schemaSize, () => { schemaPage.value = 1; });
watch(referenceSize, () => { referencePage.value = 1; });
watch(() => [fn.value?.id, schemaSide.value], () => { inputPage.value = 1; schemaPage.value = 1; referencePage.value = 1; });

type LogicFlowCondOp = LogicFlowCondition['op'];

interface LogicFlowStepUi {
  id: string;
  name: string;
  kind: LogicFlowStepKind;
  objectType: string;
  objectId: string;
  filtersText: string;
  limit: number;
  metricCode: string;
  namespace: string;
  query: string;
  topK: number;
  embeddingModelKey: string;
  systemCode: string;
  operationCode: string;
  inputsText: string;
  modelKey: string;
  payloadText: string;
  functionCode: string;
  prompt: string;
  systemPrompt: string;
  jsonMode: boolean;
  temperature: number;
  condLeft: string;
  condOp: LogicFlowCondOp;
  condRight: string;
  thenStep: string;
  elseStep: string;
  outputText: string;
  onFailure: 'fail' | 'continue';
}

const CAPABILITY_OPTIONS: { value: FnCapabilityKind; label: string }[] = [
  { value: 'compute', label: '规则计算 (compute)' },
  { value: 'predict', label: '模型预测 (predict)' },
  { value: 'optimize', label: '优化调度 (optimize)' },
  { value: 'extract', label: '信息抽取 (extract)' },
  { value: 'classify', label: '分类识别 (classify)' },
  { value: 'action_logic', label: '动作逻辑 (action_logic)' },
];

const EXECUTION_PROFILE_OPTIONS: { value: FnExecutionProfile; label: string }[] = [
  { value: 'fast_sync', label: '快速同步 (fast_sync)' },
  { value: 'llm_sync', label: '大模型同步 (llm_sync)' },
  { value: 'heavy_async', label: '重型异步 (heavy_async)' },
];

const FLOW_STEP_KIND_OPTIONS: { value: LogicFlowStepKind; label: string }[] = [
  { value: 'query_object', label: '读取单对象 (query_object)' },
  { value: 'query_objects', label: '查询对象列表 (query_objects)' },
  { value: 'query_metric', label: '查询指标聚合 (query_metric)' },
  { value: 'semantic_search', label: '语义向量检索 (semantic_search)' },
  { value: 'fetch_connector', label: '外部连接器取数 (fetch_connector)' },
  { value: 'call_model', label: '调用模型推理 (call_model)' },
  { value: 'call_function', label: '编排本体函数 (call_function)' },
  { value: 'use_llm', label: '大模型生成推理 (use_llm)' },
  { value: 'branch', label: '条件分支跳转 (branch)' },
  { value: 'return', label: '组装最终输出 (return)' },
];

const FLOW_COND_OP_OPTIONS: { value: LogicFlowCondOp; label: string }[] = [
  { value: 'eq', label: '==' },
  { value: 'ne', label: '!=' },
  { value: 'gt', label: '>' },
  { value: 'gte', label: '>=' },
  { value: 'lt', label: '<' },
  { value: 'lte', label: '<=' },
  { value: 'in', label: 'in' },
  { value: 'not_null', label: '非空' },
  { value: 'is_null', label: '为空' },
];

function createEmptyFlowStep(idx: number, kind: LogicFlowStepKind = 'query_objects', defaultObjType = ''): LogicFlowStepUi {
  return {
    id: `step_${idx}`,
    name: `步骤 ${idx}`,
    kind,
    objectType: defaultObjType,
    objectId: '',
    filtersText: '{}',
    limit: 20,
    metricCode: '',
    namespace: 'objects',
    query: '',
    topK: 5,
    embeddingModelKey: '',
    systemCode: '',
    operationCode: '',
    inputsText: '{}',
    modelKey: '',
    payloadText: '{}',
    functionCode: '',
    prompt: '',
    systemPrompt: '',
    jsonMode: false,
    temperature: 0.1,
    condLeft: '',
    condOp: 'not_null',
    condRight: '',
    thenStep: '',
    elseStep: '',
    outputText: '{}',
    onFailure: 'fail',
  };
}

function hydrateFlowStepsFromRow(row?: ExtendedFunctionRow | null): LogicFlowStepPayload[] {
  if (!row) return [];
  if (Array.isArray(row.logicSteps) && row.logicSteps.length) return row.logicSteps;
  if (Array.isArray(row.logicFlow?.steps) && row.logicFlow.steps.length) return row.logicFlow.steps;
  if (row.runtimeMode === 'logic_flow' && row.code?.trim()) {
    try {
      const parsed = JSON.parse(row.code);
      if (parsed && typeof parsed === 'object' && Array.isArray((parsed as { steps?: unknown }).steps)) {
        return (parsed as { steps: LogicFlowStepPayload[] }).steps;
      }
    } catch { /* ignore */ }
  }
  return [];
}

function payloadToFlowStepUi(raw: LogicFlowStepPayload, idx: number): LogicFlowStepUi {
  const base = createEmptyFlowStep(idx + 1, raw.kind || 'query_objects');
  const cond = raw.condition ?? { left: '', op: 'not_null' as LogicFlowCondOp, right: '' };
  const stringifyJson = (v: unknown, fallback = '{}') => {
    if (v === undefined || v === null) return fallback;
    if (typeof v === 'string') return v;
    try { return JSON.stringify(v, null, 2); } catch { return fallback; }
  };
  return {
    ...base,
    id: raw.id || `step_${idx + 1}`,
    name: raw.name || raw.id || `步骤 ${idx + 1}`,
    kind: raw.kind || 'query_objects',
    objectType: raw.objectType ?? '',
    objectId: raw.objectId ?? '',
    filtersText: stringifyJson(raw.filters, '{}'),
    limit: typeof raw.limit === 'number' ? raw.limit : 20,
    metricCode: raw.metricCode ?? '',
    namespace: raw.namespace ?? 'objects',
    query: raw.query ?? '',
    topK: typeof raw.topK === 'number' ? raw.topK : 5,
    embeddingModelKey: raw.embeddingModelKey ?? '',
    systemCode: raw.systemCode ?? '',
    operationCode: raw.operationCode ?? '',
    inputsText: stringifyJson(raw.inputs, '{}'),
    modelKey: raw.modelKey ?? '',
    payloadText: stringifyJson(raw.payload, '{}'),
    functionCode: raw.functionCode ?? '',
    prompt: raw.prompt ?? '',
    systemPrompt: raw.systemPrompt ?? '',
    jsonMode: !!raw.jsonMode,
    temperature: typeof raw.temperature === 'number' ? raw.temperature : 0.1,
    condLeft: cond.left == null ? '' : typeof cond.left === 'string' ? cond.left : JSON.stringify(cond.left),
    condOp: cond.op ?? 'not_null',
    condRight: cond.right == null ? '' : typeof cond.right === 'string' ? cond.right : JSON.stringify(cond.right),
    thenStep: raw.thenStep ?? '',
    elseStep: raw.elseStep ?? '',
    outputText: raw.output === undefined ? '{}' : typeof raw.output === 'string' ? raw.output : JSON.stringify(raw.output, null, 2),
    onFailure: raw.onFailure === 'continue' ? 'continue' : 'fail',
  };
}

function parseJsonObjectField(raw: string, label: string): Record<string, unknown> {
  const trimmed = raw.trim();
  if (!trimmed) return {};
  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch {
    throw new Error(`${label}须为合法 JSON 对象`);
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error(`${label}须为 JSON 对象`);
  }
  return parsed as Record<string, unknown>;
}

function parseJsonOrTextValue(raw: string): unknown {
  const trimmed = raw.trim();
  if (!trimmed) return '';
  try {
    return JSON.parse(trimmed);
  } catch {
    return trimmed;
  }
}

function serializeFlowStep(step: LogicFlowStepUi, idx: number): LogicFlowStepPayload {
  const id = step.id.trim() || `step_${idx + 1}`;
  const name = step.name.trim() || id;
  const stepLabel = `步骤 ${idx + 1}（${name}）`;
  const common: Pick<LogicFlowStepPayload, 'id' | 'name' | 'kind' | 'onFailure'> = {
    id,
    name,
    kind: step.kind,
    ...(step.onFailure === 'continue' ? { onFailure: 'continue' } : {}),
  };

  if (step.kind === 'query_object') {
    if (!step.objectType.trim()) throw new Error(`${stepLabel}请选择对象类型`);
    if (!step.objectId.trim()) throw new Error(`${stepLabel}请填写对象主键或模板变量`);
    return { ...common, objectType: step.objectType.trim(), objectId: step.objectId.trim() };
  }
  if (step.kind === 'query_objects') {
    if (!step.objectType.trim()) throw new Error(`${stepLabel}请选择对象类型`);
    return {
      ...common,
      objectType: step.objectType.trim(),
      filters: parseJsonObjectField(step.filtersText, `${stepLabel}筛选条件`),
      limit: Math.max(1, Math.min(200, Number(step.limit) || 20)),
    };
  }
  if (step.kind === 'query_metric') {
    if (!step.metricCode.trim()) throw new Error(`${stepLabel}请填写指标编码`);
    return {
      ...common,
      metricCode: step.metricCode.trim(),
      filters: parseJsonObjectField(step.filtersText, `${stepLabel}筛选条件`),
    };
  }
  if (step.kind === 'semantic_search') {
    if (!step.query.trim()) throw new Error(`${stepLabel}请填写检索词或模板变量`);
    return {
      ...common,
      namespace: step.namespace.trim() || 'objects',
      query: step.query.trim(),
      topK: Math.max(1, Math.min(50, Number(step.topK) || 5)),
      ...(step.embeddingModelKey.trim() ? { embeddingModelKey: step.embeddingModelKey.trim() } : {}),
    };
  }
  if (step.kind === 'fetch_connector') {
    if (!step.systemCode.trim() || !step.operationCode.trim()) {
      throw new Error(`${stepLabel}请选择外部连接器与操作`);
    }
    return {
      ...common,
      systemCode: step.systemCode.trim(),
      operationCode: step.operationCode.trim(),
      inputs: parseJsonObjectField(step.inputsText, `${stepLabel}请求入参`),
    };
  }
  if (step.kind === 'call_model') {
    return {
      ...common,
      ...(step.modelKey.trim() ? { modelKey: step.modelKey.trim() } : {}),
      payload: parseJsonObjectField(step.payloadText, `${stepLabel}模型输入载荷`),
    };
  }
  if (step.kind === 'call_function') {
    if (!step.functionCode.trim()) throw new Error(`${stepLabel}请选择目标函数`);
    return {
      ...common,
      functionCode: step.functionCode.trim(),
      inputs: parseJsonObjectField(step.inputsText, `${stepLabel}函数入参`),
    };
  }
  if (step.kind === 'use_llm') {
    if (!step.prompt.trim()) throw new Error(`${stepLabel}请填写 Prompt 模板`);
    return {
      ...common,
      ...(step.modelKey.trim() ? { modelKey: step.modelKey.trim() } : {}),
      prompt: step.prompt,
      ...(step.systemPrompt.trim() ? { systemPrompt: step.systemPrompt } : {}),
      jsonMode: !!step.jsonMode,
      temperature: typeof step.temperature === 'number' ? step.temperature : 0.1,
    };
  }
  if (step.kind === 'branch') {
    const cond: LogicFlowCondition = {
      left: parseJsonOrTextValue(step.condLeft),
      op: step.condOp || 'not_null',
      ...(step.condOp !== 'is_null' && step.condOp !== 'not_null' ? { right: parseJsonOrTextValue(step.condRight) } : {}),
    };
    return {
      ...common,
      condition: cond,
      ...(step.thenStep.trim() ? { thenStep: step.thenStep.trim() } : {}),
      ...(step.elseStep.trim() ? { elseStep: step.elseStep.trim() } : {}),
    };
  }
  return {
    ...common,
    output: parseJsonOrTextValue(step.outputText),
  };
}

function connectorRefValue(step: LogicFlowStepUi): string | undefined {
  return step.systemCode && step.operationCode ? `${step.systemCode}.${step.operationCode}` : undefined;
}

function setStepConnectorRef(step: LogicFlowStepUi, value: unknown) {
  const str = typeof value === 'string' ? value : '';
  const dot = str.indexOf('.');
  if (dot > 0) {
    step.systemCode = str.slice(0, dot);
    step.operationCode = str.slice(dot + 1);
  } else {
    step.systemCode = '';
    step.operationCode = '';
  }
}

const registeredModels = ref<ModelEndpoint[]>([]);
const objectTypeOptions = ref<{ value: string; label: string }[]>([]);
const fetchConnectorOps = ref<ExtOperation[]>([]);

async function loadStudioCatalogs() {
  const c = captured();
  const [mRes, oRes, cRes] = await Promise.allSettled([
    listModels({}, c.options),
    listOntologyObjectTypesBrief(c.options),
    listAllFetchOperations(c.options),
  ]);
  if (!c.current()) return;
  if (mRes.status === 'fulfilled') registeredModels.value = mRes.value.items;
  if (oRes.status === 'fulfilled') {
    objectTypeOptions.value = (oRes.value.items ?? []).map((item) => ({
      value: item.id,
      label: `${item.name}（${item.id}）`,
    }));
  }
  if (cRes.status === 'fulfilled') fetchConnectorOps.value = cRes.value.items;
}
watch(context, () => { void loadStudioCatalogs(); }, { immediate: true });

const modelHubSelectOptions = computed(() =>
  registeredModels.value
    .filter((m) => m.status === 'active')
    .map((m) => ({ value: m.modelKey, label: `${m.name}（${m.modelKey} · ${m.modelKind}）` })),
);

const llmJudgeModelOptions = computed(() =>
  registeredModels.value
    .filter((m) => m.status === 'active' && m.modelKind === 'llm')
    .map((m) => ({ value: m.modelKey, label: `${m.name}（${m.modelKey}）` })),
);

const embeddingModelOptions = computed(() =>
  registeredModels.value
    .filter((m) => m.status === 'active' && m.modelKind === 'embedding')
    .map((m) => ({ value: m.modelKey, label: `${m.name}（${m.modelKey}）` })),
);

const connectorOpOptions = computed(() =>
  fetchConnectorOps.value.map((op) => ({
    value: `${op.sysCode}.${op.code}`,
    label: `${op.sysCode}.${op.code} · ${op.name}`,
  })),
);

const fnLogicSteps = computed<LogicFlowStepPayload[]>(() => hydrateFlowStepsFromRow(fn.value));
const isLogicFlowFn = computed(() => fn.value?.runtimeMode === 'logic_flow');
const remote = computed(() => fn.value?.runtimeMode?.startsWith('remote_') ?? false);
const isLlm = computed(() => fn.value?.runtimeMode === 'llm');
const runtimeLabel = (mode?: ExtendedRuntimeMode) => {
  if (mode === 'logic_flow') return 'AI 逻辑流';
  return mode === 'remote_job' ? '异步任务' : mode === 'remote_http' ? '远程计算' : mode === 'llm' ? '模型封装函数' : 'Python 本体函数';
};
const capabilityLabel = (k?: FnCapabilityKind | null) =>
  CAPABILITY_OPTIONS.find((o) => o.value === k)?.label ?? '未设置';
const executionProfileLabel = (p?: FnExecutionProfile | null) =>
  EXECUTION_PROFILE_OPTIONS.find((o) => o.value === p)?.label ?? '自动推断';
const boundObjectDisplay = (ids?: string[]) => {
  if (!ids?.length) return '未限定';
  const map = new Map(objectTypeOptions.value.map((o) => [o.value, o.label]));
  return ids.map((id) => map.get(id) ?? id).join('、');
};
const fnEffectiveModelKey = computed(() => fn.value?.modelKey || fn.value?.llm?.modelKey || fn.value?.logicFlow?.modelKey || '');
const formTab = ref('basic');
watch(() => [fn.value?.id, fn.value?.runtimeMode], () => {
  if (fn.value && fn.value.runtimeMode !== 'remote_job' && q('tab') === 'jobs') void setQuery({ tab: undefined, job: undefined });
});
watch(context, () => { firstId.value = ''; }, { flush: 'sync' });
let listSeq = 0, detailSeq = 0;
async function loadList() {
  const c = captured(), seq = ++listSeq;
  const scope = JSON.stringify([c.key, kw.value, statusF.value]);
  if (listScope.value !== scope) { listScope.value = scope; total.value = 0; }
  loading.value = true; items.value = []; loadError.value = '';
  try {
    const data = await listExtendedFunctions({ kw: kw.value, status: statusF.value, page: lpage.value, size: PAGE_SIZE.value }, c.options);
    if (!c.current() || seq !== listSeq) return;
    items.value = data.items; total.value = data.total;
    if (!firstId.value && !kw.value && statusF.value === '全部' && data.items[0]?.id) firstId.value = data.items[0].id;
    else if (!firstId.value && data.items[0]?.id) firstId.value = data.items[0].id;
    if (lpage.value !== data.page) lpage.value = data.page;
  } catch (e) { if (c.current() && seq === listSeq) loadError.value = fail(e); }
  finally { if (c.current() && seq === listSeq) loading.value = false; }
}
async function loadDetail() {
  const c = captured(), id = activeId.value, seq = ++detailSeq;
  fn.value = undefined; detailContext.value = ''; detailError.value = ''; testOut.value = null; testError.value = ''; testInput.value = '{}';
  lastTestInput.value = null; testOverrideModelKey.value = undefined;
  dryRunResult.value = null; dryRunError.value = '';
  if (!id) return;
  try {
    const data = await getExtendedFunction(id, c.options);
    if (!c.current() || seq !== detailSeq || id !== activeId.value) return;
    fn.value = data; detailContext.value = c.key; resetTest();
  } catch (e) { if (c.current() && seq === detailSeq) detailError.value = fail(e); }
}
watch([kw, statusF, PAGE_SIZE], () => { lpage.value = 1; });
watch(() => JSON.stringify([context(), kw.value, statusF.value, lpage.value, PAGE_SIZE.value]), () => { void loadList(); }, { immediate: true });
watch(() => JSON.stringify([context(), activeId.value]), () => { void loadDetail(); });
watch(() => JSON.stringify([context(), activeId.value]), (_, previous) => { if (previous && q('job')) void setQuery({ job: undefined }); }, { flush: 'sync' });

const testInput = ref('{}'), testOut = ref<ExtendedFunctionTestResponse | null>(null), testError = ref(''), running = ref(false);
const lastTestInput = ref<Record<string, unknown> | null>(null);
const testOverrideModelKey = shallowRef<string | undefined>(undefined);
const remoteInput = ref<Record<string, unknown>>({});
type PendingJob = { requestKey: string; functionId: string; version: string; context: string; submittedAt: string };
const pendingJobIntent = ref<PendingJob>();
const pendingJobError = ref('');
const jobStorageKey = () => `ui-vue:function-job:${JSON.stringify([currentApiContext().demoAs, currentApiContext().ontologyId, activeId.value])}`;
let testSeq = 0;
watch(() => JSON.stringify([context(), activeId.value]), () => {
  testSeq++; running.value = false; pendingJobIntent.value = undefined; pendingJobError.value = '';
  try {
    const saved = JSON.parse(sessionStorage.getItem(jobStorageKey()) ?? 'null');
    if (saved && typeof saved.requestKey === 'string' && typeof saved.version === 'string' && typeof saved.submittedAt === 'string' && saved.context === context() && saved.functionId === activeId.value) pendingJobIntent.value = saved;
  } catch { pendingJobError.value = '无法读取原提交恢复信息'; }
}, { flush: 'sync', immediate: true });
async function lookupSubmission() {
  const pending = pendingJobIntent.value;
  if (!pending || running.value || pending.context !== context()) return;
  const c = captured(), seq = ++testSeq, storageKey = jobStorageKey();
  running.value = true; pendingJobError.value = '';
  try {
    const result = await lookupFunctionJob(pending.functionId, pending.requestKey, c.options);
    if (!c.current() || seq !== testSeq || pending !== pendingJobIntent.value) return;
    if (!result.job) { pendingJobError.value = '平台尚未找到原提交记录，请稍后再次查询并核对任务列表。'; return; }
    if (result.job.functionId !== pending.functionId || result.job.version !== pending.version) throw new Error('原提交记录与函数定义不一致，请人工核对');
    sessionStorage.removeItem(storageKey); pendingJobIntent.value = undefined;
    await setQuery({ tab: 'jobs', job: result.job.id });
  } catch (cause) { if (c.current() && seq === testSeq) pendingJobError.value = fail(cause); }
  finally { if (c.current() && seq === testSeq) running.value = false; }
}
function initialInput(schema: FunctionSchema): unknown {
  if (schema.enum?.length) return schema.enum[0];
  if (schema.type === 'object') return Object.fromEntries(Object.entries(schema.properties ?? {}).filter(([name]) => schema.required?.includes(name)).map(([name, field]) => [name, initialInput(field)]));
  return schema.type === 'array' ? [] : schema.type === 'string' ? '' : schema.type === 'boolean' ? false : schema.type === 'null' ? null : 0;
}
const fieldValues = ref<Record<string, unknown>>({});
function editorKind(type: string) {
  const t = type.replace(/\s+/g, '').toLowerCase();
  if (t.includes('|') || t.startsWith('optional[') || t.startsWith('union[')) return 'json';
  if (t === 'bool' || t === 'boolean') return 'bool';
  if (t === 'int' || t === 'integer') return 'int';
  if (t === 'float' || t === 'number' || t === 'decimal') return 'num';
  if (t === 'list' || t === 'dict' || t === 'array' || t === 'object' || t.startsWith('list[') || t.startsWith('dict[')) return 'json';
  return 'text';
}
function resetTest() {
  const sample = fn.value?.sampleIn ?? {};
  fieldValues.value = Object.fromEntries((fn.value?.inputs ?? []).map(p => {
    const value = sample[p.name];
    return [p.name, editorKind(p.type) === 'json' && value !== undefined ? JSON.stringify(value, null, 2) : value ?? (editorKind(p.type) === 'bool' ? false : '')];
  }));
  testInput.value = JSON.stringify(sample, null, 2);
  const activeSchema = fn.value?.llm?.inputSchema ?? fn.value?.remote?.inputSchema;
  remoteInput.value = activeSchema ? { ...(initialInput(activeSchema) as Record<string, unknown>), ...sample } : {};
  testOut.value = null; lastTestInput.value = null; testError.value = '';
}
function setField(name: string, value: unknown) { fieldValues.value = { ...fieldValues.value, [name]: value }; }
function localPayload() {
  const input: Record<string, unknown> = {};
  for (const param of fn.value?.inputs ?? []) {
    const kind = editorKind(param.type), value = fieldValues.value[param.name], label = param.desc || param.name;
    if (kind === 'json') {
      if (value == null || value === '') continue;
      try { input[param.name] = typeof value === 'string' ? JSON.parse(value) : value; }
      catch { throw new Error(`参数「${label}」需要填写 JSON`); }
    } else if (kind === 'int' || kind === 'num') {
      if (value === '' || value == null) continue;
      input[param.name] = value;
    } else if (kind === 'bool') input[param.name] = value === true;
    else input[param.name] = value ?? '';
  }
  return input;
}
function testState() {
  try {
    if (fn.value?.runtimeMode?.startsWith('remote_') || fn.value?.runtimeMode === 'llm') return JSON.stringify(remoteInput.value);
    if (fn.value?.inputs.length) return JSON.stringify(localPayload());
    return JSON.stringify(JSON.parse(testInput.value));
  } catch { return ''; }
}
async function runTest() {
  if (running.value || readonly.value || !fn.value || detailContext.value !== context() || pendingJobIntent.value) return;
  let input: Record<string, unknown>;
  try {
    if (fn.value.runtimeMode?.startsWith('remote_') || fn.value.runtimeMode === 'llm') input = remoteInput.value;
    else if (fn.value.inputs.length) input = localPayload();
    else input = JSON.parse(testInput.value);
    if (!input || Array.isArray(input) || typeof input !== 'object') throw new Error('输入须为合法的 JSON 对象');
  }
  catch (e) { message.error(e instanceof Error && e.message.startsWith('参数') ? e.message : '输入须为合法的 JSON 对象'); return; }
  const c = captured(), id = fn.value.id, inputText = JSON.stringify(input), version = fn.value.version, mode = fn.value.runtimeMode, seq = ++testSeq;
  const current = () => c.current() && seq === testSeq && id === activeId.value && fn.value?.version === version;
  running.value = true; testOut.value = null; testError.value = '';
  try {
    if (mode === 'remote_job') {
      const pending: PendingJob = { requestKey: crypto.randomUUID(), functionId: id, version, context: c.key, submittedAt: new Date().toLocaleString('zh-CN', { hour12: false }) };
      sessionStorage.setItem(jobStorageKey(), JSON.stringify(pending)); pendingJobIntent.value = pending;
      const result = await submitFunctionJob(id, { input, version, kind: 'test' }, pending.requestKey, c.options);
      if (!current()) return;
      sessionStorage.removeItem(jobStorageKey()); pendingJobIntent.value = undefined;
      await setQuery({ tab: 'jobs', job: result.id });
    } else {
      const overrideMk = testOverrideModelKey.value?.trim() || undefined;
      const result = await testExtendedFunction(id, input, c.options, version === '草稿' ? undefined : version, overrideMk);
      if (current() && inputText === testState()) {
        testOut.value = result;
        lastTestInput.value = JSON.parse(inputText) as Record<string, unknown>;
      }
    }
  } catch (e) {
    if (current()) {
      testError.value = fail(e);
      if (mode === 'remote_job' && pendingJobIntent.value) {
        if (isApiError(e) && [400, 401, 403, 404, 409, 422, 429].includes(e.status)) {
          sessionStorage.removeItem(jobStorageKey()); pendingJobIntent.value = undefined;
        } else testError.value += '。提交回执未确认，请查询原提交并核对原任务。';
      }
    }
  }
  finally { if (current()) running.value = false; }
}

const dryRunLoading = shallowRef(false);
const dryRunResult = ref<DryRunEditsResult | null>(null);
const dryRunError = shallowRef('');

async function runDryRunEdits() {
  if (dryRunLoading.value || readonly.value || !fn.value || detailContext.value !== context()) return;
  let input: Record<string, unknown>;
  try {
    if (fn.value.runtimeMode?.startsWith('remote_') || fn.value.runtimeMode === 'llm') input = remoteInput.value;
    else if (fn.value.inputs.length) input = localPayload();
    else input = JSON.parse(testInput.value);
    if (!input || Array.isArray(input) || typeof input !== 'object') throw new Error('输入须为合法的 JSON 对象');
  } catch (e) {
    message.error(e instanceof Error && e.message.startsWith('参数') ? e.message : '输入须为合法的 JSON 对象');
    return;
  }
  const c = captured(), id = fn.value.id, version = fn.value.version;
  dryRunLoading.value = true;
  dryRunResult.value = null;
  dryRunError.value = '';
  try {
    const overrideMk = testOverrideModelKey.value?.trim() || undefined;
    const res = await dryRunFunctionEdits(id, input, c.options, version === '草稿' ? undefined : version, overrideMk);
    if (c.current() && id === activeId.value) dryRunResult.value = res;
  } catch (e) {
    if (c.current() && id === activeId.value) dryRunError.value = fail(e);
  } finally {
    if (c.current()) dryRunLoading.value = false;
  }
}

interface DryRunFieldDiffRow {
  field: string;
  before: unknown;
  after: unknown;
  changed: boolean;
}

function dryRunFieldDiffs(item: DryRunEditDiffItem): DryRunFieldDiffRow[] {
  const before = item.before ?? {};
  const after = item.after ?? item.values ?? {};
  const keys = Array.from(new Set([...Object.keys(before), ...Object.keys(after)]));
  return keys.map((field) => {
    const bVal = Object.prototype.hasOwnProperty.call(before, field) ? before[field] : undefined;
    const aVal = Object.prototype.hasOwnProperty.call(after, field) ? after[field] : undefined;
    return {
      field,
      before: bVal,
      after: aVal,
      changed: JSON.stringify(bVal) !== JSON.stringify(aVal),
    };
  });
}

function formatDiffVal(v: unknown): string {
  if (v === undefined) return '—';
  if (typeof v === 'string') return v;
  return JSON.stringify(v);
}

interface TraceStepView {
  id: string;
  title: string;
  kind?: string;
  status?: string;
  summary?: string;
  reasoning?: string;
  durationMs?: number;
  data?: unknown;
}

const parsedTestTrace = computed<TraceStepView[]>(() => {
  const resp = testOut.value;
  if (!resp) return [];
  const outRec = resp.output && typeof resp.output === 'object' && !Array.isArray(resp.output)
    ? (resp.output as Record<string, unknown>)
    : null;
  const traceObj = (resp.agentTrace ?? (outRec?.agentTrace as FunctionAgentTrace | undefined)) ?? undefined;
  const stepResults = (
    resp.stepResults
    ?? resp.stepOutputs
    ?? (outRec?.stepResults as Record<string, unknown> | undefined)
    ?? (outRec?.stepOutputs as Record<string, unknown> | undefined)
    ?? {}
  ) as Record<string, unknown>;

  if (Array.isArray(traceObj?.steps) && traceObj.steps.length) {
    const resultKeys = Object.keys(stepResults);
    const claimedKeys = new Set<string>();
    for (const s of traceObj.steps) {
      if (typeof s.id === 'string' && Object.prototype.hasOwnProperty.call(stepResults, s.id)) {
        claimedKeys.add(s.id);
      }
      if (typeof s.stepId === 'string' && Object.prototype.hasOwnProperty.call(stepResults, s.stepId)) {
        claimedKeys.add(s.stepId);
      }
    }
    return traceObj.steps.map((s, idx) => {
      const id = String(s.stepId ?? s.id ?? `step_${idx + 1}`);
      const rawId = typeof s.id === 'string' ? s.id : id;
      const normalizedId = rawId.replace(/-/g, '_');
      let stepData: unknown;
      if (Object.prototype.hasOwnProperty.call(stepResults, id)) {
        stepData = stepResults[id];
      } else if (Object.prototype.hasOwnProperty.call(stepResults, rawId)) {
        stepData = stepResults[rawId];
      } else if (Object.prototype.hasOwnProperty.call(stepResults, normalizedId)) {
        stepData = stepResults[normalizedId];
      } else if (
        resultKeys.length === traceObj.steps!.length
        && resultKeys[idx]
        && !claimedKeys.has(resultKeys[idx])
      ) {
        stepData = stepResults[resultKeys[idx]];
      } else if (s.output !== undefined) {
        stepData = s.output;
      } else {
        stepData = s.observation;
      }
      return {
        id: rawId,
        title: String(s.title ?? s.name ?? id),
        kind: typeof s.kind === 'string' ? s.kind : undefined,
        status: typeof s.status === 'string' ? s.status : 'ok',
        summary: typeof s.summary === 'string' ? s.summary : '',
        reasoning: typeof s.reasoning === 'string' ? s.reasoning : '',
        durationMs: typeof s.durationMs === 'number' ? s.durationMs : undefined,
        data: stepData,
      };
    });
  }
  const resultEntries = Object.entries(stepResults);
  if (resultEntries.length) {
    return resultEntries.map(([id, data]) => ({
      id,
      title: id,
      status: 'ok',
      data,
    }));
  }
  return [];
});

const DEFAULT_LLM_PROMPT = '请结合输入参数与挂载的本体对象上下文完成分析，严格按照结构化输出合同返回结果。';
const blankLlmSpec = (): ExtendedLlmFunctionSpec => ({
  modelUsage: 'qa',
  temperature: 0,
  systemPrompt: '',
  inputSchema: { type: 'object', properties: { text: { type: 'string', description: '待分析内容' } }, required: ['text'], additionalProperties: false },
  outputSchema: { type: 'object', properties: { category: { type: 'string', description: '分类结果' }, reason: { type: 'string', description: '判断依据' } }, required: ['category', 'reason'], additionalProperties: false },
  contextBindings: [],
});
const blankFlowSteps = (): LogicFlowStepUi[] => [
  { ...createEmptyFlowStep(1, 'query_objects'), name: '查询对象数据', filtersText: '{}', limit: 20 },
  { ...createEmptyFlowStep(2, 'use_llm'), name: '大模型分析推理', prompt: '基于对象数据 {{steps.step_1.data}} 输出结构化结论', jsonMode: true },
  { ...createEmptyFlowStep(3, 'return'), name: '组装最终输出', outputText: '{"result": "{{steps.step_2.data}}"}' },
];
const blankForm = () => ({
  name: createDefinitionCode('fn'),
  title: '',
  desc: '',
  timeoutS: 15,
  code: '',
  runtimeMode: 'local' as ExtendedRuntimeMode,
  jobTimeoutS: 3600,
  target: '',
  llm: blankLlmSpec(),
  modelKey: '',
  capabilityKind: 'compute' as FnCapabilityKind,
  executionProfile: undefined as FnExecutionProfile | undefined,
  boundObjectTypes: [] as string[],
  aiUsageHint: '',
  logicFlowSteps: blankFlowSteps(),
  inputDescriptions: [] as { name: string; desc: string }[],
  outputDescription: '',
  sampleIn: '{}',
  sampleOut: 'null',
});
const form = reactive(blankForm());
const targets = ref<RemoteFunctionTarget[]>([]), targetsError = ref(''), targetsLoading = ref(false);
const availableTargets = computed(() => targets.value.filter(target => (target.mode ?? 'remote_http') === form.runtimeMode));
const selectedTarget = computed(() => availableTargets.value.find(target => `${target.key}@${target.revision}` === form.target));
function changeMode() {
  form.target = '';
  if (form.runtimeMode === 'llm' && !form.code.trim()) form.code = DEFAULT_LLM_PROMPT;
  else if (form.runtimeMode === 'local' && form.code === DEFAULT_LLM_PROMPT) form.code = '';
  else if (form.runtimeMode === 'logic_flow' && !form.logicFlowSteps.length) form.logicFlowSteps = blankFlowSteps();
}
function addFlowStep() {
  if (form.logicFlowSteps.length >= 16) return;
  const idx = form.logicFlowSteps.length + 1;
  form.logicFlowSteps.push(createEmptyFlowStep(idx, 'query_objects', objectTypeOptions.value[0]?.value ?? ''));
}
function removeFlowStep(index: number) {
  form.logicFlowSteps.splice(index, 1);
}
function moveFlowStep(index: number, delta: -1 | 1) {
  const next = index + delta;
  if (next < 0 || next >= form.logicFlowSteps.length) return;
  const [item] = form.logicFlowSteps.splice(index, 1);
  form.logicFlowSteps.splice(next, 0, item);
}
function prevStepRefs(index: number): string[] {
  return ['{{input}}', ...form.logicFlowSteps.slice(0, index).map((s) => `{{steps.${s.id}.data}}`)];
}
function appendStepRef(step: LogicFlowStepUi, token: string) {
  if (step.kind === 'query_object') step.objectId = `${step.objectId || ''}${token}`;
  else if (step.kind === 'query_objects' || step.kind === 'query_metric') step.filtersText = `${step.filtersText || ''}${token}`;
  else if (step.kind === 'semantic_search') step.query = `${step.query || ''}${token}`;
  else if (step.kind === 'call_model') step.payloadText = `${step.payloadText || ''}${token}`;
  else if (step.kind === 'use_llm') step.prompt = `${step.prompt || ''}${token}`;
  else if (step.kind === 'return') step.outputText = `${step.outputText || ''}${token}`;
  else if (step.kind === 'branch') step.condLeft = token;
  else step.inputsText = `${step.inputsText || ''}${token}`;
}
let targetsSeq = 0;
watch(context, async () => {
  const c = captured(), seq = ++targetsSeq;
  targets.value = []; targetsError.value = ''; targetsLoading.value = true;
  try { const data = await functionTargets(c.options); if (c.current() && seq === targetsSeq) targets.value = data.items; }
  catch (e) { if (c.current() && seq === targetsSeq) targetsError.value = fail(e); }
  finally { if (c.current() && seq === targetsSeq) targetsLoading.value = false; }
}, { immediate: true });
function chooseTarget(value: string) { form.target = value; if (selectedTarget.value) { form.timeoutS = Math.min(form.timeoutS, selectedTarget.value.timeoutS); form.jobTimeoutS = Math.min(form.jobTimeoutS, selectedTarget.value.jobTimeoutS ?? 3600); } }
function sourceForm(source: ExtendedFunctionRow) {
  const hydratedSteps = hydrateFlowStepsFromRow(source);
  const llmCopy: ExtendedLlmFunctionSpec = source.llm
    ? (JSON.parse(JSON.stringify(source.llm)) as ExtendedLlmFunctionSpec)
    : blankLlmSpec();
  const effectiveModelKey = source.modelKey || source.llm?.modelKey || source.logicFlow?.modelKey || '';
  if (source.runtimeMode === 'llm' && effectiveModelKey && !llmCopy.modelKey) {
    llmCopy.modelKey = effectiveModelKey;
  }
  return {
    name: source.name, title: source.title, desc: source.desc, timeoutS: source.timeoutS, code: source.code,
    runtimeMode: (source.runtimeMode ?? 'local') as ExtendedRuntimeMode, jobTimeoutS: source.remote?.jobTimeoutS ?? 3600,
    target: source.remote ? `${source.remote.targetKey}@${source.remote.revision}` : '',
    llm: llmCopy,
    modelKey: effectiveModelKey,
    capabilityKind: (source.capabilityKind ?? 'compute') as FnCapabilityKind,
    executionProfile: source.executionProfile ?? undefined,
    boundObjectTypes: Array.isArray(source.boundObjectTypes) ? [...source.boundObjectTypes] : [],
    aiUsageHint: source.aiUsageHint ?? '',
    logicFlowSteps: hydratedSteps.length ? hydratedSteps.map((s, i) => payloadToFlowStepUi(s, i)) : blankFlowSteps(),
    inputDescriptions: source.inputs.map(param => ({ name: param.name, desc: param.desc })),
    outputDescription: source.output.desc,
    sampleIn: JSON.stringify(source.sampleIn, null, 2), sampleOut: JSON.stringify(source.sampleOut, null, 2) ?? 'null',
  };
}
function applyMetadataDraft(draft: Record<string, unknown>) {
  if (typeof draft.runtimeMode === 'string') form.runtimeMode = draft.runtimeMode as ExtendedRuntimeMode;
  if (draft.llm && typeof draft.llm === 'object') form.llm = JSON.parse(JSON.stringify(draft.llm)) as ExtendedLlmFunctionSpec;
  if (typeof draft.capabilityKind === 'string') form.capabilityKind = draft.capabilityKind as FnCapabilityKind;
  if (typeof draft.executionProfile === 'string') form.executionProfile = draft.executionProfile as FnExecutionProfile;
  if (Array.isArray(draft.boundObjectTypes)) form.boundObjectTypes = draft.boundObjectTypes.filter((x): x is string => typeof x === 'string');
  if (typeof draft.aiUsageHint === 'string') form.aiUsageHint = draft.aiUsageHint;
  if (typeof draft.modelKey === 'string') form.modelKey = draft.modelKey;
  if (Array.isArray(draft.logicSteps)) form.logicFlowSteps = (draft.logicSteps as LogicFlowStepPayload[]).map((s, i) => payloadToFlowStepUi(s, i));
  if (Array.isArray(draft.inputDescriptions)) {
    const descriptions = new Map(form.inputDescriptions.map(row => [row.name, row]));
    for (const row of draft.inputDescriptions as { name: string; desc: string }[]) descriptions.set(row.name, row);
    form.inputDescriptions = [...descriptions.values()];
  }
  for (const field of ['sampleIn', 'sampleOut'] as const) {
    if (Object.prototype.hasOwnProperty.call(draft, field)) form[field] = JSON.stringify(draft[field], null, 2);
  }
  if (typeof draft.outputDescription === 'string') form.outputDescription = draft.outputDescription;
}
const formInit = ref(''), formContext = ref(''), saving = ref(false), saveError = ref('');
const isNew = computed(() => q('form') === 'new');
const formOpen = computed(() => q('form') === 'edit' || isNew.value);
watch(formOpen, open => { if (open) formTab.value = 'basic'; });
watch(() => [form.code, form.runtimeMode], () => {
  if (!isNew.value || form.runtimeMode !== 'local') return;
  const name = functionCodeName(form.code);
  if (name) form.name = name;
});
const formDirty = computed(() => formOpen.value && JSON.stringify(form) !== formInit.value);
const guardUnsaved = useUnsavedGuard(() => formDirty.value || codeDirty.value);
const guard = (action: () => void) => guardUnsaved(() => { codeDraft.value = codeBase.value; action(); });
watch(() => JSON.stringify([context(), formOpen.value, isNew.value, isNew.value ? null : fn.value]), () => {
  if (!formOpen.value) return;
  if (formContext.value && formContext.value !== context() && formDirty.value) {
    saveError.value = '当前身份或本体已切换，输入已保留；请复制内容后重新打开表单。';
    return;
  }
  if (isNew.value) Object.assign(form, blankForm());
  else if (fn.value) {
    const source = fn.value;
    Object.assign(form, sourceForm(source));
  }
  formInit.value = JSON.stringify(form); formContext.value = context(); saveError.value = '';
}, { immediate: true });
let assistantRequestId = 0;
watch(context, () => { assistantRequestId++; }, { flush: 'sync' });
async function receiveAssistantDraft() {
  const proposal = consumeAssistantPrefill('function', currentApiContext().ontologyId ?? '');
  if (!proposal) return;
  const c = captured(), key = c.key, path = route.fullPath, formText = JSON.stringify(form), request = ++assistantRequestId;
  const current = () => request === assistantRequestId && c.current() && isAssistantPrefillCurrent(proposal) && !readonly.value && !saving.value;
  if (readonly.value || saving.value) { message.warning('当前为只读或正在保存，未载入 AI 建议'); return; }
  if (formDirty.value && !(await confirmDiscard())) { message.info('已保留当前输入，可从助手重新采用建议'); return; }
  if (!current() || path !== route.fullPath || formText !== JSON.stringify(form)) { message.info('当前上下文或输入已变化，未载入 AI 建议'); return; }
  if (proposal.edit) {
    const edit = proposal.edit;
    try {
      const fresh = await getExtendedFunction(edit.targetId, c.options);
      if (!current() || path !== route.fullPath || formText !== JSON.stringify(form) || activeId.value !== edit.targetId || fresh.lockVersion !== edit.lockVersion || fresh.version !== edit.version) { message.error('函数定义或上下文已变化，请重新生成建议'); return; }
      fn.value = fresh; detailContext.value = key;
      await setQuery({ ...(activeId.value ? { fn: activeId.value } : {}), mode: undefined, form: 'edit' }); await nextTick();
      if (!current() || activeId.value !== edit.targetId || q('form') !== 'edit') return;
      if (fresh.runtimeMode?.startsWith('remote_')) { message.warning('远程函数请在表单中选择获准目标及修订'); return; }
      Object.assign(form, sourceForm(fresh));
      formInit.value = JSON.stringify(form); formContext.value = key;
      for (const field of ['title', 'desc', 'code'] as const) if (typeof proposal.draft[field] === 'string') form[field] = proposal.draft[field] as string;
      if (typeof proposal.draft.timeoutS === 'number') form.timeoutS = proposal.draft.timeoutS;
      applyMetadataDraft(proposal.draft);
      message.info('已载入函数修改建议，请核对后保存');
    } catch (e) { if (current()) message.error(fail(e)); }
    return;
  }
  await setQuery({ form: 'new' });
  await nextTick();
  if (!current() || !isNew.value) return;
  Object.assign(form, blankForm());
  formInit.value = JSON.stringify(form); formContext.value = key;
  for (const field of ['name', 'title', 'desc', 'code'] as const) {
    if (typeof proposal.draft[field] === 'string') form[field] = proposal.draft[field] as string;
  }
  if (typeof proposal.draft.timeoutS === 'number') form.timeoutS = proposal.draft.timeoutS;
  applyMetadataDraft(proposal.draft);
  message.info('AI 建议已填入表单，请核对后保存');
}
function assistEdit() {
  if (!fn.value || fn.value.runtimeMode?.startsWith('remote_') || readonly.value || saving.value || detailContext.value !== context()) return;
  const f = fn.value;
  window.dispatchEvent(new CustomEvent('assistant-edit-function', { detail: { targetId: f.id, lockVersion: f.lockVersion, version: f.version, name: f.name, base: { title: f.title, desc: f.desc, timeoutS: f.timeoutS, code: f.code } } }));
}
onMounted(() => { window.addEventListener('assistant-prefill', receiveAssistantDraft); void receiveAssistantDraft(); });
onBeforeUnmount(() => window.removeEventListener('assistant-prefill', receiveAssistantDraft));
const closeForm = async () => { if (saving.value) return; if (formDirty.value && !(await confirmDiscard())) return; await setQuery({ form: undefined }); };
type Intent = { kind: 'save'; name: string; body: ExtendedFunctionSave; fresh: boolean; id?: string; formText: string };
const intent = ref<Intent>(), intentContext = ref('');
function currentIntent(value: Intent, key: string) { return alive && key === context() && value.formText === JSON.stringify(form) && (value.fresh || value.id === activeId.value); }
async function persist(value: Intent) {
  if (saving.value) return;
  if (readonly.value || !currentIntent(value, intentContext.value)) { saveError.value = '当前上下文或表单已变化，输入已保留；请重新打开表单后再保存。'; return; }
  const c = captured();
  saving.value = true; saveError.value = '';
  try {
    const result = value.fresh ? await createExtendedFunction({ ...value.body, name: value.name }, c.options)
      : await saveExtendedFunction(value.id!, value.body, c.options);
    if (!c.current() || !currentIntent(value, intentContext.value)) { saveError.value = '保存请求已返回，但上下文或输入已变化；请刷新核对结果，输入已保留。'; return; }
    if (result.status !== '已发布') throw new Error('函数未发布，请查看当前状态');
    invalidateStaticAfterWrite(result.ver);
    formInit.value = JSON.stringify(form);
    await setQuery({ fn: result.id, mode: undefined, form: undefined });
    message.success('函数已保存并生效');
    await Promise.all([loadList(), loadDetail()]);
  } catch (e) { saveError.value = fail(e); if (c.current()) message.error(saveError.value); }
  finally { saving.value = false; }
}
async function save() {
  if (saving.value) return;
  if (readonly.value || formContext.value !== context()) { saveError.value = '当前身份、本体或定义已变化，输入已保留；请重新打开表单后再保存。'; return; }
  if (!form.title.trim()) { formTab.value = 'basic'; message.warning('请填写函数名称'); return; }
  if (isNew.value) {
    if (form.runtimeMode === 'local') {
      const parsed = functionCodeName(form.code);
      if (parsed) form.name = parsed;
    }
    if (!form.name.trim()) form.name = createDefinitionCode('fn');
  }
  if (!form.name.trim() || (form.runtimeMode === 'local' ? !form.code.trim() : form.runtimeMode === 'llm' ? !form.code.trim() : form.runtimeMode === 'logic_flow' ? !form.logicFlowSteps.length : !selectedTarget.value)) {
    formTab.value = 'execution';
    message.warning(form.runtimeMode === 'local' ? '请填写函数代码' : form.runtimeMode === 'llm' ? '请填写 Prompt 模板' : form.runtimeMode === 'logic_flow' ? '请至少添加一个逻辑流步骤' : '请选择计算目标');
    return;
  }
  let metadata: Pick<ExtendedFunctionSave, 'inputDescriptions' | 'outputDescription' | 'sampleIn' | 'sampleOut'>;
  try {
    const descriptions = form.inputDescriptions;
    const sampleIn = JSON.parse(form.sampleIn);
    if (!Array.isArray(descriptions) || descriptions.some(row => !row || typeof row.name !== 'string' || !row.name.trim() || typeof row.desc !== 'string')) throw new Error('参数说明须填写参数名称和说明文本');
    if (new Set(descriptions.map(row => row.name)).size !== descriptions.length) throw new Error('参数说明的参数名不能重复');
    if (!sampleIn || Array.isArray(sampleIn) || typeof sampleIn !== 'object') throw new Error('示例输入须为 JSON 对象');
    const original = isNew.value ? {} : Object.fromEntries((fn.value?.inputs ?? []).map(param => [param.name, param.desc]));
    const remaining = new Set(descriptions.map(row => row.name));
    const cleared = Object.keys(original).filter(name => !remaining.has(name)).map(name => ({ name, desc: '' }));
    metadata = { inputDescriptions: [...descriptions.filter(row => original[row.name] !== row.desc), ...cleared], outputDescription: form.outputDescription, sampleIn, sampleOut: JSON.parse(form.sampleOut) };
  } catch (error) { formTab.value = 'metadata'; saveError.value = fail(error); return; }

  const isRemoteMode = form.runtimeMode === 'remote_http' || form.runtimeMode === 'remote_job';
  const isLogicMode = form.runtimeMode === 'logic_flow';
  const isLlmMode = form.runtimeMode === 'llm';

  let serializedSteps: LogicFlowStepPayload[] | undefined;
  let logicFlowPayload: { steps: LogicFlowStepPayload[]; modelKey?: string } | undefined;
  if (isLogicMode) {
    try {
      serializedSteps = form.logicFlowSteps.map((step, idx) => serializeFlowStep(step, idx));
      const trimmedMk = form.modelKey.trim();
      logicFlowPayload = {
        steps: serializedSteps,
        ...(trimmedMk ? { modelKey: trimmedMk } : {}),
      };
    } catch (error) {
      saveError.value = fail(error);
      message.error(saveError.value);
      return;
    }
  }

  let llmPayload: ExtendedLlmFunctionSpec | undefined;
  if (isLlmMode) {
    llmPayload = JSON.parse(JSON.stringify(form.llm)) as ExtendedLlmFunctionSpec;
    const trimmedMk = (llmPayload.modelKey || form.modelKey || '').trim();
    if (trimmedMk) llmPayload.modelKey = trimmedMk;
    else delete llmPayload.modelKey;
  }

  const effectiveModelKey = (isLlmMode ? (llmPayload?.modelKey || form.modelKey) : form.modelKey).trim();
  const bodyCode = isRemoteMode
    ? ''
    : isLogicMode
      ? JSON.stringify(logicFlowPayload, null, 2)
      : form.code;

  const value: Intent = {
    kind: 'save',
    name: form.name.trim(),
    fresh: isNew.value,
    id: fn.value?.id,
    body: {
      ...metadata,
      title: form.title.trim(),
      desc: form.desc,
      code: bodyCode,
      runtimeMode: form.runtimeMode,
      capabilityKind: form.capabilityKind || undefined,
      executionProfile: form.executionProfile || undefined,
      boundObjectTypes: [...form.boundObjectTypes],
      aiUsageHint: form.aiUsageHint.trim(),
      ...(effectiveModelKey ? { modelKey: effectiveModelKey } : {}),
      jobTimeoutS: form.runtimeMode === 'remote_job' ? form.jobTimeoutS : undefined,
      remote: isRemoteMode && selectedTarget.value ? { targetKey: selectedTarget.value.key, revision: selectedTarget.value.revision } : null,
      ...(isLlmMode && llmPayload ? { llm: llmPayload } : {}),
      ...(isLogicMode && serializedSteps && logicFlowPayload ? { logicSteps: serializedSteps, logicFlow: logicFlowPayload } : {}),
      timeoutS: form.timeoutS,
      lockVersion: isNew.value ? undefined : fn.value?.lockVersion,
    },
    formText: JSON.stringify(form),
  };
  intent.value = value; intentContext.value = context();
  await persist(value);
}
const codeDraft = ref('');
const codeBase = ref('');
watch(() => [fn.value?.id, fn.value?.lockVersion, fn.value?.code], () => {
  if (formOpen.value && formDirty.value) return;
  codeDraft.value = fn.value?.code ?? '';
  codeBase.value = codeDraft.value;
});
const codeDirty = computed(() => !!fn.value && !fn.value.runtimeMode?.startsWith('remote_') && codeDraft.value !== codeBase.value);
async function saveCode() {
  const currentFn = fn.value;
  if (!currentFn || saving.value || readonly.value || !codeDirty.value || currentFn.runtimeMode?.startsWith('remote_')) return;
  const mode = currentFn.runtimeMode ?? 'local';
  let logicExtra: Partial<ExtendedFunctionSave> = {};
  if (mode === 'logic_flow') {
    try {
      const parsed = JSON.parse(codeDraft.value);
      const steps = Array.isArray(parsed) ? parsed : Array.isArray(parsed?.steps) ? parsed.steps : null;
      if (!steps || !steps.length) throw new Error('Logic Flow JSON 须包含非空 steps 数组');
      const flowObj = Array.isArray(parsed) ? { steps } : { ...parsed, steps };
      logicExtra = { logicSteps: steps as LogicFlowStepPayload[], logicFlow: flowObj };
    } catch (e) {
      message.error(fail(e));
      return;
    }
  }
  const value: Intent = {
    kind: 'save',
    name: currentFn.name,
    fresh: false,
    id: currentFn.id,
    formText: JSON.stringify(form),
    body: {
      title: currentFn.title,
      desc: currentFn.desc,
      code: codeDraft.value,
      timeoutS: currentFn.timeoutS,
      runtimeMode: mode,
      capabilityKind: currentFn.capabilityKind ?? undefined,
      executionProfile: currentFn.executionProfile ?? undefined,
      boundObjectTypes: currentFn.boundObjectTypes ? [...currentFn.boundObjectTypes] : [],
      aiUsageHint: currentFn.aiUsageHint ?? '',
      ...(currentFn.modelKey ? { modelKey: currentFn.modelKey } : {}),
      remote: null,
      ...(mode === 'llm' ? { llm: currentFn.llm ?? null } : {}),
      ...logicExtra,
      lockVersion: currentFn.lockVersion,
      inputDescriptions: [],
      outputDescription: currentFn.output.desc,
      sampleIn: currentFn.sampleIn,
      sampleOut: currentFn.sampleOut,
    },
  };
  intent.value = value; intentContext.value = context();
  await persist(value);
}
watch(formOpen, (open) => { if (open && !isNew.value && codeDirty.value) form.code = codeDraft.value; });

const signature = computed(() => fn.value ? `def ${fn.value.name}(${fn.value.inputs.map(p => `${p.name}: ${p.type}`).join(', ')}) -> ${fn.value.output.type}` : '');
const inputColumns = fitColumns([{ title: '参数', dataIndex: 'name', width: 240, ellipsis: true }, { title: '类型', key: 'type', dataIndex: 'type', width: 200, ellipsis: true }, { title: '说明', dataIndex: 'desc', width: 400, ellipsis: true }]);
const contractColumns = fitColumns([{ title: '字段', dataIndex: 'name', width: 320, ellipsis: true }, { title: '类型', key: 'type', dataIndex: 'type', width: 180, ellipsis: true }, { title: '说明', dataIndex: 'desc', width: 340, ellipsis: true }]);
function contractRows(schema: FunctionSchema | undefined, prefix: string): { name: string; type: string; desc: string }[] {
  if (!schema) return [];
  const rows: { name: string; type: string; desc: string }[] = [{ name: prefix, type: schema.type, desc: schema.description ?? '' }];
  for (const [name, child] of Object.entries(schema.properties ?? {})) rows.push(...contractRows(child, `${prefix}.${name}${schema.required?.includes(name) ? ' *' : ''}`));
  if (schema.items) rows.push(...contractRows(schema.items, `${prefix}[]`));
  return rows;
}
const displayedSchema = computed(() => {
  const contract = fn.value?.runtimeMode === 'llm' ? fn.value?.llm : fn.value?.remote;
  return contractRows(schemaSide.value === 'input' ? contract?.inputSchema : contract?.outputSchema, schemaSide.value);
});

const statusTone = (s?: string) => (s === '已发布' ? 'normal' : s === '草稿' ? 'draft' : 'warning');
const shownStatus = computed(() => fn.value?.status || '已发布');
const activeInputSchema = computed(() => (isLlm.value ? fn.value?.llm?.inputSchema : fn.value?.remote?.inputSchema));
const customCatalogRow = (record: ExtendedFunctionRow) => ({
  onClick: () => pickFn(record.id),
  class: 'fn-click-row',
});
const refRowKey = (row: { kind: string; name: string }) => `${row.kind}:${row.name}`;
const refColumns = [{ title: '类型', dataIndex: 'kind', width: '25%', ellipsis: true }, { title: '名称', dataIndex: 'name', ellipsis: true }];

const catalogColumns = [
  { title: '函数名称', key: 'title', width: 200, ellipsis: true },
  { title: '执行方式', key: 'mode', width: 130 },
  { title: '返回类型', key: 'output', width: 130, ellipsis: true },
  { title: '负责人', key: 'owner', width: 110, ellipsis: true },
  { title: '更新时间', key: 'updatedAt', width: 160, ellipsis: true },
  { title: '备注', key: 'desc', ellipsis: true },
  { title: '状态', key: 'status', width: 110 },
];

const switcherItems = computed<EntitySwitcherItem[]>(() => items.value.map((row) => ({
  id: row.id,
  name: row.title || row.name,
  group: runtimeLabel(row.runtimeMode),
  countText: row.inputs?.length ? `${row.inputs.length} 参数` : undefined,
  statusText: row.status || '已发布',
  statusTone: statusTone(row.status),
})));

// ---------- Evals（批量评测 & k-LLM A/B 对比） ----------
const evalCases = ref<FnEvalCase[]>([]);
const evalRuns = ref<FnEvalRun[]>([]);
const evalLoading = shallowRef(false);
const evalRunning = shallowRef(false);
const evalError = shallowRef('');
const evalModelKeys = ref<string[]>([]);
const evalSelectedCaseIds = ref<number[]>([]);
const evalActiveRunIds = ref<number[]>([]);
const evalCaseModalOpen = shallowRef(false);
const evalCaseSaving = shallowRef(false);
const evalCaseForm = reactive({
  name: '',
  inputText: '{}',
  expectedText: '{}',
  matchMode: 'subset' as EvalAssertionKind,
  tolerance: 0.05,
  toleranceField: '',
  requiredKeysText: '',
  rubric: '',
  passThreshold: 0.7,
  judgeModelKey: '',
  tagsText: '',
});

const EVAL_MATCH_OPTIONS: { value: EvalAssertionKind; label: string }[] = [
  { value: 'exact', label: '精确相等 (exact)' },
  { value: 'subset', label: '字段子集匹配 (subset)' },
  { value: 'numeric_tolerance', label: '数值容限 (numeric_tolerance)' },
  { value: 'required_keys', label: '必填字段齐全 (required_keys)' },
  { value: 'non_null', label: '非空校验 (non_null)' },
  { value: 'llm_judge', label: '大模型裁判 (llm_judge)' },
];

let evalSeq = 0;
async function loadEvals() {
  const id = fn.value?.id;
  if (!id || tab.value !== 'evals') return;
  const c = captured(), seq = ++evalSeq;
  evalLoading.value = true;
  evalError.value = '';
  try {
    const [casesRes, runsRes] = await Promise.all([
      listFnEvalCases(id, c.options),
      listFnEvalRuns(id, 20, c.options),
    ]);
    if (!c.current() || seq !== evalSeq || id !== fn.value?.id) return;
    evalCases.value = casesRes.items;
    evalRuns.value = runsRes.items;
    if (!evalActiveRunIds.value.length && runsRes.items.length) {
      evalActiveRunIds.value = runsRes.items.slice(0, Math.min(2, runsRes.items.length)).map((r) => r.id);
    }
  } catch (e) {
    if (c.current() && seq === evalSeq) evalError.value = fail(e);
  } finally {
    if (c.current() && seq === evalSeq) evalLoading.value = false;
  }
}

watch(() => [fn.value?.id, tab.value, context()], () => {
  evalActiveRunIds.value = [];
  evalSelectedCaseIds.value = [];
  void loadEvals();
});

function openAddEvalCase() {
  evalCaseForm.name = `用例 ${evalCases.value.length + 1}`;
  evalCaseForm.inputText = JSON.stringify(fn.value?.sampleIn ?? {}, null, 2);
  evalCaseForm.expectedText = JSON.stringify(fn.value?.sampleOut ?? {}, null, 2);
  evalCaseForm.matchMode = 'subset';
  evalCaseForm.tolerance = 0.05;
  evalCaseForm.toleranceField = '';
  evalCaseForm.requiredKeysText = '';
  evalCaseForm.rubric = '';
  evalCaseForm.passThreshold = 0.7;
  evalCaseForm.judgeModelKey = '';
  evalCaseForm.tagsText = '';
  evalCaseModalOpen.value = true;
}

async function submitEvalCase() {
  const id = fn.value?.id;
  if (!id || evalCaseSaving.value || readonly.value) return;
  if (!evalCaseForm.name.trim()) {
    message.warning('请填写评测用例名称');
    return;
  }
  let parsedInput: Record<string, unknown>;
  let parsedExpected: unknown = null;
  try {
    const rawIn = JSON.parse(evalCaseForm.inputText);
    if (!rawIn || typeof rawIn !== 'object' || Array.isArray(rawIn)) throw new Error();
    parsedInput = rawIn as Record<string, unknown>;
  } catch {
    message.error('输入 JSON 须为对象');
    return;
  }
  if (evalCaseForm.expectedText.trim()) {
    try {
      parsedExpected = JSON.parse(evalCaseForm.expectedText);
    } catch {
      message.error('预期输出须为合法 JSON');
      return;
    }
  }
  const assertionRule: Record<string, unknown> = { kind: evalCaseForm.matchMode };
  if (evalCaseForm.matchMode === 'numeric_tolerance') {
    assertionRule.tolerance = evalCaseForm.tolerance;
    if (evalCaseForm.toleranceField.trim()) assertionRule.field = evalCaseForm.toleranceField.trim();
  } else if (evalCaseForm.matchMode === 'required_keys') {
    assertionRule.keys = evalCaseForm.requiredKeysText.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean);
  } else if (evalCaseForm.matchMode === 'llm_judge') {
    if (evalCaseForm.rubric.trim()) assertionRule.rubric = evalCaseForm.rubric.trim();
    assertionRule.passThreshold = Math.max(0, Math.min(1, Number(evalCaseForm.passThreshold ?? 0.7)));
    if (evalCaseForm.judgeModelKey.trim()) assertionRule.judgeModelKey = evalCaseForm.judgeModelKey.trim();
  }
  const tags = evalCaseForm.tagsText.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean);
  const c = captured();
  evalCaseSaving.value = true;
  try {
    await createFnEvalCase(
      id,
      { name: evalCaseForm.name.trim(), input: parsedInput, expected: parsedExpected, assertionRule, tags },
      c.options,
    );
    evalCaseModalOpen.value = false;
    message.success('评测用例已添加');
    await loadEvals();
  } catch (e) {
    message.error(fail(e));
  } finally {
    evalCaseSaving.value = false;
  }
}

async function removeEvalCase(caseId: number) {
  const id = fn.value?.id;
  if (!id || readonly.value) return;
  const c = captured();
  try {
    await deleteFnEvalCase(id, caseId, c.options);
    evalSelectedCaseIds.value = evalSelectedCaseIds.value.filter((x) => x !== caseId);
    message.success('评测用例已删除');
    await loadEvals();
  } catch (e) {
    message.error(fail(e));
  }
}

async function runBatchEval() {
  const id = fn.value?.id;
  if (!id || evalRunning.value || readonly.value) return;
  if (!evalCases.value.length) {
    message.warning('请先添加至少一条评测用例');
    return;
  }
  const c = captured();
  evalRunning.value = true;
  evalError.value = '';
  try {
    const res = await runFnEval(
      id,
      {
        caseIds: evalSelectedCaseIds.value.length ? evalSelectedCaseIds.value : undefined,
        modelKeys: evalModelKeys.value.slice(0, 4),
      },
      c.options,
    );
    if (!c.current() || id !== fn.value?.id) return;
    evalActiveRunIds.value = res.runs.map((r) => r.id);
    message.success(`已完成 ${res.runs.length} 组模型评测`);
    await loadEvals();
  } catch (e) {
    if (c.current()) evalError.value = fail(e);
  } finally {
    if (c.current()) evalRunning.value = false;
  }
}

const comparedEvalRuns = computed(() =>
  evalRuns.value.filter((r) => evalActiveRunIds.value.includes(r.id)),
);

const evalAvgLatency = (run: FnEvalRun) => {
  if (!run.results.length) return 0;
  return Math.round(run.results.reduce((acc, item) => acc + (item.latencyMs || 0), 0) / run.results.length);
};

const evalSideBySideRows = computed(() => {
  const runs = comparedEvalRuns.value;
  if (!runs.length) return [];
  const caseMap = new Map(evalCases.value.map((c) => [c.id, c]));
  const ids = new Set<number>();
  for (const r of runs) for (const item of r.results) ids.add(item.caseId);
  return [...ids].map((caseId) => {
    const baseCase = caseMap.get(caseId);
    const firstHit = runs.flatMap((r) => r.results).find((item) => item.caseId === caseId);
    return {
      caseId,
      caseName: baseCase?.name ?? firstHit?.caseName ?? `#${caseId}`,
      expected: baseCase?.expected,
      byRun: Object.fromEntries(runs.map((r) => [r.id, r.results.find((item) => item.caseId === caseId) ?? null])),
    };
  });
});

const detailTabs = computed<DetailTab[]>(() => [
  { key: 'def', label: '定义' },
  { key: 'io', label: '输入输出' },
  { key: 'evals', label: '批量评测', count: evalCases.value.length || undefined },
  { key: 'references', label: '引用', count: fn.value?.usedBy.length || undefined },
]);

const invImportModalOpen = shallowRef(false);
const invImportLoading = shallowRef(false);
const invImportSaving = shallowRef(false);
const invImportList = ref<FunctionInvocation[]>([]);
const invImportSelectedId = shallowRef('');
const invImportName = shallowRef('');
const invImportMatchMode = shallowRef<EvalAssertionKind>('subset');
const invImportInputText = shallowRef('');
const invImportExpectedText = shallowRef('');
const invImportRubric = shallowRef('');
const invImportThreshold = shallowRef(0.7);
const invImportJudgeModelKey = shallowRef('');
const invImportTags = shallowRef('');
const quickEvalSaving = shallowRef(false);

async function openImportFromInvocation() {
  const id = fn.value?.id;
  if (!id || readonly.value) return;
  invImportModalOpen.value = true;
  invImportLoading.value = true;
  invImportList.value = [];
  invImportSelectedId.value = '';
  invImportName.value = '';
  invImportMatchMode.value = 'subset';
  invImportInputText.value = '';
  invImportExpectedText.value = '';
  invImportRubric.value = '';
  invImportThreshold.value = 0.7;
  invImportJudgeModelKey.value = '';
  invImportTags.value = 'from-invocation';
  const c = captured();
  try {
    const res = await functionInvocations(id, { page: 1, size: 25, status: 'succeeded' }, c.options);
    if (!c.current() || id !== fn.value?.id) return;
    invImportList.value = res.items;
    if (res.items[0]) {
      invImportSelectedId.value = res.items[0].invocationId || res.items[0].id;
      invImportName.value = `调用样本 ${res.items[0].startedAt || res.items[0].invocationId}`;
    }
  } catch (e) {
    if (c.current()) message.error(fail(e));
  } finally {
    if (c.current()) invImportLoading.value = false;
  }
}

function selectInvocationForImport(inv: FunctionInvocation) {
  invImportSelectedId.value = inv.invocationId || inv.id;
  invImportName.value = `调用样本 ${inv.startedAt || inv.invocationId}`;
}

async function submitImportFromInvocation() {
  const id = fn.value?.id;
  if (!id || !invImportSelectedId.value || invImportSaving.value || readonly.value) return;
  let overrideInput: Record<string, unknown> | undefined;
  let overrideExpected: unknown;
  let hasExpectedOverride = false;
  if (invImportInputText.value.trim()) {
    try {
      const parsed = JSON.parse(invImportInputText.value);
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error();
      overrideInput = parsed as Record<string, unknown>;
    } catch {
      message.error('覆盖输入 JSON 须为对象');
      return;
    }
  }
  if (invImportExpectedText.value.trim()) {
    try {
      overrideExpected = JSON.parse(invImportExpectedText.value);
      hasExpectedOverride = true;
    } catch {
      message.error('覆盖预期输出须为合法 JSON');
      return;
    }
  }
  const assertionRule: Record<string, unknown> = { kind: invImportMatchMode.value };
  if (invImportMatchMode.value === 'llm_judge') {
    if (invImportRubric.value.trim()) assertionRule.rubric = invImportRubric.value.trim();
    assertionRule.passThreshold = Math.max(0, Math.min(1, Number(invImportThreshold.value ?? 0.7)));
    if (invImportJudgeModelKey.value.trim()) assertionRule.judgeModelKey = invImportJudgeModelKey.value.trim();
  }
  const c = captured();
  invImportSaving.value = true;
  try {
    const tags = invImportTags.value.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean);
    await createFnEvalCaseFromInvocation(
      id,
      invImportSelectedId.value,
      {
        name: invImportName.value.trim() || undefined,
        ...(overrideInput ? { input: overrideInput } : {}),
        ...(hasExpectedOverride ? { expected: overrideExpected } : {}),
        assertionRule,
        tags,
      },
      c.options,
    );
    invImportModalOpen.value = false;
    message.success('已从历史调用保存为评测用例');
    await loadEvals();
  } catch (e) {
    message.error(fail(e));
  } finally {
    invImportSaving.value = false;
  }
}

async function saveCurrentTestAsEvalCase() {
  const id = fn.value?.id;
  const invId = testOut.value?.invocationId;
  if (!id || !invId || quickEvalSaving.value || readonly.value) return;
  const c = captured();
  quickEvalSaving.value = true;
  try {
    const expected = testOut.value?.output;
    const kind: EvalAssertionKind =
      expected === null || expected === undefined
        ? 'non_null'
        : typeof expected === 'object' && !Array.isArray(expected)
          ? 'subset'
          : 'exact';
    await createFnEvalCaseFromInvocation(
      id,
      invId,
      {
        name: `调试样本 ${testOut.value?.at || invId}`,
        ...(lastTestInput.value ? { input: lastTestInput.value } : {}),
        ...(expected !== undefined ? { expected } : {}),
        assertionRule: { kind },
        tags: ['debug'],
      },
      c.options,
    );
    message.success('已将本次运行保存为评测用例');
    if (tab.value === 'evals') await loadEvals();
  } catch (e) {
    message.error(fail(e));
  } finally {
    quickEvalSaving.value = false;
  }
}

const headerFacts = computed(() => {
  if (!fn.value) return [];
  return [
    ['执行方式', runtimeLabel(fn.value.runtimeMode)],
    ['能力类别', capabilityLabel(fn.value.capabilityKind)],
    ...(fn.value.executionProfile ? [['执行档位', executionProfileLabel(fn.value.executionProfile)]] : []),
    ...(fnEffectiveModelKey.value ? [['绑定模型', fnEffectiveModelKey.value]] : []),
    ['请求超时', `${fn.value.timeoutS} 秒`],
    ['近 7 天调用', `${fn.value.calls7dIncomplete ? '至少 ' : ''}${fn.value.calls7d} 次`],
    ['平均耗时', fn.value.avgMs ? `${fn.value.avgMs} ms` : '—'],
  ];
});

const pickFn = (id: string) => guard(() => pushQuery({ fn: id, mode: undefined, form: undefined, tab: undefined, sub: undefined, job: undefined, dview: undefined }));
const toCatalog = () => guard(() => pushQuery({ fn: undefined, mode: 'list', sub: undefined, tab: undefined, form: undefined, job: undefined, dview: undefined }));
const closeDebugSub = () => guard(() => pushQuery({ sub: undefined, tab: undefined, job: undefined, dview: undefined }));
const openDebugSub = (mode: 'debug' | 'jobs' = 'debug') => pushQuery({ ...(activeId.value ? { fn: activeId.value } : {}), mode: undefined, sub: 'debug', tab: undefined, dview: mode === 'jobs' ? 'jobs' : undefined });

void loadDetail();
const deletion = useDefinitionDelete('function', {
  target: () => fn.value ? { id: fn.value.id, name: fn.value.title || fn.value.name } : undefined,
  enabled: () => !readonly.value && !saving.value && !running.value && !formOpen.value,
  context,
  afterDelete: async (id, current) => {
    ++detailSeq;
    fn.value = undefined; detailError.value = '';
    if (firstId.value === id) firstId.value = '';
    items.value = items.value.filter(item => item.id !== id);
    await setQuery({ fn: undefined, sub: undefined, form: undefined, dview: undefined });
    if (current()) await loadList();
  },
});

const moreMenuItems = computed<ActionMenuItem[]>(() => [
  ...(!remote.value ? [{ key: 'assist', label: 'AI 辅助修改', disabled: readonly.value || saving.value || fn.value?.status !== '已发布', tip: reason.value }] : []),
  ...(fn.value?.runtimeMode === 'remote_job' ? [{ key: 'jobs', label: '异步任务列表' }] : []),
  { key: 'delete', label: '删除函数', danger: true, disabled: !deletion.allowed.value || deletion.busy.value, tip: reason.value },
]);

function onMoreSelect(key: string) {
  if (key === 'assist') { assistEdit(); return; }
  if (key === 'jobs') { void openDebugSub('jobs'); return; }
  if (key === 'delete') deletion.run();
}

useAssistantCurrentDefinition('function', () => fn.value?.id ?? '', () => readonly.value || formOpen.value || saving.value);
</script>

<template>
  <Teleport v-if="extraMounted && !debugSubOpen" to="#page-extra">
    <a-button v-if="!listMode && activeId" @click="toCatalog">
      <template #icon><UnorderedListOutlined /></template>
      全部函数 ({{ total }})
    </a-button>
  </Teleport>

  <!-- 宽档居中弹窗：新建 / 编辑函数 -->
  <FormModal :open="formOpen" size="wide" :title="isNew ? '新建函数' : `编辑函数 · ${fn?.title || fn?.name || ''}`"
    :dirty="formDirty" :saving="saving"
    :can-save="!readonly && formDirty && (isNew || !!fn)" :readonly="readonly"
    @back="closeForm" @cancel="closeForm" @save="save">
    <div class="fn-sub-wrap">
      <a-alert v-if="saveError" type="error" :message="saveError" show-icon class="fn-form-error" />

      <a-form layout="vertical" :model="form" class="fn-form">
        <!-- 基本信息 -->
        <section class="fn-sub-section">
          <h3 class="fn-h3">基本信息</h3>
          <div class="fn-form-grid">
            <a-form-item label="名称" required><a-input v-model:value="form.title" aria-label="函数名称" :disabled="saving" :maxlength="128" placeholder="输入函数的业务名称" /></a-form-item>
            <a-form-item label="执行模式">
              <a-select
                v-model:value="form.runtimeMode"
                aria-label="执行模式"
                :disabled="saving"
                :options="[
                  { value: 'local', label: 'Python 本体函数 (python)' },
                  { value: 'llm', label: '模型封装函数 (llm)' },
                  { value: 'logic_flow', label: 'AI 逻辑流 (logic_flow)' },
                  { value: 'remote_http', label: '远程同步服务 (remote)' },
                  { value: 'remote_job', label: '远程异步任务 (remote_job)' },
                ]"
                @change="changeMode"
              />
            </a-form-item>
            <a-form-item label="能力类别">
              <a-select v-model:value="form.capabilityKind" :disabled="saving" :options="CAPABILITY_OPTIONS" />
            </a-form-item>
            <a-form-item label="执行档位">
              <a-select v-model:value="form.executionProfile" allow-clear :disabled="saving" :options="EXECUTION_PROFILE_OPTIONS" placeholder="自动推断" />
            </a-form-item>
            <a-form-item label="绑定对象类型">
              <a-select
                v-model:value="form.boundObjectTypes"
                mode="multiple"
                allow-clear
                show-search
                option-filter-prop="label"
                :disabled="saving"
                :options="objectTypeOptions"
                placeholder="选择关联对象类型"
              />
            </a-form-item>
            <a-form-item label="AI 调用提示">
              <a-input v-model:value="form.aiUsageHint" :disabled="saving" :maxlength="500" placeholder="说明智能助手在何种场景选用该函数" />
            </a-form-item>
            <a-form-item label="说明" class="fn-form-wide"><a-textarea v-model:value="form.desc" aria-label="函数说明" :disabled="saving" :rows="2" placeholder="说明函数的用途" /></a-form-item>
          </div>
        </section>

        <!-- 计算配置 -->
        <section class="fn-sub-section">
          <h3 class="fn-h3">计算配置</h3>
          <div class="fn-form-grid">
            <a-form-item label="单次请求超时（秒）"><a-input-number v-model:value="form.timeoutS" aria-label="单次请求超时" :disabled="saving" :min="1" :max="form.runtimeMode === 'remote_http' || form.runtimeMode === 'remote_job' ? selectedTarget?.timeoutS ?? 60 : 60" /></a-form-item>
            <a-form-item v-if="form.runtimeMode === 'remote_job'" label="任务期限（秒）" required><a-input-number v-model:value="form.jobTimeoutS" aria-label="任务期限" :disabled="saving" :min="1" :max="selectedTarget?.jobTimeoutS ?? 3600" :precision="0" /></a-form-item>
            <a-form-item v-if="form.runtimeMode === 'logic_flow'" label="默认模型端点">
              <a-select
                v-model:value="form.modelKey"
                allow-clear
                show-search
                option-filter-prop="label"
                :disabled="saving"
                :options="modelHubSelectOptions"
                placeholder="留空走默认模型路由"
              />
            </a-form-item>
          </div>
          <template v-if="form.runtimeMode === 'remote_http' || form.runtimeMode === 'remote_job'">
            <a-alert v-if="targetsError" type="error" :message="targetsError" show-icon />
            <a-alert v-else-if="!availableTargets.length && !targetsLoading" type="info" message="暂无可用远程计算目标，请先配置计算服务。" show-icon />
            <a-form-item label="计算目标" required><a-select :value="form.target || undefined" aria-label="计算目标" :disabled="saving" :loading="targetsLoading" :options="availableTargets.map(target => ({ value: `${target.key}@${target.revision}`, label: `${target.label} · ${target.revision}${target.resourceLabels?.length ? ' · ' + target.resourceLabels.join(' / ') : ''}` }))" @change="chooseTarget" /></a-form-item>
            <template v-if="selectedTarget">
              <Disclosure title="输入结构"><a-table size="small" row-key="name" :pagination="false" :columns="contractColumns" :data-source="contractRows(selectedTarget.inputSchema, 'input')" /></Disclosure>
              <Disclosure title="输出结构"><a-table size="small" row-key="name" :pagination="false" :columns="contractColumns" :data-source="contractRows(selectedTarget.outputSchema, 'output')" /></Disclosure>
            </template>
          </template>
          <FunctionLlmEditor v-else-if="form.runtimeMode === 'llm'" v-model:spec="form.llm" v-model:prompt="form.code" :disabled="saving" />
          <div v-else-if="form.runtimeMode === 'logic_flow'" class="fn-flow-editor">
            <div class="fn-sub-head">
              <span class="fw-600 c-1">逻辑流步骤编排 ({{ form.logicFlowSteps.length }}/16)</span>
              <a-button size="small" :disabled="saving || form.logicFlowSteps.length >= 16" @click="addFlowStep">
                <template #icon><PlusOutlined /></template>
                添加步骤
              </a-button>
            </div>
            <div v-for="(step, idx) in form.logicFlowSteps" :key="`${idx}-${step.id}`" class="fn-flow-card">
              <div class="fn-flow-head">
                <span class="fn-step-badge num">{{ idx + 1 }}</span>
                <a-input v-model:value="step.id" :disabled="saving" class="fn-step-id num" placeholder="步骤 ID" />
                <a-input v-model:value="step.name" :disabled="saving" class="fn-step-name" placeholder="步骤标题" />
                <a-select v-model:value="step.kind" :disabled="saving" :options="FLOW_STEP_KIND_OPTIONS" class="fn-step-kind" />
                <a-space :size="4">
                  <a-button size="small" :disabled="saving || idx === 0" @click="moveFlowStep(idx, -1)"><ArrowUpOutlined /></a-button>
                  <a-button size="small" :disabled="saving || idx === form.logicFlowSteps.length - 1" @click="moveFlowStep(idx, 1)"><ArrowDownOutlined /></a-button>
                  <a-button size="small" danger :disabled="saving || form.logicFlowSteps.length <= 1" @click="removeFlowStep(idx)"><DeleteOutlined /></a-button>
                </a-space>
              </div>
              <div class="fn-flow-vars">
                <span class="t-12 c-3">引用变量：</span>
                <button
                  v-for="refTok in prevStepRefs(idx)"
                  :key="refTok"
                  type="button"
                  class="fn-var-chip num"
                  :disabled="saving"
                  @click="appendStepRef(step, refTok)"
                >
                  {{ refTok }}
                </button>
              </div>
              <div class="fn-flow-body">
                <template v-if="step.kind === 'query_object'">
                  <div class="fn-form-grid">
                    <a-form-item label="对象类型" required><a-select v-model:value="step.objectType" :disabled="saving" show-search option-filter-prop="label" :options="objectTypeOptions" placeholder="选择对象类型" /></a-form-item>
                    <a-form-item label="对象主键" required><a-input v-model:value="step.objectId" :disabled="saving" class="num" placeholder="如 {{input.objectId}}" /></a-form-item>
                    <a-form-item label="失败策略"><a-select v-model:value="step.onFailure" :disabled="saving" :options="[{ value: 'fail', label: '中止流程' }, { value: 'continue', label: '降级继续' }]" /></a-form-item>
                  </div>
                </template>
                <template v-else-if="step.kind === 'query_objects'">
                  <div class="fn-form-grid">
                    <a-form-item label="对象类型" required><a-select v-model:value="step.objectType" :disabled="saving" show-search option-filter-prop="label" :options="objectTypeOptions" placeholder="选择对象类型" /></a-form-item>
                    <a-form-item label="条数上限"><a-input-number v-model:value="step.limit" :disabled="saving" :min="1" :max="200" /></a-form-item>
                    <a-form-item label="筛选条件 (JSON)"><a-input v-model:value="step.filtersText" :disabled="saving" class="num" placeholder='如 {"status": "异常"}' /></a-form-item>
                    <a-form-item label="失败策略"><a-select v-model:value="step.onFailure" :disabled="saving" :options="[{ value: 'fail', label: '中止流程' }, { value: 'continue', label: '降级继续' }]" /></a-form-item>
                  </div>
                </template>
                <template v-else-if="step.kind === 'query_metric'">
                  <div class="fn-form-grid">
                    <a-form-item label="指标编码" required><a-input v-model:value="step.metricCode" :disabled="saving" class="num" placeholder="如 MET-001" /></a-form-item>
                    <a-form-item label="失败策略"><a-select v-model:value="step.onFailure" :disabled="saving" :options="[{ value: 'fail', label: '中止流程' }, { value: 'continue', label: '降级继续' }]" /></a-form-item>
                    <a-form-item label="维度筛选 (JSON)" class="fn-form-wide"><a-input v-model:value="step.filtersText" :disabled="saving" class="num" placeholder='如 {"plant": "{{input.plant}}"}' /></a-form-item>
                  </div>
                </template>
                <template v-else-if="step.kind === 'semantic_search'">
                  <div class="fn-form-grid">
                    <a-form-item label="向量命名空间"><a-input v-model:value="step.namespace" :disabled="saving" class="num" placeholder="objects" /></a-form-item>
                    <a-form-item label="TopK"><a-input-number v-model:value="step.topK" :disabled="saving" :min="1" :max="50" /></a-form-item>
                    <a-form-item label="检索文本" required><a-input v-model:value="step.query" :disabled="saving" placeholder="支持 {{input.query}} 变量" /></a-form-item>
                    <a-form-item label="Embedding 模型"><a-select v-model:value="step.embeddingModelKey" allow-clear show-search option-filter-prop="label" :disabled="saving" :options="embeddingModelOptions" placeholder="默认 slot:embedding" /></a-form-item>
                  </div>
                </template>
                <template v-else-if="step.kind === 'fetch_connector'">
                  <div class="fn-form-grid">
                    <a-form-item label="外部连接器操作" required>
                      <a-select
                        :value="connectorRefValue(step)"
                        show-search
                        allow-clear
                        option-filter-prop="label"
                        :disabled="saving"
                        :options="connectorOpOptions"
                        placeholder="选择已注册 fetch/probe 操作"
                        @change="setStepConnectorRef(step, $event)"
                      />
                    </a-form-item>
                    <a-form-item label="失败策略"><a-select v-model:value="step.onFailure" :disabled="saving" :options="[{ value: 'continue', label: '降级为空继续' }, { value: 'fail', label: '中止流程' }]" /></a-form-item>
                    <a-form-item label="系统编码 (systemCode)"><a-input v-model:value="step.systemCode" :disabled="saving" class="num" placeholder="sysCode" /></a-form-item>
                    <a-form-item label="操作编码 (operationCode)"><a-input v-model:value="step.operationCode" :disabled="saving" class="num" placeholder="opCode" /></a-form-item>
                    <a-form-item label="请求入参模板 (JSON)" class="fn-form-wide"><a-input v-model:value="step.inputsText" :disabled="saving" class="num" placeholder='{"id": "{{input.id}}"}' /></a-form-item>
                  </div>
                </template>
                <template v-else-if="step.kind === 'call_model'">
                  <div class="fn-form-grid">
                    <a-form-item label="模型端点 (modelKey)"><a-select v-model:value="step.modelKey" allow-clear show-search option-filter-prop="label" :disabled="saving" :options="modelHubSelectOptions" placeholder="留空使用函数默认模型" /></a-form-item>
                    <a-form-item label="失败策略"><a-select v-model:value="step.onFailure" :disabled="saving" :options="[{ value: 'fail', label: '中止流程' }, { value: 'continue', label: '降级继续' }]" /></a-form-item>
                    <a-form-item label="输入载荷模板 (JSON)" class="fn-form-wide"><a-textarea v-model:value="step.payloadText" :disabled="saving" :rows="2" class="num" /></a-form-item>
                  </div>
                </template>
                <template v-else-if="step.kind === 'call_function'">
                  <div class="fn-form-grid">
                    <a-form-item label="目标函数" required><a-select v-model:value="step.functionCode" show-search option-filter-prop="label" :disabled="saving" :options="items.filter(x => x.id !== fn?.id).map(x => ({ value: x.id, label: `${x.title || x.name} (${x.id})` }))" placeholder="选择已发布函数" /></a-form-item>
                    <a-form-item label="失败策略"><a-select v-model:value="step.onFailure" :disabled="saving" :options="[{ value: 'fail', label: '中止流程' }, { value: 'continue', label: '降级继续' }]" /></a-form-item>
                    <a-form-item label="入参模板 (JSON)" class="fn-form-wide"><a-input v-model:value="step.inputsText" :disabled="saving" class="num" placeholder='{"id": "{{input.id}}"}' /></a-form-item>
                  </div>
                </template>
                <template v-else-if="step.kind === 'use_llm'">
                  <div class="fn-form-grid">
                    <a-form-item label="模型端点 (modelKey)"><a-select v-model:value="step.modelKey" allow-clear show-search option-filter-prop="label" :disabled="saving" :options="modelHubSelectOptions" placeholder="默认 slot:qa" /></a-form-item>
                    <a-form-item label="采样温度"><a-input-number v-model:value="step.temperature" :disabled="saving" :min="0" :max="1" :step="0.1" /></a-form-item>
                    <a-form-item label="JSON 结构化输出">
                      <span class="switch-field"><a-switch v-model:checked="step.jsonMode" :disabled="saving" /><span>{{ step.jsonMode ? '强制 JSON' : '自由文本' }}</span></span>
                    </a-form-item>
                    <a-form-item label="失败策略"><a-select v-model:value="step.onFailure" :disabled="saving" :options="[{ value: 'fail', label: '中止流程' }, { value: 'continue', label: '降级继续' }]" /></a-form-item>
                    <a-form-item label="系统提示词 (systemPrompt)" class="fn-form-wide"><a-input v-model:value="step.systemPrompt" :disabled="saving" placeholder="可选系统角色约束" /></a-form-item>
                    <a-form-item label="用户提示词 (prompt)" required class="fn-form-wide"><a-textarea v-model:value="step.prompt" :disabled="saving" :rows="3" placeholder="支持 {{input.*}} 与 {{steps.step_1.data}}" /></a-form-item>
                  </div>
                </template>
                <template v-else-if="step.kind === 'branch'">
                  <div class="fn-cond-grid">
                    <a-input v-model:value="step.condLeft" :disabled="saving" class="num" placeholder="左值如 {{steps.step_1.count}}" />
                    <a-select v-model:value="step.condOp" :disabled="saving" :options="FLOW_COND_OP_OPTIONS" />
                    <a-input v-model:value="step.condRight" :disabled="saving || step.condOp === 'is_null' || step.condOp === 'not_null'" class="num" placeholder="右值如 0" />
                    <a-auto-complete
                      v-model:value="step.thenStep"
                      :disabled="saving"
                      class="num"
                      :options="[...form.logicFlowSteps.filter(s => s.id !== step.id).map(s => ({ value: s.id })), { value: '__end__' }]"
                      placeholder="为真跳转步骤 ID"
                    />
                    <a-auto-complete
                      v-model:value="step.elseStep"
                      :disabled="saving"
                      class="num"
                      :options="[...form.logicFlowSteps.filter(s => s.id !== step.id).map(s => ({ value: s.id })), { value: '__end__' }]"
                      placeholder="为假跳转 / __end__"
                    />
                  </div>
                </template>
                <template v-else>
                  <a-form-item label="最终输出模板 (JSON 或变量)"><a-textarea v-model:value="step.outputText" :disabled="saving" :rows="2" class="num" placeholder='{"summary": "{{steps.step_2.data}}"}' /></a-form-item>
                </template>
              </div>
            </div>
          </div>
          <a-form-item v-else label="代码" required>
            <FunctionSdkHelper :function-name="form.name" :disabled="saving" @insert="form.code = $event" />
            <FunctionCodeEditor v-model="form.code" :disabled="saving" />
          </a-form-item>
          <p v-if="!isNew" class="fn-muted">已有动作绑定保持原计算配置，需要时请更新动作配置。</p>
        </section>

        <!-- 参数与示例 -->
        <section class="fn-sub-section">
          <h3 class="fn-h3">参数说明与示例</h3>
          <div v-for="(param, index) in form.inputDescriptions" :key="index" class="fn-param-row">
            <a-form-item label="参数名"><a-input v-model:value="param.name" :aria-label="`参数名 ${index + 1}`" :disabled="saving" :maxlength="64" placeholder="代码签名中的参数名" /></a-form-item>
            <a-form-item label="说明"><a-textarea v-model:value="param.desc" :aria-label="`${param.name || '新参数'} 的说明`" :disabled="saving" :maxlength="8192" :auto-size="{ minRows: 1, maxRows: 3 }" /></a-form-item>
            <a-button type="link" danger :disabled="saving" :aria-label="`移除 ${param.name || '新参数'} 的说明`" @click="form.inputDescriptions.splice(index, 1)">移除</a-button>
          </div>
          <div><a-button :disabled="saving || form.inputDescriptions.length >= 32" @click="form.inputDescriptions.push({ name: '', desc: '' })">+ 添加参数说明</a-button></div>
          <a-form-item label="返回值说明" class="fn-form-gap"><a-textarea v-model:value="form.outputDescription" aria-label="返回值说明" :disabled="saving" :rows="2" :maxlength="8192" /></a-form-item>
          <div class="fn-form-grid">
            <a-form-item label="示例输入（JSON 对象）"><a-textarea v-model:value="form.sampleIn" aria-label="示例输入" :disabled="saving" :rows="6" class="num" /></a-form-item>
            <a-form-item label="示例输出（JSON）"><a-textarea v-model:value="form.sampleOut" aria-label="示例输出" :disabled="saving" :rows="6" class="num" /></a-form-item>
          </div>
        </section>
      </a-form>
    </div>
  </FormModal>

  <!-- 第 1 级：函数目录（?mode=list 或空库） -->
  <CatalogPage v-if="listMode || !activeId" title="函数">
    <template #filters>
      <a-select v-model:value="statusF" aria-label="函数状态" class="fn-status-sel" :options="['全部', '已发布', '草稿', '已停用'].map(v => ({ value: v, label: v === '全部' ? '全部状态' : v }))" />
      <a-input-search v-model:value="kw" placeholder="搜索函数名称..." aria-label="搜索函数" allow-clear class="fn-search-input" />
    </template>
    <template #actions>
      <a-button v-if="listMode && returnId" @click="pickFn(returnId)">返回函数详情</a-button>
      <a-tooltip :title="reason">
        <a-button type="primary" :disabled="readonly || saving" @click="guard(() => setQuery({ form: 'new' }))">新建函数</a-button>
      </a-tooltip>
    </template>

    <a-alert v-if="deletion.error.value || loadError" type="error" :message="deletion.error.value || loadError" show-icon class="fn-inline-alert" />
    <a-table :columns="catalogColumns" :data-source="items" :loading="loading" :pagination="false" row-key="id" size="middle"
      :custom-row="customCatalogRow">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'title'"><span class="fn-row-title">{{ record.title || record.name }}</span></template>
        <template v-else-if="column.key === 'mode'"><span class="c-2">{{ runtimeLabel(record.runtimeMode) }}</span></template>
        <template v-else-if="column.key === 'output'">
          <TypeBadge v-if="record.output?.type" :type="record.output.type" />
          <span v-else class="c-3">—</span>
        </template>
        <template v-else-if="column.key === 'owner'"><span class="c-2">{{ record.owner || '—' }}</span></template>
        <template v-else-if="column.key === 'updatedAt'"><span class="num c-2">{{ record.updatedAt || '—' }}</span></template>
        <template v-else-if="column.key === 'desc'"><span class="c-2" :title="record.desc">{{ record.desc || '—' }}</span></template>
        <template v-else-if="column.key === 'status'"><StatusDot :tone="statusTone(record.status)" :text="record.status || '已发布'" /></template>
      </template>
    </a-table>

    <template #footer>
      <AppPagination v-model:page="lpage" v-model:size="PAGE_SIZE" :total="total" unit="个" :empty="false" />
    </template>
  </CatalogPage>

  <!-- 第 3 级 B：代码编辑与调试同屏子界面 -->
  <SubPage v-else-if="debugSubOpen" :title="`代码编辑与调试 · ${fn?.title || fn?.name || activeId}`" back-label="返回函数详情"
    :dirty="codeDirty" :saving="saving" :can-save="codeDirty && !readonly" :readonly="remote || readonly"
    :save-text="isLlm ? '保存 Prompt' : '保存代码'"
    @back="closeDebugSub" @cancel="codeDraft = codeBase" @save="saveCode">
    <template v-if="fn?.runtimeMode === 'remote_job'" #actions>
      <div class="fn-sub-switch">
        <a-button :type="debugView === 'debug' ? 'primary' : 'default'" @click="debugView = 'debug'">调试与调用记录</a-button>
        <a-button :type="debugView === 'jobs' ? 'primary' : 'default'" @click="debugView = 'jobs'">异步任务</a-button>
      </div>
    </template>

    <div class="fn-debug-page">
      <a-result v-if="detailError" status="error" title="函数加载失败" :sub-title="detailError" />
      <div v-else-if="!fn" class="fn-wait"><a-spin /></div>
      <template v-else>
        <a-alert v-if="pendingJobIntent" type="warning" show-icon :message="`原提交待核对 · ${pendingJobIntent.submittedAt}`" :description="pendingJobError || '提交回执尚未确认，请查询原提交。'">
          <template #action><a-button :loading="running" @click="lookupSubmission">查询原提交</a-button></template>
        </a-alert>

        <template v-if="debugView === 'jobs'">
          <FunctionJobs :function-id="fn.id" :job-id="q('job')" @select="setQuery({ job: $event || undefined })" />
        </template>

        <div v-else class="fn-debug-stack">
          <!-- 上半区：代码 / Prompt 与测试运行同屏 -->
          <div class="fn-debug-split">
            <section v-if="!remote" class="fn-debug-col">
              <div class="fn-sub-head">
                <h3 class="fn-h3">{{ isLlm ? 'Prompt 模板' : isLogicFlowFn ? '逻辑流 JSON 定义' : '函数代码' }}</h3>
              </div>
              <FunctionSdkHelper v-if="!isLlm && !isLogicFlowFn" :function-name="fn.name" :disabled="readonly || saving" @insert="codeDraft = $event" />
              <FunctionCodeEditor v-model="codeDraft" :disabled="readonly || saving" />
            </section>

            <section class="fn-debug-col fn-test-col">
              <div class="fn-sub-head">
                <h3 class="fn-h3">测试运行</h3>
                <div class="fn-test-actions">
                  <a-select
                    v-if="isLlm || isLogicFlowFn"
                    v-model:value="testOverrideModelKey"
                    size="small"
                    allow-clear
                    show-search
                    option-filter-prop="label"
                    :options="modelHubSelectOptions"
                    placeholder="覆盖模型（默认）"
                    aria-label="测试覆盖模型"
                    class="fn-test-model-sel"
                    :disabled="running || dryRunLoading || readonly"
                  />
                  <a-button type="link" size="small" :disabled="running || dryRunLoading" @click="resetTest">恢复示例</a-button>
                  <a-button
                    v-if="fn.runtimeMode !== 'remote_job'"
                    size="small"
                    :loading="dryRunLoading"
                    :disabled="readonly || saving || running"
                    @click="runDryRunEdits"
                  >
                    <template #icon><EyeOutlined /></template>
                    预览变更
                  </a-button>
                  <a-tooltip :title="reason">
                    <a-popconfirm v-if="fn.runtimeMode === 'remote_job'" title="使用当前输入提交远程计算任务？" @confirm="runTest">
                      <a-button type="primary" :loading="running" :disabled="readonly || saving || !!pendingJobIntent">提交任务</a-button>
                    </a-popconfirm>
                    <a-button v-else type="primary" :loading="running" :disabled="readonly || saving" @click="runTest">运行测试</a-button>
                  </a-tooltip>
                </div>
              </div>

              <div class="fn-input-box">
                <FunctionInput v-if="(remote || isLlm) && activeInputSchema" v-model="remoteInput" :schema="activeInputSchema" :disabled="running || readonly" />
                <div v-else-if="fn.inputs.length" class="fn-fields">
                  <div v-for="param in fn.inputs" :key="param.name" class="fn-field">
                    <label class="fn-field-label" :for="`fn-in-${param.name}`"><span>{{ param.desc || param.name }}</span><span v-if="param.desc" class="num">{{ param.name }}</span><span class="fn-param-type">{{ param.type }}</span></label>
                    <span v-if="editorKind(param.type) === 'bool'" class="switch-field"><a-switch :id="`fn-in-${param.name}`" :checked="fieldValues[param.name] === true" :disabled="running || readonly" @change="setField(param.name, $event)" /><span>{{ fieldValues[param.name] === true ? '是' : '否' }}</span></span>
                    <a-input-number v-else-if="editorKind(param.type) === 'int' || editorKind(param.type) === 'num'" :id="`fn-in-${param.name}`" :value="typeof fieldValues[param.name] === 'number' ? fieldValues[param.name] : undefined" :precision="editorKind(param.type) === 'int' ? 0 : undefined" :disabled="running || readonly" @update:value="setField(param.name, $event)" />
                    <a-textarea v-else-if="editorKind(param.type) === 'json'" :id="`fn-in-${param.name}`" :value="typeof fieldValues[param.name] === 'string' ? fieldValues[param.name] : ''" :disabled="running || readonly" :auto-size="{ minRows: 3, maxRows: 8 }" placeholder="填写 JSON" @update:value="setField(param.name, $event)" />
                    <a-input v-else :id="`fn-in-${param.name}`" :value="fieldValues[param.name] == null ? '' : String(fieldValues[param.name])" :disabled="running || readonly" @update:value="setField(param.name, $event)" />
                  </div>
                </div>
                <a-textarea v-else v-model:value="testInput" aria-label="函数测试输入" class="fn-ta num" :auto-size="{ minRows: 6, maxRows: 16 }" />
              </div>

              <div class="fn-result-box">
                <div class="fn-sub-head">
                  <span class="fn-result-title">{{ testOut ? '运行结果' : '示例输出' }}</span>
                  <div class="fn-test-actions">
                    <span v-if="testOut" class="fn-muted num">{{ testOut.ms }} ms · {{ testOut.at }}</span>
                    <span v-else class="fn-muted">尚未运行</span>
                    <a-button
                      v-if="testOut?.invocationId && !readonly"
                      size="small"
                      :loading="quickEvalSaving"
                      @click="saveCurrentTestAsEvalCase"
                    >
                      存为评测用例
                    </a-button>
                  </div>
                </div>
                <a-alert v-if="testError" type="error" :message="testError" show-icon />
                <a-button v-if="pendingJobIntent" @click="debugView = 'jobs'">核对异步任务</a-button>
                <div v-if="parsedTestTrace.length" class="fn-trace-panel">
                  <div class="t-12 fw-600 c-2">AgentTrace 执行轨迹 ({{ parsedTestTrace.length }} 步)</div>
                  <div v-for="step in parsedTestTrace" :key="step.id" class="fn-trace-item">
                    <div class="fn-trace-row">
                      <StatusDot :tone="step.status === 'error' ? 'error' : step.status === 'warning' ? 'warning' : 'normal'" :text="step.title" />
                      <span v-if="step.kind" class="t-12 num c-3">{{ step.kind }}</span>
                      <span v-if="step.durationMs != null" class="t-12 num c-3">{{ step.durationMs }} ms</span>
                      <span v-if="step.summary" class="t-12 c-2">{{ step.summary }}</span>
                    </div>
                    <div v-if="step.reasoning" class="t-12 c-3 fn-trace-reason">{{ step.reasoning }}</div>
                    <pre v-if="step.data !== undefined" class="fn-trace-pre num">{{ JSON.stringify(step.data, null, 2) }}</pre>
                  </div>
                </div>
                <pre class="fn-pre fn-out num">{{ testOut ? JSON.stringify(testOut.output, null, 2) : JSON.stringify(fn.sampleOut, null, 2) }}</pre>
              </div>

              <!-- Dry-Run Edits Diff 预览 -->
              <div v-if="dryRunError || dryRunResult" class="fn-dryrun-box">
                <div class="fn-sub-head">
                  <span class="fn-result-title">变更预演（未写库）</span>
                  <span v-if="dryRunResult?.ms != null" class="fn-muted num">{{ dryRunResult.ms }} ms</span>
                </div>
                <a-alert v-if="dryRunError" type="error" :message="dryRunError" show-icon />
                <template v-else-if="dryRunResult">
                  <div v-if="!dryRunResult.edits.length" class="t-12 c-3">本次预演未产生本体编辑操作（仅返回计算结果）。</div>
                  <div v-else class="fn-diff-list">
                    <div v-for="(item, idx) in dryRunResult.edits" :key="idx" class="fn-diff-card">
                      <div class="fn-diff-head">
                        <TypeBadge :text="item.operation || item.op" />
                        <span class="fw-600 c-1">{{ item.objectType || item.obj }}</span>
                        <span v-if="item.objectId || item.target" class="num c-2">#{{ item.objectId || item.target }}</span>
                        <span v-if="item.from && item.to" class="num c-2">{{ item.from }} → {{ item.to }}</span>
                      </div>
                      <div v-if="dryRunFieldDiffs(item).length" class="fn-diff-table-wrap">
                        <table class="fn-diff-table">
                          <thead>
                            <tr>
                              <th>字段</th>
                              <th>变更前</th>
                              <th>变更后</th>
                            </tr>
                          </thead>
                          <tbody>
                            <tr v-for="row in dryRunFieldDiffs(item)" :key="row.field" :class="{ 'fn-diff-changed': row.changed }">
                              <td class="num c-2">{{ row.field }}</td>
                              <td class="num fn-diff-before">{{ formatDiffVal(row.before) }}</td>
                              <td class="num fn-diff-after">{{ formatDiffVal(row.after) }}</td>
                            </tr>
                          </tbody>
                        </table>
                      </div>
                    </div>
                  </div>
                </template>
              </div>
            </section>
          </div>

          <!-- 下半区：同屏调用记录 -->
          <section class="fn-invocations-section">
            <div class="fn-sub-head">
              <h3 class="fn-h3">调用记录</h3>
              <span class="fn-muted num">近 7 天调用 {{ fn.calls7dIncomplete ? '至少 ' : '' }}{{ fn.calls7d }} 次 · 平均耗时 {{ fn.avgMs }} ms</span>
            </div>
            <FunctionInvocations :function-id="fn.id" :refresh-key="testOut?.at" />
          </section>
        </div>
      </template>
    </div>
  </SubPage>

  <!-- 第 2 级：函数详情页 -->
  <DetailPage v-else v-model:tab="tab" :title="fn?.title || fn?.name || activeId" :tabs="detailTabs" :seed="fn?.runtimeMode || activeId">
    <template #switcher>
      <EntitySwitcher
        :current-name="fn?.title || fn?.name || activeId"
        :active-id="activeId"
        :current-group="fn ? runtimeLabel(fn.runtimeMode) : ''"
        :items="switcherItems"
        :loading="loading"
        :total="total"
        :page="lpage"
        :size="PAGE_SIZE"
        :kw="kw"
        :group-filter="statusF"
        :group-options="['全部', '已发布', '草稿', '已停用'].map(v => ({ value: v, label: v === '全部' ? '全部状态' : v }))"
        search-placeholder="搜索函数名称..."
        aria-label="切换函数"
        unit="个"
        list-label="查看全部函数目录"
        @pick="pickFn"
        @update:kw="kw = $event"
        @update:group-filter="statusF = $event"
        @update:page="lpage = $event"
        @update:size="PAGE_SIZE = $event"
        @back-to-list="toCatalog"
      >
        <template #footer>
          <a-button size="small" type="primary" :disabled="readonly || saving" @click="guard(() => setQuery({ form: 'new' }))">新建函数</a-button>
        </template>
      </EntitySwitcher>
    </template>

    <template #status>
      <StatusDot :tone="statusTone(shownStatus)" :text="shownStatus" />
    </template>

    <template v-if="fn?.desc" #description>{{ fn.desc }}</template>

    <template #actions>
      <a-button @click="openDebugSub('debug')">代码编辑与调试</a-button>
      <a-tooltip :title="reason">
        <a-button type="primary" :disabled="readonly || saving" @click="setQuery({ ...(activeId ? { fn: activeId } : {}), mode: undefined, form: 'edit' })">编辑函数</a-button>
      </a-tooltip>
      <ActionMenu :items="moreMenuItems" @select="onMoreSelect" />
    </template>

    <template #meta>
      <div v-if="fn?.pending" class="fn-pending">变更中：<router-link :to="{ path: '/build/ontology/releases', query: { cr: fn.pending.cr } }">{{ fn.pending.cr }}</router-link>（{{ fn.pending.status }}）</div>
      <a-alert v-if="pendingJobIntent" type="warning" show-icon :message="`原提交待核对 · ${pendingJobIntent.submittedAt}`" :description="pendingJobError || '提交回执尚未确认，请查询原提交。'" class="fn-job-alert">
        <template #action><a-button :loading="running" @click="lookupSubmission">查询原提交</a-button></template>
      </a-alert>
      <div v-if="fn" class="fn-fact-bar">
        <span v-for="[label, value] in headerFacts" :key="label" class="fn-fact-item">
          <span class="fn-fact-label">{{ label }}：</span><span class="fn-fact-val" :title="value">{{ value }}</span>
        </span>
      </div>
    </template>

    <a-alert v-if="deletion.error.value" type="error" :message="deletion.error.value" show-icon class="fn-inline-alert" />
    <a-result v-if="detailError" status="error" title="函数加载失败" :sub-title="detailError" />
    <div v-else-if="!fn" class="fn-wait"><a-spin /></div>
    <template v-else>
      <!-- 页签 1：定义 -->
      <div v-if="tab === 'def'" class="fn-detail-pane">
        <section class="fn-sub-section">
          <h3 class="fn-h3">执行配置</h3>
          <dl class="fn-facts">
            <div><dt>执行方式</dt><dd>{{ runtimeLabel(fn.runtimeMode) }}</dd></div>
            <div><dt>请求超时</dt><dd>{{ fn.timeoutS }} 秒</dd></div>
            <div><dt>能力类别</dt><dd>{{ capabilityLabel(fn.capabilityKind) }}</dd></div>
            <div><dt>执行档位</dt><dd>{{ executionProfileLabel(fn.executionProfile) }}</dd></div>
            <div><dt>绑定对象</dt><dd :title="boundObjectDisplay(fn.boundObjectTypes)">{{ boundObjectDisplay(fn.boundObjectTypes) }}</dd></div>
            <div v-if="fnEffectiveModelKey"><dt>绑定模型</dt><dd class="num">{{ fnEffectiveModelKey }}</dd></div>
            <div v-if="fn.aiUsageHint"><dt>AI 提示</dt><dd :title="fn.aiUsageHint">{{ fn.aiUsageHint }}</dd></div>
            <template v-if="isLlm">
              <div><dt>模型通道</dt><dd>{{ fn.llm?.modelUsage === 'ontology' ? '本体建模模型' : '智能问答模型' }}</dd></div>
              <div><dt>采样温度</dt><dd>{{ fn.llm?.temperature ?? 0 }}</dd></div>
              <div><dt>关联上下文</dt><dd>{{ fn.llm?.contextBindings?.length ? `${fn.llm.contextBindings.length} 项` : '无' }}</dd></div>
            </template>
            <div v-if="fn.runtimeMode === 'remote_job'"><dt>任务期限</dt><dd>{{ fn.remote?.jobTimeoutS }} 秒</dd></div>
            <template v-if="remote">
              <div><dt>计算目标</dt><dd :title="fn.remote?.targetKey">{{ fn.remote?.targetKey }}</dd></div>
              <div><dt>实现修订</dt><dd>{{ fn.remote?.revision }}</dd></div>
              <div v-if="fn.remote?.resourceLabels?.length"><dt>计算资源</dt><dd>{{ fn.remote.resourceLabels.join(' / ') }}</dd></div>
            </template>
          </dl>
        </section>

        <section v-if="isLogicFlowFn && fnLogicSteps.length" class="fn-sub-section">
          <div class="fn-sub-head">
            <h3 class="fn-h3">逻辑流步骤 ({{ fnLogicSteps.length }})</h3>
            <a-button size="small" :disabled="readonly" @click="setQuery({ ...(activeId ? { fn: activeId } : {}), mode: undefined, form: 'edit' })">编辑流程</a-button>
          </div>
          <div class="fn-flow-preview">
            <div v-for="(s, idx) in fnLogicSteps" :key="s.id" class="fn-flow-pill">
              <span class="fn-step-badge num">{{ idx + 1 }}</span>
              <span class="fw-600 c-1">{{ s.name || s.id }}</span>
              <span class="t-12 num c-3">{{ s.kind }}</span>
              <span v-if="s.modelKey" class="t-12 num c-brand">{{ s.modelKey }}</span>
              <span v-else-if="s.objectType" class="t-12 c-2">{{ s.objectType }}</span>
              <span v-else-if="s.metricCode" class="t-12 num c-2">{{ s.metricCode }}</span>
              <span v-else-if="s.systemCode && s.operationCode" class="t-12 num c-2">{{ s.systemCode }}.{{ s.operationCode }}</span>
              <span v-else-if="s.functionCode" class="t-12 num c-2">{{ s.functionCode }}</span>
              <span v-else-if="s.namespace" class="t-12 num c-2">{{ s.namespace }}</span>
            </div>
          </div>
        </section>

        <section v-if="!remote" class="fn-sub-section">
          <div class="fn-sub-head">
            <h3 class="fn-h3">{{ isLlm ? 'Prompt 模板' : isLogicFlowFn ? '逻辑流 JSON 定义' : '函数代码' }}</h3>
            <a-button @click="openDebugSub('debug')">在调试台编辑与测试</a-button>
          </div>
          <pre class="fn-pre num">{{ fn.code || '—' }}</pre>
        </section>
      </div>

      <!-- 页签 2：输入输出 -->
      <div v-else-if="tab === 'io'" class="fn-detail-pane">
        <template v-if="remote || isLlm">
          <div class="fn-sub-head">
            <h3 class="fn-h3">数据结构合同</h3>
            <div class="fn-sub-switch">
              <a-button :type="schemaSide === 'input' ? 'primary' : 'default'" @click="schemaSide = 'input'">输入结构</a-button>
              <a-button :type="schemaSide === 'output' ? 'primary' : 'default'" @click="schemaSide = 'output'">输出结构</a-button>
            </div>
          </div>
          <div ref="schemaViewport" class="fn-table-viewport paged-scroll">
            <a-table size="middle" row-key="name" table-layout="fixed" :pagination="false" :columns="contractColumns" :data-source="displayedSchema.slice((schemaPage - 1) * schemaSize, schemaPage * schemaSize)">
              <template #bodyCell="{ column, record }">
                <template v-if="column.key === 'type'"><TypeBadge :type="record.type" /></template>
              </template>
            </a-table>
          </div>
        </template>
        <template v-else>
          <section class="fn-sub-section fn-input-section">
            <h3 class="fn-h3">输入参数</h3>
            <div ref="inputViewport" class="fn-table-viewport paged-scroll">
              <a-table size="middle" row-key="name" table-layout="fixed" :pagination="false" :data-source="fn.inputs.slice((inputPage - 1) * inputSize, inputPage * inputSize)" :columns="inputColumns" :locale="{ emptyText: '无需输入参数' }">
                <template #bodyCell="{ column, record }">
                  <template v-if="column.key === 'type'"><TypeBadge :type="record.type" /></template>
                </template>
              </a-table>
            </div>
          </section>
          <section class="fn-sub-section">
            <h3 class="fn-h3">返回值</h3>
            <dl class="fn-facts">
              <div><dt>返回类型</dt><dd><TypeBadge :type="fn.output.type" /></dd></div>
              <div><dt>返回值说明</dt><dd :title="fn.output.desc">{{ fn.output.desc || '—' }}</dd></div>
            </dl>
          </section>
        </template>
      </div>

      <!-- 页签 3：批量评测 (Evals & k-LLM A/B 对比) -->
      <div v-else-if="tab === 'evals'" class="fn-detail-pane">
        <a-alert v-if="evalError" type="error" show-icon :message="evalError" />

        <section class="fn-sub-section">
          <div class="fn-sub-head">
            <h3 class="fn-h3">多模型批量评测 (k-LLM A/B 对比)</h3>
            <div class="fn-eval-controls">
              <a-select
                v-model:value="evalModelKeys"
                mode="multiple"
                :max-tag-count="2"
                allow-clear
                show-search
                option-filter-prop="label"
                :options="modelHubSelectOptions"
                placeholder="选择 1~4 个模型对比（留空按默认模型跑）"
                class="fn-eval-models"
                :disabled="readonly || evalRunning"
              />
              <a-button :disabled="readonly || evalRunning" @click="openImportFromInvocation">
                从历史调用保存为评测用例
              </a-button>
              <a-button :disabled="readonly || evalRunning" @click="openAddEvalCase">
                <template #icon><PlusOutlined /></template>
                新增用例
              </a-button>
              <a-button
                type="primary"
                :loading="evalRunning"
                :disabled="readonly || !evalCases.length"
                @click="runBatchEval"
              >
                <template #icon><PlayCircleOutlined /></template>
                运行评测
              </a-button>
            </div>
          </div>

          <a-table
            size="small"
            row-key="id"
            :loading="evalLoading"
            :pagination="false"
            :data-source="evalCases"
            :row-selection="{
              selectedRowKeys: evalSelectedCaseIds,
              onChange: (keys: (string | number)[]) => { evalSelectedCaseIds = keys.map(Number); },
            }"
            :columns="[
              { title: '用例名称', dataIndex: 'name', key: 'name', width: 160, ellipsis: true },
              { title: '输入 JSON', key: 'input', ellipsis: true },
              { title: '预期输出', key: 'expected', ellipsis: true },
              { title: '校验模式', key: 'rule', width: 140 },
              { title: '操作', key: 'op', width: 72 },
            ]"
            :locale="{ emptyText: '暂无评测用例，点击「新增用例」创建测试样本' }"
          >
            <template #bodyCell="{ column, record }">
              <span v-if="column.key === 'input'" class="num t-12 c-2">{{ JSON.stringify(record.input) }}</span>
              <span v-else-if="column.key === 'expected'" class="num t-12 c-2">{{ JSON.stringify(record.expected) }}</span>
              <TypeBadge v-else-if="column.key === 'rule'" :text="String(record.assertionRule?.kind || record.assertionRule?.mode || record.assertionRule?.type || 'exact')" />
              <a-popconfirm v-else-if="column.key === 'op'" title="删除该评测用例？" @confirm="removeEvalCase(record.id)">
                <button type="button" class="ui-text-btn fn-danger-btn" :disabled="readonly">删除</button>
              </a-popconfirm>
            </template>
          </a-table>
        </section>

        <section v-if="evalRuns.length" class="fn-sub-section">
          <div class="fn-sub-head">
            <h3 class="fn-h3"><ExperimentOutlined /> 评测批次与对比</h3>
            <a-select
              v-model:value="evalActiveRunIds"
              mode="multiple"
              :max-tag-count="3"
              class="fn-eval-run-picker"
              placeholder="选择参与对比的批次"
              :options="evalRuns.map(r => ({ value: r.id, label: `${r.modelKey || '默认模型'} · ${(r.passRate * 100).toFixed(0)}% · ${r.code}` }))"
            />
          </div>

          <div v-if="comparedEvalRuns.length" class="fn-eval-cards">
            <div v-for="run in comparedEvalRuns" :key="run.id" class="fn-eval-card">
              <div class="fn-eval-card-head">
                <span class="fw-600 c-1 num">{{ run.modelKey || '默认模型' }}</span>
                <span class="t-12 num c-3">{{ run.code }}</span>
              </div>
              <div class="fn-eval-metrics">
                <div><span class="t-12 c-3">通过率</span><strong class="num" :class="run.passRate >= 0.9 ? 'c-success' : run.passRate >= 0.6 ? 'c-warning' : 'c-error'">{{ (run.passRate * 100).toFixed(1) }}%</strong></div>
                <div><span class="t-12 c-3">通过数</span><strong class="num c-1">{{ run.passedCases }} / {{ run.totalCases }}</strong></div>
                <div><span class="t-12 c-3">平均耗时</span><strong class="num c-1">{{ evalAvgLatency(run) }} ms</strong></div>
                <div><span class="t-12 c-3">P95 延迟</span><strong class="num c-1">{{ run.p95Ms }} ms</strong></div>
              </div>
            </div>
          </div>

          <div v-if="evalSideBySideRows.length" class="fn-eval-diff-wrap">
            <table class="fn-eval-diff-table">
              <thead>
                <tr>
                  <th>用例</th>
                  <th>预期输出</th>
                  <th v-for="run in comparedEvalRuns" :key="run.id" class="num">{{ run.modelKey || '默认模型' }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in evalSideBySideRows" :key="row.caseId">
                  <td class="fw-600 c-1">{{ row.caseName }}</td>
                  <td class="num t-12 c-2">{{ JSON.stringify(row.expected) }}</td>
                  <td v-for="run in comparedEvalRuns" :key="run.id">
                    <template v-if="row.byRun[run.id]">
                      <div class="fn-eval-cell-head">
                        <StatusDot :tone="row.byRun[run.id]!.passed ? 'normal' : 'error'" :text="row.byRun[run.id]!.passed ? '通过' : '未通过'" />
                        <span class="num t-12 c-3">{{ row.byRun[run.id]!.latencyMs }} ms</span>
                      </div>
                      <div class="t-12 c-3">{{ row.byRun[run.id]!.reason }}</div>
                      <pre class="fn-eval-actual num">{{ JSON.stringify(row.byRun[run.id]!.actual) }}</pre>
                    </template>
                    <span v-else class="c-3">—</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      </div>

      <!-- 页签 4：引用 -->
      <div v-else-if="tab === 'references'" class="fn-tab-pane">
        <div ref="referenceViewport" class="fn-table-viewport paged-scroll">
          <a-table size="middle" table-layout="fixed" :row-key="refRowKey" :pagination="false"
            :data-source="fn.usedBy.slice((referencePage - 1) * referenceSize, referencePage * referenceSize)"
            :columns="refColumns"
            :locale="{ emptyText: '暂无动作或规则引用' }" />
        </div>
      </div>
    </template>

    <template v-if="fn && !detailError && (tab === 'io' || tab === 'references')" #footer>
      <AppPagination v-if="tab === 'io' && (remote || isLlm)" v-model:page="schemaPage" v-model:size="schemaSize" :total="displayedSchema.length" unit="个字段" :empty="false" />
      <AppPagination v-else-if="tab === 'io'" v-model:page="inputPage" v-model:size="inputSize" :total="fn.inputs.length" unit="个参数" :empty="false" />
      <AppPagination v-else v-model:page="referencePage" v-model:size="referenceSize" :total="fn.usedBy.length" unit="条引用" :empty="false" />
    </template>
  </DetailPage>

  <!-- 新增评测用例 Modal -->
  <a-modal
    :open="evalCaseModalOpen"
    centered
    :width="'min(620px, 94vw)'"
    title="新增评测用例"
    ok-text="保存用例"
    :confirm-loading="evalCaseSaving"
    @cancel="evalCaseModalOpen = false"
    @ok="submitEvalCase"
  >
    <a-form layout="vertical" :disabled="readonly || evalCaseSaving">
      <div class="fn-form-grid">
        <a-form-item label="用例名称" required><a-input v-model:value="evalCaseForm.name" :maxlength="128" /></a-form-item>
        <a-form-item label="断言匹配模式"><a-select v-model:value="evalCaseForm.matchMode" :options="EVAL_MATCH_OPTIONS" /></a-form-item>
      </div>
      <div v-if="evalCaseForm.matchMode === 'numeric_tolerance'" class="fn-form-grid">
        <a-form-item label="允许误差容限"><a-input-number v-model:value="evalCaseForm.tolerance" :min="0" :step="0.01" class="ui-full" /></a-form-item>
        <a-form-item label="比对字段名（可选）"><a-input v-model:value="evalCaseForm.toleranceField" class="num" placeholder="如 score" /></a-form-item>
      </div>
      <a-form-item v-if="evalCaseForm.matchMode === 'required_keys'" label="必填字段（逗号分隔）">
        <a-input v-model:value="evalCaseForm.requiredKeysText" class="num" placeholder="category, confidence, reason" />
      </a-form-item>
      <template v-if="evalCaseForm.matchMode === 'llm_judge'">
        <a-form-item label="评分标准 (rubric)">
          <a-textarea v-model:value="evalCaseForm.rubric" :rows="3" placeholder="说明裁判评分准则，如准确性、完整性与结构符合度" />
        </a-form-item>
        <div class="fn-form-grid">
          <a-form-item label="通过阈值 (0~1)">
            <a-input-number v-model:value="evalCaseForm.passThreshold" :min="0" :max="1" :step="0.05" class="ui-full" />
          </a-form-item>
          <a-form-item label="裁判模型（可选）">
            <a-select
              v-model:value="evalCaseForm.judgeModelKey"
              allow-clear
              show-search
              option-filter-prop="label"
              :options="llmJudgeModelOptions"
              placeholder="默认 slot:qa 问答模型"
            />
          </a-form-item>
        </div>
      </template>
      <a-form-item label="输入 JSON" required><a-textarea v-model:value="evalCaseForm.inputText" :rows="4" class="num" /></a-form-item>
      <a-form-item label="预期输出 JSON"><a-textarea v-model:value="evalCaseForm.expectedText" :rows="4" class="num" /></a-form-item>
      <a-form-item label="标签（逗号分隔，可选）"><a-input v-model:value="evalCaseForm.tagsText" placeholder="smoke, regression" /></a-form-item>
    </a-form>
  </a-modal>

  <!-- 从历史调用保存为评测用例 Modal -->
  <a-modal
    :open="invImportModalOpen"
    centered
    :width="'min(700px, 94vw)'"
    title="从历史调用保存为评测用例"
    ok-text="保存为评测用例"
    :confirm-loading="invImportSaving"
    :ok-button-props="{ disabled: !invImportSelectedId || readonly }"
    @cancel="invImportModalOpen = false"
    @ok="submitImportFromInvocation"
  >
    <div class="fn-inv-import">
      <a-table
        size="small"
        row-key="invocationId"
        :loading="invImportLoading"
        :pagination="false"
        :scroll="{ y: 220 }"
        :data-source="invImportList"
        :columns="[
          { title: '选择', key: 'pick', width: 52 },
          { title: '调用时间', dataIndex: 'startedAt', width: 156 },
          { title: '耗时', key: 'ms', width: 76 },
          { title: '输入摘要', key: 'input', ellipsis: true },
          { title: '输出摘要', key: 'result', ellipsis: true },
        ]"
        :locale="{ emptyText: '暂无成功的历史调用记录，请先运行测试' }"
        :custom-row="(rec: FunctionInvocation) => ({ onClick: () => selectInvocationForImport(rec), class: 'fn-click-row' })"
      >
        <template #bodyCell="{ column, record }">
          <a-radio v-if="column.key === 'pick'" :checked="(record.invocationId || record.id) === invImportSelectedId" />
          <span v-else-if="column.key === 'ms'" class="num t-12 c-2">{{ record.elapsedMs != null ? `${record.elapsedMs} ms` : '—' }}</span>
          <span v-else-if="column.key === 'input'" class="num t-12 c-2">{{ JSON.stringify(record.inputSummary ?? {}) }}</span>
          <span v-else-if="column.key === 'result'" class="num t-12 c-2">{{ JSON.stringify(record.resultSummary ?? {}) }}</span>
        </template>
      </a-table>
      <a-form layout="vertical" :disabled="readonly || invImportSaving" class="fn-inv-form">
        <div class="fn-form-grid">
          <a-form-item label="用例名称"><a-input v-model:value="invImportName" :maxlength="128" placeholder="留空自动生成" /></a-form-item>
          <a-form-item label="断言匹配模式"><a-select v-model:value="invImportMatchMode" :options="EVAL_MATCH_OPTIONS" /></a-form-item>
        </div>
        <template v-if="invImportMatchMode === 'llm_judge'">
          <a-form-item label="评分标准 (rubric)">
            <a-textarea v-model:value="invImportRubric" :rows="2" placeholder="说明裁判评分准则（可选）" />
          </a-form-item>
          <div class="fn-form-grid">
            <a-form-item label="通过阈值 (0~1)">
              <a-input-number v-model:value="invImportThreshold" :min="0" :max="1" :step="0.05" class="ui-full" />
            </a-form-item>
            <a-form-item label="裁判模型（可选）">
              <a-select
                v-model:value="invImportJudgeModelKey"
                allow-clear
                show-search
                option-filter-prop="label"
                :options="llmJudgeModelOptions"
                placeholder="默认 slot:qa 问答模型"
              />
            </a-form-item>
          </div>
        </template>
        <div class="fn-form-grid">
          <a-form-item label="覆盖输入 JSON（可选）">
            <a-textarea v-model:value="invImportInputText" :rows="3" class="num" placeholder="留空沿用默认输入" />
          </a-form-item>
          <a-form-item label="覆盖预期输出 JSON（可选）">
            <a-textarea v-model:value="invImportExpectedText" :rows="3" class="num" placeholder="留空沿用默认输出" />
          </a-form-item>
        </div>
        <a-form-item label="标签（逗号分隔，可选）"><a-input v-model:value="invImportTags" placeholder="from-invocation, regression" /></a-form-item>
      </a-form>
    </div>
  </a-modal>
</template>

<style scoped>
.fn-status-sel { width: 140px; }
.fn-search-input { width: 220px; }
.fn-row-title { color: var(--text-1); font-weight: 500; }
:deep(.fn-click-row) { cursor: pointer; }
.fn-inline-alert { margin: 12px 24px 0; }
.fn-title-desc { min-width: 0; max-width: 440px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text-3); font-size: var(--font-body); font-weight: 400; }
.fn-pending { margin-bottom: 6px; font-size: var(--font-secondary); color: var(--text-2); }
.fn-job-alert { margin-bottom: 8px; }
.fn-fact-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 24px; padding: 2px 0; }
.fn-fact-item { display: inline-flex; align-items: baseline; min-width: 0; max-width: 340px; }
.fn-fact-label { flex: none; color: var(--text-3); }
.fn-fact-val { color: var(--text-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fn-wait { display: flex; align-items: center; justify-content: center; min-height: 240px; }
.fn-tab-pane { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.fn-tab-pane :deep(.ant-table-wrapper) { padding: 0 12px; }
.fn-detail-pane { padding: 16px 24px 36px; display: flex; flex-direction: column; gap: 12px; }
.fn-sub-wrap { padding: 4px 2px 12px; display: flex; flex-direction: column; gap: 12px; }
.fn-sub-section { padding: 14px 0 18px; border-bottom: 1px solid var(--line-subtle, var(--g4)); display: flex; flex-direction: column; gap: 12px; }
.fn-sub-section:first-child { padding-top: 4px; }
.fn-sub-section:last-child { border-bottom: 0; }
.fn-sub-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.fn-h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); }
.fn-muted { color: var(--text-3); margin: 0; font-size: var(--font-secondary); }
.fn-facts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 36px; margin: 0; }
.fn-facts > div { display: grid; grid-template-columns: 96px minmax(0, 1fr); gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.fn-facts dt { color: var(--text-3); }
.fn-facts dd { margin: 0; min-width: 0; color: var(--text-1); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fn-code-cell { display: inline-flex; align-items: center; gap: 10px; }
.fn-pre { margin: 0; background: var(--g2); border: var(--border); border-radius: var(--radius); padding: 12px 14px; font-size: var(--font-secondary); white-space: pre-wrap; overflow-wrap: anywhere; overflow: auto; max-height: 360px; line-height: 1.55; }
.fn-table-viewport { flex: 1; min-height: 0; min-width: 0; }
.fn-input-section { flex: 1; min-height: 0; }
.fn-form-error { margin-bottom: 4px; }
.fn-form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 24px; }
.fn-form-wide { grid-column: 1 / -1; }
.fn-form :deep(.ant-input-number) { width: 100%; }
.fn-code-item { max-width: 420px; margin-bottom: 0 !important; }
.fn-form-gap { margin-top: 8px; }
.fn-param-row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 2fr) auto; gap: 12px; align-items: start; }
.fn-param-row > .ant-btn { margin-top: 30px; }
.fn-sub-switch { display: inline-flex; align-items: center; gap: 6px; }
.fn-debug-page { padding: 16px 24px 36px; display: flex; flex-direction: column; gap: 16px; }
.fn-debug-stack { display: flex; flex-direction: column; gap: 24px; }
.fn-debug-split { display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 24px; align-items: stretch; }
.fn-debug-col { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
.fn-test-col { gap: 14px; }
.fn-test-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.fn-test-model-sel { width: 176px; max-width: 100%; }
.fn-input-box { max-height: 340px; overflow: auto; }
.fn-fields { display: grid; align-content: start; gap: 14px; }
.fn-field { display: grid; gap: 6px; min-width: 0; }
.fn-field-label { display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px; color: var(--text-3); font-size: var(--font-secondary); }
.fn-field-label > span:first-child { color: var(--text-1); font-size: var(--font-body); }
.fn-param-type { margin-left: auto; }
.fn-field :deep(.ant-input-number) { width: 100%; }
.fn-ta { resize: vertical; }
.fn-result-box { display: flex; flex-direction: column; gap: 8px; padding-top: 12px; border-top: 1px solid var(--line-subtle, var(--g4)); }
.fn-result-title { font-weight: 500; color: var(--text-1); }
.fn-out { max-height: 260px; }
.fn-invocations-section { padding-top: 20px; border-top: 1px solid var(--line-subtle, var(--g4)); display: flex; flex-direction: column; gap: 12px; }
.fn-flow-editor { display: flex; flex-direction: column; gap: 10px; }
.fn-flow-card { padding: 12px 14px; border: var(--border); border-radius: var(--radius); background: var(--surface-subtle); display: flex; flex-direction: column; gap: 8px; }
.fn-flow-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.fn-step-badge { width: 22px; height: 22px; border-radius: 50%; background: var(--brand-chip-bg); color: var(--brand-text); display: inline-flex; align-items: center; justify-content: center; font-size: 12px; font-weight: 600; flex: none; }
.fn-step-id { width: 110px; }
.fn-step-name { flex: 1; min-width: 120px; }
.fn-step-kind { width: 220px; }
.fn-flow-vars { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.fn-var-chip { padding: 1px 7px; border: var(--border); border-radius: 4px; background: var(--surface-panel); color: var(--brand-text); font-size: 12px; cursor: pointer; }
.fn-var-chip:hover:not(:disabled) { border-color: var(--brand); background: var(--brand-bg); }
.fn-flow-body :deep(.ant-form-item) { margin-bottom: 10px; }
.fn-cond-grid { display: grid; grid-template-columns: 1.2fr 90px 1fr 1fr 1fr; gap: 8px; }
.fn-flow-preview { display: flex; flex-wrap: wrap; gap: 8px; }
.fn-flow-pill { display: inline-flex; align-items: center; gap: 8px; padding: 6px 12px; border: var(--border); border-radius: var(--radius); background: var(--surface-subtle); }
.fn-trace-panel { display: flex; flex-direction: column; gap: 8px; padding: 10px 12px; border: var(--border); border-radius: var(--radius); background: var(--surface-subtle); }
.fn-trace-item { display: flex; flex-direction: column; gap: 4px; padding-top: 6px; border-top: 1px solid var(--divider-subtle); }
.fn-trace-item:first-of-type { border-top: 0; padding-top: 0; }
.fn-trace-row { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.fn-trace-pre { margin: 0; padding: 6px 8px; border-radius: 4px; background: var(--surface-panel); color: var(--text-2); font-size: 12px; max-height: 120px; overflow: auto; white-space: pre-wrap; }
.fn-trace-reason { padding: 4px 8px; border-left: 2px solid var(--brand); background: var(--surface-panel); border-radius: 2px; }
.fn-dryrun-box { display: flex; flex-direction: column; gap: 8px; padding-top: 12px; border-top: 1px solid var(--line-subtle, var(--g4)); }
.fn-diff-list { display: flex; flex-direction: column; gap: 8px; }
.fn-diff-card { padding: 10px 12px; border: var(--border); border-radius: var(--radius); background: var(--surface-subtle); display: flex; flex-direction: column; gap: 8px; }
.fn-diff-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.fn-diff-table-wrap { overflow-x: auto; border: var(--border); border-radius: 4px; background: var(--surface-panel); }
.fn-diff-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.fn-diff-table th, .fn-diff-table td { padding: 6px 10px; border-bottom: 1px solid var(--divider-subtle); text-align: left; vertical-align: top; word-break: break-word; }
.fn-diff-table tbody tr:last-child td { border-bottom: 0; }
.fn-diff-table th { background: var(--table-head-bg); color: var(--text-3); font-weight: 500; }
.fn-diff-changed { background: var(--brand-bg); }
.fn-diff-before { color: var(--text-3); text-decoration: line-through; }
.fn-diff-after { color: var(--success); font-weight: 500; }
.fn-inv-import { display: flex; flex-direction: column; gap: 14px; }
.fn-inv-form { padding-top: 6px; border-top: 1px solid var(--divider-subtle); }
.fn-eval-controls { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.fn-eval-models { width: 280px; }
.fn-eval-run-picker { width: 320px; max-width: 100%; }
.fn-eval-cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
.fn-eval-card { padding: 12px 14px; border: var(--border); border-radius: var(--radius); background: var(--surface-subtle); display: flex; flex-direction: column; gap: 10px; }
.fn-eval-card-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.fn-eval-metrics { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
.fn-eval-metrics > div { display: flex; flex-direction: column; gap: 2px; }
.fn-eval-diff-wrap { overflow-x: auto; border: var(--border); border-radius: var(--radius); }
.fn-eval-diff-table { width: 100%; border-collapse: collapse; font-size: var(--font-secondary); }
.fn-eval-diff-table th, .fn-eval-diff-table td { padding: 8px 12px; border-bottom: 1px solid var(--divider-subtle); text-align: left; vertical-align: top; }
.fn-eval-diff-table th { background: var(--table-head-bg); color: var(--text-3); font-weight: 500; font-size: 12px; }
.fn-eval-cell-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 4px; }
.fn-eval-actual { margin: 4px 0 0; padding: 4px 6px; border-radius: 4px; background: var(--surface-subtle); font-size: var(--font-caption); max-height: 90px; overflow: auto; white-space: pre-wrap; }
.fn-danger-btn { color: var(--error); }
@media (max-width: 900px) {
  .fn-title-desc { display: none; }
  .fn-facts, .fn-form-grid, .fn-debug-split, .fn-cond-grid { grid-template-columns: minmax(0, 1fr); }
  .fn-param-row { grid-template-columns: minmax(0, 1fr) auto; }
  .fn-param-row .ant-form-item:nth-child(2) { grid-column: 1; grid-row: 2; }
  .fn-detail-pane, .fn-sub-wrap, .fn-debug-page { padding: 12px 16px 24px; }
}
</style>
