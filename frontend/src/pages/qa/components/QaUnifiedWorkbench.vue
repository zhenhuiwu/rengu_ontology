<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import type { QaActionRun, QaActionSuggest, QaSessionDetail } from '@/api/qa';
import type { WorkbenchHistoryItem } from '@/api/workbench';
import { useUnifiedWorkbench } from '../useUnifiedWorkbench';
import QaConversation from './QaConversation.vue';
import QaComposer from './QaComposer.vue';
import QaUnifiedHistory from './QaUnifiedHistory.vue';
import QaInlineTask from './QaInlineTask.vue';
import GoalDetail from './GoalDetail.vue';
import QaGoalReply from './QaGoalReply.vue';
import QaScopeDialog from './QaScopeDialog.vue';
import QaQualityGoals from './QaQualityGoals.vue';
import { HistoryOutlined, MoreOutlined, PlusOutlined, DownOutlined, AuditOutlined, ThunderboltOutlined, ReloadOutlined } from '@ant-design/icons-vue';
import { goalModeLabel } from '../goalPresentation';
import { useAssistantQueue } from '@/composables/useAssistantQueue';
import AssistantQueue from '@/components/AssistantQueue.vue';
import Disclosure from '@/components/Disclosure.vue';
import { useRoute, useRouter } from 'vue-router';

const props = defineProps<{ applied: boolean; actionRuns: Record<string, QaActionRun>; actionIssues: Record<string, string>; actionBusy: boolean }>();
const emit = defineEmits<{ session: [value: QaSessionDetail]; suggest: [action?: QaActionSuggest, turnId?: string]; 'refresh-action': [id: string]; 'query-action': [id: string]; 'restore-local-effects': [id: string]; apply: [id?: string] }>();
const wb = useUnifiedWorkbench();
const route = useRoute(), router = useRouter();
const queued = useAssistantQueue('qa', wb.sessionId,
  computed(() => wb.available.value && !wb.readonly.value && !wb.legacyId.value && !wb.pending.value),
  async item => {
    if (wb.draft.value.trim() === item.message) wb.draft.value = '';
    if (item.conversationId !== wb.sessionId.value) await router.replace({ query: { ...route.query, session: item.conversationId, task: undefined } });
    else await wb.loadDetail(true);
    void wb.loadHistory();
  }, async () => { if (!wb.busy.value) { await wb.loadDetail(true); void wb.loadHistory(); } });
defineExpose({ refresh: () => wb.loadDetail(true) });
const scope = ref(''), caliber = ref('');
const expanded = ref(true), compact = ref(false), historyTrigger = ref<{ focus: () => void }>();
const detailsOpen = ref(false);
const scopeOpen = ref(false);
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
const taskAnchor = computed(() => wb.task.value ? wb.detail.value?.turns.filter(turn => turn.taskReference === wb.task.value?.id).slice(-1)[0]?.id : undefined);
async function select(item?: WorkbenchHistoryItem) { await wb.select(item); if (compact.value) closeHistory(); }
const historyProps = computed(() => ({ rows: wb.rows.value.map(row => row.kind+':'+row.id===selected.value && wb.task.value?.goalRuntime?.phase==='plan_ready'
    ? { ...row, state:'waiting_confirmation' as const } : row), selected: selected.value, loading: wb.historyLoading.value,
  disabled: wb.busy.value || !!wb.pending.value || wb.deleting.value || wb.renaming.value, canDelete: wb.canDelete.value,
  total: wb.total.value, page: wb.page.value }));
const answeringCurrent = computed(() => wb.task.value?.state === 'waiting_input' && (
  wb.task.value.goalRuntime?.phase === 'clarifying' || !!wb.task.value.question));
const directMessage = computed(() => adjusting.value || !!wb.legacyId.value || answeringCurrent.value);
const composer = computed(() => ({ draft: wb.draft.value, busy: directMessage.value ? wb.busy.value : queued.submitting.value,
  disabled: !wb.available.value || wb.readonly.value, blocked: directMessage.value ? !wb.canSend.value : !!queued.uncertain.value || !!wb.pending.value,
  placeholder: adjusting.value ? '说明你希望怎样调整，我会重新准备待审批的操作…' : answeringCurrent.value ? '补充当前任务所需信息…' : queued.active.value ? '继续发送，当前事项结束后自动处理…' : undefined,
  hint: !wb.busy.value && wb.pending.value ? '请先核对原请求，避免重复发送' : undefined }));
