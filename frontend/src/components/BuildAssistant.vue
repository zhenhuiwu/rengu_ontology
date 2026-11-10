<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { CloseOutlined, SendOutlined, FullscreenOutlined, FullscreenExitOutlined } from '@ant-design/icons-vue';
import { useAppStore } from '@/stores/app';
import { message } from 'ant-design-vue';
import { assistantVersionReady, assistantCurrentDefinition, getAssistantEditBase, applyAssistantEdit, clearAssistantPrefill, generateAssistantDraft, putAssistantPrefill, type AssistantDraft, type AssistantTarget, type AssistantEditBase } from '@/api/assistant';
import { currentApiContext } from '@/api/http';
import { invalidateStaticAfterWrite } from '@/api/static';
import { invalidateActionSnapshot } from '@/api/action';
import { loadReleases } from '@/api/releases';
import { apiClient } from '@/api/http';
import { assistantFieldLabels } from '@/composables/useAssistantDraft';
import BuildPlanPanel from './BuildPlanPanel.vue';

const app = useAppStore();
const route = useRoute();
const router = useRouter();
const fieldLabel = (key:unknown) => String(key) === 'type' && result.value?.target === 'knowledge' ? '知识类型' : assistantFieldLabels[String(key)] || String(key);
const choices: { value: AssistantTarget; label: string; route: string }[] = [
  { value: 'function', label: '函数', route: 'functions' },
  { value: 'object', label: '对象类型', route: 'object-types' },
  { value: 'relation', label: '关系类型', route: 'link-types' },
  { value: 'action', label: '动作类型', route: 'action-types' },
  { value: 'metric', label: '指标口径', route: 'metrics' },
  { value: 'dimension', label: '维度', route: 'dimensions' },
  { value: 'dictionary', label: '字典', route: 'dimensions' },
  { value: 'knowledge', label: '业务知识', route: 'glossary' },
  { value: 'event', label: '事件类型', route: 'event-types' },
  { value: 'rule', label: '规则', route: 'rules' },
];
const localOpen = ref(false);
const open = computed({
  get: () => (typeof (app as { assistantOpen?: boolean }).assistantOpen === 'boolean' ? (app as { assistantOpen: boolean }).assistantOpen : localOpen.value),
  set: (value: boolean) => {
    localOpen.value = value;
    const store = app as { assistantOpen?: boolean; setAssistantOpen?: (open: boolean) => void };
    if (typeof store.setAssistantOpen === 'function') store.setAssistantOpen(value);
    else if ('assistantOpen' in store) store.assistantOpen = value;
  },
});
const planMode = ref(false);
const maximized = ref(false);
const target = ref<AssistantTarget | 'auto'>('auto');
const prompt = ref('');
const result = ref<AssistantDraft | null>(null);
const acceptedFields = ref<string[]>([]);
const history = ref<{ role: 'user' | 'assistant'; content: string }[]>([]);
const error = ref('');
const loading = ref(false);
const messages = ref<HTMLElement | null>(null);
const resultScope = ref<{ path: string; version: string } | null>(null);
const editing = ref<AssistantEditBase | null>(null);
const saving = ref(false);
const needsRebase = ref(false);
const refreshPending = ref(false);
const restoring = ref(false);
const restoreBlocked = ref('');
const restoredIntent = ref('');
const historyStart = ref(0);
const historical = ref(false);
const receipt = ref<{version:string;baseVersion:string;fields:string[];at:string}|null>(null);
const storageNotice = ref('');
const storageFull = ref(false);
const STORAGE_PREFIX = 'ontology:assistant:v1:';
const editPointerKey = computed(() => `ontology:assistant-edit:v2:${encodeURIComponent(currentApiContext().demoAs || app.persona)}:${encodeURIComponent(app.ontologyId)}:${encodeURIComponent(route.fullPath)}`);
const storageScope = () => `${STORAGE_PREFIX}${encodeURIComponent(currentApiContext().demoAs || app.persona)}:${encodeURIComponent(app.ontologyId)}:`;
const definitionKey = (value: {target:AssistantTarget;targetId:string}) => `${storageScope()}definition:${value.target}:${encodeURIComponent(value.targetId)}`;
const sessionKey = computed(() => editing.value ? definitionKey(editing.value) : `${storageScope()}${encodeURIComponent(route.fullPath)}`);
const resultContextError = computed(() => {
  if (!result.value) return '';
  if (!assistantVersionReady()) return '当前本体版本尚未确认，请等待加载完成后重试。';
  if (currentApiContext().ver || currentApiContext().previewAs) return '当前为历史版本或身份预览，不能采用建议。';
  if ((editing.value || result.value.edit) && (!editing.value || result.value.target !== editing.value.target || !sameEdit(result.value.edit, editing.value))) return '建议与原定义的目标或版本不一致，请重新读取原定义。';
  if (!resultScope.value) return '建议缺少生成时的上下文，请重新生成建议。';
  if (resultScope.value.version !== app.ontologyVersion) return `建议基于${resultScope.value.version === '—' ? '尚无发布的本体' : resultScope.value.version}，当前为${app.ontologyVersion === '—' ? '尚无发布的本体' : app.ontologyVersion}，请重新生成建议。`;
  if (resultScope.value.path !== route.fullPath) return '当前页面已变化，请返回生成建议时的页面或重新生成。';
  return '';
});
let activeKey = '';
let loadingSession = false;
let requestId = 0;
function sameEdit(left: AssistantDraft['edit'], right: AssistantDraft['edit']) {
  return !!left === !!right && (['targetId', 'version', 'lockVersion', 'baseDigest'] as const).every(key => left?.[key] === right?.[key]);
}
function mergeDraft(previous: AssistantDraft, response: AssistantDraft): AssistantDraft {
  if (previous.target !== response.target || !sameEdit(previous.edit, response.edit)) throw new Error('建议目标或原定义版本已变化，请重新读取原定义或新建对话。');
  const draft = { ...previous.draft, ...response.draft };
  for (const key of response.dropFields ?? []) delete draft[key];
  if (response.edit && response.target === 'object' && Array.isArray(previous.draft.properties) && Array.isArray(response.draft.properties)) {
    const properties = new Map<string, Record<string, unknown>>();
    for (const property of [...previous.draft.properties, ...response.draft.properties]) {
      if (!property || typeof property !== 'object' || typeof property.api !== 'string' || !property.api) throw new Error('属性修改缺少明确 API 编码，请重新生成建议。');
      properties.set(property.api, { ...properties.get(property.api), ...property });
    }
    if (properties.size > 32) throw new Error('本次累计属性修改超过32项，请分批审阅保存。');
    draft.properties = [...properties.values()];
  }
  return { ...response, draft };
}
function rememberEdit() {
  if (!editing.value) return;
  const { target, targetId, version, lockVersion, baseDigest } = editing.value;
  try { sessionStorage.setItem(editPointerKey.value, JSON.stringify({ target, targetId, version, lockVersion, baseDigest })); }
  catch { storageNotice.value = '浏览器未能保存修改入口，刷新后请重新点击 AI 辅助修改。'; }
}
function forgetEditPointer() {
  try { sessionStorage.removeItem(editPointerKey.value); } catch { /* storage unavailable */ }
}
function storedSession(key:string): any {
  try {
    const raw=sessionStorage.getItem(key);
    if(!raw||raw.length>120000)return null;
    const saved=JSON.parse(raw);
    if(![1,2].includes(saved.v)||typeof saved.prompt!=='string'||saved.prompt.length>2000||!Array.isArray(saved.history)||!saved.history.every((item:any)=>item&&['user','assistant'].includes(item.role)&&typeof item.content==='string'&&item.content.length<=24000))return null;
    return saved;
  } catch { return null; }
}
function validSnapshot(value:any,selected:{target:AssistantTarget;targetId:string}) {
  return value&&value.target===selected.target&&value.targetId===selected.targetId&&typeof value.version==='string'&&value.version.length<=32&&Number.isSafeInteger(value.lockVersion)&&value.lockVersion>0&&typeof value.name==='string'&&value.base&&typeof value.base==='object'&&!Array.isArray(value.base);
}
function previousReply(saved:any,selected:{target:AssistantTarget;targetId:string;version?:string;lockVersion?:number}) {
  for(const turn of [...saved.history].reverse()) {
    if(turn.role!=='assistant')continue;
    try { const value=JSON.parse(turn.content);if(value.target===selected.target&&value.edit?.targetId===selected.targetId&&(!selected.version||value.edit.version===selected.version)&&(!selected.lockVersion||value.edit.lockVersion===selected.lockVersion)&&value.draft&&typeof value.draft==='object'&&Object.keys(value.draft).length&&typeof value.message==='string'&&Array.isArray(value.warnings))return value as AssistantDraft; } catch { /* Not a structured preview. */ }
  }
  return null;
}
function definitionSession(selected:{target:AssistantTarget;targetId:string}) {
  const key=definitionKey(selected),stable=storedSession(key);
  if(stable?.v===2&&stable.scope===key&&validSnapshot(stable.editSnapshot,selected)&&(stable.history.length||stable.result||stable.receipt))return {key,saved:stable,edit:stable.editSnapshot as AssistantEditBase};
  const marker=`:edit:${selected.target}:${encodeURIComponent(selected.targetId)}:`;
  const legacy:{key:string;saved:any;edit:AssistantEditBase}[]=[];
  for(const oldKey of Object.keys(sessionStorage)) {
    if(!oldKey.startsWith(storageScope())||!oldKey.includes(marker))continue;
    const offset=oldKey.lastIndexOf(marker),suffix=oldKey.slice(offset+marker.length).split(':');
    if(suffix.length!==2||!/^\d+$/.test(suffix[1]))continue;
    try {
      const oldPath=decodeURIComponent(oldKey.slice(storageScope().length,offset));
      if(new URL(oldPath,window.location.origin).pathname!==route.path)continue;
      const saved=storedSession(oldKey);if(!saved||!saved.history.length&&!saved.result&&!saved.prompt)continue;
      const reply=previousReply(saved,selected),version=decodeURIComponent(suffix[0]),lockVersion=Number(suffix[1]);
      if(!reply?.edit||reply.edit.version!==version||reply.edit.lockVersion!==lockVersion)continue;
      legacy.push({key:oldKey,saved,edit:{...reply.edit,target:selected.target,name:selected.targetId,base:{}}});
    } catch { /* Malformed legacy keys cannot cross definition scopes. */ }
  }
  legacy.sort((a,b)=>b.edit.lockVersion-a.edit.lockVersion);
  return legacy[0]??(stable?.v===2&&stable.scope===key&&validSnapshot(stable.editSnapshot,selected)?{key,saved:stable,edit:stable.editSnapshot as AssistantEditBase}:null);
}
function restoreDefinitionSession(selected:{target:AssistantTarget;targetId:string}) {
  const saved=definitionSession(selected);if(!saved)return false;
  editing.value=saved.edit;
  loadSession(saved.key);
  if(!result.value) {
    result.value=previousReply(saved.saved,saved.edit);
    if(result.value)resultScope.value={path:route.fullPath,version:saved.edit.version};
  }
  historical.value=true;needsRebase.value=true;acceptedFields.value=[];
  rememberEdit();saveSession();
  return true;
}
function syncDefinitionOnOpen() {
  if (editing.value || loading.value || restoring.value || saving.value) return;
  const selected = assistantCurrentDefinition();
  if (selected?.targetId) try { restoreDefinitionSession(selected); } catch { error.value = '浏览器未能恢复历史对话；请重新读取原定义。'; }
}
async function openAssistant() {
  open.value = true;
  syncDefinitionOnOpen();




}
function closeAssistant() {
  if (saving.value) return;
  open.value = false;
}
function onGlobalKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape' || !open.value || saving.value || loading.value || restoring.value) return;
  if (typeof document !== 'undefined' && document.querySelector('.ant-popover:not(.ant-popover-hidden), .ant-select-dropdown:not(.ant-select-dropdown-hidden), .ant-modal-wrap, .ant-drawer.ant-drawer-open')) return;
  closeAssistant();
}
watch(open, async (isOpen) => {
  if (!isOpen) return;
  syncDefinitionOnOpen();
  await nextTick();
  if (typeof document !== 'undefined' && !planMode.value) {
    const input = document.getElementById('assistant-prompt');
    if (input instanceof HTMLElement) input.focus();
  }
});
async function editFunction(event: Event) {
  const value = (event as CustomEvent).detail;
  if (!value || route.name !== 'functions' || value.targetId !== route.query.fn || currentApiContext().ver || currentApiContext().previewAs) return;
  await startEdit();
}
onMounted(() => { window.addEventListener('assistant-edit-function', editFunction); window.addEventListener('keydown', onGlobalKeydown); });
onBeforeUnmount(() => { requestId++; window.removeEventListener('assistant-edit-function', editFunction); window.removeEventListener('keydown', onGlobalKeydown); });
function sessionContent() {
  const editSnapshot=editing.value?{...editing.value,base:Object.fromEntries(Object.keys(result.value?.draft??{}).filter(key=>Object.prototype.hasOwnProperty.call(editing.value!.base,key)).map(key=>[key,editing.value!.base[key]]))}:null;
  return { v: 2, scope: activeKey, prompt: prompt.value, history: history.value, result: result.value, resultScope: resultScope.value, editSnapshot, historyStart: historyStart.value, receipt: receipt.value };
}
function saveSession() {
  if (!activeKey || loadingSession) return;
  storeSession(activeKey, JSON.stringify(sessionContent()));
}
function storeSession(key: string, content: string) {
  if (content.length > 120000 || /(?:api[_ -]?key|bearer\s+|password|密码|密钥|rg_(?:live|test)_[\w-]+|sk-[\w-]{8,})/i.test(content)) {
    try { sessionStorage.removeItem(key); } catch { /* storage unavailable */ }
    if (key === activeKey) storageNotice.value = '当前内容未保存在本标签页，请勿输入密钥或密码。';
    return;
  }
  try {
    const keys = Object.keys(sessionStorage).filter(key => key.startsWith(STORAGE_PREFIX));
    if (!keys.includes(key) && keys.length >= 20) {
      if (key === activeKey) { storageFull.value = true;
        storageNotice.value = '这个标签页里还有 20 段其他页面的构建对话，当前面板只显示这一页，所以在这里看不到它们。'; }
      return;
    }
    sessionStorage.setItem(key, content);
    if (key === activeKey) { storageNotice.value = ''; storageFull.value = false; }
  }
  catch { if (key === activeKey) { storageNotice.value = '浏览器未能保存本次对话，刷新后可能丢失。'; storageFull.value = false; } }
}
function forgetOtherSessions() {
  try {
    for (const key of Object.keys(sessionStorage)) if (key.startsWith(STORAGE_PREFIX) && key !== activeKey) sessionStorage.removeItem(key);
  } catch { /* storage unavailable */ }
  saveSession();
}
function loadSession(key: string) {
  loadingSession = true;
  prompt.value = ''; history.value = []; result.value = null; resultScope.value = null; error.value = ''; storageNotice.value = ''; storageFull.value = false;
  historyStart.value=0;receipt.value=null;historical.value=false;
  try {
    const saved = storedSession(key);
    if(!saved)return;
    if(saved.v===2&&(saved.scope!==key||editing.value&&!validSnapshot(saved.editSnapshot,editing.value)))return;
    prompt.value = saved.prompt; history.value = saved.history;
    historyStart.value=Number.isSafeInteger(saved.historyStart)&&saved.historyStart>=0&&saved.historyStart<=saved.history.length?saved.historyStart:0;
    if(saved.receipt&&typeof saved.receipt.version==='string'&&typeof saved.receipt.baseVersion==='string'&&Array.isArray(saved.receipt.fields)&&saved.receipt.fields.every((field:unknown)=>typeof field==='string')&&typeof saved.receipt.at==='string')receipt.value=saved.receipt;
    const sameDefinition=!editing.value ? !saved.result?.edit : saved.result?.target===editing.value.target&&sameEdit(saved.result?.edit,editing.value);
    if (sameDefinition && saved.result && typeof saved.result === 'object' && typeof saved.result.target === 'string' && typeof saved.result.message === 'string' && saved.result.draft && typeof saved.result.draft === 'object' && Array.isArray(saved.result.warnings) && saved.resultScope && typeof saved.resultScope.path === 'string' && typeof saved.resultScope.version === 'string') {
      result.value = saved.result; resultScope.value = saved.resultScope;
    }
  } catch { /* invalid or unavailable storage */ }
  finally { loadingSession = false; }
}
function clearConversation() {
  if (saving.value) return;
  const keys = new Set([activeKey, `${storageScope()}${encodeURIComponent(route.fullPath)}`]);
  const clearedTarget = editing.value?.target ?? (result.value?.target !== 'auto' ? result.value?.target : undefined) ?? (target.value !== 'auto' ? target.value : undefined);
  forgetEditPointer();
  try { for (const key of keys) if (key) sessionStorage.removeItem(key); } catch { /* Final reset still clears the visible conversation. */ }
  editing.value = null;
  loadingSession = true;
  restoring.value = false; restoreBlocked.value = '';
  restoredIntent.value = ''; historical.value = false; needsRebase.value = false; refreshPending.value = false;
  historyStart.value=0;receipt.value=null;acceptedFields.value=[];
  requestId++; loading.value = false; prompt.value = ''; history.value = []; result.value = null; resultScope.value = null; error.value = '';
  loadingSession = false;
  storageFull.value = false;
  try {
    for (const key of keys) if (key) sessionStorage.removeItem(key);
    if (clearedTarget) clearAssistantPrefill({ target: clearedTarget, ontologyId: app.ontologyId, identity: currentApiContext().demoAs || app.persona });
    storageNotice.value = '';
  }
  catch { storageNotice.value = '当前对话已清空，但浏览器未能删除本地缓存，刷新后请核对。'; }
}
watch(() => JSON.stringify([currentApiContext().demoAs || app.persona, app.ontologyId]), () => {
  restoring.value = false; restoreBlocked.value = '';
  restoredIntent.value = ''; needsRebase.value = false; refreshPending.value = false;
  editing.value = null;
  clearAssistantPrefill();
}, { flush: 'sync' });
watch(sessionKey, (key) => {
  requestId++; loading.value = false; activeKey = key; loadSession(key);
}, { immediate: true, flush: 'sync' });
watch([prompt, history, result, resultScope, historyStart, receipt], saveSession, { deep: true, flush: 'sync' });
watch(result, (next, previous) => {
  acceptedFields.value = next && previous && next.target === previous.target && sameEdit(next.edit, previous.edit)
    ? acceptedFields.value.filter(key => Object.prototype.hasOwnProperty.call(next.draft, key) && JSON.stringify(next.draft[key]) === JSON.stringify(previous.draft[key])) : [];
}, { flush: 'sync' });
watch([history, result, error, loading], async () => {
  await nextTick();
  if (messages.value) messages.value.scrollTop = messages.value.scrollHeight;
}, { deep: true });
function onPromptKeydown(event: KeyboardEvent) {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return;
  event.preventDefault();
  void generate();
}
watch(() => route.name, name => {
  const choice = choices.find(c => c.route === name);
  if (choice) target.value = choice.value; else target.value = 'auto';
}, { immediate: true });
watch(() => route.fullPath, (path, previous) => {
  if (path !== previous) { requestId++; loading.value = false; restoring.value = false; restoreBlocked.value = ''; restoredIntent.value = ''; needsRebase.value = false; refreshPending.value = false; }
  if (editing.value && path !== previous) { editing.value = null; }
}, { flush: 'sync' });
async function startEdit(preserveIntent = false) {
  if (saving.value || loading.value || restoring.value || currentApiContext().ver || currentApiContext().previewAs) return;
  const selected = assistantCurrentDefinition();
  if (!selected?.targetId) { error.value = '请先在当前页面选择要修改的定义。'; return; }
  if (selected.blocked) { error.value = '请先保存或关闭当前页面的编辑，再读取原定义。'; return; }
  const unsent=prompt.value;
  if(!editing.value)try{restoreDefinitionSession(selected);}catch{/* A fresh server baseline remains available without storage. */}
  const question = preserveIntent&&receipt.value?.baseVersion!==editing.value?.version ? [restoredIntent.value, ...history.value.slice(historyStart.value).filter(item => item.role === 'user').map(item => item.content), unsent||prompt.value].filter(Boolean).join('\n').slice(-2000) : unsent||prompt.value;
  const id = ++requestId, path = route.fullPath, context = JSON.stringify(currentApiContext());
  restoring.value = true; restoreBlocked.value = ''; error.value = '';
  try {
    const fresh = await getAssistantEditBase(selected.target, selected.targetId);
    if (id !== requestId || path !== route.fullPath || context !== JSON.stringify(currentApiContext())) return;
    const current = assistantCurrentDefinition();
    if (current?.targetId !== selected.targetId || current.target !== selected.target || current.blocked) return;
    restoring.value = false; editing.value = fresh;
    result.value=null;resultScope.value=null;historyStart.value=history.value.length;historical.value=false;acceptedFields.value=[];
    prompt.value = question; restoredIntent.value = ''; needsRebase.value = false; rememberEdit(); saveSession(); open.value = true;
  } catch (cause) { if (id === requestId) error.value = (cause as Error).message || '无法读取原定义'; }
  finally { if (id === requestId) restoring.value = false; }
}
function modelHistory() {
  const currentHistory=history.value.slice(historyStart.value);
  const older = currentHistory.slice(0, -6).filter(item => item.role === 'user').map(item => item.content);
  const recent = currentHistory.slice(-6).map(item => ({ ...item }));
  const groups: { role: 'user'; content: string }[] = [];
  for (const [index, text] of older.entries()) {
    const line = `${index + 1}. ${text}\n`;
    if (!groups.length || groups[groups.length - 1].content.length + line.length > 4000) groups.push({ role: 'user', content: '此前按时间顺序提出的需求与修改（后提出的修改优先）：\n' });
    groups[groups.length - 1].content += line;
  }
  const combined = [...groups, ...recent];
  if (combined.length > 8 || combined.some(item => item.content.length > (item.role === 'user' ? 4000 : 24000)) || combined.reduce((sum, item) => sum + item.content.length, 0) > 48000) throw new Error('本次对话内容过长，请新建对话并概括仍需保留的要求。');
  return combined;
}
async function generate() {
  if (!prompt.value.trim() || loading.value || restoring.value || saving.value || restoreBlocked.value || needsRebase.value || historical.value) return;
  if (!assistantVersionReady()) { error.value = '当前本体版本尚未确认，请等待加载完成后重试。'; return; }
  if (history.value.length-historyStart.value >= 20) { error.value = '本次对话已达到 10 轮，请新建对话并概括仍需保留的要求。'; return; }
  let prior: ReturnType<typeof modelHistory>;
  try { prior = modelHistory(); } catch (e) { error.value = (e as Error).message; return; }
  const id = ++requestId;
  const path = route.fullPath, version = app.ontologyVersion, key = activeKey;
  const question = prompt.value.trim();
  if (result.value && resultContextError.value) { error.value = resultContextError.value; return; }
  const currentTarget = editing.value?.target ?? (result.value && result.value.target !== 'auto' && Object.keys(result.value.draft).length ? result.value.target : undefined);
  const selected = assistantCurrentDefinition();
  error.value = ''; loading.value = true;
  try {
    const edit = editing.value ? { targetId: editing.value.targetId, lockVersion: editing.value.lockVersion, version: editing.value.version, ...(editing.value.baseDigest ? { baseDigest: editing.value.baseDigest } : {}) } : undefined;
    const current = currentTarget ? { target: currentTarget, draft: result.value?.draft ?? {}, ...(edit ? { edit } : {}) } : undefined;
    const response = await generateAssistantDraft('auto', question, prior, edit, {
      ...(current ? { current } : {}), ...(selected?.targetId ? { selected } : {}), ...(target.value !== 'auto' ? { pageTarget: target.value } : {}),
    });
    if (id === requestId && key === activeKey && path === route.fullPath && version === app.ontologyVersion) {
      if (!response.intent || !['continue', 'explain', 'revise_draft', 'edit_selected', 'new_module'].includes(response.intent)
        || !Array.isArray(response.fields) || response.fields.some(field => typeof field !== 'string')
        || !Array.isArray(response.dropFields) || response.dropFields.some(field => typeof field !== 'string')
        || new Set(response.fields).size !== response.fields.length || response.fields.length !== Object.keys(response.draft).length
        || new Set(response.dropFields).size !== response.dropFields.length || response.dropFields.some(field => response.fields!.includes(field))
        || response.fields.some(field => !Object.prototype.hasOwnProperty.call(response.draft, field))
        || response.target !== 'auto' && !choices.some(choice => choice.value === response.target)) throw new Error('建议缺少有效的结构化意图，请重新生成。');
      if (response.target === 'auto' && (!['continue', 'explain'].includes(response.intent) || response.fields.length || response.dropFields.length)
        || response.intent === 'new_module' && response.edit) throw new Error('建议意图与目标不一致，请重新生成。');
      if (response.intent === 'explain' && (response.fields.length || response.dropFields.length)) throw new Error('解释回复不能修改或撤销草稿，请重新生成。');
      if (response.dropFields.length && (!current || ['new_module', 'edit_selected'].includes(response.intent)
        || response.dropFields.some(field => !Object.prototype.hasOwnProperty.call(current.draft, field)))) throw new Error('撤销字段不属于当前待采用草稿，请重新生成。');
      const { editBase, ...reply } = response;
      const turns = [{ role: 'user' as const, content: question }, { role: 'assistant' as const, content: JSON.stringify(reply) }];
      if (response.intent === 'new_module' && current) {
        history.value.push(...turns); error.value = '已识别为新建定义；当前草稿已保留，请新建对话后继续。'; return;
      }
      let preview: AssistantDraft;
      if (response.intent === 'edit_selected') {
        const live = assistantCurrentDefinition();
        if (!selected || live?.targetId !== selected.targetId || live.target !== selected.target || live.blocked
          || !validSnapshot(editBase, selected) || response.target !== selected.target || !sameEdit(response.edit, editBase)) throw new Error('当前选中定义或原版本已变化，请重新读取原定义。');
        const previousHistory = [...history.value];
        editing.value = editBase!;
        history.value = previousHistory; historyStart.value = previousHistory.length;
        historical.value = false; needsRebase.value = false; receipt.value = null; acceptedFields.value = [];
        preview = reply; rememberEdit();
      } else {
        if (response.intent === 'revise_draft' && !current || current && response.target !== current.target
          || !current && response.intent === 'continue' && response.fields.length
          || !sameEdit(response.edit, edit)) throw new Error('建议目标或原定义版本已变化，请重新读取原定义或新建对话。');
        preview = current && result.value ? mergeDraft(result.value, reply) : reply;
      }
      history.value.push(...turns);
      prompt.value = ''; result.value = preview; resultScope.value = { path, version };
    }
  } catch (e) {
    if (id === requestId && (e as Error).name !== 'AbortError') error.value = (e as Error).message || '生成失败，请重试';
  } finally { if (id === requestId) loading.value = false; }
}
async function apply() {
  if (!result.value || restoring.value || restoreBlocked.value || saving.value || needsRebase.value || historical.value) return;
  if (resultContextError.value) { error.value = resultContextError.value; return; }
  error.value = '';
  const choice = choices.find(c => c.value === result.value!.target);
  if (!choice) return;
  if (result.value.target === 'auto') return;
  const draft = result.value.edit ? Object.fromEntries(Object.entries(result.value.draft).filter(([key]) => acceptedFields.value.includes(key))) : result.value.draft;
  if (result.value.edit && !Object.keys(draft).length) { error.value = '请选择要采用的修改。'; return; }
  if (result.value.edit) {
    const current = assistantCurrentDefinition(), edit = result.value.edit;
    if (!editing.value || current?.targetId !== edit.targetId || current.target !== result.value.target || current.blocked) { error.value = '当前目标或编辑状态已变化，请先处理当前表单并重新读取原定义。'; return; }
    const path = route.fullPath, context = JSON.stringify(currentApiContext()), id = ++requestId;
    const sourceKey = activeKey, target = result.value.target;
    const sourceSession = JSON.parse(JSON.stringify(sessionContent()));
    saving.value = true;
    try {
      const saved = await applyAssistantEdit(target, edit, draft);
      const acknowledgement = {version:saved.ver,baseVersion:edit.version,fields:Object.keys(draft),at:new Date().toISOString()};
      const turn = {role:'assistant' as const,content:JSON.stringify({target,message:`已保存${Object.keys(draft).map(fieldLabel).join('、')}。`,draft:{},warnings:[],edit})};
      sourceSession.receipt = acknowledgement; sourceSession.history.push(turn);
      storeSession(sourceKey, JSON.stringify(sourceSession));
      if (id !== requestId || context !== JSON.stringify(currentApiContext()) || path !== route.fullPath) return;
      receipt.value=acknowledgement; history.value.push(turn);
      needsRebase.value = true;historical.value=true;rememberEdit();saveSession();
      invalidateStaticAfterWrite(saved.ver); invalidateActionSnapshot();
      await Promise.allSettled([loadReleases(), apiClient('static').get('/meta/capabilities')]);
      if (id !== requestId || context !== JSON.stringify(currentApiContext()) || path !== route.fullPath) return;
      refreshPending.value = true; refreshDefinition();
      error.value = '所选修改已保存；继续修改前请重新读取原定义。';
      message.success('所选修改已保存并生效');
    } catch (cause) {
      if (id === requestId) { error.value = (cause as Error).message || '保存失败，建议已保留'; needsRebase.value = (cause as { code?: string }).code === 'VERSION_CONFLICT'; }
    } finally { saving.value = false; }
    return;
  }
  const prefill = { target: result.value.target, draft, ontologyId: app.ontologyId, version: app.ontologyVersion, identity: currentApiContext().demoAs || app.persona, edit: result.value.edit };
  const sourceKey = activeKey, version = app.ontologyVersion;
  try {
    putAssistantPrefill(prefill);
    const failure = route.name === choice.route ? undefined : await router.push({ name: choice.route, query: { ...route.query, ontology: app.ontologyId } });
    if (failure || route.name !== choice.route || app.ontologyId !== prefill.ontologyId || app.ontologyVersion !== version || sourceKey.split(':')[3] !== encodeURIComponent(currentApiContext().demoAs || app.persona)) { clearAssistantPrefill(); error.value = '上下文已变化，请重新生成建议'; return; }
    await nextTick();
    window.dispatchEvent(new CustomEvent('assistant-prefill', { detail: prefill }));
    open.value = false;
  } catch { clearAssistantPrefill(); error.value = '无法进入目标页面，请重试'; }
}
function refreshDefinition() {
  if (assistantCurrentDefinition()?.blocked) { error.value = '所选修改已保存，当前新打开的表单已保留；关闭表单后可刷新定义。'; return; }
  refreshPending.value = false;
  window.dispatchEvent(new CustomEvent('assistant-definition-saved', { detail: { path: route.fullPath } }));
}
function assistantMessage(content: string): string {
  try { return (JSON.parse(content) as AssistantDraft).message; } catch { return content; }
}
function display(value: unknown): string {
  if (value == null) return '—';
  if (Array.isArray(value)) return value.map(display).join('、');
  if (typeof value === 'object') return Object.entries(value).map(([k, v]) => `${fieldLabel(k)}：${display(v)}`).join('；');
  return String(value);
}
function toggleField(key: string, checked: boolean) {
  acceptedFields.value = checked ? [...acceptedFields.value, key] : acceptedFields.value.filter(value => value !== key);
}
</script>

