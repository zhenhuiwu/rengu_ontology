<script setup lang="ts">
import { reviewFields } from '@/pages/ops/actionReview';
import { actionDispatching, actionPhaseText, canQueryReceipt } from '@/pages/ops/localEffects';
/**
 * 智能助手（/use/qa/workbench）。
 * 真接口：统一历史 | 对话（含内联任务、唯一滚动区）+ 自然语言输入框；演示仍保留原组件。
 * 抽屉用公共 DetailDrawer：?drawer=region:REG-EC；确认卡用公共 ConfirmActionModal，打开时 URL 带 ?confirm=1，可直接复现截图。
 * 其余可复现状态：?panel=favorites 常用问题抽屉；?apply=1 申请权限抽屉。
 * 答案里的动作在当前页确认，真实执行状态回显到原对话；右栏仅展示演示动作。
 * 范围/口径是会话级的：中途修改在对话里插入“从这里开始按 … 回答”，之前的答案保留各自依据。
 */
import { onMounted, onBeforeUnmount, ref, computed, watch, nextTick } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import { useDrawer } from '@/composables/useDrawer';
import { usePolling } from '@/composables/usePolling';
import { useConfirmStore } from '@/stores/confirm';
import { REGION_EC } from '@/mock';
import { useQueryParam } from './useQueryParam';
import { useReadonly } from '@/composables/useReadonly';
import { usePreview } from '@/composables/usePreview';
import { useQaSession, errText } from './useQaSession';
import { ensureScopeOptions, useScopeCaliber } from './qaScope';
import { metaContextKey } from '@/pages/objects/objMeta';
import * as qaApi from '@/api/qa';
import { currentApiContext } from '@/api/http';
import QaSessionPanel from './components/QaSessionPanel.vue';
import QaConversation from './components/QaConversation.vue';
import QaComposer from './components/QaComposer.vue';
import QaObjectPanel from './components/QaObjectPanel.vue';
import QaListDrawer from './components/QaListDrawer.vue';
import QaApplyDrawer from './components/QaApplyDrawer.vue';
import QaUnifiedWorkbench from './components/QaUnifiedWorkbench.vue';

const DEFAULT_ACTION = '执行已发布动作';
const activeActionTitle = ref(DEFAULT_ACTION);
const route = useRoute();
const router = useRouter();
const drawer = useDrawer();
const confirm = useConfirmStore();
const submitted = ref(false);
/** 演示右栏引用的本次 action_run。 */
const submittedRun = ref<{ id: string; approver: string | null }>();
const pending = computed(() => confirm.open && confirm.req?.title === activeActionTitle.value);
const panel = useQueryParam('panel', '');
const apply = useQueryParam('apply', '');
const applied = ref(false);

// 右栏动作行只在确认卡打开期间高亮；取消/关闭后恢复“发起”，提交后才变“待审批”
const highlight = pending;
const { readonly } = useReadonly();
/* 预览：回答只含被预览用户范围内的数据，会话顶部写明（被预览用户有行级限制的对象，不写死对象名） */
const pv = usePreview();
const pvText = computed(() => (pv.limited.value.length ? pv.limited.value.map((o) => `${o.name} ${o.scope}`).join('；') : '全部数据'));

