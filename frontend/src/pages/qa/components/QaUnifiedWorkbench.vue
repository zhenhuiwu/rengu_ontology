<script setup lang="ts">
import { computed, h, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue';
import { Button, message, notification } from 'ant-design-vue';
import type { QaActionRun, QaActionSuggest, QaSessionDetail } from '@/api/qa';
import { cancelReadTask, getReadTask, pauseReadTask, resumeReadTask, type ReadTask } from '@/api/qaTasks';
import type { WorkbenchHistoryItem, WorkbenchLinkedTask } from '@/api/workbench';
import type { CorrectionContext } from '@/api/assistantQueue';
import type { StepCorrectionPayload } from '@/components/AgentTracePanel.vue';
import { useUnifiedWorkbench } from '../useUnifiedWorkbench';
import QaConversation from './QaConversation.vue';
import QaComposer, { type ComposerCorrectionChip } from './QaComposer.vue';
import QaUnifiedHistory from './QaUnifiedHistory.vue';
import QaInlineTask from './QaInlineTask.vue';
import GoalDetail from './GoalDetail.vue';
import QaGoalReply from './QaGoalReply.vue';
import QaBackgroundTasksDock from './QaBackgroundTasksDock.vue';
import QaScopeDialog from './QaScopeDialog.vue';
import GenerateWorkshop from './GenerateWorkshop.vue';
import QaQualityGoals from './QaQualityGoals.vue';
import QaEmptyGuide from './QaEmptyGuide.vue';
import { HistoryOutlined, MoreOutlined, PlusOutlined, DownOutlined, AuditOutlined, ThunderboltOutlined, ReloadOutlined, CloseCircleFilled, ExclamationCircleFilled, InfoCircleFilled } from '@ant-design/icons-vue';
import { goalModeLabel, goalPhases } from '../goalPresentation';
import { useAssistantQueue } from '@/composables/useAssistantQueue';
import AssistantQueue from '@/components/AssistantQueue.vue';
import { useRoute, useRouter } from 'vue-router';
import { isScenarioReal, type ScenarioSource } from '@/api/scenarios';
import { isInstanceGraphReal, type GraphInstanceRef } from '@/api/instanceGraph';
import InstanceGraphLauncher from '@/components/InstanceGraphLauncher.vue';
import { currentApiContext } from '@/api/http';
import { formatDateTime } from '@/utils/dateTime';
import ScenarioDrawer from '../scenarios/ScenarioDrawer.vue';

const props = defineProps<{ applied: boolean; actionRuns: Record<string, QaActionRun>; actionIssues: Record<string, string>; actionBusy: boolean }>();
const emit = defineEmits<{ session: [value: QaSessionDetail]; suggest: [action?: QaActionSuggest, turnId?: string]; 'refresh-action': [id: string]; 'query-action': [id: string]; 'restore-local-effects': [id: string]; apply: [id?: string] }>();
const wb = useUnifiedWorkbench();
const route = useRoute(), router = useRouter();
const scenarioSource = shallowRef<ScenarioSource>();
const graphLauncher = shallowRef<InstanceType<typeof InstanceGraphLauncher>>();
const graphSeeds = computed<GraphInstanceRef[]>(() => {
  const session = wb.detail.value;
  if (!session || session.id !== wb.sessionId.value) return [];
  const turn = session.turns[session.turns.length - 1];
  if (turn?.kind !== 'answer') return [];
  const answer = turn.answer;
  if (answer.card === 'action') {
    const target = answer.action.stage;
    if (target?.objKind && target.objId) return [{ objectType: target.objKind, objectId: target.objId }];
  }
  const summaries = ('dynamicSummaries' in answer && answer.dynamicSummaries?.length)
    ? answer.dynamicSummaries : ('dynamicSummary' in answer && answer.dynamicSummary) ? [answer.dynamicSummary] : [];
  if (summaries.length) return summaries.map(item => ({ objectType: item.objKind, objectId: item.id }));
  if (!('whatIfPreviews' in answer)) return [];
  return (answer.whatIfPreviews ?? []).flatMap(preview => (preview.scenario?.steps ?? []).flatMap(step =>
    step.objectType && step.objectId ? [{ objectType: step.objectType, objectId: step.objectId }] : []));
});
const scenarioPath = computed(() => typeof route.query.scenario === 'string' ? route.query.scenario : undefined);
const scenarioEnabled = computed(() => wb.available.value && isScenarioReal());
const taskHasScenario = computed(() => !wb.task.value?.evidenceUnavailable
  && wb.task.value?.goalRuntime?.plan?.steps.some(step => step.tool === 'execute_action'));
watch(() => JSON.stringify(currentApiContext()), () => { scenarioSource.value = undefined; });
function setScenario(id?: string) {
  const next = id || 'new';
  if (scenarioPath.value !== next) void router.replace({ query: { ...route.query, scenario: next } });
}
function openScenario(source?: ScenarioSource) {
  scenarioSource.value = source;
  setScenario();
}
function closeScenario() {
  scenarioSource.value = undefined;
  void router.replace({ query: { ...route.query, scenario: undefined } });
}
function addTaskScenario() {
  const task = wb.task.value;
  if (task && taskHasScenario.value && scenarioEnabled.value && !wb.readonly.value) {
    openScenario({ taskId: task.id, name: task.goal });
  }
}
const queued = useAssistantQueue('qa', wb.sessionId,
  computed(() => wb.available.value && !wb.readonly.value && !wb.legacyId.value && !wb.pending.value),
  async item => {
    if (wb.draft.value.trim() === item.message) wb.draft.value = '';
    if (item.conversationId !== wb.sessionId.value) {
      await router.replace({ query: { ...route.query, session: item.conversationId, task: undefined } });
      void wb.loadHistory();
    } else if (item.result.turnId || item.result.taskId) {
      await wb.loadDetail(true);
      void wb.loadHistory();
    }
  }, async () => { if (!wb.busy.value) { await wb.loadDetail(true); void wb.loadHistory(); } },
  computed(() => typeof route.query.task === 'string' ? route.query.task : undefined), wb.thinkingEnabled);
defineExpose({ refresh: () => wb.loadDetail(true) });
const scope = ref(''), caliber = ref('');
const expanded = ref(true), compact = ref(false), historyTrigger = ref<{ focus: () => void }>();
const detailsOpen = ref(false);
const linkedTasks = computed(() => wb.detail.value?.linkedTasks ?? []);
const goalFeed = computed(() => {
  const task = wb.task.value;
  if (!task || task.evidenceUnavailable || !['queued', 'running'].includes(task.state)) return {};
  const key = `task:${task.id}`;
  return { liveSteps: queued.liveTraceSteps.value[key], liveReasoning: queued.liveReasoning.value[key] };
});
const scopeOpen = ref(false);
const modeMenuOpen = ref(false);

function onModeEscKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && modeMenuOpen.value) {
    e.preventDefault();
    modeMenuOpen.value = false;
  }
}
watch(modeMenuOpen, (isOpen) => {
  if (typeof window === 'undefined') return;
  if (isOpen) window.addEventListener('keydown', onModeEscKeydown, true);
  else window.removeEventListener('keydown', onModeEscKeydown, true);
});
onBeforeUnmount(() => {
  if (typeof window !== 'undefined') window.removeEventListener('keydown', onModeEscKeydown, true);
});
const composerInput = ref<{ focus: () => void }>(), adjusting = ref(false);
function requestAdjustment() {
  if (wb.task.value?.goalRuntime?.phase==='clarifying' && wb.task.value.goalRuntime.questionKind==='scope') {
    scopeOpen.value = true;
    return;
  }
  adjusting.value = true;
  composerInput.value?.focus();
}
let returnFocus = false;
function closeHistory() { if (compact.value && expanded.value) returnFocus = true; expanded.value = false; }
function toggleHistory() { if (expanded.value) closeHistory(); else { returnFocus = false; expanded.value = true; } }
function afterHistoryChange(open: boolean) {
  if (open || !returnFocus) return;
  returnFocus = false;
  if (!expanded.value) historyTrigger.value?.focus();
}
function updateLayout() { const next = window.innerWidth < 1000; if (next && !compact.value) expanded.value = false; compact.value = next; }
onMounted(() => { updateLayout(); window.addEventListener('resize', updateLayout); });
onBeforeUnmount(() => window.removeEventListener('resize', updateLayout));
watch(wb.detail, value => { if (value) emit('session', value); });
function currentAction(id?: string) {
  const source = wb.detail.value;
  if (!source || source.id !== wb.sessionId.value || !wb.available.value) return;
  const turn = source.turns.find(item => item.id === id);
  if (turn?.kind !== 'answer' || turn.answer.card !== 'action') return;
  return { source, action: turn.answer.action };
}
function forwardSuggest(action?: QaActionSuggest, id?: string) {
  const current = currentAction(id);
  if (!current || !action || JSON.stringify(current.action) !== JSON.stringify(action)) return;
  if (current.source.conversationReadOnly) {
    if (current.action.runId || props.actionRuns?.[id ?? '']?.id) {
      emit('session', current.source); emit('refresh-action', id!);
    }
    return;
  }
  emit('session', current.source); emit('suggest', current.action, id);
}
function addTurnScenario(id: string, evidenceIndex?: number) {
  if (evidenceIndex != null) {
    const source = wb.detail.value;
    if (!source || source.id !== wb.sessionId.value || wb.readonly.value || !scenarioEnabled.value) return;
    const turn = source.turns.find(t => t.id === id);
    if (turn?.kind !== 'answer' || !('whatIfPreviews' in turn.answer)) return;
    const preview = turn.answer.whatIfPreviews?.find(p => p.evidenceIndex === evidenceIndex);
    if (preview && preview.passed !== false) openScenario({ name: preview.name, turnId: id, evidenceIndex });
    return;
  }
  const item = currentAction(id);
  if (!item || !scenarioEnabled.value || wb.readonly.value || item.source.conversationReadOnly) return;
  const action = item.action;
  const target = action.stage.objId;
  if (action.stageVersion !== 1 || !target || action.supersededBy) return;
  openScenario({ name: action.name, turnId: id });
}
function forwardAction(kind: 'refresh-action' | 'query-action' | 'restore-local-effects', id: string) {
  const current = currentAction(id);
  if (!current) return;
  emit('session', current.source);
  if (kind === 'refresh-action') emit('refresh-action', id);
  else if (kind === 'query-action') emit('query-action', id);
  else emit('restore-local-effects', id);
}
function forwardApply(id?: string) {
  const source = wb.detail.value;
  if (!source || source.id !== wb.sessionId.value || !source.turns.some(item => item.id === id)) return;
  emit('session', source); emit('apply', id);
}
const selected = computed(() => wb.sessionId.value ? `session:${wb.sessionId.value}` : wb.legacyId.value ? `tasklegacy:${wb.legacyId.value}` : '');
const title = computed(() => wb.detail.value?.title || (wb.legacyId.value ? '历史对话' : '新对话'));
const taskPageSource = computed(() => {
  const task = wb.task.value;
  if (!task || task.evidenceUnavailable) return '';
  return (task.goalRuntime?.scope?.length || task.pendingAction || task.suggestedAction || task.actionRun?.runId
    || task.steps.some(s => s.state === 'completed' && (!s.goalRevision || s.goalRevision === task.goalRevision)
      && ['query_objects', 'query_object_set', 'query_relation', 'execute_action'].includes(String(s.params?.tool ?? s.operation))))
    ? task.id : '';
});
const taskAnchor = computed(() => wb.task.value ? wb.detail.value?.turns.filter(turn => turn.taskReference === wb.task.value?.id).slice(-1)[0]?.id : undefined);
async function select(item?: WorkbenchHistoryItem) { await wb.select(item); if (compact.value) closeHistory(); }
const historyProps = computed(() => ({ rows: wb.rows.value.map(row => row.kind+':'+row.id===selected.value && wb.task.value?.goalRuntime?.phase==='plan_ready'
    ? { ...row, state:'waiting_confirmation' as const } : row), selected: selected.value, loading: wb.historyLoading.value,
  disabled: wb.busy.value || !!wb.pending.value || wb.deleting.value || wb.renaming.value, canDelete: wb.canDelete.value,
  total: wb.total.value, page: wb.page.value, pageSize: wb.pageSize.value }));
