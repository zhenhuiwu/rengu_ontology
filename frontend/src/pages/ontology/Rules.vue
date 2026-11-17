<script setup lang="ts">
import InfoTip from '@/components/InfoTip.vue';
import { useAssistantCurrentDefinition } from '@/composables/useAssistantDraft';
import AutomationDrawer from './parts/AutomationDrawer.vue';
import { useDefinitionDelete } from '@/composables/useDefinitionDelete';
/**
 * 规则与自动化：左侧规则列表，右侧详情。页签：条件 / 触发方式 / 动作 / 定时运行 / 回放试跑。
 * URL：?rule= 选中项，?tab= 页签，?view=draft 草稿，?ver= 历史版本只读；
 *      回放试跑 ?rrange= ?rver= ?run=1 + ?rpage/rsize。
 * 已发布版本只读，改规则只能“发起变更”进草稿。执行方式受规则和动作策略共同约束。
 * 开关 dynamic 走真接口时（src/api/dynamic.ts）：列表 / 筛选 / 详情与草稿 / 确认人与取值来源 / 近 7 天命中统计 /
 * 回放试跑取后台，“保存到草稿”调 PUT /rules/{id}/draft；否则保持原 mock 逻辑。
 * 变更单（useDraftView / CHANGE_REQUESTS）、动作类型 / 事件类型 / 指标目录仍由各自模块提供。
 */
import { computed, nextTick, reactive, ref, watch, onMounted, onScopeDispose } from 'vue';
import { consumeAssistantPrefill, type AssistantTarget } from '@/api/assistant';
import { fallBackIfDown } from '@/api/fallback';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import AppPagination from '@/components/AppPagination.vue';
import ObjRef from '@/components/ObjRef.vue';
import HoverCard from '@/components/HoverCard.vue';
import { usePagedQuery } from '@/composables/usePagedQuery';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';
import { useReadonly } from '@/composables/useReadonly';
import { paginate } from '@/mock/paginate';
import { fmtInt } from '@/mock/format';
import { metricById as mockMetricById } from '@/mock/metrics';
import { METRIC_LIST } from '@/mock/metricCatalog';
import { actionApi, actionTypes, eventTypes, paramsOf, loadActionParams, loadActionDetail, actionDetailReady, loadSnapshot, snapshotReady, actionContextKey } from '@/api/action';
import { isStaticReal, loadStatic, getObjectTypeMeta, OBJECT_TYPE_LIST } from '@/api/static';
import {
  RULE_DEFS, RULE_DRAFTS, CONFIRMERS, MAPPING_SOURCES, hitsOf, replay, objKindLabel, dedupeReason,
  type RuleDef, type AutoStage,
} from '@/mock/rules';
import RuleDefinitionEditor from './parts/RuleDefinitionEditor.vue';
import RuleScheduleRuns from './parts/RuleScheduleRuns.vue';
import { ruleEventWiring } from './parts/ruleEventWiring';
import { initialLiteral, mappingSourceOptions, mappingText, numericLiteral, ruleMappingSources, validLiteral, validMappingSource } from './parts/ruleMapping';
import { useDraftView, draftOf, forgetTarget } from './parts/useDraftView';
import { useConfirmStore } from '@/stores/confirm';
import { useAppStore } from '@/stores/app';
import { CHANGE_REQUESTS } from '@/mock/changes';
import { currentApiContext, isApiError } from '@/api/http';
import {
  dynamicApi, dynamicContextKey, listRules, getRule, getRulesMeta, saveRuleDraft, createRule, openRuleDraft, discardRuleDraft, removeCRTarget, CR_WRITE, crOpen, crDropEmpty, crErrText, listRuleHits, replayRule,
  type RuleDto, type ReplayDto, type HitDim, type ReplaySampleDto,
  emptyRuleMeta, type RuleDefinitionPatch,
} from '@/api/dynamic';

/** 是否走真接口（开关 dynamic）；构建时确定 */
const REAL_API = dynamicApi.isReal();
/* 目录（动作类型 / 事件类型 / 指标）：action、static 开关各自切到真接口时读它们的接口（只读，src/api/action.ts、static.ts），否则读 mock */
const catTick = ref(0);
const catalogKey = ref('');
const actionCatalogReady = computed(() => !actionApi.isReal() || catalogKey.value === actionContextKey() && snapshotReady());
if (isStaticReal()) watch(dynamicContextKey, () => {
  // Current real rules already receive object/metric labels in rules/meta; retain historical/mock catalogs.
  if (REAL_API && !currentApiContext().ver) return;
  const key = dynamicContextKey(); loadStatic(['metrics', 'objects']).then(() => { if (key === dynamicContextKey()) catTick.value += 1; }, (e) => { if (key === dynamicContextKey() && !fallBackIfDown(e)) console.error('[api] 指标目录加载失败', e); });
}, { immediate: true });
const actionTypeById = (id: string) => { void catTick.value; return actionTypes().find((a) => a.id === id); };
const eventTypeById = (id: string) => { void catTick.value; return eventTypes().find((e) => e.id === id); };
const metricById = (id: string): { name: string } | undefined => {
  void catTick.value;
  return REAL_API && !currentApiContext().ver ? remote.meta.metrics.find(m => m.id === id)
    : isStaticReal() ? METRIC_LIST.find((m) => m.id === id) : mockMetricById(id);
};
/** 真接口失败保留明确错误，不切换为演示规则。 */
const live = computed(() => REAL_API);
const readFail = (e: unknown) => fail(e);
const fail = (e: unknown) => { message.error(isApiError(e) ? crErrText(e) : String(e)); };
/** 真接口状态：列表页、详情（含 draft）、下拉、命中统计、回放结果 */
const remote = reactive({
  items: [] as RuleDto[], total: 0, detail: null as RuleDto | null,
  meta: emptyRuleMeta(),
  hits7: 0,
  replay: null as (ReplayDto & { k: string }) | null,
});
const objectKindLabel = (kind: string) => remote.meta.objects.find(o => o.id === kind)?.name
  || (kind === 'store' || kind === 'product' || kind === 'order' || kind === 'region' ? objKindLabel(kind) : kind) || '对象';
const stripDraft = (d: RuleDto): RuleDef => { const { draft: _d, displayStatus: _s, cr: _c, ...r } = d; return r as RuleDef; };
const EMPTY_RULE: RuleDef = { id: '', name: '', version: 0, status: '已发布', owner: '', desc: '', objKind: '' as RuleDef['objKind'], level: '中', output: '告警', conds: [], logic: '且', expr: '', dedupe: '', cooldown: '', trigger: { kind: '定时', text: '' }, autoStage: { enabled: false, actionTypeId: '', mapping: [], confirmer: '' }, weekly: 0, core: false };
let mounted = true;
onScopeDispose(() => { mounted = false; });

/** 新建 / 修改草稿时记当前时间 */
const nowText = () => {
  const d = new Date(); const p = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
};

const route = useRoute();
const router = useRouter();
const { readonly, reason } = useReadonly();
const q = (k: string) => (typeof route.query[k] === 'string' ? (route.query[k] as string) : '');
const setQ = (patch: Record<string, string | undefined>) => router.replace({ query: { ...route.query, ...patch } });

/** 规则状态取自所在变更单（同 ObjBehaviorAutomation）：草稿中 = 灰，审核中 = 橙 */
function ruleStatus(r: RuleDef): { text: string; badge: 'warning' | 'default'; cr?: string } {
  if (live.value) {
    const x = (r.id === remote.detail?.id ? remote.detail : remote.items.find((i) => i.id === r.id)) as RuleDto | undefined;
    if (x) return { text: x.displayStatus, badge: x.displayStatus === '审核中' ? 'warning' : 'default', cr: x.cr ?? undefined };
  }
  const d = draftOf('rule', r.id);
  if (!d) return { text: r.status === '变更中' ? '草稿中' : r.status, badge: 'default' };
  const st = CHANGE_REQUESTS.find((c) => c.id === d.id)?.status;
  return st === '审核中' ? { text: '审核中', badge: 'warning', cr: d.id } : { text: '草稿中', badge: 'default', cr: d.id };
}

/* 左侧列表 */
const kw = ref('');
const trig = ref('全部');
const stf = ref('全部');
const STATUS_OPTS = computed(() => (live.value ? remote.meta.statuses : ['全部', ...new Set(RULE_DEFS.map((r) => ruleStatus(r).text))]).map((v) => ({ value: v, label: v === '全部' ? '全部状态' : v })));
const filtered = computed(() => RULE_DEFS.filter((r) => (trig.value === '全部' || r.trigger.kind === trig.value)
  && (stf.value === '全部' || ruleStatus(r).text === stf.value)
  && (!kw.value || r.name.includes(kw.value) || r.id.toLowerCase().includes(kw.value.toLowerCase()))));
const LPAGE = REAL_API ? 10 : 16;
const lpage = ref(1);
watch([kw, trig, stf], () => { lpage.value = 1; });
const list = computed<RuleDef[]>(() => (live.value ? remote.items : paginate(filtered.value, { page: lpage.value, size: LPAGE }).items));
const listTotal = computed(() => (live.value ? remote.total : filtered.value.length));
/** 真接口：选中项 = ?rule= 或列表第一条；详情回来前先用列表行（同一份定义）占位 */
/** 列表为空（筛选无结果）时为空串：不请求详情 / 命中 */
const defaultRuleId = ref('');
const realId = computed(() => (route.query.rule as string) || defaultRuleId.value);
const base = computed<RuleDef>(() => {
  if (!live.value) return RULE_DEFS.find((r) => r.id === route.query.rule) ?? RULE_DEFS[0];
  if (remote.detail && remote.detail.id === realId.value) return stripDraft(remote.detail);
  return remote.items.find((r) => r.id === realId.value) ?? EMPTY_RULE;
});
const interfaceOrigin = computed(() => (base.value.trigger as RuleDef['trigger'] & { interfaceOrigin?: { interfaceId: string; ruleId: string } }).interfaceOrigin);
// 切换规则时清掉与上一条规则相关的状态，并清理旧命中链接参数。
const RESET = { view: undefined, hpage: undefined, hsize: undefined, hrange: undefined, hit: undefined, rpage: undefined, rsize: undefined,
  rrange: undefined, rver: undefined, rmode: undefined, run: undefined, drawer: undefined, drawer2: undefined };