<template>
  <div v-if="open" class="assistant">

    <section class="assistant-panel" :class="{ maximized }" role="dialog" aria-modal="false" aria-label="构建助手">
      <header class="assistant-header"><strong>构建助手<span v-if="editing"> · 修改 {{ editing.name }}</span></strong><div class="assistant-header-actions"><button v-if="choices.some(choice => choice.route === route.name)" type="button" class="assistant-clear" :disabled="loading || restoring || saving" @click="startEdit(!!editing || !!restoreBlocked)">{{ editing || restoreBlocked ? '重新读取原定义' : '修改当前定义' }}</button><a-popconfirm title="清空当前页面的对话和未发送内容？" ok-text="清空" cancel-text="取消" :overlay-style="{ zIndex: 1080 }" @confirm="clearConversation"><button type="button" class="assistant-clear" :disabled="saving">新建对话</button></a-popconfirm><button type="button" class="assistant-close" :aria-label="maximized ? '恢复窗口' : '放大窗口'" @click="maximized = !maximized"><FullscreenExitOutlined v-if="maximized" /><FullscreenOutlined v-else /></button><button type="button" class="assistant-close" aria-label="关闭助手" :disabled="saving" @click="closeAssistant"><CloseOutlined /></button></div></header>
      <nav class="assistant-mode" aria-label="构建模式"><a-radio-group v-model:value="planMode" button-style="solid" :disabled="loading || restoring || saving"><a-radio-button :value="false">单定义对话</a-radio-button><a-radio-button :value="true">跨模块构建计划</a-radio-button></a-radio-group></nav>
      <BuildPlanPanel v-if="planMode" />
      <div v-show="!planMode" ref="messages" class="assistant-body">
        <div v-if="restoring" class="assistant-pending" role="status">正在读取原定义…</div>
        <div v-else-if="restoreBlocked" class="assistant-error" role="alert">{{ restoreBlocked }}</div>
        <template v-else>
        <div v-if="!history.length && !result" class="assistant-empty">
          <template v-if="editing"><strong>想如何修改这个{{ choices.find(choice => choice.value === editing?.target)?.label }}？</strong><p>描述需要调整的内容，其余定义会保留。</p></template>
          <template v-else><strong>有什么可以帮你构建？</strong><p>例如：创建一个函数，根据状态生成标签</p><p>或者描述一个对象、关系或规则</p></template>
        </div>
        <div v-if="history.length" class="assistant-history"><template v-for="(turn, index) in history" :key="index"><div v-if="turn.role === 'user'" class="assistant-turn"><b>你</b><p>{{ turn.content }}</p></div><div v-else class="assistant-turn reply"><b>助手</b><p>{{ assistantMessage(turn.content) }}</p></div></template></div>
        <p v-if="historical" class="assistant-note" role="status">历史对话（只读）。重新读取原定义后可以继续修改。</p><p v-if="receipt" class="assistant-note" role="status">已保存 {{ receipt.fields.map(fieldLabel).join('、') }}</p><div v-if="loading" class="assistant-pending">正在生成建议…</div>
        <div v-if="error" class="assistant-error" role="alert">{{ error }}</div>
        <a-button v-if="needsRebase" :disabled="saving" @click="startEdit(true)">重新读取并保留修改要求</a-button>
        <a-button v-if="refreshPending" :disabled="saving" @click="refreshDefinition">刷新当前定义</a-button>
        <div v-if="storageNotice" class="assistant-error" role="status">{{ storageNotice }} <a-popconfirm v-if="storageFull" title="删除这个标签页里其他页面保存的构建对话？当前这段会保留。" ok-text="清理" cancel-text="取消" :overlay-style="{ zIndex: 1080 }" @confirm="forgetOtherSessions"><button type="button" class="assistant-clear">清理其他页面的对话</button></a-popconfirm></div>
        <div v-if="result" class="assistant-result">
          <div class="assistant-result-title">建议预览 · {{ result.edit ? `修改 ${editing?.name || result.edit.targetId}` : choices.find(c => c.value === result?.target)?.label || '待明确模块' }} <span>{{ historical ? (receipt?.baseVersion === result.edit?.version ? '已保存' : '历史建议 · 只读') : result.target === 'function' ? '待校验' : '待确认' }}</span></div>
          <p>{{ result.message }}</p>
          <dl><template v-for="(value, key) in result.draft" :key="key"><dt><a-checkbox v-if="result.edit" :disabled="historical || needsRebase" :checked="acceptedFields.includes(String(key))" @change="(e: any) => toggleField(String(key), e.target.checked)">{{ fieldLabel(key) }}</a-checkbox><template v-else>{{ fieldLabel(key) }}</template></dt><dd v-if="result.edit && editing">原值：{{ Object.prototype.hasOwnProperty.call(editing.base,String(key)) ? display(editing.base[String(key)]) : '原值未缓存（旧对话）' }}</dd><dd>{{ result.edit ? '建议：' : '' }}{{ display(value) }}</dd></template></dl>
          <ul v-if="result.warnings?.some(w => !w.includes('函数代码未经验证'))"><li v-for="warning in result.warnings.filter(w => !w.includes('函数代码未经验证'))" :key="warning">{{ warning }}</li></ul>
          <p class="assistant-note">{{ result.edit ? '保存勾选字段。' : '确认后进入表单。' }}</p>
          <p v-if="resultContextError" class="assistant-error" role="status">{{ resultContextError }}</p>
          <a-button v-if="result.target !== 'auto' && Object.keys(result.draft).length" type="primary" block :loading="saving" :disabled="loading || historical || needsRebase || !!resultContextError || !!result.edit && !acceptedFields.length" @click="apply">{{ result.edit ? '采用所选修改并保存' : '确认并进入表单' }}</a-button>
        </div>
        </template>
      </div>
      <div v-show="!planMode" class="assistant-composer">
        <div class="assistant-input-box">
          <a-textarea id="assistant-prompt" v-model:value="prompt" :auto-size="{ minRows: 2, maxRows: 6 }" :maxlength="2000" :disabled="loading || restoring || saving || needsRebase || !!restoreBlocked" aria-label="输入构建需求" placeholder="描述你想构建或调整的内容" @keydown="onPromptKeydown" />
          <div class="assistant-composer-actions"><span>Enter 发送 · Shift + Enter 换行</span><a-button type="primary" :loading="loading" :disabled="!prompt.trim() || loading || restoring || saving || historical || needsRebase || !!restoreBlocked" aria-label="发送" @click="generate"><template #icon><SendOutlined /></template>发送</a-button></div>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.assistant { position: fixed; top: calc(var(--topbar-h) + 8px); right: 16px; z-index: 1010; }


