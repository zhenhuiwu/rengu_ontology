<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import QaTaskList from './QaTaskList.vue';
import QaTaskAction from './QaTaskAction.vue';
import Disclosure from '@/components/Disclosure.vue';
import { currentApiContext, isApiError } from '@/api/http';
import { isStaticReal, loadStatic, staticContextKey } from '@/api/static';
import * as tasks from '@/api/qaTasks';
import { LINKS } from '@/mock/links';
import { useAppStore } from '@/stores/app';
import { useAuthStore } from '@/stores/auth';

const app = useAppStore(), auth = useAuthStore(), route = useRoute(), router = useRouter();
const rows = ref<tasks.ReadTask[]>([]), total = ref(0), page = ref(1), task = ref<tasks.ReadTask | null>(null);
const goal = ref(''), relation = ref<string>(), answerRelation = ref<string>();
const taskType = ref<tasks.QaTaskType>('goal-agent-v1'), allowActions = ref(false);
const messageDraft = ref(''), inputText = ref(''), revisedGoal = ref(''), revisionOpen = ref(false), revisionActions = ref(false);
const pendingText = ref<{ id: string; kind: 'followup' | 'input' | 'revise'; text?: string } | null>(null);
const loading = ref(false), listLoading = ref(false), busy = ref(false), error = ref(''), catalogError = ref('');
const serviceError = ref('');
const pendingKey = ref(''), recoveryMessage = ref(''), catalogReady = ref('');
const storageReady = ref(false), serviceReady = ref(false);
const compact = ref(false), listExpanded = ref(true);
const listTrigger = ref<{ focus: () => void }>();
let returnListFocus = false;
function closeTaskList() { if (compact.value && listExpanded.value) returnListFocus = true; listExpanded.value = false; }
function toggleTaskList() { if (listExpanded.value) closeTaskList(); else { returnListFocus = false; listExpanded.value = true; } }
function afterTaskListChange(open: boolean) {
  if (open || !returnListFocus) return;
  returnListFocus = false;
  if (!listExpanded.value && available.value) listTrigger.value?.focus();
}
function updateLayout() {
  const next = window.innerWidth < 1000;
  if (next && !compact.value) listExpanded.value = false;
  compact.value = next;
}
onMounted(() => { updateLayout(); window.addEventListener('resize', updateLayout); });
const selectedId = computed(() => typeof route.query.task === 'string' ? route.query.task : '');
const contextKey = () => JSON.stringify([currentApiContext(), auth.user?.code, app.workspaceEpoch,
  app.ontologyId, app.workspace?.id, app.workspace?.role, app.workspaceLoading, app.workspaceError, app.ontologyVersion]);
const storageKey = () => `rg.qa.readtask.pending.${auth.user?.code ?? ''}.${app.ontologyId}`;
const available = computed(() => tasks.readTasksReal() && !!auth.user && !app.workspaceLoading && !app.workspaceError
  && String(app.workspace?.id) === app.ontologyId && app.ontologyId === currentApiContext().ontologyId
  && ['owner', 'editor'].includes(app.workspace?.role ?? '')
  && !currentApiContext().ver && !currentApiContext().previewAs);
const paused = computed(() => app.workspace?.workersPaused === true);
const goalTask = computed(() => task.value?.taskType === 'goal-agent-v1');
const lastAssistant = computed(() => task.value?.messages?.filter(item => item.role === 'assistant'
  && item.goalRevision === task.value?.goalRevision).slice(-1)[0]);
const assistantText = computed(() => {
  if (task.value?.evidenceUnavailable) return '';
  const text = lastAssistant.value?.text ?? '';
  return task.value?.state === 'waiting_input' && text.trim() === task.value.question?.text.trim() ? '' : text;
});
const currentResults = computed(() => task.value?.steps.filter(step => step.state === 'completed'
  && (!goalTask.value || step.goalRevision === task.value?.goalRevision)).flatMap(step => step.result ? [step.result] : []) ?? []);
const actualFindings = computed(() => currentResults.value.flatMap(result => result.findings ?? []).filter(item => item.severity === 'error'));
const sourceWarnings = computed(() => [...new Map(currentResults.value.flatMap(result => result.warnings ?? [])
  .map(item => [`${item.code}:${item.message}`, item])).values()]);
const nextStep = computed(() => task.value?.steps.find(step => step.state === 'running' && (!goalTask.value || step.goalRevision === task.value?.goalRevision))
  || task.value?.steps.find(step => step.state === 'pending' && (!goalTask.value || step.goalRevision === task.value?.goalRevision)));
const canRevise = computed(() => goalTask.value && !!task.value
  && ['queued', 'running', 'waiting_input', 'waiting_confirmation', 'paused', 'blocked', 'failed', 'completed'].includes(task.value.state));