const replayOpen = ref(q('tab') === 'replay');
const pick = (id: string) => {
  replayOpen.value = false;
  return router.replace({ query: { ...route.query, ...RESET, tab: q('tab') === 'replay' ? undefined : route.query.tab, rule: id } });
};

const TABS = ['cond', 'info', 'trigger', 'action', 'runs'];
const actionSection = ref('settings'), mappingPage = ref(1);
const mappingViewport = ref<HTMLElement | null>(null);
const { size: mappingSize, measure: measureMappings } = useAdaptivePageSize({ container: mappingViewport, rowHeight: 56, rowSelector: '.ant-table-row', min: 1, initialSize: 1 });
const tab = computed({
  get: () => {
    const t = q('tab');
    if (!TABS.includes(t)) return 'cond';
    if (t === 'runs' && (!live.value || rule.value.trigger.kind !== '定时')) return 'cond';
    return t;
  },
  set: (v) => router.replace({ query: { ...route.query, ...RESET, view: route.query.view, tab: v === 'cond' ? undefined : v } }),
});
function openReplay(ver?: 'cur' | 'draft') {
  if (ver) void setQ({ rver: ver === 'cur' ? undefined : ver, run: undefined, rpage: undefined });
  replayOpen.value = true;
}
function closeReplay() {
  if (running.value) return;
  replayOpen.value = false;
  if (q('tab') === 'replay') void setQ({ tab: undefined });
}
watch(() => q('tab'), (next) => {
  if (next === 'replay') replayOpen.value = true;
});
watch(dynamicContextKey, () => {
  replayOpen.value = false;
});
watch(() => base.value.id, () => {
  if (q('tab') !== 'replay') replayOpen.value = false;
});

/* 草稿：公共 useDraftView('rule')，变更单信息取自变更单本身（R-007 在 CR-0011）；本地只保留规则草稿的改动内容 */
const { draft: draftCR, isDraft, editTip, setView, start, cancel } = useDraftView('rule', () => base.value.id);
const confirm = useConfirmStore();
const changeTarget = ref('');
const openingEdit = ref(false);
async function openChange(name: string) {
  if (openingEdit.value || interfaceOrigin.value) return;
  changeTarget.value = name;
  openingEdit.value = true;
  try { await onChangeOk({ title: `规则编辑：${name}`.slice(0, 40) }); }
  finally { openingEdit.value = false; }
}
const NEW_RULE = '新建规则';
/**
 * 变更弹窗确认。mock：沿用公共 start()。真接口：
 * - CR_WRITE（变更单写接口）：单号以库为准。
 *   新建规则：新建空单 / 选已有单 → POST /rules 带 cr（后台同一事务开草稿 + 登记 isNew 目标和配置行，提交不会 CR_EMPTY）→ start({ join, target })；
 *   发起变更：POST /change-requests 带目标 / POST …/targets 加入（占用他单 409 → “已在 CR-xxxx 中”）→ start() → POST /rules/{id}/draft；
 *   落库失败用 useDraftView.cancel(cr, target) 撤销登记，新建规则失败时删掉刚建的空单。
 * - 未开 CR_WRITE：变更单仍是前端 mock，start() 生成单号后 POST /rules/{id}/draft 落库规则草稿。
 */