const answeringCurrent = computed(() => wb.task.value?.state === 'waiting_input' && (
  wb.task.value.goalRuntime?.phase === 'clarifying' || !!wb.task.value.question));
// A typed message may start a new subject even while a goal has a question.
// Explicit task controls still bind their own task/question/version.
const directMessage = computed(() => adjusting.value || !!wb.legacyId.value);

/* ── Steerable "纠正这一步" loop ── */
const pendingCorrection = ref<ComposerCorrectionChip | null>(null);
function onCorrectStep(payload: StepCorrectionPayload) {
  if (!wb.available.value || wb.readonly.value) return;
  pendingCorrection.value = { ...payload };
  adjusting.value = false;
  composerInput.value?.focus();
}

/* ── Consolidated top status bar (WP-U3: replaces 7 stacked Alerts) ── */
interface StatusNotice {
  key: string;
  severity: 'error' | 'warning' | 'info';
  text: string;
  actionLabel?: string;
  actionLoading?: boolean;
  onAction?: () => void;
}
const statusNotices = computed<StatusNotice[]>(() => {
  const list: StatusNotice[] = [];
  if (wb.error.value) {
    list.push({ key: 'err', severity: 'error', text: wb.error.value });
  }
  if (wb.detailError.value) {
    list.push({ key: 'detail', severity: 'error', text: wb.detailError.value, actionLabel: '重新读取会话', actionLoading: wb.loading.value, onAction: () => void wb.loadDetail() });
  }
  if (wb.historyError.value) {
    list.push({ key: 'history', severity: 'error', text: wb.historyError.value, actionLabel: '重新读取历史', actionLoading: wb.historyLoading.value, onAction: () => void wb.loadHistory() });
  }
  if (wb.resumeError.value) {
    list.push({
      key: 'resume',
      severity: 'warning',
      text: wb.resumeError.value,
      ...(route.query.resumeBuild ? { actionLabel: '重试续查', actionLoading: wb.resumingBuild.value, onAction: () => void wb.retryResumeBuild() } : {}),
    });
  }
  if (wb.workspaceStateError.value) {
    list.push({ key: 'ws', severity: 'warning', text: wb.workspaceStateError.value, actionLabel: '重新同步', onAction: () => void wb.refreshWorkspaceState() });
  }
  if (!wb.taskAvailability.value.ready) {
    list.push({ key: 'task-ready', severity: 'warning', text: wb.taskAvailability.value.message || '任务存储尚未就绪，普通问答仍可使用。', actionLabel: '重新检测', actionLoading: wb.historyLoading.value, onAction: () => void wb.loadHistory() });
  }
  if (!wb.available.value || wb.readonly.value) {
    list.push({ key: 'readonly', severity: 'info', text: '当前为只读查看（历史与预览不会提交新问题或操作）' });
  }
  return list;
});

