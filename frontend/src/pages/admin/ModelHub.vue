<script setup lang="ts">
import { computed, reactive, ref, shallowRef, watch } from 'vue';
import { useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import {
  ApiOutlined,
  CodeOutlined,
  DeleteOutlined,
  EditOutlined,
  PlusOutlined,
  ReloadOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons-vue';
import StatusDot, { type StatusTone } from '@/components/StatusDot.vue';
import TypeBadge from '@/components/TypeBadge.vue';
import { currentApiContext, isApiError } from '@/api/http';
import {
  createModel,
  deleteModel,
  generateModelFunction,
  isModelsHubReal,
  listModelRoutes,
  listModels,
  listOntologyObjectTypeProperties,
  listOntologyObjectTypesBrief,
  saveModelRoute,
  inheritModelRoute,
  testModelEndpoint,
  updateModel,
  type AdapterType,
  type DataBoundary,
  type ModelAuthType,
  type ModelEndpoint,
  type ModelEndpointIn,
  type ModelKind,
  type ModelRoute,
  type ModelScope,
  type ModelStatus,
  type ModelTestResult,
  type RouteSlot,
} from '@/api/modelsHub';

const props = withDefaults(defineProps<{ readonly?: boolean; reason?: string }>(), {
  readonly: false,
  reason: '',
});

const router = useRouter();
const realMode = isModelsHubReal();
const contextKey = () => JSON.stringify(currentApiContext());
const errText = (e: unknown) => (isApiError(e) ? `${e.message}（${e.code}）` : e instanceof Error ? e.message : String(e));

type HubSection = 'endpoints' | 'routes';
type KindFilter = 'all' | ModelKind | 'vision';

const activeSection = shallowRef<HubSection>('endpoints');
const kindFilter = shallowRef<KindFilter>('all');
const kw = shallowRef('');
const loading = shallowRef(false);
const loadError = shallowRef('');
const endpoints = ref<ModelEndpoint[]>([]);

const KIND_TABS: { value: KindFilter; label: string }[] = [
  { value: 'all', label: '全部' },
  { value: 'llm', label: '对话 LLM' },
  { value: 'embedding', label: '向量 Embedding' },
  { value: 'rerank', label: '重排 Rerank' },
  { value: 'ml_sync', label: '预测 / ML' },
  { value: 'vision', label: '视觉 / 多模态' },
  { value: 'compute_async', label: '异步算力' },
];

const KIND_LABELS: Record<ModelKind, string> = {
  llm: '对话 LLM',
  embedding: '向量 Embedding',
  rerank: '重排 Rerank',
  ml_sync: '预测 / ML',
  compute_async: '异步算力',
};

const ADAPTER_OPTIONS: { value: AdapterType; label: string; kinds: ModelKind[] }[] = [
  { value: 'openai_chat', label: 'OpenAI 兼容 Chat (openai_chat)', kinds: ['llm'] },
  { value: 'anthropic_messages', label: 'Anthropic Messages (anthropic_messages)', kinds: ['llm'] },
  { value: 'ollama_chat', label: 'Ollama Chat (ollama_chat)', kinds: ['llm'] },
  { value: 'openai_embeddings', label: 'OpenAI Embeddings (openai_embeddings)', kinds: ['embedding'] },
  { value: 'ollama_embeddings', label: 'Ollama Embeddings (ollama_embeddings)', kinds: ['embedding'] },
  { value: 'cohere_rerank', label: 'Cohere / BGE Rerank (cohere_rerank)', kinds: ['rerank'] },
  { value: 'kserve_v2', label: 'KServe v2 / Triton (kserve_v2)', kinds: ['ml_sync'] },
  { value: 'rest_mapped', label: '通用 REST 映射 (rest_mapped)', kinds: ['ml_sync', 'llm', 'embedding', 'rerank', 'compute_async'] },
  { value: 'rengu_envelope_v1', label: '仁谷信封同步 (rengu_envelope_v1)', kinds: ['ml_sync'] },
  { value: 'rengu_job_v1', label: '仁谷异步作业 (rengu_job_v1)', kinds: ['compute_async'] },
];

const AUTH_OPTIONS: { value: ModelAuthType; label: string }[] = [
  { value: 'none', label: '无认证' },
  { value: 'bearer', label: 'Bearer Token' },
  { value: 'api_key', label: 'API Key 请求头' },
  { value: 'basic', label: 'Basic 认证' },
  { value: 'hmac', label: 'HMAC 签名密钥' },
];

const ROUTE_SLOTS: { slot: RouteSlot; label: string; alias: string; kinds: ModelKind[] }[] = [
  { slot: 'qa', label: '智能问答主模型', alias: 'qa_chat', kinds: ['llm'] },
  { slot: 'fast', label: '快速分流模型', alias: 'qa_fast', kinds: ['llm'] },
  { slot: 'ontology', label: '本体构建模型', alias: 'build_chat', kinds: ['llm'] },
  { slot: 'reasoning', label: '深度推理 / 函数默认', alias: 'function_default', kinds: ['llm'] },
  { slot: 'vision', label: '视觉与多模态', alias: 'function_vision', kinds: ['llm'] },
  { slot: 'embedding', label: '向量检索 Embedding', alias: 'embedding', kinds: ['embedding'] },
  { slot: 'rerank', label: '检索重排 Rerank', alias: 'rerank', kinds: ['rerank'] },
];

const columns = [
  { title: '模型名称 / 标识', key: 'name', width: 144, ellipsis: true },
  { title: '类别', key: 'kind', width: 88 },
  { title: '适配器协议', key: 'adapter', width: 104, ellipsis: true },
  { title: '作用域 / 边界', key: 'scopeBoundary', width: 92 },
  { title: '健康与延迟', key: 'health', width: 84 },
  { title: '操作', key: 'actions', width: 228 },
];

const filteredEndpoints = computed(() => {
  const term = kw.value.trim().toLowerCase();
  return endpoints.value.filter((ep) => {
    if (kindFilter.value === 'vision') {
      if (!ep.capabilities?.vision) return false;
    } else if (kindFilter.value !== 'all' && ep.modelKind !== kindFilter.value) {
      return false;
    }
    if (!term) return true;
    return (
      ep.name.toLowerCase().includes(term) ||
      ep.modelKey.toLowerCase().includes(term) ||
      (ep.provider || '').toLowerCase().includes(term) ||
      ep.adapterType.toLowerCase().includes(term)
    );
  });
});

const healthTone = (status: ModelEndpoint['healthStatus']): StatusTone =>
  status === 'ok' ? 'normal' : status === 'error' ? 'error' : 'draft';
const healthText = (status: ModelEndpoint['healthStatus']) =>
  status === 'ok' ? '正常' : status === 'error' ? '异常' : '未测';

let loadSeq = 0;
async function loadEndpoints() {
  if (!realMode) return;
  const seq = ++loadSeq;
  const ctx = contextKey();
  loading.value = true;
  loadError.value = '';
  try {
    const res = await listModels();
    if (seq !== loadSeq || ctx !== contextKey()) return;
    endpoints.value = res.items;
  } catch (e) {
    if (seq === loadSeq && ctx === contextKey()) loadError.value = errText(e);
  } finally {
    if (seq === loadSeq && ctx === contextKey()) loading.value = false;
  }
}

// ---------- Routes ----------
interface RouteDraft {
  overrideVersion?: number;
  slot: RouteSlot;
  scope: ModelScope;
  primaryModelKey: string;
  fallbackModelKeys: string[];
}

const routesLoading = shallowRef(false);
const routesError = shallowRef('');
const savingSlot = shallowRef<RouteSlot | ''>('');
const routeDrafts = reactive<Record<RouteSlot, RouteDraft>>({
  qa: { slot: 'qa', scope: 'ontology', primaryModelKey: '', fallbackModelKeys: [] },
  fast: { slot: 'fast', scope: 'ontology', primaryModelKey: '', fallbackModelKeys: [] },
  ontology: { slot: 'ontology', scope: 'ontology', primaryModelKey: '', fallbackModelKeys: [] },
  reasoning: { slot: 'reasoning', scope: 'ontology', primaryModelKey: '', fallbackModelKeys: [] },
  vision: { slot: 'vision', scope: 'ontology', primaryModelKey: '', fallbackModelKeys: [] },
  embedding: { slot: 'embedding', scope: 'ontology', primaryModelKey: '', fallbackModelKeys: [] },
  rerank: { slot: 'rerank', scope: 'ontology', primaryModelKey: '', fallbackModelKeys: [] },
});

let routeSeq = 0;
async function loadRoutes() {
  if (!realMode) return;
  const seq = ++routeSeq;
  const ctx = contextKey();
  routesLoading.value = true;
  routesError.value = '';
  try {
    const res = await listModelRoutes();
    if (seq !== routeSeq || ctx !== contextKey()) return;
    for (const meta of ROUTE_SLOTS) {
      const hit: ModelRoute | undefined = res.items.find((r) => r.slot === meta.slot);
      routeDrafts[meta.slot] = {
        overrideVersion: hit?.scope === 'ontology' ? hit.lockVersion : undefined,
        slot: meta.slot,
        scope: hit?.scope ?? 'ontology',
        primaryModelKey: hit?.primaryModelKey ?? '',
        fallbackModelKeys: [...(hit?.fallbackModelKeys ?? [])],
      };
    }
  } catch (e) {
    if (seq === routeSeq && ctx === contextKey()) routesError.value = errText(e);
  } finally {
    if (seq === routeSeq && ctx === contextKey()) routesLoading.value = false;
  }
}

function slotModelOptions(slotMeta: (typeof ROUTE_SLOTS)[number]) {
  return endpoints.value
    .filter((ep) => ep.status === 'active' && (slotMeta.kinds.includes(ep.modelKind) || (slotMeta.slot === 'vision' && ep.capabilities?.vision)))
    .map((ep) => ({
      value: ep.modelKey,
      label: `${ep.name}（${ep.modelKey}）`,
    }));
}

async function handleSaveRoute(slot: RouteSlot) {
  if (props.readonly || savingSlot.value) return;
  const draft = routeDrafts[slot];
  if (!draft.primaryModelKey) {
    message.warning('请先选择主模型');
    return;
  }
  savingSlot.value = slot;
  try {
    const saved = await saveModelRoute({
      slot,
      scope: draft.scope,
      primaryModelKey: draft.primaryModelKey,
      fallbackModelKeys: draft.fallbackModelKeys.filter((k) => k && k !== draft.primaryModelKey),
      policy: {},
    });
    routeDrafts[slot].scope = saved.scope ?? 'ontology';
    routeDrafts[slot].overrideVersion = saved.scope === 'ontology' ? saved.lockVersion : undefined;
    routeDrafts[slot].primaryModelKey = saved.primaryModelKey;
    routeDrafts[slot].fallbackModelKeys = [...(saved.fallbackModelKeys ?? [])];
    message.success('路由槽位已保存');
  } catch (e) {
    message.error(errText(e));
  } finally {
    savingSlot.value = '';
  }
}
async function inherit(slot: RouteSlot) {
  const version=routeDrafts[slot].overrideVersion;
  if (!version || props.readonly || savingSlot.value) return;
  savingSlot.value=slot;
  try {
    await inheritModelRoute(slot,version);
    await loadRoutes();
    message.success('已恢复默认模型路由');
  } catch(e) { message.error(errText(e)); }
  finally { savingSlot.value=''; }
}

watch(
  contextKey,
  () => {
    void loadEndpoints();
    void loadRoutes();
  },
  { immediate: true },
);

// ---------- Create / Edit Drawer ----------
interface ExtractRow {
  field: string;
  path: string;
}

const drawerOpen = shallowRef(false);
const editingKey = shallowRef<string | null>(null);
const editingCode = shallowRef<string | null>(null);
const editingHasSecret = shallowRef(false);
const savingModel = shallowRef(false);
const drawerError = shallowRef('');
const pendingCidr = shallowRef('');
const pendingExtractField = shallowRef('');
const pendingExtractPath = shallowRef('');

const modelForm = reactive({
  modelKey: '',
  name: '',
  description: '',
  scope: 'ontology' as ModelScope,
  modelKind: 'llm' as ModelKind,
  adapterType: 'openai_chat' as AdapterType,
  provider: '',
  baseUrl: 'https://',
  modelName: '',
  authType: 'bearer' as ModelAuthType,
  authHeader: 'Authorization',
  authSecret: '',
  dataBoundary: 'internal_only' as DataBoundary,
  fallbackModelKey: '' as string,
  status: 'active' as ModelStatus,
  networkAllowlist: [] as string[],
  capVision: false,
  capJsonMode: true,
  capTools: true,
  cfgPath: '',
  cfgTimeoutS: 30,
  cfgTemperature: 0.2,
  cfgMaxTokens: 2048,
  cfgSystemPrompt: '',
  cfgKserveVersion: '',
  cfgRevision: '1',
  cfgRequestMappingText: '{\n  "input": "{{input}}"\n}',
  cfgResponseExtractMode: 'path' as 'path' | 'map',
  cfgResponseExtractPath: '$',
  cfgResponseExtractMap: [] as ExtractRow[],
});

const adapterOptionsForKind = computed(() =>
  ADAPTER_OPTIONS.filter((opt) => opt.kinds.includes(modelForm.modelKind)),
);

const fallbackOptions = computed(() =>
  endpoints.value
    .filter((ep) => ep.modelKey !== editingKey.value && ep.status === 'active')
    .map((ep) => ({ value: ep.modelKey, label: `${ep.name}（${ep.modelKey}）` })),
);

function onKindChange(nextKind: unknown) {
  const k = nextKind as ModelKind;
  modelForm.modelKind = k;
  const matching = ADAPTER_OPTIONS.filter((o) => o.kinds.includes(k));
  if (!matching.some((o) => o.value === modelForm.adapterType) && matching[0]) {
    modelForm.adapterType = matching[0].value;
  }
}

function resetModelForm() {
  Object.assign(modelForm, {
    modelKey: '',
    name: '',
    description: '',
    scope: 'ontology' as ModelScope,
    modelKind: 'llm' as ModelKind,
    adapterType: 'openai_chat' as AdapterType,
    provider: '',
    baseUrl: 'https://',
    modelName: '',
    authType: 'bearer' as ModelAuthType,
    authHeader: 'Authorization',
    authSecret: '',
    dataBoundary: 'internal_only' as DataBoundary,
    fallbackModelKey: '',
    status: 'active' as ModelStatus,
    networkAllowlist: [] as string[],
    capVision: false,
    capJsonMode: true,
    capTools: true,
    cfgPath: '',
    cfgTimeoutS: 30,
    cfgTemperature: 0.2,
    cfgMaxTokens: 2048,
    cfgSystemPrompt: '',
    cfgKserveVersion: '',
    cfgRevision: '1',
    cfgRequestMappingText: '{\n  "input": "{{input}}"\n}',
    cfgResponseExtractMode: 'path' as 'path' | 'map',
    cfgResponseExtractPath: '$',
    cfgResponseExtractMap: [] as ExtractRow[],
  });
  pendingCidr.value = '';
  pendingExtractField.value = '';
  pendingExtractPath.value = '';
  drawerError.value = '';
}

function openCreateDrawer() {
  editingKey.value = null;
  editingCode.value = null;
  editingHasSecret.value = false;
  resetModelForm();
  drawerOpen.value = true;
}

function openEditDrawer(ep: ModelEndpoint) {
  resetModelForm();
  editingKey.value = ep.modelKey;
  editingCode.value = ep.code;
  editingHasSecret.value = ep.hasSecret;
  const cfg = ep.adapterConfig ?? {};
  const ext = cfg.responseExtract;
  const isMap = !!ext && typeof ext === 'object' && !Array.isArray(ext);
  Object.assign(modelForm, {
    modelKey: ep.modelKey,
    name: ep.name,
    description: ep.description || '',
    scope: ep.scope,
    modelKind: ep.modelKind,
    adapterType: ep.adapterType,
    provider: ep.provider || '',
    baseUrl: ep.baseUrl,
    modelName: ep.modelName || '',
    authType: ep.authType,
    authHeader: ep.authHeader || 'Authorization',
    authSecret: '',
    dataBoundary: ep.dataBoundary,
    fallbackModelKey: ep.fallbackModelKey || '',
    status: ep.status,
    networkAllowlist: [...(ep.networkAllowlist ?? [])],
    capVision: Boolean(ep.capabilities?.vision),
    capJsonMode: Boolean(ep.capabilities?.jsonMode ?? true),
    capTools: Boolean(ep.capabilities?.tools ?? true),
    cfgPath: typeof cfg.path === 'string' ? cfg.path : '',
    cfgTimeoutS: typeof cfg.timeoutS === 'number' ? cfg.timeoutS : 30,
    cfgTemperature: typeof cfg.temperature === 'number' ? cfg.temperature : 0.2,
    cfgMaxTokens: typeof cfg.maxTokens === 'number' ? cfg.maxTokens : 2048,
    cfgSystemPrompt: typeof cfg.systemPrompt === 'string' ? cfg.systemPrompt : '',
    cfgKserveVersion: typeof cfg.modelVersion === 'string' ? cfg.modelVersion : '',
    cfgRevision: typeof cfg.revision === 'string' ? cfg.revision : '1',
    cfgRequestMappingText: cfg.requestMapping !== undefined ? JSON.stringify(cfg.requestMapping, null, 2) : '{\n  "input": "{{input}}"\n}',
    cfgResponseExtractMode: isMap ? 'map' : 'path',
    cfgResponseExtractPath: typeof ext === 'string' ? ext : '$',
    cfgResponseExtractMap: isMap
      ? Object.entries(ext as Record<string, unknown>).map(([field, path]) => ({ field, path: String(path ?? '') }))
      : [],
  });
  drawerOpen.value = true;
}

function commitPendingCidr() {
  const raw = pendingCidr.value.trim();
  if (!raw) return;
  for (const part of raw.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean)) {
    if (!modelForm.networkAllowlist.includes(part)) modelForm.networkAllowlist.push(part);
  }
  pendingCidr.value = '';
}

function commitPendingExtractRow() {
  const field = pendingExtractField.value.trim();
  const path = pendingExtractPath.value.trim();
  if (!field && !path) return;
  if (field && path) {
    modelForm.cfgResponseExtractMap.push({ field, path });
    pendingExtractField.value = '';
    pendingExtractPath.value = '';
  }
}

async function handleSaveModel() {
  if (props.readonly || savingModel.value) return;
  // Zero-drop primary submit: auto-commit pending inline inputs
  commitPendingCidr();
  commitPendingExtractRow();
  drawerError.value = '';

  const key = modelForm.modelKey.trim();
  if (!/^[a-zA-Z][a-zA-Z0-9_.-]{1,126}$/.test(key)) {
    drawerError.value = 'modelKey 须以英文字母开头，仅含字母、数字、点、横杠或下划线（2–127 位）';
    return;
  }
  if (!modelForm.name.trim()) {
    drawerError.value = '请填写模型名称';
    return;
  }
  if (!/^https?:\/\/\S+/.test(modelForm.baseUrl.trim())) {
    drawerError.value = 'Base URL 须为合法的 http:// 或 https:// 地址';
    return;
  }

  const adapterConfig: Record<string, unknown> = {
    timeoutS: modelForm.cfgTimeoutS,
  };
  if (modelForm.cfgPath.trim()) adapterConfig.path = modelForm.cfgPath.trim();

  if (modelForm.adapterType === 'rest_mapped') {
    const rawTpl = modelForm.cfgRequestMappingText.trim();
    if (rawTpl) {
      try {
        adapterConfig.requestMapping = JSON.parse(rawTpl);
      } catch {
        drawerError.value = '请求模板 requestMapping 须为合法 JSON';
        return;
      }
    }
    if (modelForm.cfgResponseExtractMode === 'path') {
      if (modelForm.cfgResponseExtractPath.trim() && modelForm.cfgResponseExtractPath.trim() !== '$') {
        adapterConfig.responseExtract = modelForm.cfgResponseExtractPath.trim();
      }
    } else {
      const mapObj: Record<string, string> = {};
      for (const row of modelForm.cfgResponseExtractMap) {
        if (row.field.trim() && row.path.trim()) mapObj[row.field.trim()] = row.path.trim();
      }
      if (Object.keys(mapObj).length) adapterConfig.responseExtract = mapObj;
    }
  } else if (modelForm.adapterType === 'kserve_v2') {
    if (modelForm.cfgKserveVersion.trim()) {
      adapterConfig.modelVersion = modelForm.cfgKserveVersion.trim();
      if (!adapterConfig.path && modelForm.modelName.trim()) {
        adapterConfig.path = `/v2/models/${modelForm.modelName.trim()}/versions/${modelForm.cfgKserveVersion.trim()}/infer`;
      }
    }
  } else if (modelForm.adapterType === 'rengu_envelope_v1' || modelForm.adapterType === 'rengu_job_v1') {
    adapterConfig.revision = modelForm.cfgRevision.trim() || '1';
  } else if (modelForm.modelKind === 'llm') {
    adapterConfig.temperature = modelForm.cfgTemperature;
    adapterConfig.maxTokens = modelForm.cfgMaxTokens;
    if (modelForm.cfgSystemPrompt.trim()) adapterConfig.systemPrompt = modelForm.cfgSystemPrompt.trim();
  }

  const body: ModelEndpointIn = {
    modelKey: key,
    name: modelForm.name.trim(),
    description: modelForm.description.trim(),
    scope: modelForm.scope,
    modelKind: modelForm.modelKind,
    adapterType: modelForm.adapterType,
    provider: modelForm.provider.trim(),
    baseUrl: modelForm.baseUrl.trim(),
    modelName: modelForm.modelName.trim(),
    capabilities: {
      vision: modelForm.capVision,
      jsonMode: modelForm.capJsonMode,
      tools: modelForm.capTools,
    },
    adapterConfig,
    authType: modelForm.authType,
    authHeader: modelForm.authHeader.trim() || 'Authorization',
    ...(modelForm.authSecret.trim() ? { authSecret: modelForm.authSecret.trim() } : {}),
    networkAllowlist: [...modelForm.networkAllowlist],
    dataBoundary: modelForm.dataBoundary,
    fallbackModelKey: modelForm.fallbackModelKey || null,
    status: modelForm.status,
  };

  savingModel.value = true;
  try {
    if (editingCode.value || editingKey.value) {
      await updateModel(editingCode.value || editingKey.value!, body);
      message.success(`已更新模型：${body.name}`);
    } else {
      await createModel(body);
      message.success(`已注册模型：${body.name}`);
    }
    modelForm.authSecret = '';
    drawerOpen.value = false;
    await loadEndpoints();
  } catch (e) {
    drawerError.value = errText(e);
  } finally {
    savingModel.value = false;
  }
}

async function handleDeleteModel(ep: ModelEndpoint) {
  if (props.readonly) return;
  try {
    await deleteModel(ep.code || ep.modelKey);
    message.success(`已删除模型：${ep.name}`);
    await loadEndpoints();
    await loadRoutes();
  } catch (e) {
    message.error(errText(e));
  }
}

// ---------- Test Connection Modal ----------
const testModalOpen = shallowRef(false);
const testTarget = shallowRef<ModelEndpoint | null>(null);
const testInputText = shallowRef('{}');
const testingModel = shallowRef(false);
const testResult = ref<ModelTestResult | null>(null);

function defaultTestSample(ep: ModelEndpoint): Record<string, unknown> {
  if (ep.modelKind === 'llm') return { prompt: '请回复 OK' };
  if (ep.modelKind === 'embedding') return { texts: ['语义检索连通性测试'] };
  if (ep.modelKind === 'rerank') return { query: '缺货预警', documents: ['华东仓缺货告警', '常规巡检完成'] };
  return { ping: 1 };
}

function openTestModal(ep: ModelEndpoint) {
  testTarget.value = ep;
  testInputText.value = JSON.stringify(defaultTestSample(ep), null, 2);
  testResult.value = null;
  testModalOpen.value = true;
}

async function runTestModal() {
  const ep = testTarget.value;
  if (!ep || testingModel.value) return;
  let parsed: Record<string, unknown>;
  try {
    const val = JSON.parse(testInputText.value);
    if (!val || typeof val !== 'object' || Array.isArray(val)) throw new Error();
    parsed = val as Record<string, unknown>;
  } catch {
    message.error('测试输入须为合法 JSON 对象');
    return;
  }
  testingModel.value = true;
  testResult.value = null;
  try {
    const res = await testModelEndpoint(ep.code || ep.modelKey, parsed);
    testResult.value = res;
    void loadEndpoints();
  } catch (e) {
    testResult.value = { ok: false, errorCode: 'REQUEST_FAILED', errorMessage: errText(e) };
  } finally {
    testingModel.value = false;
  }
}

// ---------- Generate Function Modal ----------
interface FeatureMapRow {
  feature: string;
  prop: string;
}

const genModalOpen = shallowRef(false);
const genTarget = shallowRef<ModelEndpoint | null>(null);
const genLoading = shallowRef(false);
const genError = shallowRef('');
const genCreatedId = shallowRef('');
const objectTypeOptions = ref<{ value: string; label: string; props: { value: string; label: string }[] }[]>([]);
const objectPropsByType = ref<Record<string, { value: string; label: string }[]>>({});
const objectPropsLoading = shallowRef(false);
let objectPropsSeq = 0;
const pendingFeature = shallowRef('');
const pendingProp = shallowRef('');

const genForm = reactive({
  functionName: '',
  title: '',
  description: '',
  objectType: '' as string,
  featureRows: [] as FeatureMapRow[],
});

const selectedObjectProps = computed(() => {
  const code = genForm.objectType;
  if (!code) return [];
  const fetched = objectPropsByType.value[code];
  if (fetched) return fetched;
  return objectTypeOptions.value.find((o) => o.value === code)?.props ?? [];
});

watch(contextKey, () => {
  objectPropsSeq += 1;
  objectTypeOptions.value = [];
  objectPropsByType.value = {};
  objectPropsLoading.value = false;
});

async function loadObjectTypeProperties(code: string) {
  if (!code || !realMode) return;
  if (Object.prototype.hasOwnProperty.call(objectPropsByType.value, code)) return;
  const seq = ++objectPropsSeq;
  const ctx = contextKey();
  objectPropsLoading.value = true;
  try {
    const res = await listOntologyObjectTypeProperties(code);
    if (seq !== objectPropsSeq || ctx !== contextKey()) return;
    const mapped = (res.items ?? [])
      .filter((p) => Boolean(p.api))
      .map((p) => ({
        value: p.api,
        label: p.name && p.name !== p.api ? `${p.name}（${p.api}）` : p.api,
      }));
    objectPropsByType.value = { ...objectPropsByType.value, [code]: mapped };
  } catch {
    /* ignore: fallback to manual property input */
  } finally {
    if (seq === objectPropsSeq && ctx === contextKey()) {
      objectPropsLoading.value = false;
    }
  }
}

watch(
  () => genForm.objectType,
  (code) => {
    pendingProp.value = '';
    if (code) void loadObjectTypeProperties(code);
  },
);

async function ensureObjectTypesLoaded() {
  if (objectTypeOptions.value.length || !realMode) return;
  const ctx = contextKey();
  try {
    const res = await listOntologyObjectTypesBrief();
    if (ctx !== contextKey()) return;
    objectTypeOptions.value = (res.items ?? []).map((item) => ({
      value: item.id,
      label: `${item.name}（${item.id}）`,
      props: (item.properties ?? []).map((p) => ({ value: p.api, label: `${p.name}（${p.api}）` })),
    }));
  } catch {
    /* ignore */
  }
}

function openGenerateModal(ep: ModelEndpoint) {
  genTarget.value = ep;
  const safeName = `fn_${ep.modelKey.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '')}`.slice(0, 56);
  genForm.functionName = /^[a-z][a-z0-9_]{1,62}$/.test(safeName) ? safeName : 'fn_model_predict';
  genForm.title = `${ep.name}调用函数`.slice(0, 78);
  genForm.description = `封装模型 ${ep.name}（${ep.modelKey}）`;
  genForm.objectType = '';
  genForm.featureRows = [];
  pendingFeature.value = '';
  pendingProp.value = '';
  genError.value = '';
  genCreatedId.value = '';
  genModalOpen.value = true;
  void ensureObjectTypesLoaded();
}

function commitPendingFeature() {
  const f = pendingFeature.value.trim();
  const p = pendingProp.value.trim();
  if (f && p) {
    genForm.featureRows.push({ feature: f, prop: p });
    pendingFeature.value = '';
    pendingProp.value = '';
  }
}

async function handleGenerateFunction() {
  const ep = genTarget.value;
  if (!ep || genLoading.value || props.readonly) return;
  commitPendingFeature();
  genError.value = '';
  if (!/^[a-z][a-z0-9_]{1,62}$/.test(genForm.functionName.trim())) {
    genError.value = '函数标识须为小写英文字母开头的蛇形命名';
    return;
  }
  if (!genForm.title.trim()) {
    genError.value = '请填写函数中文名';
    return;
  }
  const featureMapping: Record<string, string> = {};
  for (const row of genForm.featureRows) {
    if (row.feature.trim() && row.prop.trim()) {
      featureMapping[row.feature.trim()] = row.prop.trim();
    }
  }
  genLoading.value = true;
  try {
    const res = await generateModelFunction(ep.modelKey, {
      functionName: genForm.functionName.trim(),
      title: genForm.title.trim(),
      description: genForm.description.trim(),
      objectType: genForm.objectType || null,
      featureMapping,
    });
    const fnId = typeof res.function?.id === 'string' ? res.function.id : '';
    genCreatedId.value = fnId;
    message.success(`已生成本体函数：${genForm.title.trim()}`);
  } catch (e) {
    genError.value = errText(e);
  } finally {
    genLoading.value = false;
  }
}

function openGeneratedFunction() {
  const id = genCreatedId.value;
  genModalOpen.value = false;
  void router.push({ path: '/build/ontology/functions', query: id ? { fn: id } : undefined });
}
</script>

<template>
  <div class="mh-root">
    <div class="mh-topbar">
      <a-segmented
        v-model:value="activeSection"
        :options="[
          { value: 'endpoints', label: `模型注册表 (${endpoints.length})` },
          { value: 'routes', label: '默认路由槽位' },
        ]"
      />
      <div class="mh-actions">
        <a-button size="small" :loading="loading || routesLoading" @click="activeSection === 'endpoints' ? loadEndpoints() : loadRoutes()">
          <template #icon><ReloadOutlined /></template>
          刷新
        </a-button>
        <a-tooltip v-if="activeSection === 'endpoints'" :title="reason">
          <a-button type="primary" size="small" :disabled="readonly || !realMode" @click="openCreateDrawer">
            <template #icon><PlusOutlined /></template>
            注册模型
          </a-button>
        </a-tooltip>
      </div>
    </div>

    <a-alert v-if="!realMode" type="info" show-icon message="当前为离线演示模式，切换真接口模式后可管理模型中心。" />

    <!-- 模型注册表 -->
    <template v-else-if="activeSection === 'endpoints'">
      <div class="mh-filterbar">
        <div class="mh-kind-tabs" role="tablist" aria-label="模型类别筛选">
          <button
            v-for="tab in KIND_TABS"
            :key="tab.value"
            type="button"
            role="tab"
            class="mh-kind-pill"
            :class="{ active: kindFilter === tab.value }"
            :aria-selected="kindFilter === tab.value"
            @click="kindFilter = tab.value"
          >
            {{ tab.label }}
          </button>
        </div>
        <a-input-search v-model:value="kw" placeholder="搜索名称 / modelKey / 厂商" allow-clear class="mh-search" />
      </div>

      <a-alert v-if="loadError" type="error" show-icon :message="loadError">
        <template #action><a-button size="small" @click="loadEndpoints">重试</a-button></template>
      </a-alert>

      <div class="mh-table-wrap paged-scroll">
        <a-table
          size="small"
          row-key="id"
          table-layout="fixed"
          :columns="columns"
          :data-source="filteredEndpoints"
          :loading="loading"
          :pagination="false"
          :scroll="{ x: 740 }"
          :locale="{ emptyText: '暂无已注册模型' }"
        >
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'name'">
              <div class="mh-name-cell">
                <span class="mh-name" :class="{ disabled: record.status !== 'active' }" :title="record.name">{{ record.name }}</span>
                <span class="mh-key num" :title="record.modelKey">{{ record.modelKey }}</span>
              </div>
            </template>
            <template v-else-if="column.key === 'kind'">
              <div class="mh-chips">
                <TypeBadge :text="KIND_LABELS[record.modelKind as ModelKind] || record.modelKind" />
                <span v-if="record.capabilities?.vision" class="mh-mini-chip">多模态</span>
              </div>
            </template>
            <template v-else-if="column.key === 'adapter'">
              <span class="num c-2" :title="`${record.adapterType}${record.modelName ? ' · ' + record.modelName : ''}`">
                {{ record.adapterType }}
              </span>
            </template>
            <template v-else-if="column.key === 'scopeBoundary'">
              <div class="mh-name-cell">
                <span class="c-2">{{ record.scope === 'platform' ? '平台共享' : '本本体' }}</span>
                <span class="t-12" :class="record.dataBoundary === 'external_cloud' ? 'c-warning' : 'c-3'">
                  {{ record.dataBoundary === 'external_cloud' ? '外网云端' : '本地/私有' }}
                </span>
              </div>
            </template>
            <template v-else-if="column.key === 'health'">
              <div class="mh-health-cell" :title="record.lastError || ''">
                <StatusDot :tone="healthTone(record.healthStatus)" :text="healthText(record.healthStatus)" />
                <span v-if="record.lastLatencyMs != null" class="num c-3 t-12">{{ record.lastLatencyMs }} ms</span>
              </div>
            </template>
            <template v-else-if="column.key === 'actions'">
              <div class="mh-row-actions">
                <button type="button" class="ui-text-btn mh-action-btn" @click="openTestModal(record)">
                  <ApiOutlined />测试连通
                </button>
                <button type="button" class="ui-text-btn mh-action-btn" :disabled="readonly || record.status !== 'active'" @click="openGenerateModal(record)">
                  <CodeOutlined />生成函数
                </button>
                <button type="button" class="ui-text-btn mh-action-btn" :disabled="readonly" @click="openEditDrawer(record)">
                  <EditOutlined />编辑
                </button>
                <a-popconfirm title="删除该模型端点？" ok-text="删除" cancel-text="取消" @confirm="handleDeleteModel(record)">
                  <button type="button" class="ui-text-btn mh-action-btn mh-danger" :disabled="readonly">
                    <DeleteOutlined />删除
                  </button>
                </a-popconfirm>
              </div>
            </template>
          </template>
        </a-table>
      </div>
    </template>

    <!-- 默认路由槽位 -->
    <template v-else>
      <a-alert v-if="routesError" type="error" show-icon :message="routesError" />
      <div class="mh-routes-grid">
        <div v-for="meta in ROUTE_SLOTS" :key="meta.slot" class="mh-route-card">
          <div class="mh-route-head">
            <div class="mh-route-title">
              <span class="fw-600 c-1">{{ meta.label }}</span>
              <span class="mh-key num">{{ meta.slot }} / {{ meta.alias }}</span>
            </div>
            <span class="t-12 c-3">{{ routeDrafts[meta.slot].scope === 'platform' ? '继承平台' : '本本体覆盖' }}</span>
          </div>
          <div class="mh-route-controls">
            <a-select
              v-model:value="routeDrafts[meta.slot].primaryModelKey"
              :disabled="readonly || savingSlot === meta.slot"
              :options="slotModelOptions(meta)"
              show-search
              option-filter-prop="label"
              placeholder="选择主模型"
              class="mh-route-sel"
            />
            <a-select
              v-model:value="routeDrafts[meta.slot].fallbackModelKeys"
              mode="multiple"
              :max-tag-count="2"
              :disabled="readonly || savingSlot === meta.slot"
              :options="slotModelOptions(meta).filter(o => o.value !== routeDrafts[meta.slot].primaryModelKey)"
              placeholder="备选降级模型（可选）"
              class="mh-route-fb"
            />
            <a-button
              type="primary"
              size="small"
              :loading="savingSlot === meta.slot"
              :disabled="readonly || !routeDrafts[meta.slot].primaryModelKey"
              @click="handleSaveRoute(meta.slot)"
            >
              保存
            </a-button>
            <a-button v-if="routeDrafts[meta.slot].overrideVersion" size="small" :disabled="readonly || !!savingSlot" @click="inherit(meta.slot)">恢复默认</a-button>
          </div>
        </div>
      </div>
    </template>

    <!-- 注册 / 编辑模型抽屉 -->
    <a-drawer
      :open="drawerOpen"
      :width="'min(660px, 96vw)'"
      :title="editingKey ? `编辑模型 · ${editingKey}` : '注册模型端点'"
      :closable="!savingModel"
      :mask-closable="!savingModel"
      @close="!savingModel && (drawerOpen = false)"
    >
      <a-alert v-if="drawerError" type="error" show-icon :message="drawerError" class="ui-mb-12" />
      <a-form layout="vertical" :disabled="readonly || savingModel" class="mh-form">
        <div class="mh-grid2">
          <a-form-item label="模型标识 (modelKey)" required>
            <a-input v-model:value="modelForm.modelKey" :disabled="!!editingKey" class="num" placeholder="如 deepseek_v3 / bge_m3 / defect_xgb" />
          </a-form-item>
          <a-form-item label="显示名称" required>
            <a-input v-model:value="modelForm.name" :maxlength="128" placeholder="如 DeepSeek V3 私有部署" />
          </a-form-item>
          <a-form-item label="模型类别" required>
            <a-select
              :value="modelForm.modelKind"
              :options="Object.entries(KIND_LABELS).map(([value, label]) => ({ value, label }))"
              @change="onKindChange"
            />
          </a-form-item>
          <a-form-item label="协议适配器" required>
            <a-select v-model:value="modelForm.adapterType" :options="adapterOptionsForKind" />
          </a-form-item>
          <a-form-item label="作用域">
            <a-radio-group
              v-model:value="modelForm.scope"
              :disabled="!!editingKey"
              :options="[{ value: 'ontology', label: '本本体' }, { value: 'platform', label: '平台共享' }]"
            />
          </a-form-item>
          <a-form-item label="数据边界">
            <a-radio-group
              v-model:value="modelForm.dataBoundary"
              :options="[{ value: 'internal_only', label: '本地 / 私有' }, { value: 'external_cloud', label: '外网云端（自动脱敏）' }]"
            />
          </a-form-item>
          <a-form-item label="服务端 Base URL" required class="mh-span2">
            <a-input v-model:value="modelForm.baseUrl" class="num" placeholder="https://api.example.com/v1 或 http://10.0.0.8:8000" />
          </a-form-item>
          <a-form-item label="模型名 / 推理名 (modelName)">
            <a-input v-model:value="modelForm.modelName" class="num" placeholder="如 qwen2.5-72b / bge-m3 / churn_xgb" />
          </a-form-item>
          <a-form-item label="服务提供商 (provider)">
            <a-input v-model:value="modelForm.provider" placeholder="如 vllm / ollama / dashscope / triton" />
          </a-form-item>
        </div>

        <div class="mh-section-title">鉴权与降级</div>
        <div class="mh-grid2">
          <a-form-item label="认证方式">
            <a-select v-model:value="modelForm.authType" :options="AUTH_OPTIONS" />
          </a-form-item>
          <a-form-item label="认证请求头">
            <a-input v-model:value="modelForm.authHeader" :disabled="modelForm.authType === 'none'" class="num" placeholder="Authorization" />
          </a-form-item>
          <a-form-item v-if="modelForm.authType !== 'none'" label="API Key / 密钥" class="mh-span2">
            <a-input-password
              v-model:value="modelForm.authSecret"
              autocomplete="new-password"
              :placeholder="editingHasSecret ? '已加密保存，留空保持原密钥不变' : '粘贴密钥（保存后仅密文存储，不回显）'"
            />
          </a-form-item>
          <a-form-item label="降级备用模型">
            <a-select v-model:value="modelForm.fallbackModelKey" allow-clear show-search option-filter-prop="label" :options="fallbackOptions" placeholder="主模型 5xx 时自动切换" />
          </a-form-item>
          <a-form-item label="启用状态">
            <a-radio-group v-model:value="modelForm.status" :options="[{ value: 'active', label: '启用' }, { value: 'disabled', label: '停用' }]" />
          </a-form-item>
        </div>

        <a-form-item label="允许网段白名单 (CIDR，可选)">
          <div class="mh-inline-add">
            <a-input v-model:value="pendingCidr" class="num" placeholder="如 10.20.0.0/16，回车或点击添加" @press-enter.prevent="commitPendingCidr" />
            <a-button @click="commitPendingCidr">添加</a-button>
          </div>
          <div v-if="modelForm.networkAllowlist.length" class="mh-tag-list">
            <a-tag
              v-for="(cidr, idx) in modelForm.networkAllowlist"
              :key="cidr"
              closable
              @close="modelForm.networkAllowlist.splice(idx, 1)"
            >
              <span class="num">{{ cidr }}</span>
            </a-tag>
          </div>
        </a-form-item>

        <div class="mh-section-title">协议参数与能力</div>
        <div class="mh-cap-row">
          <label class="switch-field"><a-switch v-model:checked="modelForm.capVision" size="small" /><span>视觉 / 多模态</span></label>
          <label class="switch-field"><a-switch v-model:checked="modelForm.capJsonMode" size="small" /><span>JSON 结构化</span></label>
          <label class="switch-field"><a-switch v-model:checked="modelForm.capTools" size="small" /><span>工具调用</span></label>
        </div>

        <div class="mh-grid2">
          <a-form-item label="路径后缀覆盖 (可选)">
            <a-input v-model:value="modelForm.cfgPath" class="num" placeholder="留空使用协议默认路径" />
          </a-form-item>
          <a-form-item label="请求超时 (秒)">
            <a-input-number v-model:value="modelForm.cfgTimeoutS" :min="1" :max="180" class="ui-full" />
          </a-form-item>
        </div>

        <!-- Dynamic protocol fields: rest_mapped -->
        <template v-if="modelForm.adapterType === 'rest_mapped'">
          <a-form-item label="请求模板 requestMapping (JSON，支持 {{input.*}} / {{model}})">
            <a-textarea v-model:value="modelForm.cfgRequestMappingText" :rows="4" class="num" />
          </a-form-item>
          <a-form-item label="响应提取 responseExtract">
            <a-radio-group
              v-model:value="modelForm.cfgResponseExtractMode"
              :options="[{ value: 'path', label: '单 JSONPath 路径' }, { value: 'map', label: '多字段 JSONPath 映射' }]"
              class="ui-mb-8"
            />
            <a-input v-if="modelForm.cfgResponseExtractMode === 'path'" v-model:value="modelForm.cfgResponseExtractPath" class="num" placeholder="如 $.data.score 或 $.predictions[0]" />
            <div v-else class="mh-kv-list">
              <div v-for="(row, idx) in modelForm.cfgResponseExtractMap" :key="idx" class="mh-kv-row">
                <a-input v-model:value="row.field" placeholder="输出字段名" class="num" />
                <a-input v-model:value="row.path" placeholder="JSONPath 如 $.score" class="num" />
                <a-button type="link" danger size="small" @click="modelForm.cfgResponseExtractMap.splice(idx, 1)">移除</a-button>
              </div>
              <div class="mh-kv-row">
                <a-input v-model:value="pendingExtractField" placeholder="新字段名" class="num" />
                <a-input v-model:value="pendingExtractPath" placeholder="JSONPath 如 $.prob" class="num" @press-enter.prevent="commitPendingExtractRow" />
                <a-button size="small" @click="commitPendingExtractRow">添加</a-button>
              </div>
            </div>
          </a-form-item>
        </template>

        <!-- Dynamic protocol fields: kserve_v2 -->
        <template v-else-if="modelForm.adapterType === 'kserve_v2'">
          <div class="mh-grid2">
            <a-form-item label="KServe 模型版本 (可选)">
              <a-input v-model:value="modelForm.cfgKserveVersion" class="num" placeholder="如 1 或留空" />
            </a-form-item>
            <a-form-item label="推理端点预览">
              <span class="num t-12 c-2">
                /v2/models/{{ modelForm.modelName || '<modelName>' }}{{ modelForm.cfgKserveVersion ? `/versions/${modelForm.cfgKserveVersion}` : '' }}/infer
              </span>
            </a-form-item>
          </div>
        </template>

        <!-- Dynamic protocol fields: rengu_envelope / job -->
        <template v-else-if="modelForm.adapterType === 'rengu_envelope_v1' || modelForm.adapterType === 'rengu_job_v1'">
          <a-form-item label="固定修订号 (revision)">
            <a-input v-model:value="modelForm.cfgRevision" class="num" placeholder="1" />
          </a-form-item>
        </template>

        <!-- Dynamic protocol fields: LLM -->
        <template v-else-if="modelForm.modelKind === 'llm'">
          <div class="mh-grid2">
            <a-form-item label="默认采样温度">
              <a-input-number v-model:value="modelForm.cfgTemperature" :min="0" :max="2" :step="0.1" class="ui-full" />
            </a-form-item>
            <a-form-item label="Max Tokens">
              <a-input-number v-model:value="modelForm.cfgMaxTokens" :min="64" :max="128000" :step="256" class="ui-full" />
            </a-form-item>
          </div>
        </template>

        <a-form-item label="备注">
          <a-textarea v-model:value="modelForm.description" :rows="2" :maxlength="1000" />
        </a-form-item>
      </a-form>

      <template #footer>
        <div class="ui-drawer-foot">
          <a-button :disabled="savingModel" @click="drawerOpen = false">取消</a-button>
          <a-button type="primary" :loading="savingModel" :disabled="readonly" @click="handleSaveModel">
            {{ editingKey ? '保存修改' : '确认注册' }}
          </a-button>
        </div>
      </template>
    </a-drawer>

    <!-- 测试连通 Modal -->
    <a-modal
      :open="testModalOpen"
      centered
      :width="'min(640px, 94vw)'"
      :title="testTarget ? `测试连通 · ${testTarget.name} (${testTarget.modelKey})` : '测试模型连通'"
      @cancel="testModalOpen = false"
    >
      <div class="mh-test-wrap">
        <a-form-item label="样例输入 (JSON)">
          <a-textarea v-model:value="testInputText" :rows="5" class="num" />
        </a-form-item>
        <div v-if="testResult" class="mh-test-result">
          <div class="mh-test-head">
            <StatusDot :tone="testResult.ok ? 'normal' : 'error'" :text="testResult.ok ? '连通正常' : '调用失败'" />
            <span v-if="testResult.latencyMs != null" class="num c-2 t-12">延迟 {{ testResult.latencyMs }} ms</span>
            <span v-if="testResult.redactedFields?.length" class="c-warning t-12">
              已脱敏字段：{{ testResult.redactedFields.join('、') }}
            </span>
          </div>
          <a-alert
            v-if="!testResult.ok"
            type="error"
            show-icon
            :message="testResult.errorCode || 'ERROR'"
            :description="testResult.errorMessage"
          />
          <pre v-else class="mh-pre num">{{ JSON.stringify(testResult.output, null, 2) }}</pre>
        </div>
      </div>
      <template #footer>
        <a-button @click="testModalOpen = false">关闭</a-button>
        <a-button type="primary" :loading="testingModel" @click="runTestModal">
          <template #icon><ThunderboltOutlined /></template>
          发起探测
        </a-button>
      </template>
    </a-modal>

    <!-- 一键生成函数 Modal -->
    <a-modal
      :open="genModalOpen"
      centered
      :width="'min(620px, 94vw)'"
      :title="genTarget ? `一键生成函数 · ${genTarget.name}` : '一键生成本体函数'"
      @cancel="genModalOpen = false"
    >
      <a-alert v-if="genError" type="error" show-icon :message="genError" class="ui-mb-12" />
      <a-alert v-if="genCreatedId" type="success" show-icon :message="`函数已生成（${genCreatedId}）`" class="ui-mb-12">
        <template #action>
          <a-button size="small" type="primary" @click="openGeneratedFunction">前往函数工作台</a-button>
        </template>
      </a-alert>
      <a-form layout="vertical" :disabled="readonly || genLoading">
        <div class="mh-grid2">
          <a-form-item label="函数标识 (Python 名称)" required>
            <a-input v-model:value="genForm.functionName" class="num" placeholder="predict_order_risk" />
          </a-form-item>
          <a-form-item label="函数中文名" required>
            <a-input v-model:value="genForm.title" :maxlength="80" />
          </a-form-item>
        </div>
        <a-form-item label="绑定对象类型（可选，自动装配对象特征）">
          <a-select
            v-model:value="genForm.objectType"
            allow-clear
            show-search
            option-filter-prop="label"
            :options="objectTypeOptions"
            placeholder="留空则直接透传 payload 字典"
          />
        </a-form-item>
        <a-form-item v-if="genForm.objectType" label="特征字段映射（模型特征名 → 对象属性）">
          <div class="mh-kv-list">
            <div v-for="(row, idx) in genForm.featureRows" :key="idx" class="mh-kv-row">
              <a-input v-model:value="row.feature" placeholder="模型特征名" class="num" />
              <a-select
                v-if="selectedObjectProps.length || objectPropsLoading"
                v-model:value="row.prop"
                :loading="objectPropsLoading"
                show-search
                option-filter-prop="label"
                :options="selectedObjectProps"
                placeholder="对象属性"
              />
              <a-input v-else v-model:value="row.prop" placeholder="对象属性 API 名" class="num" />
              <a-button type="link" danger size="small" @click="genForm.featureRows.splice(idx, 1)">移除</a-button>
            </div>
            <div class="mh-kv-row">
              <a-input v-model:value="pendingFeature" placeholder="特征名如 avg_amount" class="num" />
              <a-select
                v-if="selectedObjectProps.length || objectPropsLoading"
                v-model:value="pendingProp"
                :loading="objectPropsLoading"
                show-search
                option-filter-prop="label"
                :options="selectedObjectProps"
                placeholder="选择对象属性"
              />
              <a-input v-else v-model:value="pendingProp" placeholder="对象属性名" class="num" @press-enter.prevent="commitPendingFeature" />
              <a-button size="small" @click="commitPendingFeature">添加</a-button>
            </div>
          </div>
        </a-form-item>
        <a-form-item label="函数说明">
          <a-textarea v-model:value="genForm.description" :rows="2" :maxlength="500" />
        </a-form-item>
      </a-form>
      <template #footer>
        <a-button @click="genModalOpen = false">关闭</a-button>
        <a-button type="primary" :loading="genLoading" :disabled="readonly" @click="handleGenerateFunction">生成函数</a-button>
      </template>
    </a-modal>
  </div>