const relationOptions = computed(() => catalogReady.value === staticContextKey()
  ? LINKS.filter(item => item.status === '已发布').map(item => ({ value: item.id, label: `${item.name} · ${item.id}（${item.from} → ${item.to}）` })) : []);
const canStart = computed(() => available.value && serviceReady.value && storageReady.value && !paused.value && !busy.value && !pendingKey.value);
const labels: Record<string, string> = { queued: '等待推进', running: '正在处理', waiting_input: '等待补充', blocked: '受阻',
  budget_exhausted: '预算已停', completed: '已完成', failed: '处理失败', cancelled: '已取消', pending: '待处理',
  paused: '已暂停', waiting_confirmation: '等待确认', waiting_action: '等待原操作回执', unknown: '操作结果未知' };
const operationLabels: Record<string, string> = { search_resources: '查找相关能力', read_definition: '读取选中定义', quality_report: '核验目标并生成说明', plan: '核对目标并选择下一步', inspect_relation: '核查关系完整性',
  read_objects: '读取受控对象证据', propose_action: '准备待确认操作', execute_action: '提交已确认的原操作',
  query_action: '查询原运行回执', verify_goal: '独立核验目标效果' };
const stepName = (step: tasks.ReadTask['steps'][number]) => operationLabels[step.operation ?? ''] || step.name;
const counts: Record<string, string> = { checkedRows: '核查记录数', sourceRows: '源端记录数', targetRows: '目标端记录数',
  primaryKeyNulls: '主键缺失', primaryKeyDuplicateRows: '主键重复记录', foreignKeyNulls: '关联键缺失',
  targetKeyDuplicateRows: '目标键重复记录', orphans: '孤儿记录' };
const show = (value: unknown) => JSON.stringify(value, null, 2);
function toolEvidence(value: tasks.ReadTaskResult) {
  const fields = ['text', 'answer', 'summary', 'findings', 'warnings', 'sources', 'sourceRead', 'consistency',
    'items', 'rows', 'total', 'objectType', 'status', 'runId', 'receipt', 'outcome', 'typeVersion', 'actionSucceeded', 'goalVerified', 'conditions'];
  return Object.fromEntries(Object.entries(value).filter(([key]) => fields.includes(key)));
}
const resultLabel = (value: tasks.ReadTaskResult) => typeof value.summary === 'string' ? value.summary : value.summary?.status === 'passed'
  ? '本次读取范围内未发现错误级问题。' : value.summary?.status === 'findings' ? '发现需要核对的问题，详见下方实际记录。' : '请查看实际核查记录与来源证据。';
function summaryCount(value: tasks.ReadTaskResult, key: string) {
  const summary = value.summary;
  return typeof summary === 'object' && typeof summary?.[key] === 'number' ? summary[key] : undefined;
}
const conclusionLabels: Record<string, string> = { report_ready: '报告已交付', goal_verified: '目标效果已核验',
  not_met: '目标尚未达成', unverifiable: '目标无法核验' };
const conclusionLabel = computed(() => conclusionLabels[String(task.value?.conclusion?.outcome || task.value?.conclusion?.status)] || '任务结论');
const conclusionText = computed(() => {
  const value = task.value?.conclusion;
  if (!value) return '';
  return typeof value.aiExplanation === 'string' ? value.aiExplanation : typeof value.text === 'string' ? value.text : resultLabel(value);
});
const errorText = (value: unknown) => isApiError(value) ? value.message : value instanceof Error ? value.message : String(value);
const serviceUnavailable = '任务服务尚不可用，请在服务更新后重试。';
const isServiceIssue = (value: unknown) => isApiError(value) && (value.code === 'QA_TASK_SCHEMA_NOT_READY'
  || value.code === 'HTTP_404' || value.status === 404 && value.code === 'NOT_FOUND' && value.message === 'Not Found');
