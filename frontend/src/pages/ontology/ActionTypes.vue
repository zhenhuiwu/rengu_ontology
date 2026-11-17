<script setup lang="ts">
/**
 * 动作类型（三级页面结构）：
 *   第 1 级 目录页（无 ?action=）：全宽动作列表 + 分组/关键词筛选 + 固定 20 条分页。
 *   第 2 级 详情页（?action=）：名称与状态、一行关键事实、≤2 个常驻按钮 + 更多菜单、平铺页签（参数 / 提交条件 / 执行实现 / 引用）。
 *   第 3 级 子界面（&sub=edit | &sub=runs）：编辑动作（基本信息、策略、参数、提交条件、写回、本体编辑、副作用、推演合同一页编辑一次保存）；试跑与运行记录（执行记录 / 校验提交条件 / 运行统计）。
 */
import ConditionReferencePicker from './parts/ConditionReferencePicker.vue';
import ActionHttpMappingEditor from './ActionHttpMappingEditor.vue';
import HttpEndpointSelect from './parts/HttpEndpointSelect.vue';
import ActionSimulationEditor from './parts/ActionSimulationEditor.vue';
import { computed, onMounted, reactive, ref, shallowRef, watch, onScopeDispose } from 'vue';
import { useRoute, useRouter, type LocationQueryRaw } from 'vue-router';
import { message } from 'ant-design-vue';
import { QuestionCircleOutlined } from '@ant-design/icons-vue';
import AppPagination from '@/components/AppPagination.vue';
import InfoTip from '@/components/InfoTip.vue';
import ActionMenu, { type ActionMenuItem } from '@/components/ActionMenu.vue';
import Disclosure from '@/components/Disclosure.vue';
import EditableTable, { type EditableColumn } from '@/components/EditableTable.vue';
import StatusDot from '@/components/StatusDot.vue';
import TypeBadge from '@/components/TypeBadge.vue';
import CatalogPage from '@/components/layout/CatalogPage.vue';
import DetailPage, { type DetailTab } from '@/components/layout/DetailPage.vue';
import EntitySwitcher, { type EntitySwitcherItem } from '@/components/layout/EntitySwitcher.vue';
import SubPage from '@/components/layout/SubPage.vue';
import { createDefinitionCode } from '@/utils/definitionCode';
import { useDefinitionDelete } from '@/composables/useDefinitionDelete';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';
import ObjRef from '@/components/ObjRef.vue';
import EChart from '@/components/EChart.vue';
import StatusTimeline from '@/components/StatusTimeline.vue';
import { useDrawer } from '@/composables/useDrawer';
import { usePagedQuery } from '@/composables/usePagedQuery';
import { DEFAULT_PAGE_SIZE, useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';
import { GRAY, STATUS } from '@/theme';
import { paginate } from '@/mock/paginate';
import { fmtPct, fmtInt } from '@/mock/format';
import { RULES, ALERTS } from '@/mock/dynamic';
import { extSystemById } from '@/mock/extsys';
import {
  ACTION_TYPES, ACTION_GROUPS, RULE_ACTION, UNKNOWN_FOLLOWUP,
  runDaily, withSystem, ruleConfirmer,
  type ActionType, type ActionRun, type RunStatus, type ActionParam, type SubmitCond, type OntologyEdit, type SideEffect,
} from '@/mock/actionEvent';
import DraftBanner from './parts/DraftBanner.vue';
import StartChangeModal from './parts/StartChangeModal.vue';
import NewActionEventForm from './parts/NewActionEventForm.vue';
import ActionTrialForm from './parts/ActionTrialForm.vue';
import ActionExecutionEditor from './parts/ActionExecutionEditor.vue';
import ActionPolicyEditor from './parts/ActionPolicyEditor.vue';
import ActionParamFunctionEditor from './parts/ActionParamFunctionEditor.vue';
import { useAssistantDraft, useAssistantCurrentDefinition } from '@/composables/useAssistantDraft';
import { useDraftView, draftOf, forgetTarget } from './parts/useDraftView';
import { useDraftEdits, type DiffRow, type SectionChange } from './useDraftEdits';
import { currentApiContext, isApiError } from '@/api/http';
import {
  actionApi, actionContextKey, snapshotReady, loadSnapshot, invalidateActionSnapshot, actionDetailReady, loadActionDetail, listActionParams, listActionTypes, actionTypes, paramsOf, condsOf, writebackOf, writebackSystems, loadWritebackSystems, runsOf, runStats, getActionRunStats, listActionRuns, type ActionRunStats, type ActionTypeRow,
  getActionUsedBy, type ActionUsedBy, getRunDaily, type RunDaily, crWriter, crStart, crErrText, crWriteOn, crRestore,
  getActionExecutionOptions, type ActionExecutionOptions,
} from '@/api/action';

const route = useRoute();
const router = useRouter();
const drawer = useDrawer();
const navigate = (query: LocationQueryRaw, push = false) =>
  (push && router.push ? router.push({ query }) : router.replace?.({ query }));

const TYPE_DISPLAY: Record<string, string> = {
  字符串: '文本', string: '文本', text: '文本',
  文本: '长文本', long_text: '长文本',
  整数: '整数', int: '整数', integer: '整数',
  小数: '小数', decimal: '小数', number: '小数',
  布尔: '是/否', boolean: '是/否', bool: '是/否',
  枚举: '枚举选项', enum: '枚举选项',
  枚举列表: '枚举多选',
  日期: '日期', date: '日期',
  日期时间: '日期时间', timestamp: '日期时间', datetime: '日期时间',
};
function formatParamType(raw?: string) {
  if (!raw) return '—';
  if (raw.startsWith('对象引用 · ')) {
    const key = raw.slice('对象引用 · '.length);
    const matched = mappingOptions.value?.objects.find(o => o.api === key || o.id === key || o.name === key);
    return `对象引用 · ${matched?.name || key}`;
  }
  if (raw.startsWith('对象引用列表 · ')) {
    const key = raw.slice('对象引用列表 · '.length);
    const matched = mappingOptions.value?.objects.find(o => o.api === key || o.id === key || o.name === key);
    return `对象引用列表 · ${matched?.name || key}`;
  }
  return TYPE_DISPLAY[raw] ?? raw;
}

/* 第 1 级目录列表与固定 20 条分页 */
const group = ref('全部');
const kw = ref('');
const filtered = computed(() => ACTION_TYPES.filter((a) => (group.value === '全部' || a.group === group.value)
  && (!kw.value || a.name.includes(kw.value) || a.target.includes(kw.value))));
const LPAGE = DEFAULT_PAGE_SIZE ?? 20;
const listSize = shallowRef(LPAGE);
const lpage = ref(1);
const deleteTick = ref(0);
watch([group, kw, listSize], () => { lpage.value = 1; });

/* 真接口：列表分页 / 筛选走后台，目录只读轻头，选中类型才读详情；编辑须等完整基线，真模式空数据不借演示类型 */
const real = actionApi.isReal();
let mounted = true;
onScopeDispose(() => { mounted = false; });
const loadErr = ref('');
const realList = reactive<{ key: string; items: ActionTypeRow[]; total: number; groups: string[] }>({ key: '', items: [], total: 0, groups: [] });
const apiMsg = (e: unknown) => (isApiError(e) ? e.message : String(e));
watch(actionContextKey, () => { const key = actionContextKey(); loadWritebackSystems().catch((e) => { if (mounted && key === actionContextKey()) message.error(`外部系统加载失败：${apiMsg(e)}`); }); }, { immediate: true });
if (real) {
  watch(actionContextKey, () => { const key = actionContextKey(); loadErr.value = ''; loadSnapshot().catch((e) => { if (mounted && key === actionContextKey()) loadErr.value = apiMsg(e); }); }, { immediate: true });
  let seq = 0;
  watch([group, kw, lpage, listSize, actionContextKey, deleteTick], async () => {
    const n = ++seq; const key = actionContextKey();
    if (realList.key !== key) Object.assign(realList, { key, items: [], total: 0, groups: [] });
    realList.items = [];
    try {
      const r = await listActionTypes({ group: group.value, kw: kw.value, page: lpage.value, size: listSize.value });
      if (mounted && n === seq && key === actionContextKey()) { Object.assign(realList, { items: r.items, total: r.total, groups: r.groups }); if (r.page && r.page !== lpage.value) lpage.value = r.page; }
    } catch (e) { if (mounted && n === seq && key === actionContextKey()) message.error(`动作类型列表加载失败：${apiMsg(e)}`); }
  }, { immediate: true, flush: 'sync' });
}

const live = computed(() => real);
const extraMounted = ref(false);
onMounted(() => {
  extraMounted.value = typeof document !== 'undefined' && !!document.getElementById('page-extra');
});
const listMode = computed(() => route.query.mode === 'list');
const selected = computed(() => (typeof route.query.action === 'string' ? route.query.action : ''));
const emptyAction: ActionType = { id: '', name: '', api: '', group: '', status: '已发布', version: '', target: '', targetApi: '', owner: '', desc: '', runners: '', approval: '', sysId: null, endpoint: '', idemKey: '', usedBy: [], system: '', timeout: '', retry: '', idempotent: false };
const groups = computed(() => (live.value ? realList.key === actionContextKey() ? realList.groups : ['全部'] : ACTION_GROUPS));
const list = computed<ActionTypeRow[]>(() => (live.value ? realList.key === actionContextKey() ? realList.items : [] : paginate(filtered.value, { page: lpage.value, size: listSize.value }).items));
const listTotal = computed(() => (live.value ? realList.key === actionContextKey() ? realList.total : 0 : filtered.value.length));
const activeId = computed(() => selected.value || (!listMode.value ? (list.value[0]?.id || '') : ''));
const cur = computed<ActionType>(() => {
  if (!activeId.value) return emptyAction;
  const all = actionTypes();
  return all.find((a) => a.id === activeId.value) ?? emptyAction;
});
const ready = computed(() => !real || snapshotReady() && (!cur.value.id || actionDetailReady(cur.value.id, isDraft.value)));

/* 第 2 级与第 3 级路由 */
const DETAIL_TABS = ['params', 'conds', 'writeback', 'used'] as const;
const rawTab = computed(() => (typeof route.query.tab === 'string' ? route.query.tab : ''));
const sub = computed(() => {
  if (!activeId.value) return '';
  const s = typeof route.query.sub === 'string' ? route.query.sub : '';
  if (s) return s;
  if (['monitor', 'runs'].includes(rawTab.value)) return 'runs';
  return '';
});
const tab = computed({
  get: () => {
    if (sub.value === 'runs') return rawTab.value === 'monitor' ? 'monitor' : 'runs';
    return (DETAIL_TABS as readonly string[]).includes(rawTab.value) ? rawTab.value : 'params';
  },
  set: (v) => navigate({
    ...route.query,
    ...(activeId.value ? { action: activeId.value } : {}),
    mode: undefined,
    sub: ['monitor', 'runs'].includes(v) ? 'runs' : undefined,
    tab: v === 'params' ? undefined : v,
    ppage: undefined, psize: undefined, rpage: undefined, rsize: undefined,
  }),
});
const trialOpen = ref(false), hasTrialResult = ref(false);
const runsView = computed<'runs' | 'trial' | 'monitor'>({
  get: () => {
    if (rawTab.value === 'monitor' || route.query.rview === 'monitor') return 'monitor';
    if (route.query.rview === 'trial' || trialOpen.value) return 'trial';
    return 'runs';
  },
  set: (v) => {
    trialOpen.value = v === 'trial';
    void navigate({
      ...route.query,
      sub: 'runs',
      rview: v === 'runs' ? undefined : v,
      tab: rawTab.value === 'monitor' ? undefined : route.query.tab,
    });
  },
});

/* 保存即生效：真实模式下不建草稿，已发布定义直接可编辑，保存后立即生成版本 */
const view = useDraftView('action', () => cur.value.id);
const { readonly, reason } = view;
const isDraft = computed(() => (real ? !readonly.value : view.isDraft.value));
const draft = computed(() => (real ? undefined : view.draft.value));
const viewTip = view.editTip;
const { setView, start, cancel } = view;
if (real) watch([actionContextKey, () => cur.value.id, isDraft], async () => {
  const key = actionContextKey(), id = cur.value.id;
  loadErr.value = '';
  if (!id) return;
  try { await loadActionDetail(id, isDraft.value); }
  catch (e) { if (mounted && key === actionContextKey() && id === cur.value.id) loadErr.value = apiMsg(e); }
}, { immediate: true, flush: 'sync' });

const crTarget = () => ({ id: cur.value.id, name: `${cur.value.name}（${cur.value.api}）` });
const extraDefSections = ref<{ section: string; rows: SectionChange[] }[]>([]);
const de = useDraftEdits({
  draft, isDraft, editTip: viewTip, targetId: () => cur.value.id, targetName: () => `${cur.value.name}（${cur.value.api}）`,
  writer: crWriter('action', crTarget), ready: () => ready.value, direct: real, readonly,
  extraSections: () => extraDefSections.value,
  onSaved: async () => {
    const key = actionContextKey(), id = cur.value.id;
    invalidateActionSnapshot();
    try { await loadActionDetail(id, true); if (mounted && key === actionContextKey()) await loadSnapshot(); }
    finally { if (mounted && key === actionContextKey()) deleteTick.value++; }
  },
});

const onDiscard = () => de.discard(() => { const d = draft.value; if (crWriteOn() && d) cancel(d.id); else setView('published'); });
if (crWriteOn() && !real) {
  const key = actionContextKey();
  crRestore('action').then(({ pairs, inDb }) => {
    if (!mounted || key !== actionContextKey()) return;
    for (const t of ACTION_TYPES) { const d = draftOf('action', t.id); if (d && !inDb(d.id, t.id)) forgetTarget(d.id, 'action', t.id); }
    for (const [cr, id] of pairs) start({ join: cr, target: id });
  }).catch((e) => message.error(`读取变更单草稿失败：${crErrText(e)}`));
}
async function onStart(opts: { join?: string; title?: string; desc?: string }) {
  if (creating.value) { createOptions.value = opts; createOpen.value = true; creating.value = false; return; }
  try { start(await crStart({ kind: 'action', ...crTarget() }, opts)); } catch (e) { message.error(`发起变更失败：${crErrText(e)}`); }
}
const creating = ref(false);
async function onBasicSaved(id: string) {
  const key = actionContextKey();
  await onCreated(id);
  if (key !== actionContextKey() || cur.value.id !== id) return;
  try { await loadActionDetail(id, true); }
  catch (cause) { if (key === actionContextKey() && cur.value.id === id) message.warning(`基本信息已保存，刷新失败：${apiMsg(cause)}`); }
}
async function onCreated(id: string) {
  const key = actionContextKey();
  try {
    invalidateActionSnapshot();
    await loadSnapshot();
    const result = await listActionTypes({ group: group.value, kw: kw.value, page: lpage.value, size: listSize.value });
    if (key !== actionContextKey()) return;
    Object.assign(realList, { items: result.items, total: result.total, groups: result.groups });
    await navigate({ ...route.query, action: id, sub: undefined, view: undefined });
  } catch (e) { message.error(`刷新动作类型失败：${apiMsg(e)}`); }
}
const createOpen = ref(false);
const assistantDraft = ref<Record<string, unknown>>();
watch(createOpen, open => { if (!open) assistantDraft.value = undefined; });
useAssistantDraft(['action'], () => readonly.value || createOpen.value || dirty.value, draft => { assistantDraft.value = draft; createOpen.value = true; });
const createOptions = ref<{ join?: string; title?: string; desc?: string }>({});
watch(() => route.query.createType, value => { if (real && value) createOpen.value = true; }, { immediate: true });
const { canEdit: draftCanEdit, editTip, dirty, bannerDraft } = de;
const canEdit = computed(() => draftCanEdit.value && ready.value);
const changeOpen = ref(false);
const changeTarget = ref('');
const openChange = (name: string, isNew = false) => {
  if (isNew && real) { createOptions.value = {}; createOpen.value = true; return; }
  creating.value = isNew; changeTarget.value = name; changeOpen.value = true;
};

/* 三级跳转 */
const pick = (id: string) => de.guard(() => navigate({
  ...route.query, mode: undefined, action: id, sub: undefined, tab: undefined, view: undefined, rview: undefined,
  drawer: undefined, drawer2: undefined, ppage: undefined, psize: undefined, rpage: undefined, rsize: undefined, rs: undefined,
}, true));
const toCatalog = () => de.guard(() => navigate({
  ...route.query, mode: 'list', sub: undefined, tab: undefined, view: undefined, rview: undefined,
  ppage: undefined, psize: undefined, rpage: undefined, rsize: undefined, rs: undefined,
}, true));
const openSub = (name?: 'edit' | 'runs', extra: Record<string, string | undefined> = {}) => {
  if (!name) trialOpen.value = false;
  return navigate({
    ...route.query,
    ...(activeId.value ? { action: activeId.value } : {}),
    mode: undefined,
    sub: name || undefined,
    tab: name ? undefined : (['monitor', 'runs'].includes(rawTab.value) ? undefined : route.query.tab),
    rview: name === 'runs' ? extra.rview : undefined,
    ...extra,
  }, true);
};

/* 草稿可编辑段落 */
const paramSec = de.section<ActionParam>('params', () => paramsOf(cur.value), (p) => p.api);
const condSec = de.section<SubmitCond>('conds', () => condsOf(cur.value), (c) => c.name);
const editSec = de.section<OntologyEdit>('edits', () => writebackOf(cur.value).edits, (e) => `${e.op}:${e.obj}`);
const effSec = de.section<SideEffect>('effects', () => writebackOf(cur.value).effects, (e) => e.target);
interface WbCfg { sysId: string | null; endpoint: string; idemKey: string; httpMapping?: any; httpEndpointId?: string | null }
const cfgSec = de.section<WbCfg>('config', () => [{ sysId: cur.value.sysId, endpoint: cur.value.endpoint, idemKey: cur.value.idemKey, httpMapping: cur.value.httpMapping ?? null, httpEndpointId: cur.value.httpEndpointId ?? null }], () => 'cfg');
const policyInfo = computed(() => cur.value as ActionType & { policyStatus?: string; policyStored?: unknown });
const policySec = de.section<unknown>('policy', () => policyInfo.value.policyStored == null ? [] : [policyInfo.value.policyStored], () => 'policy');
const shownPolicy = computed(() => policySec.rows.value[0]?.data);
const SECS = { params: paramSec, conds: condSec, edits: editSec, effects: effSec, config: cfgSec } as const;
type SecName = keyof typeof SECS;
const flat = <T extends object>(rows: DiffRow<T>[]) => rows.filter(row => row.mark !== '删除').map((r) => ({ ...r.data, _key: r.key, _mark: r.mark }));
const delRow = (r: { _mark: string }) => (r._mark === '删除' ? 'at-del' : '');

function resolvedSystem(action: ActionType): ActionType {
  if (!live.value) return withSystem(action);
  if (!action.sysId) return { ...action, system: '本体（无外部写回）' };
  const system = writebackSystems().find((item) => item.id === action.sysId);
  return system ? { ...action, system: system.name, timeout: `${system.timeoutMs / 1000} 秒`, retry: system.retry, idempotent: system.idempotent }
    : { ...action, system: action.sysId === cur.value.sysId ? cur.value.system || action.sysId : action.sysId };
}
const eff = computed<ActionType>(() => resolvedSystem({ ...cur.value, ...cfgSec.rows.value[0].data }));

/* 传给 NewActionEventForm 的行定义规范（新建动作子界面用 EditableTable 展示） */
interface FieldDef { k: string; label: string; kind?: 'input' | 'select' | 'switch' | 'textarea'; options?: { value: any; label: string }[]; required?: boolean }
const PARAM_TYPES = ['字符串', '整数', '金额', '日期', '日期时间', '枚举', '枚举列表', '文本', '布尔', '对象引用 · 门店', '对象引用 · 商品', '对象引用 · 订单', '对象引用 · 会员', '对象引用 · 告警'];
const FORMS: Record<SecName, { title: string; fields: () => FieldDef[]; blank: () => any }> = {
  params: { title: '参数', blank: () => ({ name: '', api: createDefinitionCode('param'), type: '字符串', required: false, def: '—', rule: '—' }), fields: () => [
    { k: 'name', label: '参数名', required: true }, { k: 'api', label: '系统编码', required: true },
    { k: 'type', label: '类型', kind: 'select', options: real ? [
      ...PARAM_TYPES.filter(t => !t.startsWith('对象引用')).map(t => ({ value: t, label: t })),
      ...(mappingOptions.value?.objects ?? []).map(o => ({ value: `对象引用 · ${o.api}`, label: `对象引用 · ${o.name}` })),
    ] : PARAM_TYPES.map((t) => ({ value: t, label: t })) },
    { k: 'required', label: '必填', kind: 'switch' }, { k: 'def', label: '默认值' }, { k: 'rule', label: '校验' }] },
  conds: { title: '提交条件', blank: () => ({ kind: '参数', name: '', expr: '', fail: '' }), fields: () => [
    { k: 'kind', label: '模板', kind: 'select', options: ['当前用户', '参数', '上下文对象'].map((t) => ({ value: t, label: t })) },
    { k: 'name', label: '条件名', required: true }, { k: 'expr', label: '表达式', kind: 'textarea', required: true }, { k: 'fail', label: '不满足时提示', required: true }] },
  edits: { title: '本体编辑', blank: () => ({ op: '修改', obj: '', field: '' }), fields: () => [
    { k: 'op', label: '操作', kind: 'select', options: ['修改', '新建', '关联'].map((t) => ({ value: t, label: t })) },
    { k: 'obj', label: '对象', required: true }, { k: 'field', label: '字段', required: true }] },
  effects: { title: '副作用', blank: () => ({ kind: '通知', target: '', when: '写回成功后', note: '' }), fields: () => [
    { k: 'kind', label: '类型', kind: 'select', options: ['通知', '事件', 'Webhook'].map((t) => ({ value: t, label: t })) },
    { k: 'target', label: '目标', required: true }, { k: 'when', label: '时机', required: true }, { k: 'note', label: '说明' }] },
  config: { title: '写回配置', blank: () => ({}), fields: () => [
    { k: 'sysId', label: '外部系统', kind: 'select', options: [{ value: null, label: '本体（无外部写回）' }, ...writebackSystems().map((s) => ({ value: s.id, label: s.name }))] },
    { k: 'endpoint', label: '接口', required: true }, { k: 'idemKey', label: '幂等键规则', required: true }] },
};

/* 第 3 级：编辑动作子界面（基本信息、执行策略、参数、条件、写回、本体编辑、副作用、推演合同 一页编辑一次保存） */
const editBasic = reactive({ name: '', desc: '' });
const editBasicBaseline = ref({ name: '', desc: '' });
const editParams = ref<ActionParam[]>([]);
const editConds = ref<SubmitCond[]>([]);
const editEdits = ref<OntologyEdit[]>([]);
const editEffects = ref<SideEffect[]>([]);
const editCfg = reactive<WbCfg>({ sysId: null, endpoint: '—', idemKey: '', httpMapping: null, httpEndpointId: null });
const editSnapshot = ref('');
const editInitScope = ref('');
const editSaving = ref(false);
const editRevision = ref(0);
const editRowKeys = new WeakMap<object, number>();
let nextEditRowKey = 1;
const editRowKey = <T extends object>(row: T) => {
  if (!editRowKeys.has(row)) editRowKeys.set(row, nextEditRowKey++);
  return editRowKeys.get(row)!;
};
const isComputedDef = (def?: string) => { try { return !!def && !!JSON.parse(def)?.function; } catch { return false; } };
const policyEditor = ref<{ validate: () => boolean; value: () => unknown; dirty: boolean } | null>(null);
const simulationEditor = ref<{ dirty: boolean; validateSimulation: () => string; buildSimulationRow: () => SectionChange | null; reload: () => Promise<void> } | null>(null);
const httpMappingEditor = ref<{ validate: () => boolean } | null>(null);
const executionEditors = ref<{ validate: () => boolean }[]>([]);
const paramFunctionEditors = ref<{ validate: () => boolean }[]>([]);
const editDatabaseWriteback = computed(() => !!writebackSystems().find(s => s.id === editCfg.sysId)?.endpoint.startsWith('database://'));

const editParamTypeOptions = computed(() => (real ? [
  ...PARAM_TYPES.filter(t => !t.startsWith('对象引用')).map(t => ({ value: t, label: TYPE_DISPLAY[t] ?? t })),
  ...(mappingOptions.value?.objects ?? []).map(o => ({ value: `对象引用 · ${o.api}`, label: `对象引用 · ${o.name}` })),
] : PARAM_TYPES.map((t) => ({ value: t, label: TYPE_DISPLAY[t] ?? t }))));

const editParamColumns: EditableColumn[] = [
  { key: 'name', title: '参数名称', width: '16%' },
  { key: 'type', title: '数据类型', width: '18%' },
  { key: 'required', title: '必填', width: '68px', align: 'center' },
  { key: 'def', title: '默认值与计算规则', width: '32%' },
  { key: 'rule', title: '校验规则' },
];
const editCondColumns: EditableColumn[] = [
  { key: 'kind', title: '模板', width: '124px' },
  { key: 'name', title: '条件名称', width: '18%' },
  { key: 'expr', title: '表达式与引用' },
  { key: 'fail', title: '不满足时提示', width: '24%' },
];
const currentEditSignature = () => JSON.stringify([editBasic, editParams.value, editConds.value, editEdits.value, editEffects.value, editCfg]);
const editSubDirty = computed(() => sub.value === 'edit' && !!editSnapshot.value && (
  currentEditSignature() !== editSnapshot.value
  || !!policyEditor.value?.dirty
  || !!simulationEditor.value?.dirty
));
const editGuard = useUnsavedGuard(editSubDirty);

function initEditSub() {
  editBasicBaseline.value = { name: cur.value.name, desc: cur.value.desc ?? '' };
  Object.assign(editBasic, editBasicBaseline.value);
  editParams.value = JSON.parse(JSON.stringify(flat(paramSec.rows.value)));
  editConds.value = JSON.parse(JSON.stringify(flat(condSec.rows.value)));
  editEdits.value = JSON.parse(JSON.stringify(flat(editSec.rows.value)));
  editEffects.value = JSON.parse(JSON.stringify(flat(effSec.rows.value)));
  const cfg = cfgSec.rows.value[0]?.data ?? { sysId: null, endpoint: '—', idemKey: '', httpMapping: null, httpEndpointId: null };
  Object.assign(editCfg, JSON.parse(JSON.stringify(cfg)));
  editSnapshot.value = currentEditSignature();
  editRevision.value++;
}
function openEditSub() {
  if (!canEdit.value) return;
  initEditSub();
  editInitScope.value = JSON.stringify([actionContextKey(), cur.value.id, isDraft.value]);
  void navigate({ ...route.query, sub: 'edit', tab: undefined }, true);
}
watch(() => [sub.value, ready.value, cur.value.id, actionContextKey(), isDraft.value] as const, ([s, isReady, id, key, d]) => {
  if (s !== 'edit') { editInitScope.value = ''; return; }
  const scope = JSON.stringify([key, id, d]);
  if (isReady && id && editInitScope.value !== scope) {
    editInitScope.value = scope;
    initEditSub();
  }
}, { immediate: true });

function closeEditSub() {
  if (editSaving.value) return;
  void editGuard(() => {
    de.revert();
    editInitScope.value = '';
    void openSub();
  });
}

function syncSectionDiff<T extends object>(
  sec: { rows: { value: DiffRow<T>[] }; add: (d: T) => boolean; update: (k: string, d: T) => void; remove: (k: string) => void },
  nextRows: T[],
  keyOf: (item: T) => string,
) {
  const existingKeys = new Set(sec.rows.value.filter(r => r.mark !== '删除').map(r => r.key));
  const nextKeys = new Set(nextRows.map(keyOf));
  for (const key of existingKeys) {
    if (!nextKeys.has(key)) sec.remove(key);
  }
  for (const item of nextRows) {
    const row = JSON.parse(JSON.stringify(item)) as T;
    const key = keyOf(row);
    if (existingKeys.has(key)) sec.update(key, row);
    else sec.add(row);
  }
}

async function saveEditSub() {
  if (!canEdit.value || editSaving.value) return;
  if (real && !editBasic.name.trim()) { message.warning('请填写动作名称'); return; }
  if (editParams.value.some(p => !p.name.trim())) { message.warning('请填写全部参数名称'); return; }
  if (new Set(editParams.value.map(p => p.api)).size !== editParams.value.length) { message.warning('参数标识不能重复'); return; }
  if (real && paramFunctionEditors.value.some(ed => !ed.validate())) { message.warning('请选择有效的参数计算函数与输入'); return; }
  if (editConds.value.some(c => !c.name.trim() || !c.expr.trim() || !c.fail.trim())) { message.warning('请完整填写提交条件的名称、表达式与失败提示'); return; }
  if (new Set(editConds.value.map(c => c.name.trim())).size !== editConds.value.length) { message.warning('提交条件名称不能重复'); return; }
  if (editEdits.value.some(e => !e.obj.trim()) || new Set(editEdits.value.map(e => `${e.op}:${e.obj}`)).size !== editEdits.value.length) {
    message.warning('请填写完整的本体编辑对象，且操作与对象组合不能重复'); return;
  }
  if (editEffects.value.some(e => !e.target.trim()) || new Set(editEffects.value.map(e => e.target)).size !== editEffects.value.length) {
    message.warning('请填写完整的副作用目标，且目标不能重复'); return;
  }
  if (real && executionEditors.value.some(ed => !ed.validate())) {
    message.warning('请完成本体编辑和副作用的目标与字段映射配置'); return;
  }
  if (editCfg.sysId && !String(editCfg.idemKey ?? '').trim()) { message.warning('请填写幂等键规则'); return; }
  if (real && editCfg.sysId && !editDatabaseWriteback.value && !editCfg.httpEndpointId && !httpMappingEditor.value?.validate()) {
    message.warning('请完整填写有效的 HTTP 字段映射'); return;
  }
  if (real && policyInfo.value.policyStatus && policyEditor.value && !policyEditor.value.validate()) {
    message.warning('请检查执行策略配置'); return;
  }
  if (real && simulationEditor.value) {
    const simIssue = simulationEditor.value.validateSimulation();
    if (simIssue) { message.warning(simIssue); return; }
  }

  editSaving.value = true;
  try {
    syncSectionDiff(paramSec, editParams.value, p => p.api);
    syncSectionDiff(condSec, editConds.value, c => c.name);
    syncSectionDiff(editSec, editEdits.value, e => `${e.op}:${e.obj}`);
    syncSectionDiff(effSec, editEffects.value, e => e.target);

    const cfgNext: WbCfg = JSON.parse(JSON.stringify(editCfg));
    if (!cfgNext.sysId) { cfgNext.endpoint = '—'; cfgNext.httpMapping = null; cfgNext.httpEndpointId = null; }
    else if (editDatabaseWriteback.value) { cfgNext.httpMapping = null; cfgNext.httpEndpointId = null; }
    cfgSec.update('cfg', cfgNext);

    if (real && policyInfo.value.policyStatus && policyEditor.value?.dirty) {
      const policyVal = policyEditor.value.value();
      if (policySec.rows.value.length) policySec.update('policy', policyVal);
      else policySec.add(policyVal);
    }

    const defRows: SectionChange[] = [];
    if (real) {
      const nextName = editBasic.name.trim();
      if (nextName !== editBasicBaseline.value.name) defRows.push({ key: 'name', op: 'update', before: editBasicBaseline.value.name, after: nextName });
      if (editBasic.desc !== editBasicBaseline.value.desc) defRows.push({ key: 'desc', op: 'update', before: editBasicBaseline.value.desc, after: editBasic.desc });
      const simRow = simulationEditor.value?.buildSimulationRow();
      if (simRow) defRows.push(simRow);
    }
    extraDefSections.value = defRows.length ? [{ section: 'def', rows: defRows }] : [];

    const savedOk = await de.save();
    if (!savedOk) {
      extraDefSections.value = [];
      de.revert();
      return;
    }
    extraDefSections.value = [];
    editInitScope.value = '';
    void openSub();
  } finally {
    editSaving.value = false;
  }
}

/* 试跑 / 运行状态 */
const dryKey = () => JSON.stringify([actionContextKey(), cur.value.id, isDraft.value, draft.value?.id]);
watch(dryKey, () => { trialOpen.value = false; hasTrialResult.value = false; });
function dryRun() {
  if (!ready.value || dirty.value || currentApiContext().previewAs || cur.value.status === '草稿') return;
  trialOpen.value = true;
  if (sub.value !== 'runs') void navigate({ ...route.query, sub: 'runs', rview: 'trial', tab: undefined }, true);
  else if (runsView.value !== 'trial') runsView.value = 'trial';
}

/* 运行统计、引用规则、执行趋势 */
const emptyStats = () => ({ total: 0, ok: 0, failed: 0, unknown: 0, pending: 0, confirm: 0, rate: 0, avgMs: 0 });
const remoteStats = ref<ActionRunStats>(emptyStats());
const statsLoading = ref(false), statsError = ref('');
if (real) {
  let seq = 0;
  watch([() => cur.value.id, actionContextKey, ready, tab, sub, runsView], async () => {
    const n = ++seq, key = actionContextKey(), id = cur.value.id;
    remoteStats.value = emptyStats();
    statsLoading.value = false; statsError.value = '';
    if (!ready.value || !id || !(tab.value === 'monitor' || (sub.value === 'runs' && runsView.value === 'monitor'))) return;
    statsLoading.value = true;
    try { const value = await getActionRunStats(id); if (mounted && n === seq && key === actionContextKey() && id === cur.value.id) remoteStats.value = value; }
    catch (e) { if (mounted && n === seq && key === actionContextKey()) statsError.value = `执行统计加载失败：${apiMsg(e)}`; }
    finally { if (mounted && n === seq && key === actionContextKey()) statsLoading.value = false; }
  }, { immediate: true, flush: 'sync' });
}
const stats = computed(() => real ? remoteStats.value : runStats(cur.value.id));

const mockUsedBy = computed(() => cur.value.usedBy.map((id) => {
  const r = RULES[id];
  const alerts = ALERTS.filter((al) => al.ruleId === id);
  const gen = RULE_ACTION[id] === cur.value.id;
  return { id, name: r.name, trigger: r.trigger, mode: gen ? `命中后生成动作 · 待 ${ruleConfirmer(id)} 确认后提交` : '处理告警时手动执行', alerts: alerts.length, open: alerts.filter((al) => al.status === '待处理').length };
}));
const usedState = reactive<{ key: string; loading: boolean; error: string; items: ActionUsedBy[] }>({ key: '', loading: false, error: '', items: [] });
const usedContext = () => JSON.stringify([cur.value.id, currentApiContext()]);
let usedSeq = 0;
async function loadUsedBy() {
  const seq = ++usedSeq;
  const context = usedContext();
  Object.assign(usedState, { key: context, loading: false, error: '', items: [] });
  if (!live.value || !ready.value || !cur.value.id || sub.value || tab.value !== 'used') return;
  usedState.loading = true;
  try {
    const items = await getActionUsedBy(cur.value.id);
    if (mounted && seq === usedSeq && context === usedContext()) usedState.items = items;
  } catch (e) {
    if (mounted && seq === usedSeq && context === usedContext()) usedState.error = apiMsg(e);
  } finally { if (mounted && seq === usedSeq && context === usedContext()) usedState.loading = false; }
}
watch([() => cur.value.id, ready, live, usedContext, tab, sub], loadUsedBy, { immediate: true });
const usedBy = computed(() => live.value ? (usedState.key === usedContext() ? usedState.items : []).map((r) => ({ id: r.ruleId, name: r.ruleName, trigger: r.trigger, mode: r.mode, alerts: r.alerts, open: r.openAlerts })) : mockUsedBy.value);
const usedCols = [
  { title: '规则', key: 'rule', width: '36%' },
  { title: '触发', dataIndex: 'trigger', width: '14%' },
  { title: '使用方式', dataIndex: 'mode', width: '28%', ellipsis: { showTitle: true } },
  { title: '告警（实时）', key: 'alerts', width: '22%', align: 'right' as const },
];

const rd = reactive<{ key: string; items: RunDaily[] }>({ key: '', items: [] });
const trendLoading = ref(false), trendError = ref('');
const dailyKey = () => JSON.stringify([actionContextKey(), cur.value.id]);
if (real) {
  let n = 0;
  watch([dailyKey, ready, tab, sub, runsView], async () => {
    const k = ++n; const key = dailyKey();
    Object.assign(rd, { key, items: [] });
    trendLoading.value = false; trendError.value = '';
    if (!ready.value || !cur.value.id || !(tab.value === 'monitor' || (sub.value === 'runs' && runsView.value === 'monitor'))) return;
    trendLoading.value = true;
    try { const items = await getRunDaily(cur.value.id); if (mounted && k === n && key === dailyKey()) rd.items = items; }
    catch (e) { if (mounted && k === n && key === dailyKey()) trendError.value = `执行趋势加载失败：${apiMsg(e)}`; }
    finally { if (mounted && k === n && key === dailyKey()) trendLoading.value = false; }
  }, { immediate: true, flush: 'sync' });
}
const daily = computed(() => live.value ? rd.key === dailyKey() ? rd.items : [] : runDaily(cur.value.id));
const chartOption = computed(() => ({
  grid: { left: 32, right: 8, top: 28, bottom: 24 },
  legend: { top: 0, right: 0, itemWidth: 10, itemHeight: 10, textStyle: { color: GRAY.g8, fontSize: 12 } },
  tooltip: { trigger: 'axis' },
  xAxis: { type: 'category', data: daily.value.map((d) => d.date), axisLine: { lineStyle: { color: GRAY.g6 } }, axisTick: { show: false }, axisLabel: { color: GRAY.g8, fontSize: 12, interval: 3 } },
  yAxis: { type: 'value', minInterval: 1, axisLabel: { color: GRAY.g8, fontSize: 12 }, splitLine: { lineStyle: { color: GRAY.g4 } } },
  series: [
    { name: '成功', type: 'bar', stack: 'r', barWidth: 10, data: daily.value.map((d) => d.ok), itemStyle: { color: GRAY.g7 } },
    { name: '结果未知', type: 'bar', stack: 'r', data: daily.value.map((d) => d.unknown), itemStyle: { color: STATUS.warning } },
    { name: '失败', type: 'bar', stack: 'r', data: daily.value.map((d) => d.failed), itemStyle: { color: STATUS.error } },
  ],
}));
const abnormalRows = shallowRef<ActionRun[]>([]), abnormalLoading = ref(false), abnormalError = ref('');
if (real) {
  let sequence = 0;
  watch([dailyKey, ready, tab, sub, runsView], async () => {
    const revision = ++sequence, key = dailyKey();
    abnormalRows.value = []; abnormalLoading.value = false; abnormalError.value = '';
    if (!ready.value || !cur.value.id || !(tab.value === 'monitor' || (sub.value === 'runs' && runsView.value === 'monitor'))) return;
    abnormalLoading.value = true;
    try {
      const results = await Promise.all(['失败', '结果未知'].map(status => listActionRuns(cur.value.id, { page: 1, size: 4, status })));
      if (mounted && revision === sequence && key === dailyKey()) {
        abnormalRows.value = results.flatMap(result => result.items).sort((left, right) => right.at.localeCompare(left.at)).slice(0, 4);
      }
    } catch (error) {
      if (mounted && revision === sequence && key === dailyKey()) abnormalError.value = `异常记录加载失败：${apiMsg(error)}`;
    } finally {
      if (mounted && revision === sequence && key === dailyKey()) abnormalLoading.value = false;
    }
  }, { immediate: true });
}
const recentAbnormal = computed(() => real ? abnormalRows.value : runsOf(cur.value.id).filter((r) => r.status === '失败' || r.status === '结果未知').slice(0, 4));

/* 参数、提交条件、写回分页 */
const paramsViewport = shallowRef<HTMLElement | null>(null), runsViewport = shallowRef<HTMLElement | null>(null);
const condViewport = shallowRef<HTMLElement | null>(null), usedViewport = shallowRef<HTMLElement | null>(null);
const editViewport = shallowRef<HTMLElement | null>(null), effectViewport = shallowRef<HTMLElement | null>(null);
const condPage = ref(1), usedPage = ref(1), editPage = ref(1), effectPage = ref(1);
const pq = usePagedQuery({ defaultSize: 10, prefix: 'p', adaptive: { container: paramsViewport, rowHeight: 40, rowSelector: '.ant-table-row', min: 1 } });
const { size: condSize } = useAdaptivePageSize({ container: condViewport, rowHeight: 40, rowSelector: '.ant-table-row', min: 1, initialSize: 1, onSizeChange: () => { condPage.value = 1; } });
const { size: usedSize } = useAdaptivePageSize({ container: usedViewport, rowHeight: 40, rowSelector: '.ant-table-row', min: 1, initialSize: 1, onSizeChange: () => { usedPage.value = 1; } });
const { size: editSize } = useAdaptivePageSize({ container: editViewport, rowHeight: 40, rowSelector: '.ant-table-row', min: 1, initialSize: 1, onSizeChange: () => { editPage.value = 1; } });
const { size: effectSize } = useAdaptivePageSize({ container: effectViewport, rowHeight: 40, rowSelector: '.ant-table-row', min: 1, initialSize: 1, onSizeChange: () => { effectPage.value = 1; } });
const visibleConds = computed(() => paginate(conds.value, { page: condPage.value, size: condSize.value }).items);
const visibleUsedBy = computed(() => paginate(usedBy.value, { page: usedPage.value, size: usedSize.value }).items);
const visibleEdits = computed(() => paginate(wbEdits.value, { page: editPage.value, size: editSize.value }).items);
const visibleEffects = computed(() => paginate(wbEffects.value, { page: effectPage.value, size: effectSize.value }).items);
watch(() => cur.value.id, () => { condPage.value = 1; usedPage.value = 1; editPage.value = 1; effectPage.value = 1; });

const paramPage = reactive({ items: [] as (ActionParam & { _key: string; _mark: string })[], total: 0 });
const paramsLoading = ref(false);
if (real) {
  let seq = 0, scope = '';
  watch([actionContextKey, () => cur.value.id, ready, isDraft, tab, sub, pq.page, pq.size], async () => {
    const n = ++seq, key = actionContextKey(), id = cur.value.id;
    paramsLoading.value = false;
    const nextScope = JSON.stringify([key, id]);
    if (scope !== nextScope) { scope = nextScope; paramPage.items = []; paramPage.total = 0; }
    if (!ready.value || !id || isDraft.value || sub.value || tab.value !== 'params') return;
    paramsLoading.value = true;
    try {
      const r = await listActionParams(id, pq.page.value, pq.size.value);
      if (!mounted || n !== seq || key !== actionContextKey()) return;
      paramPage.items = r.items.map(p => ({ ...p, _key: p.api, _mark: '' })); paramPage.total = r.total;
      if (r.page && r.page !== pq.page.value) pq.page.value = r.page;
    } catch (e) { if (mounted && n === seq && key === actionContextKey()) { paramPage.items = []; message.error(`参数加载失败：${apiMsg(e)}`); } }
    finally { if (mounted && n === seq && key === actionContextKey()) paramsLoading.value = false; }
  }, { immediate: true, flush: 'sync' });
}
const params = computed(() => real && !isDraft.value ? paramPage : paginate(flat(paramSec.rows.value), { page: pq.page.value, size: pq.size.value }));
const paramCols = fitColumns([
  { title: '参数名称', key: 'name', width: 180 },
  { title: '类型', key: 'type', width: 180 },
  { title: '必填', key: 'required', width: 72 },
  { title: '默认值', key: 'def', width: 220 },
  { title: '校验规则', dataIndex: 'rule', ellipsis: { showTitle: true } },
]);

const conds = computed(() => flat(condSec.rows.value));
const liveConds = computed(() => conds.value.filter((c) => c._mark !== '删除'));
const condCols = fitColumns([
  { title: '模板', dataIndex: 'kind', width: 110 },
  { title: '条件', dataIndex: 'name', width: 160 },
  { title: '表达式', key: 'expr', ellipsis: true },
  { title: '不满足时提示', dataIndex: 'fail', width: 300, ellipsis: { showTitle: true } },
]);

const wbEdits = computed(() => flat(editSec.rows.value));
const wbEffects = computed(() => flat(effSec.rows.value));
const sys = computed(() => live.value ? writebackSystems().find((item) => item.id === eff.value.sysId) : extSystemById(eff.value.sysId));
const internal = computed(() => !eff.value.sysId);
const flow = computed(() => {
  const a = eff.value;
  const ruleGen = a.usedBy.some((id) => RULE_ACTION[id] === a.id);
  const items: { time: string; text: string; desc?: string; status?: 'done' | 'warn' | 'error' | 'unknown' }[] = [];
  const n = () => String(items.length + 1);
  if (ruleGen) items.push({ time: n(), text: '规则生成 ⇒ 待确认', desc: '规则命中只生成动作，确认人确认后才提交；确认前可撤回', status: 'warn' });
  items.push({ time: n(), text: '校验提交条件', desc: `${liveConds.value.length} 项，任一不满足即拒绝提交` });
  if (sys.value) {
    items.push({ time: n(), text: `排队调用 ${sys.value.name}`, desc: `超时 ${a.timeout}；幂等键 ${sys.value.idemKey}` });
    items.push({ time: n(), text: '外部明确返回失败 ⇒ 记录失败', desc: '修正原因后可重新发起', status: 'error' });
    items.push({ time: n(), text: '超时或无响应 ⇒ 结果未知 · 待对账', desc: `不重试；${UNKNOWN_FOLLOWUP}`, status: 'unknown' });
  }
  items.push({ time: n(), text: '提交本体编辑', desc: '写回成功后才提交，保证本体与外部系统一致' });
  items.push({ time: n(), text: '执行副作用（异步）', desc: '通知、事件；失败不影响动作结果' });
  return items;
});

const mappingOptions = ref<ActionExecutionOptions | null>(null);
if (real) watch([tab, sub, actionContextKey], async () => {
  const context = actionContextKey();
  const needed = sub.value === 'edit' || createOpen.value || ['writeback', 'params'].includes(tab.value);
  if (!needed) return;
  if (mappingOptions.value === null) {
    try {
      const options = await getActionExecutionOptions();
      if (mounted && context === actionContextKey()) mappingOptions.value = options;
    } catch { /* Fields remain readable by API names. */ }
  }
}, { immediate: true });
watch(actionContextKey, () => { mappingOptions.value = null; });

function mappingDescription(raw: string, objectId: string) {
  if (!raw || raw === '—') return '—';
  let data: any;
  try { data = JSON.parse(raw); } catch { return raw; }
  if (!data || typeof data !== 'object' || Array.isArray(data)) return '已配置内容，点击编辑查看';
  if (data.from && data.to) return '已选择关联的两个对象';
  const values = data.values ?? data.payload ?? data;
  if (!values || typeof values !== 'object' || Array.isArray(values)) return '已配置内容，点击编辑查看';
  const obj = mappingOptions.value?.objects.find(item => [item.id, item.api, item.name].includes(objectId));
  const describeSource = (source: any) => {
    if (!source || typeof source !== 'object') return '已配置取值';
    if ('param' in source) return `参数：${paramsOf(cur.value).find(p => p.api === source.param)?.name || source.param}`;
    if ('function' in source) return `函数：${mappingOptions.value?.functions.find(f => f.id === source.function)?.name || source.function}`;
    if ('value' in source) return source.value === null ? '空值' : typeof source.value === 'boolean' ? (source.value ? '是' : '否') : typeof source.value === 'object' ? '结构化值' : String(source.value);
    return '已配置取值';
  };
  const rows = Object.entries(values).filter(([key]) => !['target', 'object', 'version'].includes(key));
  return rows.length ? rows.map(([field, source]) => `${obj?.properties.find(p => p.api === field)?.name || field}：${describeSource(source)}`).join('；') : '未配置字段';
}
const editCols = fitColumns([
  { title: '操作', dataIndex: 'op', width: 84 },
  { title: '对象', key: 'obj', width: 180 },
  { title: '字段映射', key: 'field', ellipsis: { showTitle: true } },
]);
const effectCols = fitColumns([
  { title: '类型', dataIndex: 'kind', width: 88 },
  { title: '目标', dataIndex: 'target', width: 240, ellipsis: { showTitle: true } },
  { title: '时机', dataIndex: 'when', width: 160, ellipsis: { showTitle: true } },
  { title: '传递内容', key: 'note', ellipsis: { showTitle: true } },
]);

function resolveObjectName(idOrApi: string) {
  if (!idOrApi || idOrApi === '*') return idOrApi === '*' ? '多对象动态编辑批' : '—';
  const obj = mappingOptions.value?.objects.find(o => o.id === idOrApi || o.api === idOrApi || o.name === idOrApi);
  return obj?.name || mappingOptions.value?.relations.find(r => r.id === idOrApi || r.name === idOrApi)?.name || idOrApi;
}

/* 执行记录 */
const RUN_FILTERS = ['全部', '待确认', '审批中', '执行中', '成功', '失败', '结果未知', '已对账', '已撤回'];
const runFilter = computed({
  get: () => (RUN_FILTERS.includes(route.query.rs as string) ? (route.query.rs as string) : '全部'),
  set: (v) => navigate({ ...route.query, rs: v === '全部' ? undefined : v, rpage: undefined }),
});
const rq = usePagedQuery({ defaultSize: 10, prefix: 'r', adaptive: { container: runsViewport, rowHeight: 40, rowSelector: '.ant-table-row', min: 1 } });
const runRows = computed(() => runsOf(cur.value.id).filter((r) => runFilter.value === '全部' || r.status === runFilter.value));
const remoteRuns = reactive({ items: [] as ReturnType<typeof runsOf>, total: 0 });
if (real) {
  let seq = 0, scope = '';
  watch([actionContextKey, () => cur.value.id, ready, tab, sub, runsView, runFilter, rq.page, rq.size], async () => {
    const n = ++seq, key = actionContextKey(), id = cur.value.id;
    const nextScope = JSON.stringify([key, id, runFilter.value]);
    if (scope !== nextScope) { scope = nextScope; remoteRuns.items = []; remoteRuns.total = 0; }
    if (!ready.value || !id || !(tab.value === 'runs' || (sub.value === 'runs' && runsView.value === 'runs'))) return;
    try {
      const r = await listActionRuns(id, { page: rq.page.value, size: rq.size.value, status: runFilter.value });
      if (!mounted || n !== seq || key !== actionContextKey()) return;
      Object.assign(remoteRuns, r); if (r.page && r.page !== rq.page.value) rq.page.value = r.page;
    } catch (e) { if (mounted && n === seq && key === actionContextKey()) { remoteRuns.items = []; message.error(`执行记录加载失败：${apiMsg(e)}`); } }
  }, { immediate: true, flush: 'sync' });
}
const runs = computed(() => real ? remoteRuns : paginate(runRows.value, { page: rq.page.value, size: rq.size.value }));
const runCols = [
  { title: '时间', dataIndex: 'at', width: 172 },
  { title: '执行记录', key: 'id', width: 170 },
  { title: '目标对象', key: 'obj', width: 200, ellipsis: true },
  { title: '参数摘要', dataIndex: 'summary', ellipsis: { showTitle: true } },
  { title: '发起人', key: 'initiator', width: 120 },
  { title: '确认人', dataIndex: 'confirmer', width: 80 },
  { title: '来源', dataIndex: 'source', width: 84 },
  { title: '结果', key: 'status', width: 150 },
  { title: '耗时', key: 'ms', width: 80, align: 'right' as const },
];
const runStatusTone = (s: RunStatus) => (s === '失败' ? 'error' : s === '待确认' || s === '审批中' || s === '结果未知' ? 'warning' : s === '执行中' ? 'running' : 'normal');

const policyText = computed(() => {
  if (!real) return cur.value.approval || '已配置';
  if (shownPolicy.value == null) return policyInfo.value.policyStatus === 'unconfigured' ? '未配置' : '未记录';
  if (policyInfo.value.policyStatus === 'invalid' && !policySec.rows.value[0]?.mark) return '原策略格式不受支持（按确认后执行）';
  return ({ suggest: '仅建议', confirm: '确认后执行', auto: '满足条件后自动执行' } as Record<string, string>)[(shownPolicy.value as any)?.mode] ?? '已配置';
});

const statusTone = (s: string) => (s === '已发布' ? 'normal' : s === '草稿' || s.startsWith('草稿') ? 'draft' : 'warning');

const headerFacts = computed(() => [
  ['关联对象', cur.value.target || '—'],
  ['业务分组', cur.value.group || '—'],
  ['负责人', cur.value.owner || '—'],
  ['执行策略', policyText.value],
  ['写回目标', eff.value.system || '本体内生效'],
]);

const detailTabs = computed<DetailTab[]>(() => [
  { key: 'params', label: '参数', count: params.value.total || undefined },
  { key: 'conds', label: '提交条件', count: liveConds.value.length || undefined },
  { key: 'writeback', label: '执行实现' },
  { key: 'used', label: '引用', count: usedBy.value.length || undefined },
]);

const deletion = useDefinitionDelete('action', {
  target: () => cur.value.id ? { id: cur.value.id, name: `${cur.value.name}（${cur.value.api}）` } : undefined,
  enabled: () => real && !readonly.value && ready.value && !dirty.value && !editSubDirty.value && !createOpen.value,
  context: actionContextKey,
  afterDelete: async (id, current) => {
    invalidateActionSnapshot();
    realList.items = realList.items.filter(item => item.id !== id);
    await navigate({ ...route.query, action: undefined, sub: undefined, view: undefined });
    if (!current()) return;
    await loadSnapshot();
    if (current()) deleteTick.value++;
  },
});

const moreMenuItems = computed<ActionMenuItem[]>(() => [
  ...(real ? [{ key: 'trial', label: hasTrialResult.value ? '查看校验结果' : '校验提交条件', disabled: !ready.value || dirty.value || !!currentApiContext().previewAs || cur.value.status === '草稿' }] : []),
  { key: 'monitor', label: '运行概况统计' },
  { key: 'copy', label: '复制调用标识', disabled: !cur.value.api },
  ...(real ? [{ key: 'delete', label: '删除动作类型', danger: true, disabled: !deletion.allowed.value || deletion.busy.value, tip: readonly.value ? reason.value : deletion.error.value }] : []),
]);

async function copyIdentifier() {
  if (!cur.value.api) return;
  try {
    await navigator.clipboard?.writeText(cur.value.api);
    message.success('已复制调用标识');
  } catch {
    message.info(`调用标识：${cur.value.api}`);
  }
}

function onMoreSelect(key: string) {
  if (key === 'trial') { dryRun(); return; }
  if (key === 'monitor') { void openSub('runs', { rview: 'monitor' }); return; }
  if (key === 'copy') { void copyIdentifier(); return; }
  if (key === 'delete') deletion.run();
}

const catalogColumns = [
  { title: '动作名称', key: 'name', ellipsis: true },
  { title: '关联对象', key: 'target', width: 180, ellipsis: true },
  { title: '业务分组', key: 'group', width: 160, ellipsis: true },
  { title: '状态', key: 'status', width: 130 },
];
const customCatalogRow = (record: ActionTypeRow) => ({ onClick: () => pick(record.id), class: 'at-click-row' });
const switcherItems = computed<EntitySwitcherItem[]>(() => list.value.map((row) => ({
  id: row.id,
  name: row.name,
  group: row.group || '未分组',
  countText: row.target || undefined,
  statusText: row.status || '已发布',
  statusTone: statusTone(row.status || '已发布'),
})));
const switcherGroup = computed({ get: () => group.value === '全部' ? '' : group.value, set: (v: string) => { group.value = v || '全部'; } });
const switcherGroupOptions = computed(() => [{ value: '', label: '全部' }, ...groups.value.filter(g => g !== '全部').map(g => ({ value: g, label: g }))]);

useAssistantCurrentDefinition('action', () => cur.value.id, () => readonly.value || createOpen.value || dirty.value || editSubDirty.value || isDraft.value);
</script>

<template>
  <!-- 第 3 级：新建动作子界面 -->
  <NewActionEventForm v-if="real" :assistant-draft="assistantDraft" v-model:open="createOpen" kind="action" :options="createOptions" :row-forms="FORMS" @saved="onCreated" />

  <template v-if="!createOpen">
    <Teleport v-if="extraMounted && sub !== 'edit' && sub !== 'runs'" to="#page-extra">
      <a-tooltip :title="!real ? '需要真实接口' : readonly ? reason : ''">
        <a-button :disabled="readonly || !real" @click="openChange('新建动作类型', true)">新建动作类型</a-button>
      </a-tooltip>
    </Teleport>

    <!-- 第 1 级：动作目录（仅 ?mode=list 或空库时展示） -->
    <CatalogPage v-if="listMode || !activeId" title="动作类型">
      <template #filters>
        <a-select v-if="groups.length > 1" v-model:value="group" :options="groups.map((g) => ({ value: g, label: g === '全部' ? '全部业务分组' : g }))" class="at-group-sel" />
        <a-input-search v-model:value="kw" placeholder="搜索动作名称..." allow-clear class="at-search-input" />
      </template>
      <template #actions>
        <a-button v-if="activeId" @click="pick(activeId)">返回动作详情</a-button>
        <a-tooltip :title="!real ? '需要真实接口' : readonly ? reason : ''">
          <a-button type="primary" :disabled="readonly || !real" @click="openChange('新建动作类型', true)">新建动作类型</a-button>
        </a-tooltip>
      </template>

      <a-alert v-if="loadErr" type="error" :message="`动作类型加载失败：${loadErr}`" show-icon class="at-inline-alert" />
      <a-table :columns="catalogColumns" :data-source="list" :loading="real && !snapshotReady()" :pagination="false" row-key="id" size="middle"
        :custom-row="customCatalogRow">
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'name'"><span class="at-row-title">{{ record.name }}</span></template>
          <template v-else-if="column.key === 'target'"><span class="c-2">{{ record.target || '—' }}</span></template>
          <template v-else-if="column.key === 'group'"><span class="c-2">{{ record.group || '—' }}</span></template>
          <template v-else-if="column.key === 'status'"><StatusDot :tone="statusTone(record.status)" :text="record.status || '已发布'" /></template>
        </template>
      </a-table>

      <template #footer>
        <AppPagination v-model:page="lpage" v-model:size="listSize" :total="listTotal" unit="个" :empty="false" />
      </template>
    </CatalogPage>

    <!-- 第 3 级：编辑动作子界面 -->
    <SubPage v-else-if="sub === 'edit'" :title="`编辑动作 · ${cur.name || selected}`" back-label="返回动作详情"
      :dirty="editSubDirty" :saving="editSaving" :can-save="canEdit && ready && !editSaving" :readonly="!canEdit"
      @back="closeEditSub" @cancel="closeEditSub" @save="saveEditSub">
      <div class="at-sub-wrap">
        <a-alert v-if="readonly" type="warning" :message="reason" show-icon />
        <a-alert v-else-if="loadErr" type="error" :message="`动作详情加载失败：${loadErr}`" show-icon />

        <a-spin :spinning="!ready">
          <div class="at-edit-sections">
            <!-- 基本信息 -->
            <section class="at-sub-section">
              <h3 class="at-h3">基本信息</h3>
              <a-form layout="vertical" :disabled="!canEdit || !real" class="at-edit-grid">
                <a-form-item label="动作名称" required><a-input v-model:value="editBasic.name" :maxlength="120" /></a-form-item>
                <a-form-item label="关联对象"><a-input :value="cur.target || '—'" disabled /></a-form-item>
                <a-form-item label="说明" class="at-wide"><a-textarea v-model:value="editBasic.desc" :rows="3" /></a-form-item>
              </a-form>
            </section>

            <!-- 执行策略 -->
            <section v-if="real && policyInfo.policyStatus" class="at-sub-section">
              <h3 class="at-h3">执行策略</h3>
              <ActionPolicyEditor :key="`${cur.id}:${editRevision}`" ref="policyEditor"
                :initial="shownPolicy ?? { mode: 'confirm', overflow: 'stage' }" :params="editParams" />
            </section>

            <!-- 参数 -->
            <section class="at-sub-section">
              <h3 class="at-h3">参数</h3>
              <EditableTable v-model:rows="editParams" :columns="editParamColumns" :row-key="editRowKey"
                :create-row="() => FORMS.params.blank()" add-text="添加参数" empty-text="暂无参数" :disabled="!canEdit">
                <template #cell-name="{ row }"><a-input v-model:value="row.name" :disabled="!canEdit" placeholder="参数名称" /></template>
                <template #cell-type="{ row }"><a-select v-model:value="row.type" :disabled="!canEdit" :options="editParamTypeOptions" /></template>
                <template #cell-required="{ row }"><a-switch v-model:checked="row.required" :disabled="!canEdit" /></template>
                <template #cell-def="{ row }">
                  <div class="at-cell-stack">
                    <ActionParamFunctionEditor v-if="real" :key="editRowKey(row)" ref="paramFunctionEditors"
                      v-model="row.def" :params="editParams" :parameter-api="row.api" />
                    <a-input v-if="!real || !isComputedDef(row.def)" v-model:value="row.def" :disabled="!canEdit" placeholder="默认值" />
                  </div>
                </template>
                <template #cell-rule="{ row }"><a-input v-model:value="row.rule" :disabled="!canEdit" placeholder="校验规则" /></template>
              </EditableTable>
            </section>

            <!-- 提交条件 -->
            <section class="at-sub-section">
              <h3 class="at-h3">提交条件</h3>
              <EditableTable v-model:rows="editConds" :columns="editCondColumns" :row-key="editRowKey"
                :create-row="() => FORMS.conds.blank()" add-text="添加提交条件" empty-text="暂无提交条件" :disabled="!canEdit">
                <template #cell-kind="{ row }"><a-select v-model:value="row.kind" :disabled="!canEdit" :options="['当前用户', '参数', '上下文对象'].map(v => ({ value: v, label: v }))" /></template>
                <template #cell-name="{ row }"><a-input v-model:value="row.name" :disabled="!canEdit" placeholder="条件名称" /></template>
                <template #cell-expr="{ row }">
                  <div class="at-cell-stack">
                    <ConditionReferencePicker v-if="real" v-model:value="row.expr" :object-type="cur.targetKind" :disabled="!canEdit"
                      @selected="item => Object.assign(row, { kind: '上下文对象', name: row.name || '核验已发布业务条件', fail: '未满足：' + item.name })" />
                    <a-textarea v-model:value="row.expr" :disabled="!canEdit" :rows="2" placeholder="表达式" />
                  </div>
                </template>
                <template #cell-fail="{ row }"><a-input v-model:value="row.fail" :disabled="!canEdit" placeholder="不满足时提示" /></template>
              </EditableTable>
            </section>

            <!-- 外部写回与执行映射 -->
            <section class="at-sub-section">
              <h3 class="at-h3">外部写回配置</h3>
              <a-form layout="vertical" :disabled="!canEdit" class="at-edit-grid">
                <a-form-item label="外部系统">
                  <a-select v-model:value="editCfg.sysId" :options="[{ value: null, label: '本体（无外部写回）' }, ...writebackSystems().map(s => ({ value: s.id, label: s.name }))]" />
                </a-form-item>
                <a-form-item label="逻辑接口" :required="!!editCfg.sysId">
                  <HttpEndpointSelect v-if="real" v-model="editCfg" :disabled="!canEdit" />
                  <a-input v-else v-model:value="editCfg.endpoint" :disabled="!canEdit || !editCfg.sysId" />
                </a-form-item>
                <a-form-item label="幂等键规则" :required="!!editCfg.sysId" class="at-wide">
                  <a-input v-model:value="editCfg.idemKey" :disabled="!canEdit || !editCfg.sysId" />
                </a-form-item>
              </a-form>
              <ActionHttpMappingEditor v-if="real && editCfg.sysId && !editDatabaseWriteback && !editCfg.httpEndpointId"
                ref="httpMappingEditor" v-model="editCfg.httpMapping" :params="editParams" :target-object="cur.targetKind" />
              <p v-if="editDatabaseWriteback" class="at-muted">数据库字段映射与独立写账号在外部系统“数据库写回授权”中配置；这里填写逻辑接口说明与幂等键规则。</p>
            </section>

            <!-- 本体编辑（全行同时可见） -->
            <section class="at-sub-section">
              <div class="at-sub-head">
                <h3 class="at-h3">本体编辑（写回成功后提交）</h3>
                <a-button :disabled="!canEdit" @click="editEdits.push(FORMS.edits.blank())">+ 添加本体编辑</a-button>
              </div>
              <div v-if="!editEdits.length" class="at-muted">暂无本体编辑</div>
              <div v-for="(item, idx) in editEdits" :key="editRowKey(item)" class="at-inline-block">
                <div class="at-inline-head">
                  <span class="at-row-title">{{ item.op }} · {{ resolveObjectName(item.obj) || '待选择对象' }}</span>
                  <button type="button" class="ui-text-btn at-remove-btn" :disabled="!canEdit" @click="editEdits.splice(idx, 1)">移除</button>
                </div>
                <ActionExecutionEditor v-if="real" ref="executionEditors" v-model="editEdits[idx]" :disabled="!canEdit"
                  section="edits" :action="cur" :params="editParams" />
                <a-form v-else layout="vertical" :disabled="!canEdit" class="at-edit-grid">
                  <a-form-item label="操作"><a-select v-model:value="item.op" :options="['修改', '新建', '关联'].map(v => ({ value: v, label: v }))" /></a-form-item>
                  <a-form-item label="对象" required><a-input v-model:value="item.obj" /></a-form-item>
                  <a-form-item label="字段" required class="at-wide"><a-input v-model:value="item.field" /></a-form-item>
                </a-form>
              </div>
            </section>

            <!-- 副作用（全行同时可见） -->
            <section class="at-sub-section">
              <div class="at-sub-head">
                <h3 class="at-h3">副作用（异步，失败不影响动作结果）</h3>
                <a-button :disabled="!canEdit" @click="editEffects.push(FORMS.effects.blank())">+ 添加副作用</a-button>
              </div>
              <div v-if="!editEffects.length" class="at-muted">暂无副作用</div>
              <div v-for="(item, idx) in editEffects" :key="editRowKey(item)" class="at-inline-block">
                <div class="at-inline-head">
                  <span class="at-row-title">{{ item.kind }} · {{ item.target || '待配置目标' }}</span>
                  <button type="button" class="ui-text-btn at-remove-btn" :disabled="!canEdit" @click="editEffects.splice(idx, 1)">移除</button>
                </div>
                <ActionExecutionEditor v-if="real" ref="executionEditors" v-model="editEffects[idx]" :disabled="!canEdit"
                  section="effects" :action="cur" :params="editParams" />
                <a-form v-else layout="vertical" :disabled="!canEdit" class="at-edit-grid">
                  <a-form-item label="类型"><a-select v-model:value="item.kind" :options="['通知', '事件', 'Webhook'].map(v => ({ value: v, label: v }))" /></a-form-item>
                  <a-form-item label="目标" required><a-input v-model:value="item.target" /></a-form-item>
                  <a-form-item label="时机" required><a-input v-model:value="item.when" /></a-form-item>
                  <a-form-item label="说明"><a-input v-model:value="item.note" /></a-form-item>
                </a-form>
              </div>
            </section>

            <!-- 推演合同 -->
            <section v-if="real" class="at-sub-section">
              <h3 class="at-h3">推演合同</h3>
              <ActionSimulationEditor :key="`${cur.id}:${editRevision}`" ref="simulationEditor" inline
                :action-id="cur.id" :name="cur.name" :disabled="!canEdit" @saved="onBasicSaved" />
            </section>
          </div>
        </a-spin>
      </div>
    </SubPage>

    <!-- 第 3 级：试跑与运行记录子界面 -->
    <SubPage v-else-if="sub === 'runs'" :title="`试跑与运行记录 · ${cur.name || selected}`" back-label="返回动作详情" readonly @back="openSub()">
      <template #actions>
        <div class="at-sub-switch" role="tablist" aria-label="试跑与记录视图">
          <a-button :type="runsView === 'runs' ? 'primary' : 'default'" @click="runsView = 'runs'">执行记录</a-button>
          <a-button v-if="real" :type="runsView === 'trial' ? 'primary' : 'default'" :disabled="!ready || dirty || !!currentApiContext().previewAs || cur.status === '草稿'" @click="dryRun">校验提交条件</a-button>
          <a-button :type="runsView === 'monitor' ? 'primary' : 'default'" @click="runsView = 'monitor'">运行概况</a-button>
        </div>
      </template>

      <div class="at-runs-page">
        <template v-if="runsView === 'runs'">
          <div class="at-runs-tools">
            <a-segmented v-model:value="runFilter" :options="RUN_FILTERS.map(value => ({ value, label: value === '审批中' ? '历史待处理' : value }))" size="small" />
            <InfoTip text="规则生成的动作先待确认，确认人确认后才提交；点编号查看执行过程" />
          </div>
          <div ref="runsViewport" class="paged-scroll at-table-viewport">
            <a-table :columns="fitColumns(runCols)" :data-source="runs.items" :pagination="false" size="middle" table-layout="fixed" row-key="id"
              :locale="{ emptyText: cur.status === '草稿' ? '草稿未发布，暂无执行记录' : '没有符合条件的执行记录' }">
              <template #bodyCell="{ column, record }">
                <template v-if="column.key === 'id'"><button type="button" class="ui-text-btn num" @click="drawer.open('action', record.id)">{{ record.id }}</button></template>
                <template v-else-if="column.key === 'obj'">
                  <span :title="record.objLabel"><ObjRef v-if="record.objKind" :kind="record.objKind" :id="record.objId">{{ record.objLabel }}</ObjRef>
                  <span v-else class="num">{{ record.objLabel }}</span></span>
                </template>
                <template v-else-if="column.key === 'initiator'">
                  <ObjRef v-if="record.ruleId" kind="rule" :id="record.ruleId">规则 {{ record.ruleId }}</ObjRef>
                  <span v-else>{{ record.initiator }}</span>
                </template>
                <template v-else-if="column.dataIndex === 'source'">{{ typeof record.source === 'string' ? record.source : record.source?.type ?? '—' }}</template>
                <template v-else-if="column.key === 'status'">
                  <span v-if="record.status === '结果未知'" class="c-warning at-nw"><QuestionCircleOutlined /> 结果未知 · 待对账</span>
                  <StatusDot v-else :tone="runStatusTone(record.status)" :text="record.status === '审批中' ? '历史待处理' : record.status" />
                </template>
                <template v-else-if="column.key === 'ms'"><span class="num">{{ (record.ms / 1000).toFixed(2) }} 秒</span></template>
              </template>
            </a-table>
          </div>
          <AppPagination v-model:page="rq.page.value" v-model:size="rq.size.value" :total="runs.total" :default-size="rq.defaultSize" unit="条" :empty="false" />
        </template>

        <template v-else-if="runsView === 'trial' && real && cur.id">
          <ActionTrialForm :key="dryKey()" v-model:open="trialOpen" inline :action="cur" :cr="isDraft ? draft?.id : undefined"
            :disabled="!ready || !!currentApiContext().previewAs || (isDraft && dirty) || cur.status === '草稿'" @result="hasTrialResult = true" />
        </template>

        <div v-else class="at-monitor">
          <section class="at-monitor-section">
            <h3 class="at-h3">执行统计</h3>
            <a-spin v-if="real && (!ready || statsLoading)" />
            <a-alert v-else-if="statsError" type="error" :message="statsError" show-icon />
            <template v-else>
              <dl class="at-kv-grid">
                <div class="at-kv-row"><dt>执行次数</dt><dd class="num">{{ fmtInt(stats.total) }}</dd></div>
                <div class="at-kv-row"><dt>成功率</dt><dd class="num">{{ stats.total ? fmtPct(stats.rate, 1) : '—' }}</dd></div>
                <div class="at-kv-row"><dt>失败</dt><dd class="num" :class="{ 'c-error': stats.failed }">{{ stats.failed }}</dd></div>
                <div class="at-kv-row"><dt>结果未知</dt><dd class="num" :class="{ 'c-warning': stats.unknown }">{{ stats.unknown }}</dd></div>
              </dl>
              <div v-if="!statsLoading && !statsError && stats.total" class="at-chart">
                <a-spin v-if="trendLoading" />
                <a-alert v-else-if="trendError" type="error" :message="trendError" show-icon />
                <EChart v-else :option="chartOption" />
              </div>
              <a-empty v-else-if="(!real || ready) && !statsLoading && !statsError" description="暂无执行记录" />
            </template>
          </section>
          <section class="at-monitor-section">
            <h3 class="at-h3">最近异常</h3>
            <a-spin v-if="real && (!ready || abnormalLoading)" />
            <a-alert v-else-if="abnormalError" type="error" :message="abnormalError" show-icon />
            <a-empty v-else-if="!recentAbnormal.length" description="暂无异常记录" />
            <div v-for="r in recentAbnormal" :key="r.id" class="at-abn" :title="`${r.id} · ${r.at} · ${r.status}`">
              <button type="button" class="ui-text-btn num" @click="drawer.open('action', r.id)">{{ r.id }}</button>
              <span class="at-ell">{{ r.at }}</span>
              <span :class="r.status === '失败' ? 'c-error' : 'c-warning'">{{ r.status }}</span>
            </div>
          </section>
        </div>
      </div>
    </SubPage>

    <!-- 第 2 级：动作详情页（直达双层层次卡片 + 弹出切换） -->
    <DetailPage v-else v-model:tab="tab" :title="cur.name || activeId" :tabs="detailTabs" :seed="cur.group || activeId">
      <template v-if="isDraft && bannerDraft" #banner>
        <DraftBanner :draft="bannerDraft" @submit="de.submit()" @discard="onDiscard()" />
      </template>

      <template #switcher>
        <EntitySwitcher
          :current-name="cur.name || activeId"
          :active-id="activeId"
          :current-group="cur.group"
          :items="switcherItems"
          :loading="real && !snapshotReady()"
          :total="listTotal"
          :page="lpage"
          :size="listSize"
          :kw="kw"
          :group-filter="switcherGroup"
          :group-options="switcherGroupOptions"
          search-placeholder="搜索动作名称..."
          empty-text="没有匹配的动作类型"
          aria-label="切换动作类型"
          unit="个"
          list-label="查看目录"
          @pick="pick"
          @update:kw="kw = $event"
          @update:group-filter="switcherGroup = $event"
          @update:page="lpage = $event"
          @update:size="listSize = $event"
          @back-to-list="toCatalog"
        >
          <template #footer>
            <a-button type="primary" size="small" :disabled="readonly || !real" @click="openChange('新建动作类型', true)">新建动作</a-button>
          </template>
        </EntitySwitcher>
      </template>

      <template #status>
        <span v-if="cur.group" class="at-group-chip">{{ cur.group }}</span>
        <StatusDot :tone="statusTone(cur.status || '已发布')" :text="cur.status || '已发布'" />
      </template>

      <template #actions>
        <a-button @click="openSub('runs')">试跑与运行记录</a-button>
        <template v-if="real">
          <a-tooltip :title="readonly ? reason : ''">
            <a-button type="primary" :disabled="!canEdit" @click="openEditSub()">编辑动作</a-button>
          </a-tooltip>
        </template>
        <template v-else>
          <a-tooltip v-if="readonly" :title="reason"><a-button disabled>发起变更</a-button></a-tooltip>
          <a-button v-else-if="!draft" type="primary" @click="openChange(`${cur.name}（${cur.api}）`)">发起变更</a-button>
          <a-button v-else-if="!isDraft" type="primary" @click="setView('draft')">继续编辑草稿</a-button>
          <a-button v-else type="primary" :disabled="!canEdit" @click="openEditSub()">编辑动作</a-button>
        </template>
        <ActionMenu :items="moreMenuItems" @select="onMoreSelect" />
      </template>

      <template v-if="cur.desc" #description>
        <p class="at-hero-desc">{{ cur.desc }}</p>
      </template>

      <template #meta>
        <div class="at-fact-bar">
          <span v-for="[label, value] in headerFacts" :key="label" class="at-fact-item">
            <span class="ot-fact-label">{{ label }}：</span><span class="at-fact-val" :title="value">{{ value }}</span>
          </span>
        </div>
      </template>

      <a-alert v-if="deletion.error.value" type="error" :message="deletion.error.value" show-icon class="at-inline-alert" />
      <a-alert v-if="loadErr" type="error" :message="`动作类型加载失败：${loadErr}`" show-icon class="at-inline-alert" />
      <a-empty v-else-if="live && ready && !cur.id" description="所选动作类型不存在" class="at-empty" />
      <div v-else-if="!ready" class="at-wait"><a-spin /></div>
      <template v-else>
        <!-- 页签 1：参数（无 API 名列） -->
        <div v-if="tab === 'params'" class="at-tab-pane">
          <div ref="paramsViewport" class="paged-scroll">
            <a-table :loading="real && (!ready || paramsLoading)" :columns="paramCols" :data-source="params.items" :pagination="false" size="middle" table-layout="fixed" row-key="_key" :row-class-name="delRow"
              :locale="{ emptyText: real && (!ready || paramsLoading) ? '正在读取参数…' : '暂无参数' }">
              <template #bodyCell="{ column, record }">
                <template v-if="column.key === 'name'"><span class="at-row-title">{{ record.name }}</span></template>
                <template v-else-if="column.key === 'type'"><TypeBadge :type="record.type" :text="formatParamType(record.type)" /></template>
                <template v-else-if="column.key === 'required'">{{ record.required ? '是' : '否' }}</template>
                <template v-else-if="column.key === 'def'">{{ isComputedDef(record.def) ? '函数计算' : (record.def || '—') }}</template>
              </template>
            </a-table>
          </div>
        </div>

        <!-- 页签 2：提交条件 -->
        <div v-else-if="tab === 'conds'" class="at-tab-pane">
          <div ref="condViewport" class="paged-scroll">
            <a-table :columns="condCols" :data-source="visibleConds" :pagination="false" size="middle" table-layout="fixed" row-key="_key" :row-class-name="delRow"
              :locale="{ emptyText: '暂无提交条件' }">
              <template #bodyCell="{ column, record }">
                <template v-if="column.key === 'expr'"><span class="at-code" :title="record.expr">{{ record.expr }}</span></template>
              </template>
            </a-table>
          </div>
        </div>

        <!-- 页签 3：执行实现（纵向分区，无分段切换） -->
        <div v-else-if="tab === 'writeback'" class="at-writeback-pane">
          <section class="at-sub-section">
            <h3 class="at-h3">外部写回与执行策略</h3>
            <dl class="at-kv-grid">
              <div class="at-kv-row"><dt>外部系统</dt><dd :title="eff.system">{{ eff.system || '本体（无外部写回）' }}</dd></div>
              <div class="at-kv-row"><dt>逻辑接口</dt><dd class="num" :title="eff.endpoint">{{ eff.endpoint || '—' }}</dd></div>
              <div class="at-kv-row"><dt>HTTP 映射</dt><dd>{{ eff.httpMapping ? '已配置 HTTP 字段映射' : '平台标准请求和响应' }}</dd></div>
              <div class="at-kv-row"><dt>幂等键</dt><dd class="num" :title="eff.idemKey + (sys ? ` · 请求头 ${sys.idemKey}` : '')">{{ eff.idemKey || '—' }}<template v-if="sys"> · 请求头 {{ sys.idemKey }}</template></dd></div>
              <div class="at-kv-row"><dt>超时与重试</dt><dd>{{ [eff.timeout, eff.retry].filter(Boolean).join(' · ') || '—' }}</dd></div>
              <div class="at-kv-row"><dt>执行策略</dt><dd>{{ policyText }}</dd></div>
              <div class="at-kv-row"><dt>谁可以执行</dt><dd :title="cur.runners">{{ cur.runners || '按权限配置' }}</dd></div>
              <div class="at-kv-row">
                <dt>超时处理</dt>
                <dd>
                  <span v-if="internal" class="c-2">本体内部编辑，不存在结果未知</span>
                  <span v-else class="c-warning" :title="`结果未知 · 待对账：不重试，${UNKNOWN_FOLLOWUP}`"><QuestionCircleOutlined /> 结果未知 · 待对账：不重试，{{ UNKNOWN_FOLLOWUP }}</span>
                </dd>
              </div>
            </dl>
          </section>

          <section class="at-sub-section">
            <h3 class="at-h3">本体编辑（写回成功后提交）</h3>
            <div ref="editViewport" class="paged-scroll">
              <a-table :columns="editCols" :data-source="visibleEdits" :pagination="false" size="middle" row-key="_key" :row-class-name="delRow"
                :locale="{ emptyText: '暂无本体编辑' }">
                <template #bodyCell="{ column, record }">
                  <template v-if="column.key === 'obj'">{{ resolveObjectName(record.obj) }}</template>
                  <template v-else-if="column.key === 'field'">{{ mappingDescription(record.field, record.obj) }}</template>
                </template>
              </a-table>
            </div>
            <AppPagination v-model:page="editPage" :size="editSize" :total="wbEdits.length" unit="条" :empty="false" />
          </section>

          <section class="at-sub-section">
            <h3 class="at-h3">副作用（异步，失败不影响动作结果）</h3>
            <div ref="effectViewport" class="paged-scroll">
              <a-table :columns="effectCols" :data-source="visibleEffects" :pagination="false" size="middle" row-key="_key" :row-class-name="delRow"
                :locale="{ emptyText: '暂无副作用' }">
                <template #bodyCell="{ column, record }">
                  <template v-if="column.key === 'note'">{{ mappingDescription(record.note, '') }}</template>
                </template>
              </a-table>
            </div>
            <AppPagination v-model:page="effectPage" :size="effectSize" :total="wbEffects.length" unit="条" :empty="false" />
          </section>

          <Disclosure title="执行顺序说明">
            <StatusTimeline :items="flow" class="at-order" />
          </Disclosure>

          <Disclosure title="开发者信息">
            <dl class="at-kv-grid">
              <div class="at-kv-row">
                <dt>调用标识</dt>
                <dd class="at-code-cell"><code class="num">{{ cur.api || '—' }}</code><button v-if="cur.api" type="button" class="ui-text-btn" @click="copyIdentifier">复制</button></dd>
              </div>
              <div v-if="cur.targetApi" class="at-kv-row"><dt>目标对象标识</dt><dd class="num">{{ cur.targetApi }}</dd></div>
              <div v-if="eff.sysId" class="at-kv-row"><dt>外部系统编号</dt><dd class="num">{{ eff.sysId }}</dd></div>
            </dl>
          </Disclosure>
        </div>

        <!-- 页签 4：引用 -->
        <div v-else-if="tab === 'used'" class="at-tab-pane">
          <div v-if="live && usedState.error" role="alert" class="at-inline-alert">
            引用规则加载失败：{{ usedState.error }} <a-button type="link" @click="loadUsedBy">重试</a-button>
          </div>
          <div v-else ref="usedViewport" class="paged-scroll">
            <a-table :loading="live && (!ready || usedState.loading)" :columns="usedCols" :data-source="visibleUsedBy" :pagination="false" size="middle" table-layout="fixed" row-key="id"
              :locale="{ emptyText: live && (!ready || usedState.loading) ? '正在加载引用规则…' : '暂无规则使用，可从问数、动作中心或对象详情发起' }">
              <template #bodyCell="{ column, record }">
                <template v-if="column.key === 'rule'"><ObjRef kind="rule" :id="record.id">{{ record.id }}</ObjRef><span class="c-1 at-gap">{{ record.name }}</span></template>
                <template v-else-if="column.key === 'alerts'">
                  <span class="num">{{ record.alerts }}</span><span v-if="record.open" class="c-warning num">（待处理 {{ record.open }}）</span>
                </template>
              </template>
            </a-table>
          </div>
        </div>
      </template>

      <template v-if="!loadErr && ready && cur.id && ['params', 'conds', 'used'].includes(tab)" #footer>
        <AppPagination v-if="tab === 'params'" v-model:page="pq.page.value" v-model:size="pq.size.value" :total="params.total" :default-size="pq.defaultSize" unit="个" :empty="false" />
        <AppPagination v-else-if="tab === 'conds'" v-model:page="condPage" :size="condSize" :total="conds.length" unit="项" :empty="false" />
        <AppPagination v-else v-model:page="usedPage" :size="usedSize" :total="usedBy.length" unit="条" :empty="false" />
      </template>
    </DetailPage>
  </template>

  <StartChangeModal v-model:open="changeOpen" :target-name="changeTarget" @ok="onStart" />
</template>

<style scoped>
.at-group-sel { width: 150px; }
.at-search-input { width: 220px; }
.at-row-title { color: var(--text-1); font-weight: 500; }
.at-group-chip {
  display: inline-flex; align-items: center; height: 22px; padding: 0 9px; border-radius: 999px;
  background: var(--soft-chip-bg); color: var(--text-2); font-size: 12px; font-weight: 500;
}
.at-hero-desc { margin: 0 0 0 48px; color: var(--text-2); font-size: var(--font-body); line-height: 1.6; }
:deep(.at-click-row) { cursor: pointer; }
.at-inline-alert { margin: 12px 24px 0; }
.at-title-desc { min-width: 0; max-width: 440px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text-3); font-size: var(--font-body); font-weight: 400; }
.at-draft-banner { margin-bottom: 8px; }
.at-fact-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 24px; padding: 2px 0; }
.at-fact-item { display: inline-flex; align-items: baseline; min-width: 0; max-width: 360px; }
.ot-fact-label { flex: none; color: var(--text-3); }
.at-fact-val { color: var(--text-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.at-tab-pane { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.at-tab-pane :deep(.ant-table-wrapper) { padding: 0 12px; }
.at-tab-pane :deep(.ant-table-cell) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.at-writeback-pane { max-width: 1120px; padding: 12px 24px 36px; display: flex; flex-direction: column; gap: 12px; }
.at-sub-wrap { max-width: 1120px; padding: 16px 24px 40px; display: flex; flex-direction: column; gap: 12px; }
.at-edit-sections { display: flex; flex-direction: column; }
.at-sub-section { padding: 16px 0 20px; border-bottom: 1px solid var(--line-subtle, var(--g4)); display: flex; flex-direction: column; gap: 12px; }
.at-sub-section:first-child { padding-top: 4px; }
.at-sub-section:last-child { border-bottom: 0; }
.at-sub-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.at-h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); }
.at-edit-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 24px; }
.at-wide { grid-column: 1 / -1; }
.at-cell-stack { display: flex; flex-direction: column; gap: 6px; }
.at-inline-block { padding: 12px 0; border-top: 1px solid var(--line-subtle, var(--g4)); }
.at-inline-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 8px; }
.at-remove-btn { color: var(--text-3); }
.at-remove-btn:hover:not(:disabled) { color: var(--error); }
.at-muted { color: var(--text-3); margin: 0; }
.at-kv-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 36px; margin: 0; }
.at-kv-row { display: grid; grid-template-columns: 100px minmax(0, 1fr); align-items: baseline; column-gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.at-kv-row dt { margin: 0; color: var(--text-3); }
.at-kv-row dd { margin: 0; min-width: 0; color: var(--text-1); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.at-code-cell { display: inline-flex; align-items: center; gap: 10px; }
.at-code { font-family: Menlo, Consolas, "Noto Sans Mono CJK SC", monospace; color: var(--text-2); }
.at-gap { margin-left: 4px; }
.at-nw { white-space: nowrap; }
.at-order { min-width: 0; }
.at-wait { display: flex; align-items: center; justify-content: center; min-height: 240px; }
.at-empty { margin: 48px 0; }
.at-sub-switch { display: inline-flex; align-items: center; gap: 6px; }
.at-runs-page { flex: 1; min-height: 0; display: flex; flex-direction: column; padding: 16px 24px 20px; gap: 12px; }
.at-runs-tools { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.at-table-viewport { flex: 1; min-width: 0; min-height: 0; }
.at-monitor { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 32px; }
.at-monitor-section { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
.at-chart { height: 220px; }
.at-abn { display: grid; grid-template-columns: auto auto 1fr; column-gap: 12px; align-items: center; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); white-space: nowrap; }
.at-ell { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
:deep(.at-del td) { text-decoration: line-through; color: var(--text-3); }
@media (max-width: 900px) {
  .at-title-desc { display: none; }
  .at-edit-grid, .at-kv-grid, .at-monitor { grid-template-columns: minmax(0, 1fr); }
  .at-sub-wrap, .at-writeback-pane, .at-runs-page { padding: 12px 16px 24px; }
}
</style>
