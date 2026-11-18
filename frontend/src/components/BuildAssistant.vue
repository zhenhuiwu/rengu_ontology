<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { CloseOutlined, SendOutlined, FullscreenOutlined, FullscreenExitOutlined, PlusOutlined, HistoryOutlined, CheckOutlined, EditOutlined, DeleteOutlined } from '@ant-design/icons-vue';
import { useAppStore } from '@/stores/app';
import { useAuthStore } from '@/stores/auth';
import { useRouter } from 'vue-router';
import { assistantCurrentDefinition, assistantVersionReady, type AssistantCurrentDefinition } from '@/api/assistant';
import { apiClient, currentApiContext, isApiError } from '@/api/http';
import { invalidateStaticAfterWrite } from '@/api/static';
import { invalidateActionSnapshot } from '@/api/action';
import { loadReleases } from '@/api/releases';
import {
  applyWholeBuildPlan, cancelBuildJob, resumeBuildJob, getBuildPlan, listBuildPlans, verifyBuildPlan,
  createBuildConversation, listBuildConversations, getBuildConversation, sendBuildMessage,
  renameBuildConversation, deleteBuildConversation,
  type BuildConversationSummary, type StoredBuildConversation, type StoredBuildMessage, type SendBuildMessage,
  type BuildConversationTurn, type BuildPlan, type BuildPlanSummary, type BuildStep, type BuildOrigin,
} from '@/api/autoOntologyPlans';
import { assistantFieldLabels } from '@/composables/useAssistantDraft';
import QaReplyText from '@/pages/qa/components/QaReplyText.vue';
import BuildJobHistory from './BuildJobHistory.vue';
import AssistantQueue from './AssistantQueue.vue';
import Disclosure from './Disclosure.vue';
import { useAssistantQueue } from '@/composables/useAssistantQueue';

const app = useAppStore();
const auth = useAuthStore();
const router = useRouter();
const origin = ref<BuildOrigin>({});
const receiving = ref(false);
interface ConversationEntry extends BuildConversationTurn { planId?: string; seq?: number; pending?: boolean; requestId?: string }
interface LegacyConversation { key: string; title: string; history: BuildConversationTurn[]; prompt: string; draft?: Record<string, unknown> }
const open = computed({ get: () => app.assistantOpen, set: value => app.setAssistantOpen(value) });
const maximized = ref(false);
const prompt = ref('');
const history = ref<ConversationEntry[]>([]);
const plan = ref<BuildPlan | null>(null);
const conversation = ref<BuildConversationSummary | null>(null);
const conversations = ref<BuildConversationSummary[]>([]);
const nextConversation = ref<number | null>(null);
const nextBefore = ref<number | null>(null);
const restoredConversationId = ref('');
const creationKey = ref('');
const freshConversation = ref(false);
const pendingMessage = ref<{ signature: string; body: SendBuildMessage }>();
const renameTarget = ref<BuildConversationSummary>();
const renameTitle = ref('');
const historyError = ref('');
const plans = ref<BuildPlanSummary[]>([]);
const legacyConversations = ref<LegacyConversation[]>([]);
const legacyPreview = ref<LegacyConversation>();
const legacyContext = ref<BuildConversationTurn[]>([]);
const busy = ref(false);
const saving = ref(false);
const jobBusy = ref(false);
const progressError = ref('');
const error = ref('');
const notice = ref('');
const historyOpen = ref(false);
const detailOpen = ref(false);
const activePane = ref<'chat' | 'detail' | 'history'>('chat');
const capabilityStateNames: Record<string, string> = { defined: '定义可用', configured: '配置就绪', inactive: '尚未启用', needs_configuration: '配置待补齐', unverifiable: '暂时无法核验' };
const dataReadStateNames: Record<string, string> = { readable: '实际读取成功', empty: '当前可见范围没有记录', not_ready: '工程配置待补齐', unverifiable: '读取尚未核实' };
watch(historyOpen, value => { if (value) activePane.value = 'history'; else if (activePane.value === 'history') activePane.value = 'chat'; });
watch(detailOpen, value => { if (value) activePane.value = 'detail'; else if (activePane.value === 'detail') activePane.value = 'chat'; });
function switchPane(next: 'chat' | 'detail' | 'history') {
  if (next === 'history') { detailOpen.value = false; activePane.value = 'history'; if (!historyOpen.value) void showHistory(); return; }
  if (next === 'detail') { if (!plan.value) return; historyOpen.value = false; detailOpen.value = true; activePane.value = 'detail'; return; }
  historyOpen.value = false; detailOpen.value = false; activePane.value = 'chat';
}
const messages = ref<HTMLElement | null>(null);
const selectedDefinition = ref<AssistantCurrentDefinition>();
const restoredPlanId = ref('');
const scope = computed(() => {
  const context = currentApiContext();
  return JSON.stringify([auth.user?.code ?? context.demoAs ?? '', app.ontologyId, context.ver, context.previewAs, ...(context.dataPurpose ? [context.dataPurpose] : [])]);
});
const storageKey = computed(() => `ontology:build-conversation:v3:${scope.value}`);
const readonly = computed(() => !!currentApiContext().ver || !!currentApiContext().previewAs);
const pendingSteps = computed(() => plan.value?.steps.filter(step => step.state !== 'applied') ?? []);
const savedCount = computed(() => plan.value?.steps.filter(step => step.state === 'applied').length ?? 0);
const engineeringGaps = computed(() => plan.value?.specification?.verification?.engineering?.filter(item => item.readiness !== 'configured') ?? []);
const hasRemainingWork = computed(() => !!engineeringGaps.value.length || !!plan.value?.coverage?.questions.some(item => item.state === 'unresolved')
  || !!plan.value?.specification?.verification?.capabilities?.some(item => ['needs_configuration', 'unverifiable'].includes(item.state)));
const backgroundActive = computed(() => !!plan.value?.job && ['queued', 'running', 'recovering', 'cancel_requested'].includes(plan.value.job.state));
const canResume = computed(() => !!plan.value?.job?.matchesPlan && ['failed', 'blocked', 'cancelled'].includes(plan.value.job.state) && pendingSteps.value.length > 0);
const jobNames: Record<string, string> = { queued: '等待后台保存', running: '正在后台保存', recovering: '等待恢复处理', cancel_requested: '正在取消', completed: '保存完成', failed: '需要处理', blocked: '等待条件恢复', cancelled: '已停止后续保存' };
const targetNames: Record<string, string> = { object: '对象', relation: '关系', action: '动作', metric: '指标', dimension: '维度', dictionary: '字典', knowledge: '业务知识', event: '事件', rule: '规则', function: '函数', lifecycle: '生命周期', shared_property: '共享属性', interface: '对象接口', collection: '对象集合', governance: '治理策略', connection: '数据连接', read_binding: '数据绑定', automation: '自动化流程', condition: '业务条件', source_mapping: '数据来源映射' };
const stateNames: Record<string, string> = { pending: '待保存', reviewed: '待保存', failed: '需要处理', applied: '已保存', completed: '已保存' };
const planSummary = computed(() => {
  const counts = new Map<string, number>();
  for (const step of plan.value?.steps ?? []) counts.set(targetNames[step.target] || step.target, (counts.get(targetNames[step.target] || step.target) ?? 0) + 1);
  return [...counts].map(([name, count]) => `${count}项${name}`).join('、');
});
let generation = 0;
let restoring = false;
let pollTimer: ReturnType<typeof setTimeout> | undefined;
let polling = false;
let disposed = false;
const queued = useAssistantQueue('build', computed(() => conversation.value?.id || restoredConversationId.value),
  computed(() => open.value && !!auth.user && !readonly.value && !app.workspaceLoading && !app.workspaceError),
  async item => {
    const token = generation;
    const value = await getBuildConversation(item.conversationId);
    if (token !== generation) return;
    const unsent = prompt.value.trim() === item.message ? '' : prompt.value;
    acceptConversation(value, true);
    prompt.value = unsent;
    persist();
  }, async () => { if (!busy.value && !jobBusy.value && !receiving.value && !queued.submitting.value) await restorePlan(true); });

