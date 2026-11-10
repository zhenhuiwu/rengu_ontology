<script setup lang="ts">
import DefinitionCodeInput from '@/components/DefinitionCodeInput.vue';
import { createDefinitionCode, functionCodeName } from '@/utils/definitionCode';
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import AppPagination from '@/components/AppPagination.vue';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import FunctionCodeEditor from './FunctionCodeEditor.vue';
import FunctionInput from './FunctionInput.vue';
import FunctionInvocations from './FunctionInvocations.vue';
import FunctionJobs from './FunctionJobs.vue';
import { useAssistantCurrentDefinition } from '@/composables/useAssistantDraft';
import { useDefinitionDelete } from '@/composables/useDefinitionDelete';
import { useReadonly } from '@/composables/useReadonly';
import { confirmDiscard, useUnsavedGuard } from '@/composables/useUnsavedGuard';
import { currentApiContext, isApiError, type RequestOptions } from '@/api/http';
import { consumeAssistantPrefill, isAssistantPrefillCurrent } from '@/api/assistant';
import { invalidateStaticAfterWrite } from '@/api/static';
import { listFunctions, getFunction, createFunction, saveFunction, testFunction, submitFunctionJob, lookupFunctionJob, functionTargets, type FunctionRuntimeMode, type FunctionRow, type FunctionSave, type RemoteFunctionTarget, type FunctionSchema } from '@/api/functions';

const route = useRoute(), router = useRouter();
const { readonly, reason } = useReadonly();
let alive = true;
onBeforeUnmount(() => { alive = false; });
const q = (key: string) => typeof route.query[key] === 'string' ? route.query[key] as string : '';
const setQuery = (patch: Record<string, string | undefined>) => router.replace({ query: { ...route.query, ...patch } });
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
const listEl = ref<HTMLElement | null>(null);
const { size: PAGE_SIZE } = useAdaptivePageSize({ container: listEl, rowHeight: 64, rowSelector: '.fn-item', reserve: 12, min: 5, max: 40, initialSize: 10, onSizeChange: () => { lpage.value = 1; } });
const listScope = ref('');
const tab = computed({ get: () => ['def', 'config', 'test', 'invocations', 'jobs', 'references'].includes(q('tab')) ? q('tab') : 'def', set: (v: string) => setQuery({ tab: v === 'def' ? undefined : v }) });
const remote = computed(() => fn.value?.runtimeMode?.startsWith('remote_') ?? false);
const runtimeLabel = (mode?: FunctionRuntimeMode) => mode === 'remote_job' ? '异步任务' : mode === 'remote_http' ? '远程计算' : '本地计算';
const formTab = ref('basic');
watch(() => [fn.value?.id, fn.value?.runtimeMode], () => {
  if (fn.value && fn.value.runtimeMode !== 'remote_job' && q('tab') === 'jobs') void setQuery({ tab: undefined, job: undefined });
});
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
    if (lpage.value !== data.page) lpage.value = data.page;
    if (!q('fn') && data.items[0]) await setQuery({ fn: data.items[0].id });
  } catch (e) { if (c.current() && seq === listSeq) loadError.value = fail(e); }
  finally { if (c.current() && seq === listSeq) loading.value = false; }
}
async function loadDetail() {
  const c = captured(), id = q('fn'), seq = ++detailSeq;
  fn.value = undefined; detailContext.value = ''; detailError.value = ''; testOut.value = null; testError.value = ''; testInput.value = '{}';
  if (!id) return;
  try {
    const data = await getFunction(id, c.options);
    if (!c.current() || seq !== detailSeq || id !== q('fn')) return;
    fn.value = data; detailContext.value = c.key; resetTest();
  } catch (e) { if (c.current() && seq === detailSeq) detailError.value = fail(e); }
}
watch([kw, statusF], () => { lpage.value = 1; });
watch(() => JSON.stringify([context(), kw.value, statusF.value, lpage.value, PAGE_SIZE.value]), () => { void loadList(); }, { immediate: true });
watch(() => JSON.stringify([context(), q('fn')]), () => { void loadDetail(); });
watch(() => JSON.stringify([context(), q('fn')]), (_, previous) => { if (previous && q('job')) void setQuery({ job: undefined }); }, { flush: 'sync' });

