<script setup lang="ts">
import ConditionReferencePicker from './parts/ConditionReferencePicker.vue';
import DefinitionCodeInput from '@/components/DefinitionCodeInput.vue';
import { createDefinitionCode } from '@/utils/definitionCode';

/**
 * 动作类型：左侧动作列表，右侧按定义、参数、条件、写回、引用及运行记录分区。
 * URL：?action= 选中项，?tab= 页签，?ppage/psize 参数分页，?rpage/rsize 执行记录分页，?rs= 执行结果筛选，?view=draft 草稿，?ver= 历史版本只读。
 * 规则、执行记录在当前页用抽屉打开（useDrawer），不跳转。
 * 草稿：草稿来源与视图切换用公共 parts/useDraftView（与指标口径一致）；草稿里的增删改与改动标记用本页 useDraftEdits。
 * 真接口（开关 action 打开）：左侧列表（分组 / 关键字 / 分页）走 GET /action-types；详情、参数、提交条件、写回
 * 走 api/action.ts 的快照；执行记录与统计走 dynamic 的 /action-runs（dynamic 开关，取不到用 mock）；近 14 天执行图走
 * GET /action-types/{id}/stats/daily（取到之前 / 后台没起来用 mock runDaily）。引用规则走 /used-by（关系随版本，告警为实时统计）。
 */
import ActionHttpMappingEditor from './ActionHttpMappingEditor.vue';
import HttpEndpointSelect from './parts/HttpEndpointSelect.vue';
import ActionSimulationEditor from './parts/ActionSimulationEditor.vue';
import { computed, reactive, ref, shallowRef, watch, onScopeDispose } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { message } from 'ant-design-vue';
import { QuestionCircleOutlined, EditOutlined, DeleteOutlined } from '@ant-design/icons-vue';
import AppPagination from '@/components/AppPagination.vue';
import InfoTip from '@/components/InfoTip.vue';
import { useDefinitionDelete } from '@/composables/useDefinitionDelete';
import ObjRef from '@/components/ObjRef.vue';
import EChart from '@/components/EChart.vue';
import StatusTimeline from '@/components/StatusTimeline.vue';
import { useDrawer } from '@/composables/useDrawer';
import { usePagedQuery } from '@/composables/usePagedQuery';
import { useAdaptivePageSize } from '@/composables/useAdaptivePageSize';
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
import BasicDefinitionEditor from './parts/BasicDefinitionEditor.vue';
import { useAssistantDraft, useAssistantCurrentDefinition } from '@/composables/useAssistantDraft';
import ActionTrialForm from './parts/ActionTrialForm.vue';
import ActionExecutionEditor from './parts/ActionExecutionEditor.vue';
import ActionPolicyEditor from './parts/ActionPolicyEditor.vue';
import ActionParamFunctionEditor from './parts/ActionParamFunctionEditor.vue';
import { useDraftView, draftOf, forgetTarget } from './parts/useDraftView';
import { useDraftEdits, type DiffRow } from './useDraftEdits';
import { currentApiContext, isApiError } from '@/api/http';
import {
  actionApi, actionContextKey, snapshotReady, loadSnapshot, invalidateActionSnapshot, actionDetailReady, loadActionDetail, listActionParams, listActionTypes, actionTypes, paramsOf, condsOf, writebackOf, writebackSystems, loadWritebackSystems, runsOf, runStats, getActionRunStats, listActionRuns, type ActionRunStats, type ActionTypeRow,
  getActionUsedBy, type ActionUsedBy, getRunDaily, type RunDaily, crWriter, crStart, crErrText, crWriteOn, crRestore,
  getActionExecutionOptions, type ActionExecutionOptions,
} from '@/api/action';

const route = useRoute();
const router = useRouter();
const drawer = useDrawer();
/* 左侧列表 */
const group = ref('全部');
const kw = ref('');
const filtered = computed(() => ACTION_TYPES.filter((a) => (group.value === '全部' || a.group === group.value)
  && (!kw.value || a.name.includes(kw.value))));
const LPAGE = 10;
const listEl = shallowRef<HTMLElement | null>(null);
const listSize = shallowRef(LPAGE);
const fitListSize = () => {
  const h = listEl.value?.clientHeight ?? 0;
  if (h > 0) {
    const next = Math.max(1, Math.min(28, Math.floor((h - 16) / 36)));
    if (next !== listSize.value) listSize.value = next;
  }
};
watch(listEl, (el, _prev, onCleanup) => {
  if (!el) return;
  fitListSize();
  if (typeof ResizeObserver === 'undefined') return;
  const ro = new ResizeObserver(fitListSize);
  ro.observe(el);
  onCleanup(() => ro.disconnect());
}, { flush: 'post', immediate: true });
const lpage = ref(1);
const deleteTick = ref(0);
watch([group, kw], () => { lpage.value = 1; });

/* 真接口：列表分页 / 筛选走后台，目录只读轻头，选中类型才读详情；编辑须等完整基线，真模式空数据不借演示类型 */
const real = actionApi.isReal();
let mounted = true;
onScopeDispose(() => { mounted = false; });
const loadErr = ref('');
const realList = reactive<{ key: string; items: ActionTypeRow[]; total: number; groups: string[] }>({ key: '', items: [], total: 0, groups: [] });
const apiMsg = (e: unknown) => (isApiError(e) ? e.message : String(e));
// 写回 tab 外部系统下拉：integration 开关开着时取 ?writeback=1（和 action 开关独立）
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
/** 真实模式加载和错误均保持真实空态；演示数据仅用于显式 mock 模式。 */
const live = computed(() => real);
const ready = computed(() => !real || snapshotReady() && (!cur.value.id || actionDetailReady(cur.value.id, isDraft.value)));
const groups = computed(() => (live.value ? realList.key === actionContextKey() ? realList.groups : ['全部'] : ACTION_GROUPS));
const list = computed<ActionTypeRow[]>(() => (live.value ? realList.key === actionContextKey() ? realList.items : [] : paginate(filtered.value, { page: lpage.value, size: listSize.value }).items));
const listTotal = computed(() => (live.value ? realList.key === actionContextKey() ? realList.total : 0 : filtered.value.length));
const emptyAction: ActionType = { id: '', name: '', api: '', group: '', status: '已发布', version: '', target: '', targetApi: '', owner: '', desc: '', runners: '', approval: '', sysId: null, endpoint: '', idemKey: '', usedBy: [], system: '', timeout: '', retry: '', idempotent: false };
const cur = computed<ActionType>(() => {
  const all = actionTypes();
  return (route.query.action ? all.find((a) => a.id === route.query.action) : all[0]) ?? (real ? emptyAction : ACTION_TYPES[0]);
});