async function onChangeOk(opts: { join?: string; title?: string; desc?: string }) {
  if (interfaceOrigin.value && changeTarget.value !== NEW_RULE) return;
  if (!REAL_API) { start(opts); return; }
  if (changeTarget.value === NEW_RULE) { await newRule(opts); return; }
  const id = base.value.id;
  let cr = '';
  try {
    cr = CR_WRITE ? start({ join: await crOpen(opts, { kind: 'rule', id, name: base.value.name }) }) : start(opts);
  } catch (e) { fail(e); return; }
  try {
    await openRuleDraft(id, cr);
    if (realId.value === id) await loadDetail();
  } catch (e) {
    cancel(cr);
    if (CR_WRITE) { // 库里的登记一并撤掉（尽力而为）：新建的单子删掉，加入的单子去掉本规则
      if (opts.join) await removeCRTarget(cr, { kind: 'rule', id }).catch(() => undefined);
      else await crDropEmpty(cr);
    }
    fail(e);
  }
}
const PENDING = '__new_rule__';
/* 新建规则（真接口）：先选对象类型和名称，再进变更弹窗。对象类型取本体（static 真接口 GET /object-types），没有时用 mock 对象类型 */
const newOpen = ref(false);
const newForm = reactive({ name: '', objKind: '' });
const assistantNew = ref<Record<string, unknown> | null>(null);
let assistantForm = '', assistantPage = '', assistantContext = '';
const assistantPending = ref<{ id: string; draft: Record<string, unknown> } | null>(null);
const assistantNotes = reactive<Record<string, string>>({});
function assistantText(draft: Record<string, unknown>, key: string) { return typeof draft[key] === 'string' ? (draft[key] as string).trim() : ''; }
const objKindOptions = computed(() => {
  if (REAL_API) return remote.meta.objects.map(o => ({ value: o.id, label: `${o.name}（${o.id}）` }));
  void catTick.value;
  const real = OBJECT_TYPE_LIST.map((o) => ({ value: o.id, label: `${o.name}（${o.id}）` }));
  return isStaticReal() ? real : (['product', 'store', 'order', 'region'] as const).map((k) => ({ value: k, label: `${objKindLabel(k)}（${k}）` }));
});
function openNew() {
  if (!REAL_API) { openChange(NEW_RULE); return; }
  assistantNew.value = null;
  newForm.name = ''; newForm.objKind = objKindOptions.value[0]?.value ?? '';
  newOpen.value = true;
}
function onNewOk() {
  if (!newForm.objKind) { message.warning('请选择对象类型'); return; }
  newOpen.value = false;
  openChange(NEW_RULE);
}
async function newRule(opts: { join?: string; title?: string; desc?: string }) {
  let cr = '';
  let created = false;
  let rid = '';
  try {
    if (CR_WRITE) { cr = await crOpen(opts); created = !opts.join; }
    else cr = start({ ...opts, target: PENDING }); // mock 单号：先占位登记，规则建好后换成规则编号
    // 默认对象类型由后台取本体里第一个对象类型
    const d = await createRule({ cr, name: newForm.name.trim() || undefined, objKind: newForm.objKind || undefined });
    rid = d.id;
    if (assistantNew.value) { assistantPending.value = { id: d.id, draft: { ...assistantNew.value } }; assistantNew.value = null; }
    start({ join: cr, target: d.id });
    if (!CR_WRITE) cancel(cr, PENDING);
    await loadList();
    router.replace({ query: { ...route.query, ...RESET, rule: d.id, view: 'draft' } });
    message.success(`已新建规则 ${d.id}，请编辑后保存生效`);
  } catch (e) {
    assistantPending.value = null;
    if (rid) cancel(cr, rid);
    if (!CR_WRITE && cr) cancel(cr, PENDING);
    if (created) await crDropEmpty(cr);
    fail(e);
  }
}
async function onDraftDiscard() {
  const cr = draftCR.value!;
  const id = base.value.id;
  const isNewRule = live.value && remote.detail?.id === id && remote.detail.version == null;
  const ok = await confirm.ask({
    title: '放弃编辑', target: `规则 ${base.value.name}（${id}）`, okText: '放弃编辑', danger: true,
    impact: isNewRule ? '这是尚未生效的新规则，放弃后规则将被删除。'
      : '本次修改将被丢弃，已生效规则不受影响。',
  });
  if (!ok) return;
  if (REAL_API && CR_WRITE) {
    try {
      // 一个请求、一个事务：后台先删变更单里的登记和草稿行，再删规则草稿（新规则连规则一起删），不会留下孤儿
      await discardRuleDraft(id, cr.id);
    } catch (e) { fail(e); return; }
    forgetTarget(cr.id, 'rule', id);
    delete edits[id];
    setView('published');
    await loadList();
    if (isNewRule) router.replace({ query: { ...route.query, ...RESET, rule: undefined } });
    else if (realId.value === id) await loadDetail();
    message.success('已放弃本次规则编辑');
    return;
  }
  setView('published');
}
/** 草稿里的改动（自动暂存配置、阈值） */
const edits = reactive<Record<string, { autoStage: AutoStage; thresholds: string[]; definition: RuleDefinitionPatch }>>({});
const savingDraft = ref(false), saveError = ref('');
let definitionSeq = 0;
const draftDef = computed<RuleDef | undefined>(() => {
  if (!draftCR.value) return undefined;
  if (live.value) return remote.detail?.id === base.value.id && remote.detail.draft ? remote.detail.draft : undefined;
  const p = RULE_DRAFTS[base.value.id] ?? {};
  return { ...base.value, ...p, version: p.version ?? base.value.version + 1 };
});
function ensureEdits() {
  const d = draftDef.value!;
  return (edits[d.id] ??= { autoStage: JSON.parse(JSON.stringify(d.autoStage)), thresholds: d.conds.map((c) => c.value), definition: {} });
}
const rule = computed<RuleDef>(() => {
  if (!isDraft.value || !draftDef.value) return base.value;
  const e = edits[base.value.id];
  if (!e) return draftDef.value;
  return { ...draftDef.value, ...e.definition, autoStage: e.autoStage, conds: e.definition.conds ?? draftDef.value.conds.map((c, i) => ({ ...c, value: e.thresholds[i] ?? c.value })) };
});
function receiveAssistantPrefill(notify = false) {
  if (!live.value) return;
  if (readonly.value || newOpen.value || !!draftCR.value || Object.keys(edits).length) { if (notify) message.warning('请先处理当前编辑，再接收助手建议'); return; }
  const prefill = consumeAssistantPrefill('rule' as AssistantTarget, useAppStore().ontologyId);
  if (!prefill) return;
  assistantNew.value = prefill.draft;
  const mode = assistantText(prefill.draft, 'executionMode');
  if (['auto', '自动执行'].includes(mode)) assistantNew.value.executionMode = 'auto';
  if (['confirm', '待确认', '生成待确认'].includes(mode)) assistantNew.value.executionMode = 'confirm';
  newForm.name = assistantText(prefill.draft, 'name').slice(0, 60);
  newForm.objKind = '';
  newOpen.value = true;
  assistantForm = JSON.stringify(newForm); assistantPage = route.fullPath; assistantContext = dynamicContextKey();
  resolveAssistantObject();
}
function resolveAssistantObject() {
  if (actionApi.isReal() && !actionCatalogReady.value) return;
  if (!assistantNew.value || !newOpen.value || assistantPage !== route.fullPath || assistantContext !== dynamicContextKey() || assistantForm !== JSON.stringify(newForm) || newForm.objKind) return;
  const value = assistantText(assistantNew.value, 'objKind');
  const matches = remote.meta.objects.filter(o => [o.id, o.name, o.api].includes(value));
  if (matches.length === 1) newForm.objKind = matches[0].id;
  assistantForm = JSON.stringify(newForm);
  const eventValue = assistantText(assistantNew.value, 'eventType');
  const events = remote.meta.events.filter(e => e.objKind === newForm.objKind && [e.id, e.name].includes(eventValue));
  if (events.length === 1) assistantNew.value.eventType = events[0].id;
  const actionValue = assistantText(assistantNew.value, 'actionType');
  const actions = actionTypes().filter(a => a.status === '已发布' && a.targetKind === newForm.objKind && [a.id, a.name, a.api].includes(actionValue));
  if (actions.length === 1) assistantNew.value.actionType = actions[0].id;
}
function onAssistantEvent(event: Event) { if ((event as CustomEvent).detail?.target === 'rule') receiveAssistantPrefill(true); }
onMounted(() => { window.addEventListener('assistant-prefill', onAssistantEvent); receiveAssistantPrefill(); });
onScopeDispose(() => window.removeEventListener('assistant-prefill', onAssistantEvent));
watch([() => remote.meta.objects, catTick], resolveAssistantObject);
watch([() => remote.detail, () => assistantPending.value, () => remote.meta.events, () => draftDef.value, catTick], () => {
  const pending = assistantPending.value, detail = remote.detail;
  if (!pending || !detail || detail.id !== pending.id || !detail.draft || !draftDef.value) return;
  if (actionApi.isReal() && !actionCatalogReady.value) return;
  if (edits[pending.id]) { assistantPending.value = null; return; }
  const draft = pending.draft, edit = ensureEdits(), kind = assistantText(draft, 'triggerKind');
  if (kind === '事件') {
    const value = assistantText(draft, 'eventType');
    const candidates = remote.meta.events.filter(e => e.objKind === detail.objKind && [e.id, e.name].includes(value));
    edit.definition.trigger = { kind: '事件', eventId: candidates.length === 1 ? candidates[0].id : '', filter: '全部', text: '', enabled: false };
  } else if (kind === '定时') {
    edit.definition.trigger = { kind: '定时', cron: '', timezone: 'Asia/Shanghai', catchupMinutes: 0, text: '', enabled: false };
  }
  const action = assistantText(draft, 'actionType');
  const matches = actionTypes().filter(a => a.status === '已发布' && a.targetKind === detail.objKind && [a.id, a.name, a.api].includes(action));
  if (matches.length === 1) edit.autoStage.actionTypeId = matches[0].id;
  const mode = assistantText(draft, 'executionMode');
  if (['auto', '自动执行'].includes(mode)) edit.autoStage.executionMode = 'auto';
  if (['confirm', '待确认', '生成待确认'].includes(mode)) edit.autoStage.executionMode = 'confirm';
  edit.autoStage.enabled = false;
  assistantNotes[pending.id] = assistantText(draft, 'condition');
  assistantPending.value = null;
});
const definitionEditable = computed(() => isDraft.value && !!draftDef.value && !readonly.value && !interfaceOrigin.value && !savingDraft.value && remote.detail?.displayStatus !== '审核中');
function updateDefinition(patch: RuleDefinitionPatch) {
  if (!definitionEditable.value) return;
  const edit = ensureEdits();
  Object.assign(edit.definition, patch);
  if (patch.output === '通知') {
    edit.autoStage.enabled = false;
    const trigger = edit.definition.trigger ?? rule.value.trigger;
    if (trigger.automation) edit.definition.trigger = { ...trigger, automation: { ...trigger.automation, enabled: false } };
  }
  if (patch.trigger?.automation?.enabled) edit.autoStage.enabled = false;
  if (patch.conds) { edit.thresholds = patch.conds.map(c => c.value); delete edit.definition.expr; }
  if (patch.logic) {
    if (!edit.definition.conds) edit.definition.conds = rule.value.conds.map(c => ({ ...c }));
    delete edit.definition.expr;
  }
  saveError.value = '';
}
const metricBumped = computed(() => {
  const d = draftDef.value; if (!d) return [] as { name: string; from: number; to: number }[];
  return d.conds.flatMap((c, i) => {
    const from = base.value.conds[i]?.metricVer;
    return c.metric && from && c.metricVer && c.metricVer !== from ? [{ name: metricById(c.metric)?.name ?? c.metric, from, to: c.metricVer }] : [];
  }).filter((x, i, a) => a.findIndex((y) => y.name === x.name) === i);
});
async function saveDraft() {
  if (!isDraft.value || !draftDef.value || readonly.value || savingDraft.value) return;
  if (!stageParametersReady.value) { message.warning('请等待动作参数加载完成后保存'); return; }
  if (missingReq.value.length || invalidLiterals.value.length || invalidSources.value.length) { message.warning(saveTip.value); return; }
  const cr = draftCR.value!;
  const id = base.value.id, ctx = dynamicContextKey(), seq = definitionSeq;
  if (REAL_API) {
    const e = ensureEdits();
    savingDraft.value = true; saveError.value = '';
    try {
      const r = await saveRuleDraft(id, { cr: cr.id, autoStage: e.autoStage, thresholds: e.thresholds, ...e.definition });
      if (!mounted || seq !== definitionSeq || ctx !== dynamicContextKey() || id !== base.value.id) return;
      delete edits[id];
      forgetTarget(cr.id, 'rule', id);
      useAppStore().ontologyVersion = r.ver;
      setView('published');
      await loadList();
      if (realId.value === id) await loadDetail();
    } catch (err) { if (mounted && seq === definitionSeq && ctx === dynamicContextKey() && id === base.value.id) { saveError.value = crErrText(err); fail(err); } return; }
    finally { if (mounted && seq === definitionSeq && ctx === dynamicContextKey() && id === base.value.id) savingDraft.value = false; }
  } else cr.changes += 1;
  cr.updatedAt = nowText();
  message.success(REAL_API ? '规则已保存并生效' : `已保存到草稿 ${cr.id}`);
}

/* 条件 */
const condCols = [
  { title: '指标 / 字段', key: 'field' },
  { title: '比较', dataIndex: 'op', width: 80 },
  { title: '阈值', key: 'value', width: 240 },
];

/* 触发方式 */
const evType = computed(() => (rule.value.trigger.eventId ? eventTypeById(rule.value.trigger.eventId) : undefined));
const wiringMetaLoading = ref(false), wiringMetaError = ref(''), wiringMetaKey = ref('');
let wiringMetaSeq = 0;
const wiringEvent = computed(() => wiringMetaKey.value === dynamicContextKey() && !wiringMetaLoading.value && !wiringMetaError.value
  ? remote.meta.events.find(event => event.id === rule.value.trigger.eventId) : undefined);
const eventWiring = computed(() => wiringMetaLoading.value ? null
  : ruleEventWiring(rule.value, wiringEvent.value, !!currentApiContext().ver));
const eventWiringLink = computed(() => !currentApiContext().ver && wiringEvent.value ? {
  path: '/build/ontology/event-types', query: { ontology: currentApiContext().ontologyId ?? undefined, event: wiringEvent.value.id, tab: 'subs' },
} : undefined);
async function refreshWiringMeta() {
  const seq = ++wiringMetaSeq, ctx = dynamicContextKey();
  if (!mounted) return;
  wiringMetaLoading.value = true; wiringMetaError.value = ''; wiringMetaKey.value = '';
  try {
    const meta = await getRulesMeta();
    if (mounted && seq === wiringMetaSeq && ctx === dynamicContextKey()) { remote.meta = meta; wiringMetaKey.value = ctx; }
  } catch (error) { if (mounted && seq === wiringMetaSeq && ctx === dynamicContextKey()) { wiringMetaError.value = crErrText(error); readFail(error); } }
  finally { if (mounted && seq === wiringMetaSeq) wiringMetaLoading.value = false; }
}