const testInput = ref('{}'), testOut = ref<{ output: unknown; ms: number; at: string } | null>(null), testError = ref(''), running = ref(false);
const remoteInput = ref<Record<string, unknown>>({});
type PendingJob = { requestKey: string; functionId: string; version: string; context: string; submittedAt: string };
const pendingJobIntent = ref<PendingJob>();
const pendingJobError = ref('');
const jobStorageKey = () => `ui-vue:function-job:${JSON.stringify([currentApiContext().demoAs, currentApiContext().ontologyId, q('fn')])}`;
let testSeq = 0;
watch(() => JSON.stringify([context(), q('fn')]), () => {
  testSeq++; running.value = false; pendingJobIntent.value = undefined; pendingJobError.value = '';
  try {
    const saved = JSON.parse(sessionStorage.getItem(jobStorageKey()) ?? 'null');
    if (saved && typeof saved.requestKey === 'string' && typeof saved.version === 'string' && typeof saved.submittedAt === 'string' && saved.context === context() && saved.functionId === q('fn')) pendingJobIntent.value = saved;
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
    return [p.name, editorKind(p.type) === 'json' && value != null && typeof value !== 'string' ? JSON.stringify(value, null, 2) : value ?? (editorKind(p.type) === 'bool' ? false : '')];
  }));
  testInput.value = JSON.stringify(sample, null, 2);
  remoteInput.value = fn.value?.remote?.inputSchema ? { ...(initialInput(fn.value.remote.inputSchema) as Record<string, unknown>), ...sample } : {};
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
    if (fn.value?.runtimeMode?.startsWith('remote_')) return JSON.stringify(remoteInput.value);
    if (fn.value?.inputs.length) return JSON.stringify(localPayload());
    return JSON.stringify(JSON.parse(testInput.value));
  } catch { return ''; }
}
async function runTest() {
  if (running.value || readonly.value || !fn.value || detailContext.value !== context() || pendingJobIntent.value) return;
  let input: Record<string, unknown>;
  try {
    if (fn.value.runtimeMode?.startsWith('remote_')) input = remoteInput.value;
    else if (fn.value.inputs.length) input = localPayload();
    else input = JSON.parse(testInput.value);
    if (!input || Array.isArray(input) || typeof input !== 'object') throw new Error('输入须为合法的 JSON 对象');
  }
  catch (e) { message.error(e instanceof Error && e.message.startsWith('参数') ? e.message : '输入须为合法的 JSON 对象'); return; }
  const c = captured(), id = fn.value.id, inputText = JSON.stringify(input), version = fn.value.version, mode = fn.value.runtimeMode, seq = ++testSeq;
  const current = () => c.current() && seq === testSeq && id === q('fn') && fn.value?.version === version;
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

const blankForm = () => ({ name: createDefinitionCode('fn'), title: '', desc: '', timeoutS: 5, code: '', runtimeMode: 'local' as FunctionRuntimeMode, jobTimeoutS: 3600, target: '', inputDescriptions: [] as { name: string; desc: string }[], outputDescription: '', sampleIn: '{}', sampleOut: 'null' });
const form = reactive(blankForm());
const targets = ref<RemoteFunctionTarget[]>([]), targetsError = ref(''), targetsLoading = ref(false);
const availableTargets = computed(() => targets.value.filter(target => (target.mode ?? 'remote_http') === form.runtimeMode));
const selectedTarget = computed(() => availableTargets.value.find(target => `${target.key}@${target.revision}` === form.target));
function changeMode() { form.target = ''; }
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
    inputDescriptions: source.inputs.map(param => ({ name: param.name, desc: param.desc })),
    outputDescription: source.output.desc,
    sampleIn: JSON.stringify(source.sampleIn, null, 2), sampleOut: JSON.stringify(source.sampleOut, null, 2) ?? 'null',
  };
}
function applyMetadataDraft(draft: Record<string, unknown>) {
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
      if (!current() || path !== route.fullPath || formText !== JSON.stringify(form) || q('fn') !== edit.targetId || fresh.lockVersion !== edit.lockVersion || fresh.version !== edit.version) { message.error('函数定义或上下文已变化，请重新生成建议'); return; }
      fn.value = fresh; detailContext.value = key;
      await setQuery({ form: 'edit' }); await nextTick();
      if (!current() || q('fn') !== edit.targetId || q('form') !== 'edit') return;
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
function currentIntent(value: Intent, key: string) { return alive && key === context() && value.formText === JSON.stringify(form) && (value.fresh || value.id === q('fn')); }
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
    await setQuery({ fn: result.id, form: undefined });
    message.success('函数已保存并生效');
    await Promise.all([loadList(), loadDetail()]);
  } catch (e) { saveError.value = fail(e); if (c.current()) message.error(saveError.value); }
  finally { saving.value = false; }
}
async function save() {
  if (saving.value) return;
  if (readonly.value || formContext.value !== context()) { saveError.value = '当前身份、本体或定义已变化，输入已保留；请重新打开表单后再保存。'; return; }
  if (!form.title.trim()) { formTab.value = 'basic'; message.warning('请填写函数名称'); return; }
  if (!form.name.trim() || (form.runtimeMode === 'local' ? !form.code.trim() : !selectedTarget.value)) { formTab.value = 'execution'; message.warning(form.runtimeMode === 'local' ? '请填写函数代码' : '请选择计算目标'); return; }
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
  const value: Intent = { kind: 'save', name: form.name.trim(), fresh: isNew.value, id: fn.value?.id,
    body: { ...metadata, title: form.title.trim(), desc: form.desc, code: form.runtimeMode === 'local' ? form.code : '', runtimeMode: form.runtimeMode, jobTimeoutS: form.runtimeMode === 'remote_job' ? form.jobTimeoutS : undefined, remote: form.runtimeMode !== 'local' && selectedTarget.value ? { targetKey: selectedTarget.value.key, revision: selectedTarget.value.revision } : null, timeoutS: form.timeoutS, lockVersion: isNew.value ? undefined : fn.value?.lockVersion }, formText: JSON.stringify(form) };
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
  const value: Intent = { kind: 'save', name: currentFn.name, fresh: false, id: currentFn.id, formText: JSON.stringify(form), body: { title: currentFn.title, desc: currentFn.desc, code: codeDraft.value, timeoutS: currentFn.timeoutS, runtimeMode: currentFn.runtimeMode ?? 'local', remote: null, lockVersion: currentFn.lockVersion, inputDescriptions: [], outputDescription: currentFn.output.desc, sampleIn: currentFn.sampleIn, sampleOut: currentFn.sampleOut } };
  intent.value = value; intentContext.value = context();
  await persist(value);
}
watch(formOpen, (open) => { if (open && !isNew.value && codeDirty.value) form.code = codeDraft.value; });
const signature = computed(() => fn.value ? `def ${fn.value.name}(${fn.value.inputs.map(p => `${p.name}: ${p.type}`).join(', ')}) -> ${fn.value.output.type}` : '');
const inputColumns = [{ title: '参数', dataIndex: 'name', width: 240, ellipsis: true }, { title: '类型', dataIndex: 'type', width: 240, ellipsis: true }, { title: '说明', dataIndex: 'desc', ellipsis: true }];
const contractColumns = [{ title: '字段', dataIndex: 'name', width: 320, ellipsis: true }, { title: '类型', dataIndex: 'type', width: 180, ellipsis: true }, { title: '说明', dataIndex: 'desc', ellipsis: true }];
function contractRows(schema: FunctionSchema | undefined, prefix: string): { name: string; type: string; desc: string }[] {
  if (!schema) return [];
  const rows: { name: string; type: string; desc: string }[] = [{ name: prefix, type: schema.type, desc: schema.description ?? '' }];
  for (const [name, child] of Object.entries(schema.properties ?? {})) rows.push(...contractRows(child, `${prefix}.${name}${schema.required?.includes(name) ? ' *' : ''}`));
  if (schema.items) rows.push(...contractRows(schema.items, `${prefix}[]`));
  return rows;
}
// Immediate detail loading follows ref initialization, including direct function URL entry.
void loadDetail();
const deletion = useDefinitionDelete('function', {
  target: () => fn.value ? { id: fn.value.id, name: `${fn.value.title}（${fn.value.name}）` } : undefined,
  enabled: () => !readonly.value && !saving.value && !running.value && !formOpen.value,
  context,
  afterDelete: async (id, current) => {
    ++detailSeq;
    fn.value = undefined; detailError.value = '';
    items.value = items.value.filter(item => item.id !== id);
    await setQuery({ fn: undefined, form: undefined });
    if (current()) await loadList();
  },
});
useAssistantCurrentDefinition('function', () => fn.value?.id ?? '', () => readonly.value || formOpen.value || saving.value);
</script>