const TABS = ['overview', 'params', 'conds', 'writeback', 'used', 'monitor', 'runs'];
const writebackSection = ref('connection');
const tab = computed({
  get: () => (TABS.includes(route.query.tab as string) ? (route.query.tab as string) : 'overview'),
  set: (v) => router.replace({ query: { ...route.query, tab: v === 'overview' ? undefined : v, ppage: undefined, psize: undefined, rpage: undefined, rsize: undefined } }),
});
const secondaryTabs = ['used', 'monitor', 'runs'];
const secondaryOpen = computed(() => secondaryTabs.includes(tab.value));
const lastConfigTab = ref('overview');
const configTab = computed({ get: () => secondaryOpen.value ? lastConfigTab.value : tab.value, set: (value: string) => { tab.value = value; } });
watch(tab, value => { if (!secondaryTabs.includes(value)) lastConfigTab.value = value; }, { immediate: true });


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
const de = useDraftEdits({ draft, isDraft, editTip: viewTip, targetId: () => cur.value.id, targetName: () => `${cur.value.name}（${cur.value.api}）`, writer: crWriter('action', crTarget), ready: () => ready.value, direct: real, readonly, onSaved: async () => {
  const key = actionContextKey(), id = cur.value.id;
  invalidateActionSnapshot();
  try { await loadActionDetail(id, true); if (mounted && key === actionContextKey()) await loadSnapshot(); }
  finally { if (mounted && key === actionContextKey()) deleteTick.value++; }
} });
/** 放弃草稿（确认卡在 useDraftEdits.discard）：写库模式下删库成功后用 cancel 撤掉本对象在登记表里的登记并切回已发布版；开关关着同以前（mock 登记不动） */
const onDiscard = () => de.discard(() => { const d = draft.value; if (crWriteOn() && d) cancel(d.id); else setView('published'); });
/* 刷新后恢复（写库模式）：按库里的草稿登记重新登记本页对象，库里已没有的 mock 登记去掉；本对象的草稿行由 useDraftEdits 读回 */
if (crWriteOn() && !real) {
  const key = actionContextKey();
  crRestore('action').then(({ pairs, inDb }) => {
    if (!mounted || key !== actionContextKey()) return;
    for (const t of ACTION_TYPES) { const d = draftOf('action', t.id); if (d && !inDb(d.id, t.id)) forgetTarget(d.id, 'action', t.id); }
    for (const [cr, id] of pairs) start({ join: cr, target: id });
  }).catch((e) => message.error(`读取变更单草稿失败：${crErrText(e)}`));
}
/** 发起变更 / 加入：VITE_PALANTIR_CR_WRITE 开着时先写库（失败弹错，不进草稿），关着同以前 */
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
    await router.replace({ query: { ...route.query, action: id, view: undefined } });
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
const openChange = (name: string, isNew = false) => { if (isNew && real) { createOptions.value = {}; createOpen.value = true; return; } creating.value = isNew; changeTarget.value = name; changeOpen.value = true; };
/** 切换左侧选中项：清掉抽屉与分页；有未保存修改先确认 */
const pick = (id: string) => de.guard(() => router.replace({ query: { ...route.query, action: id, view: undefined, drawer: undefined, drawer2: undefined, ppage: undefined, psize: undefined, rpage: undefined, rsize: undefined, rs: undefined } }));

/* 草稿里可编辑的部分 */
const paramSec = de.section<ActionParam>('params', () => paramsOf(cur.value), (p) => p.api);
const condSec = de.section<SubmitCond>('conds', () => condsOf(cur.value), (c) => c.name);
const editSec = de.section<OntologyEdit>('edits', () => writebackOf(cur.value).edits, (e) => `${e.op}:${e.obj}`);
const effSec = de.section<SideEffect>('effects', () => writebackOf(cur.value).effects, (e) => e.target);
interface WbCfg { sysId: string | null; endpoint: string; idemKey: string; httpMapping?: any; httpEndpointId?: string | null }
const cfgSec = de.section<WbCfg>('config', () => [{ sysId: cur.value.sysId, endpoint: cur.value.endpoint, idemKey: cur.value.idemKey, httpMapping: cur.value.httpMapping ?? null, httpEndpointId: cur.value.httpEndpointId ?? null }], () => 'cfg');
const policyInfo = computed(() => cur.value as ActionType & { policyStatus?: string; policyStored?: unknown });
const policySec = de.section<unknown>('policy', () => policyInfo.value.policyStored == null ? [] : [policyInfo.value.policyStored], () => 'policy');
const shownPolicy = computed(() => policySec.rows.value[0]?.data);
const policyOpen = ref(false), policyInitial = ref<unknown>();
const policyEditor = ref<{ validate: () => boolean; value: () => unknown } | null>(null);
function editPolicy() { if (!canEdit.value || !policyInfo.value.policyStatus) return; policyInitial.value = JSON.parse(JSON.stringify(shownPolicy.value ?? { mode: 'confirm', overflow: 'stage' })); policyOpen.value = true; }
function applyPolicy() { if (!canEdit.value || !policyEditor.value?.validate()) return; const value = policyEditor.value.value(); if (policySec.rows.value.length) policySec.update('policy', value); else policySec.add(value); policyOpen.value = false; }
watch(() => JSON.stringify([cur.value.id, actionContextKey(), isDraft.value]), () => { policyOpen.value = false; });
const SECS = { params: paramSec, conds: condSec, edits: editSec, effects: effSec, config: cfgSec } as const;
type SecName = keyof typeof SECS;
const flat = <T extends object>(rows: DiffRow<T>[]) => rows.filter(row => row.mark !== '删除').map((r) => ({ ...r.data, _key: r.key, _mark: r.mark }));
const editCol = (cols: any[]) => fitColumns(isDraft.value ? [...cols, { title: '操作', key: '_op', width: 112 }] : cols)
  .map(column => column.key === '_op' ? column : { ...column, ellipsis: { showTitle: true } });
const delRow = (r: { _mark: string }) => (r._mark === '删除' ? 'at-del' : '');
/** 草稿里生效的定义（写回目标等取草稿值），用于概览、写回页 */
function resolvedSystem(action: ActionType): ActionType {
  if (!live.value) return withSystem(action);
  if (!action.sysId) return { ...action, system: '本体（无外部写回）' };
  const system = writebackSystems().find((item) => item.id === action.sysId);
  return system ? { ...action, system: system.name, timeout: `${system.timeoutMs / 1000} 秒`, retry: system.retry, idempotent: system.idempotent }
    : { ...action, system: action.sysId === cur.value.sysId ? cur.value.system || action.sysId : action.sysId };
}
const eff = computed<ActionType>(() => resolvedSystem({ ...cur.value, ...cfgSec.rows.value[0].data }));