function submitMessage() {
  if (pendingMessage.value?.signature === JSON.stringify({ question: prompt.value.trim() })) return send();
  return queued.enqueue(prompt.value);
}
let retainScroll = false;
const refreshedJobs = new Set<string>();
const sensitive = /(?:api[_ -]?key|bearer\s+|password|密码|密钥|rg_(?:live|test)_[\w-]+|sk-[\w-]{8,})/i;
const display = (value: unknown): string => typeof value === 'string' ? value : value === undefined ? '未配置' : JSON.stringify(value, null, 2);
const stepName = (step: BuildStep) => String(step.patch.name || step.patch.title || step.receipt?.targetId || step.targetId || targetNames[step.target] || step.target);
const dependencyNames = (step: BuildStep) => step.dependsOn.map(key => plan.value?.steps.find(item => item.key === key)).filter((item): item is BuildStep => !!item).map(stepName).join('、');

function persist() {
  if (restoring) return;
  const value = JSON.stringify({ history: conversation.value ? [] : history.value, prompt: prompt.value,
    planId: plan.value?.id || restoredPlanId.value, legacyContext: legacyContext.value,
    conversationId: conversation.value?.id || restoredConversationId.value, creationKey: creationKey.value,
    fresh: freshConversation.value, pendingMessage: pendingMessage.value });
  try {
    if (value.length > 200000 || sensitive.test(value)) {
      sessionStorage.removeItem(storageKey.value);
      if (plan.value) sessionStorage.removeItem(`${storageKey.value}:plan:${plan.value.id}`);
      notice.value = value.length > 200000 ? '当前对话较长，浏览器未缓存全文。已保存的构建仍可从历史中继续。' : '当前内容包含凭据标记，浏览器未缓存对话。';
      return;
    }
    sessionStorage.setItem(storageKey.value, value);
    if (conversation.value) sessionStorage.setItem(`${storageKey.value}:draft:${conversation.value.id}`, prompt.value);
    if (plan.value) sessionStorage.setItem(`${storageKey.value}:plan:${plan.value.id}`, value);
    notice.value = '';
  } catch { notice.value = '浏览器未能缓存对话，已保存的构建仍可从历史中继续。'; }
}
function readSession(key: string) {
  try {
    const raw = sessionStorage.getItem(key);
    if (!raw || raw.length > 200000) return;
    const value = JSON.parse(raw);
    if (!Array.isArray(value.history) || typeof value.prompt !== 'string' || value.prompt.length > 4000) return;
    if (value.planId && (typeof value.planId !== 'string' || value.planId.length > 64)) return;
    const validTurns = value.history.every((turn: ConversationEntry) => turn
      && ['user', 'assistant'].includes(turn.role)
      && typeof turn.content === 'string' && turn.content.length <= 8000
      && (!turn.planId || typeof turn.planId === 'string' && turn.planId.length <= 64));
    if (!validTurns) return;
    if (value.legacyContext && (!Array.isArray(value.legacyContext) || value.legacyContext.length > 7 || !value.legacyContext.every((turn: BuildConversationTurn) => turn?.role === 'user' && typeof turn.content === 'string' && turn.content.length <= 8000))) return;
    if (value.conversationId && (typeof value.conversationId !== 'string' || value.conversationId.length > 64)) return;
    if (value.creationKey && (typeof value.creationKey !== 'string' || !/^[a-f0-9]{32}$/.test(value.creationKey))) return;
    const pending = value.pendingMessage;
    if (pending && (typeof pending.signature !== 'string' || pending.signature.length > 10000
      || typeof pending.body?.prompt !== 'string' || pending.body.prompt.length > 4000
      || !/^[a-f0-9-]{36}$/.test(pending.body?.requestId ?? '') || !Number.isInteger(pending.body?.version))) return;
    return value as { history: ConversationEntry[]; prompt: string; planId?: string; legacyContext?: BuildConversationTurn[]; conversationId?: string; creationKey?: string; fresh?: boolean; pendingMessage?: { signature: string; body: SendBuildMessage } };
  } catch { return; }
}
function restore() {
  restoring = true;
  const value = readSession(storageKey.value);
  prompt.value = value?.prompt ?? '';
  history.value = value?.history ?? [];
  restoredPlanId.value = value?.planId ?? '';
  legacyContext.value = value?.legacyContext ?? [];
  restoredConversationId.value = value?.conversationId ?? '';
  creationKey.value = value?.creationKey ?? '';
  freshConversation.value = value?.fresh ?? false;
  pendingMessage.value = value?.pendingMessage;
  restoring = false;
}
function newConversation() {
  if (busy.value || jobBusy.value) return;
  persist();
  generation++;
  plan.value = null;
  conversation.value = null;
  origin.value = {};
  restoredConversationId.value = '';
  nextBefore.value = null;
  creationKey.value = '';
  freshConversation.value = true;
  pendingMessage.value = undefined;
  restoredPlanId.value = '';
  selectedDefinition.value = undefined;
  legacyContext.value = [];
  history.value = [];
  prompt.value = '';
  error.value = '';
  detailOpen.value = false;
  progressError.value = '';
  persist();
  void focusInput();
}
async function focusInput() {
  await nextTick();
  document.getElementById('assistant-prompt')?.focus();
}
function accept(value: BuildPlan) {
  plan.value = value;
  restoredPlanId.value = value.id;
  persist();
}
function storedTurn(turn: StoredBuildMessage): ConversationEntry {
  return { role: turn.role, content: turn.content, seq: turn.seq, ...(turn.planId ? { planId: turn.planId } : {}),
    ...(turn.pending ? { pending: true } : {}), ...(turn.requestId ? { requestId: turn.requestId } : {}) };
}
function acceptConversation(value: StoredBuildConversation, keepOlder = false) {
  const switched = conversation.value?.id !== value.id;
  if (switched) persist();
  let older = keepOlder && conversation.value?.id === value.id
    ? history.value.filter(turn => turn.seq && turn.seq < (value.messages[0]?.seq ?? Infinity)) : [];
  if (older.length && older[older.length - 1]?.seq !== (value.messages[0]?.seq ?? 1) - 1) older = [];
  history.value = [...older, ...value.messages.map(storedTurn)];
  conversation.value = { id: value.id, title: value.title, version: value.version, messageCount: value.messageCount };
  origin.value = value.origin || {};
  if (switched) {
    try { prompt.value = sessionStorage.getItem(`${storageKey.value}:draft:${value.id}`) || ''; }
    catch { prompt.value = ''; }
    pendingMessage.value = undefined;
  }
  restoredConversationId.value = value.id;
  nextBefore.value = older.length ? nextBefore.value : value.nextBefore;
  plan.value = value.plan;
  restoredPlanId.value = value.plan?.id ?? '';
  legacyContext.value = [];
  freshConversation.value = false;
  persist();
}
async function ensureConversation(token: number) {
  if (conversation.value) return;
  let value: StoredBuildConversation;
  if (restoredConversationId.value) value = await getBuildConversation(restoredConversationId.value);
  else {
    const turns = [...legacyContext.value, ...history.value].filter(turn => turn.content.length > 0).map(turn => ({ role: turn.role, content: turn.content,
      ...('planId' in turn && typeof turn.planId === 'string' && turn.planId ? { planId: turn.planId } : {}) }));
    const planId = plan.value?.id || restoredPlanId.value || undefined;
    if (!creationKey.value) { creationKey.value = crypto.randomUUID().replace(/-/g, ''); persist(); }
    let key = creationKey.value;
    if (turns.length) {
      const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify({ turns, planId })));
      key = [...new Uint8Array(digest)].map(byte => byte.toString(16).padStart(2, '0')).join('');
    }
    value = await createBuildConversation({ clientKey: key, history: turns, planId });
  }
  if (token !== generation) throw new DOMException('本体或身份已切换', 'AbortError');
  const unsent = prompt.value;
  acceptConversation(value);
  prompt.value = unsent;
  persist();
}
async function restorePlan(force = false) {
  if (busy.value || !force && (conversation.value || plan.value)) return;
  const token = ++generation;
  busy.value = true;
  error.value = '';
  try {
    if (restoredConversationId.value) {
      const value = await getBuildConversation(restoredConversationId.value);
      if (token === generation) acceptConversation(value, true);
    } else if (history.value.length && !readonly.value) await ensureConversation(token);
    else if (restoredPlanId.value) {
      const value = await getBuildPlan(restoredPlanId.value);
      if (token === generation) accept(value);
    } else if (!freshConversation.value && !prompt.value) {
      const recent = await listBuildConversations();
      if (token !== generation) return;
      conversations.value = recent.items;
      const id = recent.recentId ?? recent.items[0]?.id;
      if (id) {
        const value = await getBuildConversation(id);
        if (token === generation) acceptConversation(value);
      }
    }
  } catch (cause) {
    if (token === generation && (cause as Error).name !== 'AbortError') error.value = (cause as Error).message || '无法读取原构建，请从历史中重新打开。';
  } finally { if (token === generation) busy.value = false; }
}
function legacyReply(turn: BuildConversationTurn) {
  if (turn.role === 'user') return turn.content;
  try { const value = JSON.parse(turn.content); return typeof value.message === 'string' ? value.message : turn.content; }
  catch { return turn.content; }
}
function readLegacyConversations() {
  legacyConversations.value = [];
  if (!auth.user?.code) return;
  const identities = [auth.user.code, ...(auth.user.account === 'admin' ? ['admin'] : [])];
  const prefixes = identities.map(identity => `ontology:assistant:v1:${encodeURIComponent(identity)}:${encodeURIComponent(app.ontologyId)}:`);
  try {
    for (const key of Object.keys(sessionStorage)) {
      if (!prefixes.some(prefix => key.startsWith(prefix))) continue;
      const raw = sessionStorage.getItem(key);
      if (!raw || raw.length > 120000) continue;
      try {
        const value = JSON.parse(raw);
        if (![1, 2].includes(value.v) || !Array.isArray(value.history) || !value.history.every((turn: BuildConversationTurn) => turn && ['user', 'assistant'].includes(turn.role) && typeof turn.content === 'string' && turn.content.length <= 24000)) continue;
        if (!value.history.length && !value.result && !value.prompt) continue;
        const question = value.history.find((turn: BuildConversationTurn) => turn.role === 'user')?.content || value.prompt || '未保存的定义草稿';
        legacyConversations.value.push({ key, title: question, history: value.history, prompt: typeof value.prompt === 'string' ? value.prompt : '', ...(value.result && typeof value.result === 'object' ? { draft: value.result } : {}) });
      } catch { /* Corrupt legacy entries remain untouched. */ }
    }
  } catch { notice.value = '浏览器暂时无法读取旧版对话。'; }
}
async function continueLegacy() {
  const value = legacyPreview.value;
  if (!value || busy.value) return;
  const content = JSON.stringify({ instruction: '以下是旧版构建要求及未保存草稿。先搜索并读取当前真实定义，再核对需保留的修改，生成本轮构建内容。旧草稿中的编号和版本须重新核对。', requests: value.history.filter(turn => turn.role === 'user').map(turn => turn.content), unsent: value.prompt, draft: value.draft });
  if (content.length > 49000) { notice.value = '旧版内容较长，完整记录保留在这里。请将本轮需要延续的修改要求写入新对话。'; return; }
  newConversation();
  for (let offset = 0; offset < content.length; offset += 7000) legacyContext.value.push({ role: 'user', content: `旧版构建资料第${Math.floor(offset / 7000) + 1}段，共${Math.ceil(content.length / 7000)}段，请合并理解。\n${content.slice(offset, offset + 7000)}` });
  history.value = value.history.flatMap(turn => {
    const characters = [...turn.content];
    const entries: ConversationEntry[] = [];
    for (let offset = 0; offset < characters.length; offset += 7000) entries.push({ role: turn.role, content: characters.slice(offset, offset + 7000).join('') });
    return entries;
  });
  prompt.value = '沿用旧版对话的要求和未保存草稿，核对当前定义并继续完善。';
  historyOpen.value = false;
  legacyPreview.value = undefined;
  persist();
  const token = ++generation;
  busy.value = true;
  try { await ensureConversation(token); }
  catch (cause) { if (token === generation && (cause as Error).name !== 'AbortError') error.value = (cause as Error).message || '旧版对话尚未上传，原缓存已保留'; }
  finally { if (token === generation) busy.value = false; }
  void focusInput();
}
async function showHistory(after = 0) {
  historyOpen.value = true;
  legacyPreview.value = undefined;
  readLegacyConversations();
  historyError.value = '';
  const token = generation;
  try {
    const [value, previous] = await Promise.allSettled([listBuildConversations(after), listBuildPlans()]);
    if (token !== generation) return;
    if (value.status === 'fulfilled') {
      conversations.value = after ? [...conversations.value, ...value.value.items] : value.value.items;
      nextConversation.value = value.value.nextAfter;
    } else historyError.value = (value.reason as Error).message || '无法读取对话历史';
    if (previous.status === 'fulfilled') plans.value = previous.value.items;
  } catch (cause) { if (token === generation && (cause as Error).name !== 'AbortError') historyError.value = (cause as Error).message || '无法读取构建历史'; }
}
async function chooseConversation(id: string) {
  if (busy.value || jobBusy.value) return;
  const token = ++generation;
  busy.value = true;
  error.value = '';
  try {
    const value = await getBuildConversation(id);
    if (token !== generation) return;
    pendingMessage.value = undefined;
    selectedDefinition.value = undefined;
    acceptConversation(value);
    historyOpen.value = false;
  } catch (cause) { if (token === generation && (cause as Error).name !== 'AbortError') historyError.value = (cause as Error).message || '无法读取原对话'; }
  finally { if (token === generation) busy.value = false; }
}

