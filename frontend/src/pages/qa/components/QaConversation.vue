<script setup lang="ts">
/** 对话区：页面里唯一的滚动区（.scroll-area）。内容不足时贴底显示 */
import { ref, computed, onMounted, onBeforeUnmount, nextTick, watch, type ComponentPublicInstance } from 'vue';
import { useRoute } from 'vue-router';
import { message } from 'ant-design-vue';
import { ruleEvents, runRule } from '@/api/qa';
import { currentApiContext } from '@/api/http';
import { LockOutlined, InboxOutlined, ClockCircleOutlined, ApartmentOutlined } from '@ant-design/icons-vue';
import { QA_DEMO_TURNS, QA_DEMO_CANNED } from '@/mock';
import { useReadonly } from '@/composables/useReadonly';
import { useQaSession, chartRequests } from '../useQaSession';
import { useAppStore } from '@/stores/app';
import { useAuthStore } from '@/stores/auth';
import { buildFromAnswer } from '@/api/autoOntologyPlans';
import QaAnswer from './QaAnswer.vue';
import QaStoreAnswer from './QaStoreAnswer.vue';
import QaDynamicSummary from './QaDynamicSummary.vue';
import QaResultView from './QaResultView.vue';
import QaQuerySources from './QaQuerySources.vue';
import QaConditionChecks from './QaConditionChecks.vue';
import QaReplyText from './QaReplyText.vue';
import ActionReviewPanel from '@/pages/ops/ActionReview.vue';
import type { QaDynamicAnswer, QaSessionDetail } from '@/api/qa';
import type { QaRealTurn, QaChainAnswer, QaClarifyAnswer, QaActionAnswer, QaAlertRef, QaActionSuggest, QaActionRun } from '@/api/qa';
import { actionDispatching, actionPhaseText, canQueryReceipt, localEffectsPending, localEffectsText } from '@/pages/ops/localEffects';
/** applied：越权那一轮已提交申请；tips：本会话中途修改范围/口径后插入的系统提示（追加在最新一轮之后） */
const props = defineProps<{ applied: boolean; tips: string[]; actionRuns: Record<string, QaActionRun>; actionIssues: Record<string, string>; actionBusy: boolean;
  view?: { detail: QaSessionDetail | null; busy: boolean; loading: boolean }; operationReadOnly?: boolean; operationBlockedReason?: string | null;
  concise?: boolean; activeTaskId?: string }>();