/* ── 4-Track SSE outgoing projection ── */
const outgoing = computed(() => {
  const sessionId = wb.sessionId.value;
  const detail = wb.detail.value?.id === sessionId ? wb.detail.value : null;
  const saved = new Set(detail?.acceptedMessageIds ?? []);
  const turns: {
    id: string;
    message: string;
    state?: string;
    startedAt?: string | null;
    previewText?: string;
    liveReasoning?: string;
    liveSteps?: import('@/api/assistantQueue').AgentTraceStep[];
    progress?: import('@/api/assistantQueue').QueuedMessage['progress'];
  }[] = queued.items.value
    .filter(item => item.conversationId === sessionId && item.state !== 'cancelled' && !saved.has(item.id)
      && (item.state !== 'completed' || detail && item.result.turnId))
    .map(item => {
      return {
        id: item.id,
        message: item.message,
        state: item.state,
        startedAt: item.startedAt,
        previewText: queued.liveAnswer.value[item.id] || (item.state === 'running' ? item.previewText : undefined),
        liveReasoning: queued.liveReasoning.value[item.id],
        liveSteps: queued.liveTraceSteps.value[item.id],
        progress: item.progress,
      };
    });
  const local = queued.localMessage.value;
  if (local && (!sessionId || local.conversationId === sessionId) && !saved.has(local.id) && !turns.some(turn => turn.id === local.id)) {
    turns.push({
      ...local,
      state: 'queued',
      previewText: queued.liveAnswer.value[local.id],
      liveReasoning: queued.liveReasoning.value[local.id] || '',
      liveSteps: queued.liveTraceSteps.value[local.id] ?? [],
    });
  }
  const direct = wb.pending.value;
  if (wb.busy.value && direct?.body && (direct.body.sessionId || '') === sessionId && !saved.has(direct.id)) {
    turns.push({ id: direct.id, message: direct.body.message, state: 'running' });
  }
  return turns;
});

/* ── Stop active foreground message / task (background monitors stay non-blocking) ── */
const BACKGROUND_WAIT_PHASES = new Set([
  'waiting_data',
  'monitoring',
  'waiting_feedback',
  'waiting_function',
  'waiting_workflow',
  'waiting_time_window',
  'waiting_effect_observation',
  'waiting_resource',
]);
function isBackgroundWaitingTask(task: ReadTask | null | undefined): boolean {
  if (!task) return false;
  if (task.state === 'waiting_action') return true;
  if (task.goalRuntime?.waiting) return true;
  return BACKGROUND_WAIT_PHASES.has(task.goalRuntime?.phase || '');
}
const activeQueuedItems = computed(() =>
  queued.items.value.filter(
    item => item.conversationId === wb.sessionId.value && ['running', 'queued', 'waiting'].includes(item.state),
  ),
);
const foregroundQueuedItems = computed(() =>
  activeQueuedItems.value.filter(item => !item.result?.turnId || item.state === 'running'),
);
const activeStoppableTask = computed(() => {
  const task = wb.task.value;
  if (!task || task.goalRuntime?.cancelRequested) return null;
  if (isBackgroundWaitingTask(task)) return null;
  if (['queued', 'running'].includes(task.state)) return task;
  return null;
});
const stoppable = computed(() =>
  !wb.readonly.value && (foregroundQueuedItems.value.length > 0 || !!queued.localMessage.value || !!activeStoppableTask.value),
);
async function stopActive() {
  if (wb.readonly.value) return;
  const foreground = activeQueuedItems.value.filter(item => !item.result?.turnId);
  const current = foreground.find(item => item.state === 'running') || foreground[0];
  if (current) { await queued.cancel(current); return; }
  if (queued.localMessage.value) { await queued.cancel(null); return; }
  if (activeStoppableTask.value) await wb.taskAction('cancel');
}

/* ── Independent background task inspection, quick controls & completion alerts ── */
const inspectedTaskId = ref<string | null>(null);
const inspectedTask = ref<ReadTask | null>(null);
const inspectedLoading = ref(false);
const bgBusyId = ref('');
const recentCompletedIds = ref<string[]>([]);
let inspectReq = 0;

const drawerTask = computed<ReadTask | null>(() => {
  if (!inspectedTaskId.value) return wb.task.value;
  if (wb.task.value?.id === inspectedTaskId.value) return wb.task.value;
  return inspectedTask.value;
});

const foregroundTaskId = computed<string | null>(() => {
  const task = wb.task.value;
  if (!task || isBackgroundWaitingTask(task)) return null;
  const turns = wb.detail.value?.turns ?? [];
  const lastTurn = turns[turns.length - 1];
  return lastTurn?.taskReference === task.id ? task.id : null;
});

function dismissCompleted(taskId: string) {
  recentCompletedIds.value = recentCompletedIds.value.filter(id => id !== taskId);
}

async function refreshInspectedTask() {
  const id = inspectedTaskId.value;
  if (!id || !detailsOpen.value) return;
  if (wb.task.value?.id === id) {
    inspectedTask.value = wb.task.value;
    return;
  }
  const req = ++inspectReq;
  inspectedLoading.value = true;
  try {
    const loaded = await getReadTask(id);
    if (req === inspectReq && inspectedTaskId.value === id) inspectedTask.value = loaded;
  } catch {
    /* keep existing snapshot on transient poll errors */
  } finally {
    if (req === inspectReq) inspectedLoading.value = false;
  }
}

async function inspectTask(id: string) {
  dismissCompleted(id);
  inspectedTaskId.value = id;
  detailsOpen.value = true;
  if (wb.task.value?.id === id) {
    inspectedTask.value = wb.task.value;
    return;
  }
  await refreshInspectedTask();
}

function closeDetails() {
  detailsOpen.value = false;
  inspectedTaskId.value = null;
  inspectedTask.value = null;
}

async function handleDrawerUpdate() {
  await wb.loadDetail(true);
  await refreshInspectedTask();
}

async function controlBackgroundTask(item: WorkbenchLinkedTask, operation: 'pause' | 'resume' | 'cancel') {
  if (wb.readonly.value || wb.paused.value || bgBusyId.value) return;
  bgBusyId.value = item.id;
  try {
    const runner = { pause: pauseReadTask, resume: resumeReadTask, cancel: cancelReadTask }[operation];
    await runner(item.id, item.version);
    if (operation === 'cancel') dismissCompleted(item.id);
    await wb.loadDetail(true);
    if (inspectedTaskId.value === item.id) await refreshInspectedTask();
    void wb.loadHistory();
  } catch (cause) {
    message.error(cause instanceof Error ? cause.message : '后台任务操作失败，请稍后重试');
    void wb.loadDetail(true);
  } finally {
    bgBusyId.value = '';
  }
}

const taskStateCache = new Map<string, { state: string; phase?: string | null }>();
let taskStateSeeded = false;
let taskStateSession = '';