function serviceFailed(value: unknown) {
  serviceReady.value = false;
  serviceError.value = isApiError(value) && value.status === 404 ? serviceUnavailable : errorText(value);
}
let alive = true, epoch = 0, detailSeq = 0, listSeq = 0, timer: ReturnType<typeof setTimeout> | undefined;
function stopPoll() { if (timer) clearTimeout(timer); timer = undefined; }
function valid(current: number) { return alive && current === epoch && available.value; }
function setSelected(id = '') { return router.replace({ query: { ...route.query, task: id || undefined } }); }
function savePending(value: string) {
  if (value) sessionStorage.setItem(storageKey(), value); else sessionStorage.removeItem(storageKey());
  pendingKey.value = value;
}
const textStorageKey = () => `${storageKey()}.message.${selectedId.value}`;
function savePendingText(value: typeof pendingText.value) {
  if (value) sessionStorage.setItem(textStorageKey(), JSON.stringify({ id: value.id, kind: value.kind }));
  else sessionStorage.removeItem(textStorageKey());
  pendingText.value = value;
}
function restorePendingText() {
  pendingText.value = null;
  if (!selectedId.value) return;
  try {
    const stored = sessionStorage.getItem(textStorageKey());
    if (!stored) return;
    const value = JSON.parse(stored);
    if (typeof value.id === 'string' && ['followup', 'input', 'revise'].includes(value.kind)) pendingText.value = value;
    else error.value = '原消息恢复标识无法确认，请核对原任务。';
  } catch { error.value = '无法读取原消息恢复标识，请核对浏览器存储权限。'; }
}
function accept(value: tasks.ReadTask) {
  task.value = value; answerRelation.value = value.relationId ?? undefined;
  rows.value = rows.value.map(item => item.id === value.id ? value : item);
  stopPoll();
  if (pendingText.value && (value.acceptedMessageIds?.includes(pendingText.value.id)
    || value.messages?.some(item => item.id === pendingText.value?.id)
    || value.revisions?.some(item => item.id === pendingText.value?.id))) {
    const pending = pendingText.value;
    if (pending.kind === 'followup' && pending.text === messageDraft.value.trim()) messageDraft.value = '';
    if (pending.kind === 'input' && pending.text === inputText.value.trim()) inputText.value = '';
    if (pending.kind === 'revise') revisionOpen.value = false;
    try { savePendingText(null); } catch { error.value = '消息已保存，浏览器恢复标识尚未清理，请刷新原任务核对。'; }
  }
  if (['queued', 'running', 'waiting_action'].includes(value.state)) timer = setTimeout(() => { void loadDetail(); }, 2500);
}
async function loadList() {
  const current = epoch, sequence = ++listSeq;
  if (!available.value) return;
  listLoading.value = true;
  try {
    const result = await tasks.listReadTasks(page.value);
    if (valid(current) && sequence === listSeq) {
      serviceReady.value = true;
      serviceError.value = '';
      rows.value = result.items.map(item => task.value?.id === item.id && task.value.version > item.version ? task.value : item);
      total.value = result.total; page.value = result.page;
    }
  } catch (e) {
    if (valid(current) && sequence === listSeq) {
      serviceFailed(e);
    }
  }
  finally { if (valid(current) && sequence === listSeq) listLoading.value = false; }
}
async function loadDetail() {
  const current = epoch, id = selectedId.value, sequence = ++detailSeq;
  stopPoll();
  if (!available.value || !id || busy.value) return;
  loading.value = true;
  try {
    const result = await tasks.getReadTask(id);
    if (valid(current) && sequence === detailSeq && selectedId.value === id) { error.value = ''; accept(result); }
  } catch (e) {
    if (valid(current) && sequence === detailSeq && selectedId.value === id) {
      task.value = null;
      if (isServiceIssue(e)) serviceFailed(e);
      else error.value = errorText(e);
    }
  }
  finally { if (valid(current) && sequence === detailSeq) loading.value = false; }
}
async function loadRelations() {
  const current = epoch, key = staticContextKey();
  if (!available.value) return;
  if (!isStaticReal()) { catalogError.value = '当前未连接真实关系目录'; return; }
  catalogError.value = ''; catalogReady.value = '';
  try { await loadStatic(['links']); if (valid(current) && key === staticContextKey()) catalogReady.value = key; }
  catch (e) { if (valid(current)) catalogError.value = errorText(e); }
}
async function recover() {
  const current = epoch, key = pendingKey.value;
  if (!available.value || !key || busy.value) return;
  busy.value = true; recoveryMessage.value = ''; error.value = '';
  try {
    const result = await tasks.listReadTasks(1, key);
    if (!valid(current)) return;
    if (result.items.length === 1) {
      await setSelected(result.items[0].id);
      if (valid(current)) { accept(result.items[0]); savePending(''); void loadList(); }
    }
    else recoveryMessage.value = result.items.length ? '原请求对应多条记录，请人工核对。' : '尚未查到原任务，创建结果仍待确认。请稍后再查原请求。';
  } catch (e) { if (valid(current)) { if (isServiceIssue(e)) serviceFailed(e); else error.value = errorText(e); } }
  finally { if (valid(current)) busy.value = false; }
}
async function create() {
  if (!canStart.value || !goal.value.trim()) return;
  const current = epoch, key = crypto.randomUUID();
  error.value = ''; recoveryMessage.value = '';
  try { savePending(key); }
  catch { error.value = '浏览器无法保存恢复键，暂不能创建任务。请检查浏览器存储权限。'; return; }
  busy.value = true;
  try {
    const result = await tasks.createReadTask({ goal: goal.value.trim(), relationId: relation.value, readMode: 'current',
      taskType: taskType.value, ...(taskType.value === 'goal-agent-v1' ? { allowActions: allowActions.value } : {}) }, key);
    if (valid(current)) {
      await setSelected(result.id);
      if (valid(current)) { accept(result); savePending(''); void loadList(); }
    }
  } catch (e) {
    if (!valid(current)) return;
    if (isServiceIssue(e)) { serviceFailed(e); return; }
    const rejectedConflict = isApiError(e) && e.status === 409
      && (e.code.startsWith('QA_TASK_') || ['WORKSPACE_PAUSED', 'ONTOLOGY_SCOPE_CONFLICT'].includes(e.code));
    if (isApiError(e) && e.status >= 400 && e.status < 500 && (![408, 409, 429].includes(e.status) || rejectedConflict)) {
      savePending(''); error.value = e.code === 'HTTP_404' ? serviceUnavailable : errorText(e);
      if (e.code === 'HTTP_404') serviceReady.value = false;
    } else { error.value = '创建结果尚未确认，请查询原请求；不会自动新建任务。'; }
  } finally { if (valid(current)) busy.value = false; }
}
async function operate(kind: 'input' | 'resume' | 'cancel' | 'pause' | 'query') {
  if (kind === 'input' && goalTask.value) { await submitText('input'); return; }
  const current = epoch, original = task.value;
  if (!available.value || !serviceReady.value || !original || busy.value || loading.value
    || (paused.value && !['cancel', 'pause', 'query'].includes(kind))) return;
  if (kind === 'input' && (!original.question || !answerRelation.value)) return;
  busy.value = true; stopPoll(); error.value = '';
  try {
    const result = kind === 'input'
      ? await tasks.inputReadTask(original.id, { expectedVersion: original.version, questionId: original.question!.id, relationId: answerRelation.value! })
      : kind === 'resume' ? await tasks.resumeReadTask(original.id, original.version)
      : kind === 'pause' ? await tasks.pauseReadTask(original.id, original.version)
      : kind === 'query' ? await tasks.queryTaskAction(original.id, original.version) : await tasks.cancelReadTask(original.id, original.version);
    if (valid(current) && selectedId.value === original.id) { accept(result); void loadList(); }
  } catch (e) {
    if (valid(current) && selectedId.value === original.id) error.value = `${errorText(e)}。请刷新原任务核对状态。`;
  } finally { if (valid(current)) busy.value = false; }
}
async function submitText(kind: 'followup' | 'input' | 'revise') {
  const current = epoch, original = task.value;
  const text = (kind === 'followup' ? messageDraft.value : kind === 'input' ? inputText.value : revisedGoal.value).trim();
  if (!available.value || !serviceReady.value || !original || !goalTask.value || busy.value || loading.value
    || pendingText.value || !text || (paused.value && kind !== 'followup') || (kind === 'revise' && !canRevise.value)
    || (kind === 'input' && (!original.question || original.evidenceUnavailable))) return;
  const clientMessageId = crypto.randomUUID();
  try { savePendingText({ id: clientMessageId, kind, text }); }
  catch { error.value = '浏览器无法保存原消息标识，暂不能发送。'; return; }
  busy.value = true; stopPoll(); error.value = '';
  try {
    const result = kind === 'followup'
      ? await tasks.messageReadTask(original.id, { expectedVersion: original.version, clientMessageId, text, mode: 'followup' })
      : kind === 'input' ? await tasks.inputReadTask(original.id, { expectedVersion: original.version,
        questionId: original.question!.id, clientMessageId, text })
      : await tasks.reviseReadTask(original.id, { expectedVersion: original.version, clientMessageId, goal: text, allowActions: revisionActions.value });
    if (valid(current) && selectedId.value === original.id) { accept(result); void loadList(); }
  } catch (e) {
    if (valid(current) && selectedId.value === original.id) {
      if (isApiError(e) && e.status >= 400 && e.status < 500 && ![408, 429].includes(e.status) && e.code !== 'IDEMPOTENCY_CONFLICT') {
        savePendingText(null); error.value = errorText(e);
      } else error.value = '消息结果尚未确认，请读取原任务核对；不会自动重复发送。';
    }
  } finally { if (valid(current)) busy.value = false; }
}
async function confirmAction(body: tasks.TaskConfirmation) {
  const current = epoch, original = task.value;
  if (!available.value || !original || busy.value || paused.value || original.version !== body.expectedVersion) return;
  busy.value = true; stopPoll(); error.value = '';
  try {
    const result = await tasks.confirmTaskAction(original.id, body);
    if (valid(current) && selectedId.value === original.id) { accept(result); void loadList(); }
  } catch (e) { if (valid(current) && selectedId.value === original.id) error.value = `${errorText(e)}。请刷新原任务并查询原回执，避免重复确认。`; }
  finally { if (valid(current)) busy.value = false; }
}
function openRevision() { if (!task.value || !canRevise.value) return; revisedGoal.value = task.value.goal; revisionActions.value = false; revisionOpen.value = true; }
function newTask() { if (busy.value || pendingKey.value) return; goal.value = ''; relation.value = undefined; allowActions.value = false; taskType.value = 'goal-agent-v1'; void setSelected(); }
watch(selectedId, () => { ++detailSeq; stopPoll(); task.value = null; loading.value = false; answerRelation.value = undefined;
  inputText.value = messageDraft.value = ''; revisionOpen.value = false; error.value = ''; restorePendingText(); void loadDetail(); }, { flush: 'sync' });
