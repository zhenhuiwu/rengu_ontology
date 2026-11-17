<script setup lang="ts">
import DefinitionCodeInput from '@/components/DefinitionCodeInput.vue';
import ActionMenu, { type ActionMenuItem } from '@/components/ActionMenu.vue';
import Disclosure from '@/components/Disclosure.vue';
import StatusDot from '@/components/StatusDot.vue';
import TypeBadge from '@/components/TypeBadge.vue';
import CatalogPage from '@/components/layout/CatalogPage.vue';
import DetailPage, { type DetailTab } from '@/components/layout/DetailPage.vue';
import EntitySwitcher, { type EntitySwitcherItem } from '@/components/layout/EntitySwitcher.vue';
import SubPage from '@/components/layout/SubPage.vue';
import { UnorderedListOutlined } from '@ant-design/icons-vue';
import { createDefinitionCode, functionCodeName } from '@/utils/definitionCode';
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue';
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
import { listFunctions, getFunction, createFunction, saveFunction, testFunction, submitFunctionJob, lookupFunctionJob, functionTargets, type FunctionRuntimeMode, type FunctionRow, type FunctionSave, type RemoteFunctionTarget, type FunctionSchema, type LlmFunctionSpec } from '@/api/functions';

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
const items = ref<FunctionRow[]>([]), total = ref(0), lpage = ref(1), kw = ref(''), statusF = ref('全部');
const loading = ref(false), loadError = ref(''), fn = ref<FunctionRow>(), detailError = ref('');
const detailContext = ref('');
const firstId = ref('');
const extraMounted = ref(false);
onMounted(() => {
  extraMounted.value = typeof document !== 'undefined' && !!document.getElementById('page-extra');
});
const listMode = computed(() => q('mode') === 'list');
const activeId = computed(() => q('fn') || (!listMode.value && q('form') !== 'new' ? firstId.value : ''));
const returnId = computed(() => q('fn') || firstId.value);
const listEl = ref<HTMLElement | null>(null);
const { size: PAGE_SIZE } = useAdaptivePageSize({ container: listEl, rowHeight: 36, rowSelector: '.fn-item', reserve: 16, min: 5, max: 40, initialSize: 10, onSizeChange: () => { lpage.value = 1; } });
const listScope = ref('');

const DETAIL_TABS = ['def', 'io', 'references'] as const;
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
const { size: inputSize } = useAdaptivePageSize({ container: inputViewport, rowHeight: 38, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 50, onSizeChange: () => { inputPage.value = 1; } });
const { size: schemaSize } = useAdaptivePageSize({ container: schemaViewport, rowHeight: 38, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 50, onSizeChange: () => { schemaPage.value = 1; } });
const { size: referenceSize } = useAdaptivePageSize({ container: referenceViewport, rowHeight: 38, rowSelector: '.ant-table-tbody > tr.ant-table-row', reserve: 40, min: 1, max: 50, onSizeChange: () => { referencePage.value = 1; } });
watch(() => [fn.value?.id, schemaSide.value], () => { inputPage.value = 1; schemaPage.value = 1; referencePage.value = 1; });

const remote = computed(() => fn.value?.runtimeMode?.startsWith('remote_') ?? false);
const isLlm = computed(() => fn.value?.runtimeMode === 'llm');
const runtimeLabel = (mode?: FunctionRuntimeMode) => mode === 'remote_job' ? '异步任务' : mode === 'remote_http' ? '远程计算' : mode === 'llm' ? 'AI 语义函数' : '本地本体函数';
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
    const data = await listFunctions({ kw: kw.value, status: statusF.value, page: lpage.value, size: PAGE_SIZE.value }, c.options);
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
  if (!id) return;
  try {
    const data = await getFunction(id, c.options);
    if (!c.current() || seq !== detailSeq || id !== activeId.value) return;
    fn.value = data; detailContext.value = c.key; resetTest();
  } catch (e) { if (c.current() && seq === detailSeq) detailError.value = fail(e); }
}
watch([kw, statusF, PAGE_SIZE], () => { lpage.value = 1; });
watch(() => JSON.stringify([context(), kw.value, statusF.value, lpage.value, PAGE_SIZE.value]), () => { void loadList(); }, { immediate: true });
watch(() => JSON.stringify([context(), activeId.value]), () => { void loadDetail(); });
watch(() => JSON.stringify([context(), activeId.value]), (_, previous) => { if (previous && q('job')) void setQuery({ job: undefined }); }, { flush: 'sync' });

