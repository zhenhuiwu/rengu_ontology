<script setup lang="ts">
/**
 * 规则与自动化（三级页面结构）：
 *   第 1 级 目录页（无 ?rule= 且非自动化编排）：全宽规则列表 + 触发/状态/关键词筛选 + 固定 20 条分页。
 *   第 2 级 详情页（?rule=）：名称与状态、一行事实摘要、≤2 个常驻按钮 + 更多菜单、平铺页签（条件 / 触发方式 / 动作 / 定时运行）。
 *   第 3 级 子界面（&sub=edit | &sub=replay | &sub=automation）：编辑规则、回放试跑、自动化编排画布。
 */
import InfoTip from '@/components/InfoTip.vue';
import ActionMenu, { type ActionMenuItem } from '@/components/ActionMenu.vue';
import Disclosure from '@/components/Disclosure.vue';
import StatusDot, { type StatusTone } from '@/components/StatusDot.vue';
import CatalogPage from '@/components/layout/CatalogPage.vue';
import DetailPage, { type DetailTab } from '@/components/layout/DetailPage.vue';
import EntitySwitcher, { type EntitySwitcherItem } from '@/components/layout/EntitySwitcher.vue';
import SubPage from '@/components/layout/SubPage.vue';
import { UnorderedListOutlined } from '@ant-design/icons-vue';
import { useAssistantCurrentDefinition } from '@/composables/useAssistantDraft';
import AutomationDrawer from './parts/AutomationDrawer.vue';
import { useDefinitionDelete } from '@/composables/useDefinitionDelete';