async function receiveConversation() {
  const requested = app.assistantConversationRequest;
  if (!requested || !open.value || busy.value || jobBusy.value || receiving.value || requested.ontologyId !== app.ontologyId) return;
  receiving.value = true;
  const token = ++generation;
  busy.value = true;
  let pendingTurn: ConversationEntry | undefined;
  try {
    if (!conversation.value && (prompt.value || history.value.length)) await ensureConversation(token);
    persist();
    const value = await getBuildConversation(requested.id);
    if (token !== generation || app.assistantConversationRequest !== requested) return;
    acceptConversation(value);
    selectedDefinition.value = undefined;
    pendingTurn = history.value.find(turn => turn.role === 'user' && turn.pending && turn.requestId);
    if (pendingTurn?.requestId) {
      prompt.value = pendingTurn.content;
      pendingMessage.value = { signature: JSON.stringify({ question: pendingTurn.content }), body: {
        prompt: pendingTurn.content, requestId: pendingTurn.requestId, version: value.version,
      } };
    }
    app.assistantConversationRequest = null;
    persist();
  } catch (cause) {
    if (token === generation) {
      error.value = cause instanceof Error ? cause.message : '无法打开交接的构建对话，请重试';
      app.assistantConversationRequest = null;
    }
  } finally {
    receiving.value = false;
    if (token === generation) busy.value = false;
  }
  if (token === generation && pendingTurn) await send();
}