const emit = defineEmits<{ (e: 'suggest', action?: QaActionSuggest, turnId?: string): void; (e: 'refresh-action', turnId: string): void; (e: 'query-action', turnId: string): void; (e: 'restore-local-effects', turnId: string): void; (e: 'apply', turnId?: string): void; (e: 'submit', text: string): void; (e: 'draft', text: string): void; (e: 'reload'): void }>();
function nextEvidencePage(value:unknown): number | null { const next=(value as {answer?:{completeness?:{nextPage?:unknown}}})?.answer?.completeness?.nextPage; return typeof next==='number' ? next : null; }
const legacy = useQaSession();
const detail = computed(() => props.view ? props.view.detail : legacy.detail.value);
const activeId = computed(() => props.view ? detail.value?.id ?? '' : legacy.activeId.value);
const live = computed(() => !!props.view || legacy.live.value);
const isNew = computed(() => props.view ? false : legacy.isNew.value);
const activeTurns = computed(() => props.view ? [] : legacy.activeTurns.value);
const draft = computed({ get: () => props.view ? '' : legacy.draft.value, set: (value: string) => { if (props.view) emit('draft', value); else legacy.draft.value = value; } });
const sending = computed(() => props.view ? props.view.busy : legacy.sending.value);
const loading = computed(() => props.view ? props.view.loading : legacy.loading.value);
const creating = computed(() => !props.view && legacy.creating.value);
const updatingScope = computed(() => !props.view && legacy.updatingScope.value);
const needsSync = computed(() => !props.view && legacy.needsSync.value);
const detailError = computed(() => props.view ? '' : legacy.detailError.value);
const sendError = computed(() => props.view ? '' : legacy.sendError.value);
const pendingQuestion = computed(() => props.view ? '' : legacy.pendingQuestion.value);
const streamStatus = computed(() => props.view ? '正在理解与处理这条消息…' : legacy.streamStatus.value);
const send = (text: string) => props.view ? emit('submit', text) : legacy.send(text);
const loadDetail = () => props.view ? emit('reload') : legacy.loadDetail();
const restorePendingQuestion = legacy.restorePendingQuestion, stopWaiting = legacy.stopWaiting;
const { readonly, reason } = useReadonly();
const author = useAuthStore();
const repairing = ref('');
let repairAttached = true;
onBeforeUnmount(() => { repairAttached = false; });
const repairIssue = ref('');
function hasEngineeringNeeds(turn: QaRealTurn) {
  return turn.kind === 'answer' && 'engineeringNeeds' in turn.answer && Array.isArray(turn.answer.engineeringNeeds) && turn.answer.engineeringNeeds.length > 0;
}
async function repairOntology(turn: QaRealTurn) {
  if (repairing.value || readonly.value || !author.canBuildOntology || !activeId.value) return;
  const ontologyId = currentApiContext().ontologyId;
  const owner = author.user?.code;
  const sessionId = activeId.value;
  repairing.value = turn.id;
  repairIssue.value = '';
  try {
    const conversation = await buildFromAnswer(sessionId, turn.id);
    if (!repairAttached || owner !== author.user?.code || ontologyId !== currentApiContext().ontologyId || sessionId !== activeId.value) return;
    useAppStore().openBuildConversation(conversation.id);
  } catch (error) {
    if (ontologyId === currentApiContext().ontologyId && sessionId === activeId.value)
      repairIssue.value = error instanceof Error ? error.message : '暂时无法交接，请重试原问题';
  } finally { repairing.value = ''; }
}
const operationReason = computed(() => props.operationBlockedReason || '当前会话只读，不会发起新操作；已发生的操作仍可查询和核对。');
/** 示例会话的轮次（mock/qa.ts）；新追加的轮次统一用 QA_DEMO_CANNED */
const TURNS = computed<QaRealTurn[]>(() => (live.value ? detail.value?.turns ?? [] : activeId.value ? QA_DEMO_TURNS : []));
/** 真接口：链路新生成的回答（card = table）——沿用新轮次的回答气泡，多行结果在气泡下给出结果表 */
type ChainTurn = Extract<QaRealTurn, { answer: QaChainAnswer }>;
type ActionTurn = Extract<QaRealTurn, { answer: QaActionAnswer }>;
const ruleDialog = ref(false), ruleLoading = ref(false), ruleRunning = ref(false), ruleTurn = ref(''), selectedEvent = ref<string>();
const ruleBusy = computed(() => ruleLoading.value || ruleRunning.value);
const ruleChoices = ref<{ value: string; label: string }[]>([]);
const scheduledRule = ref(false);
const ruleSearch = ref(''), ruleNext = ref<number | null>();
let ruleSeq = 0, ruleRunSeq = 0;
const ruleScope = () => {
  const current = currentApiContext();
  return JSON.stringify([current.ontologyId ?? '', current.demoAs ?? '', current.ver ?? '', current.previewAs ?? '', activeId.value ?? '']);
};
const ruleCurrent = (request: number, key: string, turn: string, search: string) => request === ruleSeq && ruleDialog.value && !ruleRunning.value && turn === ruleTurn.value && key === ruleScope() && search === ruleSearch.value;
async function loadRuleEvents(reset = false) {
  if (!ruleDialog.value || scheduledRule.value || ruleRunning.value) return;
  if (reset) { selectedEvent.value = undefined; ruleChoices.value = []; ruleNext.value = null; }
  const request = ++ruleSeq, key = ruleScope(), turn = ruleTurn.value, search = ruleSearch.value;
  const before = reset ? undefined : ruleNext.value ?? undefined;
  ruleLoading.value = true;
  try {
    const result = await ruleEvents(turn, before, search);
    if (!ruleCurrent(request, key, turn, search)) return;
    const seen = new Set(reset ? [] : ruleChoices.value.map(item => item.value));
    const incoming = result.items.map(e => ({ value: e.id, label: `${e.label} · ${e.id} · ${e.at}` })).filter(item => seen.has(item.value) ? false : (seen.add(item.value), true));
    ruleChoices.value = reset ? incoming : [...ruleChoices.value, ...incoming];
    if (selectedEvent.value && !ruleChoices.value.some(item => item.value === selectedEvent.value)) selectedEvent.value = undefined;
    ruleNext.value = result.nextBefore ?? null;
  } catch (e) { if (ruleCurrent(request, key, turn, search)) message.error(e instanceof Error ? e.message : '无法读取事件'); }
  finally { if (request === ruleSeq) ruleLoading.value = false; }
}
async function openRule(tid: string, kind?: string) {
  if (ruleRunning.value || !canRunRule(tid)) return;
  scheduledRule.value = kind === '定时';
  ruleTurn.value = tid; selectedEvent.value = undefined; ruleChoices.value = []; ruleSearch.value = ''; ruleNext.value = null; ruleDialog.value = true;
  if (!scheduledRule.value) await loadRuleEvents(true);
}
async function confirmRule() {
  if (ruleRunning.value || ruleLoading.value || !canRunRule(ruleTurn.value)) return;
  if (!scheduledRule.value && (!selectedEvent.value || !ruleChoices.value.some(item => item.value === selectedEvent.value))) { message.warning('请选择真实事件'); return; }
  const request = ++ruleRunSeq, key = ruleScope(), turnId = ruleTurn.value, eventId = scheduledRule.value ? undefined : selectedEvent.value;
  ruleRunning.value = true;
  try {
    const result = await runRule(turnId, eventId);
    if (request !== ruleRunSeq || !ruleDialog.value || turnId !== ruleTurn.value || key !== ruleScope()) return;
    const turn = TURNS.value.find(t => t.id === turnId);
    if (turn?.kind === 'answer' && turn.answer.card === 'rule') { turn.answer.rule.eventId = eventId; turn.answer.rule.result = result; }
    ruleRunning.value = false;
    ruleDialog.value = false; message.success('规则已运行');
  } catch (e) { if (request === ruleRunSeq && ruleDialog.value && turnId === ruleTurn.value && key === ruleScope()) message.error(e instanceof Error ? e.message : '规则运行失败'); }
  finally { if (request === ruleRunSeq) ruleRunning.value = false; }
}
function canRunRule(tid: string) {
  if (readonly.value || props.operationReadOnly) return false;
  const turn = TURNS.value.find(item => item.id === tid);
  return !props.view || turn?.kind === 'answer' && turn.answer.card === 'rule' && turn.answer.rule.cardVersion === 1 && !turn.answer.rule.result;
}
watch(() => props.operationReadOnly, blocked => { if (blocked && !ruleRunning.value) ruleDialog.value = false; });
watch(ruleDialog, (shown) => { if (shown) return; if (ruleRunning.value) { ruleDialog.value = true; return; } ruleSeq++; ruleLoading.value = false; });
watch(ruleScope, () => { ruleSeq++; ruleRunSeq++; selectedEvent.value = undefined; ruleChoices.value = []; ruleNext.value = null; ruleLoading.value = false; ruleRunning.value = false; if (ruleDialog.value) ruleDialog.value = false; });
onBeforeUnmount(() => { ruleSeq++; ruleRunSeq++; });
const isAction = (t: QaRealTurn): t is ActionTurn => t.kind === 'answer' && (t.answer as { card: string }).card === 'action';
const isSupersededAction = (t: ActionTurn) => !!t.answer.action.supersededBy || TURNS.value.some(next => isAction(next) && next.answer.action.revisesTurnId === t.id);
function suggestAction(t: ActionTurn) {
  if (readonly.value || isSupersededAction(t)) return;
  if (props.operationReadOnly) {
    if (t.answer.action.runId || props.actionRuns[t.id]?.id) emit('refresh-action', t.id);
    return;
  }
  emit('suggest', t.answer.action, t.id);
}
const parameterText = (value: unknown) => value == null ? '—' : typeof value === 'object' ? JSON.stringify(value) : String(value);
/** 回答带的相关告警（只读引用，动态模块的告警） */
const alertsOf = (t: QaRealTurn): QaAlertRef[] => (t.kind === 'answer' ? ((t.answer as { alerts?: QaAlertRef[] }).alerts ?? []) : []);
const summariesOf = (turn: QaRealTurn) => {
  if (turn.kind !== 'answer') return [];
  const answer = turn.answer as QaDynamicAnswer;
  return answer.dynamicSummaries?.length ? answer.dynamicSummaries : answer.dynamicSummary ? [answer.dynamicSummary] : [];
};
const isChain = (t: QaRealTurn): t is ChainTurn => t.kind === 'answer' && (t.answer as { card: string }).card === 'table';
function taskReplyReplaces(t: QaRealTurn) {
  return props.concise && !!props.activeTaskId && t.taskReference === props.activeTaskId
    && t.kind === 'answer' && t.answer.card === 'text' && 'taskReference' in t.answer
    && t.answer.taskReference === props.activeTaskId;
}
function retry(text: string) { draft.value = text; }
async function copyPendingQuestion() {
  try { await navigator.clipboard.writeText(pendingQuestion.value); message.info('原问题已复制'); }
  catch { message.info('浏览器不允许自动复制，请选中原问题复制'); }
}
const chainMeta = (turn: ChainTurn) => {
  const basis = turn.answer.basis;
  return [basis?.scope ? `范围 = ${basis.scope}` : '', basis?.sessionCaliber ? `口径 = ${basis.sessionCaliber}` : ''].filter(Boolean).join('、');
};
type ClarifyTurn = Extract<QaRealTurn, { answer: QaClarifyAnswer }>;
const canClarify = (t: QaRealTurn) => !readonly.value && !sending.value && !loading.value && !creating.value && !updatingScope.value && !needsSync.value && TURNS.value[TURNS.value.length - 1]?.id === t.id;
function onClarify(t: QaRealTurn, label: string) { if (canClarify(t) && t.kind === 'answer' && t.answer.card === 'clarify') send(label); }
function chosenOf(t: QaRealTurn): string | null {
  if (t.kind !== 'answer' || t.answer.card !== 'clarify') return null;
  const ct = t as ClarifyTurn;
  const next = TURNS.value[TURNS.value.findIndex(x => x.id === t.id) + 1];
  return ct.answer.clarify.chosen ?? ct.answer.clarify.options.find(o => next && 'question' in next && next.question === o.label)?.label ?? null;
}
/** 拒答：只有权限拦截（NO_PERMISSION，或演示数据没有 code）带「申请权限」；超出范围 / 没有数据 / 非查询只显示原因 [推断] */
const canApply = (t: QaRealTurn) => !('code' in t) || !t.code || t.code === 'NO_PERMISSION';
const me = useAppStore().user.name.slice(0, 1);
const route = useRoute();
const conv = ref<HTMLElement>();
const storeTurn = ref<HTMLElement>();
/** 门店表那一轮的提问行，用于 ?tblPage 定位 */
function setStoreTurn(el: Element | ComponentPublicInstance | null) { if (el instanceof HTMLElement) storeTurn.value = el; }
// 默认停在最新一轮（底部）；URL 带 ?tblPage 时定位到门店表那一轮，便于复现翻页状态
onMounted(async () => {
  await nextTick();
  const el = conv.value; if (!el) return;
  if (route.query.tblPage && storeTurn.value) el.scrollTop += storeTurn.value.getBoundingClientRect().top - el.getBoundingClientRect().top - 12;
  else el.scrollTop = el.scrollHeight;
});
// 新插入系统提示时滚到底部
watch(() => [props.tips.length, activeTurns.value.length, activeId.value, TURNS.value.length, sending.value, pendingQuestion.value], async () => { await nextTick(); if (conv.value) conv.value.scrollTop = conv.value.scrollHeight; });
watch(chartRequests, async (requests) => { const ids = Object.keys(requests); const id = ids[ids.length - 1]; await nextTick(); if (id) document.getElementById(`qa-result-${id}`)?.scrollIntoView({ block: 'nearest' }); });
</script>

