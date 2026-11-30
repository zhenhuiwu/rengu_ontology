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
import { QuestionCircleOutlined, PlusOutlined, DeleteOutlined, PlayCircleOutlined, SaveOutlined, ReloadOutlined } from '@ant-design/icons-vue';
import AppPagination from '@/components/AppPagination.vue';
import ActionMenu, { type ActionMenuItem } from '@/components/ActionMenu.vue';
import Disclosure from '@/components/Disclosure.vue';
import EditableTable, { type EditableColumn } from '@/components/EditableTable.vue';
import StatusDot from '@/components/StatusDot.vue';
import TypeBadge from '@/components/TypeBadge.vue';
import CatalogPage from '@/components/layout/CatalogPage.vue';
import DetailPage, { type DetailTab } from '@/components/layout/DetailPage.vue';
import EntitySwitcher, { type EntitySwitcherItem } from '@/components/layout/EntitySwitcher.vue';
import FormModal from '@/components/layout/FormModal.vue';
import { createDefinitionCode } from '@/utils/definitionCode';
import { useDefinitionDelete } from '@/composables/useDefinitionDelete';
import { useUnsavedGuard } from '@/composables/useUnsavedGuard';
import ObjRef from '@/components/ObjRef.vue';
import StatusTimeline from '@/components/StatusTimeline.vue';
import { useDrawer } from '@/composables/useDrawer';
import { usePagedQuery } from '@/composables/usePagedQuery';
import { DEFAULT_PAGE_SIZE, useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
import { fitColumns } from '@/tableColumns';
import { GRAY, statusColors } from '@/theme';
import { paginate } from '@/mock/paginate';
import { RULES, ALERTS } from '@/mock/dynamic';
import { extSystemById } from '@/mock/extsys';
import {
  ACTION_TYPES, ACTION_GROUPS, RULE_ACTION, UNKNOWN_FOLLOWUP,
  runDaily, withSystem, ruleConfirmer,
  type ActionType, type ActionRun, type ActionParam, type SubmitCond, type OntologyEdit, type SideEffect,
} from '@/mock/actionEvent';
import DraftBanner from './parts/DraftBanner.vue';
import StartChangeModal from './parts/StartChangeModal.vue';
import NewActionEventForm from './parts/NewActionEventForm.vue';
import ActionTrialForm from './parts/ActionTrialForm.vue';
import ActionRunsDrawer from './parts/ActionRunsDrawer.vue';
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
import { getActionAuthorizations, getHttpEndpoints, saveActionAuthorizations } from '@/api/integration';
import {
  listAllFetchOperations,
  executeConnectorOperation,
  loadLocalActionPrefetch,
  saveActionPrefetchConfig,
  type ExtOperation,
  type ActionPrefetchEnrichment,
} from '@/api/connectors';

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
const firstId = ref('');
const apiMsg = (e: unknown) => (isApiError(e) ? e.message : String(e));
watch(actionContextKey, () => { const key = actionContextKey(); loadWritebackSystems().catch((e) => { if (mounted && key === actionContextKey()) message.error(`外部系统加载失败：${apiMsg(e)}`); }); }, { immediate: true });
if (real) {
  watch(actionContextKey, () => { const key = actionContextKey(); loadErr.value = ''; loadSnapshot().catch((e) => { if (mounted && key === actionContextKey()) loadErr.value = apiMsg(e); }); }, { immediate: true });
  let seq = 0;
  watch([group, kw, lpage, listSize, actionContextKey, deleteTick], async () => {
    const n = ++seq; const key = actionContextKey();
    if (realList.key !== key) {
      Object.assign(realList, { key, items: [], total: 0, groups: [] });
      firstId.value = '';
    }
    try {
      const r = await listActionTypes({ group: group.value, kw: kw.value, page: lpage.value, size: listSize.value });
      if (mounted && n === seq && key === actionContextKey()) {
        Object.assign(realList, { items: r.items, total: r.total, groups: r.groups });
        if (group.value === '全部' && !kw.value.trim() && lpage.value === 1) {
          firstId.value = r.items[0]?.id || '';
        } else if (!firstId.value && r.items[0]?.id) {
          firstId.value = r.items[0].id;
        }
        if (r.page && r.page !== lpage.value) lpage.value = r.page;
      }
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
const activeId = computed(() => selected.value || (!listMode.value ? (live.value ? firstId.value : (ACTION_TYPES[0]?.id || '')) : ''));
const cur = computed<ActionType>(() => {
  if (!activeId.value) return emptyAction;
  const all = actionTypes();
  return all.find((a) => a.id === activeId.value) ?? emptyAction;
});
const ready = computed(() => !real || snapshotReady() && (!cur.value.id || actionDetailReady(cur.value.id, isDraft.value)));

/* 第 2 级与第 3 级路由 */
const DETAIL_TABS = ['params', 'conds', 'writeback', 'prefetch', 'used'] as const;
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
    { k: 'name', label: '参数名', required: true }, { k: 'api', label: '标识', required: false },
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
interface EditFormSnapshot {
  basic: { name: string; desc: string };
  params: ActionParam[];
  conds: SubmitCond[];
  edits: OntologyEdit[];
  effects: SideEffect[];
  cfg: WbCfg;
}
const editBaseline = ref<EditFormSnapshot | null>(null);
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
const simulationEditor = ref<{ dirty: boolean; original: unknown; validateSimulation: () => string; buildSimulationRow: () => SectionChange | null; reload: () => Promise<void> } | null>(null);
const httpMappingEditor = ref<{ validate: () => boolean } | null>(null);
const executionEditors = ref<{ validate: () => boolean }[]>([]);
const paramFunctionEditorMap = new Map<number, { validate: () => boolean }>();
function bindParamFunctionEditor(row: object, el: unknown) {
  const key = editRowKey(row);
  if (el && typeof (el as { validate?: unknown }).validate === 'function') {
    paramFunctionEditorMap.set(key, el as { validate: () => boolean });
  } else {
    paramFunctionEditorMap.delete(key);
  }
}
const editDatabaseWriteback = computed(() => !!writebackSystems().find(s => s.id === editCfg.sysId)?.endpoint.startsWith('database://'));

const editParamTypeOptions = computed(() => (real ? [
  ...PARAM_TYPES.filter(t => !t.startsWith('对象引用')).map(t => ({ value: t, label: TYPE_DISPLAY[t] ?? t })),
  ...(mappingOptions.value?.objects ?? []).map(o => ({ value: `对象引用 · ${o.api}`, label: `对象引用 · ${o.name}` })),
] : PARAM_TYPES.map((t) => ({ value: t, label: TYPE_DISPLAY[t] ?? t }))));

const editParamColumns: EditableColumn[] = [
  { key: 'name', title: '参数名称', width: '20%' },
  { key: 'type', title: '数据类型', width: '18%' },
  { key: 'required', title: '必填', width: '64px', align: 'center' },
  { key: 'def', title: '默认值与计算规则', width: '32%' },
  { key: 'rule', title: '校验规则' },
];
const editCondColumns: EditableColumn[] = [
  { key: 'kind', title: '模板', width: '124px' },
  { key: 'name', title: '条件名称', width: '18%' },
  { key: 'expr', title: '表达式与引用' },
  { key: 'fail', title: '不满足时提示', width: '24%' },
];
function canonicalJsonValue(val: unknown): unknown {
  if (val === null || val === undefined || typeof val !== 'object') return val;
  if (Array.isArray(val)) return val.map(canonicalJsonValue);
  const out: Record<string, unknown> = {};
  for (const k of Object.keys(val as Record<string, unknown>).sort()) {
    const v = (val as Record<string, unknown>)[k];
    if (v !== undefined) out[k] = canonicalJsonValue(v);
  }
  return out;
}

function canonicalEditObj(rawObj: string, op: string): string {
  const obj = rawObj ?? '';
  if (op === '函数' && !obj) return '*';
  if (op === '函数' && obj === '*') return '*';
  const opts = mappingOptions.value;
  if (!opts) return obj;
  const isRel = op === '关联' || op === '解绑';
  const candidates = isRel ? opts.relations : opts.objects;
  const matches = candidates.filter((item) => item.id === obj || item.name === obj || ('api' in item && item.api === obj));
  return matches.length === 1 ? matches[0].id : obj;
}

function canonicalEditField(row: OntologyEdit): unknown {
  const raw = (row.field ?? '').trim();
  if (!raw) return null;
  let parsed: any;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return raw;
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return raw;
  if (row.op === '函数') {
    const fnVal = 'function' in parsed ? parsed : { function: '', version: '', inputs: {} };
    return canonicalJsonValue(fnVal);
  }
  if (row.op === '关联' || row.op === '解绑') {
    return canonicalJsonValue({ from: parsed.from ?? { param: '' }, to: parsed.to ?? { param: '' } });
  }
  if (row.op === '删除') {
    return canonicalJsonValue({ target: parsed.target ?? { context: 'id' } });
  }
  if (row.op === '新建') {
    const vals = parsed.values ?? parsed;
    const hasTarget = Boolean(parsed.target && parsed.target.mode !== 'blank');
    if (!hasTarget && Object.keys(vals || {}).length === 0) return null;
    return canonicalJsonValue(hasTarget ? { target: parsed.target, values: vals } : { values: vals });
  }
  const target = parsed.target ?? { context: 'id' };
  const vals = parsed.values ?? parsed;
  if (Object.keys(vals || {}).length === 0 && (target?.context === 'id' || target?.param === 'blank')) return null;
  return canonicalJsonValue({ target, values: vals });
}

function canonicalEffectNote(row: SideEffect): unknown {
  const raw = (row.note ?? '').trim();
  if (!raw) return null;
  let parsed: any;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return raw;
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return raw;
  if (row.kind === '事件') {
    const payload = parsed.payload ?? {};
    const objVal = parsed.object ?? { param: 'blank' };
    if (!parsed.version && Object.keys(payload).length === 0 && (!parsed.object || parsed.object?.context === 'id' || parsed.object?.param === 'blank' || parsed.object?.param === '')) {
      return null;
    }
    return canonicalJsonValue({ version: typeof parsed.version === 'string' ? parsed.version : '', object: objVal, payload });
  }
  const payload = parsed.payload ?? {};
  if (Object.keys(payload).length === 0) return null;
  return canonicalJsonValue({ payload });
}

function canonicalCfg(cfg: WbCfg): unknown {
  const sysId = cfg.sysId ?? null;
  const isDb = !!sysId && !!writebackSystems().find((s) => s.id === sysId)?.endpoint.startsWith('database://');
  if (isDb) {
    return {
      sysId,
      endpoint: cfg.endpoint && cfg.endpoint !== '—' ? cfg.endpoint : 'db_writeback',
      idemKey: cfg.idemKey ?? '',
      httpEndpointId: null,
      httpMapping: null,
    };
  }
  return {
    sysId,
    endpoint: cfg.endpoint ?? '',
    idemKey: cfg.idemKey ?? '',
    httpEndpointId: cfg.httpEndpointId ?? null,
    httpMapping: canonicalJsonValue(cfg.httpMapping ?? null),
  };
}

function canonicalEditSignature(snap: EditFormSnapshot): string {
  return JSON.stringify({
    basic: { name: snap.basic.name ?? '', desc: snap.basic.desc ?? '' },
    params: snap.params.map((p) => ({
      api: p.api ?? '',
      name: p.name ?? '',
      type: p.type ?? '',
      required: Boolean(p.required),
      def: p.def ?? '',
      rule: p.rule ?? '',
    })),
    conds: snap.conds.map((c) => ({
      kind: c.kind ?? '',
      name: c.name ?? '',
      expr: c.expr ?? '',
      fail: c.fail ?? '',
    })),
    edits: snap.edits.map((e) => ({
      op: e.op ?? '',
      obj: canonicalEditObj(e.obj ?? '', e.op ?? ''),
      field: canonicalEditField(e),
    })),
    effects: snap.effects.map((e) => ({
      kind: e.kind ?? '',
      target: e.target ?? '',
      when: e.when ?? '',
      note: canonicalEffectNote(e),
    })),
    cfg: canonicalCfg(snap.cfg),
  });
}

const editSubDirty = computed(() => sub.value === 'edit' && !!editBaseline.value && (
  canonicalEditSignature({
    basic: editBasic,
    params: editParams.value,
    conds: editConds.value,
    edits: editEdits.value,
    effects: editEffects.value,
    cfg: editCfg,
  }) !== canonicalEditSignature(editBaseline.value)
  || !!policyEditor.value?.dirty
  || !!simulationEditor.value?.dirty
));
const editGuard = useUnsavedGuard(editSubDirty);

const editPanels = reactive({ conds: false, writeback: false, edits: false, effects: false, sim: false });
const editWritebackSummary = computed(() => {
  if (!editCfg.sysId) return '本体内生效';
  return writebackSystems().find(s => s.id === editCfg.sysId)?.name || '已配置';
});

function cleanRows<T extends object>(rows: DiffRow<T>[]): T[] {
  return rows.filter(row => row.mark !== '删除').map(r => JSON.parse(JSON.stringify(r.data)) as T);
}
function initEditSub() {
  editBasicBaseline.value = { name: cur.value.name, desc: cur.value.desc ?? '' };
  Object.assign(editBasic, editBasicBaseline.value);
  editParams.value = cleanRows(paramSec.rows.value);
  editConds.value = cleanRows(condSec.rows.value);
  editEdits.value = cleanRows(editSec.rows.value);
  editEffects.value = cleanRows(effSec.rows.value);
  const cfg = cfgSec.rows.value[0]?.data ?? { sysId: null, endpoint: '—', idemKey: '', httpMapping: null, httpEndpointId: null };
  Object.assign(editCfg, JSON.parse(JSON.stringify(cfg)));
  editPanels.conds = false;
  editPanels.writeback = false;
  editPanels.edits = false;
  editPanels.effects = false;
  editPanels.sim = false;
  editBaseline.value = JSON.parse(JSON.stringify({
    basic: { ...editBasic },
    params: editParams.value,
    conds: editConds.value,
    edits: editEdits.value,
    effects: editEffects.value,
    cfg: { ...editCfg },
  })) as EditFormSnapshot;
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
    const raw = JSON.parse(JSON.stringify(item)) as Record<string, unknown>;
    delete raw._key;
    delete raw._mark;
    const row = raw as T;
    const key = keyOf(row);
    if (existingKeys.has(key)) sec.update(key, row);
    else sec.add(row);
  }
}

async function saveEditSub() {
  if (!canEdit.value || editSaving.value) return;
  if (real && !editBasic.name.trim()) { message.warning('请填写动作名称'); return; }
  if (editParams.value.some(p => !p.name.trim())) { message.warning('请填写全部参数名称'); return; }
  const usedApis = new Set<string>();
  for (const p of editParams.value) {
    if (!p.api?.trim() || usedApis.has(p.api)) {
      let next = createDefinitionCode('param');
      while (usedApis.has(next)) next = createDefinitionCode('param');
      p.api = next;
    }
    usedApis.add(p.api);
  }
  if (real && [...paramFunctionEditorMap.values()].some(ed => !ed.validate())) { message.warning('请选择有效的参数计算函数与输入'); return; }
  if (editConds.value.some(c => !c.name.trim() || !c.expr.trim() || !c.fail.trim())) { editPanels.conds = true; message.warning('请完整填写提交条件的名称、表达式与失败提示'); return; }
  if (new Set(editConds.value.map(c => c.name.trim())).size !== editConds.value.length) { editPanels.conds = true; message.warning('提交条件名称不能重复'); return; }
  if (editEdits.value.some(e => !e.obj.trim()) || new Set(editEdits.value.map(e => `${e.op}:${e.obj}`)).size !== editEdits.value.length) {
    editPanels.edits = true; message.warning('请填写完整的本体编辑对象，且操作与对象组合不能重复'); return;
  }
  if (editEffects.value.some(e => !e.target.trim()) || new Set(editEffects.value.map(e => e.target)).size !== editEffects.value.length) {
    editPanels.effects = true; message.warning('请填写完整的副作用目标，且目标不能重复'); return;
  }
  const execEditors = Array.isArray(executionEditors.value) ? executionEditors.value : [executionEditors.value].filter(Boolean);
  if (real && execEditors.some(ed => !ed.validate())) {
    if (editEdits.value.length) editPanels.edits = true;
    if (editEffects.value.length) editPanels.effects = true;
    message.warning('请完成本体编辑和副作用的目标与字段映射配置'); return;
  }
  if (editCfg.sysId && !String(editCfg.idemKey ?? '').trim()) { editPanels.writeback = true; message.warning('请填写幂等键规则'); return; }
  if (real && editCfg.sysId && !editDatabaseWriteback.value && !editCfg.httpEndpointId && !httpMappingEditor.value?.validate()) {
    editPanels.writeback = true; message.warning('请完整填写有效的 HTTP 字段映射'); return;
  }
  if (real && policyInfo.value.policyStatus && policyEditor.value && !policyEditor.value.validate()) {
    message.warning('请检查执行策略配置'); return;
  }
  if (real && simulationEditor.value) {
    const simIssue = simulationEditor.value.validateSimulation();
    if (simIssue) { editPanels.sim = true; message.warning(simIssue); return; }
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

    let savedPolicyMode: string | undefined;
    if (real && policyInfo.value.policyStatus && policyEditor.value?.dirty) {
      const policyVal = policyEditor.value.value() as { mode?: string } | null;
      savedPolicyMode = policyVal?.mode;
      if (policySec.rows.value.length) policySec.update('policy', policyVal);
      else policySec.add(policyVal);
    }

    const defRows: SectionChange[] = [];
    if (real) {
      const nextName = editBasic.name.trim();
      if (nextName !== editBasicBaseline.value.name) defRows.push({ key: 'name', op: 'update', before: editBasicBaseline.value.name, after: nextName });
      if (editBasic.desc !== editBasicBaseline.value.desc) defRows.push({ key: 'desc', op: 'update', before: editBasicBaseline.value.desc, after: editBasic.desc });
      if (savedPolicyMode === 'auto' && (cur.value.approval || '').trim() !== '免审') {
        defRows.push({ key: 'approval', op: 'update', before: cur.value.approval ?? '', after: '免审' });
      }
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
    { name: '结果未知', type: 'bar', stack: 'r', data: daily.value.map((d) => d.unknown), itemStyle: { color: statusColors.warning } },
    { name: '失败', type: 'bar', stack: 'r', data: daily.value.map((d) => d.failed), itemStyle: { color: statusColors.error } },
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
const paramsViewport = shallowRef<HTMLElement | null>(null);
const runsDrawerRef = shallowRef<InstanceType<typeof ActionRunsDrawer> | null>(null);
const runsViewport = computed(() => runsDrawerRef.value?.viewportEl ?? null);
const condViewport = shallowRef<HTMLElement | null>(null), usedViewport = shallowRef<HTMLElement | null>(null);
const editViewport = shallowRef<HTMLElement | null>(null), effectViewport = shallowRef<HTMLElement | null>(null);
const condPage = ref(1), usedPage = ref(1), editPage = ref(1), effectPage = ref(1);
const pq = usePagedQuery({ defaultSize: 10, prefix: 'p', adaptive: { container: paramsViewport, rowHeight: 40, rowSelector: '.ant-table-row', min: 1 } });
const { size: condSize } = useAdaptivePageSize({ container: condViewport, rowHeight: 40, rowSelector: '.ant-table-row', min: 1, initialSize: 1, onSizeChange: () => { condPage.value = 1; } });
const { size: usedSize } = useAdaptivePageSize({ container: usedViewport, rowHeight: 40, rowSelector: '.ant-table-row', min: 1, initialSize: 1, onSizeChange: () => { usedPage.value = 1; } });
const { size: editSize } = useAdaptivePageSize({ container: editViewport, rowHeight: 40, rowSelector: '.ant-table-row', min: 1, initialSize: 1, onSizeChange: () => { editPage.value = 1; } });
const { size: effectSize } = useAdaptivePageSize({ container: effectViewport, rowHeight: 40, rowSelector: '.ant-table-row', min: 1, initialSize: 1, onSizeChange: () => { effectPage.value = 1; } });
watch(condSize, () => { condPage.value = 1; });
watch(usedSize, () => { usedPage.value = 1; });
watch(editSize, () => { editPage.value = 1; });
watch(effectSize, () => { effectPage.value = 1; });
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
  const needed = sub.value === 'edit' || createOpen.value || ['writeback', 'params', 'prefetch'].includes(tab.value);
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
  { key: 'prefetch', label: '执行前预取', count: prefetchDrafts.value.length || undefined },
  { key: 'used', label: '引用', count: usedBy.value.length || undefined },
]);

const deletion = useDefinitionDelete('action', {
  target: () => cur.value.id ? { id: cur.value.id, name: cur.value.name } : undefined,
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

const authStatus = ref<{ state: 'ok' | 'missing' | 'outdated' | 'no_paths'; version?: string; targetPath?: string; raw?: Awaited<ReturnType<typeof getActionAuthorizations>> } | null>(null);
const authSyncing = ref(false);
let authCheckSeq = 0;
async function checkWritebackAuth() {
  const my = ++authCheckSeq;
  authStatus.value = null;
  const sysId = eff.value.sysId;
  const actId = cur.value.id;
  if (!real || !ready.value || !actId || !sysId || cur.value.status === '草稿') return;
  const system = writebackSystems().find(s => s.id === sysId);
  if (system?.endpoint.startsWith('database://')) return;
  try {
    const [data, epSet] = await Promise.all([
      getActionAuthorizations(sysId),
      getHttpEndpoints(sysId).catch(() => null),
    ]);
    if (my !== authCheckSeq || cur.value.id !== actId || eff.value.sysId !== sysId) return;
    const published = data.actions.find(a => a.id === actId);
    if (!published) return;
    const selectedEntry = data.selected.find(s => s.id === actId);
    const matchedEndpoint = epSet?.endpoints.find(ep => eff.value.httpEndpointId ? ep.id === eff.value.httpEndpointId : `${ep.method} ${ep.path}` === eff.value.endpoint);
    const preferredPath = matchedEndpoint?.path && data.paths.includes(matchedEndpoint.path) ? matchedEndpoint.path : data.paths[0];
    if (!data.paths.length) {
      authStatus.value = { state: 'no_paths', raw: data };
    } else if (!selectedEntry) {
      authStatus.value = { state: 'missing', version: published.version, targetPath: preferredPath, raw: data };
    } else if (selectedEntry.version !== published.version) {
      authStatus.value = { state: 'outdated', version: published.version, targetPath: selectedEntry.path || preferredPath, raw: data };
    } else {
      authStatus.value = { state: 'ok', version: published.version, targetPath: selectedEntry.path, raw: data };
    }
  } catch {
    /* 非管理员或无外部系统管理权限时不阻断详情浏览 */
  }
}
watch(() => [real, ready.value, cur.value.id, cur.value.status, eff.value.sysId, eff.value.httpEndpointId, eff.value.endpoint, actionContextKey()], () => {
  void checkWritebackAuth();
}, { immediate: true });

async function syncWritebackAuth() {
  const st = authStatus.value;
  const sysId = eff.value.sysId;
  const actId = cur.value.id;
  if (!st?.raw || !st.version || !st.targetPath || !sysId || !actId || authSyncing.value || readonly.value) return;
  authSyncing.value = true;
  try {
    const others = st.raw.selected.filter(s => s.id !== actId && st.raw!.actions.some(a => a.id === s.id && a.version === s.version));
    await saveActionAuthorizations(sysId, {
      version: st.raw.version,
      actions: [...others, { id: actId, version: st.version, path: st.targetPath }],
    });
    message.success(`已同步开通当前版本（${st.version}）的外部系统执行授权`);
    await checkWritebackAuth();
  } catch (e) {
    message.error(`同步动作授权失败：${apiMsg(e)}`);
  } finally {
    authSyncing.value = false;
  }
}

function onSelectEditSys(val: string | null) {
  editCfg.sysId = val;
  if (val && (!editCfg.idemKey || editCfg.idemKey === '—')) {
    editCfg.idemKey = '{actionRunId}';
  }
}

const moreMenuItems = computed<ActionMenuItem[]>(() => [
  ...(real ? [{ key: 'trial', label: hasTrialResult.value ? '查看校验结果' : '校验提交条件', disabled: !ready.value || dirty.value || !!currentApiContext().previewAs || cur.value.status === '草稿' }] : []),
  { key: 'monitor', label: '运行概况统计' },
  ...(real ? [{ key: 'delete', label: '删除动作类型', danger: true, disabled: !deletion.allowed.value || deletion.busy.value, tip: readonly.value ? reason.value : deletion.error.value }] : []),
]);

function onMoreSelect(key: string) {
  if (key === 'trial') { dryRun(); return; }
  if (key === 'monitor') { void openSub('runs', { rview: 'monitor' }); return; }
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
const switcherGroupOptions = computed(() => [{ value: '', label: '全部' }, ...Array.from(new Set(groups.value.map(g => g.trim()).filter(g => g && g !== '全部'))).map(g => ({ value: g, label: g }))]);

// ---------- Wave 4: 执行前信息预取 (Action Pre-Fetch Enrichments) ----------
interface PrefetchInputRow { key: string; value: string }
interface PrefetchFieldRow { label: string; path: string; unit: string }
interface PrefetchBindingRow { paramApi: string; expr: string; mode: 'default' | 'options' }
interface PrefetchDraftCard {
  _uid: number;
  alias: string;
  sysCode: string;
  opCode: string;
  timeoutMs: number;
  cardTitle: string;
  inputs: PrefetchInputRow[];
  fields: PrefetchFieldRow[];
  bindings: PrefetchBindingRow[];
  // Per-card inline draft rows (committed automatically on Save / Preview: zero-drop!)
  draftInKey: string;
  draftInVal: string;
  draftFieldLabel: string;
  draftFieldPath: string;
  draftFieldUnit: string;
  draftBindParam: string;
  draftBindExpr: string;
  draftBindMode: 'default' | 'options';
}

let prefetchUidSeq = 1;
const fetchOps = ref<ExtOperation[]>([]);
const fetchOpsLoading = ref(false);
const fetchOpsError = ref('');
const prefetchDrafts = ref<PrefetchDraftCard[]>([]);
const prefetchSaving = ref(false);
const prefetchSavedSnap = ref('');

const targetObjectProperties = computed<{ api: string; name: string }[]>(() => {
  const target = cur.value.targetKind || cur.value.targetApi || cur.value.target;
  const obj = mappingOptions.value?.objects.find(o => o.id === target || o.api === target || o.name === target);
  return obj?.properties ?? [];
});

const prefetchSystemOptions = computed(() => {
  const map = new Map<string, string>();
  for (const s of writebackSystems()) map.set(s.id, `${s.name} (${s.id})`);
  for (const op of fetchOps.value) {
    if (!map.has(op.sysCode)) map.set(op.sysCode, op.sysCode);
  }
  return [...map.entries()].map(([value, label]) => ({ value, label }));
});

function fetchOpOptionsForSys(sysCode: string) {
  return fetchOps.value
    .filter(op => !sysCode || op.sysCode === sysCode)
    .map(op => ({
      value: op.code,
      label: `${op.name} (${op.code}) · ${op.protocol}`,
    }));
}

function makeEmptyPrefetchCard(): PrefetchDraftCard {
  const firstOp = fetchOps.value[0];
  const idx = prefetchDrafts.value.length + 1;
  return {
    _uid: prefetchUidSeq++,
    alias: firstOp ? firstOp.code : `prefetch_${idx}`,
    sysCode: firstOp?.sysCode ?? '',
    opCode: firstOp?.code ?? '',
    timeoutMs: firstOp?.timeoutMs ?? 5000,
    cardTitle: firstOp ? firstOp.name : `预取决策卡 ${idx}`,
    inputs: [],
    fields: [],
    bindings: [],
    draftInKey: '',
    draftInVal: '',
    draftFieldLabel: '',
    draftFieldPath: '',
    draftFieldUnit: '',
    draftBindParam: '',
    draftBindExpr: '',
    draftBindMode: 'default',
  };
}

function enrichmentToDraft(e: ActionPrefetchEnrichment): PrefetchDraftCard {
  const connOp = e.connectorOp || (e.systemCode && e.operationCode ? `${e.systemCode}.${e.operationCode}` : '');
  const dot = connOp.indexOf('.');
  const sysCode = (e.systemCode || (dot > 0 ? connOp.slice(0, dot) : '')).trim();
  const opCode = (e.operationCode || (dot > 0 ? connOp.slice(dot + 1) : connOp)).trim();
  const rawInputs = (e.inputMapping && Object.keys(e.inputMapping).length ? e.inputMapping : e.inputs) || {};
  return {
    _uid: prefetchUidSeq++,
    alias: e.alias || '',
    sysCode,
    opCode,
    timeoutMs: Number(e.timeoutMs) || 5000,
    cardTitle: e.uiCard?.title || e.title || e.alias || '',
    inputs: Object.entries(rawInputs).map(([key, value]) => ({ key, value: String(value ?? '') })),
    fields: (e.uiCard?.fields || []).map(f => ({ label: f.label, path: f.path, unit: f.unit || '' })),
    bindings: Object.entries(e.paramBindings || {}).map(([paramApi, b]) => ({
      paramApi,
      expr: b.expr || '',
      mode: b.mode === 'options' ? 'options' : 'default',
    })),
    draftInKey: '',
    draftInVal: '',
    draftFieldLabel: '',
    draftFieldPath: '',
    draftFieldUnit: '',
    draftBindParam: '',
    draftBindExpr: '',
    draftBindMode: 'default',
  };
}

function commitCardDraftRows(card: PrefetchDraftCard) {
  if (card.draftInKey.trim()) {
    card.inputs.push({ key: card.draftInKey.trim(), value: card.draftInVal.trim() });
    card.draftInKey = '';
    card.draftInVal = '';
  }
  if (card.draftFieldLabel.trim() && card.draftFieldPath.trim()) {
    card.fields.push({ label: card.draftFieldLabel.trim(), path: card.draftFieldPath.trim(), unit: card.draftFieldUnit.trim() });
    card.draftFieldLabel = '';
    card.draftFieldPath = '';
    card.draftFieldUnit = '';
  }
  if (card.draftBindParam.trim() && card.draftBindExpr.trim()) {
    card.bindings.push({ paramApi: card.draftBindParam.trim(), expr: card.draftBindExpr.trim(), mode: card.draftBindMode });
    card.draftBindParam = '';
    card.draftBindExpr = '';
    card.draftBindMode = 'default';
  }
}

function normalizeDraftCards(cards: PrefetchDraftCard[]): ActionPrefetchEnrichment[] {
  return cards.map(c => {
    const inputs: Record<string, string> = {};
    for (const r of c.inputs) {
      if (r.key.trim()) inputs[r.key.trim()] = r.value.trim();
    }
    const paramBindings: Record<string, { expr: string; mode: 'default' | 'options' }> = {};
    for (const b of c.bindings) {
      if (b.paramApi.trim() && b.expr.trim()) {
        paramBindings[b.paramApi.trim()] = { expr: b.expr.trim(), mode: b.mode };
      }
    }
    const sysCode = c.sysCode.trim();
    const opCode = c.opCode.trim();
    const cardTitle = c.cardTitle.trim() || c.alias.trim();
    return {
      alias: c.alias.trim(),
      connectorOp: sysCode && opCode ? `${sysCode}.${opCode}` : opCode,
      ...(sysCode ? { systemCode: sysCode } : {}),
      ...(opCode ? { operationCode: opCode } : {}),
      title: cardTitle,
      inputs,
      inputMapping: { ...inputs },
      timeoutMs: Math.min(30000, Math.max(500, Number(c.timeoutMs) || 5000)),
      uiCard: {
        title: cardTitle,
        fields: c.fields
          .filter(f => f.label.trim() && f.path.trim())
          .map(f => ({ label: f.label.trim(), path: f.path.trim(), ...(f.unit.trim() ? { unit: f.unit.trim() } : {}) })),
      },
      ...(Object.keys(paramBindings).length ? { paramBindings } : {}),
    };
  });
}

function serializePrefetchDrafts(): ActionPrefetchEnrichment[] {
  for (const c of prefetchDrafts.value) commitCardDraftRows(c);
  return normalizeDraftCards(prefetchDrafts.value);
}

function onPrefetchSysChange(card: PrefetchDraftCard, sysCode: unknown) {
  card.sysCode = String(sysCode || '');
  const ops = fetchOps.value.filter(op => op.sysCode === card.sysCode);
  if (!ops.some(op => op.code === card.opCode)) {
    card.opCode = ops[0]?.code ?? '';
    if (ops[0] && !card.cardTitle) card.cardTitle = ops[0].name;
  }
}

function onPrefetchOpChange(card: PrefetchDraftCard, opCode: unknown) {
  card.opCode = String(opCode || '');
  const matched = fetchOps.value.find(op => op.sysCode === card.sysCode && op.code === card.opCode);
  if (matched) {
    if (!card.alias || card.alias.startsWith('prefetch_')) card.alias = matched.code;
    if (!card.cardTitle || card.cardTitle.startsWith('预取决策卡')) card.cardTitle = matched.name;
    card.timeoutMs = matched.timeoutMs || 5000;
  }
}

let fetchOpsSeq = 0;
async function loadFetchOpsCatalog() {
  if (!real) return;
  const seq = ++fetchOpsSeq;
  const key = actionContextKey();
  fetchOpsLoading.value = true;
  fetchOpsError.value = '';
  try {
    const res = await listAllFetchOperations();
    if (mounted && seq === fetchOpsSeq && key === actionContextKey()) fetchOps.value = res.items || [];
  } catch (e) {
    if (mounted && seq === fetchOpsSeq && key === actionContextKey()) fetchOpsError.value = apiMsg(e);
  } finally {
    if (mounted && seq === fetchOpsSeq && key === actionContextKey()) fetchOpsLoading.value = false;
  }
}

watch(
  [
    () => cur.value.id,
    () => JSON.stringify((cur.value as ActionType & { prefetchEnrichments?: ActionPrefetchEnrichment[] }).prefetchEnrichments ?? null),
    actionContextKey,
  ],
  ([id]) => {
    if (!id) {
      prefetchDrafts.value = [];
      prefetchSavedSnap.value = '';
      return;
    }
    const fromServer = (cur.value as ActionType & { prefetchEnrichments?: ActionPrefetchEnrichment[] }).prefetchEnrichments;
    const source = Array.isArray(fromServer) ? fromServer : loadLocalActionPrefetch(id);
    const drafts = source.map(enrichmentToDraft);
    prefetchDrafts.value = drafts;
    prefetchSavedSnap.value = JSON.stringify(normalizeDraftCards(drafts));
  },
  { immediate: true },
);

let fetchOpsLoadedCtx = '';
watch([tab, sub, actionContextKey], ([t, s, ctx]) => {
  if (ctx !== fetchOpsLoadedCtx) {
    fetchOpsLoadedCtx = ctx;
    fetchOpsSeq++;
    fetchOps.value = [];
    fetchOpsError.value = '';
    fetchOpsLoading.value = false;
  }
  if (real && (t === 'prefetch' || s === 'edit') && !fetchOps.value.length && !fetchOpsLoading.value) {
    void loadFetchOpsCatalog();
  }
}, { immediate: true });

const prefetchDirty = computed(() => {
  if (!cur.value.id) return false;
  const hasPendingRow = prefetchDrafts.value.some(c =>
    c.draftInKey.trim() || c.draftFieldLabel.trim() || c.draftBindParam.trim()
  );
  if (hasPendingRow) return true;
  return JSON.stringify(normalizeDraftCards(prefetchDrafts.value)) !== prefetchSavedSnap.value;
});

async function savePrefetchConfig() {
  if (!cur.value.id || readonly.value || prefetchSaving.value) return;
  const serialized = serializePrefetchDrafts();
  for (const item of serialized) {
    if (!item.alias) { message.warning('请为每条预取规则填写别名（alias）'); return; }
    if (!item.connectorOp || !item.connectorOp.includes('.')) { message.warning(`请为预取规则「${item.alias}」选择外部系统与 fetch 操作`); return; }
  }
  if (new Set(serialized.map(x => x.alias)).size !== serialized.length) {
    message.warning('预取规则别名不能重复');
    return;
  }
  const actionId = cur.value.id;
  const ctxKey = actionContextKey();
  prefetchSaving.value = true;
  try {
    const res = await saveActionPrefetchConfig(actionId, serialized);
    if (!mounted || ctxKey !== actionContextKey()) return;
    const savedList = JSON.parse(JSON.stringify(res.enrichments ?? serialized)) as ActionPrefetchEnrichment[];
    const curTarget = cur.value as ActionType & { prefetchEnrichments?: ActionPrefetchEnrichment[] };
    if (curTarget.id === actionId) {
      curTarget.prefetchEnrichments = savedList;
    }
    const cachedAction = actionTypes().find(a => a.id === actionId) as (ActionType & { prefetchEnrichments?: ActionPrefetchEnrichment[] }) | undefined;
    if (cachedAction && cachedAction !== curTarget) {
      cachedAction.prefetchEnrichments = JSON.parse(JSON.stringify(savedList)) as ActionPrefetchEnrichment[];
    }
    const listItem = realList.items.find(a => a.id === actionId) as (ActionTypeRow & { prefetchEnrichments?: ActionPrefetchEnrichment[] }) | undefined;
    if (listItem) {
      listItem.prefetchEnrichments = JSON.parse(JSON.stringify(savedList)) as ActionPrefetchEnrichment[];
    }
    prefetchSavedSnap.value = JSON.stringify(savedList);
    message.success(res.persistedToServer ? '执行前预取配置已保存到服务端' : '执行前预取配置已保存');
  } catch (e) {
    message.error(`保存预取配置失败：${apiMsg(e)}`);
  } finally {
    prefetchSaving.value = false;
  }
}

// Live Pre-Fetch Preview Drawer
const previewPrefetchOpen = ref(false);
const previewObjectJson = ref('{}');
const previewPrefetchRunning = ref(false);
interface PreviewPrefetchCard {
  alias: string;
  title: string;
  connectorOp: string;
  ok: boolean;
  degraded?: boolean;
  latencyMs?: number;
  error?: string;
  fields: { label: string; value: unknown; unit?: string }[];
  rawData: unknown;
}
const previewCards = ref<PreviewPrefetchCard[]>([]);
const previewParamDefaults = ref<Record<string, unknown>>({});
const previewParamOptions = ref<Record<string, unknown[]>>({});

function extractSimplePath(data: unknown, rawPath: string): unknown {
  const path = (rawPath || '').trim().replace(/^\$\.?/, '');
  if (!path) return data;
  let current: unknown = data;
  for (const seg of path.split('.')) {
    if (current == null || typeof current !== 'object') return undefined;
    const m = /^([^[\]]+)\[(\d+)\]$/.exec(seg);
    if (m) {
      const arr = (current as Record<string, unknown>)[m[1]];
      current = Array.isArray(arr) ? arr[Number(m[2])] : undefined;
    } else {
      current = (current as Record<string, unknown>)[seg];
    }
  }
  return current;
}

function openPrefetchPreview() {
  const serialized = serializePrefetchDrafts();
  if (!serialized.length) {
    message.info('请先添加至少一条预取规则');
    return;
  }
  const sampleObj: Record<string, unknown> = {};
  for (const e of serialized) {
    for (const expr of Object.values(e.inputs)) {
      if (expr.startsWith('object.')) {
        const prop = expr.slice('object.'.length).trim();
        if (prop && !(prop in sampleObj)) sampleObj[prop] = '';
      }
    }
  }
  if (!Object.keys(sampleObj).length && targetObjectProperties.value.length) {
    sampleObj[targetObjectProperties.value[0].api] = '';
  }
  previewObjectJson.value = JSON.stringify(sampleObj, null, 2);
  previewCards.value = [];
  previewParamDefaults.value = {};
  previewParamOptions.value = {};
  previewPrefetchOpen.value = true;
}

async function runPrefetchPreview() {
  if (previewPrefetchRunning.value) return;
  let sampleObj: Record<string, unknown> = {};
  try {
    const parsed = JSON.parse(previewObjectJson.value || '{}');
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) sampleObj = parsed;
    else { message.warning('样例对象字段须为 JSON 对象'); return; }
  } catch {
    message.warning('样例对象 JSON 格式无效');
    return;
  }
  const serialized = serializePrefetchDrafts();
  previewPrefetchRunning.value = true;
  previewCards.value = [];
  previewParamDefaults.value = {};
  previewParamOptions.value = {};
  try {
    const defaultsOut: Record<string, unknown> = {};
    const optionsOut: Record<string, unknown[]> = {};
    const results = await Promise.all(serialized.map(async (enr): Promise<PreviewPrefetchCard> => {
      const dot = enr.connectorOp.indexOf('.');
      const sysCode = dot > 0 ? enr.connectorOp.slice(0, dot) : '';
      const opCode = dot > 0 ? enr.connectorOp.slice(dot + 1) : enr.connectorOp;
      const resolvedInputs: Record<string, unknown> = {};
      for (const [k, expr] of Object.entries(enr.inputs)) {
        if (expr.startsWith('object.')) {
          resolvedInputs[k] = sampleObj[expr.slice('object.'.length).trim()];
        } else {
          resolvedInputs[k] = expr;
        }
      }
      if (!sysCode || !opCode) {
        return { alias: enr.alias, title: enr.uiCard.title, connectorOp: enr.connectorOp, ok: false, error: '未选择有效的外部系统与 fetch 操作', fields: [], rawData: null };
      }
      try {
        const res = await executeConnectorOperation(sysCode, opCode, { inputs: resolvedInputs, bypassCache: true });
        const fields = enr.uiCard.fields.map(f => ({
          label: f.label,
          value: extractSimplePath(res.data, f.path),
          unit: f.unit,
        }));
        if (res.ok && enr.paramBindings) {
          for (const [paramApi, b] of Object.entries(enr.paramBindings)) {
            const val = extractSimplePath(res.data, b.expr);
            if (val === undefined) continue;
            if (b.mode === 'options' && Array.isArray(val)) optionsOut[paramApi] = val;
            else if (b.mode === 'default') defaultsOut[paramApi] = val;
          }
        }
        return {
          alias: enr.alias,
          title: enr.uiCard.title,
          connectorOp: enr.connectorOp,
          ok: res.ok,
          degraded: res.degraded,
          latencyMs: res.latencyMs,
          error: res.ok ? undefined : (res.errorMessage || res.errorCode || '预取失败'),
          fields,
          rawData: res.data,
        };
      } catch (e) {
        return {
          alias: enr.alias,
          title: enr.uiCard.title,
          connectorOp: enr.connectorOp,
          ok: false,
          error: apiMsg(e),
          fields: [],
          rawData: null,
        };
      }
    }));
    previewCards.value = results;
    previewParamDefaults.value = defaultsOut;
    previewParamOptions.value = optionsOut;
  } finally {
    previewPrefetchRunning.value = false;
  }
}

useAssistantCurrentDefinition('action', () => cur.value.id, () => readonly.value || createOpen.value || dirty.value || editSubDirty.value || isDraft.value);
</script>

<template>
  <!-- 宽档居中弹窗：新建动作类型 -->
  <NewActionEventForm v-if="real" :assistant-draft="assistantDraft" v-model:open="createOpen" kind="action" :options="createOptions" :row-forms="FORMS" @saved="onCreated" />

  <!-- 标准档居中弹窗：校验提交条件 -->
  <ActionTrialForm v-if="real && cur.id" :key="dryKey()" :open="trialOpen || (sub === 'runs' && runsView === 'trial')"
    :action="cur" :cr="isDraft ? draft?.id : undefined"
    :disabled="!ready || !!currentApiContext().previewAs || (isDraft && dirty) || cur.status === '草稿'"
    @update:open="(v: boolean) => { trialOpen = v; if (!v && sub === 'runs' && runsView === 'trial') openSub(); }"
    @result="hasTrialResult = true" />

  <!-- 宽档居中弹窗：编辑动作 -->
  <FormModal :open="sub === 'edit'" size="wide" :title="`编辑动作 · ${cur.name || selected}`"
    :dirty="editSubDirty" :saving="editSaving" :can-save="canEdit && ready && !editSaving" :readonly="!canEdit"
    destroy-on-close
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
                  <ActionParamFunctionEditor v-if="real" :key="editRowKey(row)" :ref="(el) => bindParamFunctionEditor(row, el)"
                    v-model="row.def" :params="editParams" :parameter-api="row.api" />
                  <a-input v-if="!real || !isComputedDef(row.def)" v-model:value="row.def" :disabled="!canEdit" placeholder="默认值" />
                </div>
              </template>
              <template #cell-rule="{ row }"><a-input v-model:value="row.rule" :disabled="!canEdit" placeholder="校验规则" /></template>
            </EditableTable>
          </section>

          <!-- 高级与扩展配置（按配置状态渐进式展开） -->
          <div class="at-adv-group">
            <!-- 提交条件 -->
            <Disclosure v-model:open="editPanels.conds" keep-mounted title="提交条件">
              <template #extra>{{ editConds.length ? `${editConds.length} 项` : '未配置' }}</template>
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
            </Disclosure>

            <!-- 外部写回与执行映射 -->
            <Disclosure v-model:open="editPanels.writeback" keep-mounted title="外部写回配置">
              <template #extra>{{ editWritebackSummary }}</template>
              <a-form layout="vertical" :disabled="!canEdit" class="at-edit-grid">
                <a-form-item label="外部系统">
                  <a-select :value="editCfg.sysId" :options="[{ value: null, label: '本体（无外部写回）' }, ...writebackSystems().map(s => ({ value: s.id, label: s.name }))]" @change="onSelectEditSys" />
                </a-form-item>
                <a-form-item label="逻辑接口" :required="!!editCfg.sysId">
                  <HttpEndpointSelect v-if="real" :key="`${cur.id}:${editRevision}`" :model-value="editCfg" :disabled="!canEdit" @update:model-value="Object.assign(editCfg, $event)" />
                  <a-input v-else v-model:value="editCfg.endpoint" :disabled="!canEdit || !editCfg.sysId" />
                </a-form-item>
                <a-form-item label="幂等键规则" :required="!!editCfg.sysId" class="at-wide">
                  <a-input v-model:value="editCfg.idemKey" :disabled="!canEdit || !editCfg.sysId" placeholder="例如：{actionRunId} 或 {objId}:{actionType}" />
                  <div v-if="editCfg.sysId && canEdit" class="at-idem-presets">
                    <span class="c-3 t-12">快捷填入：</span>
                    <button type="button" class="ui-text-btn t-12" @click="editCfg.idemKey = '{actionRunId}'">按单次执行幂等</button>
                    <button type="button" class="ui-text-btn t-12" @click="editCfg.idemKey = '{objId}:{actionType}'">按目标对象+动作去重</button>
                  </div>
                </a-form-item>
              </a-form>
              <ActionHttpMappingEditor v-if="real && editCfg.sysId && !editDatabaseWriteback && !editCfg.httpEndpointId"
                ref="httpMappingEditor" v-model="editCfg.httpMapping" :params="editParams" :target-object="cur.targetKind" />
              <p v-if="editDatabaseWriteback" class="at-muted">数据库字段映射与独立写账号在外部系统“数据库写回授权”中配置；这里填写逻辑接口说明与幂等键规则。</p>
            </Disclosure>

            <!-- 本体编辑 -->
            <Disclosure v-model:open="editPanels.edits" keep-mounted title="本体编辑（写回成功后提交）">
              <template #extra>{{ editEdits.length ? `${editEdits.length} 项` : '未配置' }}</template>
              <div class="at-disc-actions">
                <a-button size="small" :disabled="!canEdit" @click="editEdits.push(FORMS.edits.blank())">+ 添加本体编辑</a-button>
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
            </Disclosure>

            <!-- 副作用 -->
            <Disclosure v-model:open="editPanels.effects" keep-mounted title="异步副作用">
              <template #extra>{{ editEffects.length ? `${editEffects.length} 项` : '未配置' }}</template>
              <div class="at-disc-actions">
                <a-button size="small" :disabled="!canEdit" @click="editEffects.push(FORMS.effects.blank())">+ 添加副作用</a-button>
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
            </Disclosure>

            <!-- 推演合同 -->
            <Disclosure v-if="real" v-model:open="editPanels.sim" keep-mounted title="推演合同">
              <template #extra>{{ simulationEditor?.dirty ? '有修改' : simulationEditor?.original ? '已配置' : '未配置' }}</template>
              <ActionSimulationEditor :key="`${cur.id}:${editRevision}`" ref="simulationEditor" inline
                :action-id="cur.id" :name="cur.name" :disabled="!canEdit" @saved="onBasicSaved" />
            </Disclosure>
          </div>
        </div>
      </a-spin>
    </div>
  </FormModal>

  <!-- 右侧只读抽屉：执行记录与运行概况 -->
  <ActionRunsDrawer
    ref="runsDrawerRef"
    :open="sub === 'runs' && runsView !== 'trial'"
    :title="`执行记录与运行概况 · ${cur.name || selected}`"
    :runs-view="runsView"
    :real="real"
    :ready="ready"
    :action-status="cur.status || ''"
    :can-dry-run="ready && !dirty && !currentApiContext().previewAs && cur.status !== '草稿'"
    :run-filter="runFilter"
    :run-filters="RUN_FILTERS"
    :runs="runs"
    :page="rq.page.value"
    :size="rq.size.value"
    :default-size="rq.defaultSize"
    :stats="stats"
    :stats-loading="statsLoading"
    :stats-error="statsError"
    :trend-loading="trendLoading"
    :trend-error="trendError"
    :chart-option="chartOption"
    :recent-abnormal="recentAbnormal"
    :abnormal-loading="abnormalLoading"
    :abnormal-error="abnormalError"
    @close="openSub()"
    @update:runs-view="runsView = $event"
    @update:run-filter="runFilter = $event"
    @update:page="rq.page.value = $event"
    @update:size="rq.size.value = $event"
    @dry-run="dryRun"
    @open-run="drawer.open('action', $event)"
  />

  <Teleport v-if="extraMounted" to="#page-extra">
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
          <a-button v-else-if="!draft" type="primary" @click="openChange(cur.name)">发起变更</a-button>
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

      <a-alert v-if="authStatus && (authStatus.state === 'missing' || authStatus.state === 'outdated')" type="warning" show-icon class="at-inline-alert"
        :message="authStatus.state === 'missing' ? `该动作尚未在外部系统「${eff.system}」开通执行授权` : `该动作已发布新版本（${authStatus.version}），外部系统「${eff.system}」仍停留在旧版本授权`">
        <template #action>
          <a-button size="small" type="primary" :loading="authSyncing" :disabled="readonly" @click="syncWritebackAuth">一键同步执行授权</a-button>
        </template>
      </a-alert>
      <a-alert v-else-if="authStatus && authStatus.state === 'no_paths'" type="info" show-icon class="at-inline-alert"
        :message="`外部系统「${eff.system}」尚未配置受控执行路径，请先在外部系统接口或部署适配器中开通目标路径`" />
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
            <AppPagination v-model:page="editPage" v-model:size="editSize" :total="wbEdits.length" unit="条" :empty="false" />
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
            <AppPagination v-model:page="effectPage" v-model:size="effectSize" :total="wbEffects.length" unit="条" :empty="false" />
          </section>

          <Disclosure title="执行顺序说明">
            <StatusTimeline :items="flow" class="at-order" />
          </Disclosure>
        </div>

        <!-- 页签 4：执行前信息预取 (Wave 4 Pre-Fetch Enrichments) -->
        <div v-else-if="tab === 'prefetch'" class="at-writeback-pane">
          <div class="at-pf-toolbar">
            <div class="at-pf-title">
              <h3 class="at-h3">执行前信息预取 (Pre-Fetch)</h3>
              <a-tag v-if="prefetchDirty" color="orange">有未保存修改</a-tag>
            </div>
            <a-space>
              <a-button size="small" :loading="fetchOpsLoading" @click="loadFetchOpsCatalog">
                <template #icon><ReloadOutlined /></template>
                刷新操作目录
              </a-button>
              <a-button size="small" :disabled="!prefetchDrafts.length" @click="openPrefetchPreview">
                <template #icon><PlayCircleOutlined /></template>
                快速预览测试
              </a-button>
              <a-button size="small" :disabled="readonly" @click="prefetchDrafts.push(makeEmptyPrefetchCard())">
                <template #icon><PlusOutlined /></template>
                添加预取规则
              </a-button>
              <a-button type="primary" size="small" :disabled="readonly" :loading="prefetchSaving" @click="savePrefetchConfig">
                <template #icon><SaveOutlined /></template>
                保存预取配置
              </a-button>
            </a-space>
          </div>

          <a-alert v-if="fetchOpsError" type="warning" :message="`拉取可用 fetch 操作失败：${fetchOpsError}`" show-icon />
          <a-empty v-if="!prefetchDrafts.length" description="暂无执行前预取规则，添加后可在动作确认弹窗自动展示实时外部参考卡片与参数预填">
            <a-button type="primary" size="small" :disabled="readonly" @click="prefetchDrafts.push(makeEmptyPrefetchCard())">
              <template #icon><PlusOutlined /></template>
              添加预取规则
            </a-button>
          </a-empty>

          <div v-for="(card, cIdx) in prefetchDrafts" :key="card._uid" class="at-pf-card">
            <div class="at-pf-card-head">
              <strong class="t-14">{{ card.cardTitle || card.alias || `预取规则 #${cIdx + 1}` }}</strong>
              <span v-if="card.sysCode && card.opCode" class="num t-12 c-3">{{ card.sysCode }}.{{ card.opCode }}</span>
              <span class="at-pf-spacer" />
              <a-button size="small" type="text" danger :disabled="readonly" @click="prefetchDrafts.splice(cIdx, 1)">
                <template #icon><DeleteOutlined /></template>
                移除
              </a-button>
            </div>

            <a-form layout="vertical" :disabled="readonly" class="at-pf-form">
              <div class="at-pf-grid3">
                <a-form-item label="规则别名 (alias)" required>
                  <a-input v-model:value="card.alias" size="small" class="num" placeholder="如 inventory_live" />
                </a-form-item>
                <a-form-item label="决策卡片标题 (uiCard.title)" required>
                  <a-input v-model:value="card.cardTitle" size="small" placeholder="如 实时库存快照" />
                </a-form-item>
                <a-form-item label="超时 (ms)">
                  <a-input-number v-model:value="card.timeoutMs" size="small" :min="500" :max="30000" :step="500" class="at-full" />
                </a-form-item>
              </div>

              <div class="at-edit-grid">
                <a-form-item label="外部系统 (ExternalSystem)" required>
                  <a-select
                    :value="card.sysCode || undefined"
                    size="small"
                    show-search
                    option-filter-prop="label"
                    placeholder="选择外部系统"
                    :options="prefetchSystemOptions"
                    @change="onPrefetchSysChange(card, $event)"
                  />
                </a-form-item>
                <a-form-item label="只读预取操作 (fetch ExtOperation)" required>
                  <a-select
                    :value="card.opCode || undefined"
                    size="small"
                    show-search
                    option-filter-prop="label"
                    placeholder="选择该系统的 fetch 操作"
                    :options="fetchOpOptionsForSys(card.sysCode)"
                    @change="onPrefetchOpChange(card, $event)"
                  />
                </a-form-item>
              </div>

              <!-- 输入参数映射（Zero-drop） -->
              <div class="at-pf-sub">
                <div class="at-pf-sub-label">输入参数映射（操作输入键 ← 对象字段 / 常量）</div>
                <div v-for="(row, rIdx) in card.inputs" :key="rIdx" class="at-pf-row">
                  <a-input v-model:value="row.key" size="small" class="num at-pf-f1" placeholder="连接器输入键" />
                  <span class="c-3">←</span>
                  <a-select
                    v-if="targetObjectProperties.length"
                    size="small"
                    class="at-pf-f1"
                    placeholder="快速选对象字段"
                    :value="row.value.startsWith('object.') ? row.value : undefined"
                    :options="targetObjectProperties.map(p => ({ value: `object.${p.api}`, label: `${p.name} (object.${p.api})` }))"
                    @change="(v: unknown) => { if (typeof v === 'string') row.value = v; }"
                  />
                  <a-input v-model:value="row.value" size="small" class="num at-pf-f2" placeholder="object.<属性> 或常量" />
                  <a-button size="small" type="text" danger @click="card.inputs.splice(rIdx, 1)"><template #icon><DeleteOutlined /></template></a-button>
                </div>
                <div class="at-pf-row">
                  <a-input v-model:value="card.draftInKey" size="small" class="num at-pf-f1" placeholder="新输入键，如 sku" />
                  <span class="c-3">←</span>
                  <a-select
                    v-if="targetObjectProperties.length"
                    size="small"
                    class="at-pf-f1"
                    allow-clear
                    placeholder="选对象字段"
                    :value="card.draftInVal.startsWith('object.') ? card.draftInVal : undefined"
                    :options="targetObjectProperties.map(p => ({ value: `object.${p.api}`, label: `${p.name} (object.${p.api})` }))"
                    @change="(v: unknown) => { card.draftInVal = typeof v === 'string' ? v : ''; }"
                  />
                  <a-input v-model:value="card.draftInVal" size="small" class="num at-pf-f2" placeholder="object.<属性> 或常量" @press-enter="commitCardDraftRows(card)" />
                  <a-button size="small" @click="commitCardDraftRows(card)">添加</a-button>
                </div>
              </div>

              <!-- 决策卡片展示字段（Zero-drop） -->
              <div class="at-pf-sub">
                <div class="at-pf-sub-label">决策卡片展示字段 (uiCard.fields)</div>
                <div v-for="(f, fIdx) in card.fields" :key="fIdx" class="at-pf-row">
                  <a-input v-model:value="f.label" size="small" class="at-pf-f1" placeholder="显示名称" />
                  <a-input v-model:value="f.path" size="small" class="num at-pf-f2" placeholder="JSONPath，如 $.availableQty" />
                  <a-input v-model:value="f.unit" size="small" class="at-pf-unit" placeholder="单位" />
                  <a-button size="small" type="text" danger @click="card.fields.splice(fIdx, 1)"><template #icon><DeleteOutlined /></template></a-button>
                </div>
                <div class="at-pf-row">
                  <a-input v-model:value="card.draftFieldLabel" size="small" class="at-pf-f1" placeholder="标签，如 当前可用库存" />
                  <a-input v-model:value="card.draftFieldPath" size="small" class="num at-pf-f2" placeholder="提取路径，如 $.availableQty" @press-enter="commitCardDraftRows(card)" />
                  <a-input v-model:value="card.draftFieldUnit" size="small" class="at-pf-unit" placeholder="单位" @press-enter="commitCardDraftRows(card)" />
                  <a-button size="small" @click="commitCardDraftRows(card)">添加</a-button>
                </div>
              </div>

              <!-- 动作参数自动预填绑定（Zero-drop） -->
              <div class="at-pf-sub">
                <div class="at-pf-sub-label">参数预填绑定（可选 · paramBindings）</div>
                <div v-for="(b, bIdx) in card.bindings" :key="bIdx" class="at-pf-row">
                  <a-select
                    v-if="paramsOf(cur).length"
                    v-model:value="b.paramApi"
                    size="small"
                    class="at-pf-f1"
                    :options="paramsOf(cur).map(p => ({ value: p.api, label: `${p.name} (${p.api})` }))"
                  />
                  <a-input v-else v-model:value="b.paramApi" size="small" class="num at-pf-f1" placeholder="动作参数编码" />
                  <a-input v-model:value="b.expr" size="small" class="num at-pf-f2" placeholder="响应路径，如 $.suggestedQty" />
                  <a-select
                    v-model:value="b.mode"
                    size="small"
                    class="at-pf-mode"
                    :options="[{ value: 'default', label: '填默认值' }, { value: 'options', label: '填候选项' }]"
                  />
                  <a-button size="small" type="text" danger @click="card.bindings.splice(bIdx, 1)"><template #icon><DeleteOutlined /></template></a-button>
                </div>
                <div class="at-pf-row">
                  <a-select
                    v-if="paramsOf(cur).length"
                    v-model:value="card.draftBindParam"
                    size="small"
                    allow-clear
                    class="at-pf-f1"
                    placeholder="选择动作参数"
                    :options="paramsOf(cur).map(p => ({ value: p.api, label: `${p.name} (${p.api})` }))"
                  />
                  <a-input v-else v-model:value="card.draftBindParam" size="small" class="num at-pf-f1" placeholder="动作参数编码" />
                  <a-input v-model:value="card.draftBindExpr" size="small" class="num at-pf-f2" placeholder="提取路径，如 $.candidates" @press-enter="commitCardDraftRows(card)" />
                  <a-select
                    v-model:value="card.draftBindMode"
                    size="small"
                    class="at-pf-mode"
                    :options="[{ value: 'default', label: '填默认值' }, { value: 'options', label: '填候选项' }]"
                  />
                  <a-button size="small" @click="commitCardDraftRows(card)">添加</a-button>
                </div>
              </div>
            </a-form>
          </div>
        </div>

        <!-- 页签 5：引用 -->
        <div v-else-if="tab === 'used'" class="at-tab-pane">
          <div v-if="live && usedState.error" role="alert" class="at-inline-alert">
            引用规则加载失败：{{ usedState.error }} <a-button type="link" @click="loadUsedBy">重试</a-button>
          </div>
          <div v-else ref="usedViewport" class="paged-scroll">
            <a-table :loading="live && (!ready || usedState.loading)" :columns="usedCols" :data-source="visibleUsedBy" :pagination="false" size="middle" table-layout="fixed" row-key="id"
              :locale="{ emptyText: live && (!ready || usedState.loading) ? '正在加载引用规则…' : '暂无规则引用' }">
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
        <AppPagination v-else-if="tab === 'conds'" v-model:page="condPage" v-model:size="condSize" :total="conds.length" unit="项" :empty="false" />
        <AppPagination v-else v-model:page="usedPage" v-model:size="usedSize" :total="usedBy.length" unit="条" :empty="false" />
      </template>
    </DetailPage>

  <StartChangeModal v-model:open="changeOpen" :target-name="changeTarget" @ok="onStart" />

  <!-- 执行前信息预取：快速预览测试抽屉 -->
  <a-drawer
    :open="previewPrefetchOpen"
    :width="'min(680px, 96vw)'"
    :title="`执行前预取预览 · ${cur.name}`"
    @close="previewPrefetchOpen = false"
  >
    <div class="at-pf-preview">
      <a-form layout="vertical" class="at-pf-form">
        <a-form-item label="目标对象样例字段 JSON（用于解析 object.<属性>）">
          <a-textarea v-model:value="previewObjectJson" :rows="4" class="num" placeholder='{"sku": "SKU-001"}' />
        </a-form-item>
        <div class="at-pf-preview-bar">
          <span class="t-12 c-3">将实时调用 {{ prefetchDrafts.length }} 条预取规则，不触发动作写回</span>
          <a-button type="primary" size="small" :loading="previewPrefetchRunning" @click="runPrefetchPreview">
            <template #icon><PlayCircleOutlined /></template>
            立即预取预览
          </a-button>
        </div>
      </a-form>

      <div v-if="previewCards.length" class="at-pf-preview-res">
        <div v-for="card in previewCards" :key="card.alias" class="at-pf-res-card">
          <div class="at-pf-card-head">
            <strong>{{ card.title }}</strong>
            <span class="num t-12 c-3">{{ card.connectorOp }}</span>
            <span class="at-pf-spacer" />
            <span v-if="card.latencyMs !== undefined" class="num t-12 c-2">{{ card.latencyMs }} ms</span>
            <StatusDot :tone="card.ok ? (card.degraded ? 'warning' : 'normal') : 'error'" :text="card.ok ? (card.degraded ? '降级' : '正常') : '失败'" />
          </div>
          <a-alert v-if="card.error" type="error" :message="card.error" show-icon class="ui-mb-8" />
          <div v-if="card.fields.length" class="at-pf-res-fields">
            <div v-for="(f, idx) in card.fields" :key="idx" class="at-pf-res-metric">
              <span class="t-12 c-3">{{ f.label }}</span>
              <strong class="num">{{ f.value === undefined || f.value === null ? '—' : String(f.value) }}<span v-if="f.unit" class="t-12 c-2"> {{ f.unit }}</span></strong>
            </div>
          </div>
          <Disclosure title="原始响应 JSON">
            <pre class="at-pf-pre num">{{ JSON.stringify(card.rawData, null, 2) }}</pre>
          </Disclosure>
        </div>

        <div v-if="Object.keys(previewParamDefaults).length || Object.keys(previewParamOptions).length" class="at-pf-res-card">
          <strong class="t-13">提取的参数预填结果</strong>
          <pre class="at-pf-pre num">{{ JSON.stringify({ paramDefaults: previewParamDefaults, paramOptions: previewParamOptions }, null, 2) }}</pre>
        </div>
      </div>
    </div>
  </a-drawer>
</template>

<style scoped>
.at-idem-presets { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; margin-top: 8px; }
.at-group-sel { width: 150px; }
.at-search-input { width: 220px; }
.at-row-title { color: var(--text-1); font-weight: 500; }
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
.at-writeback-pane { padding: 12px 24px 36px; display: flex; flex-direction: column; gap: 12px; }
.at-sub-wrap { padding: 4px 2px 12px; display: flex; flex-direction: column; gap: 12px; }
.at-edit-sections { display: flex; flex-direction: column; }
.at-adv-group { margin-top: 8px; display: flex; flex-direction: column; }
.at-disc-actions { display: flex; justify-content: flex-end; margin-bottom: 8px; }
.at-sub-section { padding: 16px 0 20px; border-bottom: 1px solid var(--line-subtle, var(--g4)); display: flex; flex-direction: column; gap: 12px; }
.at-sub-section:first-child { padding-top: 4px; }
.at-sub-section:last-child { border-bottom: 0; }
.at-sub-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.at-h3 { margin: 0; font-size: var(--font-section); line-height: var(--line-section); font-weight: 600; color: var(--text-1); }
.at-edit-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 24px; }
.at-wide { grid-column: 1 / -1; }
.at-cell-stack { display: flex; flex-direction: column; gap: 8px; }
.at-inline-block { padding: 12px 0; border-top: 1px solid var(--line-subtle, var(--g4)); }
.at-inline-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 8px; }
.at-remove-btn { color: var(--text-3); }
.at-remove-btn:hover:not(:disabled) { color: var(--error); }
.at-muted { color: var(--text-3); margin: 0; }
.at-kv-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 36px; margin: 0; }
.at-kv-row { display: grid; grid-template-columns: 100px minmax(0, 1fr); align-items: baseline; column-gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line-subtle, var(--g4)); }
.at-kv-row dt { margin: 0; color: var(--text-3); }
.at-kv-row dd { margin: 0; min-width: 0; color: var(--text-1); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.at-code-cell { display: inline-flex; align-items: center; gap: 12px; }
.at-code { font-family: var(--font-mono); color: var(--text-2); }
.at-gap { margin-left: 4px; }
.at-nw { white-space: nowrap; }
.at-order { min-width: 0; }
.at-wait { display: flex; align-items: center; justify-content: center; min-height: 240px; }
.at-empty { margin: 48px 0; }
:deep(.at-del td) { text-decoration: line-through; color: var(--text-3); }
.at-pf-toolbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; padding-bottom: 10px; border-bottom: 1px solid var(--divider-subtle); }
.at-pf-title { display: flex; align-items: center; gap: 10px; }
.at-pf-card { padding: 14px 16px; border: 1px solid var(--divider-subtle); border-radius: var(--radius); background: var(--surface-subtle); display: flex; flex-direction: column; gap: 10px; }
.at-pf-card-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.at-pf-spacer { flex: 1; }
.at-pf-form :deep(.ant-form-item) { margin-bottom: 10px; }
.at-pf-grid3 { display: grid; grid-template-columns: 1fr 1.2fr 120px; gap: 0 14px; }
.at-full { width: 100%; }
.at-pf-sub { display: flex; flex-direction: column; gap: 6px; padding-top: 8px; border-top: 1px dashed var(--divider-subtle); }
.at-pf-sub-label { font-size: var(--fs-12); font-weight: 600; color: var(--text-2); }
.at-pf-row { display: flex; align-items: center; gap: 8px; }
.at-pf-f1 { flex: 1; min-width: 0; }
.at-pf-f2 { flex: 1.5; min-width: 0; }
.at-pf-unit { width: 76px; flex: none; }
.at-pf-mode { width: 108px; flex: none; }
.at-pf-preview { display: flex; flex-direction: column; gap: 14px; }
.at-pf-preview-bar { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.at-pf-preview-res { display: flex; flex-direction: column; gap: 12px; border-top: 1px solid var(--divider-subtle); padding-top: 14px; }
.at-pf-res-card { padding: 12px 14px; border: 1px solid var(--divider-subtle); border-radius: var(--radius); background: var(--surface-subtle); display: flex; flex-direction: column; gap: 10px; }
.at-pf-res-fields { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 8px; }
.at-pf-res-metric { padding: 8px 10px; border: var(--border); border-radius: var(--radius); background: var(--surface-panel); display: flex; flex-direction: column; gap: 2px; }
.at-pf-pre { margin: 0; padding: 8px 10px; max-height: 220px; overflow: auto; border: var(--border); border-radius: var(--radius); background: var(--surface-panel); font-size: var(--fs-12); color: var(--text-1); white-space: pre-wrap; overflow-wrap: anywhere; }
.ui-mb-8 { margin-bottom: 8px; }
@media (max-width: 900px) {
  .at-title-desc { display: none; }
  .at-edit-grid, .at-kv-grid, .at-pf-grid3 { grid-template-columns: minmax(0, 1fr); }
  .at-sub-wrap, .at-writeback-pane { padding: 12px 16px 24px; }
}
</style>