/* 动作 */
const actType = computed(() => (rule.value.actionTypeId ? actionTypeById(rule.value.actionTypeId) : undefined));
const actionSummaryError = ref('');
const actionSummaryReady = computed(() => !actionApi.isReal() || !!rule.value.actionTypeId && actionDetailReady(rule.value.actionTypeId));
const actSystem = computed(() => {
  if (!rule.value.actionTypeId) return '未关联动作';
  if (!actionSummaryReady.value) return actionSummaryError.value ? '未取得动作详情' : '正在读取动作配置';
  return actType.value?.system || (actType.value?.sysId ? `${actType.value.sysId}（名称未提供）` : '本体（无外部写回）');
});
const actIdemKey = computed(() => !rule.value.actionTypeId ? '未关联动作' : !actionSummaryReady.value
  ? actionSummaryError.value ? '未取得动作详情' : '正在读取动作配置' : actType.value?.idemKey || '详情未提供幂等键配置');
// 真实接口下草稿是异步拿到的：草稿未到之前先显示已发布内容，避免 ensureEdits 读到空草稿
const stageEdit = computed(() => (isDraft.value && draftDef.value ? ensureEdits().autoStage : rule.value.autoStage));
const stageType = computed(() => (stageEdit.value.actionTypeId ? actionTypeById(stageEdit.value.actionTypeId) : undefined));
const actOptions = computed(() => { void catTick.value; return actionTypes().filter((a) => a.targetKind === rule.value.objKind && a.status !== '草稿').map((a) => ({ value: a.id, label: a.name })); });
const params = computed(() => (stageType.value ? paramsOf(stageType.value) : []));
const paramsKey = ref('');
const stageParametersReady = computed(() => !actionApi.isReal() || !isDraft.value || !stageEdit.value.enabled || !stageEdit.value.actionTypeId || paramsKey.value === `${actionContextKey()}:${stageEdit.value.actionTypeId}:${stageType.value?.version}`);
function needsActionCatalog() {
  return !REAL_API || tab.value === 'action' || tab.value === 'trigger' && rule.value.trigger.kind === '事件'
    || isDraft.value && stageEdit.value.enabled || newOpen.value && !!assistantNew.value || !!assistantPending.value;
}
let catalogSequence = 0, parameterSequence = 0;
function watchRuleCatalog() {
  return watch([actionContextKey, needsActionCatalog], async ([key, needed]) => {
    const sequence = ++catalogSequence;
    if (!needed) return;
    try { await loadSnapshot(); if (mounted && sequence === catalogSequence && key === actionContextKey()) { catalogKey.value = key; catTick.value++; } }
    catch (e) { if (mounted && sequence === catalogSequence && key === actionContextKey()) fail(e); }
  }, { immediate: true });
}
if (actionApi.isReal()) watchRuleCatalog();
let actionSummarySequence = 0;
if (actionApi.isReal()) watch([actionContextKey, () => rule.value.actionTypeId, () => tab.value === 'action' && actionCatalogReady.value], async () => {
  const sequence = ++actionSummarySequence, key = actionContextKey(), id = rule.value.actionTypeId;
  actionSummaryError.value = '';
  if (!id || tab.value !== 'action' || !actionCatalogReady.value) return;
  try { await loadActionDetail(id); }
  catch (error) { if (mounted && sequence === actionSummarySequence && key === actionContextKey() && id === rule.value.actionTypeId) actionSummaryError.value = crErrText(error); }
}, { immediate: true, flush: 'sync' });
if (actionApi.isReal()) watch([actionContextKey, () => stageType.value?.id, () => stageType.value?.version, () => needsActionCatalog() && actionCatalogReady.value], async () => {
  const sequence = ++parameterSequence;
  const id = stageType.value?.id, version = stageType.value?.version, key = actionContextKey();
  if (!id || !needsActionCatalog() || !actionCatalogReady.value) return;
  try { await loadActionParams(id); if (mounted && sequence === parameterSequence && key === actionContextKey() && id === stageType.value?.id && version === stageType.value?.version) paramsKey.value = `${key}:${id}:${version}`; }
  catch (e) { if (mounted && sequence === parameterSequence && key === actionContextKey() && id === stageType.value?.id) fail(e); }
}, { immediate: true, flush: 'sync' });
const mappingRows = computed(() => params.value.map((p) => ({ param: p.name, type: p.type, required: p.required, ...stageEdit.value.mapping.find((m) => m.param === p.name), from: stageEdit.value.mapping.find((m) => m.param === p.name)?.from ?? '' })));
const visibleMappings = computed(() => paginate(mappingRows.value, { page: mappingPage.value, size: mappingSize.value }).items);
watch(() => base.value.id, () => { mappingPage.value = 1; actionSection.value = 'settings'; });
/** 自动暂存开启时，必填参数（*）都要有取值来源才能保存 */
const missingReq = computed(() => (isDraft.value && stageEdit.value.enabled ? mappingRows.value.filter((r) => r.required && !r.from).map((r) => r.param) : []));
const invalidLiterals = computed(() => isDraft.value && stageEdit.value.enabled ? mappingRows.value.filter(r => !validLiteral(r, r.type)).map(r => r.param) : []);
const invalidSources = computed(() => isDraft.value && stageEdit.value.enabled ? mappingRows.value.filter(r => !validMappingSource(r.from, mappingSources.value)).map(r => r.param) : []);
async function showMappingIssue() {
  const id = base.value.id;
  actionSection.value = 'mapping';
  await setQ({ tab: 'action' });
  await nextTick();
  if (!mounted || id !== base.value.id || tab.value !== 'action') return;
  measureMappings();
  const index = mappingRows.value.findIndex(row => missingReq.value.includes(row.param) || invalidLiterals.value.includes(row.param) || invalidSources.value.includes(row.param));
  mappingPage.value = Math.floor(Math.max(0, index) / mappingSize.value) + 1;
}
const saveTip = computed(() => !stageParametersReady.value ? '动作参数加载中，完成后可保存' : missingReq.value.length ? `自动暂存动作缺少必填参数的取值来源：${missingReq.value.join('、')}` : invalidLiterals.value.length ? `固定值类型不正确：${invalidLiterals.value.join('、')}` : invalidSources.value.length ? `取值来源不属于当前触发：${invalidSources.value.join('、')}` : '');
function setMapping(param: string, from: string) {
  const m = ensureEdits().autoStage.mapping, index = m.findIndex(x => x.param === param);
  const row = { param, from, ...(from === '固定值' ? { value: initialLiteral(params.value.find(p => p.name === param)?.type ?? '') } : {}) };
  if (index >= 0) m[index] = row; else m.push(row);
}
function setLiteral(param: string, value: string | number | boolean | null) {
  const row = ensureEdits().autoStage.mapping.find(m => m.param === param);
  if (row?.from === '固定值') row.value = value;
}
function onStageType(id: string) { const s = ensureEdits().autoStage; s.actionTypeId = id; s.mapping = []; }
const mapCols = [{ title: '动作参数', key: 'param', width: '38%' }, { title: '取值来源', key: 'from' }];

/* 命中统计 */
const hits7 = computed(() => (live.value ? remote.hits7 : hitsOf(base.value.id).filter((h) => h.at > '2026-10-18 23:59:59').length));
/**
 * 回放样本的上下文维度（通用 dims；mock/rules 用公共 alertDims() 给出）。
 * 有维度的规则（去重键含维度，如商品×门店）单列“维度”。
 */
type DimRow = { dims?: HitDim[] };
const dimsOf = (h: DimRow): HitDim[] => h.dims ?? [];
const DIM_COL = { title: '维度', key: 'dims', width: 220, ellipsis: true };
const hasDims = (rows: DimRow[]) => rows.some((h) => dimsOf(h).length > 0);
/** 对象列标题 = 对象类型的标题字段（static GET /object-types/{id}/meta 的 titleProp）；拿不到时用对象类型名 */
const titleNames = reactive<Record<string, string>>({});
let titleSeq = 0;
watch([dynamicContextKey, () => base.value.objKind], ([ctx, k]) => {
  const seq = ++titleSeq;
  if (!k || !isStaticReal() || titleNames[k]) return;
  getObjectTypeMeta(k).then((m) => {
    const p = m?.properties?.find((x) => x.key === m.titleProp);
    if (mounted && seq === titleSeq && ctx === dynamicContextKey() && p) titleNames[k] = p.name;
  }, () => { /* 后台没起来 / 无该对象类型：用对象类型名 */ });
}, { immediate: true, flush: 'sync' });
const objTitle = computed(() => titleNames[base.value.objKind] ?? objectKindLabel(base.value.objKind));