<template>
  <Teleport defer to="#page-extra">
    <a-tooltip :title="reason"><a-button type="primary" :disabled="readonly || saving" @click="guard(() => setQuery({ form: 'new' }))">新建函数</a-button></a-tooltip>
  </Teleport>
  <div class="fn">
    <aside class="panel fn-list side-list" aria-label="函数列表">
      <div class="fn-filters">
        <a-input-search v-model:value="kw" placeholder="搜索名称或标识" aria-label="搜索函数" allow-clear />
        <a-select v-model:value="statusF" aria-label="函数状态" :options="['全部', '已发布', '草稿', '已停用'].map(v => ({ value: v, label: v === '全部' ? '全部状态' : v }))" />
      </div>
      <a-alert v-if="deletion.error.value || loadError" type="error" :message="deletion.error.value || loadError" show-icon />
      <ul ref="listEl" class="fn-items side-list-items" :aria-busy="loading">
        <li v-if="!items.length && !loading" class="side-list-li"><a-empty description="暂无函数" /></li>
        <li v-for="item in items" :key="item.id" class="side-list-li">
          <button type="button" class="fn-item side-list-item" :class="{ active: item.id === q('fn') }" :title="`${item.title || item.name} · ${item.name}`" @click="guard(() => setQuery({ fn: item.id, form: undefined }))">
            <span class="fn-list-text"><span class="t-14 fn-ellip">{{ item.title || item.name }}</span><span class="t-12 c-3 fn-ellip num">{{ item.name }}</span></span>
            <span v-if="item.status !== '已发布'" class="t-12 c-3">{{ item.status }}</span>
          </button>
        </li>
      </ul>
      <div class="side-list-foot"><AppPagination v-model:page="lpage" variant="simple" :total="total" :size="PAGE_SIZE" unit="个函数" :empty="false" /></div>
    </aside>
    <div class="panel fn-detail">
      <a-result v-if="detailError" status="error" title="函数加载失败" :sub-title="detailError" />
      <a-empty v-else-if="!fn" description="请选择函数" />
      <template v-else>
        <header class="fn-head">
          <div class="fn-heading">
            <div class="fn-title"><h2 class="t-20 fw-600 c-1">{{ fn.title || fn.name }}</h2><a-badge status="default" :text="fn.status" /></div>
            <div class="fn-meta t-12 c-3"><span class="num fn-ellip" :title="fn.name">{{ fn.name }}</span><span>{{ runtimeLabel(fn.runtimeMode) }}</span><span>负责人 {{ fn.owner }}</span><time>{{ fn.updatedAt }}</time></div>
          </div>
          <div class="fn-actions">
            <a-tooltip v-if="!remote" :title="reason"><a-button :disabled="readonly || saving || fn.status !== '已发布'" @click="assistEdit">AI 辅助修改</a-button></a-tooltip>
            <a-tooltip :title="reason"><a-button :disabled="readonly || saving" @click="setQuery({ form: 'edit' })">编辑函数</a-button></a-tooltip>
            <a-button type="primary" @click="tab = 'test'">测试运行</a-button>
            <a-dropdown :trigger="['click']" placement="bottomRight">
              <a-button aria-label="更多函数操作" :loading="deletion.busy.value" :disabled="deletion.busy.value">更多</a-button>
              <template #overlay><a-menu><a-menu-item key="delete" danger :disabled="!deletion.allowed.value" @click="deletion.run">删除函数</a-menu-item></a-menu></template>
            </a-dropdown>
          </div>
        </header>
        <div v-if="fn.pending" class="fn-pending t-12 c-2">变更中：<router-link :to="{ path: '/build/ontology/releases', query: { cr: fn.pending.cr } }">{{ fn.pending.cr }}</router-link>（{{ fn.pending.status }}）</div>
        <a-alert v-if="pendingJobIntent" type="warning" show-icon :message="`原提交待核对 · ${pendingJobIntent.submittedAt}`" :description="pendingJobError || '提交回执尚未确认，请查询原提交。'">
          <template #action><a-button :loading="running" @click="lookupSubmission">查询原提交</a-button></template>
        </a-alert>
        <a-tabs v-model:active-key="tab" class="fn-tabs">
          <a-tab-pane key="def" tab="定义" />
          <a-tab-pane key="config" :tab="remote ? '计算配置' : '代码与配置'" />
          <a-tab-pane key="test" tab="测试运行" />
          <a-tab-pane key="invocations" tab="调用记录" />
          <a-tab-pane v-if="fn.runtimeMode === 'remote_job'" key="jobs" tab="异步任务" />
          <a-tab-pane key="references" tab="引用" />
        </a-tabs>
        <div v-if="tab === 'def'" class="fn-body fn-definition">
          <p v-if="fn.desc" class="fn-description t-14 c-2">{{ fn.desc }}</p>
          <section class="fn-section">
            <h3 class="t-16 fw-600">输入参数</h3>
            <a-table size="small" row-key="name" :pagination="false" :data-source="fn.inputs" :columns="inputColumns" :locale="{ emptyText: '无需输入参数' }" />
          </section>
          <section class="fn-section">
            <h3 class="t-16 fw-600">返回值</h3>
            <div class="fn-return"><code class="t-14">{{ fn.output.type }}</code><span class="t-14 c-2">{{ fn.output.desc || '—' }}</span></div>
          </section>
          <details class="fn-disclosure"><summary class="t-14">调用签名</summary><pre class="fn-pre num">{{ signature }}</pre></details>
        </div>
        <div v-else-if="tab === 'config'" class="fn-body fn-config">
          <section class="fn-section">
            <h3 class="t-16 fw-600">执行配置</h3>
            <dl class="fn-facts">
              <div><dt>执行方式</dt><dd>{{ runtimeLabel(fn.runtimeMode) }}</dd></div>
              <div><dt>请求超时</dt><dd>{{ fn.timeoutS }} 秒</dd></div>
              <div v-if="!remote"><dt>计算时限</dt><dd>1 秒</dd></div>
              <div v-if="fn.runtimeMode === 'remote_job'"><dt>任务期限</dt><dd>{{ fn.remote?.jobTimeoutS }} 秒</dd></div>
              <template v-if="remote">
                <div><dt>计算目标</dt><dd :title="fn.remote?.targetKey">{{ fn.remote?.targetKey }}</dd></div>
                <div><dt>实现修订</dt><dd>{{ fn.remote?.revision }}</dd></div>
                <div v-if="fn.remote?.resourceLabels?.length"><dt>计算资源</dt><dd>{{ fn.remote.resourceLabels.join(' / ') }}</dd></div>
              </template>
            </dl>
          </section>
          <template v-if="remote">
            <details class="fn-disclosure" open><summary class="t-14 fw-600">输入结构</summary><a-table size="small" row-key="name" :pagination="false" :columns="contractColumns" :data-source="contractRows(fn.remote?.inputSchema, 'input')" /></details>
            <details class="fn-disclosure"><summary class="t-14 fw-600">输出结构</summary><a-table size="small" row-key="name" :pagination="false" :columns="contractColumns" :data-source="contractRows(fn.remote?.outputSchema, 'output')" /></details>
          </template>
          <section v-else class="fn-section">
            <div class="fn-section-head"><h3 class="t-16 fw-600">函数代码</h3><a-button type="primary" :disabled="!codeDirty || readonly" :loading="saving" @click="saveCode">保存代码</a-button></div>
            <FunctionCodeEditor v-model="codeDraft" :disabled="readonly || saving" />
          </section>
        </div>
        <div v-else-if="tab === 'test'" class="fn-body fn-test">
          <section class="fn-tcol">
            <div class="fn-thead"><h3 class="t-16 fw-600">输入</h3><a-button type="link" :disabled="running" @click="resetTest">恢复示例</a-button></div>
            <div class="fn-input-scroll">
              <FunctionInput v-if="remote && fn.remote?.inputSchema" v-model="remoteInput" :schema="fn.remote.inputSchema" :disabled="running || readonly" />
              <div v-else-if="fn.inputs.length" class="fn-fields">
                <div v-for="param in fn.inputs" :key="param.name" class="fn-field">
                  <label class="fn-field-label" :for="`fn-in-${param.name}`"><span>{{ param.desc || param.name }}</span><span v-if="param.desc" class="num">{{ param.name }}</span><span class="fn-param-type">{{ param.type }}</span></label>
                  <span v-if="editorKind(param.type) === 'bool'" class="switch-field"><a-switch :id="`fn-in-${param.name}`" :checked="fieldValues[param.name] === true" :disabled="running || readonly" @change="setField(param.name, $event)" /><span>{{ fieldValues[param.name] === true ? '是' : '否' }}</span></span>
                  <a-input-number v-else-if="editorKind(param.type) === 'int' || editorKind(param.type) === 'num'" :id="`fn-in-${param.name}`" :value="typeof fieldValues[param.name] === 'number' ? fieldValues[param.name] : undefined" :precision="editorKind(param.type) === 'int' ? 0 : undefined" :disabled="running || readonly" @update:value="setField(param.name, $event)" />
                  <a-textarea v-else-if="editorKind(param.type) === 'json'" :id="`fn-in-${param.name}`" :value="typeof fieldValues[param.name] === 'string' ? fieldValues[param.name] : ''" :disabled="running || readonly" :auto-size="{ minRows: 3, maxRows: 8 }" placeholder="填写 JSON" @update:value="setField(param.name, $event)" />
                  <a-input v-else :id="`fn-in-${param.name}`" :value="fieldValues[param.name] == null ? '' : String(fieldValues[param.name])" :disabled="running || readonly" @update:value="setField(param.name, $event)" />
                </div>
              </div>
              <a-textarea v-else v-model:value="testInput" aria-label="函数测试输入" class="fn-ta num" :auto-size="{ minRows: 8, maxRows: 20 }" />
            </div>
            <div class="fn-trun">
              <a-tooltip :title="reason">
                <a-popconfirm v-if="fn.runtimeMode === 'remote_job'" title="使用当前输入提交远程计算任务？" @confirm="runTest"><a-button type="primary" :loading="running" :disabled="readonly || saving || !!pendingJobIntent">提交任务</a-button></a-popconfirm>
                <a-button v-else type="primary" :loading="running" :disabled="readonly || saving" @click="runTest">运行</a-button>
              </a-tooltip>
            </div>
          </section>
          <section class="fn-tcol fn-result">
            <div class="fn-thead"><h3 class="t-16 fw-600">{{ testOut ? '运行结果' : '示例输出' }}</h3><span v-if="testOut" class="t-12 c-3">{{ testOut.ms }} ms · {{ testOut.at }}</span><span v-else class="t-12 c-3">尚未运行</span></div>
            <a-alert v-if="testError" type="error" :message="testError" show-icon />
            <a-button v-if="pendingJobIntent" @click="tab = 'jobs'">核对异步任务</a-button>
            <pre class="fn-pre fn-out num">{{ testOut ? JSON.stringify(testOut.output, null, 2) : JSON.stringify(fn.sampleOut, null, 2) }}</pre>
          </section>
        </div>
        <div v-else-if="tab === 'jobs'" class="fn-body fn-vers"><FunctionJobs :function-id="fn.id" :job-id="q('job')" @select="setQuery({ job: $event || undefined })" /></div>
        <div v-else-if="tab === 'invocations'" class="fn-body fn-vers">
          <div class="fn-record-summary t-12 c-2"><span>近 7 天生产调用 <strong>{{ fn.calls7dIncomplete ? '至少 ' : '' }}{{ fn.calls7d }} 次</strong></span><span>平均耗时 <strong>{{ fn.avgMs }} ms</strong></span></div>
          <FunctionInvocations :function-id="fn.id" :refresh-key="testOut?.at" />
        </div>
        <div v-else-if="tab === 'references'" class="fn-body fn-references">
          <a-table size="small" :row-key="(row: { kind: string; name: string }) => `${row.kind}:${row.name}`" :pagination="false" :data-source="fn.usedBy" :columns="[{ title: '类型', dataIndex: 'kind', width: 180 }, { title: '名称', dataIndex: 'name', ellipsis: true }]" :locale="{ emptyText: '暂无动作或规则引用' }" />
        </div>
      </template>
    </div>
  </div>
  <a-drawer :open="formOpen" :width="'min(960px, 100vw)'" :closable="!saving" :mask-closable="!saving" :keyboard="!saving" :title="isNew ? '新建函数' : `编辑函数 · ${fn?.title || fn?.name || ''}`" @close="closeForm">
    <a-alert v-if="saveError" type="error" :message="saveError" show-icon class="fn-form-error" />
    <a-tabs v-model:active-key="formTab" class="fn-form-tabs"><a-tab-pane key="basic" tab="基本信息" /><a-tab-pane key="execution" tab="计算配置" /><a-tab-pane key="metadata" tab="参数与示例" /></a-tabs>
    <a-form layout="vertical" :model="form" class="fn-form">
      <section v-show="formTab === 'basic'" class="fn-form-grid">
        <a-form-item label="名称" required><a-input v-model:value="form.title" aria-label="函数名称" :disabled="saving" :maxlength="128" placeholder="输入函数的业务名称" /></a-form-item>
        <a-form-item label="调用标识"><span v-if="isNew && form.runtimeMode === 'local' && !form.code.trim()" class="c-3">从代码自动识别</span><DefinitionCodeInput v-else v-model:value="form.name" :disabled="!isNew || saving || form.runtimeMode === 'local'" /></a-form-item>
        <a-form-item label="说明" class="fn-form-wide"><a-textarea v-model:value="form.desc" aria-label="函数说明" :disabled="saving" :rows="4" placeholder="说明函数的用途" /></a-form-item>
      </section>
      <section v-show="formTab === 'execution'">
        <div class="fn-form-grid">
          <a-form-item label="执行模式"><a-select v-model:value="form.runtimeMode" aria-label="执行模式" :disabled="saving" :options="[{ value: 'local', label: '本地纯计算' }, { value: 'remote_http', label: '远程同步计算' }, { value: 'remote_job', label: '远程异步任务' }]" @change="changeMode" /></a-form-item>
          <a-form-item label="单次请求超时（秒）"><a-input-number v-model:value="form.timeoutS" aria-label="单次请求超时" :disabled="saving" :min="1" :max="form.runtimeMode !== 'local' ? selectedTarget?.timeoutS ?? 60 : 60" /></a-form-item>
          <a-form-item v-if="form.runtimeMode === 'remote_job'" label="任务期限（秒）" required><a-input-number v-model:value="form.jobTimeoutS" aria-label="任务期限" :disabled="saving" :min="1" :max="selectedTarget?.jobTimeoutS ?? 3600" :precision="0" /></a-form-item>
        </div>
        <template v-if="form.runtimeMode !== 'local'">
          <a-alert v-if="targetsError" type="error" :message="targetsError" show-icon />
          <a-alert v-else-if="!availableTargets.length && !targetsLoading" type="info" message="暂无可用远程计算目标，请先配置计算服务。" show-icon />
          <a-form-item label="计算目标" required><a-select :value="form.target || undefined" aria-label="计算目标" :disabled="saving" :loading="targetsLoading" :options="availableTargets.map(target => ({ value: `${target.key}@${target.revision}`, label: `${target.label} · ${target.revision}${target.resourceLabels?.length ? ' · ' + target.resourceLabels.join(' / ') : ''}` }))" @change="chooseTarget" /></a-form-item>
          <template v-if="selectedTarget">
            <details class="fn-disclosure"><summary>输入结构</summary><a-table size="small" row-key="name" :pagination="false" :columns="contractColumns" :data-source="contractRows(selectedTarget.inputSchema, 'input')" /></details>
            <details class="fn-disclosure"><summary>输出结构</summary><a-table size="small" row-key="name" :pagination="false" :columns="contractColumns" :data-source="contractRows(selectedTarget.outputSchema, 'output')" /></details>
          </template>
        </template>
        <a-form-item v-else label="代码" required><FunctionCodeEditor v-model="form.code" :disabled="saving" /></a-form-item>
        <p v-if="!isNew" class="t-12 c-3 fn-form-note">已有动作绑定保持原计算配置，需要时请更新动作配置。</p>
      </section>
      <section v-show="formTab === 'metadata'">
        <h3 class="ui-form-section">参数说明</h3>
        <div v-for="(param, index) in form.inputDescriptions" :key="index" class="fn-param-row">
          <a-form-item label="参数名"><a-input v-model:value="param.name" :aria-label="`参数名 ${index + 1}`" :disabled="saving" :maxlength="64" placeholder="代码签名中的参数名" /></a-form-item>
          <a-form-item label="说明"><a-textarea v-model:value="param.desc" :aria-label="`${param.name || '新参数'} 的说明`" :disabled="saving" :maxlength="8192" :auto-size="{ minRows: 1, maxRows: 3 }" /></a-form-item>
          <a-button type="link" danger :disabled="saving" :aria-label="`移除 ${param.name || '新参数'} 的说明`" @click="form.inputDescriptions.splice(index, 1)">移除</a-button>
        </div>
        <a-button :disabled="saving || form.inputDescriptions.length >= 32" @click="form.inputDescriptions.push({ name: '', desc: '' })">添加参数说明</a-button>
        <a-form-item label="返回值说明" class="fn-form-gap"><a-textarea v-model:value="form.outputDescription" aria-label="返回值说明" :disabled="saving" :rows="2" :maxlength="8192" /></a-form-item>
        <div class="fn-form-grid">
          <a-form-item label="示例输入（JSON 对象）"><a-textarea v-model:value="form.sampleIn" aria-label="示例输入" :disabled="saving" :rows="6" class="num" /></a-form-item>
          <a-form-item label="示例输出（JSON）"><a-textarea v-model:value="form.sampleOut" aria-label="示例输出" :disabled="saving" :rows="6" class="num" /></a-form-item>
        </div>
      </section>
    </a-form>
    <template #footer><div class="fn-foot"><a-button :disabled="saving" @click="closeForm">取消</a-button><a-button type="primary" :loading="saving" :disabled="readonly || !formDirty || (!isNew && !fn)" @click="save">保存</a-button></div></template>
  </a-drawer>