<template>
  <div ref="conv" class="qa-conv scroll-area">
    <a-modal v-model:open="ruleDialog" title="确认运行规则" :width="'min(520px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" ok-text="确认运行" :confirm-loading="ruleRunning" :closable="!ruleRunning" :mask-closable="!ruleRunning" :keyboard="!ruleRunning" :cancel-button-props="{ disabled: ruleRunning }" :ok-button-props="{ disabled: readonly || operationReadOnly || ruleBusy || (!scheduledRule && !selectedEvent) }" @ok="confirmRule">
      <p v-if="scheduledRule">将按当前对象状态运行已发布的定时规则，可能生成告警或自动执行动作并触发外部写入。仅规则配置的运行身份可以确认。</p>
      <template v-else>
      <p>选择符合当前发布版本的真实事件。规则可能生成告警，并按规则配置及动作执行策略自动执行或生成待确认动作；自动执行可能触发外部写入。</p>
      <a-input-search v-model:value="ruleSearch" placeholder="按事件编号或对象筛选" :maxlength="100" :disabled="ruleBusy" @search="loadRuleEvents(true)" />
      <a-select v-model:value="selectedEvent" :options="ruleChoices" :loading="ruleLoading" :disabled="ruleBusy" placeholder="选择事件" class="ui-full" />
      <a-button v-if="ruleNext" :loading="ruleLoading" :disabled="ruleBusy" @click="loadRuleEvents()">加载更多</a-button>
      <p v-if="!ruleLoading && !ruleChoices.length">没有可用的真实事件，请先接入事件。</p>
      </template>
    </a-modal>
    <div v-if="live && loading && !detail" class="qa-empty"><a-spin /></div>
    <div v-if="live && detailError" class="qa-b" role="alert"><span class="qa-b-txt">{{ detailError }}</span><a-button size="small" :disabled="loading" :loading="loading" @click="loadDetail()">重新加载会话</a-button></div>
    <slot v-if="view && !detail" name="empty" />
    <div v-if="operationReadOnly" class="qa-sys t-12 c-2" role="status"><span>{{ operationReason }}</span></div>
    <template v-if="!isNew">
    <template v-for="t in TURNS" :key="t.id">
    <template v-if="t.kind === 'system'"><template v-if="view && 'question' in t && t.question"><div class="qa-u"><span class="qa-bubble">{{ t.question }}</span><a-avatar size="small" class="qa-me">{{ me }}</a-avatar></div><div v-if="!concise || !t.taskReference || t.taskReference !== activeTaskId" class="qa-b qa-b-ans"><ApartmentOutlined class="qa-b-av" /><span class="qa-b-txt qa-text">{{ t.text }}</span></div></template><div v-else class="qa-sys t-12 c-3"><span>{{ t.time }} · {{ t.text }}</span></div></template>
    <template v-else>
    <div :ref="t.kind === 'answer' && t.answer.card === 'store' ? setStoreTurn : undefined" class="qa-u"><span v-if="t.time" class="t-12 c-3 qa-u-time">{{ t.time }}</span><span class="qa-bubble">{{ t.question }}</span><a-avatar size="small" class="qa-me">{{ me }}</a-avatar></div>
    <template v-if="t.kind === 'answer' && t.answer.card === 'rule'">
      <div class="qa-b qa-b-ans"><ApartmentOutlined class="qa-b-av" /><QaReplyText class="qa-b-txt" :text="t.answer.text" />
        <span v-if="t.answer.rule.result">已运行 <template v-if="t.answer.rule.eventId">· 事件 {{ t.answer.rule.eventId }}</template> · {{ t.answer.rule.result.status }}</span>
        <a-button v-else size="small" :disabled="readonly || operationReadOnly || t.answer.rule.cardVersion !== 1" @click="openRule(t.id, t.answer.rule.triggerKind)">{{ t.answer.rule.triggerKind === '定时' ? '确认运行' : '选择事件并确认' }}</a-button>
      </div>
    </template>
    <template v-else-if="isAction(t)">
      <div class="qa-b qa-b-ans qa-action">
        <ApartmentOutlined class="qa-b-av" />
        <QaReplyText class="qa-b-txt" :text="t.answer.text" />
        <a-tag :color="t.answer.action.dryRun.passed ? 'green' : 'orange'">{{ t.answer.action.dryRun.passed ? '校验通过' : '校验未通过' }}</a-tag>
        <a-tag v-if="actionRuns[t.id]" :color="actionIssues[t.id] ? 'orange' : actionRuns[t.id].status === '成功' ? 'green' : undefined"><template v-if="actionIssues[t.id]">关联记录（不代表本次动作）：</template>{{ actionPhaseText(actionRuns[t.id]) }} · {{ actionRuns[t.id].id }}</a-tag>
        <a-tag v-else-if="t.answer.action.runId">记录 {{ t.answer.action.runId }} · 状态待查询</a-tag>
        <span v-if="actionRuns[t.id]?.status === '失败' && actionRuns[t.id]?.failReason" class="t-12 c-3">{{ actionRuns[t.id]?.failReason }}</span>
        <span v-if="actionRuns[t.id]?.status === '结果未知' && !actionDispatching(actionRuns[t.id]) && actionRuns[t.id]?.unknownReason" class="t-12 c-3">{{ actionRuns[t.id]?.unknownReason }}</span>
        <span v-if="actionRuns[t.id]?.status === '已对账'" class="t-12 c-3">{{ actionRuns[t.id]?.reconcile }}<template v-if="actionRuns[t.id]?.reconcile === '外部未执行' && actionRuns[t.id]?.failReason"> · 原因 {{ actionRuns[t.id]?.failReason }}</template><template v-if="actionRuns[t.id]?.extRef"> · 外部单号 {{ actionRuns[t.id]?.extRef }}</template></span>
        <span v-if="actionRuns[t.id]?.localEffectsState" class="t-12" :class="localEffectsPending(actionRuns[t.id]) ? 'c-warning' : 'c-3'">{{ localEffectsText(actionRuns[t.id]) }}</span>
        <span v-if="actionIssues[t.id]" class="t-12 qa-action-issue">{{ actionIssues[t.id] }} 原记录：{{ actionRuns[t.id]?.action }} · {{ actionRuns[t.id]?.objId }} · {{ actionRuns[t.id]?.paramsUnavailable ? '参数不可用' : actionRuns[t.id]?.params || '无参数' }} · 告警 {{ actionRuns[t.id]?.alertId === undefined ? '未提供' : actionRuns[t.id]?.alertId || '无' }}</span>
        <a-button v-if="actionRuns[t.id] && (actionIssues[t.id] || ['执行中', '审批中', '结果未知'].includes(actionRuns[t.id].status))" size="small" @click="emit('refresh-action', t.id)">刷新状态</a-button>
        <a-button v-else-if="operationReadOnly && (t.answer.action.runId || actionRuns[t.id]?.id)" size="small" @click="emit('refresh-action', t.id)">查看原记录</a-button>
        <a-button v-if="actionRuns[t.id] && canQueryReceipt(actionRuns[t.id]) && !actionIssues[t.id]" size="small" :disabled="readonly || actionBusy" :loading="actionBusy" @click="emit('query-action', t.id)">查询幂等回执</a-button>
        <a-tooltip v-if="actionRuns[t.id] && localEffectsPending(actionRuns[t.id]) && !actionIssues[t.id]" :title="actionRuns[t.id]?.can?.reasons?.restoreLocalEffects"><a-button size="small" :disabled="readonly || actionBusy || !actionRuns[t.id]?.can?.restoreLocalEffects" :loading="actionBusy" @click="emit('restore-local-effects', t.id)">恢复本体后续处理</a-button></a-tooltip>
        <a-tag v-if="isSupersededAction(t)">已被新建议替代</a-tag>
        <span v-else-if="live && !t.answer.action.runId && t.answer.action.stageVersion !== 1" class="t-12 c-3">历史动作卡无法确认是否已执行，请重新提问后发起。</span>
        <a-tooltip v-else-if="t.answer.action.canStage !== false && (!actionRuns[t.id] || actionRuns[t.id].status === '待确认')" :title="reason || (operationReadOnly ? operationReason : '') || actionIssues[t.id] || actionRuns[t.id]?.can?.reasons?.confirm || (t.answer.action.dryRun.passed === false ? '动作校验未通过，请核对条件后重新提问' : '在当前页面确认目标和参数后执行')"><a-button size="small" :disabled="readonly || operationReadOnly || actionBusy || !!actionIssues[t.id] || actionRuns[t.id]?.can?.confirm === false || (t.answer.action.dryRun.passed === false && (!t.answer.action.runId || !!actionRuns[t.id]))" @click="suggestAction(t)">{{ t.answer.action.runId && !actionRuns[t.id] ? '查看状态' : '确认并执行' }}</a-button></a-tooltip>
        <a-tag v-else-if="t.answer.action.canStage === false">仅建议</a-tag>
        <details v-if="live" class="qa-action-preview">
          <summary>查看目标和参数</summary>
          <div>目标：{{ t.answer.action.stage.objKind || '—' }} · {{ t.answer.action.stage.objId || '—' }}</div>
          <dl><template v-for="(value, key) in t.answer.action.params" :key="key"><dt>{{ key }}</dt><dd>{{ parameterText(value) }}</dd></template></dl>
        </details>
      </div>
      <details v-if="concise" class="qa-definition-evidence"><summary>查看操作检查</summary><ActionReviewPanel v-bind="t.answer.action.dryRun" /></details>
      <ActionReviewPanel v-else v-bind="t.answer.action.dryRun" />
    </template>
    <template v-else-if="isChain(t)">
      <div class="qa-b qa-b-ans">
        <ApartmentOutlined class="qa-b-av" />
        <QaReplyText class="qa-b-txt" :text="t.answer.text" />
        <span v-if="chainMeta(t)" class="t-12 c-3 qa-b-meta">{{ chainMeta(t) }}</span>
      </div>
      <details v-if="t.answer.definition" class="qa-definition-evidence"><summary>查看定义依据</summary>
        <p v-for="(item, index) in t.answer.table.items" :key="index" class="qa-text">{{ item.c0 }}</p>
      </details>
      <QaResultView v-else :id="`qa-result-${t.id}`" :table="t.answer.table" :question="t.question" :session-id="activeId" :turn-id="t.id" :request="chartRequests[t.id]" />
      <QaQuerySources :sources="t.answer.dataSources" :execution="t.answer.queryExecution" /><a-button v-if="nextEvidencePage(t)" size="small" :disabled="readonly" @click="emit('submit', `继续上一项查询的第 ${nextEvidencePage(t)} 页，保留原来的范围、筛选和时间口径。`)">读取下一页数据</a-button>
    </template>
    <div v-if="alertsOf(t).length" class="qa-alerts t-12 c-2">
      相关告警：<a-tag v-for="a in alertsOf(t)" :key="a.id" :color="a.level === '高' ? 'red' : a.level === '中' ? 'orange' : 'default'">{{ a.objLabel || a.objId }} · {{ a.rule }}（{{ a.status }}）</a-tag>
    </div>
    <QaDynamicSummary v-if="!concise" :items="summariesOf(t)" />
    <template v-if="isAction(t) || isChain(t) || (t.kind === 'answer' && t.answer.card === 'rule') || taskReplyReplaces(t)" />
    <template v-else-if="t.kind === 'answer'">
    <div v-if="t.answer.card === 'text'" class="qa-b qa-b-ans"><ApartmentOutlined class="qa-b-av" /><div class="qa-b-txt"><QaReplyText :text="t.answer.text" /><div v-if="t.answer.sourceLabel" class="qa-answer-source">来源：{{ t.answer.sourceLabel }}</div></div></div>
    <QaStoreAnswer v-else-if="t.answer.card === 'store'" :card="t.answer" :turn-id="live ? t.id : undefined" />
    <QaAnswer v-else-if="t.answer.card !== 'rule'" :card="t.answer" :turn-id="live ? t.id : undefined" :vote="'vote' in t ? t.vote : undefined" :chosen="chosenOf(t)" :clarify-disabled="!canClarify(t)" @suggest="emit('suggest')" @clarify="(l: string) => onClarify(t, l)" />
    </template>
    <div v-else-if="t.kind === 'denied'" class="qa-b">
      <LockOutlined class="c-3" />
      <span class="qa-b-txt">{{ t.lead }}<span class="fw-600">{{ t.bold }}</span>{{ t.tail }}</span>
      <span v-if="canApply(t) && (live ? t.applied : applied)" class="qa-b-state c-3"><ClockCircleOutlined />已申请 · 待审批</span>
      <template v-else><a-tag>{{ t.tag }}</a-tag><a-button v-if="canApply(t)" size="small" @click="emit('apply', t.id)">申请权限</a-button></template>
    </div>
    <div v-else class="qa-b">
      <InboxOutlined class="c-3" />
      <span class="qa-b-txt">{{ t.lead }}<span class="fw-600">{{ t.bold }}</span>{{ t.tail }}</span>
      <a-tag>{{ t.tag }}</a-tag><a-tooltip v-if="t.retry" :title="reason || t.retry.tip"><a-button size="small" :disabled="readonly" @click="retry(t.retry.draft)">{{ t.retry.label }}</a-button></a-tooltip>
    </div>
    <QaQuerySources v-if="t.kind === 'empty'" :sources="t.dataSources" :execution="t.queryExecution" />
    </template>
    <details v-if="concise && t.kind==='answer' && 'conditionChecks' in t.answer && t.answer.conditionChecks?.length" class="qa-definition-evidence"><summary>查看核验依据</summary><QaConditionChecks :checks="t.answer.conditionChecks" /></details>
    <QaConditionChecks v-else-if="!concise && t.kind==='answer' && 'conditionChecks' in t.answer" :checks="t.answer.conditionChecks" />
    <slot name="after-turn" :turn="t" />
    <div v-if="live && hasEngineeringNeeds(t) && author.canBuildOntology && !readonly" class="qa-b">
      <a-button size="small" :loading="repairing === t.id" :disabled="!!repairing" @click="repairOntology(t)">交给构建助手补齐</a-button>
    </div>
    </template>
    <div v-for="(t, i) in tips" :key="i" class="qa-sys t-12 c-3"><span>{{ t }}</span></div>
    </template>
    <div v-if="live && pendingQuestion" class="qa-u"><span class="qa-bubble">{{ pendingQuestion }}</span><a-avatar size="small" class="qa-me">{{ me }}</a-avatar></div>
    <div v-if="live && pendingQuestion && !sending && !needsSync" class="qa-b"><span class="qa-b-txt c-3">原问题尚未确认保存</span><a-button size="small" @click="copyPendingQuestion">复制原问题</a-button><a-tooltip :title="draft && draft !== pendingQuestion ? '输入框已有新草稿，请先保留或清空后再恢复' : undefined"><a-button size="small" :disabled="readonly || !!draft && draft !== pendingQuestion" @click="restorePendingQuestion()">恢复到输入框</a-button></a-tooltip></div>
    <div v-if="live && sending" class="qa-b qa-b-ans" role="status"><ApartmentOutlined class="qa-b-av" /><span class="qa-b-txt c-3">{{ streamStatus || '正在查询…' }}</span><a-spin size="small" /><a-button v-if="!view && !loading && !needsSync" size="small" @click="stopWaiting()">停止等待</a-button></div>
    <div v-if="live && sendError" class="qa-b" role="alert"><span class="qa-b-txt">{{ sendError }}</span><a-button v-if="needsSync" size="small" :loading="loading" :disabled="loading" @click="loadDetail()">同步会话</a-button></div>
    <p v-if="repairIssue" role="alert">{{ repairIssue }}</p>
    <template v-for="t in activeTurns" :key="t.id">
      <div class="qa-u"><span class="t-12 c-3 qa-u-time">{{ t.time }}</span><span class="qa-bubble">{{ t.q }}</span><a-avatar size="small" class="qa-me">{{ me }}</a-avatar></div>
      <div class="qa-b qa-b-ans">
        <ApartmentOutlined class="qa-b-av" />
        <span class="qa-b-txt">{{ QA_DEMO_CANNED.text }}</span>
        <span class="t-12 c-3 qa-b-meta">{{ QA_DEMO_CANNED.meta }}</span>
      </div>
    </template>
    <slot />
  </div>