/* 回放试跑 */
const HRANGES = [{ label: '近 7 天', value: '7d' }, { label: '近 30 天', value: '30d' }];
const rrange = computed({ get: () => (q('rrange') === '30d' ? '30d' : '7d'), set: (v) => setQ({ rrange: v === '7d' ? undefined : v, run: undefined, rpage: undefined }) });
const rver = computed({ get: () => (q('rver') === 'draft' && draftDef.value ? 'draft' : 'cur'), set: (v) => setQ({ rver: v === 'cur' ? undefined : v, run: undefined, rpage: undefined }) });
const VER_OPTS = computed(() => [{ label: '当前规则', value: 'cur' }, ...(draftDef.value ? [{ label: '草稿', value: 'draft' }] : [])]);
const ran = computed(() => q('run') === '1');
const running = ref(false);
const replayError = ref('');
const rmode = computed({ get: () => q('rmode') === 'events' ? 'events' : q('rmode') === 'snapshot' ? 'snapshot' : base.value.trigger.kind === '事件' ? 'events' : 'snapshot', set: (v) => setQ({ rmode: v, run: undefined, rpage: undefined }) });
const rq = usePagedQuery({ defaultSize: 10, prefix: 'r' });
const replayContextKey = computed(() => `${dynamicContextKey()}|${base.value.id}|${rmode.value}|${rrange.value}|${rver.value}|${JSON.stringify(rver.value === 'draft' ? draftDef.value : base.value)}`);
const replayAnchor = ref<{ context: string; token: string } | null>(null);
const replayKey = computed(() => `${replayContextKey.value}|${rq.page.value}|${rq.size.value}`);
let replaySeq = 0;
async function fetchReplay() {
  const seq = ++replaySeq;
  if (!mounted || !base.value.id || readonly.value) return;
  const k = replayKey.value, ctx = dynamicContextKey();
  const current = () => mounted && seq === replaySeq && ctx === dynamicContextKey() && k === replayKey.value;
  remote.replay = null; replayError.value = '';
  running.value = true;
  try {
    const anchor = replayAnchor.value?.context === replayContextKey.value ? replayAnchor.value.token : undefined;
    const r = await replayRule(base.value.id, rrange.value as '7d' | '30d', rver.value === 'draft' ? 'draft' : 'current', rmode.value, rq.page.value, rq.size.value, anchor);
    if (current()) { replayAnchor.value = { context: replayContextKey.value, token: r.anchor }; remote.replay = { ...r, k }; }
  } catch (e) { if (current()) { replayError.value = isApiError(e) ? crErrText(e) : String(e); readFail(e); } } finally { if (current()) running.value = false; }
}
function runReplay() {
  if (readonly.value) return;
  if (live.value) { replayAnchor.value = null; if (ran.value && rq.page.value === 1) fetchReplay(); else setQ({ run: '1', rpage: undefined }); return; }
  running.value = true; setTimeout(() => { running.value = false; setQ({ run: '1', rpage: undefined }); }, 400);
}
const result = computed(() => (!ran.value ? null : live.value ? (remote.replay?.k === replayKey.value ? remote.replay : null)
  : replay(base.value, rrange.value as '7d' | '30d', rver.value === 'draft')));
const samples = computed(() => live.value ? { items: (remote.replay?.k === replayKey.value ? remote.replay.samples : []) as (ReplaySampleDto & DimRow)[], total: remote.replay?.k === replayKey.value ? remote.replay.total : 0 } : paginate((result.value?.samples ?? []) as (ReplaySampleDto & DimRow)[], { page: rq.page.value, size: rq.size.value }));
const realReplay = computed(() => live.value && remote.replay?.k === replayKey.value ? remote.replay : null);
watch(replayContextKey, () => { replayError.value = ''; replayAnchor.value = null; }, { flush: 'sync' });
const dedupeText = computed(() => (live.value ? remote.replay?.dedupeReason ?? '' : dedupeReason(base.value)));
const sampleCols = computed(() => [
  { title: '时间', dataIndex: 'at', width: 180 },
  { title: objTitle.value, key: 'obj', width: 240, ellipsis: { showTitle: true } },
  ...(hasDims(result.value?.samples ?? []) ? [DIM_COL] : []),
  { title: live.value ? '计算输入' : '命中值', dataIndex: 'value', width: 200, ellipsis: { showTitle: true } },
  { title: live.value ? '条件计算结果' : '与实际命中对比', key: 'diff', width: 220, ellipsis: { showTitle: true } },
]);

const confirmers = computed(() => (live.value ? remote.meta.confirmers : CONFIRMERS));
const mappingSources = computed(() => live.value
  ? ruleMappingSources(rule.value.trigger.kind === '事件'
    ? remote.meta.events.find(event => event.id === rule.value.trigger.eventId)?.fields : [])
  : MAPPING_SOURCES.filter(source => rule.value.trigger.kind !== '定时' || !source.startsWith('事件.')));

// ---- 真接口：按当前选中 / 页签 / 筛选取数，失败给提示 ----
let listSeq = 0;
async function loadList() {
  const seq = ++listSeq, ctx = dynamicContextKey();
  if (!mounted) return;
  try {
    const r = await listRules({ trigger: trig.value, status: stf.value, kw: kw.value, page: lpage.value, size: LPAGE });
    if (mounted && seq === listSeq && ctx === dynamicContextKey()) { remote.items = r.items; remote.total = r.total; if (!defaultRuleId.value) defaultRuleId.value = r.items[0]?.id ?? ''; if (r.page && r.page !== lpage.value) lpage.value = r.page; }
  } catch (e) { if (mounted && seq === listSeq && ctx === dynamicContextKey()) { remote.items = []; readFail(e); } }
}
const guard = <T,>(key: () => string, run: () => Promise<T>, set: (v: T) => void, clear = () => {}) => {
  let seq = 0;
  return async () => {
    const s = ++seq, ctx = dynamicContextKey(); const k = key();
    if (!mounted) return;
    clear(); if (!k) return;
    const current = () => mounted && s === seq && ctx === dynamicContextKey() && k === key();
    try { const v = await run(); if (current()) set(v); } catch (e) { if (current()) readFail(e); }
  };
};
const loadDetail = guard(() => realId.value, () => getRule(realId.value), (v) => { remote.detail = v; }, () => { remote.detail = null; });
const loadOverview = guard(() => realId.value, () => listRuleHits(realId.value, '7d', 1, 1),
  (v) => { remote.hits7 = v.total; });
if (live.value) {
  watch(dynamicContextKey, () => { assistantNew.value = null; assistantPending.value = null; for (const id of Object.keys(assistantNotes)) delete assistantNotes[id]; ++listSeq; ++replaySeq; for (const id of Object.keys(edits)) delete edits[id]; for (const id of Object.keys(titleNames)) delete titleNames[id]; defaultRuleId.value = ''; remote.items = []; remote.total = 0; remote.detail = null; remote.meta = emptyRuleMeta(); remote.hits7 = 0; remote.replay = null; running.value = false; savingDraft.value = false; saveError.value = ''; }, { flush: 'sync' });
  watch(dynamicContextKey, refreshWiringMeta, { immediate: true, flush: 'sync' });
  watch([dynamicContextKey, kw, trig, stf, lpage], loadList, { immediate: true, flush: 'sync' });
  watch([dynamicContextKey, realId], () => { ++definitionSeq; remote.detail = null; remote.hits7 = 0; remote.replay = null; ++replaySeq; running.value = false; savingDraft.value = false; saveError.value = ''; loadDetail(); loadOverview(); }, { immediate: true, flush: 'sync' });
  watch([dynamicContextKey, ran, replayKey, () => remote.detail?.id], () => { if (ran.value && remote.detail?.id === realId.value && remote.replay?.k !== replayKey.value) fetchReplay(); }, { immediate: true, flush: 'sync' });
}
const deletion = useDefinitionDelete('rule', {
  target: () => base.value.id ? { id: base.value.id, name: `${base.value.name}（${base.value.id}）` } : undefined,
  enabled: () => live.value && !readonly.value && !interfaceOrigin.value && !newOpen.value && !draftCR.value && !savingDraft.value && !openingEdit.value,
  context: dynamicContextKey,
  afterDelete: async (id, current) => {
    ++definitionSeq; delete edits[id];
    remote.items = remote.items.filter(item => item.id !== id); remote.detail = null; defaultRuleId.value = '';
    remote.replay = null;
    await setQ({ rule: undefined, view: undefined, hit: undefined });
    if (current()) await loadList();
  },
});
const automationOpen = ref(false);
useAssistantCurrentDefinition('rule', () => realId.value, () => readonly.value || !!interfaceOrigin.value || automationOpen.value || replayOpen.value || newOpen.value || !!draftCR.value || Object.keys(edits).length > 0);
</script>