/* 行编辑弹窗（参数 / 提交条件 / 本体编辑 / 副作用 / 写回配置共用） */
interface FieldDef { k: string; label: string; kind?: 'input' | 'select' | 'switch' | 'textarea'; options?: { value: any; label: string }[]; required?: boolean }
const PARAM_TYPES = ['字符串', '整数', '金额', '日期', '日期时间', '枚举', '枚举列表', '文本', '布尔', `对象引用 · 门店`, '对象引用 · 商品', '对象引用 · 订单', '对象引用 · 会员', '对象引用 · 告警'];
const FORMS: Record<SecName, { title: string; fields: () => FieldDef[]; blank: () => any }> = {
  params: { title: '参数', blank: () => ({ name: '', api: createDefinitionCode('param'), type: '字符串', required: false, def: '—', rule: '—' }), fields: () => [
    { k: 'name', label: '参数名', required: true }, { k: 'api', label: '系统编码', required: true },
    { k: 'type', label: '类型', kind: 'select', options: real ? [
      ...PARAM_TYPES.filter(t => !t.startsWith('对象引用')).map(t => ({ value: t, label: t })),
      ...(mappingOptions.value?.objects ?? []).map(o => ({ value: `对象引用 · ${o.api}`, label: `对象引用 · ${o.name}（${o.api}）` })),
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
    { k: 'sysId', label: '外部系统', kind: 'select', options: [{ value: null, label: '本体（无外部写回）' }, ...writebackSystems().map((s) => ({ value: s.id, label: `${s.name}（${s.id}）` }))] },
    { k: 'endpoint', label: '接口', required: true }, { k: 'idemKey', label: '幂等键规则', required: true }] },
};
const editor = reactive<{ open: boolean; sec: SecName; key: string | null; form: Record<string, any> }>({ open: false, sec: 'params', key: null, form: {} });
watch(() => editor.open && editor.sec === 'config', opened => {
  if (!opened) return;
  const key = actionContextKey();
  void loadWritebackSystems().catch(error => { if (mounted && key === actionContextKey()) message.error(`外部系统加载失败：${apiMsg(error)}`); });
});
const editorDef = computed(() => FORMS[editor.sec]);
const httpMappingEditor = ref<{ validate: () => boolean } | null>(null);
const databaseWriteback = computed(() => !!writebackSystems().find(s => s.id === editor.form.sysId)?.endpoint.startsWith('database://'));
const executionEditor = ref<{ validate: () => boolean } | null>(null);
const paramFunctionEditor = ref<{ validate: () => boolean } | null>(null);
const parameterComputed = computed(() => { try { return !!JSON.parse(editor.form.def)?.function; } catch { return false; } });
function openAdd(sec: SecName) { if (!canEdit.value) return; Object.assign(editor, { open: true, sec, key: null, form: FORMS[sec].blank() }); }
function openEdit(sec: SecName, key: string) {
  if (!canEdit.value) return;
  const row = SECS[sec].rows.value.find((r) => r.key === key);
  if (row) Object.assign(editor, { open: true, sec, key, form: JSON.parse(JSON.stringify(row.data)) });
}
function saveEditor() {
  if (editor.sec === 'config' && editor.form.sysId && !databaseWriteback.value && !editor.form.httpEndpointId && !httpMappingEditor.value?.validate()) { message.warning('请完整填写有效的 HTTP 字段映射'); return; }
  if (editor.sec === 'config' && databaseWriteback.value) Object.assign(editor.form, { httpMapping: null, httpEndpointId: null });
  if (editor.sec === 'config' && !editor.form.sysId) editor.form.httpMapping = null;
  if (real && editor.sec === 'params' && !paramFunctionEditor.value?.validate()) {
    message.warning('请选择有效的计算函数和输入参数'); return;
  }
  if (real && (editor.sec === 'edits' || editor.sec === 'effects') && !executionEditor.value?.validate()) {
    message.warning('请完成操作目标和字段取值映射，无法执行的原说明需要重新配置'); return;
  }
  const miss = editorDef.value.fields().find((f) => f.required && !String(editor.form[f.k] ?? '').trim());
  if (miss) { message.warning(`请填写${miss.label}`); return; }
  const sec = SECS[editor.sec] as { add: (d: any) => boolean; update: (k: string, d: any) => void };
  if (editor.sec === 'config' && !editor.form.sysId) Object.assign(editor.form, { endpoint: '—' });
  if (editor.key === null) { if (!sec.add({ ...editor.form })) { message.warning('已存在同名项'); return; } }
  else sec.update(editor.key, { ...editor.form });
  editor.open = false;
}
const delItem = (sec: SecName, key: string) => canEdit.value && SECS[sec].remove(key);
const restoreItem = (sec: SecName, key: string) => canEdit.value && SECS[sec].restore(key);

const dryKey = () => JSON.stringify([actionContextKey(), cur.value.id, isDraft.value, draft.value?.id]);
const trialOpen = ref(false), hasTrialResult = ref(false);
watch(dryKey, () => { trialOpen.value = false; hasTrialResult.value = false; editor.open = false; });
function dryRun() {
  if (!ready.value || dirty.value || currentApiContext().previewAs || cur.value.status === '草稿') return;
  trialOpen.value = true;
}

/* 概览 */
const emptyStats = () => ({ total: 0, ok: 0, failed: 0, unknown: 0, pending: 0, confirm: 0, rate: 0, avgMs: 0 });
const remoteStats = ref<ActionRunStats>(emptyStats());
const statsLoading = ref(false), statsError = ref('');
if (real) {
  let seq = 0;
  watch([() => cur.value.id, actionContextKey, ready, tab], async () => {
    const n = ++seq, key = actionContextKey(), id = cur.value.id;
    remoteStats.value = emptyStats();
    statsLoading.value = false; statsError.value = '';
    if (!ready.value || !id || tab.value !== 'monitor') return;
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
  if (!live.value || !ready.value || !cur.value.id || tab.value !== 'used') return;
  usedState.loading = true;
  try {
    const items = await getActionUsedBy(cur.value.id);
    if (mounted && seq === usedSeq && context === usedContext()) usedState.items = items;
  } catch (e) {
    if (mounted && seq === usedSeq && context === usedContext()) usedState.error = apiMsg(e);
  } finally { if (mounted && seq === usedSeq && context === usedContext()) usedState.loading = false; }
}
watch([() => cur.value.id, ready, live, usedContext, tab], loadUsedBy, { immediate: true });
const usedBy = computed(() => live.value ? (usedState.key === usedContext() ? usedState.items : []).map((r) => ({ id: r.ruleId, name: r.ruleName, trigger: r.trigger, mode: r.mode, alerts: r.alerts, open: r.openAlerts })) : mockUsedBy.value);
const usedCols = [
  { title: '规则', key: 'rule', width: '36%' },
  { title: '触发', dataIndex: 'trigger', width: '14%' },
  { title: '使用方式', dataIndex: 'mode', width: '28%', ellipsis: { showTitle: true } },
  { title: '告警（实时）', key: 'alerts', width: '22%', align: 'right' as const },
];
/* 近 14 天执行量：真接口按选中类型取；typeId 对不上（切换中 / 草稿新类型 404）时读 mock */
const rd = reactive<{ key: string; items: RunDaily[] }>({ key: '', items: [] });
const trendLoading = ref(false), trendError = ref('');
const dailyKey = () => JSON.stringify([actionContextKey(), cur.value.id]);
if (real) {
  let n = 0;
  watch([dailyKey, ready, tab], async () => {
    const k = ++n; const key = dailyKey();
    Object.assign(rd, { key, items: [] });
    trendLoading.value = false; trendError.value = '';
    if (!ready.value || !cur.value.id || tab.value !== 'monitor') return;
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
  watch([dailyKey, ready, tab], async () => {
    const revision = ++sequence, key = dailyKey();
    abnormalRows.value = []; abnormalLoading.value = false; abnormalError.value = '';
    if (!ready.value || !cur.value.id || tab.value !== 'monitor') return;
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

/* 参数 */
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
  watch([actionContextKey, () => cur.value.id, ready, isDraft, tab, pq.page, pq.size], async () => {
    const n = ++seq, key = actionContextKey(), id = cur.value.id;
    paramsLoading.value = false;
    const nextScope = JSON.stringify([key, id]);
    if (scope !== nextScope) { scope = nextScope; paramPage.items = []; paramPage.total = 0; }
    if (!ready.value || !id || isDraft.value || tab.value !== 'params') return;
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
const paramCols = computed(() => editCol([
  { title: '参数', dataIndex: 'name', width: 150 },
  { title: 'API 名', dataIndex: 'api', width: 150 },
  { title: '类型', dataIndex: 'type', width: 180 },
  { title: '必填', key: 'required', width: 72 },
  { title: '默认值', dataIndex: 'def', width: 200, ellipsis: { showTitle: true } },
  { title: '校验', dataIndex: 'rule', ellipsis: { showTitle: true } },
]));

/* 提交条件 */
const conds = computed(() => flat(condSec.rows.value));
const liveConds = computed(() => conds.value.filter((c) => c._mark !== '删除'));
const condCols = computed(() => editCol([
  { title: '模板', dataIndex: 'kind', width: 110 },
  { title: '条件', dataIndex: 'name', width: 140 },
  { title: '表达式', key: 'expr', ellipsis: true },
  { title: '不满足时提示', dataIndex: 'fail', width: 300, ellipsis: { showTitle: true } },
]));

/* 写回与副作用 */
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
if (real) watch([tab, actionContextKey], async () => {
  const context = actionContextKey(); mappingOptions.value = null;
  if (!['writeback', 'params'].includes(tab.value)) return;
  try { const options = await getActionExecutionOptions(); if (mounted && context === actionContextKey() && ['writeback', 'params'].includes(tab.value)) mappingOptions.value = options; }
  catch { /* The mapping remains readable using its field names. */ }
}, { immediate: true });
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
const editCols = computed(() => editCol([
  { title: '操作', dataIndex: 'op', width: 72 },
  { title: '对象', dataIndex: 'obj', width: 180 },
  { title: '字段映射', key: 'field', ellipsis: { showTitle: true } },
]));
const effectCols = computed(() => editCol([
  { title: '类型', dataIndex: 'kind', width: 88 },
  { title: '目标', dataIndex: 'target', width: 260, ellipsis: { showTitle: true } },
  { title: '时机', dataIndex: 'when', width: 200, ellipsis: { showTitle: true } },
  { title: '传递内容', key: 'note', ellipsis: { showTitle: true } },
]));

/* 执行记录 */
const RUN_FILTERS = ['全部', '待确认', '审批中', '执行中', '成功', '失败', '结果未知', '已对账', '已撤回'];
const runFilter = computed({
  get: () => (RUN_FILTERS.includes(route.query.rs as string) ? (route.query.rs as string) : '全部'),
  set: (v) => router.replace({ query: { ...route.query, rs: v === '全部' ? undefined : v, rpage: undefined } }),
});
const rq = usePagedQuery({ defaultSize: 10, prefix: 'r', adaptive: { container: runsViewport, rowHeight: 40, rowSelector: '.ant-table-row', min: 1 } });
const runRows = computed(() => runsOf(cur.value.id).filter((r) => runFilter.value === '全部' || r.status === runFilter.value));
const remoteRuns = reactive({ items: [] as ReturnType<typeof runsOf>, total: 0 });
if (real) {
  let seq = 0, scope = '';
  watch([actionContextKey, () => cur.value.id, ready, tab, runFilter, rq.page, rq.size], async () => {
    const n = ++seq, key = actionContextKey(), id = cur.value.id;
    const nextScope = JSON.stringify([key, id, runFilter.value]);
    if (scope !== nextScope) { scope = nextScope; remoteRuns.items = []; remoteRuns.total = 0; }
    if (!ready.value || !id || tab.value !== 'runs') return;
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
const runBadge = (s: RunStatus) => (s === '失败' ? 'error' : s === '待确认' ? 'warning' : 'default');

const deletion = useDefinitionDelete('action', {
  target: () => cur.value.id ? { id: cur.value.id, name: `${cur.value.name}（${cur.value.api}）` } : undefined,
  enabled: () => real && !readonly.value && ready.value && !dirty.value && !createOpen.value,
  context: actionContextKey,
  afterDelete: async (id, current) => {
    invalidateActionSnapshot();
    realList.items = realList.items.filter(item => item.id !== id);
    await router.replace({ query: { ...route.query, action: undefined, view: undefined } });
    if (!current()) return;
    await loadSnapshot();
    if (current()) deleteTick.value++;
  },
});
useAssistantCurrentDefinition('action', () => cur.value.id, () => readonly.value || createOpen.value || dirty.value || editor.open || isDraft.value);
</script>

<template>
  <Teleport defer to="#page-extra">
    <a-tooltip v-if="real" :title="readonly ? reason : deletion.error.value || (dirty ? '请先保存或放弃当前编辑' : '删除当前动作类型')"><a-button danger :disabled="!deletion.allowed.value" :loading="deletion.busy.value" @click="deletion.run">删除</a-button></a-tooltip>
    <a-tooltip :title="!real ? '需要真实接口' : readonly ? reason : ''"><a-button :disabled="readonly || !real" @click="openChange('新建动作类型', true)">新建动作类型</a-button></a-tooltip>
  </Teleport>

  <a-alert v-if="deletion.error.value" type="error" :message="deletion.error.value" show-icon />
  <a-empty v-if="live && ready && !cur.id" description="暂无动作类型或所选类型不存在" />
  <div v-else-if="!ready" class="panel at-wait">
    <span v-if="loadErr" class="c-3">动作类型加载失败：{{ loadErr }}</span><a-spin v-else />
  </div>
  <div v-else class="at">
    <div class="panel at-list side-list">
      <div class="at-filter">
        <a-input-search v-model:value="kw" placeholder="搜索名称" class="at-kw" />
        <a-select v-model:value="group" :options="groups.map((g) => ({ value: g, label: g === '全部' ? '全部分组' : g }))" class="at-sel" />
      </div>
      <ul ref="listEl" class="at-items side-list-items">
        <a-tooltip v-for="a in list" :key="a.id" placement="right" :mouse-enter-delay="0.4" :title="`${a.api} → ${a.target} · ${a.group}`">
          <li class="side-list-li">
            <button type="button" class="side-list-item" :class="{ active: a.id === cur.id }" @click="pick(a.id)">
              <span class="at-row side-list-row">
                <span class="t-14 at-name side-list-name">{{ a.name }}</span>
              </span>
            </button>
          </li>
        </a-tooltip>
      </ul>
      <div class="at-foot side-list-foot">
        <AppPagination v-model:page="lpage" variant="simple" :total="listTotal" :size="listSize" unit="个动作" class="at-pager" empty-text="没有匹配的动作类型" />
      </div>
    </div>

    <div class="panel at-detail">
      <DraftBanner v-if="isDraft && bannerDraft" :draft="bannerDraft"
        @submit="de.submit()" @discard="onDiscard()" />
      <div class="at-head">
        <span class="t-20 fw-600 c-1 at-title" :title="cur.name">{{ cur.name }}</span>

        <span class="at-sp" />
        <a-button @click="tab = 'used'">引用</a-button><a-button @click="tab = 'runs'">运行记录</a-button>
        <BasicDefinitionEditor v-if="real" kind="action" :target="cur" :disabled="!ready || dirty" @saved="onBasicSaved" />
        <ActionSimulationEditor v-if="real" :action-id="cur.id" :name="cur.name" :disabled="!canEdit || dirty" @saved="onBasicSaved" />
        <a-button v-if="real" :disabled="!ready || dirty || !!currentApiContext().previewAs || cur.status === '草稿'" @click="dryRun">{{ hasTrialResult ? '查看校验结果' : '校验提交条件' }}</a-button>
        <a-tooltip v-if="!real && readonly" :title="reason"><a-button disabled>发起变更</a-button></a-tooltip>
        <a-button v-else-if="!real && !draft" type="primary" @click="openChange(`${cur.name}（${cur.api}）`)">发起变更</a-button>
        <a-button v-else-if="!real && draft && !isDraft" type="primary" @click="setView('draft')">继续编辑草稿</a-button>
      </div>
      <a-tabs v-model:activeKey="configTab" class="at-tabs">
        <a-tab-pane key="overview" tab="概览" />
        <a-tab-pane key="params" tab="参数" />
        <a-tab-pane key="conds" tab="提交条件" />
        <a-tab-pane key="writeback" tab="写回与副作用" />

      </a-tabs>

      <div v-if="configTab === 'overview'" class="at-body">
        <div class="at-definition">
          <div class="at-sec t-14 fw-600">基本信息</div>
          <a-descriptions :column="{ xs: 1, sm: 1, md: 2 }" bordered size="small" class="at-desc">
            <a-descriptions-item label="目标对象"><span class="at-ell" :title="`${cur.target}（${cur.targetApi}）`">{{ cur.target }}（{{ cur.targetApi }}）</span></a-descriptions-item>
            <a-descriptions-item label="负责人"><span class="at-ell" :title="cur.owner">{{ cur.owner }}</span></a-descriptions-item>
            <a-descriptions-item label="说明" :span="2"><span class="at-ell" :title="cur.desc">{{ cur.desc }}</span></a-descriptions-item>
            <a-descriptions-item label="谁可以执行" :span="2"><span class="at-ell" :title="cur.runners">{{ cur.runners }}</span></a-descriptions-item>
          </a-descriptions>
          <template v-if="real">
            <div class="at-sec t-14 fw-600 at-sec-row"><span>执行策略</span><a-button v-if="canEdit" :disabled="!policyInfo.policyStatus" size="small" @click="editPolicy">{{ shownPolicy == null ? '配置策略' : '编辑策略' }}</a-button></div>
            <div v-if="shownPolicy == null" class="t-14 c-2">{{ policyInfo.policyStatus === 'unconfigured' ? '未配置' : '未记录' }}</div>
            <div v-else-if="policyInfo.policyStatus === 'invalid' && !policySec.rows.value[0]?.mark" class="t-14 c-2">原策略格式不受支持，当前按确认执行；编辑时请核对原记录。</div>
            <div v-else class="t-14 c-2">{{ ({suggest:'仅建议',confirm:'确认后执行',auto:'满足条件后自动执行'} as Record<string,string>)[(shownPolicy as any)?.mode] ?? '未识别的原策略' }}</div>
            <div v-if="isDraft && dirty" class="at-tool">
              <span class="t-12" :class="dirty ? 'c-warning' : 'c-3'">{{ dirty ? '有未保存的修改' : real ? '已保存并生效' : de.locked.value ? '历史变更单已锁定' : '草稿已保存' }}</span>
              <span class="at-sp" />
              <a-button size="small" :disabled="!dirty" @click="de.revert()">撤销修改</a-button>
              <a-button size="small" :disabled="!dirty || !ready" @click="de.save()">{{ real ? '保存' : '保存草稿' }}</a-button>
            </div>
          </template>
        </div>
      </div>
      <!-- 参数 -->
      <div v-else-if="configTab === 'params'" class="at-body">
        <div class="at-tool">
          <span class="t-14 c-1">{{ real && (!ready || paramsLoading) ? '参数加载中…' : `参数 ${params.total} 个` }}</span><InfoTip text="提交时按顺序校验；对象引用类参数在执行面板里用对象选择器填写" />
          <span class="at-sp" />
          <template v-if="isDraft">
            <span class="t-12" :class="dirty ? 'c-warning' : 'c-3'">{{ dirty ? '有未保存的修改' : real ? '已保存并生效' : de.locked.value ? '历史变更单已锁定' : '草稿已保存' }}</span>
            <a-button size="small" :disabled="!dirty" @click="de.revert()">撤销修改</a-button>
            <a-button size="small" :disabled="!dirty || !ready" @click="de.save()">{{ real ? '保存' : '保存草稿' }}</a-button>
          </template>
          <a-tooltip :title="editTip"><a-button size="small" :disabled="!canEdit" @click="openAdd('params')">新增参数</a-button></a-tooltip>
        </div>
        <div ref="paramsViewport" class="paged-scroll at-table-viewport">
          <a-table :loading="real && (!ready || paramsLoading)" :columns="paramCols" :data-source="params.items" :pagination="false" size="small" table-layout="fixed" row-key="_key" :row-class-name="delRow" :locale="{ emptyText: real && (!ready || paramsLoading) ? '正在读取参数…' : '暂无参数' }">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'required'">{{ record.required ? '是' : '否' }}</template>
              <template v-else-if="column.key === '_mark'"><a-tag v-if="record._mark">{{ record._mark }}</a-tag></template>
              <template v-else-if="column.key === '_op'">
                <a-space v-if="record._mark === '删除'"><button type="button" class="ui-text-btn" :disabled="!canEdit" @click="restoreItem('params', record._key)">恢复</button></a-space>
                <a-space v-else><button type="button" class="ui-text-btn" :disabled="!canEdit" title="编辑参数" aria-label="编辑参数" @click="openEdit('params', record._key)"><EditOutlined /></button><button type="button" class="ui-text-btn" :disabled="!canEdit" title="删除参数" aria-label="删除参数" @click="delItem('params', record._key)"><DeleteOutlined /></button></a-space>
              </template>
            </template>
          </a-table>
        </div>
        <AppPagination v-model:page="pq.page.value" v-model:size="pq.size.value" variant="full" :total="params.total" :default-size="pq.defaultSize" :empty="false" />
      </div>

      <!-- 提交条件 -->
      <div v-else-if="configTab === 'conds'" class="at-body">
        <div class="at-tool">
          <span class="t-14 c-1">提交条件 {{ liveConds.length }} 项</span><InfoTip text="全部满足才允许提交；条件模板分三类：当前用户、参数、上下文对象" />
          <span class="at-sp" />
          <template v-if="isDraft">
            <span class="t-12" :class="dirty ? 'c-warning' : 'c-3'">{{ dirty ? '有未保存的修改' : real ? '已保存并生效' : de.locked.value ? '历史变更单已锁定' : '草稿已保存' }}</span>
            <a-button size="small" :disabled="!dirty" @click="de.revert()">撤销修改</a-button>
            <a-button size="small" :disabled="!dirty || !ready" @click="de.save()">{{ real ? '保存' : '保存草稿' }}</a-button>
          </template>
          <a-tooltip :title="editTip"><a-button size="small" :disabled="!canEdit" @click="openAdd('conds')">新增条件</a-button></a-tooltip>
        </div>
        <div ref="condViewport" class="paged-scroll at-table-viewport">
        <a-table :columns="condCols" :data-source="visibleConds" :pagination="false" size="small" table-layout="fixed" row-key="_key" :row-class-name="delRow">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'expr'"><span class="at-code t-12" :title="record.expr">{{ record.expr }}</span></template>
            <template v-else-if="column.key === '_mark'"><a-tag v-if="record._mark">{{ record._mark }}</a-tag></template>
              <template v-else-if="column.key === '_op'">
                <a-space v-if="record._mark === '删除'"><button type="button" class="ui-text-btn" :disabled="!canEdit" @click="restoreItem('conds', record._key)">恢复</button></a-space>
                <a-space v-else><button type="button" class="ui-text-btn" :disabled="!canEdit" title="编辑条件" aria-label="编辑条件" @click="openEdit('conds', record._key)"><EditOutlined /></button><button type="button" class="ui-text-btn" :disabled="!canEdit" title="删除条件" aria-label="删除条件" @click="delItem('conds', record._key)"><DeleteOutlined /></button></a-space>
              </template>
          </template>
        </a-table>
        </div>
        <AppPagination v-model:page="condPage" :size="condSize" :total="conds.length" variant="simple" :empty="false" />
      </div>

      <div v-else-if="configTab === 'writeback'" class="at-body">
        <a-segmented v-model:value="writebackSection" :options="[{value:'connection',label:'连接配置'},{value:'edits',label:'本体编辑'},{value:'effects',label:'副作用'},{value:'order',label:'执行顺序'}]" class="at-section-switch" aria-label="写回配置分区" />
        <div v-if="writebackSection === 'connection'" class="at-definition">
          <div class="at-sec t-14 fw-600 at-sec-row">
            <span>写回（同步，决定动作结果）</span>
            <span class="at-tool">
              <template v-if="isDraft">
                <span class="t-12" :class="dirty ? 'c-warning' : 'c-3'">{{ dirty ? '有未保存的修改' : real ? '已保存并生效' : de.locked.value ? '历史变更单已锁定' : '草稿已保存' }}</span>
                <a-button size="small" :disabled="!dirty" @click="de.revert()">撤销修改</a-button>
                <a-button size="small" :disabled="!dirty || !ready" @click="de.save()">{{ real ? '保存' : '保存草稿' }}</a-button>
              </template>
              <a-tooltip :title="editTip"><a-button size="small" :disabled="!canEdit" @click="openEdit('config', 'cfg')">编辑写回</a-button></a-tooltip>
            </span>
          </div>
          <a-descriptions :column="{ xs: 1, sm: 1, md: 2 }" bordered size="small" class="at-desc">
            <a-descriptions-item label="外部系统">
              {{ eff.system }}<span v-if="eff.sysId" class="num"> · {{ eff.sysId }}</span>
            </a-descriptions-item>
            <a-descriptions-item label="接口"><span class="num at-ell" :title="eff.endpoint">{{ eff.endpoint }}</span></a-descriptions-item>
            <a-descriptions-item label="HTTP 字段映射" :span="2">{{ eff.httpMapping ? '已配置 · HTTP 字段映射' : '平台标准请求和响应' }}</a-descriptions-item>
            <a-descriptions-item label="幂等键" :span="2"><span class="num at-ell" :title="eff.idemKey + (sys ? ` · 请求头 ${sys.idemKey}` : '')">{{ eff.idemKey }}<template v-if="sys"> · 请求头 {{ sys.idemKey }}</template></span></a-descriptions-item>
            <a-descriptions-item label="超时"><span class="at-ell" :title="eff.timeout">{{ eff.timeout }}</span></a-descriptions-item>
            <a-descriptions-item label="重试"><span class="at-ell" :title="eff.retry">{{ eff.retry }}</span></a-descriptions-item>
            <a-descriptions-item label="超时处理" :span="2">
              <span v-if="internal" class="c-2">本体内部编辑，不存在结果未知</span>
              <span v-else class="c-warning at-ell" :title="`结果未知 · 待对账：不重试，${UNKNOWN_FOLLOWUP}`"><QuestionCircleOutlined /> 结果未知 · 待对账：不重试，{{ UNKNOWN_FOLLOWUP }}</span>
            </a-descriptions-item>
          </a-descriptions>
        </div>
        <template v-else-if="writebackSection === 'edits'">
          <div class="at-sec t-14 fw-600 at-sec-row">
            <span>本体编辑（写回成功后提交）</span>
            <a-tooltip :title="editTip"><a-button size="small" :disabled="!canEdit" @click="openAdd('edits')">新增编辑</a-button></a-tooltip>
          </div>
          <div ref="editViewport" class="paged-scroll at-table-viewport"><a-table :columns="editCols" :data-source="visibleEdits" :pagination="false" size="small" row-key="_key" :row-class-name="delRow">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'field'">{{ mappingDescription(record.field, record.obj) }}</template>
              <template v-else-if="column.key === '_mark'"><a-tag v-if="record._mark">{{ record._mark }}</a-tag></template>
              <template v-else-if="column.key === '_op'">
                <a-space v-if="record._mark === '删除'"><button type="button" class="ui-text-btn" :disabled="!canEdit" @click="restoreItem('edits', record._key)">恢复</button></a-space>
                <a-space v-else><button type="button" class="ui-text-btn" :disabled="!canEdit" title="编辑本体编辑" aria-label="编辑本体编辑" @click="openEdit('edits', record._key)"><EditOutlined /></button><button type="button" class="ui-text-btn" :disabled="!canEdit" title="删除本体编辑" aria-label="删除本体编辑" @click="delItem('edits', record._key)"><DeleteOutlined /></button></a-space>
              </template>
            </template>
          </a-table></div>
          <AppPagination v-model:page="editPage" :size="editSize" :total="wbEdits.length" variant="simple" :empty="false" />
        </template>
        <template v-else-if="writebackSection === 'effects'">
          <div class="at-sec t-14 fw-600 at-sec-row">
            <span>副作用（异步，失败不影响动作结果）</span>
            <a-tooltip :title="editTip"><a-button size="small" :disabled="!canEdit" @click="openAdd('effects')">新增副作用</a-button></a-tooltip>
          </div>
          <div ref="effectViewport" class="paged-scroll at-table-viewport"><a-table :columns="effectCols" :data-source="visibleEffects" :pagination="false" size="small" row-key="_key" :row-class-name="delRow">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'note'">{{ mappingDescription(record.note, '') }}</template>
              <template v-else-if="column.key === '_mark'"><a-tag v-if="record._mark">{{ record._mark }}</a-tag></template>
              <template v-else-if="column.key === '_op'">
                <a-space v-if="record._mark === '删除'"><button type="button" class="ui-text-btn" :disabled="!canEdit" @click="restoreItem('effects', record._key)">恢复</button></a-space>
                <a-space v-else><button type="button" class="ui-text-btn" :disabled="!canEdit" title="编辑副作用" aria-label="编辑副作用" @click="openEdit('effects', record._key)"><EditOutlined /></button><button type="button" class="ui-text-btn" :disabled="!canEdit" title="删除副作用" aria-label="删除副作用" @click="delItem('effects', record._key)"><DeleteOutlined /></button></a-space>
              </template>
            </template>
          </a-table></div>
          <AppPagination v-model:page="effectPage" :size="effectSize" :total="wbEffects.length" variant="simple" :empty="false" />
        </template>
        <StatusTimeline v-else :items="flow" class="at-order" />
      </div>


    </div>
  </div>

  <a-drawer :open="secondaryOpen" title="运行与引用" :width="'min(1180px, 94vw)'" :body-style="{display:'flex',flexDirection:'column',minHeight:0,padding:0}" @close="tab = lastConfigTab">
    <a-tabs v-model:active-key="tab" class="secondary-tabs"><a-tab-pane key="used" tab="引用规则" /><a-tab-pane key="monitor" tab="运行概况" /><a-tab-pane key="runs" tab="执行记录" /></a-tabs>
      <div v-if="tab === 'used'" class="at-body">
          <div class="at-sec t-14 fw-600 at-sec-row">
            <span>使用该动作的规则与告警<InfoTip text="点规则编号在当前页查看规则" /></span>
          </div>
          <div v-if="live && usedState.error" role="alert">引用规则加载失败：{{ usedState.error }} <a-button type="link" @click="loadUsedBy">重试</a-button></div>
          <div v-else ref="usedViewport" class="paged-scroll at-table-viewport"><a-table :loading="live && (!ready || usedState.loading)" :columns="usedCols" :data-source="visibleUsedBy" :pagination="false" size="small" table-layout="fixed" row-key="id"
            :locale="{ emptyText: live && (!ready || usedState.loading) ? '正在加载引用规则…' : '暂无规则使用，可从问数、动作中心或对象详情发起' }">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'rule'"><ObjRef kind="rule" :id="record.id">{{ record.id }}</ObjRef><span class="c-1 at-gap">{{ record.name }}</span></template>
              <template v-else-if="column.key === 'alerts'">
                <span class="num">{{ record.alerts }}</span><span v-if="record.open" class="t-12 c-warning num">（待处理 {{ record.open }}）</span>
              </template>
            </template>
          </a-table></div>
        <AppPagination v-model:page="usedPage" :size="usedSize" :total="usedBy.length" variant="simple" :empty="false" />
      </div>
      <div v-else-if="tab === 'monitor'" class="at-body">
        <div class="at-monitor">
          <section class="at-monitor-section">
            <h3 class="t-16">执行统计</h3>
            <a-spin v-if="real && (!ready || statsLoading)" />
            <a-alert v-else-if="statsError" type="error" :message="statsError" show-icon />
            <div v-else class="at-stats">
              <div><span>执行次数</span><strong class="num">{{ fmtInt(stats.total) }}</strong></div>
              <div><span>成功率</span><strong class="num">{{ stats.total ? fmtPct(stats.rate, 1) : '—' }}</strong></div>
              <div><span>失败</span><strong class="num" :class="{ 'c-error': stats.failed }">{{ stats.failed }}</strong></div>
              <div><span>结果未知</span><strong class="num" :class="{ 'c-warning': stats.unknown }">{{ stats.unknown }}</strong></div>
            </div>
            <div v-if="!statsLoading && !statsError && stats.total" class="at-chart"><a-spin v-if="trendLoading" /><a-alert v-else-if="trendError" type="error" :message="trendError" show-icon /><EChart v-else :option="chartOption" /></div>
            <a-empty v-else-if="(!real || ready) && !statsLoading && !statsError" description="暂无执行记录" />
          </section>
          <section class="at-monitor-section">
            <h3 class="t-16">最近异常</h3>
            <a-spin v-if="real && (!ready || abnormalLoading)" />
            <a-alert v-else-if="abnormalError" type="error" :message="abnormalError" show-icon />
            <a-empty v-else-if="!recentAbnormal.length" description="暂无异常记录" />
            <div v-for="r in recentAbnormal" :key="r.id" class="at-abn" :title="`${r.id} · ${r.at} · ${r.status} · ${r.code}`">
              <button type="button" class="ui-text-btn num" @click="drawer.open('action', r.id)">{{ r.id }}</button>
              <span class="at-ell">{{ r.at }}</span><span :class="r.status === '失败' ? 'c-error' : 'c-warning'">{{ r.status }}</span>
            </div>
          </section>
        </div>
      </div>

      <!-- 执行记录 -->
      <div v-else-if="tab === 'runs'" class="at-body">
        <div class="at-tool">
          <a-segmented v-model:value="runFilter" :options="RUN_FILTERS.map(value => ({ value, label: value === '审批中' ? '历史待处理' : value }))" size="small" />
          <InfoTip text="规则生成的动作先待确认，确认人确认后才提交；点编号查看过程" />
        </div>
        <div ref="runsViewport" class="paged-scroll at-table-viewport">
          <a-table :columns="fitColumns(runCols)" :data-source="runs.items" :pagination="false" size="small" table-layout="fixed" row-key="id"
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
                <a-badge v-else :status="runBadge(record.status)" :text="record.status === '审批中' ? '历史待处理' : record.status" />
              </template>
              <template v-else-if="column.key === 'ms'"><span class="num">{{ (record.ms / 1000).toFixed(2) }} 秒</span></template>
            </template>
          </a-table>
        </div>
        <AppPagination v-model:page="rq.page.value" v-model:size="rq.size.value" variant="full" :total="runs.total" :default-size="rq.defaultSize" :empty="false" />
      </div>

  </a-drawer>
  <StartChangeModal v-model:open="changeOpen" :target-name="changeTarget" @ok="onStart" />
  <NewActionEventForm v-if="real" :assistant-draft="assistantDraft" v-model:open="createOpen" kind="action" :options="createOptions" :row-forms="FORMS" @saved="onCreated" />
  <ActionTrialForm v-if="real && cur.id" :key="dryKey()" v-model:open="trialOpen" :action="cur" :cr="isDraft ? draft?.id : undefined"
    :disabled="!ready || !!currentApiContext().previewAs || (isDraft && dirty) || cur.status === '草稿'" @result="hasTrialResult = true" />
  <a-modal v-model:open="policyOpen" title="执行策略" ok-text="确定" cancel-text="取消" :width="'min(640px, 94vw)'" :body-style="{ maxHeight: '72vh', overflowY: 'auto' }" destroy-on-close @ok="applyPolicy">
    <ActionPolicyEditor v-if="policyOpen" ref="policyEditor" :initial="policyInitial" :params="paramSec.rows.value.map(r => r.data)" />
  </a-modal>
  <a-modal v-model:open="editor.open" :title="`${editor.key === null ? '新增' : '编辑'}${editorDef.title}`" ok-text="确定" cancel-text="取消" :width="real && editor.sec === 'config' ? 'min(900px, 94vw)' : real && (editor.sec === 'edits' || editor.sec === 'effects') ? 'min(820px, 94vw)' : 'min(520px, 94vw)'" :body-style="real && editor.sec === 'config' ? { maxHeight: '65vh', overflowY: 'auto' } : { maxHeight: '72vh', overflowY: 'auto' }" @ok="saveEditor">
    <ActionExecutionEditor v-if="real && editor.open && (editor.sec === 'edits' || editor.sec === 'effects')" ref="executionEditor" v-model="editor.form" :disabled="!canEdit" :section="editor.sec" :action="cur" :params="flat(paramSec.rows.value)" />
    <a-form v-else layout="vertical" class="at-form" :disabled="!canEdit">
      <ActionParamFunctionEditor v-if="real && editor.open && editor.sec === 'params'" ref="paramFunctionEditor" v-model="editor.form.def" :params="flat(paramSec.rows.value)" :parameter-api="editor.form.api" />
      <a-form-item v-if="real && editor.sec === 'conds'" label="引用业务条件（可选）"><ConditionReferencePicker v-model:value="editor.form.expr" :object-type="cur.targetKind" :disabled="!canEdit" @selected="row => Object.assign(editor.form,{kind:'上下文对象',name:editor.form.name||'核验已发布业务条件',fail:'未满足：'+row.name})" /></a-form-item>
      <a-form-item v-for="f in editorDef.fields().filter(f => !(real && editor.sec === 'params' && f.k === 'def' && parameterComputed))" :key="f.k" :label="f.label" :required="f.required && f.k !== 'api'">
        <HttpEndpointSelect v-if="real && editor.sec === 'config' && f.k === 'endpoint'" v-model="editor.form" :disabled="!canEdit" />
        <DefinitionCodeInput v-else-if="f.k === 'api'" v-model:value="editor.form[f.k]" :disabled="!canEdit || editor.key !== null" />
        <a-select v-else-if="f.kind === 'select'" v-model:value="editor.form[f.k]" :options="f.options" />
        <a-switch v-else-if="f.kind === 'switch'" v-model:checked="editor.form[f.k]" />
        <a-textarea v-else-if="f.kind === 'textarea'" v-model:value="editor.form[f.k]" :rows="2" />
        <a-input v-else v-model:value="editor.form[f.k]" :disabled="!canEdit || (f.k === 'endpoint' && editor.sec === 'config' && !editor.form.sysId)" />
      </a-form-item>
      <ActionHttpMappingEditor v-if="real && editor.open && editor.sec === 'config' && editor.form.sysId && !databaseWriteback && !editor.form.httpEndpointId" ref="httpMappingEditor" v-model="editor.form.httpMapping" :params="flat(paramSec.rows.value).filter(p => p._mark !== '删除')" :target-object="cur.targetKind" />
      <p v-if="editor.sec === 'config' && databaseWriteback" class="t-12 c-3">数据库字段映射与独立写账号在外部系统“数据库写回授权”中配置；这里填写逻辑接口说明与幂等键规则。</p>
    </a-form>
    <div class="t-12 c-3">点“保存”立即生效并记录修改，同一对象的多段改动一次提交。</div>
  </a-modal>
</template>

<style scoped>
.at { flex: 1; min-width: 0; min-height: 0; display: flex; gap: var(--gap); }
.at-list { flex: none; }
.at-wait { display: flex; align-items: center; justify-content: center; min-height: 240px; }
.at-filter { padding: 12px 12px 8px; display: flex; gap: 8px; flex: none; }
.at-kw { flex: 1; min-width: 0; }
.at-sel { width: 108px; flex: none; }
.at-items { flex: 1; min-height: 0; }
.at-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.at-row { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.at-pager { flex: 1; min-height: 0; }
.at-detail { flex: 1; min-width: 0; }
.at-head { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2) var(--space-3); padding: var(--detail-header-padding); flex: none; }
.at-head :deep(.ant-tag) { margin-inline-end: 0; }
.at-title { min-width: 0; max-width: 45%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.at-sp { flex: 1; }
.at-tabs { padding: 0 var(--detail-inline-padding); flex: none; }
.at-tabs :deep(.ant-tabs-nav) { margin-bottom: 0; }
.at-body { flex: 1; min-width: 0; min-height: 0; padding: var(--detail-body-padding); display: flex; flex-direction: column; gap: var(--space-3); }
.at-definition { display: flex; flex-direction: column; gap: var(--space-3); min-width: 0; max-width: 1100px; }
.at-table-viewport { flex: 1; min-width: 0; min-height: 0; }
.at-table-viewport :deep(.ant-table-cell) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.at-section-switch { align-self: flex-start; flex: none; }
.at-monitor { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--space-5); min-width: 0; }
.at-monitor-section { display: flex; flex-direction: column; gap: var(--space-3); min-width: 0; }
.at-order { min-width: 0; }
.at-sec { margin-top: 4px; }
.at-sec-row { display: flex; justify-content: space-between; align-items: center; }
.at-stats { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.at-stats > div { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; padding: 6px 12px; border: var(--border); border-radius: var(--radius); white-space: nowrap; }
.at-desc.at-desc :deep(.ant-descriptions-view > table) { table-layout: fixed; width: 100%; }
.at-desc :deep(.ant-descriptions-item-label) { width: 96px; white-space: nowrap; }
.at-desc :deep(.ant-descriptions-item-content) { min-width: 0; overflow: hidden; }
.at-desc :deep(.ant-descriptions-item-content), .at-desc :deep(.ant-descriptions-item-label) { padding: 8px 12px; }
.at-ell { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.at-nw { white-space: nowrap; }
.at-chart { height: 180px; }
.at-abn { display: grid; grid-template-columns: auto auto 1fr; column-gap: 12px; align-items: center; padding: 6px 0; border-bottom: var(--border); white-space: nowrap; }
.at-abn-st { min-width: 0; overflow: hidden; text-overflow: ellipsis; text-align: right; }
.at-empty { margin-top: 32px; }
.at-tool { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; flex: none; }
.at-code { font-family: Menlo, Consolas, "Noto Sans Mono CJK SC", monospace; color: var(--g9); }
.at-gap { margin-left: 4px; }



.at-mark { margin-left: 8px; }
.at-form :deep(.ant-form-item) { margin-bottom: 12px; }
@media (max-height: 800px) {
  .at-head { padding: 12px 16px; }
  .at-body { padding: 12px 16px; gap: var(--space-2); }
  .at-desc :deep(.ant-descriptions-item-content), .at-desc :deep(.ant-descriptions-item-label) { padding: 6px 10px; }
}
:deep(.at-del td) { text-decoration: line-through; color: var(--g8); }
button.side-list-item { box-sizing: border-box; width: 100%; min-width: 0; max-width: 100%; margin: 0; border: 0; font: inherit; text-align: left; -webkit-appearance: none; appearance: none; }
button.side-list-item:not(.active):not(:hover) { background: transparent; color: var(--g9); }
</style>