</template>

<style scoped>
.qa-conv { flex: 1; padding: 24px; display: flex; flex-direction: column; }
.qa-conv > :first-child { margin-top: auto; }
.qa-conv > * { flex: none; }
.qa-u { display: flex; justify-content: flex-end; align-items: flex-start; flex-wrap: wrap; gap: 8px; margin: 12px 0 16px; }
.qa-u-time { flex: none; white-space: nowrap; }
.qa-bubble { min-width: 0; max-width: 80%; white-space: pre-wrap; overflow-wrap: anywhere; background: var(--brand-bg); border-radius: var(--radius); padding: 10px 16px; line-height: 24px; }
.qa-me { background: var(--brand); flex: none; }
.qa-b { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; background: var(--g1); border: var(--border); border-radius: var(--radius); padding: 16px; margin: 0 40px 16px 0; }
.qa-b-txt { flex: 1; min-width: 160px; overflow-wrap: anywhere; font-size: var(--font-body, 13px); line-height: 1.7; font-weight: 400; }
.qa-answer-source { margin-top: 7px; color: var(--text-3); font-size: var(--font-caption, 12px); line-height: 18px; font-weight: 400; }
.qa-definition-evidence { margin: 0 40px 16px 0; }
.qa-definition-evidence summary { cursor: pointer; margin-bottom: 8px; }
.qa-text { white-space: pre-wrap; overflow-wrap: anywhere; }
.qa-action { flex-wrap: wrap; }
.qa-action-issue { flex-basis: 100%; overflow-wrap: anywhere; }
.qa-action-preview { flex-basis: 100%; overflow-wrap: anywhere; }
.qa-action-preview summary { cursor: pointer; color: var(--g8); }
.qa-action-preview dl { display: grid; grid-template-columns: minmax(80px, 160px) minmax(0, 1fr); gap: 4px 12px; margin: 6px 0 0; }
.qa-action-preview dt { color: var(--g8); }
.qa-action-preview dd { margin: 0; white-space: pre-wrap; }
.qa-b :deep(.ant-tag) { margin-inline-end: 0; }
.qa-b-av { color: var(--brand); }
.qa-b-meta { flex: none; max-width: 100%; overflow-wrap: anywhere; }
.qa-empty { margin: auto; }
.qa-b-state { display: inline-flex; align-items: center; gap: 4px; }
/* 系统提示：灰色细线居中，标出范围/口径从哪一问开始变化；之前的答案保留各自依据 */
.qa-sys { display: flex; align-items: center; gap: 12px; margin: 0 40px 10px 0; }
.qa-sys::before, .qa-sys::after { content: ''; flex: 1; border-top: var(--border); }
.qa-ans + .qa-sys, :deep(.qa-ans) + .qa-sys { margin-top: 10px; }
.qa-alerts { margin: 4px 0 8px 32px; }
@media (max-width: 1200px) { .qa-conv { padding: 16px; } .qa-b, .qa-sys { margin-right: 0; } }
</style>