import { computed, nextTick, reactive, ref, watch, onMounted, onScopeDispose } from 'vue';
import { consumeAssistantPrefill, type AssistantTarget } from '@/api/assistant';
import { fallBackIfDown } from '@/api/fallback';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import AppPagination from '@/components/AppPagination.vue';
import ObjRef from '@/components/ObjRef.vue';
import HoverCard from '@/components/HoverCard.vue';
import { usePagedQuery } from '@/composables/usePagedQuery';
import { DEFAULT_PAGE_SIZE, useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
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

const REAL_API = dynamicApi.isReal();
const catTick = ref(0);
const catalogKey = ref('');
const actionCatalogReady = computed(() => !actionApi.isReal() || (catalogKey.value === actionContextKey() && snapshotReady()));
if (isStaticReal()) watch(dynamicContextKey, () => {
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

const live = computed(() => REAL_API);
const readFail = (e: unknown) => fail(e);
const fail = (e: unknown) => { message.error(isApiError(e) ? crErrText(e) : String(e)); };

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

const nowText = () => {
  const d = new Date(); const p = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
};

const route = useRoute();
const router = useRouter();
const { readonly, reason } = useReadonly();
const q = (k: string) => (typeof route.query[k] === 'string' ? (route.query[k] as string) : '');
const navigate = (query: Record<string, any>, push = false) =>
  (push && router.push ? router.push({ query }) : router.replace({ query }));
const setQ = (patch: Record<string, string | undefined>, push = false) => navigate({ ...route.query, ...patch }, push);

const statusTone = (text?: string): StatusTone => (
  text === '审核中' || text === '草稿中' ? (text === '审核中' ? 'warning' : 'draft')
    : text === '已停用' ? 'draft' : 'normal'
);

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

/* 第 1 级目录筛选与固定 20 条分页 */
const kw = ref('');
const trig = ref('全部');
const stf = ref('全部');
const STATUS_OPTS = computed(() => (live.value ? remote.meta.statuses : ['全部', ...new Set(RULE_DEFS.map((r) => ruleStatus(r).text))]).map((v) => ({ value: v, label: v === '全部' ? '全部状态' : v })));
const filtered = computed(() => RULE_DEFS.filter((r) => (trig.value === '全部' || r.trigger.kind === trig.value)
  && (stf.value === '全部' || ruleStatus(r).text === stf.value)
  && (!kw.value || r.name.includes(kw.value) || r.id.toLowerCase().includes(kw.value.toLowerCase()))));
const LPAGE = DEFAULT_PAGE_SIZE ?? 20;
const listSize = ref(LPAGE);
const lpage = ref(1);
watch([kw, trig, stf, listSize], () => { lpage.value = 1; });
const list = computed<RuleDef[]>(() => (live.value ? remote.items : paginate(filtered.value, { page: lpage.value, size: listSize.value }).items));
const listTotal = computed(() => (live.value ? remote.total : filtered.value.length));

/* 默认直接展示第一条规则详情（空库或 ?mode=list 进入全宽目录） */
const firstId = ref('');
const extraMounted = ref(false);
onMounted(() => {
  extraMounted.value = typeof document !== 'undefined' && !!document.getElementById('page-extra');
});
const listMode = computed(() => q('mode') === 'list');
const returnId = computed(() => q('rule') || firstId.value || (!live.value ? RULE_DEFS[0]?.id ?? '' : ''));
const realId = computed(() =>
  q('rule') || (!listMode.value && q('sub') !== 'automation' ? (firstId.value || (!live.value ? RULE_DEFS[0]?.id ?? '' : '')) : ''),
);
const base = computed<RuleDef>(() => {
  if (!realId.value) return EMPTY_RULE;
  if (!live.value) return RULE_DEFS.find((r) => r.id === realId.value) ?? EMPTY_RULE;
  if (remote.detail && remote.detail.id === realId.value) return stripDraft(remote.detail);
  return remote.items.find((r) => r.id === realId.value) ?? EMPTY_RULE;
});
const interfaceOrigin = computed(() => (base.value.trigger as RuleDef['trigger'] & { interfaceOrigin?: { interfaceId: string; ruleId: string } }).interfaceOrigin);
const RESET = { sub: undefined, view: undefined, hpage: undefined, hsize: undefined, hrange: undefined, hit: undefined, rpage: undefined, rsize: undefined,
  rrange: undefined, rver: undefined, rmode: undefined, run: undefined, drawer: undefined, drawer2: undefined };
const replayOpen = ref(q('tab') === 'replay' || q('sub') === 'replay');
const replaySubOpen = computed(() => !!realId.value && (q('sub') === 'replay' || q('tab') === 'replay' || replayOpen.value));
const editSubOpen = computed(() => !!realId.value && q('sub') === 'edit');
const automationOpen = computed({
  get: () => q('sub') === 'automation',
  set: (v: boolean) => { void setQ({ sub: v ? 'automation' : undefined }, true); },
});

const pick = (id: string) => {
  replayOpen.value = false;
  return navigate({ ...route.query, ...RESET, mode: undefined, tab: undefined, rule: id }, true);
};
const toCatalog = () => {
  replayOpen.value = false;
  return navigate({ ...route.query, ...RESET, mode: 'list', tab: undefined, rule: undefined }, true);
};

const TABS = ['cond', 'trigger', 'action', 'runs'];
const mappingPage = ref(1);
const mappingViewport = ref<HTMLElement | null>(null);
const { size: mappingSize, measure: measureMappings } = useAdaptivePageSize({ container: mappingViewport, rowHeight: 56, rowSelector: '.ant-table-row', min: 1, initialSize: 1 });
const tab = computed({
  get: () => {
    const t = q('tab');
    if (!TABS.includes(t)) return 'cond';
    if (t === 'runs' && (!live.value || rule.value.trigger.kind !== '定时')) return 'cond';
    return t;
  },
  set: (v) => navigate({ ...route.query, ...RESET, ...(realId.value ? { rule: realId.value } : {}), mode: undefined, view: route.query.view, tab: v === 'cond' ? undefined : v }),
});

function openReplay(ver?: 'cur' | 'draft') {
  replayOpen.value = true;
  void setQ({ ...(realId.value ? { rule: realId.value } : {}), mode: undefined, sub: 'replay', ...(ver ? { rver: ver === 'cur' ? undefined : ver, run: undefined, rpage: undefined } : {}) }, true);
}
function closeReplay() {
  if (running.value) return;
  replayOpen.value = false;
  if (q('sub') === 'replay' || q('tab') === 'replay') void setQ({ sub: undefined, tab: q('tab') === 'replay' ? undefined : route.query.tab as string | undefined }, true);
}
watch(() => [q('tab'), q('sub')], ([t, s]) => {
  replayOpen.value = t === 'replay' || s === 'replay';
});
watch(dynamicContextKey, () => {
  replayOpen.value = false;
});
watch(() => base.value.id, () => {
  if (q('tab') !== 'replay' && q('sub') !== 'replay') replayOpen.value = false;
});

/* 草稿与变更单 */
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
async function onChangeOk(opts: { join?: string; title?: string; desc?: string }) {
  if (interfaceOrigin.value && changeTarget.value !== NEW_RULE) return;
  if (!REAL_API) {
    start(opts);
    void setQ({ ...(realId.value ? { rule: realId.value } : {}), mode: undefined, view: 'draft', sub: 'edit' }, true);
    return;
  }
  if (changeTarget.value === NEW_RULE) { await newRule(opts); return; }
  const id = base.value.id;
  let cr = '';
  try {
    cr = CR_WRITE ? start({ join: await crOpen(opts, { kind: 'rule', id, name: base.value.name }) }) : start(opts);
  } catch (e) { fail(e); return; }
  try {
    await openRuleDraft(id, cr);
    if (realId.value === id) await loadDetail();
    void setQ({ ...(realId.value ? { rule: realId.value } : {}), mode: undefined, view: 'draft', sub: 'edit' }, true);
  } catch (e) {
    cancel(cr);
    if (CR_WRITE) {
      if (opts.join) await removeCRTarget(cr, { kind: 'rule', id }).catch(() => undefined);
      else await crDropEmpty(cr);
    }
    fail(e);
  }
}
const PENDING = '__new_rule__';
const newOpen = ref(false);
const newForm = reactive({ name: '', objKind: '' });
const assistantNew = ref<Record<string, unknown> | null>(null);
let assistantForm = '', assistantPage = '', assistantContext = '';
const assistantPending = ref<{ id: string; draft: Record<string, unknown> } | null>(null);
const assistantNotes = reactive<Record<string, string>>({});
function assistantText(draft: Record<string, unknown>, key: string) { return typeof draft[key] === 'string' ? (draft[key] as string).trim() : ''; }
const objKindOptions = computed(() => {
  if (REAL_API) return remote.meta.objects.map(o => ({ value: o.id, label: o.name }));
  void catTick.value;
  const real = OBJECT_TYPE_LIST.map((o) => ({ value: o.id, label: o.name }));
  return isStaticReal() ? real : (['product', 'store', 'order', 'region'] as const).map((k) => ({ value: k, label: objKindLabel(k) }));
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
    else cr = start({ ...opts, target: PENDING });
    const d = await createRule({ cr, name: newForm.name.trim() || undefined, objKind: newForm.objKind || undefined });
    rid = d.id;
    if (assistantNew.value) { assistantPending.value = { id: d.id, draft: { ...assistantNew.value } }; assistantNew.value = null; }
    start({ join: cr, target: d.id });
    if (!CR_WRITE) cancel(cr, PENDING);
    await loadList();
    void navigate({ ...route.query, ...RESET, rule: d.id, view: 'draft', sub: 'edit' }, true);
    message.success(`已新建规则，请编辑后保存生效`);
  } catch (e) {
    assistantPending.value = null;
    if (rid) cancel(cr, rid);
    if (!CR_WRITE && cr) cancel(cr, PENDING);
    if (created) await crDropEmpty(cr);
    fail(e);
  }
}
async function onDraftDiscard() {
  const cr = draftCR.value;
  if (!cr) return;
  const id = base.value.id;
  const isNewRule = live.value && remote.detail?.id === id && remote.detail.version == null;
  const ok = await confirm.ask({
    title: '放弃编辑', target: `规则 ${base.value.name || id}`, okText: '放弃编辑', danger: true,
    impact: isNewRule ? '这是尚未生效的新规则，放弃后规则将被删除。'
      : '本次修改将被丢弃，已生效规则不受影响。',
  });
  if (!ok) return;
  if (REAL_API && CR_WRITE) {
    try {
      await discardRuleDraft(id, cr.id);
    } catch (e) { fail(e); return; }
    forgetTarget(cr.id, 'rule', id);
    delete edits[id];
    setView('published');
    await loadList();
    if (isNewRule) void navigate({ ...route.query, ...RESET, rule: undefined, sub: undefined, view: undefined });
    else {
      if (realId.value === id) await loadDetail();
      void setQ({ sub: undefined });
    }
    message.success('已放弃本次规则编辑');
    return;
  }
  delete edits[id];
  setView('published');
  void setQ({ sub: undefined });
}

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
const hasUnsavedEdits = computed(() => {
  if (!isDraft.value || !base.value.id || !edits[base.value.id] || !draftDef.value) return false;
  const e = edits[base.value.id];
  const initial = { autoStage: draftDef.value.autoStage, thresholds: draftDef.value.conds.map((c) => c.value), definition: {} };
  return JSON.stringify(e) !== JSON.stringify(initial);
});
async function closeEditSub() {
  if (savingDraft.value) return;
  if (hasUnsavedEdits.value) {
    const ok = await confirm.ask({ title: '离开规则编辑', target: rule.value.name || base.value.id, okText: '放弃未保存改动', danger: true, impact: '未点击保存的改动将会丢失。' });
    if (!ok) return;
    delete edits[base.value.id];
  }
  void setQ({ sub: undefined }, true);
}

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
      if (editSubOpen.value) void setQ({ sub: undefined });
    } catch (err) { if (mounted && seq === definitionSeq && ctx === dynamicContextKey() && id === base.value.id) { saveError.value = crErrText(err); fail(err); } return; }
    finally { if (mounted && seq === definitionSeq && ctx === dynamicContextKey() && id === base.value.id) savingDraft.value = false; }
  } else {
    cr.changes += 1;
    void setQ({ sub: undefined });
  }
  cr.updatedAt = nowText();
  message.success(REAL_API ? '规则已保存并生效' : `已保存到草稿 ${cr.id}`);
}

/* 条件 */
const condCols = [
  { title: '指标 / 字段', key: 'field' },
  { title: '比较', dataIndex: 'op', width: 80 },
  { title: '阈值', key: 'value', width: 240 },
];
const condRowKey = (r: { field: string; op: string }) => `${r.field}:${r.op}`;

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
const actionSummaryReady = computed(() => !actionApi.isReal() || (!!rule.value.actionTypeId && actionDetailReady(rule.value.actionTypeId)));
const actSystem = computed(() => {
  if (!rule.value.actionTypeId) return '未关联动作';
  if (!actionSummaryReady.value) return actionSummaryError.value ? '未取得动作详情' : '正在读取动作配置';
  return actType.value?.system || (actType.value?.sysId ? `${actType.value.sysId}（名称未提供）` : '本体（无外部写回）');
});
const actIdemKey = computed(() => !rule.value.actionTypeId ? '未关联动作' : !actionSummaryReady.value
  ? actionSummaryError.value ? '未取得动作详情' : '正在读取动作配置' : actType.value?.idemKey || '详情未提供幂等键配置');