async function returnToQuestion() {
  if ((!origin.value.sessionId && !origin.value.taskId) || busy.value || jobBusy.value) return;
  persist();
  await router.push({ name: 'qa-workbench', query: { ontology: app.ontologyId,
    ...(origin.value.sessionId ? { session: origin.value.sessionId } : { task: origin.value.taskId }) } });
  open.value = false;
}

async function checkConstruction(readData = false) {
  if (!plan.value || busy.value || jobBusy.value || backgroundActive.value || readonly.value) return;
  const token = ++generation;
  const current = plan.value;
  busy.value = true;
  error.value = '';
  try {
    const value = await verifyBuildPlan(current.id, current.lockVersion, readData);
    if (token === generation) accept(value);
  } catch (cause) {
    if (token === generation) error.value = cause instanceof Error ? cause.message : '暂时无法核对原构建';
  } finally { if (token === generation) busy.value = false; }
}

async function continueConstruction() {
  if (busy.value || jobBusy.value || backgroundActive.value || readonly.value || prompt.value.trim()) return;
  prompt.value = '请继续补齐当前构建记录中的未覆盖需求和工程配置缺口。先重新核对当前定义，沿已保存的对象和能力继续，保留原问题的业务范围。';
  await submitMessage();
}
async function loadEarlier() {
  if (!conversation.value || nextBefore.value === null || busy.value) return;
  const token = generation;
  const element = messages.value;
  const previousHeight = element?.scrollHeight ?? 0;
  retainScroll = true;
  busy.value = true;
  try {
    const value = await getBuildConversation(conversation.value.id, nextBefore.value);
    if (token !== generation) return;
    const existing = new Set(history.value.map(turn => turn.seq));
    history.value = [...value.messages.filter(turn => !existing.has(turn.seq)).map(storedTurn), ...history.value];
    nextBefore.value = value.nextBefore;
    await nextTick();
    if (element) element.scrollTop += element.scrollHeight - previousHeight;
  } catch (cause) { if (token === generation && (cause as Error).name !== 'AbortError') error.value = (cause as Error).message || '无法读取更早消息'; }
  finally { if (token === generation) busy.value = false; await nextTick(); retainScroll = false; }
}
async function renameConversation() {
  const target = renameTarget.value;
  if (!target || !renameTitle.value.trim() || busy.value) return;
  const token = generation;
  busy.value = true;
  try {
    const value = await renameBuildConversation(target.id, renameTitle.value.trim(), target.version);
    if (token !== generation) return;
    conversations.value = conversations.value.map(item => item.id === value.id ? value : item);
    if (conversation.value?.id === value.id) conversation.value = value;
    renameTarget.value = undefined;
    persist();
  } catch (cause) { if (token === generation && (cause as Error).name !== 'AbortError') historyError.value = (cause as Error).message || '重命名未完成，请刷新后重试'; }
  finally { if (token === generation) busy.value = false; }
}
async function removeConversation(id: string) {
  if (busy.value || jobBusy.value) return;
  const token = generation;
  busy.value = true;
  try {
    await deleteBuildConversation(id);
    if (token !== generation) return;
    conversations.value = conversations.value.filter(item => item.id !== id);
    try {
      for (const key of Object.keys(sessionStorage)) {
        if (key.startsWith(storageKey.value) && readSession(key)?.conversationId === id) sessionStorage.removeItem(key);
      }
    } catch { /* The server deletion remains authoritative. */ }
    busy.value = false;
    if (conversation.value?.id === id || restoredConversationId.value === id) newConversation();
  } catch (cause) { if (token === generation && (cause as Error).name !== 'AbortError') historyError.value = (cause as Error).message || '删除未完成，请刷新原记录'; }
  finally { if (token === generation) busy.value = false; }
}
async function choosePlan(id: string) {
  if (busy.value || jobBusy.value) return;
  const token = ++generation;
  busy.value = true;
  error.value = '';
  try {
    if (conversation.value && history.value.some(turn => turn.planId === id)) {
      const value = await getBuildPlan(id);
      if (token === generation) { pendingMessage.value = undefined; accept(value); historyOpen.value = false; }
      return;
    }
    const linked = await listBuildConversations(0, id).catch(cause => {
      if (isApiError(cause) && cause.code === 'BUILD_CONVERSATION_MIGRATION_REQUIRED') return { items: [] };
      throw cause;
    });
    if (token !== generation) return;
    if (linked.items[0]) {
      const [value, stage] = await Promise.all([getBuildConversation(linked.items[0].id), getBuildPlan(id)]);
      if (token === generation) { prompt.value = ''; pendingMessage.value = undefined; acceptConversation(value); accept(stage); historyOpen.value = false; }
      return;
    }
    const value = await getBuildPlan(id);
    if (token !== generation) return;
    restoring = true;
    const saved = readSession(`${storageKey.value}:plan:${id}`);
    history.value = saved?.history ?? [{ role: 'assistant', content: `已打开“${value.title}”，可以继续补充或修改。` }];
    prompt.value = saved?.prompt ?? '';
    restoring = false;
    selectedDefinition.value = undefined;
    legacyContext.value = saved?.legacyContext ?? [];
    conversation.value = null;
    restoredConversationId.value = saved?.conversationId ?? '';
    accept(value);
    historyOpen.value = false;
    if (!readonly.value) await ensureConversation(token);
  } catch (cause) { if (token === generation && (cause as Error).name !== 'AbortError') error.value = (cause as Error).message || '无法打开原构建'; }
  finally { if (token === generation) busy.value = false; }
}
async function send() {
  if (!prompt.value.trim() || busy.value || jobBusy.value || readonly.value) return;
  if (!assistantVersionReady()) { error.value = '当前本体版本尚未加载完成，请稍后重试。'; return; }
  const question = prompt.value.trim();
  const selected = selectedDefinition.value ?? assistantCurrentDefinition();
  const token = ++generation;
  busy.value = true;
  error.value = '';
  try {
    await ensureConversation(token);
    if (token !== generation || !conversation.value) return;
    const selection = selected?.targetId && !selected.blocked ? { target: selected.target, targetId: selected.targetId } : undefined;
    const signature = JSON.stringify({ question });
    const pendingTurn = history.value.find(turn => turn.pending && turn.role === 'user' && turn.content === question && turn.requestId);
    if (pendingMessage.value?.signature !== signature) pendingMessage.value = { signature, body: {
      prompt: question, requestId: pendingTurn?.requestId ?? crypto.randomUUID(), version: conversation.value.version,
      ...(selection ? { selected: selection } : {}),
      ...(plan.value ? { planId: plan.value.id, lockVersion: plan.value.lockVersion } : {}),
    } };
    pendingMessage.value.body.version = conversation.value.version;
    if (pendingMessage.value.body.planId === plan.value?.id) pendingMessage.value.body.lockVersion = plan.value?.lockVersion;
    persist();
    const response = await sendBuildMessage(conversation.value.id, pendingMessage.value.body);
    if (token !== generation) return;
    acceptConversation(response, true);
    pendingMessage.value = undefined;
    if (prompt.value.trim() === question) prompt.value = response.replyError ? question : '';
    selectedDefinition.value = undefined;
    if (response.replyError) error.value = response.replyError.message;
    persist();
  } catch (cause) {
    if (token !== generation || (cause as Error).name === 'AbortError') return;
    error.value = (cause as Error).message || '构建未完成，请继续当前对话重试。';
    if (isApiError(cause) && cause.code === 'VERSION_CONFLICT' && conversation.value) {
      try {
        const value = await getBuildConversation(conversation.value.id);
        if (token === generation) { acceptConversation(value, true); error.value = '对话已更新，已重新读取原记录，请核对后再次发送。'; }
      } catch { /* Keep the pending request and original error for a later retry. */ }
    }
  }
  finally { if (token === generation) { busy.value = false; void focusInput(); } }
}
async function save() {
  if (!plan.value || !pendingSteps.value.length || busy.value || jobBusy.value || backgroundActive.value || readonly.value) return;
  const id = plan.value.id;
  const token = ++generation;
  busy.value = true;
  saving.value = true;
  error.value = '';
  try {
    const value = await applyWholeBuildPlan(id, plan.value.lockVersion);
    if (token !== generation) return;
    accept(value);
    progressError.value = '';
    persist();
  } catch (cause) {
    if (token !== generation || (cause as Error).name === 'AbortError') return;
    error.value = (cause as Error).message || '保存未完成，请核对原构建记录后继续。';
    try {
      const value = await getBuildPlan(id);
      if (token === generation) {
        accept(value);
      }
    } catch { if (token === generation) notice.value = '原构建记录暂时无法读取，请稍后从历史中核对保存结果。'; }
  } finally { if (token === generation) { busy.value = false; saving.value = false; } }
}
async function checkProgress(manual = false) {
  if (!plan.value || busy.value || jobBusy.value || polling) return;
  const id = plan.value.id;
  const token = generation;
  polling = true;
  try {
    const value = await getBuildPlan(id);
    if (token === generation && plan.value?.id === id) { accept(value); progressError.value = ''; }
  } catch (cause) {
    if (token === generation && (cause as Error).name !== 'AbortError') progressError.value = (cause as Error).message
      || (manual ? '暂时无法读取后台进度。' : '暂时无法读取进度，稍后会重新查询原作业。');
  } finally { polling = false; }
}
async function controlJob(operation: 'cancel' | 'resume') {
  const current = plan.value;
  const job = current?.job;
  if (!current || !job || busy.value || jobBusy.value || readonly.value) return;
  const token = ++generation;
  jobBusy.value = true;
  error.value = '';
  try {
    const value = operation === 'cancel' ? await cancelBuildJob(job.id, job.epoch) : await resumeBuildJob(job.id, job.version);
    if (token !== generation || plan.value?.id !== current.id) return;
    plan.value = { ...plan.value, job: value };
    progressError.value = '';
  } catch (cause) {
    if (token === generation && (cause as Error).name !== 'AbortError') error.value = (cause as Error).message || '请求结果待核对，请刷新原作业。';
  } finally {
    if (token === generation) jobBusy.value = false;
  }
  if (token === generation) await restorePlan(true);
}
function stopPolling() {
  if (pollTimer !== undefined) clearTimeout(pollTimer);
  pollTimer = undefined;
}
function schedulePoll() {
  stopPolling();
  if (disposed || !open.value || !backgroundActive.value) return;
  pollTimer = setTimeout(async () => { await checkProgress(); schedulePoll(); }, 3000);
}
async function refreshDefinitions(value: BuildPlan, token: number) {
  const version = [...value.steps].reverse().find(step => step.receipt?.ver)?.receipt?.ver;
  invalidateStaticAfterWrite(version ?? app.ontologyVersion);
  invalidateActionSnapshot();
  window.dispatchEvent(new CustomEvent('assistant-definition-saved', { detail: { ontologyId: app.ontologyId, all: true } }));
  try {
    const [, releases] = await Promise.all([apiClient('static').get('/meta/capabilities'), loadReleases()]);
    if (token !== generation) return;
    if (releases.kind === 'ok') { app.ontologyVersion = releases.current; app.ontologyPublishedAt = releases.publishedAt; app.ontologyNextVersion = releases.next; }
    if (releases.kind === 'empty') { app.ontologyVersion = '—'; app.ontologyNextVersion = releases.next ?? ''; }
  } catch { if (token === generation) notice.value = '定义保存结果已保留，当前能力信息暂未刷新，继续构建前请重新打开助手。'; }
}
function editCurrent(event: Event) {
  const selected = assistantCurrentDefinition();
  const targetId = (event as CustomEvent).detail?.targetId;
  if (!selected?.targetId || selected.targetId !== targetId) return;
  open.value = true;
  if (selected.blocked) { error.value = '请先保存或关闭当前页面尚未完成的编辑。'; return; }
  selectedDefinition.value = selected;
  pendingMessage.value = undefined;
  if (!prompt.value) prompt.value = `修改当前${targetNames[selected.target] || '定义'}“${targetId}”，`;
  void focusInput();
}
function onPromptKeydown(event: KeyboardEvent) {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return;
  event.preventDefault();
  void submitMessage();
}
function onGlobalKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape' || !open.value || busy.value || historyOpen.value || detailOpen.value) return;
  if (document.querySelector('.ant-popover:not(.ant-popover-hidden), .ant-select-dropdown:not(.ant-select-dropdown-hidden), .ant-modal-wrap')) return;
  open.value = false;
}
watch(scope, () => {
  generation++;
  busy.value = false;
  saving.value = false;
  jobBusy.value = false;
  progressError.value = '';
  refreshedJobs.clear();
  plan.value = null;
  conversation.value = null;
  origin.value = {};
  conversations.value = [];
  nextConversation.value = null;
  nextBefore.value = null;
  restoredConversationId.value = '';
  renameTarget.value = undefined;
  historyError.value = '';
  plans.value = [];
  historyOpen.value = false;
  detailOpen.value = false;
  selectedDefinition.value = undefined;
  legacyPreview.value = undefined;
  legacyConversations.value = [];
  error.value = '';
  notice.value = '';
  restore();
  if (open.value) void restorePlan();
}, { immediate: true, flush: 'sync' });
watch([prompt, history], persist, { deep: true });
watch(open, async value => {
  if (!value) return;
  if (app.assistantConversationRequest) { await receiveConversation(); return; }
  await restorePlan(true);
  void focusInput();
});
watch([() => app.assistantConversationRequest, busy, jobBusy, receiving], () => { void receiveConversation(); });
watch([open, backgroundActive, () => plan.value?.id], schedulePoll);
watch([() => plan.value?.job?.id, () => plan.value?.job?.epoch, () => plan.value?.job?.state], () => {
  const value = plan.value;
  const job = value?.job;
  if (!value || !job || backgroundActive.value || job.completedSteps === 0) return;
  const key = `${job.id}-${job.epoch}-${job.state}-${job.completedSteps}`;
  if (refreshedJobs.has(key)) return;
  refreshedJobs.add(key);
  void refreshDefinitions(value, generation);
});
watch([() => history.value.length, busy, error], async () => {
  if (retainScroll) return;
  await nextTick();
  if (messages.value) messages.value.scrollTop = messages.value.scrollHeight;
}, { deep: true });
onMounted(() => { window.addEventListener('assistant-edit-function', editCurrent); window.addEventListener('keydown', onGlobalKeydown); });
onBeforeUnmount(() => { disposed = true; generation++; stopPolling(); window.removeEventListener('assistant-edit-function', editCurrent); window.removeEventListener('keydown', onGlobalKeydown); });
</script>