// 会话级范围与口径
/* 范围 = 组织层级维度最上层取值，默认当前用户行级范围；口径 = 指标 variants，没有就隐藏（qaScope.ts） */
const sc = useScopeCaliber();
const scope = ref('');
const caliber = ref('');
const tips = ref<string[]>([]);
const sess = useQaSession();
const unifiedWorkbench = ref<{ refresh: () => Promise<void> }>();
const sessionListOpen = ref(true), compactQa = ref(false);
const sessionListTrigger = ref<{ focus: () => void }>();
let returnSessionFocus = false;
function closeSessionList() { if (compactQa.value && sessionListOpen.value) returnSessionFocus = true; sessionListOpen.value = false; }
function toggleSessionList() { if (sessionListOpen.value) closeSessionList(); else { returnSessionFocus = false; sessionListOpen.value = true; } }
function afterSessionListChange(open: boolean) {
  if (open || !returnSessionFocus) return;
  returnSessionFocus = false;
  if (!sessionListOpen.value) sessionListTrigger.value?.focus();
}
function updateQaLayout() {
  if (typeof window === 'undefined') return;
  const next = window.innerWidth < 1000;
  if (next && !compactQa.value) sessionListOpen.value = false;
  compactQa.value = next;
}
onMounted(() => { updateQaLayout(); if (typeof window !== 'undefined') window.addEventListener('resize', updateQaLayout); });
onBeforeUnmount(() => { if (typeof window !== 'undefined') window.removeEventListener('resize', updateQaLayout); });
watch(() => sess.activeId.value, () => { if (compactQa.value) closeSessionList(); });
function acceptUnifiedSession(value: qaApi.QaSessionDetail) {
  const context = `${metaContextKey()}|${value.id}`;
  if (actionContext !== context) { actionContext = context; actionRuns.value = {}; actionIssues.value = {}; }
  sess.activeId.value = value.id; sess.detail.value = value;
}
const actionRuns = ref<Record<string, qaApi.QaActionRun>>({});
const actionIssues = ref<Record<string, string>>({});
let actionContext = '';
async function restoreActions() {
  const context = `${metaContextKey()}|${sess.activeId.value}`;
  if (context !== actionContext) { actionContext = context; actionRuns.value = {}; actionIssues.value = {}; }
  const turns = sess.detail.value?.turns ?? [];
  await Promise.all(turns.map(async (t) => {
    if (t.kind !== 'answer' || t.answer.card !== 'action' || !t.answer.action.runId || actionRuns.value[t.id]) return;
    try {
      const run = await qaApi.getAction(t.answer.action.runId);
      if (actionContext === context && !actionRuns.value[t.id]) rememberAction(t.id, run);
    } catch { /* 原记录不可见或服务不可用时，不猜测执行状态。 */ }
  }));
}
watch(() => [metaContextKey(), sess.activeId.value, ...(sess.detail.value?.turns ?? []).map((t) => t.kind === 'answer' && t.answer.card === 'action' ? `${t.id}:${t.answer.action.runId ?? ''}` : '')].join('|'), restoreActions, { immediate: true });
function rememberAction(turnId: string | undefined, run: qaApi.QaActionRun) {
  turnId ??= sess.detail.value?.turns.find((t) => t.kind === 'answer' && t.answer.card === 'action' && t.answer.action.runId === run.id)?.id;
  if (!turnId) return;
  const turn = sess.detail.value?.turns.find((t) => t.id === turnId);
  if (turn?.kind !== 'answer' || turn.answer.card !== 'action') return;
  turn.answer.action.runId = run.id;
  if (sess.real && run.paramsUnavailable) {
    actionIssues.value[turnId] = `原动作参数不可用：${run.paramsUnavailable}，已阻止提交。`;
  } else if (sess.real && !matchesAction(run, turn.answer.action)) {
    actionIssues.value[turnId] = run.alertId === undefined
      ? '原动作记录未提供告警上下文，无法确认属于本次动作，已阻止提交。'
      : '原动作记录的类型、目标、参数或告警与当前动作卡不一致，已阻止提交。请重新提问并核对。';
  } else delete actionIssues.value[turnId];
  actionRuns.value[turnId] = run;
}
async function refreshAction(turnId: string, quiet = false) {
  const current = actionRuns.value[turnId];
  const turn = sess.detail.value?.turns.find((t) => t.id === turnId);
  const runId = current?.id ?? (turn?.kind === 'answer' && turn.answer.card === 'action' ? turn.answer.action.runId : undefined);
  if (!runId) return;
  const context = actionContext;
  try {
    const run = await qaApi.getAction(runId, qaApi.qaRequestOptions());
    if (context === actionContext && actionRuns.value[turnId] === current) rememberAction(turnId, run);
  } catch (e) { if (!quiet && context === actionContext) message.error(`读取动作状态失败：${errText(e)}`); }
}
async function queryActionResult(turnId: string) {
  const run = actionRuns.value[turnId], context = actionContext;
  if (!run || !canQueryReceipt(run) || readonly.value || actionBusy.value || actionIssues.value[turnId]) return;
  actionBusy.value = true;
  try {
    const updated = await qaApi.queryActionResult(run.id, qaApi.qaRequestOptions());
    if (context === actionContext && actionRuns.value[turnId] === run) rememberAction(turnId, updated);
  } catch (e) { if (context === actionContext) message.error(`查询幂等回执失败：${errText(e)}`); }
  finally { actionBusy.value = false; }
}
async function restoreActionLocalEffects(turnId: string) {
  const run = actionRuns.value[turnId], context = actionContext;
  if (!run?.can?.restoreLocalEffects || readonly.value || actionBusy.value || actionIssues.value[turnId]) return;
  actionBusy.value = true;
  try {
    const updated = await qaApi.restoreActionLocalEffects(run.id, qaApi.qaRequestOptions());
    if (context === actionContext && actionRuns.value[turnId] === run) rememberAction(turnId, updated);
  } catch (e) { if (context === actionContext) message.error(`恢复本体效果失败：${errText(e)}`); }
  finally { actionBusy.value = false; }
}
usePolling(
  async () => {
    for (const [id, run] of Object.entries(actionRuns.value)) {
      if (actionDispatching(run)) await refreshAction(id, true);
    }
  },
  {
    intervalMs: 5000,
    enabled: () => Object.values(actionRuns.value).some(actionDispatching),
    resetKey: () => actionContext,
  },
);
/* 真接口：范围/口径跟着当前会话（W3）；用户改了才 PATCH（W4），系统提示由后台作为 system 轮次追加 */
let syncing = false, quietSeq = 0, scopeSeq = 0;
onBeforeUnmount(() => { ++scopeSeq; sess.updatingScope.value = false; });
async function setQuiet(s: string, c: string) { const n = ++quietSeq; syncing = true; scope.value = s; caliber.value = c; await nextTick(); if (n === quietSeq) syncing = false; }
const fromSession = (d: { scope: string | null; caliber: string | null }) => setQuiet(sc.normScope(d.scope) || sc.defaultScope(pv.scopeOf), d.caliber ?? '');
watch([scope, caliber], async ([s, c]) => {
  if (syncing || readonly.value || sess.creating.value || sess.loading.value) return;
  if (!sess.real) { tips.value.push(`从这里开始按 ${sc.levelName.value} = ${s}${sc.showCaliber.value ? `、口径 = ${c}` : ''} 回答`); return; }
  const d = sess.detail.value;
  if (!d || (sc.normScope(d.scope) === s && (d.caliber ?? '') === c)) return;
  const n = ++scopeSeq, key = metaContextKey(), id = sess.activeId.value;
  const valid = () => n === scopeSeq && key === metaContextKey() && id === sess.activeId.value && !sess.creating.value && !sess.loading.value && scope.value === s && caliber.value === c;
  sess.updatingScope.value = true;
  try { const result = await qaApi.patchSession(d.id, { scope: s, caliber: c }, qaApi.qaRequestOptions()); if (valid()) sess.detail.value = result; }
  catch (e) { if (valid()) { message.error(`修改范围口径失败：${errText(e)}`); await fromSession(d); } }
  finally { if (n === scopeSeq) sess.updatingScope.value = false; }
});
/* 选项加载完：有会话按会话，否则按默认范围 / 第一个口径（不触发提示和 PATCH） */
watch(metaContextKey, async () => {
  const key = metaContextKey();
  await ensureScopeOptions(sess.real);
  if (key !== metaContextKey()) return;
  const d = sess.real ? sess.detail.value : null;
  if (d) return fromSession(d);
  return setQuiet(sc.defaultScope(pv.scopeOf), sc.caliberOpts.value[0]?.value ?? '');
}, { immediate: true });
if (sess.real) {
  const routeMatchesContext = () => !route.query.ontology || route.query.ontology === currentApiContext().ontologyId;
  watch(() => sess.detail.value, (d) => { if (d) fromSession(d); });
  watch([metaContextKey, () => sess.activeId.value, sess.creating, sess.loading], () => { ++scopeSeq; sess.updatingScope.value = false; }, { flush: 'sync' });
  const q = route.query.session;
  if (routeMatchesContext() && typeof q === 'string' && q) sess.activeId.value = q;
  watch(sess.activeId, id => {
    if (!routeMatchesContext()) return;
    if ((route.query.session ?? '') === id) return;
    router.replace({ query: { ...route.query, session: id || undefined } });
  }, { immediate: true });
  watch(() => [route.query.ontology, route.query.session], ([, value]) => {
    if (!routeMatchesContext()) return;
    sess.activeId.value = typeof value === 'string' ? value : '';
  });
  // Returning from another page must recover turns completed after a stream was cancelled.
  onMounted(() => { if (routeMatchesContext() && !sess.sending.value && !sess.loading.value) void sess.loadDetail(); });
}
/* 真接口（W16）：申请的是点了「申请权限」的那一轮；刷新后（?apply=1 复现）按本会话最后一个未申请的越权轮次 [推断] */
const applyTurn = ref('');
const applying = ref(false);
function openApply(turnId?: string) { if (readonly.value) return; applyTurn.value = turnId ?? ''; apply.value = '1'; }
async function onApplied(v: { scope: string; object: string; reason: string; duration: string }) {
  if (readonly.value || applying.value) return;
  if (!sess.real) { apply.value = ''; applied.value = true; message.success('申请已提交，当前权限尚未变更'); return; }
  const d = sess.detail.value;
  const tid = applyTurn.value || [...(d?.turns ?? [])].reverse().find((t) => t.kind === 'denied' && !t.applied && (!t.code || t.code === 'NO_PERMISSION'))?.id;
  const key = metaContextKey();
  applying.value = true;
  try {
    await qaApi.createPermissionRequest({ scope: v.scope, object: v.object, reason: v.reason, duration: Number.parseInt(v.duration, 10), sourceTurnId: tid ?? null });
    if (key !== metaContextKey() || d?.id !== sess.detail.value?.id) return;
    apply.value = ''; applyTurn.value = '';
    message.success('申请已提交，当前权限尚未变更');
    if (d) await sess.loadDetail(d.id);
    await unifiedWorkbench.value?.refresh();
  } catch (e) { if (key === metaContextKey()) message.error(`提交申请失败：${errText(e)}`); } finally { applying.value = false; }
}