</template>

<style scoped>
.fn { flex: 1; min-height: 0; min-width: 0; display: flex; gap: var(--gap); }
.fn-list { flex: none; }
.fn-filters { display: grid; gap: 8px; padding: 12px 12px 8px; flex: none; }
.fn-items { flex: 1; min-height: 0; }
.fn-item { min-height: 64px; }
.fn-list-text { display: grid; gap: 2px; min-width: 0; flex: 1; }
.fn-list-text .t-12 { font-weight: var(--fw-regular); }
.fn-ellip { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.fn-detail { flex: 1; min-width: 0; }
.fn-detail > .ant-empty, .fn-detail > .ant-result { margin: auto; }
.fn-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 16px 24px; padding: 20px 24px; flex: none; }
.fn-heading { flex: 1; min-width: 240px; }
.fn-title, .fn-actions, .fn-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 16px; min-width: 0; }
h2, h3 { margin: 0; color: var(--g10); }
.fn-title h2 { overflow-wrap: anywhere; }
.fn-meta { margin-top: 8px; }
.fn-meta > span:first-child { max-width: 360px; }
.fn-actions { flex: none; gap: 8px; }
.fn-actions :deep(.ant-btn) { white-space: nowrap; }
.fn-pending { padding: 0 24px 12px; }
.fn-tabs { padding: 0 24px; flex: none; }
.fn-tabs :deep(.ant-tabs-nav) { margin-bottom: 0; }
.fn-body { flex: 1; min-height: 0; min-width: 0; padding: 24px; }
.fn-definition, .fn-config, .fn-references { overflow: auto; }
.fn-section { display: flex; flex-direction: column; gap: 12px; margin-bottom: 24px; min-width: 0; }
.fn-section:last-child { margin-bottom: 0; }
.fn-section-head { display: flex; align-items: center; justify-content: space-between; gap: 16px; }
.fn-description { margin: 0 0 24px; max-width: 88ch; line-height: 24px; overflow-wrap: anywhere; }
.fn-return { display: flex; align-items: baseline; flex-wrap: wrap; gap: 12px 24px; padding: 16px; border: var(--border); border-radius: var(--radius); }
.fn-return code { overflow-wrap: anywhere; color: var(--g10); }
.fn-pre { margin: 0; background: var(--g2); border: var(--border); border-radius: var(--radius); padding: 16px; white-space: pre; overflow: auto; line-height: 24px; }
.fn-disclosure { min-width: 0; margin-bottom: 16px; }
.fn-disclosure > summary { cursor: pointer; color: var(--g9); padding: 12px 0; }
.fn-disclosure > summary:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
.fn-facts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 32px; margin: 0; }
.fn-facts > div { display: grid; grid-template-columns: 88px minmax(0, 1fr); gap: 16px; padding: 12px 0; border-bottom: var(--border); }
.fn-facts dt { color: var(--g8); }
.fn-facts dd { margin: 0; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fn-test { display: flex; gap: 24px; }
.fn-tcol { flex: 1; min-width: 0; min-height: 0; display: flex; flex-direction: column; gap: 12px; }
.fn-result { padding-left: 24px; border-left: var(--border); }
.fn-thead { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px 16px; align-items: center; min-height: 36px; flex: none; }
.fn-input-scroll { flex: 1; min-height: 0; overflow: auto; padding: 8px 4px 8px 0; }
.fn-fields { display: grid; align-content: start; gap: 20px; }
.fn-field { display: grid; gap: 8px; min-width: 0; }
.fn-field-label { display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px; color: var(--g8); font-size: var(--fs-12); }
.fn-field-label > span:first-child { color: var(--g10); font-size: var(--fs-14); }
.fn-param-type { margin-left: auto; }
.fn-field :deep(.ant-input-number) { width: 100%; }
.fn-trun { display: flex; justify-content: flex-end; padding-top: 12px; border-top: var(--border); flex: none; }
.fn-out { flex: 1; min-height: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.fn-vers { display: flex; flex-direction: column; gap: 16px; }
.fn-record-summary { display: flex; flex-wrap: wrap; gap: 8px 24px; flex: none; }
.fn-foot { display: flex; justify-content: flex-end; gap: 8px; }
.fn-form-tabs { margin-bottom: 24px; }
.fn-form-error { margin-bottom: 16px; }
.fn-form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 24px; }
.fn-form-wide { grid-column: 1 / -1; }
.fn-form :deep(.ant-input-number) { width: 100%; }
.fn-form-note { margin-top: 20px; }
.fn-form-gap { margin-top: 24px; }
.fn-param-row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 2fr) auto; gap: 12px; align-items: start; }
.fn-param-row > .ant-btn { margin-top: 30px; }
button.side-list-item { box-sizing: border-box; width: 100%; min-width: 0; max-width: 100%; margin: 0; border: 0; font: inherit; text-align: left; -webkit-appearance: none; appearance: none; }
button.side-list-item:not(.active):not(:hover) { background: transparent; color: var(--g9); }
@media (max-width: 1100px) {
  .fn-head, .fn-body { padding: 16px; }
  .fn-tabs { padding-inline: 16px; }
  .fn-test { flex-direction: column; overflow: auto; }
  .fn-tcol { flex: none; min-height: 320px; }
  .fn-result { padding-left: 0; padding-top: 16px; border-left: 0; border-top: var(--border); }
  .fn-input-scroll { flex: none; overflow: visible; }
}
@media (max-width: 700px) {
  .fn-facts, .fn-form-grid { grid-template-columns: minmax(0, 1fr); }
  .fn-param-row { grid-template-columns: minmax(0, 1fr) auto; }
  .fn-param-row .ant-form-item:nth-child(2) { grid-column: 1; grid-row: 2; }
}
</style>