</template>

<style scoped>
.mh-root {
  flex: 1;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: var(--detail-body-padding);
  overflow: auto;
}
.mh-topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.mh-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.mh-filterbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.mh-kind-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.mh-kind-pill {
  padding: 4px 12px;
  border: 1px solid var(--g5);
  border-radius: 999px;
  background: var(--surface-panel);
  color: var(--text-2);
  font-size: var(--font-secondary);
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}
.mh-kind-pill:hover {
  border-color: var(--brand);
  color: var(--text-1);
}
.mh-kind-pill.active {
  background: var(--brand-chip-bg);
  border-color: var(--brand);
  color: var(--brand-text);
  font-weight: 500;
}
.mh-search {
  width: 240px;
  max-width: 100%;
}
.mh-table-wrap {
  flex: 1;
  min-height: 0;
  overflow: auto;
  border: var(--border);
  border-radius: var(--radius);
  background: var(--surface-panel);
}
.mh-name-cell {
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.mh-name {
  color: var(--text-1);
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mh-name.disabled {
  color: var(--text-3);
}
.mh-key {
  font-family: var(--font-mono);
  font-size: var(--font-caption);
  color: var(--text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mh-chips {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.mh-mini-chip {
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--brand-chip-bg);
  color: var(--brand-text);
  font-size: var(--font-caption);
  white-space: nowrap;
}
.mh-row-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  white-space: nowrap;
}
.mh-action-btn {
  font-size: var(--font-caption);
  gap: 3px;
  white-space: nowrap;
}
.mh-health-cell {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.mh-danger {
  color: var(--error);
}
.mh-danger:hover:not(:disabled) {
  color: var(--error);
}
.mh-routes-grid {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.mh-route-card {
  padding: 14px 16px;
  border: var(--border);
  border-radius: var(--radius);
  background: var(--surface-subtle);
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.mh-route-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.mh-route-title {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}
.mh-route-controls {
  display: grid;
  grid-template-columns: minmax(220px, 1.2fr) minmax(220px, 1.5fr) auto;
  gap: 10px;
  align-items: center;
}
.mh-route-sel,
.mh-route-fb {
  width: 100%;
}
.mh-grid2 {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 16px;
}
.mh-span2 {
  grid-column: 1 / -1;
}
.mh-section-title {
  margin: 8px 0 12px;
  padding-top: 12px;
  border-top: 1px solid var(--divider-subtle);
  font-size: var(--font-body);
  font-weight: 600;
  color: var(--text-1);
}
.mh-cap-row {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  margin-bottom: 14px;
}
.mh-inline-add {
  display: flex;
  gap: 8px;
}
.mh-tag-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
.mh-kv-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.mh-kv-row {
  display: grid;
  grid-template-columns: minmax(120px, 1fr) minmax(160px, 1.4fr) auto;
  gap: 8px;
  align-items: center;
}
.mh-test-wrap {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.mh-test-result {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.mh-test-head {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.mh-pre {
  margin: 0;
  padding: 12px;
  border: var(--border);
  border-radius: var(--radius);
  background: var(--surface-subtle);
  color: var(--text-1);
  font-family: var(--font-mono);
  font-size: var(--font-caption);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 280px;
  overflow: auto;
}
@media (max-width: 780px) {
  .mh-grid2,
  .mh-route-controls,
  .mh-kv-row {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