<template>
  <div v-if="open" class="assistant" :class="{ maximized }">
    <section class="assistant-panel" :class="{ maximized }" role="dialog" aria-modal="false" aria-label="构建助手">
      <header class="assistant-header">
        <div class="assistant-title-tabs">
          <strong>构建助手</strong>
          <nav class="assistant-tabs" aria-label="构建助手视图">
            <button type="button" class="assistant-tab" :class="{ active: activePane === 'chat' }" @click="switchPane('chat')">对话</button>
            <button type="button" class="assistant-tab" :class="{ active: activePane === 'detail' }" :disabled="!plan" @click="switchPane('detail')">生成项</button>
            <button type="button" class="assistant-tab" :class="{ active: activePane === 'history' }" :disabled="busy || jobBusy" @click="switchPane('history')">历史</button>
          </nav>
        </div>
        <div class="assistant-header-actions">
          <a-tooltip title="新建对话"><button type="button" class="icon-button" aria-label="新建对话" :disabled="busy || jobBusy" @click="newConversation(); switchPane('chat')"><PlusOutlined /></button></a-tooltip>
          <button type="button" class="icon-button" :aria-label="maximized ? '恢复窗口' : '放大窗口'" @click="maximized = !maximized"><FullscreenExitOutlined v-if="maximized" /><FullscreenOutlined v-else /></button>
          <button type="button" class="icon-button" aria-label="关闭构建助手" @click="open = false"><CloseOutlined /></button>
        </div>
      </header>
      <template v-if="activePane === 'chat'">
      <div ref="messages" class="assistant-body" aria-live="polite" aria-relevant="additions">
        <button v-if="nextBefore !== null" type="button" class="text-button" :disabled="busy" @click="loadEarlier">读取更早消息</button>
        <div class="conversation">
          <article v-for="(turn, index) in history" :key="turn.seq ?? index" class="conversation-turn" :class="turn.role">
            <span class="sr-only">{{ turn.role === 'user' ? '你' : '构建助手' }}</span>
            <QaReplyText v-if="turn.role === 'assistant'" :text="turn.content" />
            <p v-else>{{ turn.content }}</p>
            <p v-if="turn.pending" class="assistant-note" role="status">这轮回答尚未保存，再次发送原问题会继续生成。</p>
            <button v-if="turn.planId && turn.planId !== plan?.id" type="button" class="text-button" :disabled="busy" @click="choosePlan(turn.planId)">打开这阶段构建</button>
          </article>
        </div>
        <p v-if="busy" class="assistant-pending" role="status">{{ saving ? '正在提交后台…' : '正在处理…' }}</p>
        <div v-if="plan" class="build-summary">
          <div class="summary-heading"><strong>{{ plan.title }}</strong><span v-if="!pendingSteps.length" class="saved-state"><CheckOutlined /> 已保存</span><span v-else>{{ savedCount ? `已保存 ${savedCount}/${plan.steps.length} 项` : `${plan.steps.length} 项待保存` }}</span></div>
          <p>{{ planSummary }}</p>
          <p v-if="engineeringGaps.length">{{ engineeringGaps.length }} 个对象还有工程配置待补齐，详见构建内容。</p>
          <p v-if="plan.job && plan.job.state !== 'completed'" role="status">{{ jobNames[plan.job.state] }} · {{ plan.job.completedSteps }}/{{ plan.job.totalSteps }}</p>
          <p v-if="plan.job?.error" class="assistant-error">{{ plan.job.error.message }}</p>
          <p v-if="progressError" class="assistant-note" role="status">{{ progressError }}</p>
          <div class="summary-actions">
            <button type="button" class="text-button" @click="detailOpen = true">查看构建内容</button>
            <button v-if="plan.job" type="button" class="text-button" :disabled="busy || jobBusy" @click="checkProgress(true)">刷新进度</button>
            <button v-if="backgroundActive && plan.job?.state !== 'cancel_requested' && !readonly" type="button" class="text-button" :disabled="busy || jobBusy" @click="controlJob('cancel')">取消保存</button>
            <a-button v-if="canResume && !readonly" type="primary" size="small" :loading="jobBusy" :disabled="busy" @click="controlJob('resume')">恢复原作业</a-button>
            <a-button v-else-if="pendingSteps.length && !readonly && !backgroundActive" type="primary" size="small" :loading="saving" :disabled="busy || jobBusy" @click="save">{{ savedCount ? '保存剩余构建' : '保存本次构建' }}</a-button>
            <a-button v-else-if="hasRemainingWork && !readonly && !backgroundActive" type="primary" size="small" :disabled="busy || jobBusy || !!prompt.trim()" :title="prompt.trim() ? '输入框中有未发送内容，请先处理当前草稿' : undefined" @click="continueConstruction">继续补齐</a-button>
          </div>
        </div>
        <a-button v-if="origin.sessionId || origin.taskId" type="link" size="small" :disabled="busy || jobBusy" @click="returnToQuestion">返回原问题</a-button>
        <p v-if="error" class="assistant-error" role="alert">{{ error }}</p>
        <button v-if="error && restoredPlanId && !plan" type="button" class="text-button" :disabled="busy" @click="restorePlan()">重新读取原构建</button>
        <p v-if="notice" class="assistant-note" role="status">{{ notice }}</p>
      </div>
      <div class="assistant-composer">
        <AssistantQueue :items="queued.items.value" :error="queued.error.value" :uncertain="!!queued.uncertain.value" :disabled="readonly" :more="!!queued.nextBefore.value" @change="queued.change" @updated="queued.refresh()" @recover="queued.recover" @retry="queued.retry(prompt)" @more="queued.refresh(true)" />
        <p v-if="readonly" class="assistant-note">当前为历史版本或身份预览，可查看构建记录。</p>
        <div class="assistant-input-box">
          <a-textarea id="assistant-prompt" v-model:value="prompt" :auto-size="{ minRows: 2, maxRows: 6 }" :maxlength="4000" :disabled="readonly" aria-label="输入本体构建需求" placeholder="描述业务、补充要求，或继续修改…" @keydown="onPromptKeydown" />
          <div class="composer-actions"><span>Enter 发送 · Shift + Enter 换行</span><a-button type="primary" :disabled="!prompt.trim() || queued.submitting.value || !!queued.uncertain.value || readonly" :loading="queued.submitting.value" aria-label="发送构建需求" @click="submitMessage"><template #icon><SendOutlined /></template></a-button></div>
        </div>
      </div>
      </template>

      <div v-else-if="activePane === 'detail'" class="assistant-body">
        <div v-if="plan" class="build-definition-list">
          <a-space v-if="!readonly">
            <a-button size="small" :disabled="busy || jobBusy || backgroundActive" @click="checkConstruction()">重新核对</a-button>
            <a-button size="small" :disabled="busy || jobBusy || backgroundActive || !!pendingSteps.length" @click="checkConstruction(true)">检查实际读取</a-button>
          </a-space>
          <p v-if="busy" role="status">正在处理，请稍候。</p>
          <p v-if="error" class="assistant-error" role="alert">{{ error }}</p>
          <Disclosure v-if="plan.coverage?.questions.length" title="需求覆盖">
            <p v-for="item in plan.coverage.questions" :key="item.id">{{ item.question }} · {{ item.state === 'saved' ? '定义已保存' : item.state === 'planned' ? '已纳入本次构建' : '待补齐' }}<template v-if="item.deferred"> · {{ item.deferred }}</template></p>
          </Disclosure>
          <p v-if="plan.specification?.verification && !plan.specification.verification.available" class="assistant-error">部分已保存定义尚未完成读回核对。</p>
          <Disclosure v-if="engineeringGaps.length" title="待补工程配置">
            <div v-for="item in engineeringGaps" :key="item.objectType"><strong>{{ item.name || item.objectType }}</strong>
              <p v-for="gap in item.gaps" :key="gap.code">{{ gap.message }}<template v-if="gap.fields?.length">（{{ gap.fields.join('、') }}）</template></p>
            </div>
          </Disclosure>
          <Disclosure v-if="plan.specification?.verification?.capabilities?.length" title="能力核对">
            <div v-for="item in plan.specification.verification.capabilities" :key="item.kind + item.id">
              <strong>{{ item.name || item.id }}</strong> · {{ capabilityStateNames[item.state] || item.state }}
              <p v-for="(issue, index) in item.issues" :key="index">{{ issue.message || issue.code }}</p>
            </div>
          </Disclosure>
          <Disclosure v-if="plan.specification?.verification?.dataReads?.length" default-open title="实际读取结果">
            <p v-for="item in plan.specification.verification.dataReads" :key="item.objectType">{{ item.objectType }} · {{ dataReadStateNames[item.state] || item.state }}<template v-if="item.reason"> · {{ item.reason }}</template><template v-if="item.dataRead && item.sourceComplete === false"> · 来源尚不完整</template></p>
          </Disclosure>
          <Disclosure v-if="plan.job" title="后台作业记录"><BuildJobHistory v-if="activePane === 'detail'" :key="plan.id" :plan-id="plan.id" /></Disclosure>
          <p class="assistant-note">{{ planSummary }}，保存时按依赖顺序处理。</p>
          <article v-for="step in plan.steps" :key="step.key" class="definition-step">
            <div class="definition-heading"><strong>{{ stepName(step) }}</strong><span :class="{ 'saved-state': step.state === 'applied' }">{{ stateNames[step.state] || step.state }}</span></div>
            <p class="assistant-note">{{ targetNames[step.target] }} · {{ step.targetId ? '修改' : '新建' }}<template v-if="step.dependsOn.length"> · 依赖 {{ dependencyNames(step) }}</template></p>
            <p v-if="step.error" class="assistant-error" role="alert">{{ step.error.message }}</p>
            <ul v-if="step.error?.issues?.length" class="definition-issues"><li v-for="(issue, index) in step.error.issues" :key="index">{{ issue.field }} {{ issue.message }}</li></ul>
            <Disclosure title="定义详情"><dl><template v-for="(value, key) in step.patch" :key="key"><dt>{{ assistantFieldLabels[String(key)] || key }}</dt><dd><pre>{{ display(value) }}</pre></dd></template></dl></Disclosure>
            <p v-if="step.receipt" class="assistant-note">保存编号 {{ step.receipt.targetId }}</p>
          </article>
        </div>
        <a-empty v-else description="当前会话暂无构建方案" />
      </div>

      <div v-else class="assistant-body">
        <div v-if="legacyPreview" class="legacy-preview">
          <button type="button" class="text-button" @click="legacyPreview = undefined">返回构建历史</button>
          <p class="assistant-note">旧版对话和草稿可在这里核对，继续构建会重新读取当前定义。</p>
          <article v-for="(turn, index) in legacyPreview.history" :key="index" class="legacy-turn"><strong>{{ turn.role === 'user' ? '你' : '构建助手' }}</strong><QaReplyText :text="legacyReply(turn)" /></article>
          <Disclosure v-if="legacyPreview.draft" title="原始草稿"><pre>{{ display(legacyPreview.draft) }}</pre></Disclosure>
          <p v-if="legacyPreview.prompt" class="assistant-note">未发送内容 {{ legacyPreview.prompt }}</p>
          <a-button type="primary" :disabled="busy || readonly" @click="continueLegacy(); switchPane('chat')">在新对话继续构建</a-button>
        </div>
        <div v-else class="build-history-list">
          <p v-if="historyError && !renameTarget" class="assistant-error" role="alert">{{ historyError }}</p>
          <div v-for="item in conversations" :key="item.id" class="history-row">
            <button type="button" class="history-item" :title="item.title" :class="{ active: conversation?.id === item.id }" :disabled="busy" @click="chooseConversation(item.id)"><strong>{{ item.title }}</strong></button>
            <a-tooltip v-if="!readonly" title="重命名"><button type="button" class="icon-button" :disabled="busy" aria-label="重命名对话" @click="renameTarget = item; renameTitle = item.title; historyError = ''"><EditOutlined /></button></a-tooltip>
            <a-popconfirm v-if="!readonly" title="删除这段对话？" ok-text="删除" cancel-text="取消" @confirm="removeConversation(item.id)"><button type="button" class="icon-button" :disabled="busy" aria-label="删除对话"><DeleteOutlined /></button></a-popconfirm>
          </div>
          <button v-if="nextConversation !== null" type="button" class="text-button" :disabled="busy" @click="showHistory(nextConversation ?? 0)">继续读取对话</button>
          <Disclosure v-if="plans.length" class="legacy-history" title="构建计划"><button v-for="item in plans" :key="item.id" type="button" class="history-item" :title="item.title" :disabled="busy" @click="choosePlan(item.id)"><strong>{{ item.title }}</strong></button></Disclosure>
          <Disclosure v-if="legacyConversations.length" class="legacy-history" title="旧版对话与草稿"><button v-for="item in legacyConversations" :key="item.key" type="button" class="history-item" :title="item.title" :disabled="busy" @click="legacyPreview = item"><strong>{{ item.title }}</strong></button></Disclosure>
          <a-empty v-if="!conversations.length && !plans.length && !legacyConversations.length && !historyError" description="暂无构建记录" />
        </div>
      </div>
    </section>
    <a-modal :open="!!renameTarget" title="重命名对话" :confirm-loading="busy" :ok-button-props="{ disabled: !renameTitle.trim() || busy }" @cancel="renameTarget = undefined" @ok="renameConversation">
      <a-input v-model:value="renameTitle" :maxlength="120" aria-label="对话名称" @press-enter="renameConversation" />
      <p v-if="historyError" class="assistant-error" role="alert">{{ historyError }}</p>
    </a-modal>
  </div>