const testInput = ref('{}'), testOut = ref<{ output: unknown; ms: number; at: string } | null>(null), testError = ref(''), running = ref(false);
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
  testOut.value = null; testError.value = '';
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
      const result = await testFunction(id, input, c.options, version === '草稿' ? undefined : version);
      if (current() && inputText === testState()) testOut.value = result;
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

const DEFAULT_LLM_PROMPT = '请结合输入参数与挂载的本体对象上下文完成分析，严格按照结构化输出合同返回结果。';
const blankLlmSpec = (): LlmFunctionSpec => ({
  modelUsage: 'qa',
  temperature: 0,
  systemPrompt: '',
  inputSchema: { type: 'object', properties: { text: { type: 'string', description: '待分析内容' } }, required: ['text'], additionalProperties: false },
  outputSchema: { type: 'object', properties: { category: { type: 'string', description: '分类结果' }, reason: { type: 'string', description: '判断依据' } }, required: ['category', 'reason'], additionalProperties: false },
  contextBindings: [],
});
const blankForm = () => ({ name: createDefinitionCode('fn'), title: '', desc: '', timeoutS: 15, code: '', runtimeMode: 'local' as FunctionRuntimeMode, jobTimeoutS: 3600, target: '', llm: blankLlmSpec(), inputDescriptions: [] as { name: string; desc: string }[], outputDescription: '', sampleIn: '{}', sampleOut: 'null' });
const form = reactive(blankForm());
const targets = ref<RemoteFunctionTarget[]>([]), targetsError = ref(''), targetsLoading = ref(false);
const availableTargets = computed(() => targets.value.filter(target => (target.mode ?? 'remote_http') === form.runtimeMode));
const selectedTarget = computed(() => availableTargets.value.find(target => `${target.key}@${target.revision}` === form.target));
function changeMode() {
  form.target = '';
  if (form.runtimeMode === 'llm' && !form.code.trim()) form.code = DEFAULT_LLM_PROMPT;
  else if (form.runtimeMode === 'local' && form.code === DEFAULT_LLM_PROMPT) form.code = '';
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
function sourceForm(source: FunctionRow) {
  return {
    name: source.name, title: source.title, desc: source.desc, timeoutS: source.timeoutS, code: source.code,
    runtimeMode: source.runtimeMode ?? 'local', jobTimeoutS: source.remote?.jobTimeoutS ?? 3600,
    target: source.remote ? `${source.remote.targetKey}@${source.remote.revision}` : '',
    llm: source.llm ? (JSON.parse(JSON.stringify(source.llm)) as LlmFunctionSpec) : blankLlmSpec(),
    inputDescriptions: source.inputs.map(param => ({ name: param.name, desc: param.desc })),
    outputDescription: source.output.desc,
    sampleIn: JSON.stringify(source.sampleIn, null, 2), sampleOut: JSON.stringify(source.sampleOut, null, 2) ?? 'null',
  };
}
function applyMetadataDraft(draft: Record<string, unknown>) {
  if (typeof draft.runtimeMode === 'string') form.runtimeMode = draft.runtimeMode as FunctionRuntimeMode;
  if (draft.llm && typeof draft.llm === 'object') form.llm = JSON.parse(JSON.stringify(draft.llm)) as LlmFunctionSpec;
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
      const fresh = await getFunction(edit.targetId, c.options);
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
type Intent = { kind: 'save'; name: string; body: FunctionSave; fresh: boolean; id?: string; formText: string };
const intent = ref<Intent>(), intentContext = ref('');
function currentIntent(value: Intent, key: string) { return alive && key === context() && value.formText === JSON.stringify(form) && (value.fresh || value.id === activeId.value); }
async function persist(value: Intent) {
  if (saving.value) return;
  if (readonly.value || !currentIntent(value, intentContext.value)) { saveError.value = '当前上下文或表单已变化，输入已保留；请重新打开表单后再保存。'; return; }
  const c = captured();
  saving.value = true; saveError.value = '';
  try {
    const result = value.fresh ? await createFunction({ ...value.body, name: value.name }, c.options)
      : await saveFunction(value.id!, value.body, c.options);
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
  if (!form.name.trim() || (form.runtimeMode === 'local' ? !form.code.trim() : form.runtimeMode === 'llm' ? !form.code.trim() : !selectedTarget.value)) { formTab.value = 'execution'; message.warning(form.runtimeMode === 'local' ? '请填写函数代码' : form.runtimeMode === 'llm' ? '请填写 Prompt 模板' : '请选择计算目标'); return; }
  let metadata: Pick<FunctionSave, 'inputDescriptions' | 'outputDescription' | 'sampleIn' | 'sampleOut'>;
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
  const value: Intent = { kind: 'save', name: form.name.trim(), fresh: isNew.value, id: fn.value?.id,
    body: { ...metadata, title: form.title.trim(), desc: form.desc, code: isRemoteMode ? '' : form.code, runtimeMode: form.runtimeMode, jobTimeoutS: form.runtimeMode === 'remote_job' ? form.jobTimeoutS : undefined, remote: isRemoteMode && selectedTarget.value ? { targetKey: selectedTarget.value.key, revision: selectedTarget.value.revision } : null, ...(form.runtimeMode === 'llm' ? { llm: JSON.parse(JSON.stringify(form.llm)) as LlmFunctionSpec } : {}), timeoutS: form.timeoutS, lockVersion: isNew.value ? undefined : fn.value?.lockVersion }, formText: JSON.stringify(form) };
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
  const value: Intent = { kind: 'save', name: currentFn.name, fresh: false, id: currentFn.id, formText: JSON.stringify(form), body: { title: currentFn.title, desc: currentFn.desc, code: codeDraft.value, timeoutS: currentFn.timeoutS, runtimeMode: currentFn.runtimeMode ?? 'local', remote: null, ...(currentFn.runtimeMode === 'llm' ? { llm: currentFn.llm ?? null } : {}), lockVersion: currentFn.lockVersion, inputDescriptions: [], outputDescription: currentFn.output.desc, sampleIn: currentFn.sampleIn, sampleOut: currentFn.sampleOut } };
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
const customCatalogRow = (record: FunctionRow) => ({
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

const detailTabs = computed<DetailTab[]>(() => [
  { key: 'def', label: '定义' },
  { key: 'io', label: '输入输出' },
  { key: 'references', label: '引用', count: fn.value?.usedBy.length || undefined },
]);

const headerFacts = computed(() => {
  if (!fn.value) return [];
  return [
    ['执行方式', runtimeLabel(fn.value.runtimeMode)],
    ['请求超时', `${fn.value.timeoutS} 秒`],
    ['近 7 天调用', `${fn.value.calls7dIncomplete ? '至少 ' : ''}${fn.value.calls7d} 次`],
    ['平均耗时', fn.value.avgMs ? `${fn.value.avgMs} ms` : '—'],
  ];
});

const pickFn = (id: string) => guard(() => pushQuery({ fn: id, mode: undefined, form: undefined, tab: undefined, sub: undefined, job: undefined, dview: undefined }));
const toCatalog = () => guard(() => pushQuery({ fn: undefined, mode: 'list', sub: undefined, tab: undefined, form: undefined, job: undefined, dview: undefined }));
const closeDebugSub = () => guard(() => pushQuery({ sub: undefined, tab: undefined, job: undefined, dview: undefined }));
const openDebugSub = (mode: 'debug' | 'jobs' = 'debug') => pushQuery({ ...(activeId.value ? { fn: activeId.value } : {}), mode: undefined, sub: 'debug', tab: undefined, dview: mode === 'jobs' ? 'jobs' : undefined });

async function copyIdentifier(text?: string) {
  const idText = text || fn.value?.name;
  if (!idText) return;
  try {
    await navigator.clipboard?.writeText(idText);
    message.success('已复制调用标识');
  } catch {
    message.info(`调用标识：${idText}`);
  }
}

void loadDetail();
const deletion = useDefinitionDelete('function', {
  target: () => fn.value ? { id: fn.value.id, name: `${fn.value.title}（${fn.value.name}）` } : undefined,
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
  { key: 'copy', label: '复制调用标识', disabled: !fn.value?.name },
  { key: 'delete', label: '删除函数', danger: true, disabled: !deletion.allowed.value || deletion.busy.value, tip: reason.value },
]);

function onMoreSelect(key: string) {
  if (key === 'assist') { assistEdit(); return; }
  if (key === 'jobs') { void openDebugSub('jobs'); return; }
  if (key === 'copy') { void copyIdentifier(); return; }
  if (key === 'delete') deletion.run();
}

useAssistantCurrentDefinition('function', () => fn.value?.id ?? '', () => readonly.value || formOpen.value || saving.value);
</script>

<template>
  <Teleport v-if="extraMounted && !formOpen && !debugSubOpen" to="#page-extra">
    <a-button v-if="!listMode && activeId" @click="toCatalog">
      <template #icon><UnorderedListOutlined /></template>
      全部函数 ({{ total }})
    </a-button>
  </Teleport>

  <!-- 第 3 级 A：新建 / 编辑函数子界面 -->
  <SubPage v-if="formOpen" :title="isNew ? '新建函数' : `编辑函数 · ${fn?.title || fn?.name || ''}`"
    :back-label="isNew || !activeId ? '返回函数列表' : '返回函数详情'" :dirty="formDirty" :saving="saving"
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
            <a-form-item label="执行模式"><a-select v-model:value="form.runtimeMode" aria-label="执行模式" :disabled="saving" :options="[{ value: 'local', label: '本地本体函数（支持 ont SDK）' }, { value: 'llm', label: 'AI 语义函数（AIP Logic）' }, { value: 'remote_http', label: '远程同步计算' }, { value: 'remote_job', label: '远程异步任务' }]" @change="changeMode" /></a-form-item>
            <a-form-item label="说明" class="fn-form-wide"><a-textarea v-model:value="form.desc" aria-label="函数说明" :disabled="saving" :rows="3" placeholder="说明函数的用途" /></a-form-item>
          </div>
          <Disclosure title="调用标识（高级）">
            <template #extra><span class="num">{{ isNew && form.runtimeMode === 'local' && !form.code.trim() ? '从代码自动识别' : form.name }}</span></template>
            <a-form-item label="调用标识" class="fn-code-item">
              <span v-if="isNew && form.runtimeMode === 'local' && !form.code.trim()" class="c-3">从代码自动识别</span>
              <DefinitionCodeInput v-else v-model:value="form.name" :disabled="!isNew || saving || form.runtimeMode === 'local'" />
            </a-form-item>
          </Disclosure>
        </section>

        <!-- 计算配置 -->
        <section class="fn-sub-section">
          <h3 class="fn-h3">计算配置</h3>
          <div class="fn-form-grid">
            <a-form-item label="单次请求超时（秒）"><a-input-number v-model:value="form.timeoutS" aria-label="单次请求超时" :disabled="saving" :min="1" :max="form.runtimeMode === 'remote_http' || form.runtimeMode === 'remote_job' ? selectedTarget?.timeoutS ?? 60 : 60" /></a-form-item>
            <a-form-item v-if="form.runtimeMode === 'remote_job'" label="任务期限（秒）" required><a-input-number v-model:value="form.jobTimeoutS" aria-label="任务期限" :disabled="saving" :min="1" :max="selectedTarget?.jobTimeoutS ?? 3600" :precision="0" /></a-form-item>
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
  </SubPage>

  <!-- 第 1 级：函数目录（?mode=list 或空库） -->
  <CatalogPage v-else-if="listMode || !activeId" title="函数">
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
                <h3 class="fn-h3">{{ isLlm ? 'Prompt 模板' : '函数代码' }}</h3>
                <span class="fn-muted">{{ isLlm ? 'AI 语义指令' : 'AST 沙箱' }}</span>
              </div>
              <FunctionSdkHelper v-if="!isLlm" :function-name="fn.name" :disabled="readonly || saving" @insert="codeDraft = $event" />
              <FunctionCodeEditor v-model="codeDraft" :disabled="readonly || saving" />
            </section>

            <section class="fn-debug-col fn-test-col">
              <div class="fn-sub-head">
                <h3 class="fn-h3">测试运行</h3>
                <div class="fn-test-actions">
                  <a-button type="link" size="small" :disabled="running" @click="resetTest">恢复示例</a-button>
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
                  <span v-if="testOut" class="fn-muted num">{{ testOut.ms }} ms · {{ testOut.at }}</span>
                  <span v-else class="fn-muted">尚未运行</span>
                </div>
                <a-alert v-if="testError" type="error" :message="testError" show-icon />
                <a-button v-if="pendingJobIntent" @click="debugView = 'jobs'">核对异步任务</a-button>
                <pre class="fn-pre fn-out num">{{ testOut ? JSON.stringify(testOut.output, null, 2) : JSON.stringify(fn.sampleOut, null, 2) }}</pre>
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
            <div v-if="!remote && !isLlm"><dt>运行环境</dt><dd>受控 AST 沙箱 + ont 本体 SDK</dd></div>
            <template v-if="isLlm">
              <div><dt>模型通道</dt><dd>{{ fn.llm?.modelUsage === 'ontology' ? '本体建模模型（ontology）' : '智能问答模型（qa）' }}</dd></div>
              <div><dt>采样温度</dt><dd>{{ fn.llm?.temperature ?? 0 }}</dd></div>
              <div><dt>本体挂载</dt><dd>{{ fn.llm?.contextBindings?.length ? `${fn.llm.contextBindings.length} 项关联对象上下文` : '仅输入参数' }}</dd></div>
            </template>
            <div v-if="fn.runtimeMode === 'remote_job'"><dt>任务期限</dt><dd>{{ fn.remote?.jobTimeoutS }} 秒</dd></div>
            <template v-if="remote">
              <div><dt>计算目标</dt><dd :title="fn.remote?.targetKey">{{ fn.remote?.targetKey }}</dd></div>
              <div><dt>实现修订</dt><dd>{{ fn.remote?.revision }}</dd></div>
              <div v-if="fn.remote?.resourceLabels?.length"><dt>计算资源</dt><dd>{{ fn.remote.resourceLabels.join(' / ') }}</dd></div>
            </template>
          </dl>
        </section>

        <section v-if="!remote" class="fn-sub-section">
          <div class="fn-sub-head">
            <h3 class="fn-h3">{{ isLlm ? 'Prompt 模板' : '函数代码' }}</h3>
            <a-button @click="openDebugSub('debug')">在调试台编辑与测试</a-button>
          </div>
          <pre class="fn-pre num">{{ fn.code || '—' }}</pre>
        </section>

        <Disclosure title="开发者信息">
          <dl class="fn-facts">
            <div>
              <dt>调用标识</dt>
              <dd class="fn-code-cell"><code class="num">{{ fn.name }}</code><button type="button" class="ui-text-btn" @click="copyIdentifier()">复制</button></dd>
            </div>
            <div>
              <dt>调用签名</dt>
              <dd class="fn-code-cell"><code class="num" :title="signature">{{ signature }}</code></dd>
            </div>
          </dl>
        </Disclosure>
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

      <!-- 页签 3：引用 -->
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
      <AppPagination v-if="tab === 'io' && (remote || isLlm)" v-model:page="schemaPage" :size="schemaSize" :total="displayedSchema.length" unit="个字段" :empty="false" />
      <AppPagination v-else-if="tab === 'io'" v-model:page="inputPage" :size="inputSize" :total="fn.inputs.length" unit="个参数" :empty="false" />
      <AppPagination v-else v-model:page="referencePage" :size="referenceSize" :total="fn.usedBy.length" unit="条引用" :empty="false" />
    </template>
  </DetailPage>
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
.fn-detail-pane, .fn-sub-wrap { max-width: 1120px; padding: 16px 24px 36px; display: flex; flex-direction: column; gap: 12px; }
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
.fn-debug-split { display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 24px; align-items: start; }
.fn-debug-col { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
.fn-test-col { gap: 14px; }
.fn-test-actions { display: flex; align-items: center; gap: 8px; }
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
@media (max-width: 900px) {
  .fn-title-desc { display: none; }
  .fn-facts, .fn-form-grid, .fn-debug-split { grid-template-columns: minmax(0, 1fr); }
  .fn-param-row { grid-template-columns: minmax(0, 1fr) auto; }
  .fn-param-row .ant-form-item:nth-child(2) { grid-column: 1; grid-row: 2; }
  .fn-detail-pane, .fn-sub-wrap, .fn-debug-page { padding: 12px 16px 24px; }
}
</style>
