/**
 * 问数工作台的会话状态（会话列表、对话区、输入框共用）。
 * 原型（mock）：发送后用固定的示例回答追加一轮；新建会话得到一个空会话。
 * 真接口（开关 qa）：列表由左栏按页取（W1），当前会话详情 W3，发送 W6，新建 W2；见 src/api/qa.ts。
 */
import { ref, computed, watch } from 'vue';
import { message } from 'ant-design-vue';
import { QA_SESSION_LIST, QA_TODAY } from '@/mock';
import type { QaSession } from '@/mock/qa';
import * as qaApi from '@/api/qa';
import { currentApiContext, isApiError } from '@/api/http';
import { qaLive } from './qaFallback';

/** real：开关 qa（写操作按它走真接口）；live：渲染 / 读接口（后台没起来时回退 mock） */
const real = qaApi.qaReal();
const live = qaLive;

export interface QaTurn { id: number; q: string; time: string; }

const sessions = ref<QaSession[]>(real ? [] : [...QA_SESSION_LIST]);
const activeId = ref<string>(live.value ? '' : QA_SESSION_LIST[0].id);
/** 真接口：当前会话详情（含全部轮次）；listTick 变了左栏重取当前页 */
const storedDetail = ref<qaApi.QaSessionDetail | null>(null);
const detailContext = ref('');
const contextKey = () => JSON.stringify(currentApiContext());
const detail = computed({
  get: () => !real || (detailContext.value === contextKey() && storedDetail.value?.id === activeId.value) ? storedDetail.value : null,
  set: (value: qaApi.QaSessionDetail | null) => { detailContext.value = contextKey(); storedDetail.value = value; },
});
const loading = ref(false);
const sending = ref(false);
const updatingScope = ref(false);
const needsSync = ref(false);
const detailError = ref('');
const pendingQuestion = ref('');
/** 当前会话最近一次提问失败，保留到重试或切换会话，避免 toast 消失后空白。 */
const sendError = ref('');
/** W7 实时阶段提示（SSE status 事件的文案），发送结束清空 */
const streamStatus = ref('');
const listTick = ref(0);
/** favTick 变了左栏底部「常用问题」前 3 条重取（抽屉里移出后） */
const favTick = ref(0);
let loadSeq = 0, sendSeq = 0, createSeq = 0;
const selectionSeq = ref(0);
let detailRequest: AbortController | undefined;
let sendRequest: AbortController | undefined;
const creating = ref(false);
let draftVersion = 0;
let pendingSync: { question: string; seen: Set<string>; restoredVersion: number | null; error: string } | undefined;

export const errText = (e: unknown) => (isApiError(e) ? `${e.message || e.code}（${e.code}）` : String(e));

async function loadDetail(id = activeId.value) {
  if (!live.value || !id || id !== activeId.value) return;
  detailRequest?.abort();
  const my = ++loadSeq, key = contextKey();
  detailRequest = new AbortController();
  const valid = () => my === loadSeq && key === contextKey() && id === activeId.value && live.value;
  loading.value = true;
  detailError.value = '';
  try {
    // Wait for the generation lock before treating a previous POST as reconciled.
    const options = qaApi.qaRequestOptions(detailRequest.signal);
    const d = await qaApi.getSession(id, { ...options, query: { ...options.query, settled: true } });
    if (valid()) {
      detail.value = d;
      if (needsSync.value) {
        const pending = pendingSync;
        const saved = pending && d.turns.some(t => !pending.seen.has(t.id) && 'question' in t && t.question === pending.question);
        if (saved && pending?.restoredVersion === draftVersion && draft.value === pending.question) draft.value = '';
        if (saved) pendingQuestion.value = '';
        sendError.value = saved ? '' : `会话已同步，未确认原问题已保存${pending ? `（${pending.error}）` : ''}；请核对历史后再发送。`;
        pendingSync = undefined; needsSync.value = false; listTick.value++;
      }
    }
  } catch (e) {
    if (valid() && (e as Error)?.name !== 'AbortError') {
      if (needsSync.value) sendError.value = `会话同步失败：${errText(e)}。请同步会话后继续提问。`;
      else { detail.value = null; detailError.value = `会话加载失败：${errText(e)}`; }
    }
  } finally { if (valid()) loading.value = false; }
}
/** 每个会话里本次新追加的轮次（原有历史轮次由 QaConversation 固定渲染，只属于第一个会话） */
const turns = ref<Record<string, QaTurn[]>>({});
const draft = ref('');
watch(draft, () => { draftVersion++; }, { flush: 'sync' });
const questionLimit = 500;
const questionLength = computed(() => [...draft.value.trim()].length);
export const chartRequests = ref<Record<string, { type: 'bar' | 'line' }>>({});
if (real) {
  watch(contextKey, () => {
    ++loadSeq; ++sendSeq; ++createSeq; detailRequest?.abort(); sendRequest?.abort();
    detail.value = null; activeId.value = ''; draft.value = ''; sessions.value = []; turns.value = {}; chartRequests.value = {}; listTick.value++; favTick.value++;
    loading.value = false; sending.value = false; updatingScope.value = false; creating.value = false; needsSync.value = false; pendingSync = undefined; pendingQuestion.value = ''; detailError.value = ''; sendError.value = ''; streamStatus.value = '';
  }, { flush: 'sync' });
  watch(activeId, () => { ++selectionSeq.value; ++loadSeq; detailRequest?.abort(); detail.value = null; loading.value = false; ++sendSeq; sendRequest?.abort(); sending.value = false; updatingScope.value = false; needsSync.value = false; pendingSync = undefined; pendingQuestion.value = ''; detailError.value = ''; draft.value = ''; sendError.value = ''; streamStatus.value = ''; }, { flush: 'sync' });
  watch([activeId, live, selectionSeq], ([id, on]) => {
    if (!on || !id || detail.value?.id !== id) void loadDetail(id);
  }, { immediate: true });
}
let seq = 0;
let newSeq = 0;