</template>

<style scoped>
.assistant { position: fixed; top: calc(var(--topbar-h) + 8px); right: 16px; z-index: 1010; }
.assistant-panel { width: min(680px, calc(100vw - 32px)); height: min(780px, calc(100dvh - var(--topbar-h) - 24px)); display: flex; flex-direction: column; background: var(--g1); border: var(--border); border-radius: 12px; box-shadow: 0 16px 48px #172a4d2b; overflow: hidden; font-size: 13px; }
.assistant-panel.maximized { position: fixed; inset: 16px; width: auto; height: auto; z-index: 1020; }
.assistant-header { flex-shrink: 0; display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 10px 14px; border-bottom: var(--border); }
.assistant-title-tabs { display: flex; align-items: center; gap: 10px; min-width: 0; }
.assistant-title-tabs > strong { color: var(--g10); font-size: 14px; font-weight: var(--fw-strong); white-space: nowrap; }
.assistant-tabs { display: inline-flex; align-items: center; gap: 2px; padding: 2px; border-radius: 7px; background: var(--surface-subtle, var(--g2)); }
.assistant-tab { height: 24px; padding: 0 9px; border: 0; border-radius: 5px; background: transparent; color: var(--text-3); font: inherit; font-size: 12px; cursor: pointer; white-space: nowrap; }
.assistant-tab:hover:not(:disabled) { color: var(--text-1); }
.assistant-tab.active { background: var(--surface-panel, var(--g1)); color: var(--brand-chip-text, var(--brand)); font-weight: 600; box-shadow: 0 1px 2px rgb(0 0 0 / 8%); }
.assistant-header-actions { display: flex; align-items: center; gap: 2px; flex: none; }
.icon-button { display: inline-flex; align-items: center; justify-content: center; width: 28px; height: 28px; border: 0; border-radius: 5px; background: transparent; color: var(--g8); cursor: pointer; }
.icon-button:hover:not(:disabled), .text-button:hover:not(:disabled) { color: var(--brand-chip-text, var(--brand)); background: var(--g2); }
button:disabled { cursor: default; opacity: .5; }
button:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
.assistant-body { flex: 1; min-height: 0; overflow: auto; overscroll-behavior: contain; padding: 18px; }
.assistant-panel.maximized .assistant-body, .assistant-panel.maximized .assistant-composer { width: min(100%, 880px); margin-inline: auto; }
.conversation { display: flex; flex-direction: column; gap: 18px; }
.conversation-turn { min-width: 0; max-width: 100%; font-size: 13px; line-height: 1.75; color: var(--g10); overflow-wrap: anywhere; }
.conversation-turn.user { align-self: flex-end; max-width: 88%; padding: 9px 13px; border-radius: 10px; background: var(--brand-bg); }
.conversation-turn.assistant { align-self: flex-start; width: 100%; }
.conversation-turn p { margin: 0; white-space: pre-wrap; }
.assistant-pending { color: var(--g8); margin: 16px 0 0; }
.build-summary { margin-top: 18px; padding: 12px 14px; border: var(--border); border-radius: 8px; }
.summary-heading, .summary-actions, .definition-heading { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.summary-actions { flex-wrap: wrap; }
.summary-heading strong { min-width: 0; font-size: 13px; color: var(--g10); font-weight: var(--fw-strong); overflow-wrap: anywhere; }
.summary-heading > span, .definition-heading > span { flex-shrink: 0; font-size: 12px; color: var(--g8); }
.build-summary > p { color: var(--g8); font-size: 12px; line-height: 1.7; margin: 6px 0 10px; }
.text-button { border: 0; background: transparent; padding: 4px 0; font-size: 12px; color: var(--brand-chip-text, var(--brand)); cursor: pointer; }
.saved-state { color: var(--success) !important; }
.assistant-composer { flex-shrink: 0; padding: 12px 16px 14px; width: 100%; }
.assistant-input-box { border: var(--border); border-radius: 10px; padding: 5px 7px 7px; }
.assistant-input-box:focus-within { border-color: var(--brand); box-shadow: 0 0 0 2px var(--brand-bg); }
.assistant-composer :deep(textarea) { resize: none; border: 0; box-shadow: none; background: transparent; font-size: 13px; color: var(--g10); }
.composer-actions { display: flex; justify-content: space-between; align-items: center; padding: 2px 4px 0; gap: 12px; color: var(--g8); font-size: 12px; }
.composer-actions :deep(.ant-btn) { width: 30px; height: 30px; min-width: 30px; padding: 0; }
.assistant-error { color: var(--error); font-size: 13px; line-height: 1.7; margin: 12px 0 0; overflow-wrap: anywhere; }
.assistant-note { color: var(--g8); font-size: 12px; line-height: 1.7; margin: 8px 0; overflow-wrap: anywhere; }
.build-history-list, .build-definition-list { display: flex; flex-direction: column; gap: 12px; font-size: 13px; }
.history-row { display: flex; align-items: center; gap: 4px; min-width: 0; }
.history-row .history-item { flex: 1; }
.history-row .icon-button { flex-shrink: 0; }
.history-item { display: block; width: 100%; min-width: 0; padding: 8px 12px; border: var(--border); border-radius: 7px; color: var(--g10); text-align: left; background: transparent; cursor: pointer; }
.history-item strong { display: block; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: var(--font-body); font-weight: 400; }
.history-item.active, .history-item:hover { border-color: var(--brand); background: var(--brand-bg); }
.definition-step { padding: 0 0 16px; border-bottom: var(--border); }
.definition-heading strong { color: var(--g10); font-size: 13px; overflow-wrap: anywhere; }
.definition-step :deep(.dc) { margin-top: 10px; }
.definition-step dl { margin: 8px 0 0; }
.definition-step dt { font-size: 12px; color: var(--g8); margin: 8px 0 4px; }
.definition-step dd { margin: 0; }
.definition-step pre { font-size: 12px; line-height: 1.7; padding: 8px 10px; margin: 0; background: var(--g2); border-radius: 5px; white-space: pre-wrap; overflow-wrap: anywhere; max-height: 320px; overflow: auto; }
.definition-issues { color: var(--error); padding-left: 18px; font-size: 12px; }
.legacy-history .history-item { width: 100%; margin-top: 8px; }
.legacy-preview { display: flex; flex-direction: column; align-items: stretch; gap: 14px; }
.legacy-preview > .text-button { align-self: flex-start; }
.legacy-turn > strong { display: block; margin-bottom: 6px; color: var(--g8); font-size: 12px; }
.legacy-preview pre { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 12px; max-height: 320px; overflow: auto; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0; }
@media (max-width: 640px) { .assistant { top: var(--topbar-h); right: 0; } .assistant-panel { width: 100vw; height: calc(100dvh - var(--topbar-h)); border-radius: 0; } .assistant-panel.maximized { inset: 0; } .assistant-body { padding: 16px; } .assistant-composer { padding: 12px; } .composer-actions > span { visibility: hidden; } .summary-heading { align-items: flex-start; } }
</style>