.assistant-panel { width: min(880px, calc(100vw - 32px)); height: min(780px, calc(100vh - var(--topbar-h) - 24px)); height: min(780px, calc(100dvh - var(--topbar-h) - 24px)); display: flex; flex-direction: column; background: var(--g1); border: var(--border); border-radius: 16px; box-shadow: 0 16px 48px #172a4d2b; overflow: hidden; }
.assistant-panel.maximized { position: fixed; top: 16px; right: 16px; width: calc(100vw - 32px); height: calc(100vh - 32px); height: calc(100dvh - 32px); }
.assistant-mode { padding: 12px 20px; border-bottom: var(--border); flex-shrink: 0; }
.assistant-header { flex-shrink: 0; display: flex; align-items: center; justify-content: space-between; padding: 14px 20px; border-bottom: var(--border); }
.assistant-header-actions { display: flex; align-items: center; gap: 12px; }
.assistant-header-actions :deep(.ant-select) { width: 150px; }
.assistant-header strong { display: block; font-size: var(--fs-16); font-weight: var(--fw-strong); color: var(--g10); }
.assistant-header small { display: block; margin-top: 4px; color: var(--g8); }
.assistant-close { border: 0; border-radius: 4px; background: transparent; color: var(--g8); min-width: 28px; min-height: 28px; padding: 4px; display: inline-flex; align-items: center; justify-content: center; cursor: pointer; }
.assistant-close:hover:not(:disabled) { background: var(--g3); color: var(--g10); }
.assistant-clear { border: 0; border-radius: 4px; background: transparent; color: var(--g8); font-size: var(--fs-12); padding: 2px 6px; cursor: pointer; }
.assistant-clear:hover:not(:disabled) { background: var(--g3); color: var(--g10); }
.assistant-context { display: grid; grid-template-columns: auto 1fr; gap: 5px 12px; background: var(--g2); padding: 12px 20px; font-size: var(--fs-12); color: var(--g8); }
.assistant-context strong { color: var(--g10); font-weight: var(--fw-strong); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.assistant-body { flex: 1; min-height: 0; min-width: 0; overflow: auto; padding: 20px 24px; }
.assistant-empty { color: var(--g8); padding: 12px 0; }
.assistant-empty strong { color: var(--g10); font-size: var(--fs-16); font-weight: var(--fw-strong); }
.assistant-empty p { margin: 10px 0 0; font-size: var(--fs-14); }
.assistant-history { display: flex; flex-direction: column; gap: 12px; }
.assistant-turn { align-self: flex-end; max-width: 85%; min-width: 0; padding: 10px 14px; border-radius: 12px; background: var(--brand-bg); font-size: var(--fs-14); overflow-wrap: anywhere; }
.assistant-turn.reply { align-self: flex-start; background: var(--g2); }
.assistant-turn b { color: var(--g8); font-weight: var(--fw-strong); }
.assistant-turn p { white-space: pre-wrap; margin: 4px 0 0; }
.assistant-pending { margin-top: 12px; color: var(--g8); font-size: var(--fs-14); }
.assistant-composer { flex-shrink: 0; padding: 12px 20px 18px; border-top: var(--border); background: var(--g1); }
.assistant-input-box { border: var(--border); border-radius: 10px; padding: 4px 6px 6px; }
.assistant-input-box:focus-within { border-color: var(--brand); box-shadow: 0 0 0 2px var(--brand-bg); box-shadow: 0 0 0 2px color-mix(in srgb, var(--brand) 16%, transparent); }
.assistant-composer :deep(textarea) { resize: none; border: 0; box-shadow: none; background: transparent; color: var(--g10); }
.assistant-composer-actions { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 0 4px; color: var(--g8); font-size: var(--fs-12); }
.assistant-error { margin-top: 12px; color: var(--error); }
.assistant-result { min-width: 0; overflow-x: auto; margin-top: 18px; border: var(--border); border-radius: 10px; padding: 14px; background: var(--g2); }
.assistant-result-title { font-weight: var(--fw-strong); color: var(--g10); }
.assistant-result-title span { float: right; color: var(--warning); font-size: var(--fs-12); font-weight: var(--fw-regular); }
.assistant-result p { margin: 10px 0; white-space: pre-wrap; }
.assistant-result dl { margin: 0; font-size: var(--fs-12); }
.assistant-result dt { color: var(--g8); margin-top: 9px; }
.assistant-result dd { margin: 2px 0 0; color: var(--g9); overflow-wrap: anywhere; white-space: pre-wrap; }
.assistant-result ul { padding-left: 18px; color: var(--warning); }
.assistant-note { color: var(--g8); font-size: var(--fs-12); }
button:focus-visible { outline: 2px solid var(--brand); outline-offset: 3px; }
</style>