function setConfirmQuery(on: boolean, runId?: string) {
  const q = { ...route.query };
  if (on) { q.confirm = '1'; if (runId) q.run = runId; } else { delete q.confirm; delete q.run; }
  router.replace({ query: q });
}

/** 演示数据里的确认卡字段；真接口（dynamic 开关）时动作类型 / 审批人 / 写回 / 幂等键换成 stage 返回的 action_run */
const DEFAULT_ACTION_PARAMS = '按当前能力目录与已选参数执行';
const DEFAULT_ACTION_TARGET = { kind: '对象', id: 'OBJ-001', label: '当前选中对象' };
function actionFields(run?: qaApi.QaActionRun, suggest?: qaApi.QaActionSuggest) {
  if (sess.real && run) return [
    { label: '动作类型', value: run.action },
    { label: '目标', value: [run.objKind, run.objLabel, run.objId].filter(Boolean).join(' · ') || '—' }, { label: '参数', value: run.paramsUnavailable || run.params || '—' },
    { label: '执行位置', value: run.system ?? '本体内部' },
    { label: '幂等键', value: run.idemKey },
    ...reviewFields(run),
  ];
  return [
    { label: '动作类型', value: run?.action ?? suggest?.name ?? DEFAULT_ACTION },
    { label: '目标', value: run?.objLabel ?? suggest?.stage?.objLabel ?? `${DEFAULT_ACTION_TARGET.kind} · ${DEFAULT_ACTION_TARGET.label}` },
    { label: '参数', value: run?.params ?? (suggest?.params ? JSON.stringify(suggest.params) : DEFAULT_ACTION_PARAMS) },
    { label: '执行位置', value: run?.system ?? '本体内部' },
    { label: '幂等键', value: run?.idemKey ?? 'demo-idem-key' },
  ];
}
const actionBusy = ref(false);
function normalizedParams(params: string | null) {
  if (!params?.trim()) return null;
  try {
    const parsed = JSON.parse(params);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed) && !Object.keys(parsed).length) return null;
    return JSON.stringify(parsed, (_key, value) => value && typeof value === 'object' && !Array.isArray(value)
      ? Object.fromEntries(Object.entries(value).sort(([a], [b]) => a.localeCompare(b))) : value);
  } catch { return params; }
}
function matchesAction(run: qaApi.QaActionRun, action: qaApi.QaActionSuggest) {
  const expected = action.stage;
  return run.typeId === expected.typeId && (run.objKind || null) === (expected.objKind || null) && run.objId === expected.objId
    && normalizedParams(run.params) === normalizedParams(action.params == null ? expected.params : JSON.stringify(action.params))
    && run.alertId !== undefined && run.alertId === (action.decision?.alertId ?? null);
}
/** stage 只保存待确认记录；人工确认后，confirm 按已发布策略提交执行，不另发执行请求。 */
async function runAction(reuseId?: string, suggest?: qaApi.QaActionSuggest, turnId?: string) {
  if (readonly.value || actionBusy.value) return;
  if (sess.real && suggest) {
    const current = sess.detail.value?.turns.find(turn => turn.id === turnId);
    const withoutRun = (value: qaApi.QaActionSuggest) => { const { runId: _runId, ...card } = value; return normalizedParams(JSON.stringify(card)); };
    if (!current || current.kind !== 'answer' || current.answer.card !== 'action'
      || withoutRun(current.answer.action) !== withoutRun(suggest)
      || current.answer.action.runId && suggest.runId && current.answer.action.runId !== suggest.runId) {
      message.warning('动作卡已不属于当前会话或内容已有更新，请从当前对话重新核对。'); return;
    }
    // A detached old click cannot stage again after the canonical card acquired its original run.
    if (current.answer.action.runId) suggest = { ...suggest, runId: current.answer.action.runId };
  }
  const context = `${metaContextKey()}|${sess.activeId.value}`;
  if (sess.real && !reuseId && !suggest) { message.warning('问答动作尚未绑定真实目标，请在动作中心操作'); return; }
  if (suggest && (suggest.canStage === false || !turnId)) { message.warning('该动作执行策略只给建议，不能从问数发起'); return; }
  if (sess.real && suggest && !suggest.runId && suggest.stageVersion !== 1) { message.warning('历史动作卡无法确认是否已执行，请重新提问后发起'); return; }
  if (suggest && !suggest.stage.objId) { message.warning('动作缺少目标对象，请在问题里指明对象后重新提问'); return; }
  if (suggest && !reuseId && !suggest.runId && suggest.dryRun?.passed === false) { message.warning('动作校验未通过，请核对条件后重新提问'); return; }
  const options = qaApi.qaRequestOptions();
  actionBusy.value = true;
  try {
    let run: qaApi.QaActionRun | undefined;
    const runId = reuseId ?? suggest?.runId;
    if (qaApi.actionsReal() && runId) {
      // 重试和刷新只读取原记录，不能重新 stage 或根据旧卡片猜测是否已执行。
      try { run = await qaApi.getAction(runId, options); }
      catch (e) { if (context === `${metaContextKey()}|${sess.activeId.value}`) { message.error(`读取动作状态失败：${errText(e)}`); setConfirmQuery(false); } return; }
    } else if (suggest && !qaApi.actionsReal()) {
      message.warning('动作中心未切到真接口，无法提交');
      return;
    } else if (qaApi.actionsReal()) {
      // X1：打开确认卡前先暂存，确认卡上显示服务端生成的幂等键
      try {
        const d = sess.detail.value;
        const source = { type: '问数' as const, session: d?.id, sessionTitle: d?.title };
        run = suggest && turnId
          ? await qaApi.stageTurnAction(turnId, {}, options)
          : await qaApi.stageAction({ action: suggest?.name ?? DEFAULT_ACTION, source, objKind: DEFAULT_ACTION_TARGET.kind, objId: DEFAULT_ACTION_TARGET.id, objLabel: DEFAULT_ACTION_TARGET.label, params: DEFAULT_ACTION_PARAMS }, options);
      } catch (e) { if (context === `${metaContextKey()}|${sess.activeId.value}`) message.error(`发起失败：${errText(e)}`); return; }
    }
    if (context !== `${metaContextKey()}|${sess.activeId.value}`) return;
    if (run) {
      const originalTurn = sess.detail.value?.turns.find((t) => t.kind === 'answer' && t.answer.card === 'action' && t.answer.action.runId === run?.id);
      turnId ??= originalTurn?.id;
      rememberAction(turnId, run);
      if (sess.real && (!turnId || actionIssues.value[turnId])) {
        const issue = turnId ? actionIssues.value[turnId] : '已恢复原动作状态，请从原对话动作卡核对目标和参数后确认。';
        setConfirmQuery(false); message.warning(issue); return;
      }
      if (run.status !== '待确认' || run.can?.confirm !== true) { setConfirmQuery(false); message.info(run.can?.reasons?.confirm || `动作 ${run.id}：${run.status}`); return; }
      const card = suggest ?? (originalTurn?.kind === 'answer' && originalTurn.answer.card === 'action' ? originalTurn.answer.action : undefined);
      if (card?.dryRun?.passed === false) { setConfirmQuery(false); message.warning('动作校验未通过，请核对条件后重新提问'); return; }
    }
    const confirmTitle = run?.action ?? suggest?.name ?? DEFAULT_ACTION;
    activeActionTitle.value = confirmTitle;
    setConfirmQuery(true, run?.id);
    const ok = await confirm.ask({
      title: confirmTitle,
      tag: '待确认',
      target: run?.objLabel ?? suggest?.stage?.objLabel ?? (sess.real ? '—' : `${DEFAULT_ACTION_TARGET.kind} · ${DEFAULT_ACTION_TARGET.label}`),
      fields: actionFields(run, suggest),
      impact: `确认后按已发布策略提交执行。${run?.system ? '外部结果未知时需先对账。' : '结果会显示在当前对话中。'}`,
      irreversible: !run || !!run.system,
      okText: '确认并执行',
    });
    if (context !== `${metaContextKey()}|${sess.activeId.value}`) return;
    setConfirmQuery(false);
    if (readonly.value) return;
    if (!run) { if (ok) { submitted.value = true; message.success('演示动作已确认'); } return; }
    if (!ok) return;
    try {
      // 关闭确认卡只离开对话框，不撤回已暂存记录；执行只来自“确认并执行”。
      const r = await qaApi.confirmAction(run.id, options);
      if (context !== `${metaContextKey()}|${sess.activeId.value}`) return;
      rememberAction(turnId, r);
      if (turnId && actionIssues.value[turnId]) { message.warning(actionIssues.value[turnId]); return; }
      // The shared timer reads only queued/claimed/executing platform runs; final UNKNOWN stays manual.
      submitted.value = true; submittedRun.value = { id: r.id, approver: r.approver };
      if (actionDispatching(r)) message.info(`动作${actionPhaseText(r)}，结果会显示在当前对话中`);
      else if (r.status === '成功') message.success('动作执行成功');
      else if (r.status === '失败' || r.status === '结果未知') message.warning(`动作${r.status}，请查看当前对话中的状态`);
      else message.info(`已提交（${r.status}），结果会显示在当前对话中`);
    } catch (e) {
      try { const r = await qaApi.getAction(run.id, options); if (context === `${metaContextKey()}|${sess.activeId.value}`) rememberAction(turnId, r); } catch { /* 保留已知状态，避免猜测结果。 */ }
      if (context === `${metaContextKey()}|${sess.activeId.value}`) message.error(`提交请求未确认：${errText(e)}，请核对原动作状态`);
    }
  } finally { actionBusy.value = false; }
}