watch(
  () => [wb.sessionId.value, linkedTasks.value] as const,
  ([sid, items]) => {
    if (sid !== taskStateSession) {
      taskStateSession = sid;
      taskStateCache.clear();
      taskStateSeeded = false;
      recentCompletedIds.value = [];
    }
    if (!sid || !items.length) return;
    if (!taskStateSeeded) {
      for (const item of items) taskStateCache.set(item.id, { state: item.state, phase: item.phase });
      taskStateSeeded = true;
      return;
    }
    const ACTIVE_PREV = new Set(['queued', 'running', 'waiting_action']);
    for (const item of items) {
      const prev = taskStateCache.get(item.id);
      if (prev && ACTIVE_PREV.has(prev.state) && prev.state !== item.state) {
        const isDetached = prev.state === 'waiting_action' || item.id !== foregroundTaskId.value;
        if (item.state === 'completed' && isDetached) {
          if (!recentCompletedIds.value.includes(item.id)) {
            recentCompletedIds.value = [...recentCompletedIds.value, item.id].slice(-5);
          }
          const notifKey = `bg-task-done:${item.id}`;
          notification.success({
            key: notifKey,
            message: '后台任务已完成',
            description: item.summary || item.goal,
            duration: 10,
            btn: () => h(
              Button,
              {
                type: 'primary',
                size: 'small',
                onClick: () => {
                  notification.destroy(notifKey);
                  void inspectTask(item.id);
                },
              },
              () => '查看结果',
            ),
          });
        } else if (['waiting_input', 'waiting_confirmation'].includes(item.state) && isDetached) {
          const notifKey = `bg-task-attn:${item.id}`;
          notification.info({
            key: notifKey,
            message: '后台任务需要你确认',
            description: item.goal,
            duration: 8,
            btn: () => h(
              Button,
              {
                type: 'link',
                size: 'small',
                onClick: () => {
                  notification.destroy(notifKey);
                  void inspectTask(item.id);
                },
              },
              () => '去处理',
            ),
          });
        } else if (['failed', 'blocked'].includes(item.state) && isDetached) {
          const notifKey = `bg-task-err:${item.id}`;
          notification.warning({
            key: notifKey,
            message: '后台任务暂时受阻',
            description: item.summary || item.goal,
            duration: 8,
          });
        }
      }
      taskStateCache.set(item.id, { state: item.state, phase: item.phase });
    }
    if (detailsOpen.value && inspectedTaskId.value && inspectedTaskId.value !== wb.task.value?.id) {
      void refreshInspectedTask();
    }
  },
  { deep: true },
);

/* ── Draft persistence per (ontologyId, sessionId) ── */
const sensitiveDraft = /(?:api[_ -]?key|bearer\s+|password|密码|密钥|rg_(?:live|test)_[\w-]+|sk-[\w-]{8,})/i;
const draftKey = computed(() => {
  const ctx = currentApiContext();
  return `rg.qa.composer.draft:${ctx.ontologyId ?? ''}:${wb.sessionId.value || 'new'}`;
});
let draftTimer: ReturnType<typeof setTimeout> | undefined;
watch(wb.draft, (val) => {
  if (draftTimer !== undefined) clearTimeout(draftTimer);
  const key = draftKey.value;
  draftTimer = setTimeout(() => {
    try {
      const trimmed = val.trim();
      if (!trimmed || sensitiveDraft.test(trimmed)) sessionStorage.removeItem(key);
      else sessionStorage.setItem(key, val);
    } catch { /* ignore storage quota errors */ }
  }, 300);
});
watch(draftKey, (key) => {
  if (wb.draft.value.trim()) return;
  try {
    const saved = sessionStorage.getItem(key);
    if (saved && !sensitiveDraft.test(saved)) wb.draft.value = saved;
  } catch { /* ignore */ }
}, { immediate: true });
onBeforeUnmount(() => {
  if (draftTimer !== undefined) clearTimeout(draftTimer);
});

const composer = computed(() => ({
  draft: wb.draft.value,
  busy: directMessage.value ? wb.busy.value : queued.submitting.value,
  disabled: !wb.available.value || wb.readonly.value,
  blocked: directMessage.value ? !wb.canSend.value : !!queued.uncertain.value || !!wb.pending.value,
  stoppable: stoppable.value,
  placeholder: adjusting.value ? '说明你希望怎样调整，我会重新准备待审批的操作…' : answeringCurrent.value ? '补充任务信息，或提出新问题…' : undefined,
  hint: !wb.busy.value && wb.pending.value ? '请先核对原请求，避免重复发送' : undefined,
}));

const QA_MESSAGE_LIMIT = 500;
const CORRECTION_JSON_LIMIT = 3800;

function clampChars(text: string, maxChars: number): string {
  const chars = Array.from(text);
  return chars.length <= maxChars ? text : `${chars.slice(0, Math.max(1, maxChars - 1)).join('')}…`;
}

function buildDirectCorrectionMessage(stepTitle: string, feedback: string): { text: string; clamped: boolean } {
  const safeTitle = clampChars(stepTitle.trim() || '当前步骤', 48);
  const prefix = `针对步骤「${safeTitle}」纠偏：`;
  const raw = `${prefix}${feedback}`;
  if (Array.from(raw).length <= QA_MESSAGE_LIMIT) return { text: raw, clamped: false };
  const remaining = Math.max(1, QA_MESSAGE_LIMIT - Array.from(prefix).length);
  return { text: `${prefix}${clampChars(feedback, remaining)}`, clamped: true };
}

function buildSafeCorrectionContext(chip: ComposerCorrectionChip, feedback: string): CorrectionContext {
  const safeFeedback = clampChars(feedback, QA_MESSAGE_LIMIT);
  const safeTitle = clampChars(chip.stepTitle || '', 120);
  const safeSummary = clampChars(chip.originalSummary || '', 400);
  let safeInputs = chip.originalInputs ? clampChars(chip.originalInputs, 800) : undefined;
  const makeCtx = (): CorrectionContext => ({
    stepId: clampChars(chip.stepId || '', 120),
    stepTitle: safeTitle,
    originalSummary: safeSummary,
    userFeedback: safeFeedback,
    ...(chip.turnId ? { turnId: chip.turnId, sourceTurnId: chip.turnId } : {}),
    stepSummary: safeSummary,
    ...(safeInputs ? { originalInputs: safeInputs } : {}),
  });
  let ctx = makeCtx();
  if (JSON.stringify(ctx).length > CORRECTION_JSON_LIMIT) {
    safeInputs = undefined;
    ctx = makeCtx();
  }
  if (JSON.stringify(ctx).length > CORRECTION_JSON_LIMIT) {
    ctx = {
      stepId: clampChars(chip.stepId || '', 120),
      stepTitle: clampChars(safeTitle, 80),
      originalSummary: clampChars(safeSummary, 160),
      userFeedback: clampChars(safeFeedback, 400),
      ...(chip.turnId ? { turnId: chip.turnId, sourceTurnId: chip.turnId } : {}),
    };
  }
  return ctx;
}

async function sendMessage() {
  const trimmed = wb.draft.value.trim();
  if (!trimmed) return;
  const chip = pendingCorrection.value;
  if (directMessage.value) {
    let payloadText: string | undefined;
    if (chip) {
      const built = buildDirectCorrectionMessage(chip.stepTitle, trimmed);
      payloadText = built.text;
      if (built.clamped) message.info(`纠偏内容已自动精简至 ${QA_MESSAGE_LIMIT} 字以内发送`);
    } else if (Array.from(trimmed).length > QA_MESSAGE_LIMIT) {
      message.warning(`问题最多支持 ${QA_MESSAGE_LIMIT} 个字符，请精简后发送`);
      return;
    }
    await wb.submit(payloadText, false, answeringCurrent.value ? wb.task.value?.question?.id : undefined);
    if (!wb.error.value) pendingCorrection.value = null;
    return;
  }
  if (!chip && Array.from(trimmed).length > QA_MESSAGE_LIMIT) {
    message.warning(`问题最多支持 ${QA_MESSAGE_LIMIT} 个字符，请精简后发送`);
    return;
  }
  const safeMessage = chip && Array.from(trimmed).length > QA_MESSAGE_LIMIT
    ? clampChars(trimmed, QA_MESSAGE_LIMIT)
    : trimmed;
  if (chip && safeMessage !== trimmed) {
    message.info(`纠偏内容已自动精简至 ${QA_MESSAGE_LIMIT} 字以内发送`);
  }
  const correctionContext: CorrectionContext | undefined = chip
    ? buildSafeCorrectionContext(chip, safeMessage)
    : undefined;
  const accepted = await queued.enqueue(safeMessage, wb.goalMode.value, false, correctionContext);
  if (accepted) pendingCorrection.value = null;
}