function sendMessage() {
  if (directMessage.value) return wb.submit(undefined, false, answeringCurrent.value ? wb.task.value?.question?.id : undefined);
  return queued.enqueue(wb.draft.value, wb.goalMode.value);
}
const taskDisabled = computed(() => wb.busy.value || wb.readonly.value || !!wb.pending.value);
watch(() => [selected.value, wb.available.value], () => { detailsOpen.value = false; scopeOpen.value = false; adjusting.value = false; });
watch(wb.busy, value => { if (value) adjusting.value = false; });
</script>
<template>
  <div class="unified-workbench">
    <aside v-if="expanded && !compact" class="unified-sidebar" aria-label="历史记录"><QaUnifiedHistory v-bind="historyProps" @select="select" @rename="wb.requestRename" @delete="wb.requestDelete" @create="select()" @page="wb.page.value = $event" @refresh="wb.loadHistory" /></aside>
    <section class="unified-main" :aria-label="title" :aria-busy="wb.loading.value">
      <header class="unified-toolbar">
        <a-button ref="historyTrigger" type="text" class="toolbar-icon" :aria-label="expanded && !compact ? '收起历史记录' : '打开历史记录'" :aria-expanded="expanded" @click="toggleHistory"><HistoryOutlined /></a-button>
        <div class="toolbar-actions">
        <a-button v-if="!expanded || compact" type="text" class="toolbar-icon" aria-label="新对话" :disabled="wb.busy.value || !!wb.pending.value" @click="select()"><PlusOutlined /></a-button>
        <a-dropdown :trigger="['click']" placement="bottomRight">
          <a-button type="text" class="toolbar-icon" aria-label="更多选项"><MoreOutlined /></a-button>
          <template #overlay><a-menu class="chat-options">
            <a-menu-item key="refresh" :disabled="wb.busy.value || !wb.sessionId.value && !wb.legacyId.value" @click="wb.loadDetail()"><ReloadOutlined /> 刷新对话</a-menu-item>
            <a-menu-item v-if="wb.task.value" key="details" @click="detailsOpen=true">执行详情</a-menu-item>
            <a-menu-divider />
            <a-menu-item key="goals" @click="$router.push({name:'business-goals',query:{ontology:$route.query.ontology}})">目标与自动触发</a-menu-item>
            <a-menu-item key="quality"><QaQualityGoals :disabled="!wb.available.value || wb.readonly.value || wb.busy.value || !!wb.pending.value" :paused="wb.paused.value" @created="wb.loadHistory" /></a-menu-item>
          </a-menu></template>
        </a-dropdown>
        </div>
      </header>
      <QaConversation concise :active-task-id="wb.task.value?.id" :view="{ detail: wb.detail.value, busy: wb.busy.value, loading: wb.loading.value }" :operation-read-only="wb.detail.value?.conversationReadOnly === true" :operation-blocked-reason="wb.detail.value?.operationBlockedReason" :applied="applied" :tips="[]" :action-runs="actionRuns" :action-issues="actionIssues" :action-busy="actionBusy || wb.busy.value" @suggest="forwardSuggest" @refresh-action="forwardAction('refresh-action', $event)" @query-action="forwardAction('query-action', $event)" @restore-local-effects="forwardAction('restore-local-effects', $event)" @apply="forwardApply" @submit="wb.submit($event)" @draft="wb.draft.value = $event" @reload="wb.loadDetail()">
        <a-alert v-if="!wb.available.value || wb.readonly.value" type="info" message="当前为只读查看" description="请在已加载的当前本体中使用本人会话发送消息；历史与预览不会提交新问题或操作。" show-icon />
        <a-alert v-if="wb.workspaceStateError.value" type="warning" :message="wb.workspaceStateError.value" show-icon><template #action><a-button size="small" @click="wb.refreshWorkspaceState">重新同步</a-button></template></a-alert>
        <a-alert v-if="!wb.taskAvailability.value.ready" type="warning" :message="wb.taskAvailability.value.message || '任务存储尚未就绪，普通问答仍可使用。'" show-icon><template #action><a-button size="small" :loading="wb.historyLoading.value" @click="wb.loadHistory">重新检测</a-button></template></a-alert>
        <a-alert v-if="wb.error.value" type="error" :message="wb.error.value" show-icon />
        <a-alert v-if="wb.historyError.value" type="error" :message="wb.historyError.value" show-icon><template #action><a-button size="small" :loading="wb.historyLoading.value" @click="wb.loadHistory">重新读取历史</a-button></template></a-alert>
        <a-alert v-if="wb.detailError.value" type="error" :message="wb.detailError.value" show-icon><template #action><a-button size="small" :loading="wb.loading.value" @click="wb.loadDetail()">重新读取会话</a-button></template></a-alert>
        <div v-if="wb.pending.value && !wb.busy.value" class="unified-pending"><p v-if="wb.pending.value.body" class="preserve-text">原消息：{{ wb.pending.value.body.message }}</p><p class="t-12 c-2">原请求编号：{{ wb.pending.value.id }}。本页不会自动重复发送。</p><a-space wrap><a-button :disabled="wb.busy.value" @click="wb.recover">查询原请求</a-button><a-button v-if="wb.pending.value.notaccepted && wb.pending.value.body" :disabled="wb.busy.value || !wb.canRetry.value" @click="wb.retryPending">重试原请求</a-button><a-button v-if="wb.pending.value.notaccepted" :disabled="wb.busy.value" @click="wb.releaseUnaccepted">放弃未接收的请求</a-button></a-space></div>
        <Disclosure v-if="(wb.detail.value?.linkedTasks.length ?? 0) > 1" class="unified-linked" title="查看此前事项"><p v-for="item in wb.detail.value?.linkedTasks" :key="item.id"><a-button type="link" :disabled="wb.busy.value || !!wb.pending.value" @click="wb.selectTask(item.id)">{{ item.goal }}</a-button></p></Disclosure>
        <template v-if="wb.task.value && !taskAnchor && (!wb.detail.value || $route.query.task===wb.task.value.id)">
          <div v-if="!wb.detail.value" class="qa-u legacy-question"><span class="qa-bubble">{{ wb.task.value.goal }}</span></div>
          <QaGoalReply :task="wb.task.value" :disabled="taskDisabled" :paused="wb.paused.value" @update="wb.loadDetail(true)" @details="detailsOpen=true" @edit="requestAdjustment" @scope="scopeOpen=true" @choose="wb.chooseCandidate($event)" @supplement="wb.submit($event)" @control="wb.taskAction($event)" />
        </template>
        <template #after-turn="{ turn }"><QaGoalReply v-if="wb.task.value && taskAnchor === turn.id" :task="wb.task.value" :disabled="taskDisabled" :paused="wb.paused.value" @update="wb.loadDetail(true)" @details="detailsOpen=true" @edit="requestAdjustment" @scope="scopeOpen=true" @choose="wb.chooseCandidate($event)" @supplement="wb.submit($event)" @control="wb.taskAction($event)" /></template>
      </QaConversation>
      <AssistantQueue :items="queued.items.value" :error="queued.error.value" :uncertain="!!queued.uncertain.value" :disabled="wb.readonly.value" :more="!!queued.nextBefore.value" @change="queued.change" @updated="queued.refresh()" @recover="queued.recover" @retry="queued.retry(wb.draft.value, wb.goalMode.value)" @more="queued.refresh(true)" />
      <QaComposer ref="composerInput" v-model:scope="scope" v-model:caliber="caliber" :control="composer" @update:draft="wb.draft.value = $event" @submit="sendMessage">
        <template #controls><a-dropdown v-if="wb.runtimeEnabled.value" :trigger="['click']" :disabled="wb.busy.value || !!wb.pending.value">
          <a-button type="text" class="chat-mode" :disabled="wb.busy.value || !!wb.pending.value" :aria-label="`执行方式，当前${goalModeLabel(wb.goalMode.value)}`"><AuditOutlined v-if="wb.goalMode.value==='plan'" /><ThunderboltOutlined v-else />{{ goalModeLabel(wb.goalMode.value) }}<DownOutlined class="mode-chevron" /></a-button>
          <template #overlay><a-menu class="chat-mode-menu" :selected-keys="[wb.goalMode.value]">
            <a-menu-item key="plan" @click="wb.selectGoalMode('plan')"><strong>审批模式</strong><span>查询、计算直接处理，修改前交给你审批</span></a-menu-item>
            <a-menu-item key="auto" @click="wb.selectGoalMode('auto')"><strong>自动模式</strong><span>在授权范围内自动执行并反馈结果</span></a-menu-item>
          </a-menu></template>
        </a-dropdown></template>
      </QaComposer>
    </section>
  </div>
  <QaScopeDialog v-if="wb.task.value?.goalRuntime" v-model:open="scopeOpen" :task="wb.task.value" :disabled="taskDisabled" @update="wb.loadDetail(true)" />
  <a-drawer :open="detailsOpen" title="执行详情" :width="compact ? '100%' : 'min(760px, 88vw)'" @close="detailsOpen=false">
    <GoalDetail v-if="wb.task.value?.goalRuntime" :task="wb.task.value" :disabled="taskDisabled" @update="wb.loadDetail(true)" @edit="$router.push({name:'business-goals',query:{ontology:$route.query.ontology,task:wb.task.value.id}})" />
    <QaInlineTask v-else-if="wb.task.value" :task="wb.task.value" :submitted-message-ids="wb.detail.value?.acceptedMessageIds" :disabled="taskDisabled || wb.loading.value || wb.uncertainAction.value===wb.task.value.id" :paused="wb.paused.value" @choose="wb.chooseCandidate($event)" @confirm="wb.taskAction('confirm',$event)" @query="wb.taskAction('query')" @control="wb.taskAction($event)" />
  </a-drawer>
  <a-drawer :open="compact && expanded" title="历史记录" width="320" :body-style="{ display: 'flex', flexDirection: 'column', minHeight: 0 }" @close="closeHistory" @after-open-change="afterHistoryChange"><QaUnifiedHistory v-bind="historyProps" @select="select" @rename="wb.requestRename" @delete="wb.requestDelete" @create="select()" @page="wb.page.value = $event" @refresh="wb.loadHistory" /></a-drawer>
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
.unified-workbench { display: flex; flex: 1; min-width: 0; min-height: 0; overflow: hidden; border: 1px solid var(--line-subtle, var(--g5)); border-radius: var(--radius-panel, 8px); background: var(--surface-panel, var(--g1)); }
.unified-sidebar { display: flex; flex-direction: column; width: 236px; flex: none; min-height: 0; padding: 14px 10px 10px; border-right: 1px solid var(--line-subtle, var(--g5)); background: var(--surface-subtle, var(--g2)); }
.unified-main { display: flex; flex-direction: column; flex: 1; min-width: 0; min-height: 0; overflow: hidden; background: var(--surface-panel, var(--g1)); }
.unified-toolbar { display: flex; flex: none; align-items: center; gap: 8px; min-height: 44px; padding: 6px 16px; }
.toolbar-icon { display: inline-grid; place-items: center; width: 30px; height: 30px; flex: none; color: var(--text-3); border-radius: 6px; }
.toolbar-actions { display: flex; align-items: center; gap: 8px; margin-left: auto; }
.unified-main :deep(.qa-conv) { padding: 16px max(28px, calc((100% - 720px) / 2)) 22px; scroll-padding-bottom: 22px; overscroll-behavior: contain; }
.unified-main :deep(.qa-composer) { padding: 10px max(28px, calc((100% - 720px) / 2)) 16px; background: var(--surface-panel, var(--g1)); border: 0; }
.unified-main :deep(.qa-cp-input) { background: var(--surface-panel, var(--g1)); border: 1px solid var(--line-strong, var(--g6)); border-radius: 10px; padding: 11px 13px 8px; box-shadow: none; }
.unified-main :deep(.qa-cp-input:focus-within) { border-color: var(--brand); outline: 1px solid var(--brand); }
.unified-main :deep(.qa-cp-input textarea) { min-height: 25px; font-size: var(--font-body, 13px); line-height: 22px; font-weight: 400; background: transparent; }
.unified-main :deep(.qa-cp-bar) { margin-top: 6px; flex-wrap: nowrap; min-height: 30px; }
.unified-main :deep(.qa-cp-send) { display: inline-grid; place-items: center; width: 30px; height: 30px; padding: 0; border-radius: 7px; }
.unified-main :deep(.qa-cp-send .anticon) { margin: 0; }
.unified-main :deep(.qa-b) { align-items: flex-start; flex-wrap: wrap; gap: 10px; margin: 0 0 20px; padding: 0; border: 0; border-radius: 0; background: transparent; }
.unified-main :deep(.qa-b-txt) { min-width: 0; font-size: var(--font-body, 13px); line-height: 1.7; font-weight: 400; }
.unified-main :deep(.qa-b-av) { margin-top: 6px; color: var(--brand); }
.unified-main :deep(.qa-bubble) { display: block; min-width: 0; max-width: min(86%, 600px); padding: 9px 13px; background: var(--surface-subtle, var(--g3)); color: var(--text-2); font-size: var(--font-body, 13px); font-weight: 400; line-height: 1.7; border-radius: 9px 9px 3px 9px; white-space: pre-wrap; overflow-wrap: anywhere; }
.unified-main :deep(.qa-u) { display: flex; justify-content: flex-end; align-items: flex-start; margin: 8px 0 24px; }
.unified-main :deep(.qa-me), .unified-main :deep(.qa-u-time) { display: none; }
.unified-main :deep(.qa-sys) { margin: 8px 0 20px; }
.unified-main :deep(.qa-sys::before), .unified-main :deep(.qa-sys::after) { display: none; }
.unified-main :deep(.qa-definition-evidence) { margin: -12px 0 24px 28px; font-size: var(--fs-12); color: var(--text-3); }
.chat-mode { display: inline-flex; align-items: center; gap: 7px; padding: 4px 8px; margin-left: -6px; height: 32px; border-radius: 7px; color: var(--text-2); font-size: var(--fs-12); }
.chat-mode :deep(.anticon + span) { margin-inline-start: 0; }
.mode-chevron { font-size: 10px; color: var(--text-3); }
.unified-pending { display: grid; gap: 12px; padding: 16px; border: 1px solid var(--warning); border-radius: 8px; }
.unified-pending p { margin: 0; overflow-wrap: anywhere; }
.preserve-text { white-space: pre-wrap; }
.unified-linked { margin: 12px 0 20px; color: var(--text-3); font-size: var(--fs-12); }
.unified-linked p { overflow-wrap: anywhere; }
@media (max-width: 1100px) { .unified-sidebar { width: 224px; }.unified-toolbar { padding: 10px 16px; } }
@media (max-width: 700px) { .unified-workbench { border-radius: 6px; }.unified-main :deep(.qa-conv) { padding: 12px 16px 20px; }.unified-main :deep(.qa-composer) { padding: 8px 10px 12px; }.unified-toolbar { min-height: 42px; padding: 5px 10px; gap: 6px; } }
</style>
<style>
.chat-mode-menu { min-width: 296px; padding: 6px; }
.chat-mode-menu .ant-dropdown-menu-item { padding: 10px 12px; }
.chat-mode-menu strong, .chat-mode-menu span.ant-dropdown-menu-title-content > span { display: block; }
.chat-mode-menu strong { font-size: var(--fs-14); font-weight: 500; line-height: 24px; }
.chat-mode-menu span.ant-dropdown-menu-title-content > span { color: var(--text-3); font-size: var(--fs-12); line-height: 20px; }
.chat-options .ant-btn { border: 0; background: transparent; padding: 0; box-shadow: none; height: auto; font-size: var(--fs-14); }
</style>