onMounted(() => {
  if (route.query.task || route.query.confirm !== '1') return;
  const r = route.query.run;
  runAction(typeof r === 'string' && r ? r : undefined);
});
</script>

<template>
  <Teleport v-if="!sess.real" defer to="#page-extra"><a-button ref="sessionListTrigger" size="small" :aria-expanded="sessionListOpen" @click="toggleSessionList">{{ sessionListOpen && !compactQa ? '收起会话列表' : '会话列表' }}</a-button></Teleport>
  <QaUnifiedWorkbench v-if="sess.real" ref="unifiedWorkbench" :applied="applied" :action-runs="actionRuns" :action-issues="actionIssues" :action-busy="actionBusy" @session="acceptUnifiedSession" @refresh-action="(tid: string) => refreshAction(tid)" @query-action="queryActionResult" @restore-local-effects="restoreActionLocalEffects" @suggest="(a?: qaApi.QaActionSuggest, tid?: string) => runAction(undefined, a, tid)" @apply="openApply" />
  <div v-else class="qa-wb">
    <QaSessionPanel v-if="sessionListOpen && !compactQa" @panel="(v) => (panel = v)" />
    <section class="panel qa-center" :aria-busy="sess.creating.value || sess.loading.value" :inert="sess.loading.value">
      <div v-if="pv.active.value" class="qa-pv t-12 c-2">{{ pv.userName.value }} 的数据范围：{{ pvText }}。回答只含范围内的数据，预览中不能追问和发起动作。</div>
      <div v-if="sess.creating.value" class="qa-session-pending" role="status"><a-spin /><span class="t-12 c-2">正在新建会话…</span></div>
      <template v-else>
      <QaConversation :applied="applied" :tips="tips" :action-runs="actionRuns" :action-issues="actionIssues" :action-busy="actionBusy" @refresh-action="(tid: string) => refreshAction(tid)" @query-action="queryActionResult" @restore-local-effects="restoreActionLocalEffects" @suggest="(a?: qaApi.QaActionSuggest, tid?: string) => runAction(undefined, a, tid)" @apply="openApply" />
      <QaComposer v-model:scope="scope" v-model:caliber="caliber" />
      </template>
    </section>
    <QaObjectPanel v-if="!sess.real" :pending="pending" :submitted="submitted" :run="submittedRun" :highlight="highlight" @run="runAction()" @detail="drawer.open('region', REGION_EC.id)" />
  </div>
  <a-drawer v-if="compactQa && !sess.real" :open="sessionListOpen" title="会话列表" width="320" :force-render="true" :body-style="{ padding: 0, display: 'flex', minHeight: 0 }" @close="closeSessionList" @after-open-change="afterSessionListChange"><QaSessionPanel @panel="panel = $event; closeSessionList()" /></a-drawer>
  <QaListDrawer v-if="!sess.real" :panel="panel" @close="panel = ''" @ask="panel = ''" />
  <QaApplyDrawer :open="apply === '1'" :submitting="applying" :readonly="readonly" @close="apply = ''" @submit="onApplied" />
</template>

<style scoped>
.qa-wb { flex: 1; min-height: 0; display: flex; gap: var(--gap); }
.qa-center { flex: 1; background: var(--g3); }
.qa-session-pending { flex: 1; display: flex; align-items: center; justify-content: center; gap: 12px; }
.qa-share { display: flex; gap: 8px; width: 360px; }
.qa-share-tip { margin-top: 8px; }
.qa-pv { flex: none; padding: 8px 16px; border-bottom: var(--border); background: var(--g2); }
</style>