watch(page, () => { void loadList(); });
watch(contextKey, () => {
  ++epoch; ++detailSeq; ++listSeq; stopPoll(); returnListFocus = false; rows.value = []; total.value = 0; page.value = 1; task.value = null;
  goal.value = ''; relation.value = answerRelation.value = undefined; error.value = catalogError.value = recoveryMessage.value = '';
  serviceError.value = '';
  inputText.value = messageDraft.value = revisedGoal.value = ''; pendingText.value = null; revisionOpen.value = false; allowActions.value = false;
  loading.value = listLoading.value = busy.value = false; catalogReady.value = ''; pendingKey.value = '';
  storageReady.value = serviceReady.value = false;
  if (!available.value) return;
  try { pendingKey.value = sessionStorage.getItem(storageKey()) ?? ''; storageReady.value = true; }
  catch { error.value = '无法读取浏览器恢复键，请检查存储权限后刷新。'; }
  void loadList(); void loadRelations();
  restorePendingText(); if (pendingKey.value) void recover(); else void loadDetail();
}, { immediate: true, flush: 'sync' });
onBeforeUnmount(() => { alive = false; ++epoch; stopPoll(); if (typeof window !== 'undefined') window.removeEventListener('resize', updateLayout); });
</script>

<template>
  <div v-if="!available" class="panel read-task-unavailable"><a-alert type="info" show-icon message="任务需在当前本体中使用" description="请以有权限的成员登录并使用当前版本；直接问答仍保留在原入口。" /></div>
  <div v-else class="read-tasks">
    <aside v-if="listExpanded && !compact" class="panel read-task-list"><QaTaskList :rows="rows" :total="total" :page="page" :selected="selectedId" :loading="listLoading" :busy="busy" :pending="!!pendingKey" :labels="labels" @select="setSelected" @create="newTask" @page="page = $event" /></aside>
    <section class="panel read-task-main" :aria-busy="loading || busy">
      <div class="read-task-toolbar"><a-button ref="listTrigger" size="small" :aria-expanded="listExpanded" @click="toggleTaskList">{{ listExpanded && !compact ? '收起任务列表' : '任务列表' }}</a-button><a-button v-if="!listExpanded || compact" size="small" :disabled="busy || !!pendingKey" @click="newTask">新建任务</a-button></div>
      <template v-if="selectedId">
        <div class="read-task-heading"><strong :title="task?.goal">{{ task?.goal || '读取原任务' }}</strong><a-button :loading="loading" :disabled="busy" @click="loadDetail">刷新原任务</a-button></div>
        <template v-if="task">
          <div class="read-task-status" role="status" aria-live="polite"><a-tag>{{ goalTask && task.state === 'completed' ? '任务结论已交付' : labels[task.state] }}</a-tag><span class="t-12 c-2">{{ task.id }}<template v-if="goalTask"> · 目标修订 {{ task.goalRevision }}</template></span></div>
          <div class="read-task-budget t-12 c-2"><template v-if="task.budget.windowSeconds">最近 {{ task.budget.windowSeconds }} 秒 · </template><template v-if="goalTask && task.budget.modelLimit != null">模型 {{ task.budget.modelUsed }}/{{ task.budget.modelLimit }} · 工具 {{ task.budget.toolUsed }}/{{ task.budget.toolLimit }} · </template>对象读取 {{ task.budget.used }}/{{ task.budget.limit }}，剩余 {{ task.budget.remaining }} 次<template v-if="task.budget.expiresAt"> · 有效至 {{ task.budget.expiresAt }}</template></div>
          <div class="read-task-actions">
            <a-button v-if="goalTask && !['paused', 'completed', 'cancelled', 'budget_exhausted'].includes(task.state)" :disabled="busy || loading || !serviceReady" @click="operate('pause')">暂停任务</a-button>
            <a-button v-if="['blocked', 'failed', 'paused'].includes(task.state)" :disabled="busy || loading || paused || !serviceReady" @click="operate('resume')">继续原任务</a-button>
            <a-button v-if="canRevise" :disabled="busy || loading || paused || !!pendingText" @click="openRevision">修订目标</a-button>
            <a-button v-if="!['completed', 'cancelled'].includes(task.state)" :disabled="busy || loading || !serviceReady" @click="operate('cancel')">取消任务</a-button>
          </div>
        </template>
      </template>
      <div class="read-task-scroll" tabindex="0" aria-label="任务发现与证据">
        <a-alert v-if="serviceError" type="error" :message="serviceError" show-icon><template #action><a-button size="small" :loading="listLoading" :disabled="busy" @click="loadList">重新检测任务服务</a-button></template></a-alert>
        <a-alert v-if="error" type="error" :message="error" show-icon><template #action><a-button size="small" :loading="listLoading" :disabled="busy" @click="loadList(); loadRelations(); loadDetail()">重新读取</a-button></template></a-alert>
        <a-alert v-if="pendingKey" type="warning" message="原创建请求待确认" :description="recoveryMessage || '请先查询原请求，避免重复创建。'" show-icon><template #action><a-button :loading="busy" @click="recover">查询原请求</a-button></template></a-alert>
        <a-alert v-if="pendingText" type="warning" message="原消息或修订待核对" description="请刷新原任务查找原消息；不会自动重复发送或替换目标。" show-icon />
        <a-spin v-if="loading && !task" />
        <template v-if="task && selectedId">
          <section class="task-goal"><h3>{{ goalTask ? '目标与必要约束' : '固定关系核查说明' }}</h3><p>{{ task.goal }}</p><p class="t-12 c-2">{{ goalTask ? (task.allowActions ? '可提出需要逐次确认的操作建议' : '当前目标未允许操作建议') : '关系：' + (task.relationId || '待补充') }} · 当前已捕获数据，具体来源时点见证据。</p></section>
          <a-alert v-if="task.evidenceUnavailable" type="warning" :message="task.evidenceUnavailable" show-icon />
          <a-alert v-if="task.error" type="warning" :message="task.error.message" show-icon />
          <a-alert v-if="task.state === 'paused' || task.state === 'cancelled'" type="info" :message="task.state === 'paused' ? '已暂停新步骤派发' : '已取消后续步骤'" description="已发出的操作仍需查询原运行和回执。" show-icon />
          <a-alert v-if="goalTask && actualFindings.length" type="warning" :message="'读取记录包含 ' + actualFindings.length + ' 项异常发现，请按时点核对步骤证据'" show-icon /><a-alert v-for="warning in goalTask ? sourceWarnings : []" :key="warning.code + warning.message" type="warning" :message="warning.message" show-icon /><section v-if="goalTask && !task.evidenceUnavailable && (assistantText || nextStep)" class="task-progress"><h3>当前发现与下一步</h3><p v-if="assistantText" class="preserve-text">{{ assistantText }}</p><p v-if="nextStep" class="t-12 c-2">{{ labels[nextStep.state] || nextStep.state }}：{{ stepName(nextStep) }}<template v-if="nextStep.operation"> · {{ nextStep.operation }}</template></p></section>
          <div v-if="task.question && !task.evidenceUnavailable" class="read-task-input"><strong>{{ task.question.text }}</strong>
            <template v-if="goalTask"><a-textarea v-model:value="inputText" aria-label="补充当前问题" :maxlength="1000" :auto-size="{ minRows: 2, maxRows: 5 }" :disabled="busy || paused || !!pendingText" /><a-button type="primary" :disabled="busy || paused || !serviceReady || !!pendingText || !inputText.trim()" @click="operate('input')">补充当前问题</a-button></template>
            <template v-else><a-select v-model:value="answerRelation" :options="relationOptions" show-search option-filter-prop="label" aria-label="补充核查关系" placeholder="选择已发布关系" :disabled="busy || paused || !serviceReady" /><a-button type="primary" :disabled="busy || paused || !serviceReady || !answerRelation" @click="operate('input')">补充并继续</a-button></template>
          </div>
          <a-alert v-if="catalogError && task.question?.field === 'relationId'" type="warning" :message="'关系目录暂不可用：' + catalogError" show-icon />
          <QaTaskAction v-if="goalTask" :task="task" :disabled="busy || loading || !serviceReady" :paused="paused" @confirm="confirmAction" @query="operate('query')" />
          <section v-if="task.conclusion" class="task-conclusion"><h3>{{ goalTask ? conclusionLabel : '后台核查结论' }}</h3><p v-if="goalTask" class="preserve-text">{{ conclusionText }}</p><p v-else>{{ resultLabel(task.conclusion) }}</p><p class="t-12 c-2">结论交付与业务状态健康分别记录，具体完成条件、未解决项和来源以证据为准。</p><Disclosure title="查看完整结论与未解决项"><pre>{{ show(task.conclusion) }}</pre></Disclosure></section>
          <Disclosure v-if="task.messages?.length" class="task-history" title="查看本任务对话"><article v-for="item in task.messages" :key="item.id"><strong>{{ item.role === 'user' ? '你' : '任务助手' }}</strong><span class="t-12 c-3"> · 修订 {{ item.goalRevision }} · {{ item.at }}</span><p class="preserve-text">{{ item.text }}</p></article></Disclosure>
          <Disclosure v-if="task.revisions?.length" class="task-history" title="查看目标修订历史"><article v-for="item in task.revisions" :key="item.revision"><strong>修订 {{ item.revision }}</strong><span class="t-12 c-3"> · {{ item.at }}</span><p class="preserve-text">{{ item.goal }}</p></article></Disclosure>
          <Disclosure class="read-task-evidence" :default-open="!goalTask" :title="`查看步骤与证据（${task.steps.length}）`">
            <article v-for="step in task.steps" :key="step.id" class="read-task-step"><header><strong>{{ stepName(step) }}</strong><a-tag>{{ labels[step.state] || step.state }}</a-tag></header><p v-if="step.operation" class="t-12 c-3">能力 {{ step.operation }} · 尝试 {{ step.attempts }}<template v-if="goalTask && step.goalRevision != null"> · 目标修订 {{ step.goalRevision }}</template></p><p v-if="step.errorMessage" class="c-error">{{ step.errorMessage }}</p><template v-if="step.result"><router-link v-if="typeof step.result.runId === 'string'" :to="{ name: 'action-center', query: { ontology: currentApiContext().ontologyId, act: step.result.runId, tab: 'records' } }">查看该步骤原运行 {{ step.result.runId }}</router-link><p v-if="step.result.summary">{{ resultLabel(step.result) }}</p><dl><template v-for="(label, key) in counts" :key="key"><template v-if="summaryCount(step.result, key) != null"><dt>{{ label }}</dt><dd>{{ summaryCount(step.result, key) }}</dd></template></template></dl><div v-for="finding in step.result.findings" :key="finding.code"><p :class="finding.severity === 'error' ? 'c-error' : 'c-2'">{{ finding.message }}<template v-if="finding.count != null">（{{ finding.count }}）</template></p><small v-if="finding.sampleIds?.length" class="c-2">样本编号：{{ finding.sampleIds.join('、') }}</small></div><a-alert v-for="warning in step.result.warnings" :key="warning.code" type="warning" :message="warning.message" show-icon /><Disclosure v-if="goalTask && Object.keys(toolEvidence(step.result)).length" title="查看工具结果与来源"><pre>{{ show(toolEvidence(step.result)) }}</pre></Disclosure><Disclosure v-else-if="step.result.sourceRead || step.result.sources?.length" title="查看来源与一致性证据"><pre>{{ show({ sources: step.result.sources, sourceRead: step.result.sourceRead, consistency: step.result.consistency }) }}</pre></Disclosure></template></article>
          </Disclosure>
        </template>
        <div v-else-if="!selectedId" class="read-task-create"><h3>交付一个目标</h3><a-segmented v-model:value="taskType" aria-label="任务类型" :options="[{ value: 'goal-agent-v1', label: '目标任务' }, { value: 'relationship-integrity-v1', label: '固定关系核查' }]" :disabled="busy || !!pendingKey" /><p class="c-2">{{ taskType === 'goal-agent-v1' ? '说明要完成什么以及必要约束。助手依据已发布能力和实际结果选择下一步，缺信息时提出一个具体问题。' : '检查所选正式关系两端全部可读记录的主键、关联键和孤儿记录，结果依据当前已捕获数据。' }}</p>
          <a-form layout="vertical" :model="{ goal, relation, taskType, allowActions }" @finish="create"><a-form-item :label="taskType === 'goal-agent-v1' ? '目标与必要约束' : '核查说明'" required><a-textarea v-model:value="goal" aria-label="目标与必要约束" :maxlength="1000" :auto-size="{ minRows: 3, maxRows: 6 }" :placeholder="taskType === 'goal-agent-v1' ? '说明目标、范围和必须遵守的约束' : '说明这次核查的用途或关注事项'" :disabled="busy || !!pendingKey" /></a-form-item><a-form-item label="已发布关系（可选）" :extra="taskType === 'goal-agent-v1' ? '可作为目标线索，后续步骤依实际能力与证据决定。' : '也可先创建固定核查，再按问题补充关系。'"><a-select v-model:value="relation" :options="relationOptions" show-search option-filter-prop="label" allow-clear placeholder="选择本体中的已发布关系" :disabled="busy || !!pendingKey" /></a-form-item><a-checkbox v-if="taskType === 'goal-agent-v1'" v-model:checked="allowActions" :disabled="busy || !!pendingKey">允许提出需要我确认的操作</a-checkbox><a-alert v-if="catalogError" type="warning" :message="'关系目录暂不可用：' + catalogError" show-icon /><p class="t-12 c-2">{{ taskType === 'goal-agent-v1' ? '模型与工具各最多 12 次，目标任务实际对象读取最多 24 次；首次运行后有效 15 分钟，恢复和修订沿用累计预算。' : '固定预算：最多 8 次逻辑读取，每次最多 200 行；首次运行后有效 15 分钟，继续原任务不重置预算。' }}</p><a-button type="primary" html-type="submit" :loading="busy" :disabled="!canStart || !goal.trim()">{{ taskType === 'goal-agent-v1' ? '交付目标' : '开始固定核查' }}</a-button></a-form>
        </div>
      </div>
      <form v-if="task && goalTask" class="task-followup" @submit.prevent="submitText('followup')"><label for="task-followup">关于此任务的追问</label><a-textarea id="task-followup" v-model:value="messageDraft" :maxlength="1000" :auto-size="{ minRows: 1, maxRows: 4 }" placeholder="补充询问不会替换当前目标；修改目标请使用“修订目标”" :disabled="busy || !!pendingText" /><div><span class="t-12 c-2">追问保留当前目标，并沿用原预算。</span><a-button html-type="submit" type="primary" :disabled="busy || loading || !serviceReady || !!pendingText || !messageDraft.trim()">发送追问</a-button></div></form>
    </section>
  </div>
  <a-drawer :open="available && compact && listExpanded" title="我的任务" width="320" :body-style="{ display: 'flex', flexDirection: 'column', minHeight: 0 }" @close="closeTaskList" @after-open-change="afterTaskListChange"><QaTaskList hide-title :rows="rows" :total="total" :page="page" :selected="selectedId" :loading="listLoading" :busy="busy" :pending="!!pendingKey" :labels="labels" @select="setSelected($event); closeTaskList()" @create="newTask(); closeTaskList()" @page="page = $event" /></a-drawer>
  <a-modal :open="revisionOpen" title="明确修订当前目标" ok-text="保存本次修订" cancel-text="关闭编辑" :mask-closable="!busy" :keyboard="!busy" :confirm-loading="busy" :ok-button-props="{ disabled: !canRevise || paused || !!pendingText || !revisedGoal.trim() }" @ok="submitText('revise')" @cancel="revisionOpen = false"><p class="c-2">原目标、已完成证据和已发操作保留；旧操作确认失效，预算和期限继续累计。</p><a-textarea v-model:value="revisedGoal" aria-label="修订后的完整目标与约束" :maxlength="1000" :auto-size="{ minRows: 4, maxRows: 8 }" :disabled="busy || !!pendingText" /><a-checkbox v-model:checked="revisionActions" :disabled="busy || !!pendingText">允许提出需要我确认的操作</a-checkbox></a-modal>