function sendQuick(text: string) {
  const trimmed = text.trim();
  if (!trimmed || !wb.available.value || wb.readonly.value) return;
  if (directMessage.value) {
    void wb.submit(trimmed, false, answeringCurrent.value ? wb.task.value?.question?.id : undefined);
    return;
  }
  void queued.enqueue(trimmed, wb.goalMode.value);
}
const taskDisabled = computed(() => wb.busy.value || wb.readonly.value || !!wb.pending.value);
watch(() => [selected.value, wb.available.value], () => { closeDetails(); scopeOpen.value = false; adjusting.value = false; pendingCorrection.value = null; });
watch(wb.busy, value => { if (value) adjusting.value = false; });
</script>
<template>
  <div class="unified-workbench">
    <aside v-if="expanded && !compact" class="unified-sidebar" aria-label="历史记录"><QaUnifiedHistory v-bind="historyProps" :active="true" @select="select" @rename="wb.requestRename" @delete="wb.requestDelete" @create="select()" @page="wb.page.value = $event" @resize="wb.pageSize.value = $event" @refresh="wb.loadHistory" /></aside>
    <section class="unified-main" :aria-label="title" :aria-busy="wb.loading.value">
      <header class="unified-toolbar">
        <div class="toolbar-left">
          <a-button ref="historyTrigger" type="text" class="toolbar-icon" :title="expanded && !compact ? '收起历史记录' : '打开历史记录'" :aria-label="expanded && !compact ? '收起历史记录' : '打开历史记录'" :aria-expanded="expanded" @click="toggleHistory"><HistoryOutlined /></a-button>
          <a-button v-if="!expanded || compact" type="text" class="toolbar-new" aria-label="新对话" :disabled="wb.busy.value || !!wb.pending.value" @click="select()"><PlusOutlined /><span>新对话</span></a-button>
          <span v-if="wb.detail.value || wb.legacyId.value" class="toolbar-title" :title="title">{{ title }}</span>
        </div>
        <div class="toolbar-actions">
        <GenerateWorkshop v-if="taskPageSource" :origin="{taskId:taskPageSource}" />
        <a-button v-if="wb.task.value || linkedTasks.length" type="text" class="toolbar-text-btn" @click="detailsOpen=true">{{ linkedTasks.length > 1 ? `会话任务（${linkedTasks.length}）` : '执行详情' }}</a-button>
        <a-dropdown :trigger="['click']" placement="bottomRight">
          <a-button type="text" class="toolbar-icon" aria-label="更多选项"><MoreOutlined /></a-button>
          <template #overlay><a-menu class="chat-options">
            <a-menu-item key="refresh" :disabled="wb.busy.value || !wb.sessionId.value && !wb.legacyId.value" @click="wb.loadDetail()"><ReloadOutlined /> 刷新对话</a-menu-item>
            <a-menu-item v-if="wb.task.value" key="details" @click="detailsOpen=true">执行详情</a-menu-item>
            <a-menu-item v-if="scenarioEnabled && taskHasScenario && !wb.readonly.value" key="task-scenario" @click="addTaskScenario">方案加入沙盘</a-menu-item>
            <a-menu-item v-if="scenarioEnabled" key="scenario" @click="openScenario()">沙盘</a-menu-item>
            <a-menu-item v-if="wb.available.value && isInstanceGraphReal()" key="instance-graph" @click="graphLauncher?.launch()">实例图谱</a-menu-item>
            <a-menu-divider />
            <a-menu-item key="goals" @click="$router.push({name:'business-goals',query:{ontology:$route.query.ontology}})">目标与自动触发</a-menu-item>
            <a-menu-item key="quality"><QaQualityGoals :disabled="!wb.available.value || wb.readonly.value || wb.busy.value || !!wb.pending.value" :paused="wb.paused.value" @created="wb.loadHistory" /></a-menu-item>
          </a-menu></template>
        </a-dropdown>
        </div>
      </header>
      <div v-if="statusNotices.length" class="unified-status-bar" :class="`tone-${statusNotices[0].severity}`" role="status">
        <CloseCircleFilled v-if="statusNotices[0].severity === 'error'" class="status-icon" aria-hidden="true" />
        <ExclamationCircleFilled v-else-if="statusNotices[0].severity === 'warning'" class="status-icon" aria-hidden="true" />
        <InfoCircleFilled v-else class="status-icon" aria-hidden="true" />
        <span class="status-text" :title="statusNotices[0].text">{{ statusNotices[0].text }}</span>
        <a-button
          v-if="statusNotices[0].actionLabel && statusNotices[0].onAction"
          size="small"
          type="link"
          class="status-action-btn"
          :loading="statusNotices[0].actionLoading"
          @click="statusNotices[0].onAction()"
        >{{ statusNotices[0].actionLabel }}</a-button>
        <a-popover v-if="statusNotices.length > 1" trigger="click" placement="bottomRight">
          <template #content>
            <div class="status-popover-list">
              <div v-for="notice in statusNotices" :key="notice.key" class="status-popover-row" :class="`tone-${notice.severity}`">
                <CloseCircleFilled v-if="notice.severity === 'error'" class="status-icon" aria-hidden="true" />
                <ExclamationCircleFilled v-else-if="notice.severity === 'warning'" class="status-icon" aria-hidden="true" />
                <InfoCircleFilled v-else class="status-icon" aria-hidden="true" />
                <span class="status-popover-text">{{ notice.text }}</span>
                <a-button
                  v-if="notice.actionLabel && notice.onAction"
                  size="small"
                  :loading="notice.actionLoading"
                  @click="notice.onAction()"
                >{{ notice.actionLabel }}</a-button>
              </div>
            </div>
          </template>
          <button type="button" class="status-more-chip num">另有 {{ statusNotices.length - 1 }} 条</button>
        </a-popover>
      </div>
      <QaConversation concise :outgoing="outgoing" :active-task-id="wb.task.value?.id" :scenario-enabled="scenarioEnabled" :view="{ detail: wb.detail.value, busy: wb.busy.value || wb.resumingBuild.value, loading: wb.loading.value, statusText: wb.resumingBuild.value ? '已补齐本体，正在按原口径重新查询…' : '' }" :operation-read-only="wb.detail.value?.conversationReadOnly === true" :operation-blocked-reason="wb.detail.value?.operationBlockedReason" :applied="applied" :tips="[]" :action-runs="actionRuns" :action-issues="actionIssues" :action-busy="actionBusy || wb.busy.value" @suggest="forwardSuggest" @scenario="addTurnScenario" @refresh-action="forwardAction('refresh-action', $event)" @query-action="forwardAction('query-action', $event)" @restore-local-effects="forwardAction('restore-local-effects', $event)" @apply="forwardApply" @submit="wb.submit($event)" @followup="sendQuick" @draft="wb.draft.value = $event" @reload="wb.loadDetail()" @correct="onCorrectStep">
        <template #empty>
          <QaEmptyGuide
            v-if="!wb.loading.value && !wb.legacyId.value && !wb.task.value"
            :disabled="wb.busy.value || queued.submitting.value || !!wb.pending.value || !!queued.uncertain.value"
            :readonly="!wb.available.value || wb.readonly.value"
            @pick="sendQuick"
            @focus-input="composerInput?.focus()"
          />
        </template>
        <div v-if="wb.pending.value && !wb.busy.value" class="unified-pending"><p v-if="wb.pending.value.body" class="preserve-text">原消息：{{ wb.pending.value.body.message }}</p><p class="t-12 c-2">原请求编号：{{ wb.pending.value.id }}。本页不会自动重复发送。</p><a-space wrap><a-button :disabled="wb.busy.value" @click="wb.recover">查询原请求</a-button><a-button v-if="wb.pending.value.notaccepted && wb.pending.value.body" :disabled="wb.busy.value || !wb.canRetry.value" @click="wb.retryPending">重试原请求</a-button><a-button v-if="wb.pending.value.notaccepted" :disabled="wb.busy.value" @click="wb.releaseUnaccepted">放弃未接收的请求</a-button></a-space></div>
        <template v-if="wb.task.value && !taskAnchor && (!wb.detail.value || $route.query.task===wb.task.value.id)">
          <div v-if="!wb.detail.value" class="qa-u legacy-question"><span class="qa-bubble">{{ wb.task.value.goal }}</span></div>
          <QaGoalReply v-bind="goalFeed" :task="wb.task.value" :disabled="taskDisabled" :paused="wb.paused.value" @update="wb.loadDetail(true)" @details="inspectTask($event.id)" @edit="requestAdjustment" @scope="scopeOpen=true" @choose="wb.chooseCandidate($event)" @supplement="wb.submit($event)" @control="wb.taskAction($event)" />
        </template>
        <template #after-turn="{ turn }"><QaGoalReply v-if="wb.task.value && taskAnchor === turn.id" v-bind="goalFeed" :task="wb.task.value" :disabled="taskDisabled" :paused="wb.paused.value" @update="wb.loadDetail(true)" @details="inspectTask($event.id)" @edit="requestAdjustment" @scope="scopeOpen=true" @choose="wb.chooseCandidate($event)" @supplement="wb.submit($event)" @control="wb.taskAction($event)" /></template>
      </QaConversation>
      <QaBackgroundTasksDock
        :tasks="linkedTasks"
        :foreground-task-id="foregroundTaskId"
        :recent-completed-ids="recentCompletedIds"
        :busy-id="bgBusyId"
        :disabled="wb.readonly.value || wb.busy.value"
        :paused="wb.paused.value"
        @inspect="inspectTask"
        @control="controlBackgroundTask"
        @dismiss="dismissCompleted"
      />
      <AssistantQueue hide-running :items="queued.items.value" :error="queued.error.value" :uncertain="!!queued.uncertain.value" :disabled="wb.readonly.value" :more="!!queued.nextBefore.value" @change="queued.change" @updated="queued.refresh()" @recover="queued.recover" @retry="queued.retry(wb.draft.value, wb.goalMode.value)" @more="queued.refresh(true)" />
      <QaComposer ref="composerInput" v-model:scope="scope" v-model:caliber="caliber" :control="composer" :pending-correction="pendingCorrection" :stoppable="stoppable" @update:draft="wb.draft.value = $event" @submit="sendMessage" @cancel="adjusting = false" @clear-correction="pendingCorrection = null" @stop="stopActive">
        <template #controls>
          <div class="composer-options">
            <a-tooltip title="发送时生效，须模型支持">
              <label class="thinking-option">
                <a-switch size="small" aria-label="深度思考" aria-description="发送时生效，须模型支持"
                  :checked="wb.thinkingEnabled.value" :disabled="composer.disabled" @change="wb.selectThinking($event === true)" />
                <span>深度思考</span>
              </label>
            </a-tooltip>
            <a-dropdown v-if="wb.runtimeEnabled.value" v-model:open="modeMenuOpen" :trigger="['click']" :disabled="wb.busy.value || !!wb.pending.value">
              <a-tooltip :title="modeMenuOpen ? '' : (wb.goalMode.value === 'auto' ? '授权范围内自动执行并反馈结果' : '查询直接回答，写入前交你审批')">
                <a-button type="text" class="chat-mode" :class="wb.goalMode.value === 'auto' ? 'mode-auto' : 'mode-plan'" :disabled="wb.busy.value || !!wb.pending.value" :aria-label="`执行方式，当前${goalModeLabel(wb.goalMode.value)}`" @keydown.esc="modeMenuOpen = false"><AuditOutlined v-if="wb.goalMode.value==='plan'" /><ThunderboltOutlined v-else />{{ goalModeLabel(wb.goalMode.value) }}<DownOutlined class="mode-chevron" /></a-button>
              </a-tooltip>
              <template #overlay><a-menu class="chat-mode-menu" :selected-keys="[wb.goalMode.value]" @keydown.esc="modeMenuOpen = false">
                <a-menu-item key="plan" @click="wb.selectGoalMode('plan'); modeMenuOpen = false"><strong>审批模式</strong><span>查询、计算直接处理，修改前交给你审批</span></a-menu-item>
                <a-menu-item key="auto" @click="wb.selectGoalMode('auto'); modeMenuOpen = false"><strong>自动模式</strong><span>在授权范围内自动执行并反馈结果</span></a-menu-item>
              </a-menu></template>
            </a-dropdown>
          </div>
        </template>
      </QaComposer>
    </section>
  </div>
  <InstanceGraphLauncher :key="selected" ref="graphLauncher" :seeds="graphSeeds" :show-button="false" />
  <ScenarioDrawer v-if="scenarioEnabled && scenarioPath" :initial-id="scenarioPath === 'new' ? undefined : scenarioPath"
    :source="scenarioSource" :disabled="wb.readonly.value" @select="setScenario" @close="closeScenario" />
  <QaScopeDialog v-if="wb.task.value?.goalRuntime" v-model:open="scopeOpen" :task="wb.task.value" :disabled="taskDisabled" @update="wb.loadDetail(true)" />
  <a-drawer :open="detailsOpen" :title="linkedTasks.length > 1 ? '会话任务' : '执行详情'" :width="compact ? '100%' : 'min(760px, 88vw)'" @close="closeDetails">
    <nav v-if="linkedTasks.length > 1" class="conversation-tasks" aria-label="切换任务">
      <button v-for="item in linkedTasks" :key="item.id" type="button"
        :aria-current="drawerTask?.id === item.id ? 'true' : undefined" :title="item.goal"
        :disabled="wb.busy.value || !!wb.pending.value" @click="inspectTask(item.id)">
        <span>{{ item.goal }}</span><small>{{ goalPhases[item.phase || item.state] || item.state }} · {{ item.id.slice(-8) }}<time :datetime="item.updatedAt" title="最近更新">{{ formatDateTime(item.updatedAt) }}</time></small>
      </button>
    </nav>
    <p v-if="wb.detailError.value" role="alert">{{ wb.detailError.value }}</p>
    <a-spin v-else-if="(wb.loading.value || inspectedLoading) && !drawerTask" />
    <GoalDetail v-if="drawerTask?.goalRuntime" :task="drawerTask" :disabled="taskDisabled" @update="handleDrawerUpdate" @edit="$router.push({name:'business-goals',query:{ontology:$route.query.ontology,task:drawerTask.id}})" />
    <QaInlineTask v-else-if="drawerTask" :task="drawerTask" :submitted-message-ids="wb.detail.value?.acceptedMessageIds" :disabled="taskDisabled || wb.loading.value || wb.uncertainAction.value===drawerTask.id" :paused="wb.paused.value" @choose="wb.chooseCandidate($event)" @confirm="wb.taskAction('confirm',$event)" @query="wb.taskAction('query')" @control="wb.taskAction($event)" />
  </a-drawer>
  <a-drawer :open="compact && expanded" title="历史记录" width="320" :body-style="{ display: 'flex', flexDirection: 'column', minHeight: 0 }" @close="closeHistory" @after-open-change="afterHistoryChange"><QaUnifiedHistory v-bind="historyProps" :active="compact && expanded" @select="select" @rename="wb.requestRename" @delete="wb.requestDelete" @create="select()" @page="wb.page.value = $event" @resize="wb.pageSize.value = $event" @refresh="wb.loadHistory" /></a-drawer>
  <a-modal :open="!!wb.renameTarget.value" title="重命名会话" ok-text="保存" cancel-text="取消" :confirm-loading="wb.renaming.value" :closable="!wb.renaming.value" :mask-closable="!wb.renaming.value" :keyboard="!wb.renaming.value" :cancel-button-props="{ disabled: wb.renaming.value }" :ok-button-props="{ disabled: !wb.renameTitle.value.trim() }" @ok="wb.renameHistory" @cancel="wb.renameTarget.value = null">
    <a-input v-model:value="wb.renameTitle.value" aria-label="会话名称" :maxlength="60" :disabled="wb.renaming.value" @press-enter="wb.renameHistory" />
    <a-alert v-if="wb.renameError.value" type="error" :message="wb.renameError.value" show-icon />
  </a-modal>
  <a-modal :open="!!wb.deleteTarget.value" title="删除这条历史记录？" ok-text="删除" cancel-text="取消" :confirm-loading="wb.deleting.value" :ok-button-props="{ danger: true }" :cancel-button-props="{ disabled: wb.deleting.value }" :closable="!wb.deleting.value" :mask-closable="!wb.deleting.value" :keyboard="!wb.deleting.value" @ok="wb.deleteHistory" @cancel="wb.deleteTarget.value = null">
    <p class="preserve-text">{{ wb.deleteTarget.value?.title }}</p>
    <p>{{ wb.deleteTarget.value?.kind === 'session' ? '会话内容删除后不可恢复。' : '该任务将从历史列表中移除。' }}后台任务仍可能继续运行，已发出的操作请按原运行记录核对。</p>
    <a-alert v-if="wb.deleteError.value" type="error" :message="wb.deleteError.value" show-icon />
  </a-modal>