<template>
  <Teleport defer to="#page-extra">
    <a-button @click="$router.push({name:'business-conditions',query:{ontology:$route.query.ontology}})">业务条件</a-button>
    <a-segmented
      v-if="live"
      aria-label="规则编排视图"
      :value="automationOpen ? 'flow' : 'single'"
      :options="[{ label: '单条规则', value: 'single' }, { label: '自动化编排', value: 'flow' }]"
      @change="(v: string | number) => { automationOpen = v === 'flow'; }"
    />
    <a-tooltip v-if="live && !interfaceOrigin" :title="readonly ? reason : deletion.error.value || (draftCR ? '请先保存或放弃当前编辑' : '删除当前规则')"><a-button danger :disabled="!deletion.allowed.value" :loading="deletion.busy.value" @click="deletion.run">删除</a-button></a-tooltip>
    <a-tooltip :title="reason"><a-button :disabled="readonly" @click="openNew">新建规则</a-button></a-tooltip>
  </Teleport>
  <AutomationDrawer v-model:open="automationOpen" />

  <div class="ru">
    <div class="panel ru-list side-list">
      <div class="ru-filter">
        <a-input-search v-model:value="kw" placeholder="搜索名称" class="ru-kw" />
        <a-select v-model:value="trig" :options="['全部', '定时', '事件'].map((g) => ({ value: g, label: g === '全部' ? '全部触发' : g }))" class="ru-sel" />
        <a-select v-model:value="stf" :options="STATUS_OPTS" class="ru-sel" />
      </div>
      <ul class="ru-items side-list-items">
        <li v-for="r in list" :key="r.id" class="side-list-li">
          <button type="button" class="side-list-item" :class="{ active: r.id === base.id }" @click="pick(r.id)">
            <span class="ru-row side-list-row" :title="`${r.id} · ${r.trigger.kind} · ${objectKindLabel(r.objKind)} · ${r.output}`">
              <span class="t-14 ru-name side-list-name">{{ r.name }}</span>
            </span>
          </button>
        </li>
      </ul>
      <div class="ru-foot side-list-foot">
        <AppPagination v-model:page="lpage" variant="simple" :total="listTotal" :size="LPAGE" unit="条规则" class="ru-pager" empty-text="没有匹配的规则" />
      </div>
    </div>

    <div v-if="!live || realId" class="panel ru-detail">
      <div v-if="isDraft && draftCR" class="ru-draft-banner"><span>正在编辑规则</span><button type="button" class="ui-text-btn" @click="onDraftDiscard">放弃编辑</button></div>
      <div class="ru-head">
        <span class="t-20 fw-600 c-1">{{ rule.name }}</span>
        
        <span class="ru-sp" />
        <span v-if="readonly" class="t-12 c-3">{{ reason }}</span>
        <a-button v-if="!live || realId" @click="openReplay()">回放试跑</a-button>
        <router-link v-if="interfaceOrigin" :to="{ name: 'object-interfaces', query: { ontology: route.query.ontology, ver: route.query.ver, interface: interfaceOrigin.interfaceId, tab: 'rules' } }"><a-button>管理共享规则</a-button></router-link>
        <a-tooltip v-else :title="readonly ? reason : isDraft ? saveTip : ''">
          <a-button v-if="!draftCR || readonly" type="primary" :loading="openingEdit" :disabled="readonly" @click="openChange(`${base.name}（${base.id}）`)">编辑规则</a-button>
          <a-button v-else-if="!isDraft" type="primary" @click="setView('draft')">继续编辑</a-button>
          <a-button v-else type="primary" :loading="savingDraft" :disabled="!stageParametersReady || missingReq.length > 0 || invalidLiterals.length > 0 || invalidSources.length > 0 || !draftDef || (live && !definitionEditable)" @click="saveDraft">保存并生效</a-button>
        </a-tooltip>
        <button v-if="!readonly && (missingReq.length || invalidLiterals.length || invalidSources.length)" type="button" class="ui-text-btn c-warning" :title="saveTip" @click="showMappingIssue">补全参数映射</button>
      </div>
      <a-alert v-if="deletion.error.value || saveError" type="error" :message="deletion.error.value || saveError" show-icon class="ru-save-error" />
      <a-tabs v-model:activeKey="tab" class="ru-tabs">
        <a-tab-pane key="cond" tab="条件" />
        <a-tab-pane key="info" tab="规则信息" />
        <a-tab-pane key="trigger" tab="触发方式" />
        <a-tab-pane key="action" tab="动作" />
        <a-tab-pane v-if="live && rule.trigger.kind === '定时'" key="runs" tab="定时运行" />
      </a-tabs>

      <!-- 条件 -->
      <div v-if="tab === 'cond'" class="ru-body">
        <div v-if="isDraft && metricBumped.length" class="ru-remind t-12">
          <span class="c-warning">条件引用的{{ metricBumped.map((m) => m.name).join('、') }}口径已修改，请回放试跑</span>
          <button type="button" class="ui-text-btn" @click="openReplay('draft')">去回放试跑</button>
        </div>
        <div class="ru-sec t-14 fw-600 ru-ellipsis" :title="rule.desc">{{ rule.desc }}</div>
        <a-alert v-if="assistantNotes[base.id]" type="info" show-icon message="助手建议条件：请在下方选择字段与比较方式" :description="assistantNotes[base.id]" />
        <RuleDefinitionEditor v-if="live" :rule="rule" :meta="remote.meta" :editable="definitionEditable" section="conditions" :condition-changed="!!edits[base.id]?.definition.conds && !edits[base.id]?.definition.expr" @update="updateDefinition" />
        <template v-else>
        <div class="ru-tool">
          <span class="t-12 c-2">以下条件同时满足（{{ rule.logic }}）时命中</span>
          <InfoTip text="指标引用的是已保存的口径，后续修改不会自动跟随" />
          <span class="ru-sp" />
          <a-tooltip :title="editTip"><a-button size="small" :disabled="!isDraft">添加条件</a-button></a-tooltip>
        </div>
        <a-table :columns="condCols" :data-source="rule.conds" :pagination="false" size="middle" :row-key="(r: any) => r.field + r.op">
          <template #bodyCell="{ column, record, index }">
            <template v-if="column.key === 'field'">
              <HoverCard v-if="record.metric" kind="metric" :id="record.metric">{{ record.field }}</HoverCard>
              <span v-else>{{ record.field }}</span>
            </template>
            <template v-else-if="column.key === 'value'">
              <a-input v-if="isDraft" size="small" :value="record.value" class="ru-th" @update:value="(v: string) => (ensureEdits().thresholds[index] = v)" />
              <span v-else class="num">{{ record.value }}</span>
            </template>
          </template>
        </a-table>
        <div class="ru-sec t-14 fw-600">原始表达式</div>
        <template v-if="isDraft && rule.expr !== base.expr">
          <pre class="ru-expr ru-expr-old num t-12 c-3">{{ base.expr }}</pre>
          <pre class="ru-expr num t-12">{{ rule.expr }}<a-tag class="ru-diff">修改</a-tag></pre>
        </template>
        <pre v-else class="ru-expr num t-12">{{ rule.expr }}</pre>
        </template>
      </div>
      <div v-else-if="tab === 'info'" class="ru-body">
        <a-descriptions :column="{ xs: 1, sm: 1, md: 2, lg: 2, xl: 3 }" bordered size="small" class="ru-desc">
          <a-descriptions-item label="去重键">{{ rule.dedupe }}</a-descriptions-item>
          <a-descriptions-item label="冷却">{{ rule.cooldown }}</a-descriptions-item>
          <a-descriptions-item label="命中后">{{ rule.output === '告警' ? `生成${rule.level}级告警，进入告警处理` : '通知负责人（不生成告警）' }}</a-descriptions-item>
          <a-descriptions-item label="对象">{{ objectKindLabel(rule.objKind) }}</a-descriptions-item>
          <a-descriptions-item label="负责人">{{ rule.owner }}</a-descriptions-item>
          <a-descriptions-item v-if="live && rule.output === '通知'" label="通知收件人">{{ remote.meta.notificationRecipients?.find(person => person.id === rule.trigger.notification?.recipientUserId)?.name || rule.owner }}</a-descriptions-item>
          <a-descriptions-item label="近 7 天命中">{{ fmtInt(hits7) }} 次</a-descriptions-item>
        </a-descriptions>
      </div>

      <!-- 触发方式 -->
      <div v-else-if="tab === 'trigger'" class="ru-body">
        <RuleDefinitionEditor v-if="live" :rule="rule" :meta="remote.meta" :editable="definitionEditable" section="trigger" @update="updateDefinition" />
        <div v-if="live && rule.trigger.kind === '事件'" class="ru-event-wiring">
          <a-alert v-if="wiringMetaError || eventWiring" :type="wiringMetaError ? 'error' : eventWiring?.type" :message="wiringMetaError || eventWiring?.title" show-icon />
          <a-space><router-link v-if="eventWiringLink" :to="eventWiringLink"><a-button size="small">配置该事件订阅方</a-button></router-link><a-button v-if="!currentApiContext().ver" size="small" :loading="wiringMetaLoading" @click="refreshWiringMeta">刷新接线状态</a-button></a-space>
        </div>
        <template v-if="!live">
        <div class="ru-tool">
          <a-segmented :value="rule.trigger.kind" :options="['定时', '事件']" size="small" :disabled="!isDraft" />
          <span class="t-12 c-2">{{ rule.trigger.kind === '定时' ? '按计划时间批量计算' : '收到事件后逐条计算，延迟秒级' }}</span>
          <InfoTip text="规则发布后才按新的触发方式运行，草稿里的修改只在回放试跑中生效。" />
          <span class="ru-sp" />
          <a-tooltip :title="editTip"><a-button size="small" :disabled="!isDraft">修改触发方式</a-button></a-tooltip>
        </div>
        <a-descriptions v-if="rule.trigger.kind === '定时'" :column="2" bordered size="small">
          <a-descriptions-item label="计划表达式"><span class="num">{{ rule.trigger.cron }}</span></a-descriptions-item>
          <a-descriptions-item label="含义">{{ rule.trigger.text }}</a-descriptions-item>
          <a-descriptions-item label="时区">Asia/Shanghai（UTC+8）</a-descriptions-item>
          <a-descriptions-item label="错过的运行">不补跑，下一次运行一并计算</a-descriptions-item>
          <a-descriptions-item label="数据依赖">等待当日数据同步完成后再计算，最晚延后 30 分钟</a-descriptions-item>
          <a-descriptions-item label="单次超时">10 分钟，超时记为运行失败并通知负责人</a-descriptions-item>
        </a-descriptions>
        <a-descriptions v-else :column="2" bordered size="small">
          <a-descriptions-item label="订阅事件">{{ evType?.name }}<span class="t-12 c-3 num ru-gap">{{ evType?.api }}</span></a-descriptions-item>
          <a-descriptions-item label="事件来源">{{ evType?.sourceRef }}</a-descriptions-item>
          <a-descriptions-item label="过滤条件"><span class="num">{{ rule.trigger.filter }}</span></a-descriptions-item>
          <a-descriptions-item label="投递保证">{{ evType?.delivery }} · {{ evType?.ordering }}</a-descriptions-item>
          <a-descriptions-item label="事件去重">{{ evType?.dedupKey }}，窗口 {{ evType?.dedupWindow }}</a-descriptions-item>
          <a-descriptions-item label="近 7 天收到">{{ fmtInt(evType?.weekly) }} 条事件，命中 {{ fmtInt(hits7) }} 次</a-descriptions-item>
        </a-descriptions>
        </template>
      </div>

      <div v-else-if="tab === 'runs' && live && rule.trigger.kind === '定时'" class="ru-body"><RuleScheduleRuns :key="base.id" :rule-id="base.id" /></div>

      <!-- 动作 -->
      <div v-else-if="tab === 'action'" class="ru-body ru-act">
        <a-segmented v-model:value="actionSection" :options="[{value:'settings',label:'执行设置'},{value:'mapping',label:'参数映射'},{value:'info',label:'动作信息'}]" class="ru-section-switch" aria-label="动作配置分区" />
        <section v-if="actionSection === 'info'" class="ru-action-section" aria-label="动作信息">
          <h3 class="ru-action-heading">动作信息</h3>
          <dl class="ru-action-summary">
            <div><dt>可执行动作</dt><dd class="ru-action-name" :title="actType?.name">{{ actType ? actType.name : rule.output === '告警' ? '仅生成告警' : '仅发送通知' }}</dd></div>
            <div><dt>外部系统</dt><dd :title="actSystem">{{ actSystem }}</dd></div>
            <div><dt>幂等键</dt><dd class="num" :title="actIdemKey">{{ actIdemKey }}</dd></div>
          </dl>
          <a-alert v-if="actionSummaryError" type="warning" message="动作信息加载失败" :description="actionSummaryError" show-icon />
        </section>
        <section v-else-if="actionSection === 'settings'" class="ru-action-section" aria-label="执行设置">
          <div class="ru-action-section-head">
            <h3 class="ru-action-heading">命中后生成动作</h3>
            <a-tag v-if="!isDraft" class="ru-action-state">{{ stageEdit.enabled ? '已启用' : '未启用' }}</a-tag>
            <a-tooltip v-if="isDraft" :title="editTip">
              <a-switch :checked="stageEdit.enabled" :disabled="rule.output === '通知'" aria-label="命中后生成动作" @change="(v: any) => (ensureEdits().autoStage.enabled = !!v)" />
            </a-tooltip>
          </div>
          <a-form v-if="isDraft" layout="vertical" class="ru-action-form">
            <a-form-item label="动作类型"><a-select :value="stageEdit.actionTypeId || undefined" :options="actOptions" :disabled="!stageEdit.enabled" placeholder="选择动作类型" @change="(v: any) => onStageType(v)" /></a-form-item>
            <a-form-item label="执行方式"><a-select :value="stageEdit.executionMode ?? 'confirm'" :options="[{ value: 'confirm', label: '生成待确认' }, { value: 'auto', label: '自动执行' }]" :disabled="!definitionEditable || !stageEdit.enabled"
              @change="(v: 'confirm' | 'auto') => (ensureEdits().autoStage.executionMode = v)" /></a-form-item>
            <a-form-item v-if="stageEdit.executionMode !== 'auto'" label="确认人"><a-select :value="stageEdit.confirmer || undefined" :options="confirmers.map((c) => ({ value: c, label: c }))" :disabled="!stageEdit.enabled" placeholder="选择确认人"
              @change="(v: any) => (ensureEdits().autoStage.confirmer = v)" /></a-form-item>
            <a-form-item label="有效期"><a-input-number :value="stageEdit.validitySeconds ?? 0" :min="0" :max="86400" :precision="0" :disabled="!definitionEditable || !stageEdit.enabled" addon-after="秒"
              @update:value="(v: number | null) => (ensureEdits().autoStage.validitySeconds = v ?? 0)" /></a-form-item>
          </a-form>
          <dl v-else class="ru-action-settings">
            <div><dt>动作类型</dt><dd>{{ stageType?.name || stageEdit.actionTypeId || '—' }}</dd></div>
            <div><dt>执行方式</dt><dd>{{ stageEdit.executionMode === 'auto' ? '自动执行' : '生成待确认' }}</dd></div>
            <div v-if="stageEdit.executionMode !== 'auto'"><dt>确认人</dt><dd>{{ stageEdit.confirmer || '—' }}</dd></div>
            <div><dt>有效期</dt><dd>{{ stageEdit.validitySeconds ? `${stageEdit.validitySeconds} 秒` : '未设置' }}</dd></div>
          </dl>
        </section>
        <section v-else class="ru-action-section ru-mapping-section" aria-label="参数映射">
          <h3 class="ru-action-heading">参数映射</h3>
          <div ref="mappingViewport" class="ru-table-viewport"><a-table :columns="fitColumns(mapCols)" :data-source="visibleMappings" :pagination="false" size="small" table-layout="fixed" row-key="param" class="ru-map"
            :locale="{ emptyText: stageEdit.actionTypeId ? '暂无参数' : '请选择动作类型' }">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'param'"><div class="ru-map-param" :title="`${record.param} · ${record.type}`">{{ record.param }}<span v-if="record.required" class="c-error"> *</span></div></template>
              <template v-else-if="column.key === 'from'">
                <div v-if="isDraft && stageEdit.enabled" class="ru-mapping-inputs" :class="{ 'ru-mapping-literal': record.from === '固定值' }">
                  <a-select :value="record.from || undefined" :aria-label="`${record.param}取值来源`" placeholder="选择取值来源" allow-clear
                    :options="mappingSourceOptions(record.from, mappingSources)" @change="(v: any) => setMapping(record.param, v ?? '')" />
                  <template v-if="record.from === '固定值'">
                    <span v-if="record.type === '布尔'" class="switch-field"><a-switch :checked="record.value === true" :aria-label="`${record.param}固定值`" @update:checked="(v: boolean) => setLiteral(record.param, v)" /><span class="t-14">{{ record.value === true ? '是' : '否' }}</span></span>
                    <a-input-number v-else-if="numericLiteral(record.type)" :value="record.value" :precision="record.type === '整数' ? 0 : undefined" :aria-label="`${record.param}固定值`" @update:value="(v: number | null) => setLiteral(record.param, v)" />
                    <a-input v-else :value="record.value" placeholder="填写固定值" :aria-label="`${record.param}固定值`" @update:value="(v: string) => setLiteral(record.param, v)" />
                  </template>
                </div>
                <span v-else class="ru-map-value" :title="mappingText(record)" :class="record.from ? 'c-1' : 'c-3'">{{ mappingText(record) || '未映射' }}</span>
              </template>
            </template>
          </a-table></div>
          <AppPagination v-model:page="mappingPage" :size="mappingSize" :total="mappingRows.length" variant="simple" :empty="false" />
        </section>
      </div>

    </div>
  </div>

  <a-drawer v-if="!live || realId" :open="replayOpen" :title="`回放试跑 · ${rule.name}`" :width="'min(880px, 100vw)'" :z-index="1000" :closable="!running" :mask-closable="!running" :keyboard="!running" @close="closeReplay">
    <div class="ru-replay">
      <div v-if="metricBumped.length" class="ru-remind t-12">
        <span class="c-warning">草稿引用的{{ metricBumped.map((m) => m.name).join('、') }}口径已修改，请回放试跑，确认命中变化再发布</span>
      </div>
      <div class="ru-tool">
        <a-segmented v-if="live" v-model:value="rmode" :options="[{ label: '当前数据推演', value: 'snapshot' }, { label: '历史事件回放', value: 'events' }]" size="small" />
        <template v-if="!live || rmode === 'events'">
          <span class="t-12 c-3">时间范围</span>
          <a-segmented v-model:value="rrange" :options="HRANGES" size="small" />
        </template>
        <span class="t-12 c-3">试跑规则</span>
        <a-segmented v-model:value="rver" :options="VER_OPTS" size="small" />
        <a-tooltip :title="reason"><a-button size="small" :loading="running" :disabled="readonly" @click="runReplay">开始试跑</a-button></a-tooltip>
        <span class="ru-sp" />
        <span class="t-12 c-3">只计算条件，不生成告警或动作</span>
      </div>
      <a-alert v-if="replayError" type="error" show-icon :message="replayError" />
      <template v-if="result">
        <template v-if="realReplay">
          <a-alert v-if="realReplay.unknown" type="warning" show-icon :message="`${realReplay.unknown} 个样本缺少有效输入，详见列表`" />
          <div class="ru-stats">
            <div><span class="t-12 c-2">可见样本</span><span class="t-16 fw-600 c-1 num">{{ realReplay.candidates }}</span></div>
            <div><span class="t-12 c-2">已求值</span><span class="t-16 fw-600 c-1 num">{{ realReplay.evaluated }}</span></div>
            <div><span class="t-12 c-2">条件满足</span><span class="t-16 fw-600 c-1 num">{{ realReplay.would }}</span></div>
            <div><span class="t-12 c-2">无法求值</span><span class="t-16 fw-600 c-1 num">{{ realReplay.unknown }}</span></div>
            <div v-if="realReplay.filtered"><span class="t-12 c-2">事件筛选排除</span><span class="t-16 fw-600 c-1 num">{{ realReplay.filtered }}</span></div>
          </div>
          <span class="t-12 c-3">计算于 {{ realReplay.ranAt }} · {{ rver === 'draft' ? '已保存草稿' : '当前规则' }} <InfoTip :text="`${realReplay.notice} 分页固定本次计算时间，有效期10分钟；输入变化需重新试跑。`" /></span>
        </template>
        <div v-else class="ru-stats">
          <div><span class="t-12 c-2">实际命中（当前规则）</span><span class="t-16 fw-600 c-1 num">{{ result.actual }}</span></div>
          <div><span class="t-12 c-2">试跑会命中（{{ rver === 'draft' ? '草稿' : '当前规则' }}）</span><span class="t-16 fw-600 c-1 num">{{ result.would }}</span></div>
          <div><span class="t-12 c-2">新增命中</span><span class="t-16 fw-600 num c-1">{{ result.added }}</span></div>
          <div><span class="t-12 c-2">不再命中</span><span class="t-16 fw-600 num c-1">{{ result.removed }}</span></div>
          <div><span class="t-12 c-2">被去重 <InfoTip :text="`命中数只算会生成告警 / 通知的命中；去重键相同、在冷却期（${base.cooldown}）内的样本列为“被去重”，不计入`" /></span><span class="t-16 fw-600 num c-1">{{ result.deduped }}</span></div>
        </div>
        <div class="ru-replay-table">
          <a-table :columns="sampleCols" :data-source="samples.items" :pagination="false" :scroll="{ x: 760 }" size="middle" row-key="key" :locale="{ emptyText: realReplay?.candidates === 0 ? '没有可见的真实数据样本，无法据此判断规则效果' : '没有条件满足或无法求值的样本' }">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'obj'"><ObjRef :kind="record.objKind" :id="record.objId">{{ record.objLabel }}</ObjRef></template>
              <template v-else-if="column.key === 'dims'"><template v-if="dimsOf(record).length"><template v-for="(dm, i) in dimsOf(record)" :key="`${dm.objKind}:${dm.id}`">{{ i ? '、' : '' }}<ObjRef :kind="dm.objKind" :id="dm.id">{{ dm.label ?? dm.id }}</ObjRef></template></template><span v-else class="c-3">--</span></template>
              <template v-else-if="column.key === 'diff'"><a-badge status="default" :text="record.diff === '被去重' ? `被去重 · ${dedupeText}` : record.diff" /></template>
            </template>
          </a-table>
        </div>
        <AppPagination v-model:page="rq.page.value" v-model:size="rq.size.value" variant="full" :total="samples.total" :default-size="rq.defaultSize" unit="个样本" />
      </template>
      <a-empty v-else class="ru-empty" description="选择时间范围和规则后开始试跑" />
    </div>
  </a-drawer>

  <a-modal v-model:open="newOpen" title="新建规则" ok-text="开始编辑" :z-index="1000" :width="'min(560px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" @ok="onNewOk" @cancel="assistantNew = null">
    <a-form layout="vertical">
      <a-form-item label="对象类型" required><a-select v-model:value="newForm.objKind" :options="objKindOptions" show-search option-filter-prop="label" /></a-form-item>
      <a-form-item label="规则名称"><a-input v-model:value="newForm.name" placeholder="未命名规则" :maxlength="60" /></a-form-item>
      <template v-if="assistantNew">
        <a-form-item label="建议触发方式"><a-select v-model:value="assistantNew.triggerKind" :options="[{ value: '定时', label: '定时' }, { value: '事件', label: '事件' }]" placeholder="请选择触发方式" /></a-form-item>
        <a-form-item v-if="assistantNew.triggerKind === '事件'" label="建议事件"><a-select v-model:value="assistantNew.eventType" :options="remote.meta.events.filter(e => e.objKind === newForm.objKind).map(e => ({ value: e.id, label: `${e.name} · ${e.id}` }))" placeholder="选择已发布事件" /></a-form-item>
        <a-form-item label="建议动作"><a-select v-model:value="assistantNew.actionType" :options="actionTypes().filter(a => a.status === '已发布' && a.targetKind === newForm.objKind).map(a => ({ value: a.id, label: `${a.name} · ${a.id}` }))" placeholder="选择动作" allow-clear /></a-form-item>
        <a-form-item label="建议执行方式"><a-select v-model:value="assistantNew.executionMode" :options="[{ value: 'confirm', label: '生成待确认' }, { value: 'auto', label: '自动执行' }]" placeholder="选择执行方式" /></a-form-item>
      </template>
      <a-form-item v-if="assistantNew" label="助手建议条件（仅作参考）"><a-textarea v-model:value="assistantNew.condition" :rows="3" placeholder="请在下一步选择明确条件" /></a-form-item>
      <p v-if="assistantNew" class="t-12 c-3">进入编辑后请核对触发方式、条件和动作。触发及动作默认停用，需要明确配置并保存。</p>
    </a-form>
  </a-modal>