</template>

<style scoped>
.read-tasks { display: flex; flex: 1; min-height: 0; gap: var(--gap); min-width: 0; }
.read-task-list { width: 280px; flex: none; min-height: 0; padding: 12px; display: flex; flex-direction: column; gap: 12px; }
.read-task-heading, .read-task-step header { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.read-task-toolbar { display: flex; gap: 8px; flex: none; }
.read-task-main { flex: 1; min-width: 0; min-height: 0; padding: 16px 20px; display: flex; flex-direction: column; gap: 12px; }
.read-task-scroll { flex: 1; min-height: 0; overflow-y: auto; display: flex; flex-direction: column; gap: 16px; }
.read-task-heading strong { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.read-task-create { max-width: 760px; width: 100%; margin: 8px auto; }
.read-task-create h3 { font-size: var(--font-section); margin: 0 0 var(--space-3); }
.read-task-input { display: grid; gap: 12px; max-width: 680px; }
.read-task-input .ant-btn { justify-self: start; }
.read-task-status, .read-task-actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.read-task-evidence { display: grid; gap: 16px; }
.read-task-step { padding-top: 16px; border-top: var(--border); display: grid; gap: 10px; }
.read-task-step dl { margin: 0; display: grid; grid-template-columns: minmax(130px, 180px) 1fr; gap: 8px 16px; }
.read-task-step dt { color: var(--text-2); }.read-task-step dd { margin: 0; }
.read-task-step pre { margin: 8px 0 0; padding: 12px; background: var(--g2); white-space: pre-wrap; overflow-wrap: anywhere; max-height: 320px; overflow: auto; }
.read-task-unavailable { padding: 20px; }
.task-goal, .task-progress, .task-conclusion { display: grid; gap: 10px; overflow-wrap: anywhere; }
.task-goal h3, .task-progress h3, .task-conclusion h3 { margin: 0; font-size: var(--font-section); }
.task-goal p, .task-progress p, .task-conclusion p { margin: 0; }
.task-history article { padding: 12px 0; border-bottom: var(--border); }
.preserve-text, .task-goal > p { white-space: pre-wrap; overflow-wrap: anywhere; }
.task-followup { display: grid; gap: 8px; flex: none; padding-top: 12px; border-top: var(--border); }
.task-followup > div { display: flex; justify-content: space-between; align-items: center; gap: 12px; }
.read-task-budget { flex: none; overflow-wrap: anywhere; }
.read-task-create .ant-form { margin-top: 16px; }
.read-task-create .ant-checkbox-wrapper { margin-bottom: 12px; }
.read-task-scroll:focus-visible { outline: 2px solid var(--brand); outline-offset: -2px; }
@media (max-width: 1100px) { .read-task-list { width: 220px; }.read-task-main { padding: 12px; } }
</style>