</template>
<style scoped>
.unified-workbench { display: flex; flex: 1; min-width: 0; min-height: 0; overflow: hidden; border: var(--card-border, 1px solid var(--line-subtle, var(--g5))); border-radius: var(--radius-panel, 12px); box-shadow: var(--card-shadow); background: var(--surface-panel, var(--g1)); }
.unified-sidebar { display: flex; flex-direction: column; width: 252px; flex: none; min-height: 0; padding: 12px; border-right: 1px solid var(--divider-subtle, var(--g5)); background: var(--surface-subtle, var(--g2)); }
.unified-main { display: flex; flex-direction: column; flex: 1; min-width: 0; min-height: 0; overflow: hidden; background: var(--surface-panel, var(--g1)); }
.unified-toolbar { display: flex; flex: none; align-items: center; justify-content: space-between; gap: 12px; min-height: 48px; padding: 8px 16px; border-bottom: 1px solid var(--divider-subtle, var(--g5)); }
.toolbar-left { display: flex; align-items: center; gap: 8px; min-width: 0; flex: 1; }
.toolbar-title { min-width: 0; margin-left: 4px; color: var(--text-1); font-size: var(--font-body, 14px); font-weight: 500; line-height: 22px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.toolbar-icon { display: inline-grid; place-items: center; width: 32px; height: 32px; flex: none; padding: 0; color: var(--text-3); border-radius: 8px; }
.toolbar-icon:hover:not(:disabled) { color: var(--text-1); background: var(--soft-chip-bg); }
.toolbar-new, .toolbar-text-btn { display: inline-flex; align-items: center; gap: 8px; height: 32px; padding: 0 12px; flex: none; border-radius: 8px; color: var(--text-2); font-size: var(--font-secondary, 13px); font-weight: 400; }
.toolbar-new :deep(.anticon + span) { margin-inline-start: 0; }
.toolbar-new:hover:not(:disabled), .toolbar-text-btn:hover:not(:disabled) { color: var(--text-1); background: var(--soft-chip-bg); }
.toolbar-actions { display: flex; align-items: center; gap: 4px; flex: none; margin-left: auto; }
.unified-main :deep(.qa-conv) { padding: 24px max(28px, calc((100% - 760px) / 2)) 28px; scroll-padding-bottom: 24px; overscroll-behavior: contain; }
.unified-main :deep(.qa-conv > :first-child) { margin-top: 0; }
.unified-main :deep(.qa-conv > .unified-empty) { margin: auto 0; }
.unified-main :deep(.assistant-queue) { padding: 0 max(28px, calc((100% - 760px) / 2)) 8px; }
.unified-main :deep(.qa-composer) { padding: 8px max(28px, calc((100% - 760px) / 2)) 20px; background: var(--surface-panel, var(--g1)); border: 0; }
.unified-main :deep(.qa-cp-input) { background: var(--composer-bg); border: 1px solid var(--composer-border); border-radius: 16px; padding: 12px 16px; box-shadow: var(--composer-shadow); transition: border-color 0.16s ease, box-shadow 0.16s ease, background-color 0.16s ease; }
.unified-main :deep(.qa-cp-input:focus-within) { border-color: var(--brand); outline: none; box-shadow: var(--composer-focus-shadow); }
.unified-main :deep(.qa-cp-input textarea) { min-height: 36px; font-size: var(--font-body, 14px); line-height: 24px; font-weight: 400; color: var(--text-1); background: transparent; }
.unified-main :deep(.qa-cp-bar) { margin-top: 8px; min-height: 32px; }
.unified-main :deep(.qa-cp-send) { display: inline-grid; place-items: center; width: 34px; height: 34px; padding: 0; border-radius: 10px; box-shadow: var(--send-shadow); transition: background-color 0.15s ease, color 0.15s ease, box-shadow 0.15s ease; }
.unified-main :deep(.qa-cp-send:disabled) { background: var(--soft-chip-bg); border-color: var(--divider-subtle); color: var(--text-3); box-shadow: none; cursor: not-allowed; }
.unified-main :deep(.qa-cp-send .anticon) { margin: 0; font-size: 14px; }
.unified-main :deep(.qa-b) { align-items: flex-start; flex-wrap: wrap; gap: 12px; margin: 0 0 12px; padding: 4px 0; border: 0; border-radius: 0; background: transparent; }
.unified-main :deep(.qa-b-txt) { min-width: 0; padding-top: 2px; color: var(--text-1); font-size: var(--font-body, 14px); line-height: 1.75; font-weight: 400; }
.unified-main :deep(.qa-b-av) { display: inline-flex; align-items: center; justify-content: center; width: 28px; height: 28px; flex: none; margin-top: 1px; border-radius: 8px; background: var(--brand-chip-bg); border: 1px solid var(--brand-border-soft); color: var(--brand-chip-text); font-size: 14px; }
.unified-main :deep(.qa-answer-source) { display: inline-block; max-width: 100%; margin-top: 8px; padding: 4px 8px; border-radius: 6px; background: var(--soft-chip-bg); border: 1px solid var(--divider-subtle); color: var(--text-3); font-size: var(--font-caption, 12px); line-height: 18px; font-weight: 400; overflow-wrap: anywhere; }
.unified-main :deep(.qa-bubble) { display: block; min-width: 0; max-width: min(82%, 580px); padding: 12px 16px; background: var(--brand-bg); border: 1px solid var(--bubble-border); box-shadow: var(--bubble-shadow); color: var(--text-1); font-size: var(--font-body, 14px); font-weight: 400; line-height: 1.65; border-radius: 16px 16px 4px 16px; white-space: pre-wrap; overflow-wrap: anywhere; }
.unified-main :deep(.qa-u) { display: flex; justify-content: flex-end; align-items: flex-start; margin: 24px 0 12px; }
.unified-main :deep(.qa-conv > .qa-u:first-child) { margin-top: 0; }
.unified-main :deep(.qa-me), .unified-main :deep(.qa-u-time) { display: none; }
.unified-main :deep(.qa-sys) { margin: 12px 0 16px; }
.unified-main :deep(.qa-sys::before), .unified-main :deep(.qa-sys::after) { display: none; }
.unified-main :deep(.qa-result) { margin: 0 0 12px 40px; }
.unified-main :deep(.qa-query-sources) { margin: 0 0 12px 40px; }
.unified-main :deep(.qa-turn-footer) { margin: 0 0 16px 40px; }
.unified-main :deep(.qa-page-action) { margin: 0 0 12px 40px; }
.unified-main :deep(.qa-alerts) { margin: 4px 0 8px 40px; }
.unified-main :deep(.qa-definition-evidence) { margin: 4px 0 16px 40px; font-size: var(--fs-12); color: var(--text-3); }
.unified-main :deep(.qa-turn-trace) { margin: 0 0 8px 40px; }
.unified-status-bar { display: flex; flex: none; align-items: center; gap: 8px; min-height: 36px; padding: 4px 16px; border-bottom: 1px solid var(--divider-subtle, var(--g5)); background: var(--surface-subtle, var(--g2)); font-size: var(--font-caption, 12px); color: var(--text-2); }
.unified-status-bar.tone-error { background: var(--error-chip-bg); border-bottom-color: var(--error-border); color: var(--error); }
.unified-status-bar.tone-warning { background: var(--warning-chip-bg); border-bottom-color: var(--warning-border); color: var(--warning); }
.unified-status-bar.tone-info { background: var(--brand-chip-bg); border-bottom-color: var(--brand-border-soft); color: var(--brand-chip-text, var(--brand)); }
.status-icon { flex: none; font-size: 13px; }
.status-text { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.status-action-btn { flex: none; height: 24px; padding: 0 6px; font-size: var(--font-caption, 12px); }
.status-more-chip { flex: none; padding: 1px 8px; border-radius: 999px; border: 1px solid currentColor; background: transparent; color: inherit; font: inherit; font-size: var(--font-caption, 12px); line-height: 18px; cursor: pointer; opacity: 0.9; }
.status-more-chip:hover { opacity: 1; }
.composer-options { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px; }
.thinking-option { display: inline-flex; align-items: center; gap: 6px; min-height: 32px; font-size: var(--fs-12); color: var(--text-2); cursor: pointer; }
.chat-mode { display: inline-flex; align-items: center; gap: 6px; padding: 0 12px; height: 30px; border-radius: 999px; font-size: var(--fs-12); font-weight: 500; transition: background-color 0.15s ease, color 0.15s ease, border-color 0.15s ease; }
.chat-mode.mode-plan { background: var(--brand-chip-bg); border: 1px solid var(--brand-border-soft); color: var(--brand-chip-text, var(--brand)); }
.chat-mode.mode-plan:hover:not(:disabled) { border-color: var(--brand); background: var(--brand-bg); }
.chat-mode.mode-auto { background: var(--warning-chip-bg); border: 1px solid var(--warning-border); color: var(--warning); }
.chat-mode.mode-auto:hover:not(:disabled) { border-color: var(--warning); }
.chat-mode :deep(.anticon + span) { margin-inline-start: 0; }
.mode-chevron { font-size: 10px; opacity: 0.78; }
.unified-pending { display: grid; gap: 12px; padding: 16px; border: 1px solid var(--warning); border-radius: 10px; background: var(--surface-subtle, var(--g2)); }
.unified-pending p { margin: 0; overflow-wrap: anywhere; }
.preserve-text { white-space: pre-wrap; }
.conversation-tasks { display: grid; max-height: 30vh; overflow: auto; margin-bottom: 16px; border-bottom: var(--border); }
.conversation-tasks button { display: flex; align-items: center; gap: 12px; min-width: 0; padding: 8px 10px; background: transparent; border: 0; color: var(--text-1); font: inherit; text-align: start; cursor: pointer; }
.conversation-tasks button[aria-current] { background: var(--brand-bg); color: var(--brand-text); }
.conversation-tasks button:hover { background: var(--surface-subtle); }
.conversation-tasks span { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.conversation-tasks small { color: var(--text-3); font-variant-numeric: tabular-nums; }
.conversation-tasks time { display: block; }
@media (max-width: 1100px) { .unified-sidebar { width: 232px; } .unified-toolbar { padding: 8px 12px; } }
@media (max-width: 700px) {
  .unified-workbench { border-radius: 8px; }
  .unified-main :deep(.qa-conv) { padding: 16px 16px 20px; }
  .unified-main :deep(.assistant-queue) { padding: 0 12px 8px; }
  .unified-main :deep(.qa-composer) { padding: 8px 12px 16px; }
  .unified-main :deep(.qa-result),
  .unified-main :deep(.qa-query-sources),
  .unified-main :deep(.qa-turn-footer),
  .unified-main :deep(.qa-page-action),
  .unified-main :deep(.qa-alerts),
  .unified-main :deep(.qa-definition-evidence),
  .unified-main :deep(.qa-turn-trace) { margin-left: 0; }
  .unified-toolbar { min-height: 44px; padding: 4px 12px; gap: 8px; }
}
</style>
<style>
.status-popover-list { display: flex; flex-direction: column; gap: 8px; max-width: min(440px, 84vw); }
.status-popover-row { display: flex; align-items: center; gap: 8px; font-size: var(--font-caption, 12px); color: var(--text-1); }
.status-popover-row.tone-error .status-icon { color: var(--error); }
.status-popover-row.tone-warning .status-icon { color: var(--warning); }
.status-popover-row.tone-info .status-icon { color: var(--brand-chip-text, var(--brand)); }
.status-popover-text { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.chat-mode-menu { min-width: 296px; padding: 8px; border-radius: 10px; }
.chat-mode-menu .ant-dropdown-menu-item { padding: 8px 12px; border-radius: 8px; }
.chat-mode-menu strong, .chat-mode-menu span.ant-dropdown-menu-title-content > span { display: block; }
.chat-mode-menu strong { font-size: var(--fs-14); font-weight: 500; line-height: 22px; }
.chat-mode-menu span.ant-dropdown-menu-title-content > span { color: var(--text-3); font-size: var(--fs-12); line-height: 18px; }
.chat-options .ant-btn { border: 0; background: transparent; padding: 0; box-shadow: none; height: auto; font-size: var(--fs-14); }
</style>