</template>

<style scoped>
.ru { flex: 1; min-height: 0; display: flex; gap: var(--gap); }
.ru-list { flex: none; align-self: stretch; }
.ru-filter { padding: 12px 12px 8px; display: flex; flex-wrap: wrap; gap: 8px; flex: none; }
.ru-kw { flex: 1 1 100%; min-width: 0; }
.ru-sel { flex: 1; min-width: 0; }
.ru-items { flex: 1; min-height: 0; }
.ru-name { flex: 1; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ru-meta { flex: none; }
.ru-event-wiring { display: grid; gap: 12px; padding: 16px 0; }
.ru-row { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.ru-pager { flex: 1; min-height: 0; }
.ru-detail { flex: 1; min-width: 0; }
.ru-head { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-3); padding: var(--detail-header-padding); flex: none; }
.ru-sp { flex: 1; }
.ru-draft-banner { display: flex; justify-content: space-between; padding: 8px 16px; background: var(--g3); }
.ru-save-error { margin: 0 16px; }
.ru-tabs { padding: 0 var(--detail-inline-padding); flex: none; }
.ru-tabs :deep(.ant-tabs-nav) { margin-bottom: 0; }
.ru-body { flex: 1; min-height: 0; min-width: 0; padding: var(--detail-body-padding); display: flex; flex-direction: column; gap: var(--space-3); }
.ru-ellipsis { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ru-section-switch { align-self: flex-start; flex: none; }
.ru-table-viewport { flex: 1; min-width: 0; min-height: 0; }
.ru-sec { margin-top: 4px; }
.ru-tool { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; flex: none; }
.ru-replay { display: flex; flex-direction: column; gap: 12px; }
.ru-replay-table { min-width: 0; }
.ru-remind { display: flex; align-items: center; gap: 12px; padding: 6px 12px; border: var(--border); border-radius: var(--radius); background: var(--warning-bg); flex: none; }
.ru-diff { margin-left: 8px; }
.ru-expr-old { text-decoration: line-through; margin-bottom: -4px; }
.ru-expr { margin: 0; padding: 8px 12px; background: var(--g2); border: var(--border); border-radius: var(--radius); white-space: pre-wrap; }
.ru-th { width: 200px; }
.ru-gap { margin-left: 8px; }
.ru-action-section { display: flex; flex-direction: column; min-width: 0; min-height: 0; }
.ru-mapping-section { flex: 1; }
.ru-action-heading { margin: 0 0 16px; color: var(--text-1); font-size: var(--fs-14); font-weight: var(--fw-strong); line-height: 22px; }
.ru-action-section-head { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 16px; }
.ru-action-section-head .ru-action-heading { margin: 0; }
.ru-action-state { margin: 0; }
.ru-action-summary, .ru-action-settings { display: grid; gap: 24px; margin: 0; }
.ru-action-summary { grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr) minmax(0, 1fr); padding-bottom: 8px; }
.ru-action-settings { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.ru-action-summary dt, .ru-action-settings dt { margin-bottom: 8px; color: var(--text-3); font-size: var(--fs-12); }
.ru-action-summary dd, .ru-action-settings dd { margin: 0; min-width: 0; color: var(--text-1); font-size: var(--fs-14); line-height: 22px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ru-action-name { font-weight: var(--fw-strong); }
.ru-action-form { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px 24px; }
.ru-action-form :deep(.ant-form-item) { margin: 0; min-width: 0; }
.ru-action-form :deep(.ant-input-number-group-wrapper), .ru-action-form :deep(.ant-input-number) { width: 100%; }
.ru-map :deep(.ant-table-thead > tr > th) { font-size: var(--fs-12); font-weight: var(--fw-strong); color: var(--text-2); }
.ru-map :deep(.ant-table-tbody > tr > td) { padding: 8px 12px; vertical-align: top; }
.ru-map-param, .ru-map-value { display: block; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; line-height: 22px; }
.ru-mapping-inputs { display: grid; gap: 12px; min-width: 0; align-items: center; }
.ru-mapping-literal { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
.ru-mapping-inputs :deep(.ant-input-number) { width: 100%; }
@media (max-width: 1100px) { .ru-action-summary { grid-template-columns: 1fr; gap: 16px; } }
@media (max-width: 768px) { .ru-action-form, .ru-action-settings, .ru-mapping-literal { grid-template-columns: 1fr; } }
.ru-stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 8px; flex: none; }
.ru-stats > div { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; white-space: nowrap; overflow: hidden; padding: 8px 12px; border: var(--border); border-radius: var(--radius); }
.ru-empty { margin-top: 48px; }
.ru-dis { color: var(--g8); opacity: 0.65; cursor: not-allowed; }
.ru-desc :deep(.ant-descriptions-view > table) { width: 100%; table-layout: fixed; }
.ru-desc :deep(.ant-descriptions-item-label) { width: 96px; white-space: nowrap; }
.ru-desc :deep(.ant-descriptions-item-content) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
button.side-list-item { box-sizing: border-box; width: 100%; min-width: 0; max-width: 100%; margin: 0; border: 0; font: inherit; text-align: left; -webkit-appearance: none; appearance: none; }
button.side-list-item:not(.active):not(:hover) { background: transparent; color: var(--g9); }
</style>