const now = () => { const d = new Date(); return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`; };

export function useQaSession() {
  /** 新建的会话没有历史轮次，对话区显示空状态 */
  const isNew = computed(() => (live.value ? !!detail.value && detail.value.id === activeId.value && !detail.value.turns.length : activeId.value.startsWith('NEW-')));
  const activeTurns = computed(() => turns.value[activeId.value] ?? []);
  // All callers (composer, clarification, favorites and chart shortcuts) share this fence.
  const canSendReal = () => !creating.value && !loading.value && !sending.value && !updatingScope.value && !needsSync.value && !!activeId.value && detail.value?.id === activeId.value;
  async function sendReal(q: string) {
    const sid = activeId.value, key = contextKey();
    if (!canSendReal()) return false;
    const history = detail.value!.turns;
    const seen = new Set(history.map(t => t.id));
    const expectedHead = history[history.length - 1]?.id ?? null;
    const my = ++sendSeq;
    sendRequest?.abort();
    const request = new AbortController(); sendRequest = request;
    const valid = () => my === sendSeq && sid === activeId.value && key === contextKey();
    sending.value = true;
    pendingQuestion.value = q;
    pendingSync = { question: q, seen, restoredVersion: null, error: '' };
    sendError.value = '';
    if (draft.value.trim() === q) draft.value = '';
    try {
      // Fall back only when the stream route/method definitively did not accept the ask.
      let r: qaApi.QaAskOut;
      try {
        r = await qaApi.askTurnStream(sid, q, (e) => { if (valid() && e.event === 'status') streamStatus.value = String(e.data?.text ?? ''); }, request.signal, expectedHead);
      } catch (e) {
        if (!(e instanceof qaApi.QaStreamUnsupported)) throw e;
        if (!valid()) return false;
        if (request.signal.aborted) throw new Error('已停止等待，服务端结果仍待确认');
        r = await qaApi.askTurn(sid, q, qaApi.qaRequestOptions(request.signal), expectedHead);
      }
      if (!valid()) return false;
      if (detail.value?.id === sid) {
        if (!detail.value.turns.some((t) => t.id === r.turn.id)) detail.value.turns.push(r.turn);
        if (detail.value.title === '新会话') detail.value.title = q.slice(0, 20);
      }
      listTick.value++;
      pendingQuestion.value = ''; pendingSync = undefined;
      return true;
    } catch (e) {
      // Restore the failed question only while this send is still current and the box is empty.
      // Text entered during the wait is a newer draft and must stay.
      if (valid()) {
        const restore = !draft.value;
        if (restore) draft.value = q;
        pendingSync = { question: q, seen, restoredVersion: restore ? draftVersion : null, error: errText(e) };
        needsSync.value = true;
        sendError.value = `回答未确认：${errText(e)}。正在同步会话，请勿重复发送。`;
        await loadDetail(sid);
      }
      return false;
    } finally {
      if (valid()) { sending.value = false; streamStatus.value = ''; }
      if (sendRequest === request) sendRequest = undefined;
    }
  }
  function send(text?: string) {
    const q = (text ?? draft.value).trim();
    if (!q || (real && !canSendReal())) return false;
    if ([...q].length > questionLimit) {
      if (!draft.value) draft.value = q;
      sendError.value = `问题最多支持 ${questionLimit} 个字符，请精简后发送。`;
      return false;
    }
    // shortcut: 只识别单纯切换图表的追问；涉及新筛选条件时继续交给问数。
    const chart = q.replace(/[\s，,。！？!?]/g, '').match(/^(?:我)?(?:需要|想|请)?(?:用|以|改为|换成|切换为)?(柱状图|柱形图|条形图|折线图)(?:展示|显示|查看|呈现)?$/);
    const history = detail.value?.turns ?? [];
    const last = history[history.length - 1];
    if (real && !sending.value && chart && last?.kind === 'answer' && last.answer.card === 'table') {
      const requests = { ...chartRequests.value };
      delete requests[last.id];
      chartRequests.value = { ...requests, [last.id]: { type: chart[1] === '折线图' ? 'line' : 'bar' } };
      if (draft.value.trim() === q) draft.value = '';
      sendError.value = '';
      return true;
    }
    if (real) { void sendReal(q); return true; }
    const list = turns.value[activeId.value] ?? (turns.value[activeId.value] = []);
    list.push({ id: ++seq, q, time: now() });
    const s = sessions.value.find((x) => x.id === activeId.value);
    if (s && s.title === '新会话') s.title = q.slice(0, 20);
    draft.value = '';
    return true;
  }
  async function stopWaiting() {
    if (!sending.value || loading.value || needsSync.value || !sendRequest || !pendingSync) return;
    const pending = pendingSync;
    ++sendSeq; sendRequest.abort(); sendRequest = undefined;
    sending.value = false; streamStatus.value = '';
    const restore = !draft.value;
    if (restore) draft.value = pending.question;
    pendingSync = { ...pending, restoredVersion: restore ? draftVersion : null, error: '已停止客户端等待，服务端结果仍待确认' };
    needsSync.value = true;
    sendError.value = '已停止客户端等待，正在同步会话；服务端结果仍待确认。';
    await loadDetail();
  }
  function restorePendingQuestion() {
    if (pendingQuestion.value && (!draft.value || draft.value === pendingQuestion.value)) draft.value = pendingQuestion.value;
  }
  async function newSessionReal(scope: string, caliber: string) {
    if (creating.value || loading.value || updatingScope.value) return '';
    const my = ++createSeq, key = contextKey(), selected = activeId.value, selection = selectionSeq.value;
    const valid = () => my === createSeq && key === contextKey() && selected === activeId.value && selection === selectionSeq.value;
    creating.value = true;
    // An old ask may still finish on the server; its callbacks must not replace the new draft.
    ++sendSeq; sendRequest?.abort(); sending.value = false; streamStatus.value = ''; if (!needsSync.value) sendError.value = '';
    try {
      const d = await qaApi.createSession({ scope, caliber }, qaApi.qaRequestOptions());
      if (!valid()) return '';
      const pendingDraft = draft.value;
      activeId.value = d.id; detail.value = d;
      // Selecting the created session clears the previous session's draft synchronously.
      // Carry the latest input across this intentional selection only, never across contexts.
      draft.value = pendingDraft;
      listTick.value++;
      return d.id;
    } catch (e) { if (valid()) message.error(`新建会话失败：${errText(e)}`); return ''; }
    finally { if (my === createSeq) creating.value = false; }
  }
  function newSession() {
    const id = `NEW-${++newSeq}`;
    sessions.value.unshift({ id, title: '新会话', date: QA_TODAY });
    activeId.value = id;
    draft.value = '';
    return id;
  }
  return { streamStatus, sendError, detailError, pendingQuestion, restorePendingQuestion, stopWaiting, questionLength, questionLimit, needsSync, sessions, activeId, turns, draft, isNew, activeTurns, send, newSession, real, live, detail, loading, sending, updatingScope, creating, listTick, favTick, loadDetail, newSessionReal };
}