const stageEdit = computed(() => (isDraft.value && draftDef.value ? ensureEdits().autoStage : rule.value.autoStage));
const stageType = computed(() => (stageEdit.value.actionTypeId ? actionTypeById(stageEdit.value.actionTypeId) : undefined));
const actOptions = computed(() => { void catTick.value; return actionTypes().filter((a) => a.targetKind === rule.value.objKind && a.status !== '草稿').map((a) => ({ value: a.id, label: a.name })); });
const params = computed(() => (stageType.value ? paramsOf(stageType.value) : []));
const paramsKey = ref('');
const stageParametersReady = computed(() => !actionApi.isReal() || !isDraft.value || !stageEdit.value.enabled || !stageEdit.value.actionTypeId || paramsKey.value === `${actionContextKey()}:${stageEdit.value.actionTypeId}:${stageType.value?.version}`);
function needsActionCatalog() {
  return !REAL_API || tab.value === 'action' || (tab.value === 'trigger' && rule.value.trigger.kind === '事件')
    || (isDraft.value && stageEdit.value.enabled) || (newOpen.value && !!assistantNew.value) || !!assistantPending.value;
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

const TYPE_DISPLAY: Record<string, string> = {
  字符串: '文本', string: '文本', text: '文本', 文本: '长文本', long_text: '长文本',
  整数: '整数', int: '整数', integer: '整数', 小数: '小数', decimal: '小数', number: '小数',
  布尔: '是/否', boolean: '是/否', bool: '是/否', 枚举: '枚举选项', 枚举列表: '枚举多选',
  日期: '日期', date: '日期', 日期时间: '日期时间', timestamp: '日期时间', datetime: '日期时间',
};
const formatParamType = (t?: string) => (t ? (TYPE_DISPLAY[t] ?? t) : '—');
const mappingRows = computed(() => params.value.map((p) => ({ param: p.name, type: p.type, required: p.required, ...stageEdit.value.mapping.find((m) => m.param === p.name), from: stageEdit.value.mapping.find((m) => m.param === p.name)?.from ?? '' })));
const visibleMappings = computed(() => paginate(mappingRows.value, { page: mappingPage.value, size: mappingSize.value }).items);
watch(() => base.value.id, () => { mappingPage.value = 1; });

const missingReq = computed(() => (isDraft.value && stageEdit.value.enabled ? mappingRows.value.filter((r) => r.required && !r.from).map((r) => r.param) : []));
const invalidLiterals = computed(() => (isDraft.value && stageEdit.value.enabled ? mappingRows.value.filter(r => !validLiteral(r, r.type)).map(r => r.param) : []));
const invalidSources = computed(() => (isDraft.value && stageEdit.value.enabled ? mappingRows.value.filter(r => !validMappingSource(r.from, mappingSources.value)).map(r => r.param) : []));
async function showMappingIssue() {
  const id = base.value.id;
  await setQ({ sub: 'edit' });
  await nextTick();
  if (!mounted || id !== base.value.id) return;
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

/* 命中统计与样本 */
const hits7 = computed(() => (live.value ? remote.hits7 : hitsOf(base.value.id).filter((h) => h.at > '2026-10-18 23:59:59').length));
type DimRow = { dims?: HitDim[] };
const dimsOf = (h: DimRow): HitDim[] => h.dims ?? [];
const DIM_COL = { title: '维度', key: 'dims', width: 220, ellipsis: true };
const hasDims = (rows: DimRow[]) => rows.some((h) => dimsOf(h).length > 0);
const titleNames = reactive<Record<string, string>>({});
let titleSeq = 0;
watch([dynamicContextKey, () => base.value.objKind], ([ctx, k]) => {
  const seq = ++titleSeq;
  if (!k || !isStaticReal() || titleNames[k]) return;
  getObjectTypeMeta(k).then((m) => {
    const p = m?.properties?.find((x) => x.key === m.titleProp);
    if (mounted && seq === titleSeq && ctx === dynamicContextKey() && p) titleNames[k] = p.name;
  }, () => { /* 无对象元数据时回落显示类型名 */ });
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
const rq = usePagedQuery({ defaultSize: LPAGE, prefix: 'r' });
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
const realReplay = computed(() => (live.value && remote.replay?.k === replayKey.value ? remote.replay : null));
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

let listSeq = 0;
async function loadList() {
  const seq = ++listSeq, ctx = dynamicContextKey();
  if (!mounted) return;
  try {
    const r = await listRules({ trigger: trig.value, status: stf.value, kw: kw.value, page: lpage.value, size: listSize.value });
    if (mounted && seq === listSeq && ctx === dynamicContextKey()) {
      remote.items = r.items; remote.total = r.total;
      if (r.items[0]?.id && !firstId.value) firstId.value = r.items[0].id;
      if (r.page && r.page !== lpage.value) lpage.value = r.page;
    }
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
  watch(dynamicContextKey, () => {
    assistantNew.value = null; assistantPending.value = null;
    firstId.value = '';
    for (const id of Object.keys(assistantNotes)) delete assistantNotes[id];
    ++listSeq; ++replaySeq;
    for (const id of Object.keys(edits)) delete edits[id];
    for (const id of Object.keys(titleNames)) delete titleNames[id];
    remote.items = []; remote.total = 0; remote.detail = null; remote.meta = emptyRuleMeta(); remote.hits7 = 0; remote.replay = null;
    running.value = false; savingDraft.value = false; saveError.value = '';
  }, { flush: 'sync' });
  watch(dynamicContextKey, refreshWiringMeta, { immediate: true, flush: 'sync' });
  watch([dynamicContextKey, kw, trig, stf, lpage, listSize], loadList, { immediate: true, flush: 'sync' });
  watch([dynamicContextKey, realId], () => {
    ++definitionSeq; remote.detail = null; remote.hits7 = 0; remote.replay = null; ++replaySeq;
    running.value = false; savingDraft.value = false; saveError.value = '';
    loadDetail(); loadOverview();
  }, { immediate: true, flush: 'sync' });
  watch([dynamicContextKey, ran, replayKey, () => remote.detail?.id], () => { if (ran.value && remote.detail?.id === realId.value && remote.replay?.k !== replayKey.value) fetchReplay(); }, { immediate: true, flush: 'sync' });
}

const deletion = useDefinitionDelete('rule', {
  target: () => base.value.id ? { id: base.value.id, name: `${base.value.name}（${base.value.id}）` } : undefined,
  enabled: () => live.value && !readonly.value && !interfaceOrigin.value && !newOpen.value && !draftCR.value && !savingDraft.value && !openingEdit.value,
  context: dynamicContextKey,
  afterDelete: async (id, current) => {
    ++definitionSeq; delete edits[id];
    if (firstId.value === id) firstId.value = '';
    remote.items = remote.items.filter(item => item.id !== id); remote.detail = null;
    remote.replay = null;
    await setQ({ rule: undefined, sub: undefined, view: undefined, hit: undefined });
    if (current()) await loadList();
  },
});

const catalogColumns = [
  { title: '规则名称', key: 'name', width: '20%', ellipsis: true },
  { title: '适用对象', key: 'objKind', width: '11%', ellipsis: true },
  { title: '触发方式', key: 'trigger', width: '18%', ellipsis: true },
  { title: '命中处理', key: 'output', width: '11%' },
  { title: '负责人', key: 'owner', width: '9%', ellipsis: true },
  { title: '备注', key: 'desc', width: '20%', ellipsis: true },
  { title: '状态', key: 'status', width: '11%' },
];
const customCatalogRow = (record: RuleDef) => ({ onClick: () => void pick(record.id), class: 'ru-click-row' });

const headerFacts = computed(() => [
  ['适用对象', objectKindLabel(rule.value.objKind)],
  ['触发方式', rule.value.trigger.kind],
  ['命中处理', rule.value.output === '告警' ? `${rule.value.level}级告警` : '站内通知'],
  ['去重与冷却', [rule.value.dedupe, rule.value.cooldown].filter(Boolean).join(' · ') || '—'],
  ['近 7 天命中', `${fmtInt(hits7.value)} 次`],
  ['负责人', rule.value.owner || '—'],
]);
const switcherItems = computed<EntitySwitcherItem[]>(() => list.value.map((r) => {
  const st = ruleStatus(r);
  return {
    id: r.id,
    name: r.name || '未命名规则',
    group: objectKindLabel(r.objKind),
    countText: r.trigger.kind,
    statusText: st.text,
    statusTone: statusTone(st.text),
  };
}));
const detailTabs = computed<DetailTab[]>(() => [
  { key: 'cond', label: '条件', count: rule.value.conds.length || undefined },
  { key: 'trigger', label: '触发方式' },
  { key: 'action', label: '动作' },
  ...(live.value && rule.value.trigger.kind === '定时' ? [{ key: 'runs', label: '定时运行' }] : []),
]);

const moreMenuItems = computed<ActionMenuItem[]>(() => [
  ...(live.value ? [{ key: 'automation', label: '自动化编排' }] : []),
  { key: 'copy', label: '复制规则标识', disabled: !base.value.id },
  ...(draftCR.value ? [{ key: 'discard', label: '放弃当前草稿', danger: true }] : []),
  ...(live.value && !interfaceOrigin.value ? [{
    key: 'delete', label: '删除规则', danger: true,
    disabled: !deletion.allowed.value || deletion.busy.value,
    tip: readonly.value ? reason.value : deletion.error.value || (draftCR.value ? '请先保存或放弃当前草稿' : ''),
  }] : []),
]);

async function copyIdentifier() {
  if (!base.value.id) return;
  try {
    await navigator.clipboard?.writeText(base.value.id);
    message.success('已复制规则标识');
  } catch {
    message.info(`规则标识：${base.value.id}`);
  }
}
function onMoreSelect(key: string) {
  if (key === 'automation') { automationOpen.value = true; return; }
  if (key === 'copy') { void copyIdentifier(); return; }
  if (key === 'discard') { void onDraftDiscard(); return; }
  if (key === 'delete') deletion.run();
}

const canSaveDraft = computed(() => stageParametersReady.value
  && missingReq.value.length === 0
  && invalidLiterals.value.length === 0
  && invalidSources.value.length === 0
  && !!draftDef.value
  && (!live.value || definitionEditable.value));

/* 模板事件辅助（保持模板内纯 JS） */
const setMockThreshold = (index: number, value: unknown) => { ensureEdits().thresholds[index] = String(value ?? ''); };
const setStageEnabled = (value: unknown) => { ensureEdits().autoStage.enabled = !!value; };
const setStageActionType = (value: unknown) => onStageType(String(value ?? ''));
const setStageExecMode = (value: unknown) => { ensureEdits().autoStage.executionMode = value as 'confirm' | 'auto'; };
const setStageConfirmer = (value: unknown) => { ensureEdits().autoStage.confirmer = String(value ?? ''); };
const setStageValidity = (value: unknown) => { ensureEdits().autoStage.validitySeconds = typeof value === 'number' ? value : 0; };
const setRuleMapping = (param: string, value: unknown) => setMapping(param, String(value ?? ''));

const triggerMenuOptions = computed(() => [
  { value: '全部', label: '全部触发' },
  { value: '定时', label: '定时' },
  { value: '事件', label: '事件' },
]);
const newEventOptions = computed(() => remote.meta.events.filter(e => e.objKind === newForm.objKind).map(e => ({ value: e.id, label: e.name })));
const newActionOptions = computed(() => actionTypes().filter(a => a.status === '已发布' && a.targetKind === newForm.objKind).map(a => ({ value: a.id, label: a.name })));
const openBusinessConditions = () => router.push({ name: 'business-conditions', query: { ontology: route.query.ontology } });

useAssistantCurrentDefinition('rule', () => realId.value, () => readonly.value || !!interfaceOrigin.value || automationOpen.value || replayOpen.value || newOpen.value || !!draftCR.value || Object.keys(edits).length > 0);
</script>

<template>
  <Teleport v-if="extraMounted && !editSubOpen && !replaySubOpen && !automationOpen" to="#page-extra">
    <a-button v-if="!listMode && realId" @click="toCatalog">
      <template #icon><UnorderedListOutlined /></template>
      全部规则 ({{ listTotal }})
    </a-button>
  </Teleport>

  <!-- 第 3 级 C：自动化流程编排子界面 -->
  <AutomationDrawer v-if="automationOpen" v-model:open="automationOpen" />

  <!-- 第 1 级：规则目录页（?mode=list 或空库） -->
  <CatalogPage v-else-if="listMode || !realId" title="规则与自动化">
    <template #filters>
      <a-select v-model:value="trig" :options="triggerMenuOptions" class="ru-sel" />
      <a-select v-model:value="stf" :options="STATUS_OPTS" class="ru-sel" />
      <a-input-search v-model:value="kw" placeholder="搜索规则名称..." allow-clear class="ru-kw" />
    </template>
    <template #actions>
      <a-button v-if="listMode && returnId" @click="pick(returnId)">返回规则详情</a-button>
      <a-button @click="openBusinessConditions">业务条件</a-button>
      <a-button v-if="live" @click="automationOpen = true">自动化编排</a-button>
      <a-tooltip :title="reason">
        <a-button type="primary" :disabled="readonly" @click="openNew">新建规则</a-button>
      </a-tooltip>
    </template>

    <a-table :columns="catalogColumns" :data-source="list" :pagination="false" row-key="id" size="middle"
      :custom-row="customCatalogRow" :locale="{ emptyText: '没有匹配的规则' }">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'name'"><span class="ru-row-title">{{ record.name || '未命名规则' }}</span></template>
        <template v-else-if="column.key === 'objKind'"><span class="c-2">{{ objectKindLabel(record.objKind) }}</span></template>
        <template v-else-if="column.key === 'trigger'"><span class="c-2">{{ record.trigger.kind }}{{ record.trigger.text ? ` · ${record.trigger.text}` : '' }}</span></template>
        <template v-else-if="column.key === 'output'"><span class="c-2">{{ record.output === '告警' ? `${record.level}级告警` : '站内通知' }}</span></template>
        <template v-else-if="column.key === 'owner'"><span class="c-2">{{ record.owner || '—' }}</span></template>
        <template v-else-if="column.key === 'desc'"><span class="c-2" :title="record.desc">{{ record.desc || '—' }}</span></template>
        <template v-else-if="column.key === 'status'"><StatusDot :tone="statusTone(ruleStatus(record).text)" :text="ruleStatus(record).text" /></template>
      </template>
    </a-table>

    <template #footer>
      <AppPagination v-model:page="lpage" v-model:size="listSize" :total="listTotal" unit="条" :empty="false" />
    </template>
  </CatalogPage>

  <!-- 第 3 级 A：编辑规则子界面（条件、触发与流程绑定、动作与参数映射一页编辑一次保存） -->
  <SubPage v-else-if="editSubOpen" :title="`编辑规则 · ${rule.name || realId}`" back-label="返回规则详情"
    :dirty="hasUnsavedEdits" :saving="savingDraft" :can-save="canSaveDraft"
    :readonly="readonly || !isDraft" :save-text="live ? '保存并生效' : '保存草稿'"
    @back="closeEditSub" @cancel="closeEditSub" @save="saveDraft">
    <template #actions>
      <a-button v-if="draftCR" danger :disabled="savingDraft" @click="onDraftDiscard">放弃草稿</a-button>
      <a-button @click="openReplay('draft')">回放试跑</a-button>
    </template>

    <div class="ru-sub-wrap">
      <a-alert v-if="readonly" type="warning" :message="reason" show-icon />
      <a-alert v-else-if="saveError" type="error" :message="saveError" show-icon />
      <a-alert v-else-if="saveTip" type="warning" :message="saveTip" show-icon />
      <a-alert v-if="assistantNotes[base.id]" type="info" show-icon message="助手建议条件：请在下方选择字段与比较方式" :description="assistantNotes[base.id]" />

      <div v-if="metricBumped.length" class="ru-remind">
        <span class="c-warning">条件引用的{{ metricBumped.map((m) => m.name).join('、') }}口径已修改，建议保存前先回放试跑。</span>
        <button type="button" class="ui-text-btn" @click="openReplay('draft')">去回放试跑</button>
      </div>

      <!-- 1. 条件与基础设置 -->
      <RuleDefinitionEditor v-if="live" :rule="rule" :meta="remote.meta" :editable="definitionEditable" section="conditions"
        :condition-changed="!!edits[base.id]?.definition.conds && !edits[base.id]?.definition.expr" @update="updateDefinition" />
      <section v-else class="ru-sub-section">
        <h3 class="ru-h3">命中条件（{{ rule.logic }}）</h3>
        <a-table :columns="condCols" :data-source="rule.conds" :pagination="false" size="middle" :row-key="condRowKey">
          <template #bodyCell="{ column, record, index }">
            <template v-if="column.key === 'field'">
              <HoverCard v-if="record.metric" kind="metric" :id="record.metric">{{ record.field }}</HoverCard>
              <span v-else>{{ record.field }}</span>
            </template>
            <template v-else-if="column.key === 'value'">
              <a-input v-if="isDraft" :value="record.value" class="ru-th" @update:value="setMockThreshold(index, $event)" />
              <span v-else class="num">{{ record.value }}</span>
            </template>
          </template>
        </a-table>
      </section>

      <!-- 2. 触发方式与流程绑定 -->
      <section class="ru-sub-section">
        <h3 class="ru-h3">触发方式</h3>
        <RuleDefinitionEditor v-if="live" :rule="rule" :meta="remote.meta" :editable="definitionEditable" section="trigger" @update="updateDefinition" />
        <div v-if="live && rule.trigger.kind === '事件'" class="ru-event-wiring">
          <a-alert v-if="wiringMetaError || eventWiring" :type="wiringMetaError ? 'error' : eventWiring?.type" :message="wiringMetaError || eventWiring?.title" show-icon />
          <a-space>
            <router-link v-if="eventWiringLink" :to="eventWiringLink"><a-button size="small">配置该事件订阅方</a-button></router-link>
            <a-button v-if="!currentApiContext().ver" size="small" :loading="wiringMetaLoading" @click="refreshWiringMeta">刷新接线状态</a-button>
          </a-space>
        </div>
      </section>

      <!-- 3. 命中后动作与参数映射 -->
      <section class="ru-sub-section">
        <div class="ru-sub-head">
          <h3 class="ru-h3">命中后生成动作</h3>
          <a-tooltip :title="editTip">
            <a-switch :checked="stageEdit.enabled" :disabled="!isDraft || rule.output === '通知'" aria-label="命中后生成动作" @change="setStageEnabled" />
          </a-tooltip>
        </div>
        <a-form layout="vertical" class="ru-action-form">
          <a-form-item label="动作类型"><a-select :value="stageEdit.actionTypeId || undefined" :options="actOptions" :disabled="!isDraft || !stageEdit.enabled" placeholder="选择动作类型" @change="setStageActionType" /></a-form-item>
          <a-form-item label="执行方式"><a-select :value="stageEdit.executionMode ?? 'confirm'" :options="[{ value: 'confirm', label: '生成待确认' }, { value: 'auto', label: '自动执行' }]" :disabled="!definitionEditable || !stageEdit.enabled" @change="setStageExecMode" /></a-form-item>
          <a-form-item v-if="stageEdit.executionMode !== 'auto'" label="确认人"><a-select :value="stageEdit.confirmer || undefined" :options="confirmers.map((c) => ({ value: c, label: c }))" :disabled="!isDraft || !stageEdit.enabled" placeholder="选择确认人" @change="setStageConfirmer" /></a-form-item>
          <a-form-item label="有效期（秒）"><a-input-number :value="stageEdit.validitySeconds ?? 0" :min="0" :max="86400" :precision="0" :disabled="!definitionEditable || !stageEdit.enabled" @update:value="setStageValidity" /></a-form-item>
        </a-form>

        <h3 class="ru-h3 ru-h3-sub">参数映射</h3>
        <a-table :columns="fitColumns(mapCols)" :data-source="mappingRows" :pagination="false" size="middle" table-layout="fixed" row-key="param" class="ru-map"
          :locale="{ emptyText: stageEdit.actionTypeId ? '暂无参数' : '请选择动作类型' }">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'param'">
              <div class="ru-map-param" :title="`${record.param} · ${formatParamType(record.type)}`">{{ record.param }}<span v-if="record.required" class="c-error"> *</span> <span class="ru-type-note">{{ formatParamType(record.type) }}</span></div>
            </template>
            <template v-else-if="column.key === 'from'">
              <div v-if="isDraft && stageEdit.enabled" class="ru-mapping-inputs" :class="{ 'ru-mapping-literal': record.from === '固定值' }">
                <a-select :value="record.from || undefined" :aria-label="`${record.param}取值来源`" placeholder="选择取值来源" allow-clear
                  :options="mappingSourceOptions(record.from, mappingSources)" @change="setRuleMapping(record.param, $event)" />
                <template v-if="record.from === '固定值'">
                  <span v-if="record.type === '布尔'" class="switch-field"><a-switch :checked="record.value === true" :aria-label="`${record.param}固定值`" @update:checked="setLiteral(record.param, !!$event)" /><span>{{ record.value === true ? '是' : '否' }}</span></span>
                  <a-input-number v-else-if="numericLiteral(record.type)" :value="record.value" :precision="record.type === '整数' ? 0 : undefined" :aria-label="`${record.param}固定值`" @update:value="setLiteral(record.param, $event)" />
                  <a-input v-else :value="record.value" placeholder="填写固定值" :aria-label="`${record.param}固定值`" @update:value="setLiteral(record.param, $event)" />
                </template>
              </div>
              <span v-else class="ru-map-value" :title="mappingText(record)" :class="record.from ? 'c-1' : 'c-3'">{{ mappingText(record) || '未映射' }}</span>
            </template>
          </template>
        </a-table>
      </section>
    </div>
  </SubPage>

  <!-- 第 3 级 B：回放试跑子界面 -->
  <SubPage v-else-if="replaySubOpen" :title="`回放试跑 · ${rule.name || realId}`" back-label="返回规则详情" readonly @back="closeReplay">
    <template #actions>
      <a-tooltip :title="reason">
        <a-button type="primary" :loading="running" :disabled="readonly" @click="runReplay">开始试跑</a-button>
      </a-tooltip>
    </template>

    <div class="ru-replay-page">
      <div v-if="metricBumped.length" class="ru-remind">
        <span class="c-warning">草稿引用的{{ metricBumped.map((m) => m.name).join('、') }}口径已修改，请确认命中变化后再发布。</span>
      </div>
      <div class="ru-tool">
        <a-segmented v-if="live" v-model:value="rmode" :options="[{ label: '当前数据推演', value: 'snapshot' }, { label: '历史事件回放', value: 'events' }]" size="small" />
        <template v-if="!live || rmode === 'events'">
          <span class="ru-label">时间范围</span>
          <a-segmented v-model:value="rrange" :options="HRANGES" size="small" />
        </template>
        <span class="ru-label">试跑版本</span>
        <a-segmented v-model:value="rver" :options="VER_OPTS" size="small" />
        <InfoTip text="回放仅计算条件命中结果，不会生成告警或执行外部动作" />
      </div>

      <a-alert v-if="replayError" type="error" show-icon :message="replayError" />
      <template v-if="result">
        <template v-if="realReplay">
          <a-alert v-if="realReplay.unknown" type="warning" show-icon :message="`${realReplay.unknown} 个样本缺少有效输入，详见列表`" />
          <dl class="ru-kv-grid">
            <div class="ru-kv-row"><dt>可见样本</dt><dd class="num">{{ realReplay.candidates }}</dd></div>
            <div class="ru-kv-row"><dt>已求值</dt><dd class="num">{{ realReplay.evaluated }}</dd></div>
            <div class="ru-kv-row"><dt>条件满足</dt><dd class="num">{{ realReplay.would }}</dd></div>
            <div class="ru-kv-row"><dt>无法求值</dt><dd class="num">{{ realReplay.unknown }}</dd></div>
            <div v-if="realReplay.filtered" class="ru-kv-row"><dt>事件筛选排除</dt><dd class="num">{{ realReplay.filtered }}</dd></div>
            <div class="ru-kv-row"><dt>计算时间<InfoTip :text="`${realReplay.notice} 分页固定本次计算时间，有效期 10 分钟；输入变化需重新试跑。`" /></dt><dd class="num">{{ realReplay.ranAt }} · {{ rver === 'draft' ? '已保存草稿' : '当前规则' }}</dd></div>
          </dl>
        </template>
        <dl v-else class="ru-kv-grid">
          <div class="ru-kv-row"><dt>当前规则命中</dt><dd class="num">{{ result.actual }}</dd></div>
          <div class="ru-kv-row"><dt>试跑命中（{{ rver === 'draft' ? '草稿' : '当前规则' }}）</dt><dd class="num">{{ result.would }}</dd></div>
          <div class="ru-kv-row"><dt>新增命中</dt><dd class="num">{{ result.added }}</dd></div>
          <div class="ru-kv-row"><dt>不再命中</dt><dd class="num">{{ result.removed }}</dd></div>
          <div class="ru-kv-row"><dt>被去重<InfoTip :text="`命中数只统计会生成告警或通知的记录；冷却期（${base.cooldown}）内同去重键样本不重复计入`" /></dt><dd class="num">{{ result.deduped }}</dd></div>
        </dl>

        <div class="ru-replay-table paged-scroll">
          <a-table :columns="sampleCols" :data-source="samples.items" :pagination="false" size="middle" row-key="key"
            :locale="{ emptyText: realReplay?.candidates === 0 ? '没有可见的真实数据样本，无法据此判断规则效果' : '没有条件满足或无法求值的样本' }">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'obj'"><ObjRef :kind="record.objKind" :id="record.objId">{{ record.objLabel }}</ObjRef></template>
              <template v-else-if="column.key === 'dims'">
                <template v-if="dimsOf(record).length">
                  <template v-for="(dm, i) in dimsOf(record)" :key="`${dm.objKind}:${dm.id}`">{{ i ? '、' : '' }}<ObjRef :kind="dm.objKind" :id="dm.id">{{ dm.label ?? dm.id }}</ObjRef></template>
                </template>
                <span v-else class="c-3">--</span>
              </template>
              <template v-else-if="column.key === 'diff'"><StatusDot :tone="record.diff === '被去重' ? 'draft' : 'normal'" :text="record.diff === '被去重' ? `被去重 · ${dedupeText}` : record.diff" /></template>
            </template>
          </a-table>
        </div>
        <AppPagination v-model:page="rq.page.value" v-model:size="rq.size.value" :total="samples.total" :default-size="rq.defaultSize" unit="条" :empty="false" />
      </template>
      <a-empty v-else class="ru-empty" description="选择时间范围和规则版本后点击“开始试跑”" />
    </div>
  </SubPage>

  <!-- 第 2 级：规则详情页 -->
  <DetailPage v-else v-model:tab="tab" :title="rule.name || realId" :tabs="detailTabs" :seed="rule.objKind || realId">
    <template #switcher>
      <EntitySwitcher
        :current-name="rule.name || realId"
        :active-id="realId"
        :current-group="objectKindLabel(rule.objKind)"
        :items="switcherItems"
        :total="listTotal"
        :page="lpage"
        :size="listSize"
        :kw="kw"
        :group-filter="stf"
        :group-options="STATUS_OPTS"
        search-placeholder="搜索规则名称..."
        aria-label="切换规则"
        unit="条"
        list-label="查看全部规则目录"
        @pick="pick"
        @update:kw="kw = $event"
        @update:group-filter="stf = $event"
        @update:page="lpage = $event"
        @update:size="listSize = $event"
        @back-to-list="toCatalog"
      >
        <template #footer>
          <a-button size="small" type="primary" :disabled="readonly" @click="openNew">新建规则</a-button>
        </template>
      </EntitySwitcher>
    </template>

    <template #status>
      <StatusDot :tone="statusTone(ruleStatus(base).text)" :text="ruleStatus(base).text" />
    </template>

    <template v-if="rule.desc" #description>{{ rule.desc }}</template>

    <template #actions>
      <a-button @click="openReplay()">回放试跑</a-button>
      <router-link v-if="interfaceOrigin" :to="{ name: 'object-interfaces', query: { ontology: route.query.ontology, ver: route.query.ver, interface: interfaceOrigin.interfaceId, tab: 'rules' } }">
        <a-button type="primary">管理共享规则</a-button>
      </router-link>
      <a-tooltip v-else :title="readonly ? reason : ''">
        <a-button v-if="!draftCR || readonly" type="primary" :loading="openingEdit" :disabled="readonly" @click="openChange(`${base.name || base.id}`)">编辑规则</a-button>
        <a-button v-else type="primary" @click="setQ({ ...(realId ? { rule: realId } : {}), mode: undefined, view: 'draft', sub: 'edit' }, true)">继续编辑</a-button>
      </a-tooltip>
      <ActionMenu :items="moreMenuItems" @select="onMoreSelect" />
    </template>

    <template #meta>
      <div v-if="draftCR && !readonly" class="ru-draft-bar">
        <span>存在未生效的规则编辑草稿</span>
        <button type="button" class="ui-text-btn" @click="setQ({ ...(realId ? { rule: realId } : {}), mode: undefined, view: 'draft', sub: 'edit' }, true)">进入编辑</button>
        <button type="button" class="ui-text-btn c-error" @click="onDraftDiscard">放弃草稿</button>
      </div>
      <div class="ru-fact-bar">
        <span v-for="[label, value] in headerFacts" :key="label" class="ru-fact-item">
          <span class="ru-fact-label">{{ label }}：</span><span class="ru-fact-val" :title="value">{{ value }}</span>
        </span>
      </div>
    </template>

    <a-alert v-if="deletion.error.value || saveError" type="error" :message="deletion.error.value || saveError" show-icon class="ru-inline-alert" />

    <!-- 条件页签 -->
    <div v-if="tab === 'cond'" class="ru-body">
      <div v-if="isDraft && metricBumped.length" class="ru-remind">
        <span class="c-warning">条件引用的{{ metricBumped.map((m) => m.name).join('、') }}口径已修改，请回放试跑。</span>
        <button type="button" class="ui-text-btn" @click="openReplay('draft')">去回放试跑</button>
      </div>
      <RuleDefinitionEditor v-if="live" :rule="rule" :meta="remote.meta" :editable="false" section="conditions" :condition-changed="false" @update="updateDefinition" />
      <template v-else>
        <div class="ru-tool">
          <h3 class="ru-h3">命中条件（{{ rule.logic }}）</h3>
          <InfoTip text="指标引用的是已保存的口径，后续修改不会自动跟随" />
        </div>
        <a-table :columns="condCols" :data-source="rule.conds" :pagination="false" size="middle" :row-key="condRowKey">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'field'">
              <HoverCard v-if="record.metric" kind="metric" :id="record.metric">{{ record.field }}</HoverCard>
              <span v-else>{{ record.field }}</span>
            </template>
            <template v-else-if="column.key === 'value'"><span class="num">{{ record.value }}</span></template>
          </template>
        </a-table>
        <Disclosure title="原始表达式">
          <pre class="ru-expr num">{{ rule.expr || '尚未生成表达式' }}</pre>
        </Disclosure>
      </template>

      <section class="ru-detail-section">
        <h3 class="ru-h3">去重与命中处理</h3>
        <dl class="ru-kv-grid">
          <div class="ru-kv-row"><dt>去重键</dt><dd>{{ rule.dedupe || '—' }}</dd></div>
          <div class="ru-kv-row"><dt>冷却时间</dt><dd>{{ rule.cooldown || '—' }}</dd></div>
          <div class="ru-kv-row"><dt>命中后</dt><dd>{{ rule.output === '告警' ? `生成${rule.level}级告警` : '站内通知负责人' }}</dd></div>
          <div class="ru-kv-row"><dt>近 7 天命中</dt><dd class="num">{{ fmtInt(hits7) }} 次</dd></div>
          <div v-if="live && rule.output === '通知'" class="ru-kv-row"><dt>通知收件人</dt><dd>{{ remote.meta.notificationRecipients?.find(person => person.id === rule.trigger.notification?.recipientUserId)?.name || rule.owner }}</dd></div>
        </dl>
      </section>

      <Disclosure title="开发者信息">
        <dl class="ru-kv-grid">
          <div class="ru-kv-row">
            <dt>调用标识</dt>
            <dd class="ru-code-cell"><code class="num">{{ base.id || '—' }}</code><button v-if="base.id" type="button" class="ui-text-btn" @click="copyIdentifier">复制</button></dd>
          </div>
          <div v-if="rule.objKind" class="ru-kv-row"><dt>适用对象标识</dt><dd class="num">{{ rule.objKind }}</dd></div>
        </dl>
      </Disclosure>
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
        <StatusDot tone="normal" :text="rule.trigger.kind" />
        <span class="ru-label">{{ rule.trigger.kind === '定时' ? '按计划时间批量计算' : '收到事件后逐条计算，延迟秒级' }}</span>
        <InfoTip text="规则发布后才按新的触发方式运行，草稿里的修改只在回放试跑中生效。" />
      </div>
      <a-descriptions v-if="rule.trigger.kind === '定时'" :column="2" size="small">
        <a-descriptions-item label="计划表达式"><span class="num">{{ rule.trigger.cron }}</span></a-descriptions-item>
        <a-descriptions-item label="含义">{{ rule.trigger.text }}</a-descriptions-item>
        <a-descriptions-item label="时区">Asia/Shanghai（UTC+8）</a-descriptions-item>
        <a-descriptions-item label="错过的运行">不补跑，下一次运行一并计算</a-descriptions-item>
        <a-descriptions-item label="数据依赖">等待当日数据同步完成后再计算，最晚延后 30 分钟</a-descriptions-item>
        <a-descriptions-item label="单次超时">10 分钟，超时记为运行失败并通知负责人</a-descriptions-item>
      </a-descriptions>
      <a-descriptions v-else :column="2" size="small">
        <a-descriptions-item label="订阅事件">{{ evType?.name }}</a-descriptions-item>
        <a-descriptions-item label="事件来源">{{ evType?.sourceRef }}</a-descriptions-item>
        <a-descriptions-item label="过滤条件"><span class="num">{{ rule.trigger.filter }}</span></a-descriptions-item>
        <a-descriptions-item label="投递保证">{{ evType?.delivery }} · {{ evType?.ordering }}</a-descriptions-item>
        <a-descriptions-item label="事件去重">{{ evType?.dedupKey }}，窗口 {{ evType?.dedupWindow }}</a-descriptions-item>
        <a-descriptions-item label="近 7 天收到">{{ fmtInt(evType?.weekly) }} 条事件，命中 {{ fmtInt(hits7) }} 次</a-descriptions-item>
      </a-descriptions>
      </template>
    </div>

    <!-- 定时运行 -->
    <div v-else-if="tab === 'runs' && live && rule.trigger.kind === '定时'" class="ru-body"><RuleScheduleRuns :key="base.id" :rule-id="base.id" /></div>

    <!-- 动作（纵向分区，无嵌套分段切换） -->
    <div v-else-if="tab === 'action'" class="ru-body">
      <section class="ru-detail-section" aria-label="动作信息">
        <h3 class="ru-h3">关联动作</h3>
        <dl class="ru-kv-grid">
          <div class="ru-kv-row"><dt>可执行动作</dt><dd :title="actType?.name">{{ actType ? actType.name : rule.output === '告警' ? '仅生成告警' : '仅发送通知' }}</dd></div>
          <div class="ru-kv-row"><dt>外部系统</dt><dd :title="actSystem">{{ actSystem }}</dd></div>
          <div class="ru-kv-row"><dt>幂等键</dt><dd class="num" :title="actIdemKey">{{ actIdemKey }}</dd></div>
          <div class="ru-kv-row"><dt>命中生成状态</dt><dd><StatusDot :tone="stageEdit.enabled ? 'normal' : 'draft'" :text="stageEdit.enabled ? '已启用' : '未启用'" /></dd></div>
          <div class="ru-kv-row"><dt>执行方式</dt><dd>{{ stageEdit.executionMode === 'auto' ? '自动执行' : '生成待确认' }}</dd></div>
          <div v-if="stageEdit.executionMode !== 'auto'" class="ru-kv-row"><dt>确认人</dt><dd>{{ stageEdit.confirmer || '—' }}</dd></div>
          <div class="ru-kv-row"><dt>有效期</dt><dd class="num">{{ stageEdit.validitySeconds ? `${stageEdit.validitySeconds} 秒` : '未设置' }}</dd></div>
        </dl>
        <a-alert v-if="actionSummaryError" type="warning" message="动作信息加载失败" :description="actionSummaryError" show-icon />
      </section>

      <section class="ru-detail-section ru-mapping-section" aria-label="参数映射">
        <h3 class="ru-h3">参数映射</h3>
        <div ref="mappingViewport" class="ru-table-viewport paged-scroll">
          <a-table :columns="fitColumns(mapCols)" :data-source="visibleMappings" :pagination="false" size="middle" table-layout="fixed" row-key="param" class="ru-map"
            :locale="{ emptyText: stageEdit.actionTypeId ? '暂无参数' : '尚未关联动作类型' }">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'param'"><div class="ru-map-param" :title="`${record.param} · ${formatParamType(record.type)}`">{{ record.param }}<span v-if="record.required" class="c-error"> *</span> <span class="ru-type-note">{{ formatParamType(record.type) }}</span></div></template>
              <template v-else-if="column.key === 'from'">
                <div v-if="isDraft && stageEdit.enabled" class="ru-mapping-inputs" :class="{ 'ru-mapping-literal': record.from === '固定值' }">
                  <a-select :value="record.from || undefined" :aria-label="`${record.param}取值来源`" placeholder="选择取值来源" allow-clear
                    :options="mappingSourceOptions(record.from, mappingSources)" @change="setRuleMapping(record.param, $event)" />
                  <template v-if="record.from === '固定值'">
                    <span v-if="record.type === '布尔'" class="switch-field"><a-switch :checked="record.value === true" :aria-label="`${record.param}固定值`" @update:checked="setLiteral(record.param, !!$event)" /><span>{{ record.value === true ? '是' : '否' }}</span></span>
                    <a-input-number v-else-if="numericLiteral(record.type)" :value="record.value" :precision="record.type === '整数' ? 0 : undefined" :aria-label="`${record.param}固定值`" @update:value="setLiteral(record.param, $event)" />
                    <a-input v-else :value="record.value" placeholder="填写固定值" :aria-label="`${record.param}固定值`" @update:value="setLiteral(record.param, $event)" />
                  </template>
                </div>
                <span v-else class="ru-map-value" :title="mappingText(record)" :class="record.from ? 'c-1' : 'c-3'">{{ mappingText(record) || '未映射' }}</span>
              </template>
            </template>
          </a-table>
        </div>
        <AppPagination v-model:page="mappingPage" :size="mappingSize" :total="mappingRows.length" unit="条" :empty="false" />
      </section>
    </div>
  </DetailPage>

  <!-- 新建规则轻量弹窗（≤560px） -->
  <a-modal v-model:open="newOpen" title="新建规则" ok-text="开始编辑" :z-index="1000" :width="'min(560px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" @ok="onNewOk" @cancel="assistantNew = null">
    <a-form layout="vertical">
      <a-form-item label="对象类型" required><a-select v-model:value="newForm.objKind" :options="objKindOptions" show-search option-filter-prop="label" /></a-form-item>
      <a-form-item label="规则名称"><a-input v-model:value="newForm.name" placeholder="未命名规则" :maxlength="60" /></a-form-item>
      <template v-if="assistantNew">
        <a-form-item label="建议触发方式"><a-select v-model:value="assistantNew.triggerKind" :options="[{ value: '定时', label: '定时' }, { value: '事件', label: '事件' }]" placeholder="请选择触发方式" /></a-form-item>
        <a-form-item v-if="assistantNew.triggerKind === '事件'" label="建议事件"><a-select v-model:value="assistantNew.eventType" :options="newEventOptions" placeholder="选择已发布事件" /></a-form-item>
        <a-form-item label="建议动作"><a-select v-model:value="assistantNew.actionType" :options="newActionOptions" placeholder="选择动作" allow-clear /></a-form-item>
        <a-form-item label="建议执行方式"><a-select v-model:value="assistantNew.executionMode" :options="[{ value: 'confirm', label: '生成待确认' }, { value: 'auto', label: '自动执行' }]" placeholder="选择执行方式" /></a-form-item>
        <a-form-item label="助手建议条件（仅作参考）"><a-textarea v-model:value="assistantNew.condition" :rows="3" placeholder="请在下一步选择明确条件" /></a-form-item>
        <p class="ru-label">进入编辑后请核对触发方式、条件和动作；触发与动作默认停用。</p>
      </template>
    </a-form>
  </a-modal>
</template>

<style scoped>
.ru-sel { width: 136px; }
.ru-kw { width: 220px; }
.ru-row-title { color: var(--text-1); font-weight: 500; }
:deep(.ru-click-row) { cursor: pointer; }
.ru-title-desc { min-width: 0; max-width: 420px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text-3); font-size: var(--font-body); font-weight: 400; }
.ru-draft-bar { display: flex; align-items: center; gap: 12px; margin-bottom: 4px; color: var(--warning); font-size: var(--font-secondary); }
.ru-fact-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 24px; padding: 2px 0; }
.ru-fact-item { display: inline-flex; align-items: baseline; min-width: 0; max-width: 340px; }
.ru-fact-label { flex: none; color: var(--text-3); }
.ru-fact-val { color: var(--text-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ru-inline-alert { margin: 12px 24px 0; }
.ru-body, .ru-replay-page { padding: 16px 24px 36px; display: flex; flex-direction: column; gap: 16px; min-width: 0; }
.ru-sub-wrap { max-width: 1080px; padding: 16px 24px 36px; display: flex; flex-direction: column; gap: 16px; min-width: 0; }
.ru-replay-page { flex: 1; min-height: 0; }
.ru-sub-section, .ru-detail-section { display: flex; flex-direction: column; gap: 12px; padding-top: 16px; border-top: 1px solid var(--line-subtle, var(--g4)); min-width: 0; }
.ru-detail-section:first-child { border-top: 0; padding-top: 0; }
.ru-sub-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.ru-h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); }
.ru-h3-sub { margin-top: 4px; font-size: var(--font-body); }
.ru-tool { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; flex: none; }
.ru-label { color: var(--text-3); font-size: var(--font-secondary); margin: 0; }
.ru-remind { display: flex; align-items: center; gap: 12px; padding: 8px 12px; border: 1px solid var(--warning); border-radius: var(--radius); background: var(--warning-bg); }
.ru-event-wiring { display: grid; gap: 10px; }
.ru-kv-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 36px; margin: 0; }
.ru-kv-row { display: grid; grid-template-columns: 112px minmax(0, 1fr); align-items: baseline; column-gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.ru-kv-row dt { margin: 0; color: var(--text-3); display: inline-flex; align-items: center; gap: 4px; }
.ru-kv-row dd { margin: 0; min-width: 0; color: var(--text-1); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ru-code-cell { display: inline-flex; align-items: center; gap: 10px; }
.ru-action-form { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 24px; }
.ru-action-form :deep(.ant-form-item) { margin-bottom: 12px; min-width: 0; }
.ru-action-form :deep(.ant-input-number) { width: 100%; }
.ru-mapping-section { flex: 1; min-height: 0; }
.ru-table-viewport, .ru-replay-table { flex: 1; min-width: 0; min-height: 0; }
.ru-map-param, .ru-map-value { display: block; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ru-type-note { color: var(--text-3); font-size: var(--font-secondary); margin-left: 4px; }
.ru-mapping-inputs { display: grid; gap: 10px; min-width: 0; align-items: center; }
.ru-mapping-literal { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
.ru-mapping-inputs :deep(.ant-input-number) { width: 100%; }
.ru-expr { margin: 0; padding: 12px; background: var(--g2); border: var(--border); border-radius: var(--radius); font-size: var(--font-secondary); white-space: pre-wrap; overflow-wrap: anywhere; }
.ru-th { width: 220px; }
.ru-empty { margin-top: 48px; }
@media (max-width: 900px) {
  .ru-title-desc { display: none; }
  .ru-kv-grid, .ru-action-form, .ru-mapping-literal { grid-template-columns: minmax(0, 1fr); }
  .ru-body, .ru-sub-wrap, .ru-replay-page { padding: 12px 16px 24px; }
}
</style>
